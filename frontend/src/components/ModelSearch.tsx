import { useId, useMemo, useState } from "react";
import { plural, providerNodeId, STATUS, statusOf } from "../format";
import type { AIModel } from "../types";

interface Result {
  id: string;
  name: string;
  detail: string;
  /** Status colour for a model; providers get a hollow ring. */
  color: string | null;
}

/**
 * Finds a model or provider by name and selects it the way a click on the map does, so every
 * node can be reached with a keyboard or a screen reader. Enter picks the first match.
 */
export default function ModelSearch({ models, onSelect }: { models: Map<string, AIModel>; onSelect: (id: string) => void }) {
  const [query, setQuery] = useState("");
  const inputId = useId();
  const listId = useId();
  const q = query.trim().toLowerCase();

  const results = useMemo((): Result[] => {
    if (!q) return [];
    const counts = new Map<string, number>();
    for (const m of models.values()) counts.set(m.provider, (counts.get(m.provider) ?? 0) + 1);
    const providerHits = [...counts]
      .filter(([p]) => p.toLowerCase().includes(q))
      .sort((a, b) => b[1] - a[1])
      .map(([p, n]) => ({ id: providerNodeId(p), name: p, detail: `Provider · ${plural(n, "model")}`, color: null }));
    const modelHits = [...models.values()]
      .filter((m) => m.name.toLowerCase().includes(q) || m.id.toLowerCase().includes(q))
      .sort((a, b) => (b.usage.download_count_24h ?? 0) - (a.usage.download_count_24h ?? 0))
      .map((m) => {
        const status = STATUS[statusOf(m)];
        return { id: m.id, name: m.name, detail: `${m.provider} · ${status.label}`, color: status.color };
      });
    return [...providerHits, ...modelHits];
  }, [q, models]);

  return (
    <div role="search" className="border-b border-white/10 p-3">
      <label htmlFor={inputId} className="eyebrow mb-1.5 block">
        Find a model or provider
      </label>
      <input
        id={inputId}
        type="search"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        onKeyDown={(e) => {
          if (e.key !== "Enter" || results.length === 0) return;
          // The opening panel focuses its Close button at once; without this the same Enter
          // would also press that button.
          e.preventDefault();
          onSelect(results[0].id);
        }}
        aria-controls={q ? listId : undefined}
        autoComplete="off"
        spellCheck={false}
        className="w-full rounded-lg border border-white/10 bg-black/30 px-2.5 py-1.5 text-sm text-slate-100 focus:border-white/30"
      />
      <p aria-live="polite" className="sr-only">
        {q ? `${results.length || "No"} ${results.length === 1 ? "match" : "matches"}` : ""}
      </p>
      {q && (
        <ul id={listId} className="mt-1.5 max-h-64 space-y-0.5 overflow-y-auto">
          {results.length === 0 && <li className="px-2 py-1.5 text-sm text-slate-400">No match</li>}
          {results.map((r) => (
            <li key={r.id}>
              <button
                onClick={() => onSelect(r.id)}
                className="flex w-full items-center gap-2 rounded-lg px-2 py-1 text-left hover:bg-white/5"
              >
                <span
                  aria-hidden="true"
                  className={`h-2 w-2 shrink-0 rounded-full ${r.color ? "" : "border border-slate-300"}`}
                  style={r.color ? { background: r.color } : undefined}
                />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm">{r.name}</span>
                  <span className="block truncate text-[11px] text-slate-400">{r.detail}</span>
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
