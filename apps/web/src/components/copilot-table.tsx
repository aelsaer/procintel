"use client";

import { type ReactNode, useState } from "react";
import Link from "next/link";
import { Download } from "lucide-react";
import { VerdictLabel } from "@/components/tender-verdict";
import type { AssistantTable, AssistantTableColumn, VerdictValue } from "@/lib/api";

const SHOWN_ROWS = 8;

type Row = Record<string, unknown>;

function numeric(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function cellText(column: AssistantTableColumn, value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  const number = numeric(value);
  switch (column.kind) {
    case "money":
      return number === null
        ? String(value)
        : new Intl.NumberFormat("el-GR", { style: "currency", currency: "EUR", maximumFractionDigits: 0 }).format(number);
    case "int":
      return number === null ? String(value) : new Intl.NumberFormat("el-GR").format(number);
    case "pct":
      return number === null ? String(value) : `${new Intl.NumberFormat("el-GR", { maximumFractionDigits: 1 }).format(number)}%`;
    case "date":
      return new Intl.DateTimeFormat("el-GR", { dateStyle: "medium" }).format(new Date(String(value)));
    default:
      return String(value);
  }
}

/** The row's link from a template such as "/companies/{entity_id}"; none when a value is missing. */
function rowHref(template: string, row: Row): string | null {
  let missing = false;
  const href = template.replace(/\{(\w+)\}/g, (_, key: string) => {
    const value = row[key];
    if (value === null || value === undefined || value === "") missing = true;
    return encodeURIComponent(String(value ?? ""));
  });
  return missing ? null : href;
}

function csvCell(column: AssistantTableColumn, value: unknown): string {
  if (value === null || value === undefined) return "";
  const number = numeric(value);
  // Greek spreadsheets read ";" between cells and "," as the decimal mark.
  const text = number !== null && column.kind !== "text" && column.kind !== "date"
    ? String(number).replace(".", ",")
    : String(value);
  return /[";\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

function downloadCsv(table: AssistantTable) {
  const lines = [
    table.columns.map((column) => csvCell({ ...column, kind: "text" }, column.label)).join(";"),
    ...table.rows.map((row) => table.columns.map((column) => csvCell(column, row[column.key])).join(";")),
  ];
  const blob = new Blob(["\uFEFF" + lines.join("\r\n")], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `${table.title.replace(/[^\p{L}\p{N}]+/gu, "-").replace(/^-|-$/g, "").slice(0, 80) || "procintel"}.csv`;
  anchor.click();
  URL.revokeObjectURL(url);
}

/** A table the assistant's tools returned: formatted cells, links to the app's pages, CSV. */
export function CopilotTable({ table }: { table: AssistantTable }) {
  const [expanded, setExpanded] = useState(false);
  const rows = expanded ? table.rows : table.rows.slice(0, SHOWN_ROWS);
  return (
    <figure className="copilot-table">
      <figcaption>
        <span>{table.title}</span>
        <button type="button" className="copilot-table-csv" onClick={() => downloadCsv(table)} aria-label={`Λήψη CSV: ${table.title}`}>
          <Download size={14} aria-hidden="true" /> CSV
        </button>
      </figcaption>
      <div className="copilot-table-scroll">
        <table>
          <thead>
            <tr>
              {table.columns.map((column) => (
                <th key={column.key} className={column.kind === "text" || column.kind === "verdict" ? undefined : "numeric"}>
                  {column.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => {
              const href = table.link ? rowHref(table.link.href, row) : null;
              return (
                <tr key={index}>
                  {table.columns.map((column) => {
                    const value = row[column.key];
                    let content: ReactNode = cellText(column, value);
                    if (column.kind === "verdict") {
                      content = value ? <VerdictLabel verdict={value as VerdictValue} /> : "—";
                    } else if (href && table.link?.key === column.key) {
                      content = <Link href={href}>{content}</Link>;
                    }
                    return (
                      <td key={column.key} className={column.kind === "text" || column.kind === "verdict" ? undefined : "numeric"}>
                        {content}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {table.rows.length > SHOWN_ROWS ? (
        <button type="button" className="copilot-table-more" onClick={() => setExpanded(!expanded)}>
          {expanded ? "Λιγότερες γραμμές" : `Όλες οι γραμμές (${table.rows.length})`}
        </button>
      ) : null}
    </figure>
  );
}
