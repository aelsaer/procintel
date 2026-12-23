"use client";

import { useCustom } from "@refinedev/core";
import Link from "next/link";
import { ArrowLeft, BookOpenCheck, Headphones } from "lucide-react";

import { ErrorState, LoadingState } from "@/components/procurement-ui";
import type { MeasuredFigure } from "@/lib/api";

type Article = { slug: string; title: string; category: string; steps: string[] };

const day = (value: string | null) =>
  value ? new Intl.DateTimeFormat("el-GR", { dateStyle: "medium" }).format(new Date(value)) : "—";
const count = (value: number) => new Intl.NumberFormat("el-GR").format(value);
const every = (days: number) => (days === 7 ? "κάθε εβδομάδα" : days === 28 ? "κάθε μήνα" : `κάθε ${days} ημέρες`);

function MeasuredFigures() {
  const query = useCustom<MeasuredFigure[]>({ url: "/v1/help/figures", method: "get", queryOptions: { retry: 1 } });
  const items = query.query.isSuccess ? query.result.data : [];
  return (
    <section className="help-figures" id="figures" aria-labelledby="help-figures-title">
      <h2 id="help-figures-title">Τα ποσοστά που χρησιμοποιούμε</h2>
      <p>Μετρώνται ξανά αυτόματα στον νυχτερινό κύκλο, πάνω στα δεδομένα που έχουν φορτωθεί. Κάθε απάντηση χρησιμοποιεί την πιο πρόσφατη μέτρηση.</p>
      {query.query.isLoading ? <LoadingState label="Φόρτωση μετρήσεων" /> : null}
      {query.query.isError ? <ErrorState error={query.query.error} /> : null}
      {items.map((item) => (
        <article key={item.name} data-figure={item.name}>
          <h3>{item.title}</h3>
          <small>{item.used_for}</small>
          <dl>
            <div><dt>Περίοδος</dt><dd>{day(item.period_from)} – {day(item.period_to)}</dd></div>
            <div><dt>Μετρήθηκε</dt><dd>{day(item.measured_on)}</dd></div>
            <div><dt>Επόμενη μέτρηση</dt><dd>{item.source === "DATABASE" ? day(item.next_measurement) : "στον επόμενο νυχτερινό κύκλο"} ({every(item.every_days)})</dd></div>
            <div><dt>Δείγμα</dt><dd>{count(item.sample)}</dd></div>
          </dl>
          {item.source === "FILE" ? <p className="help-figures-note">Αρχική μέτρηση που συνοδεύει την εφαρμογή· αντικαθίσταται από την πρώτη αυτόματη μέτρηση.</p> : null}
          <ul>{item.lines.map((line) => <li key={line}>{line}</li>)}</ul>
        </article>
      ))}
    </section>
  );
}

export default function HelpPage() {
  const query = useCustom<Article[]>({ url: "/v1/help/articles", method: "get", queryOptions: { retry: 1 } });
  const articles = query.query.isSuccess ? query.result.data : [];
  return (
    <main className="public-product-page">
      <header className="public-product-header"><Link href="/" className="button button-secondary"><ArrowLeft size={15} />Εφαρμογή</Link><Link href="/status">Κατάσταση υπηρεσίας</Link></header>
      <section className="help-heading"><BookOpenCheck size={26} /><span>ΚΕΝΤΡΟ ΒΟΗΘΕΙΑΣ</span><h1>Σύντομες, πρακτικές ροές εργασίας</h1></section>
      {query.query.isLoading ? <LoadingState label="Φόρτωση βοήθειας" /> : null}
      {query.query.isError ? <ErrorState error={query.query.error} /> : null}
      <section className="help-grid">
        {articles.map((article) => <article key={article.slug}><span>{article.category}</span><h2>{article.title}</h2><ol>{article.steps.map((step) => <li key={step}>{step}</li>)}</ol></article>)}
      </section>
      <MeasuredFigures />
      <section className="help-support"><Headphones size={20} /><div><strong>Χρειάζεστε ανθρώπινη βοήθεια;</strong><p>Ανοίξτε αίτημα υποστήριξης από Ρυθμίσεις → Πλάνο και υποστήριξη.</p></div><Link className="button button-primary" href="/settings">Υποστήριξη</Link></section>
    </main>
  );
}
