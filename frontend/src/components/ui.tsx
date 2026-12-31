import { STATUS } from "../format";
import type { ModelStatus } from "../types";

/** One number in a panel's stat grid; goes inside a <dl>. */
export function StatTile({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl border border-white/10 px-3 py-2.5">
      <dt className="text-[11px] text-slate-400">{label}</dt>
      <dd className="mt-0.5 text-[15px] font-semibold tabular-nums">{value}</dd>
    </div>
  );
}

export function StatusPill({ status, title, className = "" }: { status: ModelStatus; title?: string; className?: string }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border border-white/15 px-2.5 py-0.5 text-xs ${className}`}
      title={title}
    >
      <span className="h-1.5 w-1.5 rounded-full" style={{ background: STATUS[status].color }} />
      {STATUS[status].label}
    </span>
  );
}

/** The ✕ of a panel or dialog. It takes focus when the panel opens, so keyboard users land inside it. */
export function CloseButton({ onClick, className = "" }: { onClick: () => void; className?: string }) {
  return (
    <button autoFocus onClick={onClick} aria-label="Close" className={`text-slate-400 hover:text-white ${className}`}>
      ✕
    </button>
  );
}
