"use client";

import Link from "next/link";
import { useCustom } from "@refinedev/core";
import { ExternalLink } from "lucide-react";
import { EmptyState, ErrorState, LoadingState, Section } from "@/components/procurement-ui";
import type { ProcessChangeEvent, ProcessChangesResponse } from "@/lib/api";
import { formatDate } from "@/lib/format";

function EventList({ events, empty }: { events: ProcessChangeEvent[]; empty: string }) {
  if (events.length === 0) return <p className="changes-empty">{empty}</p>;
  return (
    <ol className="timeline changes-timeline">
      {events.map((event, index) => (
        <li key={`${event.on}-${event.kind}-${index}`} className={`change-${event.kind.toLowerCase()}`}>
          <div className="timeline-dot" aria-hidden="true" />
          <div className="timeline-content">
            <time dateTime={event.on}>{formatDate(event.on)}</time>
            <p>{event.text}</p>
            {(event.url || event.process_id) && (
              <div className="changes-links">
                {event.process_id && <Link href={`/processes/${event.process_id}`}>Άνοιγμα διαγωνισμού</Link>}
                {event.url && (
                  <a href={event.url} target="_blank" rel="noreferrer">
                    <ExternalLink size={13} aria-hidden="true" />
                    {event.adam ?? "Πηγή"}
                  </a>
                )}
              </div>
            )}
          </div>
        </li>
      ))}
    </ol>
  );
}

/** What changed on the tender and what happened around it: dated facts with sources, no guessed causes. */
export function WhatChangedSection({ processId, enabled }: { processId: string; enabled: boolean }) {
  const query = useCustom<ProcessChangesResponse>({
    url: `/v1/processes/${processId}/changes`,
    method: "get",
    queryOptions: { enabled, retry: 1 },
  });
  return (
    <Section title="Τι άλλαξε και τι έγινε γύρω του" className="what-changed-section">
      {query.query.isLoading && <LoadingState label="Συγκέντρωση αλλαγών" />}
      {query.query.isError && <ErrorState title="Δεν είναι διαθέσιμες οι αλλαγές" error={query.query.error} />}
      {query.query.isSuccess && (() => {
        const data = query.result.data;
        const own = data.events.filter((event) => event.scope === "TENDER");
        const around = data.events.filter((event) => event.scope === "AROUND");
        return (
          <>
            {data.changes.length > 0 ? (
              <ul className="changes-summary">
                {data.changes.map((change) => <li key={change}>{change}</li>)}
              </ul>
            ) : (
              <EmptyState title="Δεν έχει αλλάξει κάτι από τη δημοσίευση" />
            )}
            <div className="two-column changes-columns">
              <div>
                <h3>Στον διαγωνισμό</h3>
                <EventList events={own} empty="Δεν υπάρχουν καταγεγραμμένες πράξεις." />
              </div>
              <div>
                <h3>Γύρω του</h3>
                <EventList events={around} empty="Δεν βρήκαμε παρόμοιες αγορές του φορέα, δημοσιεύματα ή αλλαγές στο ΓΕΜΗ κοντά σε αυτές τις ημερομηνίες." />
              </div>
            </div>
            <p className="changes-note">{data.note}</p>
          </>
        );
      })()}
    </Section>
  );
}
