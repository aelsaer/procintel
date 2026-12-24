"use client";

import { useEffect, useId, useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { Search } from "lucide-react";
import { PageHeader, Section } from "@/components/procurement-ui";
import { apiFetch } from "@/lib/api";
import { GREEK_REGIONS } from "@/lib/regions";

type CpvOption = { code: string; prefix: string; label: string };

export default function MarketsIndexPage() {
  const router = useRouter();
  const listId = useId();
  const [text, setText] = useState("");
  const [options, setOptions] = useState<CpvOption[]>([]);
  const [searching, setSearching] = useState(false);
  const [chosen, setChosen] = useState<CpvOption | null>(null);
  const [region, setRegion] = useState("");
  const [error, setError] = useState<string | null>(null);

  // Search the CPV names (or code digits) a moment after typing stops.
  useEffect(() => {
    const query = text.trim();
    if (chosen || query.length < 2) return;
    let cancelled = false;
    const timer = window.setTimeout(() => {
      setSearching(true);
      apiFetch<CpvOption[]>(`/v1/markets/cpv-search?q=${encodeURIComponent(query)}`)
        .then((rows) => { if (!cancelled) setOptions(rows); })
        .catch(() => { if (!cancelled) setOptions([]); })
        .finally(() => { if (!cancelled) setSearching(false); });
    }, 250);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [text, chosen]);

  function choose(option: CpvOption) {
    setChosen(option);
    setText(`${option.prefix} · ${option.label}`);
    setOptions([]);
    setError(null);
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const digits = text.replace(/[^0-9]/g, "");
    const prefix = chosen?.prefix ?? (digits.length >= 2 && digits.length <= 8 && digits.length === text.replace(/[\s-]/g, "").length ? digits : null);
    if (!prefix) {
      setError("Διαλέξτε ένα αντικείμενο από τη λίστα, ή γράψτε από 2 έως 8 ψηφία κωδικού CPV.");
      return;
    }
    setError(null);
    router.push(region ? `/markets/${prefix}?nuts=${region}` : `/markets/${prefix}`);
  }

  const showList = !chosen && text.trim().length >= 2;

  return (
    <div className="detail-layout">
      <PageHeader
        eyebrow="Αγορές ανά αντικείμενο"
        title="Ποιος κερδίζει σε κάθε αγορά"
        subtitle="Διαλέξτε αντικείμενο και, αν θέλετε, περιφέρεια για να δείτε αναδόχους, μερίδια, φορείς και τιμές."
      />
      <Section title="Άνοιγμα αγοράς">
        <form className="market-search" onSubmit={submit}>
          <label htmlFor="market-cpv">
            Αντικείμενο
            <input
              id="market-cpv"
              role="combobox"
              aria-expanded={showList && options.length > 0}
              aria-controls={listId}
              aria-autocomplete="list"
              autoComplete="off"
              placeholder="π.χ. καθαρισμός, λογισμικό ή 9091"
              value={text}
              onChange={(event) => { setText(event.target.value); setChosen(null); }}
            />
          </label>
          <label htmlFor="market-region">
            Περιφέρεια (προαιρετικά)
            <select id="market-region" value={region} onChange={(event) => setRegion(event.target.value)}>
              <option value="">Όλη η Ελλάδα</option>
              {GREEK_REGIONS.map((item) => <option key={item.code} value={item.code}>{item.name}</option>)}
            </select>
          </label>
          <button className="button button-primary" type="submit"><Search size={15} aria-hidden="true" /> Άνοιγμα</button>
        </form>
        {showList && (
          <ul id={listId} className="cpv-options" role="listbox" aria-label="Αντικείμενα">
            {options.map((option) => (
              <li key={option.code} role="option" aria-selected={false}>
                <button type="button" onClick={() => choose(option)}>
                  <strong>{option.label}</strong>
                  <small>CPV {option.code.slice(0, 8)}</small>
                </button>
              </li>
            ))}
            {!searching && options.length === 0 && <li className="cpv-options-empty">Δεν βρέθηκε αντικείμενο με αυτές τις λέξεις.</li>}
            {searching && options.length === 0 && <li className="cpv-options-empty">Αναζήτηση…</li>}
          </ul>
        )}
        {error ? <div className="form-error" role="alert">{error}</div> : null}
      </Section>
    </div>
  );
}
