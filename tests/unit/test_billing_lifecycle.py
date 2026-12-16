from datetime import datetime, timezone

import pytest

from services.product.billing import event_subscription_id, subscription_values


@pytest.mark.parametrize('status', ['active', 'trialing', 'past_due', 'unpaid', 'paused',
                                   'canceled', 'incomplete', 'incomplete_expired'])
def test_subscription_state_tracks_price_and_item_periods(status):
    values = subscription_values({
        'id': 'sub_123', 'customer': {'id': 'cus_1'}, 'status': status,
        'metadata': {'plan_code': 'STARTER'}, 'cancel_at': 2000,
        'items': {'data': [{'price': {'id': 'price_pro'}, 'current_period_start': 1000,
                            'current_period_end': 2000}]},
    }, {'price_pro': 'PROFESSIONAL'})
    assert values['plan_code'] == 'PROFESSIONAL'
    assert values['status'] == status.upper()
    assert values['current_period_end'] == datetime.fromtimestamp(2000, timezone.utc)
    assert values['cancel_at_period_end'] is True


def test_unknown_price_does_not_grant_metadata_entitlements():
    with pytest.raises(ValueError):
        subscription_values({'id': 'sub_1', 'metadata': {'plan_code': 'ENTERPRISE'},
                             'items': {'data': [{'price': {'id': 'unknown'}}]}}, {})


@pytest.mark.parametrize('obj', [
    {'subscription': 'sub_123'},
    {'parent': {'subscription_details': {'subscription': {'id': 'sub_123'}}}},
])
def test_resolves_legacy_and_current_invoice_subscription(obj):
    assert event_subscription_id({'type': 'invoice.paid', 'data': {'object': obj}}) == 'sub_123'
