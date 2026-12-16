"""Stripe lifecycle reconciliation. Provider state wins over webhook arrival order."""
from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from packages.domain.tables import saas_plans, tenant_subscriptions


def provider_id(value: Any) -> str | None:
    return value.get('id') if isinstance(value, dict) else value if isinstance(value, str) else None


def event_subscription_id(event: dict) -> str | None:
    obj = event.get('data', {}).get('object', {})
    kind = event.get('type', '')
    if kind.startswith('customer.subscription.'):
        return provider_id(obj)
    if kind.startswith('checkout.session.'):
        return provider_id(obj.get('subscription'))
    if kind in {'invoice.paid', 'invoice.payment_failed', 'invoice.payment_action_required'}:
        return provider_id(obj.get('subscription')) or provider_id(
            (obj.get('parent') or {}).get('subscription_details', {}).get('subscription')
        )
    return None


def timestamp(value: Any) -> datetime | None:
    return datetime.fromtimestamp(value, timezone.utc) if value is not None else None


def subscription_values(obj: dict, prices: dict[str, str]) -> dict:
    items = obj.get('items', {}).get('data', [])
    # This product sells one base plan. Never grant a metadata plan after a
    # portal change: metadata is not automatically changed with the price.
    plans = {prices[provider_id(item.get('price'))] for item in items
             if provider_id(item.get('price')) in prices}
    if len(plans) != 1:
        raise ValueError('Subscription must contain exactly one configured plan')
    starts = [item['current_period_start'] for item in items if item.get('current_period_start')]
    ends = [item['current_period_end'] for item in items if item.get('current_period_end')]
    status = str(obj.get('status', '')).upper()
    if status not in {'ACTIVE', 'TRIALING', 'PAST_DUE', 'CANCELED', 'PAUSED',
                      'INCOMPLETE', 'INCOMPLETE_EXPIRED', 'UNPAID'}:
        raise ValueError('Unsupported Stripe subscription status')
    return dict(
        plan_code=plans.pop(), status=status, billing_provider='STRIPE',
        provider_subscription_id=obj['id'], provider_customer_id=provider_id(obj.get('customer')),
        provider_created_at=timestamp(obj.get('created')),
        trial_started_at=timestamp(obj.get('trial_start')), trial_ends_at=timestamp(obj.get('trial_end')),
        current_period_start=timestamp(obj.get('current_period_start') or (max(starts) if starts else None)),
        current_period_end=timestamp(obj.get('current_period_end') or (min(ends) if ends else None)),
        cancel_at_period_end=bool(obj.get('cancel_at_period_end') or obj.get('cancel_at')),
        updated_at=datetime.now(timezone.utc), checkout_session=None,
    )


async def stripe_request(client: httpx.AsyncClient, method: str, path: str, **kwargs) -> dict:
    secret = os.environ.get('STRIPE_SECRET_KEY')
    if not secret:
        raise HTTPException(503, 'Stripe billing is not configured')
    headers = {'Authorization': f'Bearer {secret}', **kwargs.pop('headers', {})}
    try:
        response = await client.request(method, f'https://api.stripe.com/v1/{path}', headers=headers, **kwargs)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, 'Stripe request failed; please retry') from exc


async def reconcile_event(conn: AsyncConnection, client: httpx.AsyncClient, event: dict) -> None:
    subscription_id = event_subscription_id(event)
    if not subscription_id:
        return
    if not re.fullmatch(r'sub_[A-Za-z0-9]+', subscription_id) or not event.get('id'):
        raise HTTPException(400, 'Invalid Stripe event')
    receipt = (await conn.execute(sa.text('''
        INSERT INTO billing_webhook_events(event_id, event_type) VALUES (:id, :type)
        ON CONFLICT DO NOTHING RETURNING event_id
    '''), {'id': event['id'], 'type': event['type']})).scalar_one_or_none()
    if not receipt:
        return
    # Resolve tenant using the provider's subscription metadata, including for
    # invoice events and subscriptions created by the previous checkout flow.
    obj = await stripe_request(client, 'GET', f'subscriptions/{subscription_id}')
    tenant_value = (obj.get('metadata') or {}).get('tenant_id')
    if not tenant_value:
        return  # Another product using the same Stripe account.
    try:
        tenant_id = uuid.UUID(tenant_value)
    except ValueError as exc:
        raise HTTPException(422, 'Invalid subscription tenant metadata') from exc
    await conn.execute(sa.text("SELECT set_config('app.tenant_id', :id, true)"), {'id': str(tenant_id)})
    # Serialize all events for the tenant, then retrieve fresh state INSIDE the
    # lock. Concurrent older events cannot overwrite a newer provider snapshot.
    await conn.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))'),
                       {'key': f'billing:{tenant_id}'})
    obj = await stripe_request(client, 'GET', f'subscriptions/{subscription_id}')
    if (obj.get('metadata') or {}).get('tenant_id') != str(tenant_id):
        raise HTTPException(409, 'Subscription tenant changed during reconciliation')
    codes = (await conn.execute(sa.select(saas_plans.c.code))).scalars().all()
    current = (await conn.execute(sa.select(tenant_subscriptions).where(
        tenant_subscriptions.c.tenant_id == tenant_id
    ).with_for_update())).first()
    prices = {value: code for code in codes for cycle in ('MONTHLY', 'ANNUAL')
              if (value := os.environ.get(f'STRIPE_PRICE_{code}_{cycle}'))}
    if (current and current.provider_subscription_id == subscription_id
            and obj.get('status') not in {'active', 'trialing'}):
        # Cancellation/delinquency still revokes entitlements after a retired
        # price is removed from configuration. This never grants an unknown plan.
        for item in obj.get('items', {}).get('data', []):
            price = provider_id(item.get('price'))
            if price:
                prices.setdefault(price, current.plan_code)
    try:
        values = subscription_values(obj, prices)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if current and current.provider_subscription_id and current.provider_subscription_id != subscription_id:
        previous = await stripe_request(client, 'GET', f'subscriptions/{current.provider_subscription_id}')
        previous_created = current.provider_created_at or timestamp(previous.get('created'))
        if (not values['provider_created_at'] or not previous_created
                or values['provider_created_at'] <= previous_created):
            return  # A late event belonging to a replaced subscription.
        if previous.get('status') not in {'canceled', 'incomplete_expired'}:
            raise HTTPException(409, 'Tenant already has another subscription')
    await conn.execute(pg_insert(tenant_subscriptions).values(
        id=uuid.uuid4(), tenant_id=tenant_id, **values,
    ).on_conflict_do_update(index_elements=['tenant_id'], set_=values))


async def portal_session(client: httpx.AsyncClient, customer_id: str) -> str:
    origin = os.environ.get('PROCINTEL_WEB_ORIGIN', 'http://localhost:3000').rstrip('/')
    payload = await stripe_request(client, 'POST', 'billing_portal/sessions', data={
        'customer': customer_id, 'return_url': f'{origin}/settings',
    })
    if not payload.get('url'):
        raise HTTPException(502, 'Stripe did not return a portal URL')
    return payload['url']
