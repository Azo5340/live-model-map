import { ALERT_STATUSES, CORE, fmt, isUnderrated, pct, plural, STATUS } from "../format";
import type { ModelEval } from "../types";
import type { GNode } from "./graphData";

/** What the quality view adds to a model's hover card; null in the status view. */
export type QualityTip = { models: Record<string, ModelEval> } | null;

/** How many of a provider's models its hover card lists (most downloaded first). */
const CARD_MODELS = 5;

const escapeHtml = (s: string) =>
  s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);

/** Hover tag: the name, and underneath only the key facts. */
const tag = (name: string, hue: string, lines: string[], extra = "") =>
  `<div class="net-tip"><div class="net-tip-name"><span class="net-tip-dot" style="background:${hue}"></span>${escapeHtml(name)}</div>` +
  lines.map((l) => `<div class="net-tip-sub">${l}</div>`).join("") +
  extra +
  `</div>`;

/** In the quality view, what the evaluation measured for a model. */
function qualityLine(e: ModelEval | undefined): string {
  if (!e?.quality) return "Reasoning not tested yet";
  if (!e.known) return "Reasoning: LMArena only";
  const parts = [`Known ${pct(e.known.k / e.known.n)}`];
  if (e.modified) parts.push(`new numbers ${pct(e.modified.k / e.modified.n)}`);
  if (e.harder) parts.push(`harder ${pct(e.harder.k / e.harder.n)}`);
  if (e.tokens != null) parts.push(`${fmt(e.tokens)} tokens/answer`);
  if (e.memorises) parts.push("drops on new numbers");
  else if (isUnderrated(e)) parts.push("underrated");
  return parts.join(" · ");
}

const alertLine = (s: GNode["status"]) =>
  ALERT_STATUSES.includes(s)
    ? `<span class="net-tip-alert" style="color:${STATUS[s].color}">${STATUS[s].label}</span>`
    : null;

/** A provider's card lists its top models, so they don't need tags piled on the map. */
function modelList(models: GNode[]): string {
  const top = models.slice(0, CARD_MODELS);
  const rows = top
    .map(
      (m) =>
        `<div class="net-tip-model"><span class="net-tip-model-name">${escapeHtml(m.name)}</span>` +
        `<span class="net-tip-model-n">${fmt(m.volume)}</span></div>`,
    )
    .join("");
  const rest = models.length - top.length;
  const more = rest > 0 ? `<div class="net-tip-more">+ ${rest} more · click to see all</div>` : "";
  return `<div class="net-tip-list">${rows}${more}</div>`;
}

/** The hover card of a node, as HTML. `familyOf` lists a provider's models, most downloaded first. */
export function tooltip(n: GNode, quality: QualityTip, familyOf: (provider: string) => GNode[]): string {
  if (n.kind === "engine") {
    return tag("Live Core", CORE, ["Checks every model every 15 min"]);
  }
  if (n.kind === "provider") {
    const alert = alertLine(n.status);
    return tag(
      n.name,
      n.hue,
      [`${plural(n.modelCount ?? 0, "model")} · ${fmt(n.volume)} downloads/day`, ...(alert ? [alert] : [])],
      modelList(familyOf(n.provider ?? n.name)),
    );
  }
  const m = n.model!;
  const lines = [`${escapeHtml(m.provider)} · ${fmt(m.usage.download_count_24h)} downloads/day`];
  if (quality) lines.push(escapeHtml(qualityLine(quality.models[m.id])));
  else {
    const alert = alertLine(n.status);
    if (alert) lines.push(alert);
    else if (m.metrics.elo_score != null) lines.push(`Elo ${fmt(m.metrics.elo_score)}`);
  }
  return tag(m.name, n.hue, lines);
}
