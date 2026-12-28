"use client";

import { useEffect, useId, useState } from "react";
import { apiFetch } from "@/lib/api";
import styles from "./decision-desk.module.css";

type Option = { id: string; name: string; reference?: string };
export type Selection = { id: string; label: string; name: string };
export function Lookup({
  url,
  title,
  subject,
  optional,
  value,
  onSelect,
}: {
  url: string;
  title: string;
  subject: boolean;
  optional?: boolean;
  value?: Selection;
  onSelect: (choice?: Selection) => void;
}) {
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState(subject ? "person" : "company");
  const [results, setResults] = useState<{ key: string; items: Option[]; error?: string }>();
  const id = useId();
  const term = query.trim();
  const key = mode + "|" + term;
  useEffect(() => {
    if (value || term.length < 2 || mode === "new") return;
    let active = true;
    const timer = setTimeout(() => {
      apiFetch<Option[]>(url + "/people?people=" + (mode === "person") + "&q=" + encodeURIComponent(term))
        .then((items) => {
          if (active) setResults({ key, items });
        })
        .catch(() => {
          if (active) setResults({ key, items: [], error: "Η αναζήτηση δεν ολοκληρώθηκε." });
        });
    }, 300);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [url, term, key, mode, value]);
  return (
    <div className={styles.lookup}>
      {value ? (
        <>
          <strong>{title}</strong>
          <span>{value.label}</span>
          <button
            type="button"
            onClick={() => {
              setQuery("");
              onSelect();
            }}
          >
            Αλλαγή επιλογής
          </button>
        </>
      ) : (
        <>
          {subject && (
            <label>
              Είδος προσώπου
              <select
                value={mode}
                onChange={(e) => {
                  setMode(e.target.value);
                  setQuery("");
                }}
              >
                <option value="person">Πρόσωπο ή υπογράφων</option>
                <option value="company">Εταιρεία</option>
                <option value="new">Νέο διακριτό πρόσωπο</option>
              </select>
            </label>
          )}
          <label>
            {title}
            <input
              type="search"
              value={query}
              maxLength={100}
              aria-describedby={id}
              autoComplete="off"
              placeholder={mode === "company" ? "Επωνυμία ή ΑΦΜ" : "Ονοματεπώνυμο"}
              onChange={(e) => setQuery(e.target.value)}
            />
          </label>
          <small id={id} role="status">
            {mode === "new"
              ? "Ελέγξτε την πηγή. Μια συνωνυμία δεν αρκεί για σύνδεση."
              : term.length < 2
                ? "Γράψτε τουλάχιστον δύο χαρακτήρες."
                : results?.key !== key
                  ? "Αναζήτηση…"
                  : results.error ||
                    (results.items.length ? "Επιλέξτε ταυτοποιημένη εγγραφή." : "Δεν βρέθηκε εγγραφή.")}
          </small>
          {mode === "new" && term.length >= 2 && (
            <button
              type="button"
              onClick={() => onSelect({ id: "person:" + crypto.randomUUID(), label: term, name: term })}
            >
              Χρήση νέου προσώπου
            </button>
          )}
          {term.length >= 2 &&
            results?.key === key &&
            results.items.map((item) => {
              const label =
                item.name + (item.reference ? " · " + (mode === "company" ? "ΑΦΜ " : "") + item.reference : "");
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() =>
                    onSelect({
                      id: subject && mode === "company" ? "company:" + item.id : item.id,
                      label,
                      name: item.name,
                    })
                  }
                >
                  {label}
                </button>
              );
            })}
          {!optional && <small>Απαιτείται επιλογή.</small>}
        </>
      )}
    </div>
  );
}
