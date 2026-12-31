import { CORE, providerNodeId, SEVERITY, statusOf, volumeOf } from "../format";
import { familyHues, PLAIN } from "./logoHue";
import type { AIModel, ModelStatus, Providers } from "../types";

export interface GNode {
  id: string;
  kind: "engine" | "provider" | "model";
  name: string;
  provider?: string;
  model?: AIModel;
  avatar?: string | null;
  /** Downloads per day (model), or the sum over its models (provider). */
  volume: number;
  modelCount?: number;
  status: ModelStatus;
  /** Visual hierarchy: 0 = main, 1 = secondary, 2 = minor (by download rank within its kind). */
  tier: Tier;
  /** Family colour: a provider and all its models share one hue. */
  hue: string;
  /** One of the most downloaded models: always shows its name. */
  featured?: boolean;
  radius: number;
  // Filled in by the force simulation.
  x?: number;
  y?: number;
  z?: number;
  vx?: number;
  vy?: number;
  vz?: number;
  fx?: number;
  fy?: number;
  fz?: number;
}

export interface GLink {
  id: string;
  kind: "monitor" | "member" | "lineage";
  source: string | GNode;
  target: string | GNode;
  /** Activity of the source, 0 to 1 on a log scale of downloads (monitor links only). */
  activity: number;
}

/** Link ends are ids until the simulation swaps in the node objects. */
export const endId = (x: string | GNode) => (typeof x === "object" ? x.id : x);

export const ENGINE_ID = "__engine__";
export const ENGINE_RADIUS = 56;

export type Tier = 0 | 1 | 2;

/** How many of the most downloaded models are always named on the map. */
const FEATURED_MODELS = 12;

// Three sizes per kind instead of a continuous scale, so the hierarchy reads at a
// glance; the smallest provider size still keeps logos recognisable.
const TIER_RADIUS: Record<"provider" | "model", [number, number, number]> = {
  provider: [70, 52, 38],
  model: [28, 19, 13],
};

/** Main = top 15 % by downloads, secondary = next 35 %, minor = the rest. */
function tiers(volumes: Map<string, number>): Map<string, Tier> {
  const ranked = [...volumes.entries()].sort((a, b) => b[1] - a[1]);
  const out = new Map<string, Tier>();
  ranked.forEach(([id, v], i) => {
    const f = ranked.length > 1 ? i / (ranked.length - 1) : 0;
    out.set(id, v <= 0 ? 2 : f < 0.15 ? 0 : f < 0.5 ? 1 : 2);
  });
  return out;
}

/** A provider takes the most severe status among its models. */
function worst(statuses: ModelStatus[]): ModelStatus {
  for (const s of SEVERITY) if (statuses.includes(s)) return s;
  return "unknown";
}

/** Activity from download volume: 0 to 1, log scale. Drives pulse rate and stream width. */
function activityFor(volume: number, maxVolume: number): number {
  if (volume <= 0 || maxVolume <= 0) return 0;
  return Math.log10(1 + volume) / Math.log10(1 + maxVolume);
}

/** Changes only when nodes or links appear/disappear: drives full graph rebuilds. */
export function structureKey(models: Map<string, AIModel>): string {
  return [...models.values()]
    .map((m) => `${m.id}>${m.provider}>${m.parent_model_id ?? ""}`)
    .sort()
    .join("|");
}

/**
 * Builds the engine → provider → model hierarchy plus lineage links (base model → fine-tune).
 * Existing node and link objects are reused (and updated in place): the simulation keeps the
 * nodes' positions, and the 3D view matches both by identity, so it keeps their objects too.
 */
export function buildGraph(
  models: Map<string, AIModel>,
  providers: Providers,
  cache: Map<string, GNode>,
  linkCache: Map<string, GLink>,
): { nodes: GNode[]; links: GLink[] } {
  const byProvider = new Map<string, AIModel[]>();
  for (const m of models.values()) {
    byProvider.set(m.provider, [...(byProvider.get(m.provider) ?? []), m]);
  }

  const reuse = (id: string, fresh: GNode): GNode => {
    const old = cache.get(id);
    const node = old ? Object.assign(old, fresh, { x: old.x, y: old.y, z: old.z }) : fresh;
    cache.set(id, node);
    return node;
  };
  const link = (id: string, kind: GLink["kind"], source: string, target: string, activity = 0): GLink => {
    const old = linkCache.get(id);
    if (old) {
      old.activity = activity;
      return old;
    }
    const fresh: GLink = { id, kind, source, target, activity };
    linkCache.set(id, fresh);
    return fresh;
  };

  const engine = reuse(ENGINE_ID, {
    id: ENGINE_ID,
    kind: "engine",
    name: "Live Core",
    volume: 0,
    status: "operational",
    tier: 0,
    hue: CORE,
    radius: ENGINE_RADIUS,
    fx: 0,
    fy: 0,
    fz: 0,
  });

  const nodes: GNode[] = [engine];
  const links: GLink[] = [];
  const providerVolumes = [...byProvider.values()].map((ms) => ms.reduce((s, m) => s + (volumeOf(m) ?? 0), 0));
  const maxProviderVolume = Math.max(0, ...providerVolumes);
  const maxModelVolume = Math.max(0, ...[...models.values()].map((m) => volumeOf(m) ?? 0));
  const providerTier = tiers(new Map([...byProvider].map(([p, ms]) => [p, ms.reduce((s, m) => s + (volumeOf(m) ?? 0), 0)])));
  const modelTier = tiers(new Map([...models.values()].map((m) => [m.id, volumeOf(m) ?? 0])));
  // A family takes the colour of its provider's logo once it has loaded; white until then.
  const hueOf = (provider: string) => familyHues.get(provider) ?? PLAIN;
  const featured = new Set(
    [...models.values()]
      .sort((a, b) => (volumeOf(b) ?? 0) - (volumeOf(a) ?? 0))
      .slice(0, FEATURED_MODELS)
      .map((m) => m.id),
  );

  for (const [provider, ms] of byProvider) {
    const pid = providerNodeId(provider);
    const volume = ms.reduce((s, m) => s + (volumeOf(m) ?? 0), 0);
    nodes.push(
      reuse(pid, {
        id: pid,
        kind: "provider",
        name: provider,
        provider,
        avatar: providers[provider]?.avatar ?? null,
        volume,
        modelCount: ms.length,
        status: worst(ms.map(statusOf)),
        tier: providerTier.get(provider) ?? 2,
        hue: hueOf(provider),
        radius: TIER_RADIUS.provider[providerTier.get(provider) ?? 2],
      }),
    );
    links.push(link(`${pid}->engine`, "monitor", pid, ENGINE_ID, activityFor(volume, maxProviderVolume)));

    for (const m of ms) {
      const volumeM = volumeOf(m) ?? 0;
      nodes.push(
        reuse(m.id, {
          id: m.id,
          kind: "model",
          name: m.name,
          provider,
          model: m,
          volume: volumeM,
          status: statusOf(m),
          tier: modelTier.get(m.id) ?? 2,
          hue: hueOf(provider),
          featured: featured.has(m.id),
          radius: TIER_RADIUS.model[modelTier.get(m.id) ?? 2],
        }),
      );
      links.push(link(`${pid}->${m.id}`, "member", pid, m.id));
      // Every model is checked by the core too: it gets its own stream.
      links.push(link(`${m.id}->engine`, "monitor", m.id, ENGINE_ID, activityFor(volumeM, maxModelVolume)));
    }
  }

  for (const m of models.values()) {
    if (m.parent_model_id && models.has(m.parent_model_id)) {
      links.push(link(`${m.parent_model_id}=>${m.id}`, "lineage", m.parent_model_id, m.id));
    }
  }

  // Forget nodes and links that left the map.
  const liveNodes = new Set(nodes.map((n) => n.id));
  for (const id of cache.keys()) if (!liveNodes.has(id)) cache.delete(id);
  const liveLinks = new Set(links.map((l) => l.id));
  for (const id of linkCache.keys()) if (!liveLinks.has(id)) linkCache.delete(id);

  return { nodes, links };
}
