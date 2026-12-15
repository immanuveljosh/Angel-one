"use client";

import { useMemo, useState } from "react";
import { ArrowDownIcon, ArrowUpIcon } from "lucide-react";

import { Checkbox } from "@/components/ui/checkbox";
import { display, fmtNum, signClass, toNum } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { BrokerRow } from "@/lib/types";

export interface Column {
  key: string;
  label: string;
  numeric?: boolean;
  signed?: boolean;
  render?: (row: BrokerRow) => React.ReactNode;
}

/**
 * Table for broker-returned rows. Shows exactly the fields SmartAPI returned: preferred columns
 * first, and with "All fields" every key present in the response. Missing values render as "—".
 */
export function BrokerTable({
  rows,
  columns,
  filterKeys = [],
  empty = "No rows returned by the broker.",
  rowKey,
  actions,
}: {
  rows: BrokerRow[];
  columns: Column[];
  filterKeys?: string[];
  empty?: string;
  rowKey?: (row: BrokerRow, i: number) => string;
  actions?: (row: BrokerRow) => React.ReactNode;
}) {
  const [showAll, setShowAll] = useState(false);
  const [filter, setFilter] = useState("");
  const [sort, setSort] = useState<{ key: string; dir: 1 | -1 } | null>(null);

  const cols = useMemo<Column[]>(() => {
    if (!showAll) return columns;
    const known = new Set(columns.map((c) => c.key));
    const extra = new Set<string>();
    for (const r of rows) for (const k of Object.keys(r)) if (!known.has(k)) extra.add(k);
    return [...columns, ...[...extra].sort().map((k) => ({ key: k, label: k }))];
  }, [showAll, columns, rows]);

  const view = useMemo(() => {
    const f = filter.trim().toLowerCase();
    let out = f
      ? rows.filter((r) => filterKeys.some((k) => String(r[k] ?? "").toLowerCase().includes(f)))
      : [...rows];
    if (sort) {
      out = out.sort((a, b) => {
        const av = a[sort.key];
        const bv = b[sort.key];
        const an = toNum(av);
        const bn = toNum(bv);
        if (an !== null && bn !== null) return (an - bn) * sort.dir;
        return String(av ?? "").localeCompare(String(bv ?? "")) * sort.dir;
      });
    }
    return out;
  }, [rows, filter, filterKeys, sort]);

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-3 text-xs">
        {filterKeys.length ? (
          <input
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            placeholder="Filter…"
            className="h-7 w-48 rounded-md border border-input bg-transparent px-2 text-xs outline-none focus:border-ring"
          />
        ) : null}
        <label className="flex items-center gap-1.5 text-muted-foreground">
          <Checkbox checked={showAll} onCheckedChange={(v) => setShowAll(Boolean(v))} /> All fields returned by broker
        </label>
        <span className="text-muted-foreground">
          {view.length} of {rows.length} rows
        </span>
      </div>
      <div className="overflow-auto rounded-md border border-border">
        <table className="w-full border-collapse text-xs">
          <thead className="sticky top-0 bg-muted/60 backdrop-blur">
            <tr>
              {cols.map((c) => (
                <th
                  key={c.key}
                  onClick={() =>
                    setSort((s) => (s?.key === c.key ? (s.dir === 1 ? { key: c.key, dir: -1 } : null) : { key: c.key, dir: 1 }))
                  }
                  className={cn(
                    "cursor-pointer px-2 py-1.5 font-medium whitespace-nowrap text-muted-foreground select-none hover:text-foreground",
                    c.numeric ? "text-right" : "text-left",
                  )}
                >
                  <span className="inline-flex items-center gap-0.5">
                    {c.label}
                    {sort?.key === c.key ? sort.dir === 1 ? <ArrowUpIcon className="size-3" /> : <ArrowDownIcon className="size-3" /> : null}
                  </span>
                </th>
              ))}
              {actions ? <th className="px-2 py-1.5" /> : null}
            </tr>
          </thead>
          <tbody>
            {view.length === 0 ? (
              <tr>
                <td colSpan={cols.length + (actions ? 1 : 0)} className="px-2 py-6 text-center text-muted-foreground">
                  {empty}
                </td>
              </tr>
            ) : (
              view.map((r, i) => (
                <tr key={rowKey ? rowKey(r, i) : i} className="border-t border-border hover:bg-muted/30">
                  {cols.map((c) => (
                    <td
                      key={c.key}
                      className={cn(
                        "px-2 py-1 whitespace-nowrap",
                        c.numeric && "num text-right",
                        c.signed && signClass(r[c.key]),
                      )}
                    >
                      {c.render ? c.render(r) : c.numeric ? fmtNum(r[c.key]) : display(r[c.key])}
                    </td>
                  ))}
                  {actions ? <td className="px-2 py-1 text-right whitespace-nowrap">{actions(r)}</td> : null}
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/** Normalise SmartAPI list payloads (data may be null when there are no rows). */
export function asRows(data: unknown): BrokerRow[] {
  if (Array.isArray(data)) return data.filter((r): r is BrokerRow => !!r && typeof r === "object");
  return [];
}
