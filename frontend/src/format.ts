import type { AIModel, Metrics, ModelEval, ModelStatus } from "./types";

/**
 * White on black: the map is a monochrome star chart. Colour only appears where it carries
 * meaning (a model that needs attention, a model that drops on new numbers).
 */
export const THEME = {
  background: "#050505",
  text: "#F5F5F5",
  muted: "#8F8F8F",
} as const;

/** The core and the light that flows into it. */
export const CORE = "#FFFFFF";

// Statuses don't colour the map; they show as a ring only where something needs attention.
export const STATUS: Record<ModelStatus, { color: string; label: string }> = {
  operational: { color: "#7CC6A4", label: "Operational" },
  degraded: { color: "#E8B04A", label: "Degraded" },
  down: { color: "#E5624E", label: "Down" },
  security_incident: { color: "#D978B5", label: "Security incident" },
  unknown: { color: "#8C7E76", label: "Unknown" },
};

/** Statuses from worst to best: a group of models shows its worst one. */
export const SEVERITY: ModelStatus[] = ["security_incident", "down", "degraded", "operational", "unknown"];

/** Statuses that get a ring on the map. */
export const ALERT_STATUSES: ModelStatus[] = ["degraded", "down", "security_incident"];

/** Quality view: models without a quality score, and the two badges. */
export const NO_DATA = "#333333";
export const BADGE = { underrated: "#FFFFFF", memorises: "#E8B04A" } as const;

/**
 * Quality colour scale: three greys rising in lightness, so weaker and stronger stay apart in
 * greyscale too, and none of the status colours is used.
 */
export const QUALITY_RAMP = ["#6B6B6B", "#B3B3B3", "#FFFFFF"] as const;

export function qualityColor(value: number, min: number, max: number): string {
  const t = max > min ? Math.min(1, Math.max(0, (value - min) / (max - min))) : 0.5;
  const seg = t < 0.5 ? 0 : 1;
  const local = seg === 0 ? t * 2 : (t - 0.5) * 2;
  const from = parseInt(QUALITY_RAMP[seg].slice(1), 16);
  const to = parseInt(QUALITY_RAMP[seg + 1].slice(1), 16);
  const mix = (shift: number) => Math.round(((from >> shift) & 255) * (1 - local) + ((to >> shift) & 255) * local);
  return `#${[16, 8, 0].map((s) => mix(s).toString(16).padStart(2, "0")).join("")}`;
}

/** A model that clearly out-reasons one downloaded at least 10× more (decided by the evaluation). */
export const isUnderrated = (e: ModelEval | undefined): boolean => e?.underrated === true;

/** 0.893 → "89%". */
export const pct = (x: number) => `${Math.round(100 * x)}%`;

/**
 * 95% margin of error for k right answers out of n (Wilson interval), the same formula the
 * evaluation uses for every score.
 */
export function wilson(k: number, n: number, z = 1.96): [number, number] {
  if (n === 0) return [0, 1];
  const p = k / n;
  const d = 1 + (z * z) / n;
  const centre = (p + (z * z) / (2 * n)) / d;
  const half = (z * Math.sqrt((p * (1 - p)) / n + (z * z) / (4 * n * n))) / d;
  return [Math.max(0, centre - half), Math.min(1, centre + half)];
}

export const statusOf = (m: AIModel): ModelStatus => m.status ?? "unknown";

/** Usage volume: daily downloads. */
export const volumeOf = (m: AIModel): number | null => m.usage.download_count_24h;

/** Map node ids of providers: "provider:<name>". Model ids are Hugging Face repo ids. */
const PROVIDER_PREFIX = "provider:";
export const providerNodeId = (provider: string) => `${PROVIDER_PREFIX}${provider}`;
export const providerOfNodeId = (id: string): string | null =>
  id.startsWith(PROVIDER_PREFIX) ? id.slice(PROVIDER_PREFIX.length) : null;

/** "OpenAI" → "OP": stands in for a provider without a logo. */
export const initials = (name: string) => name.replace(/[^A-Za-z0-9]/g, "").slice(0, 2).toUpperCase() || "?";

/** plural(1, "model") → "1 model", plural(3, "model") → "3 models". */
export const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** The model panel's numbers: a label and how to show the value. */
export const METRICS: Record<keyof Metrics, { label: string; show: (v: number) => string }> = {
  cost_per_1k_tokens: { label: "Price per 1k tokens", show: (v) => `$${fmt(v, 4)}` },
  context_window: { label: "Context window", show: (v) => `${fmt(v)} tokens` },
  elo_score: { label: "Elo (LMArena)", show: (v) => fmt(v) },
  availability_pct: { label: "Availability, last 30 min", show: (v) => `${fmt(v, 1)}%` },
};

/** "3 min ago", "2 h ago"… */
export function ago(iso: string, now = Date.now()): string {
  const s = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000));
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

export function fmt(n: number | null | undefined, digits = 0): string {
  if (n == null) return "—";
  if (Math.abs(n) >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (Math.abs(n) >= 10_000) return `${(n / 1000).toFixed(0)}k`;
  return n.toLocaleString("en-US", { maximumFractionDigits: digits });
}

/** Like fmt, with a true minus sign so negative numbers read clearly in ranges, and never "-0". */
export const signed = (n: number) => (n < 0 ? `−${fmt(-n)}` : fmt(Math.abs(n)));
