import { ALERT_STATUSES, BADGE, NO_DATA, QUALITY_RAMP, STATUS } from "../format";
import type { ModelStatus } from "../types";

/** The map's key: the quality scale and badges, or the statuses that get a ring with their counts. */
export default function MapLegend({
  mode,
  statusCounts,
}: {
  mode: "status" | "quality";
  statusCounts: Record<ModelStatus, number>;
}) {
  if (mode === "quality") {
    return (
      <div className="pointer-events-auto max-w-[10rem] rounded-lg border border-white/5 bg-panel/90 px-2.5 py-1.5 text-[11px] leading-snug sm:max-w-[13rem] sm:px-3 sm:py-2 sm:text-xs">
        <div className="mb-1 h-2 rounded-full" style={{ background: `linear-gradient(90deg, ${QUALITY_RAMP.join(", ")})` }} />
        <div className="flex justify-between gap-3 text-slate-400">
          <span>Weaker</span>
          <span>Stronger</span>
        </div>
        <div className="text-slate-400">Reasoning score</div>
        <div className="mt-1.5 flex items-center gap-2 text-slate-300">
          <span className="h-2.5 w-2.5 rounded-full" style={{ background: NO_DATA }} /> Not tested
        </div>
        <div className="flex items-center gap-2 text-slate-300">
          <span className="h-2.5 w-2.5 rounded-full border-2" style={{ borderColor: BADGE.underrated }} />
          Underrated
        </div>
        <div className="flex items-center gap-2 text-slate-300">
          <span className="h-2.5 w-2.5 rounded-full border-2" style={{ borderColor: BADGE.memorises }} />
          Drops on new numbers
        </div>
      </div>
    );
  }
  return (
    <div className="pointer-events-auto hidden w-[12rem] rounded-xl border border-white/10 bg-panel/90 px-3 py-2.5 text-xs sm:block">
      <p className="text-slate-400">Needs attention</p>
      {ALERT_STATUSES.map((k) => (
        <div key={k} className="flex items-center gap-2 py-0.5">
          <span className="h-2.5 w-2.5 rounded-full border-2" style={{ borderColor: STATUS[k].color }} />
          <span className="text-slate-300">{STATUS[k].label}</span>
          <span className="ml-auto pl-3 tabular-nums text-slate-400">{statusCounts[k]}</span>
        </div>
      ))}
    </div>
  );
}
