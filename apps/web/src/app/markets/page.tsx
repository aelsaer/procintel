"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { Search } from "lucide-react";
import { PageHeader, Section } from "@/components/procurement-ui";

export default function MarketsIndexPage() {
  const router = useRouter();
  const [cpv, setCpv] = useState("");
  const [nuts, setNuts] = useState("");
  const [error, setError] = useState<string | null>(null);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const code = cpv.replace(/[^0-9]/g, "");
    const region = nuts.trim().toUpperCase();
    if (code.length < 2 || code.length > 8) {
      setError("Γράψτε από 2 έως 8 ψηφία CPV, για παράδειγμα 9091 για υπηρεσίες καθαρισμού.");
      return;
    }
    if (region && !/^EL[0-9A-Z]{0,3}$/.test(region)) {
      setError("Η περιφέρεια γράφεται ως κωδικός NUTS, για παράδειγμα EL43 για την Κρήτη.");
      return;
    }
    setError(null);
    router.push(region ? `/markets/${code}?nuts=${region}` : `/markets/${code}`);
  }

  return (
    <div className="detail-layout">
      <PageHeader
        eyebrow="Αγορές CPV"
        title="Ποιος κερδίζει σε κάθε αγορά"
        subtitle="Επιλέξτε κωδικό CPV και, αν θέλετε, περιφέρεια για να δείτε αναδόχους, μερίδια, φορείς και τιμές."
      />
      <Section title="Άνοιγμα αγοράς">
        <form className="market-search" onSubmit={submit}>
          <label htmlFor="market-cpv">
            Κωδικός CPV
            <input id="market-cpv" inputMode="numeric" placeholder="π.χ. 9091" value={cpv} onChange={(e) => setCpv(e.target.value)} />
          </label>
          <label htmlFor="market-nuts">
            Περιφέρεια (NUTS, προαιρετικά)
            <input id="market-nuts" placeholder="π.χ. EL43" value={nuts} onChange={(e) => setNuts(e.target.value)} />
          </label>
          <button className="button button-primary" type="submit"><Search size={15} /> Άνοιγμα</button>
        </form>
        {error ? <div className="form-error" role="alert">{error}</div> : null}
      </Section>
    </div>
  );
}
