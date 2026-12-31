import { BADGE, isUnderrated, pct, signed } from "../format";
import type { EvalScore, EvalSummary } from "../types";

const score = (s: EvalScore) => `${pct(s.k / s.n)}  (${pct(s.lo)}–${pct(s.hi)})`;
/** A value and its 95% margin of error; "to" because either end can be negative. */
const range = (value: number, lo: number, hi: number, unit = "") =>
  `${signed(Math.round(value))}${unit}  (${signed(Math.round(lo))} to ${signed(Math.round(hi))})`;

/** The model panel's reasoning scores. Explanations live in the "How it's measured" dialog. */
export default function QualitySection({ evaluation, modelId }: { evaluation: EvalSummary; modelId: string }) {
  const e = evaluation.models[modelId];
  const underrated = isUnderrated(e);
  const beaten = (e?.beats ?? []).map((id) => evaluation.names[id] ?? id);
  const asked = [e?.known, e?.modified, e?.harder].reduce((n, s) => n + (s?.n ?? 0), 0);
  const quality = e?.quality;
  return (
    <section className="border-t border-white/10 px-5 py-4 text-sm">
      <h3 className="eyebrow mb-2.5">Reasoning</h3>
      {!e?.known ? (
        <p className="text-slate-400">Not tested yet</p>
      ) : (
        <dl className="space-y-1.5">
          <Row label="Known problems" value={score(e.known)} />
          {e.modified && <Row label="New numbers" value={score(e.modified)} />}
          {e.drop && <Row label="Drop" value={range(100 * e.drop.mean, 100 * e.drop.lo, 100 * e.drop.hi, " pts")} />}
          {e.harder && <Row label="Harder versions" value={score(e.harder)} />}
          {e.tokens != null && <Row label="Tokens per answer" value={`${e.tokens.toLocaleString("en-US")} (median)`} />}
          {e.truncated > 0 && <Row label="Ran out of room" value={`${e.truncated} of ${asked} answers`} />}
          {e.claimed_gsm8k != null && <Row label="Authors claim" value={pct(e.claimed_gsm8k)} />}
          {quality && (
            <Row
              label="Score"
              value={
                quality.lo != null && quality.hi != null
                  ? range(quality.value, quality.lo, quality.hi)
                  : signed(Math.round(quality.value))
              }
            />
          )}
        </dl>
      )}
      {(e?.memorises || underrated) && (
        <div className="mt-3 flex gap-2 text-xs">
          {e?.memorises && <Flag color={BADGE.memorises}>Drops on new numbers</Flag>}
          {underrated && <Flag color={BADGE.underrated}>Underrated</Flag>}
        </div>
      )}
      {beaten.length > 0 && (
        <p className="mt-2 text-xs text-slate-400">
          Clearly beats {beaten.join(", ")}, downloaded at least 10× more.
        </p>
      )}
    </section>
  );
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex justify-between gap-3">
      <dt className="text-slate-400">{label}</dt>
      <dd className="whitespace-pre text-right tabular-nums text-slate-100">{value}</dd>
    </div>
  );
}

function Flag({ color, children }: { color: string; children: string }) {
  return (
    <span className="inline-flex items-center rounded-full border px-2.5 py-0.5" style={{ borderColor: color, color }}>
      {children}
    </span>
  );
}
