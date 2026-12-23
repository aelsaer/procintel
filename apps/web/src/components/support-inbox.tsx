"use client";

import { useState, type FormEvent } from "react";
import { useCustom } from "@refinedev/core";
import { apiFetch } from "@/lib/api";
import { ErrorState, LoadingState } from "@/components/procurement-ui";
import { codeLabel } from "@/lib/labels";

type Ticket = { id: string; tenant_id?: string; subject: string; description?: string; status: string;
  version: number; assigned_agent_subject: string | null; escalation_reason: string | null };
type Message = { id: string; author_role: string; body: string; is_internal: boolean; created_at: string };

export function SupportInbox({ tickets }: { tickets: { id: string; subject: string; status: string }[] }) {
  const capabilities = useCustom<{ is_support: boolean; agents: string[] }>({ url: "/v1/support/capabilities", method: "get" });
  const staff = capabilities.result.data?.is_support ?? false;
  const queue = useCustom<Ticket[]>({ url: "/v1/support/queue", method: "get", queryOptions: { enabled: staff } });
  const [selection, setSelection] = useState<{ id: string; tenant?: string } | null>(null);
  const [body, setBody] = useState("");
  const [reason, setReason] = useState("");
  const [internal, setInternal] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const suffix = selection?.tenant ? `?tenant_id=${encodeURIComponent(selection.tenant)}` : "";
  const path = `/v1/support/tickets/${selection?.id}`;
  const thread = useCustom<{ ticket: Ticket; messages: Message[] }>({ url: `${path}${suffix}`, method: "get", queryOptions: { enabled: !!selection } });
  const ticket = thread.result.data?.ticket;
  async function run(operation: () => Promise<void>) {
    setBusy(true); setError(null);
    try { await operation(); await thread.query.refetch(); if (staff) await queue.query.refetch(); }
    catch (failure) { setError(failure instanceof Error ? failure.message : "Η ενέργεια απέτυχε"); }
    finally { setBusy(false); }
  }
  async function update(changes: Record<string, unknown>) {
    await apiFetch(`${path}${suffix}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ version: ticket?.version, ...changes }) });
  }
  function reply(event: FormEvent) {
    event.preventDefault();
    void run(async () => { await apiFetch(`${path}/messages${suffix}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ body, is_internal: internal && staff }) }); setBody(""); });
  }
  return <div className="support-inbox">
    {error ? <p role="alert" className="form-error">{error}</p> : null}
    <div className="support-ticket-list">{tickets.map((item) => <button key={item.id} onClick={() => setSelection({ id: item.id })}>{item.subject} · {codeLabel(item.status)}</button>)}</div>
    {staff ? <details><summary>Αιτήματα υποστήριξης · όλοι οι πελάτες</summary>
      {queue.query.isError ? <ErrorState error={queue.query.error} /> : null}
      {(Array.isArray(queue.result.data) ? queue.result.data : []).map((item) => <p key={item.id}><button onClick={() => setSelection({ id: item.id, tenant: item.tenant_id })}>{item.subject} · {codeLabel(item.status)}</button></p>)}
    </details> : null}
    {selection && thread.query.isLoading ? <LoadingState label="Φόρτωση συνομιλίας" /> : null}
    {selection && thread.query.isError ? <ErrorState error={thread.query.error} /> : null}
    {selection && ticket ? <article>
      <h4>{ticket.subject} · {codeLabel(ticket.status)}</h4><p>{ticket.description}</p>
      {ticket.escalation_reason ? <p>Escalation: {ticket.escalation_reason}</p> : null}
      <div aria-live="polite">{thread.result.data?.messages.map((message) => <blockquote key={message.id}><small>{message.author_role} {message.is_internal ? "· Εσωτερική σημείωση" : ""} · {new Date(message.created_at).toLocaleString()}</small><p style={{ whiteSpace: "pre-wrap" }}>{message.body}</p></blockquote>)}</div>
      {staff ? <label>Υπεύθυνος<select value={ticket.assigned_agent_subject ?? ""} disabled={busy} onChange={(event) => void run(() => update({ assigned_agent_subject: event.target.value || null }))}><option value="">Unassigned</option>{capabilities.result.data?.agents.map((agent) => <option key={agent}>{agent}</option>)}</select></label> : null}
      <label>Κατάσταση<select disabled={busy} value={ticket.status} onChange={(event) => void run(() => update({ status: event.target.value }))}>
        {[...new Set([ticket.status, ...(staff ? ["OPEN", "IN_PROGRESS", "WAITING_CUSTOMER", "RESOLVED", "CLOSED"] : ["OPEN", "RESOLVED", "CLOSED"])])].map((status) => <option key={status}>{status}</option>)}
      </select></label>
      <form className="support-form" onSubmit={reply}>
        <label>Μήνυμα<textarea required value={body} onChange={(event) => setBody(event.target.value)} /></label>
        {staff ? <label><input type="checkbox" checked={internal} onChange={(event) => setInternal(event.target.checked)} />Εσωτερική σημείωση</label> : null}
        <button className="button button-primary" disabled={busy || ticket.status === "CLOSED" || !body.trim()}>Απάντηση</button>
      </form>
      <label>Λόγος κλιμάκωσης<input value={reason} onChange={(event) => setReason(event.target.value)} /></label>
      <button className="button button-secondary" disabled={busy || reason.trim().length < 5} onClick={() => void run(async () => { await update({ escalation_reason: reason }); setReason(""); })}>Κλιμάκωση</button>
    </article> : null}
  </div>;
}
