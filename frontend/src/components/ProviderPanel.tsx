import { useMemo } from "react";
import { fmt, initials, SEVERITY, STATUS, statusOf } from "../format";
import type { AIModel, Providers } from "../types";
import { CloseButton, StatTile, StatusPill } from "./ui";

/** Details for a provider: logo, overall status, totals and its models (clickable). */
export default function ProviderPanel({
  provider,
  models,
  providers,
  onSelect,
  onClose,
}: {
  provider: string;
  models: Map<string, AIModel>;
  providers: Providers;
  onSelect: (id: string) => void;
  onClose: () => void;
}) {
  const own = useMemo(
    () =>
      [...models.values()]
        .filter((m) => m.provider === provider)
        .sort((a, b) => (b.usage.download_count_24h ?? 0) - (a.usage.download_count_24h ?? 0)),
    [models, provider],
  );
  const worst = SEVERITY.find((s) => own.some((m) => statusOf(m) === s)) ?? "unknown";
  const downloads = own.reduce((sum, m) => sum + (m.usage.download_count_24h ?? 0), 0);
  const elo = own.map((m) => m.metrics.elo_score).filter((v): v is number => v != null);
  const avatar = providers[provider]?.avatar;

  return (
    <aside
      aria-labelledby="provider-panel-title"
      className="flex h-full w-full flex-col overflow-y-auto border-l border-white/5 bg-panel md:w-[380px]"
    >
      <header className="flex items-center gap-3 p-5 pb-4">
        {avatar ? (
          <img src={avatar} alt="" className="h-11 w-11 shrink-0 rounded-full bg-white object-cover" />
        ) : (
          <div className="grid h-11 w-11 shrink-0 place-items-center rounded-full bg-slate-800 text-sm font-semibold text-slate-300">
            {initials(provider)}
          </div>
        )}
        <div className="min-w-0 flex-1">
          <h2 id="provider-panel-title" className="truncate text-[21px] font-semibold leading-tight tracking-tight">
            {provider}
          </h2>
          <StatusPill status={worst} className="mt-1.5" />
        </div>
        <CloseButton onClick={onClose} className="self-start" />
      </header>

      <dl className="grid grid-cols-2 gap-2 px-5 pb-5 text-sm">
        <StatTile label="Models" value={String(own.length)} />
        <StatTile label="Downloads/day" value={fmt(downloads)} />
        {elo.length > 0 && <StatTile label="Best Elo" value={fmt(Math.max(...elo))} />}
      </dl>

      <section className="border-t border-white/10 px-5 py-4">
        <h3 className="eyebrow mb-2">Models</h3>
        <ul className="space-y-0.5">
          {own.map((m) => (
            <li key={m.id}>
              <button
                onClick={() => onSelect(m.id)}
                className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-sm hover:bg-white/5"
              >
                <span className="h-2 w-2 shrink-0 rounded-full" style={{ background: STATUS[statusOf(m)].color }} />
                <span className="min-w-0 flex-1 truncate">{m.name}</span>
                <span className="shrink-0 text-xs tabular-nums text-slate-400">{fmt(m.usage.download_count_24h)}</span>
              </button>
            </li>
          ))}
        </ul>
      </section>
    </aside>
  );
}
