"use client";

import { useDeferredValue, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { SearchIcon } from "lucide-react";

import { get, qs } from "@/lib/api";
import { fmtDateIST } from "@/lib/format";
import type { Instrument } from "@/lib/types";
import { ErrorPanel } from "./panels";

const EXCHANGES = ["", "NSE", "NFO", "BSE", "BFO", "MCX", "CDS", "NCDEX"];

/** Searches the locally stored official instrument master (no broker call, no rate-limit cost). */
export function InstrumentSearch({
  onSelect,
  placeholder = "Search instrument master (symbol or name)…",
  defaultExchange = "",
}: {
  onSelect: (i: Instrument) => void;
  placeholder?: string;
  defaultExchange?: string;
}) {
  const [q, setQ] = useState("");
  const [exch, setExch] = useState(defaultExchange);
  const [open, setOpen] = useState(false);
  const dq = useDeferredValue(q.trim());
  const enabled = dq.length >= 2;
  const res = useQuery({
    queryKey: ["instruments", "search", dq, exch],
    queryFn: ({ signal }) =>
      get<Instrument[]>(`/api/instruments/search${qs({ q: dq, exch_seg: exch || undefined, limit: 30 })}`, signal),
    enabled,
    staleTime: 60_000,
  });

  return (
    <div className="relative w-full max-w-xl">
      <div className="flex gap-1.5">
        <select
          aria-label="Exchange"
          value={exch}
          onChange={(e) => setExch(e.target.value)}
          className="h-8 rounded-md border border-input bg-background px-1.5 text-xs"
        >
          {EXCHANGES.map((e) => (
            <option key={e} value={e}>
              {e || "All"}
            </option>
          ))}
        </select>
        <div className="relative flex-1">
          <SearchIcon className="pointer-events-none absolute top-2 left-2 size-4 text-muted-foreground" />
          <input
            value={q}
            onChange={(e) => {
              setQ(e.target.value);
              setOpen(true);
            }}
            onFocus={() => setOpen(true)}
            onBlur={() => setTimeout(() => setOpen(false), 150)}
            onKeyDown={(e) => e.key === "Escape" && setOpen(false)}
            placeholder={placeholder}
            className="h-8 w-full rounded-md border border-input bg-transparent pr-2 pl-8 text-sm outline-none focus:border-ring"
          />
        </div>
      </div>
      {open && enabled ? (
        <div className="absolute z-30 mt-1 max-h-80 w-full overflow-auto rounded-md border border-border bg-popover shadow-xl">
          {res.error ? (
            <div className="p-2">
              <ErrorPanel error={res.error} />
            </div>
          ) : res.isFetching && !res.data ? (
            <div className="p-2 text-xs text-muted-foreground">Searching…</div>
          ) : res.data && res.data.length === 0 ? (
            <div className="p-2 text-xs text-muted-foreground">No matching instruments in the master.</div>
          ) : (
            (res.data ?? []).map((i) => (
              <button
                key={`${i.exch_seg}:${i.token}`}
                type="button"
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => {
                  onSelect(i);
                  setOpen(false);
                  setQ("");
                }}
                className="flex w-full items-center justify-between gap-2 px-2 py-1.5 text-left text-xs hover:bg-accent"
              >
                <span className="flex flex-col">
                  <span className="font-medium">{i.symbol}</span>
                  <span className="text-muted-foreground">
                    {i.name} · {i.instrument_type || "EQ/other"}
                    {i.expiry ? ` · ${fmtDateIST(i.expiry)}` : ""}
                  </span>
                </span>
                <span className="text-right text-muted-foreground">
                  <span className="block">{i.exch_seg}</span>
                  <span className="num block">lot {i.lot_size}</span>
                </span>
              </button>
            ))
          )}
        </div>
      ) : null}
    </div>
  );
}
