import * as THREE from "three";
import { providerNodeId } from "../format";
import type { GNode } from "./graphData";

/** Small deterministic jitter from an id, so the layout is the same on every load. */
function hash01(id: string): number {
  let h = 2166136261;
  for (let i = 0; i < id.length; i++) h = Math.imul(h ^ id.charCodeAt(i), 16777619);
  return ((h >>> 0) % 10000) / 10000;
}

/** Consecutive slots turn by the golden angle, so the disc fills evenly whatever the count. */
const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5));
/** Distance of the first slot from the core, and how fast the spiral widens with each slot. */
const INNER_RADIUS = 620;
const SLOT_SPREAD = 120;
/** Depth range of the disc: a little relief, without anything in front of or behind the core. */
const DISC_DEPTH = 320;

/**
 * Where each provider settles: a "galactic disc" facing the default camera. Providers follow a
 * sunflower spiral around the core, one slot each, with a little depth for relief. Unlike a
 * sphere, nothing sits in front of or behind the core, so clusters stay separate on screen.
 *
 * A provider keeps its slot for as long as it's on the map, so a provider joining or leaving
 * doesn't move the others. The first build ranks them by downloads (biggest nearest the core);
 * later arrivals take the lowest free slot.
 */
export function providerAnchors(nodes: GNode[], slots: Map<string, number>): Map<string, THREE.Vector3> {
  const providers = nodes.filter((n) => n.kind === "provider").sort((a, b) => b.volume - a.volume);
  const present = new Set(providers.map((p) => p.id));
  for (const id of slots.keys()) if (!present.has(id)) slots.delete(id);
  const taken = new Set(slots.values());
  let free = 0;
  for (const p of providers) {
    if (slots.has(p.id)) continue;
    while (taken.has(free)) free++;
    slots.set(p.id, free);
    taken.add(free);
  }

  const anchors = new Map<string, THREE.Vector3>();
  for (const [id, slot] of slots) {
    const r = INNER_RADIUS + SLOT_SPREAD * Math.sqrt(slot + 0.5);
    const a = slot * GOLDEN_ANGLE;
    anchors.set(id, new THREE.Vector3(Math.cos(a) * r, Math.sin(a) * r, (hash01(id) - 0.5) * DISC_DEPTH));
  }
  return anchors;
}

/**
 * Soft spatial structure (a d3 force): providers ease toward their anchor; models
 * ease toward a point just outside their provider, so each family forms a petal
 * pointing away from the core. Organic, not a grid: the other forces still apply.
 */
export function clusterForce(cache: Map<string, GNode>, anchors: { current: Map<string, THREE.Vector3> }) {
  let nodes: GNode[] = [];
  const family = new Map<string, number>();
  const force = (alpha: number) => {
    for (const n of nodes) {
      if (n.x === undefined || n.y === undefined || n.z === undefined) continue;
      if (n.kind === "provider") {
        const a = anchors.current.get(n.id);
        if (!a) continue;
        const k = 0.05 * alpha;
        n.vx = (n.vx ?? 0) + (a.x - n.x) * k;
        n.vy = (n.vy ?? 0) + (a.y - n.y) * k;
        n.vz = (n.vz ?? 0) + (a.z - n.z) * k;
      } else if (n.kind === "model") {
        const p = cache.get(providerNodeId(n.provider!));
        if (!p || p.x === undefined || p.y === undefined || p.z === undefined) continue;
        const len = Math.hypot(p.x, p.y, p.z) || 1;
        const out = p.radius * 1.6 + 90 + Math.sqrt(family.get(n.provider!) ?? 1) * 22;
        const k = 0.025 * alpha;
        n.vx = (n.vx ?? 0) + (p.x + (p.x / len) * out - n.x) * k;
        n.vy = (n.vy ?? 0) + (p.y + (p.y / len) * out - n.y) * k;
        n.vz = (n.vz ?? 0) + (p.z + (p.z / len) * out - n.z) * k;
      }
    }
  };
  force.initialize = (ns: GNode[]) => {
    nodes = ns;
    family.clear();
    for (const n of ns) if (n.kind === "model") family.set(n.provider!, (family.get(n.provider!) ?? 0) + 1);
  };
  return force;
}
