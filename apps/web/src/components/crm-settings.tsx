"use client";

import { useState, type FormEvent } from "react";
import { useCustom } from "@refinedev/core";
import { apiFetch } from "@/lib/api";
import { ErrorState, Section } from "@/components/procurement-ui";

const statuses = ["QUALIFYING", "PREPARING", "REVIEW", "SUBMITTED", "WON", "LOST", "ARCHIVED"];
type Connection = { id: string; provider: string; is_active: boolean; settings: { stage_mapping: Record<string, string> } };

export function CrmSettings() {
  const query = useCustom<Connection[]>({ url: "/v1/crm/connections", method: "get", queryOptions: { retry: false } });
  const [provider, setProvider] = useState("HUBSPOT");
  const [token, setToken] = useState("");
  const [refreshToken, setRefreshToken] = useState("");
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [instance, setInstance] = useState("");
  const [externalField, setExternalField] = useState("procintel_workspace_id");
  const [pipeline, setPipeline] = useState("");
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  async function run(operation: () => Promise<void>) {
    setBusy(true); setError(null); setSaved(false);
    try { await operation(); await query.query.refetch(); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Η σύνδεση απέτυχε"); }
    finally { setBusy(false); }
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    void run(async () => {
      await apiFetch(`/v1/crm/connections/${provider}`, { method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ access_token: token, refresh_token: refreshToken || null, client_id: clientId || null,
          client_secret: clientSecret || null, instance_url: instance || null, external_id_field: externalField,
          pipeline: pipeline || null, stage_mapping: Object.fromEntries(Object.entries(mapping).filter(([, value]) => value.trim())) }) });
      setToken(""); setRefreshToken(""); setClientSecret(""); setSaved(true);
    });
  }
  return <Section title="Σύνδεση με CRM">
    {query.query.isError ? <ErrorState error={query.query.error} /> : <>
      <p>Σύνδεση HubSpot private app ή Salesforce OAuth. Δημιουργήστε στο CRM ένα μοναδικό πεδίο αναγνωριστικού και αντιστοιχίστε τα στάδια. Ο συγχρονισμός σταδίων γίνεται και προς τις δύο κατευθύνσεις.</p>
      {error ? <p role="alert" className="form-error">{error}</p> : null}
      {saved ? <p role="status">Η σύνδεση αποθηκεύτηκε. Ξεκινήστε τον συγχρονισμό από τον χώρο προσφοράς ενός διαγωνισμού.</p> : null}
      {(Array.isArray(query.result.data) ? query.result.data : []).map((connection) => <p key={connection.id}>{connection.provider} · {connection.is_active ? "Ενεργή" : "Ανενεργή"} <button disabled={busy || !connection.is_active} onClick={() => void run(async () => { await apiFetch(`/v1/crm/connections/${connection.provider}`, { method: "DELETE" }); })}>Αποσύνδεση</button></p>)}
      <details><summary>Ρύθμιση σύνδεσης CRM</summary><form className="support-form" onSubmit={submit}>
        <label>Provider<select value={provider} onChange={(event) => { setProvider(event.target.value); setExternalField(event.target.value === "HUBSPOT" ? "procintel_workspace_id" : "ProcIntel_Workspace_ID__c"); setMapping({}); }}><option>HUBSPOT</option><option>SALESFORCE</option></select></label>
        <label>Access token<input type="password" autoComplete="off" required value={token} onChange={(event) => setToken(event.target.value)} /></label>
        {provider === "SALESFORCE" ? <label>Salesforce instance URL<input type="url" required value={instance} onChange={(event) => setInstance(event.target.value)} /></label> : <label>Pipeline ID<input value={pipeline} onChange={(event) => setPipeline(event.target.value)} /></label>}
        <label>Πεδίο μοναδικού αναγνωριστικού<input required value={externalField} onChange={(event) => setExternalField(event.target.value)} /></label>
        <details><summary>Στοιχεία ανανέωσης OAuth (προαιρετικά)</summary>
          <label>Refresh token<input type="password" autoComplete="off" value={refreshToken} onChange={(event) => setRefreshToken(event.target.value)} /></label>
          <label>Client ID<input value={clientId} onChange={(event) => setClientId(event.target.value)} /></label>
          <label>Client secret<input type="password" autoComplete="off" value={clientSecret} onChange={(event) => setClientSecret(event.target.value)} /></label>
        </details>
        {statuses.map((status) => <label key={status}>{status} → CRM stage<input value={mapping[status] ?? ""} onChange={(event) => setMapping({ ...mapping, [status]: event.target.value })} placeholder="Stage ID / name" /></label>)}
        <button className="button button-primary" disabled={busy} type="submit">Αποθήκευση σύνδεσης</button>
      </form></details>
    </>}
  </Section>;
}
