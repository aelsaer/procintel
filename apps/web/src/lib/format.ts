export function formatAmount(value: number | null | undefined, currency = "EUR"): string {
  if (value === null || value === undefined) return "—";
  return new Intl.NumberFormat("el-GR", { style: "currency", currency }).format(value);
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return "—";
  return new Intl.DateTimeFormat("el-GR", { dateStyle: "medium" }).format(new Date(value));
}

/** An absolute http(s) URL, or null — for links whose text came from crawled pages. */
export function externalHref(value: string | null | undefined): string | null {
  if (!value) return null;
  try {
    const url = new URL(value.trim());
    return url.protocol === "http:" || url.protocol === "https:" ? url.toString() : null;
  } catch {
    return null;
  }
}

/** "2026-12-01", "2026-12-31" → "01/12/2026 – 31/12/2026"; "όλες οι ημερομηνίες" when both are empty. */
export function periodLabel(from: string | null | undefined, to: string | null | undefined): string {
  const day = (value: string | null | undefined) => {
    if (!value) return null;
    const [year, month, date] = value.slice(0, 10).split("-");
    return date && month && year ? `${date}/${month}/${year}` : value;
  };
  const start = day(from);
  const end = day(to);
  if (start && end) return `${start} – ${end}`;
  if (start) return `από ${start}`;
  if (end) return `έως ${end}`;
  return "όλες οι ημερομηνίες";
}
