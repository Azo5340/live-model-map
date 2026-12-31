import { fmt, METRICS, statusOf } from "../format";
import type { AIModel, EvalSummary, Metrics } from "../types";
import QualitySection from "./QualitySection";
import { CloseButton, StatTile, StatusPill } from "./ui";

/** Model details: name, status, the key numbers, and its reasoning scores. Nothing else. */
export default function SidePanel({
  model,
  evaluation,
  onClose,
}: {
  model: AIModel;
  evaluation: EvalSummary | null;
  onClose: () => void;
}) {
  const flagged = model.security?.issues.length ?? 0;
  const tiles: { label: string; value: string }[] = [
    ...(Object.keys(METRICS) as (keyof Metrics)[]).flatMap((k) => {
      const v = model.metrics[k];
      return v == null ? [] : [{ label: METRICS[k].label, value: METRICS[k].show(v) }];
    }),
    ...(model.usage.download_count_24h != null
      ? [{ label: "Downloads/day", value: fmt(model.usage.download_count_24h) }]
      : []),
    ...(model.security?.scanned ? [{ label: "Security scan", value: flagged ? `${flagged} flagged` : "Clean" }] : []),
  ];

  return (
    <aside
      aria-labelledby="model-panel-title"
      className="flex h-full w-full flex-col overflow-y-auto border-l border-white/10 bg-panel md:w-[360px]"
    >
      <header className="flex items-start gap-3 p-5 pb-4">
        <div className="min-w-0 flex-1">
          <h2 id="model-panel-title" className="truncate text-[21px] font-semibold leading-tight tracking-tight">
            {model.name}
          </h2>
          <p className="mt-0.5 text-sm text-slate-400">{model.provider}</p>
          <StatusPill status={statusOf(model)} title={model.status_detail ?? undefined} className="mt-3" />
        </div>
        <CloseButton onClick={onClose} />
      </header>

      <dl className="grid grid-cols-2 gap-2 px-5 pb-5 text-sm">
        {tiles.map((t) => (
          <StatTile key={t.label} label={t.label} value={t.value} />
        ))}
      </dl>

      {evaluation && <QualitySection evaluation={evaluation} modelId={model.id} />}
    </aside>
  );
}
