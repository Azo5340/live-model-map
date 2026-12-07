import { forceCollide } from "d3-force-3d";
import { forwardRef, memo, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from "react";
import ForceGraph3D, { type ForceGraphMethods } from "react-force-graph-3d";
import * as THREE from "three";
import { UnrealBloomPass } from "three/examples/jsm/postprocessing/UnrealBloomPass.js";
import { CSS2DRenderer } from "three/examples/jsm/renderers/CSS2DRenderer.js";
import { ALERT_STATUSES, fmt, CORE, isUnderrated, NO_DATA, pct, qualityColor, STATUS, THEME, underratedThreshold } from "../format";
import type { AIModel, EvalSummary, ModelEval, Providers } from "../types";
import { buildGraph, ENGINE_ID, ENGINE_RADIUS, structureKey, type GLink, type GNode } from "./graphData";
import {
  animateNode,
  createEngine,
  createModel,
  createProvider,
  createStream,
  disposeNode,
  kick,
  placeStream,
  pulseHead,
  ResourcePool,
  setFocus,
  setBadge,
  setStatus,
  setTagHue,
  setTint,
  setStreamColor,
  setStreamState,
  type NodeAnim,
} from "./objects";
import { createSpace } from "./space";

export interface Network3DHandle {
  resetCamera: () => void;
}

interface Props {
  models: Map<string, AIModel>;
  providers: Providers;
  selectedId: string | null;
  flashes: Record<string, "new" | "updated">;
  onSelect: (id: string) => void;
  /** Back to the global view (clear the selection). */
  onClear: () => void;
  reducedMotion: boolean;
  /** Node colors: live status (default) or measured reasoning quality. */
  colorMode: "status" | "quality";
  evaluation: EvalSummary | null;
  /** The browser took the 3D context away (true) or gave it back (false). */
  onContextLost?: (lost: boolean) => void;
}

const BACKGROUND = THEME.background;
/** Smallest network size (scene units) worth framing; below it the layout hasn't spread yet. */
const MIN_FIT_EXTENT = 900;
/** Full sharpness on Retina screens (2×); the adaptive quality below lowers it if the GPU struggles. */
const MAX_PIXEL_RATIO = 2;
/** The first seconds are the layout settling (heavy and temporary): frame rate isn't judged then. */
const QUALITY_GRACE_MS = 8000;
/** Above this frame rate (three 2 s windows in a row) a lowered quality steps back up. */
const GOOD_FPS = 45;
/** How long the mouse must stay on a node before its sub-models are named and the rest dims. */
const HOVER_DWELL_MS = 450;
/** A press and release this close together (px) is a click, not a camera drag. */
const CLICK_TOLERANCE = 6;
/** Below this frame rate (measured over 2 s) the view steps its quality down: a slowly turning
 *  map still reads as smooth at 30, so sharpness isn't given up before that. */
const MIN_FPS = 30;

/** Small deterministic jitter from an id, so the layout is the same on every load. */
function hash01(id: string): number {
  let h = 2166136261;
  for (let i = 0; i < id.length; i++) h = Math.imul(h ^ id.charCodeAt(i), 16777619);
  return ((h >>> 0) % 10000) / 10000;
}

/**
 * Where each provider settles: a "galactic disc" facing the default camera.
 * Providers follow a sunflower spiral over an annulus around the core (biggest
 * nearest the center), with a little depth for relief. Unlike a sphere, nothing
 * sits in front of or behind the core, so clusters stay separate on screen.
 */
function providerAnchors(nodes: GNode[]): Map<string, THREE.Vector3> {
  const providers = nodes.filter((n) => n.kind === "provider").sort((a, b) => b.volume - a.volume);
  const anchors = new Map<string, THREE.Vector3>();
  const golden = Math.PI * (3 - Math.sqrt(5));
  const inner = 620;
  const outer = 620 + 120 * Math.sqrt(providers.length);
  providers.forEach((p, i) => {
    const r = inner + (outer - inner) * Math.sqrt((i + 0.5) / providers.length);
    const a = i * golden;
    const depth = (hash01(p.id) - 0.5) * 320;
    anchors.set(p.id, new THREE.Vector3(Math.cos(a) * r, Math.sin(a) * r, depth));
  });
  return anchors;
}

/**
 * Soft spatial structure (a d3 force): providers ease toward their anchor; models
 * ease toward a point just outside their provider, so each family forms a petal
 * pointing away from the core. Organic, not a grid: the other forces still apply.
 */
function clusterForce(cache: Map<string, GNode>, anchors: { current: Map<string, THREE.Vector3> }) {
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
        const p = cache.get(`provider:${n.provider}`);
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

// Thin connection lines: secondary ones barely visible (5-15 %), turquoise when in focus.
const LINE = {
  // Lines take their family's hue; the lit (focused) ones turn gold.
  member: { opacity: 0.12 },
  lineage: { opacity: 0.14 },
  lit: { color: CORE, opacity: 0.6 },
  dim: 0.02,
};

const escapeHtml = (s: string) =>
  s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);

type QualityTip = { models: Record<string, ModelEval>; threshold: number } | null;

/** Hover tag: the name, and underneath only the key facts. */
const tag = (name: string, hue: string, lines: string[], extra = "") =>
  `<div class="net-tip"><div class="net-tip-name"><span class="net-tip-dot" style="background:${hue}"></span>${escapeHtml(name)}</div>` +
  lines.map((l) => `<div class="net-tip-sub">${l}</div>`).join("") +
  extra +
  `</div>`;

/** In the quality view, what the evaluation measured for a model. */
function qualityLine(e: ModelEval | undefined, threshold: number): string {
  if (!e?.quality) return "Reasoning not tested yet";
  if (!e.known) return "Reasoning: LMArena only";
  const parts = [`Known ${pct(e.known.k / e.known.n)}`];
  if (e.modified) parts.push(`new numbers ${pct(e.modified.k / e.modified.n)}`);
  if (e.memorises) parts.push("drops on new numbers");
  else if (isUnderrated(e, threshold)) parts.push("underrated");
  return parts.join(" · ");
}

const alertLine = (s: GNode["status"]) =>
  ALERT_STATUSES.includes(s)
    ? `<span class="net-tip-alert" style="color:${STATUS[s].color}">${STATUS[s].label}</span>`
    : null;

/** How many of a company's models its hover card lists (most downloaded first). */
const CARD_MODELS = 5;

/** A company's card lists its top models, so they don't need tags piled on the map. */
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

function tooltip(n: GNode, quality: QualityTip, familyOf: (provider: string) => GNode[]): string {
  if (n.kind === "engine") {
    return tag("Live Core", CORE, ["Checks every model every 15 min"]);
  }
  if (n.kind === "provider") {
    const count = n.modelCount ?? 0;
    return tag(
      n.name,
      n.hue,
      [
        `${count} model${count === 1 ? "" : "s"} · ${fmt(n.volume)} downloads/day`,
        ...[alertLine(n.status)].filter((x): x is string => !!x),
      ],
      modelList(familyOf(n.provider ?? n.name)),
    );
  }
  const m = n.model!;
  const lines = [`${escapeHtml(m.provider)} · ${fmt(m.usage.download_count_24h)} downloads/day`];
  if (quality) lines.push(escapeHtml(qualityLine(quality.models[m.id], quality.threshold)));
  else {
    const alert = alertLine(n.status);
    if (alert) lines.push(alert);
    else if (m.metrics.elo_score != null) lines.push(`Elo ${fmt(m.metrics.elo_score)}`);
  }
  return tag(m.name, n.hue, lines);
}

const Network3D = forwardRef<Network3DHandle, Props>(function Network3D(
  { models, providers, selectedId, flashes, onSelect, onClear, reducedMotion, colorMode, evaluation, onContextLost },
  ref,
) {
  const fgRef = useRef<ForceGraphMethods<GNode, GLink> | undefined>(undefined);
  // Name tags are HTML laid over the canvas (crisp, outside the bloom); they never take the mouse.
  const extraRenderers = useMemo(() => {
    const css = new CSS2DRenderer();
    css.domElement.style.pointerEvents = "none";
    // The renderer gives each tag a z-index by depth (up to hundreds). Keep those inside this
    // layer, so the hover card (z-index 10, a sibling) always draws above every tag.
    css.domElement.style.zIndex = "1";
    return [css];
  }, []);
  const containerRef = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  // Hover is tracked in a ref, not state: re-rendering on every hover made the graph
  // re-process all nodes and links, which is what made camera moves stutter.
  const hoveredRef = useRef<GNode | null>(null);
  // 3D labels are drawn into canvases once, so wait for the fonts (max 2 s) before building the scene.
  const [fontReady, setFontReady] = useState(false);
  useEffect(() => {
    const timeout = new Promise((r) => setTimeout(r, 2000));
    Promise.race([Promise.all([document.fonts.load('650 48px "Manrope Variable"'), document.fonts.load('500 48px "Manrope Variable"')]), timeout])
      .catch(() => {})
      .finally(() => setFontReady(true));
  }, []);
  const pool = useMemo(() => new ResourcePool(), []);
  const cache = useRef(new Map<string, GNode>()).current;
  const objects = useRef(new Map<string, THREE.Group>()).current;
  const flows = useRef(new Map<string, { mesh: THREE.Mesh; link: GLink; head: number }>()).current;
  const fitted = useRef(false);
  const spaceRef = useRef<ReturnType<typeof createSpace> | null>(null);
  const rendererRef = useRef<THREE.WebGLRenderer | null>(null);
  const bloomRef = useRef<UnrealBloomPass | null>(null);
  const composerRef = useRef<{ setPixelRatio: (r: number) => void } | null>(null);
  // Adaptive quality: 0 = full; each step down trades looks for frame rate on slower machines.
  const quality = useRef(0);
  const motion = !reducedMotion;

  // Rebuild the graph only when nodes/links appear or disappear; node objects
  // are reused so positions survive and new nodes grow in smoothly.
  const key = structureKey(models);
  const providerKey = JSON.stringify(Object.entries(providers).map(([k, v]) => [k, v.avatar]));
  const graph = useMemo(
    () => buildGraph(models, providers, cache),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [key, providerKey],
  );

  // Provider anchors and direct relations, recomputed only when the structure changes.
  const anchors = useRef(new Map<string, THREE.Vector3>());
  anchors.current = useMemo(() => providerAnchors(graph.nodes), [graph]);
  const neighbors = useMemo(() => {
    const map = new Map<string, Set<string>>();
    const add = (a: string, b: string) => map.set(a, (map.get(a) ?? new Set()).add(b));
    for (const l of graph.links) {
      if (l.kind === "monitor") continue; // everything talks to the core; that's not a "direct" relation
      const a = typeof l.source === "object" ? l.source.id : l.source;
      const b = typeof l.target === "object" ? l.target.id : l.target;
      add(a, b);
      add(b, a);
    }
    return map;
  }, [graph]);

  // Every poll: refresh sizes and statuses in place, without touching the layout.
  useEffect(() => {
    buildGraph(models, providers, cache);
    for (const n of cache.values()) {
      const anim = objects.get(n.id)?.userData.anim as NodeAnim | undefined;
      if (!anim) continue;
      anim.radius = n.radius;
      setStatus(pool, anim, n.status);
    }
    for (const { mesh, link } of flows.values()) {
      setStreamColor(mesh, cache.get(endId(link.source))?.hue ?? CORE);
    }
  }, [models, providers, cache, objects, flows, pool]);

  // Quality view: model orbs colored by measured quality (grey when untested), with badges.
  // Runs after the status refresh above, and only recolors materials: the graph isn't rebuilt.
  useEffect(() => {
    const quality = colorMode === "quality" && evaluation ? evaluation.models : null;
    const values = quality ? Object.values(quality).flatMap((e) => (e.quality ? [e.quality.value] : [])) : [];
    const min = Math.min(...values);
    const max = Math.max(...values);
    const threshold = quality ? underratedThreshold(quality) : Infinity;
    for (const n of cache.values()) {
      if (n.kind !== "model") continue;
      const anim = objects.get(n.id)?.userData.anim as NodeAnim | undefined;
      if (!anim) continue;
      if (!quality) {
        setTint(anim, n.hue);
        setBadge(pool, anim, null);
        continue;
      }
      const e = quality[n.id];
      setTint(anim, e?.quality ? qualityColor(e.quality.value, min, max) : NO_DATA);
      setBadge(pool, anim, e?.memorises ? "memorises" : isUnderrated(e, threshold) ? "underrated" : null);
    }
  }, [colorMode, evaluation, models, cache, objects, pool]);

  // The tooltip reads the colour mode from a ref, so switching modes doesn't re-process the graph.
  const qualityTipRef = useRef<QualityTip>(null);
  qualityTipRef.current =
    colorMode === "quality" && evaluation
      ? { models: evaluation.models, threshold: underratedThreshold(evaluation.models) }
      : null;
  const familyOf = useCallback(
    (provider: string) =>
      [...cache.values()].filter((m) => m.kind === "model" && m.provider === provider).sort((a, b) => b.volume - a.volume),
    [cache],
  );
  const nodeLabel = useCallback((n: GNode) => tooltip(n, qualityTipRef.current, familyOf), [familyOf]);

  // Label placement, like a map: the most important tags are kept (core, then the focused
  // node's family, then by downloads) and a tag that would overlap one already placed fades out.
  // Runs every 300 ms (the view moves) and right after a focus change (new tags appear).
  const placeTags = useCallback(() => {
    const tags: { el: HTMLElement; priority: number }[] = [];
    for (const [nodeId, group] of objects) {
      const anim = group.userData.anim as NodeAnim | undefined;
      const label = anim?.label as (THREE.Object3D & { element?: HTMLElement }) | undefined;
      if (!anim || !label?.element || !label.visible || label.element.style.display === "none") continue;
      if (label.element.classList.contains("is-hovered")) continue; // hidden: the hover card names it
      const n = cache.get(nodeId);
      const focus = anim.fadeTarget === 1 && !anim.labelAlways ? 1e12 : 0;
      const priority = nodeId === ENGINE_ID ? 1e15 : focus + (n?.volume ?? 0) * (n?.kind === "provider" ? 2 : 1);
      tags.push({ el: label.element, priority });
    }
    tags.sort((a, b) => b.priority - a.priority);
    const placed: DOMRect[] = [];
    for (const { el, priority } of tags) {
      const inner = el.firstElementChild as HTMLElement | null;
      const r = (inner ?? el).getBoundingClientRect();
      const hit = placed.some(
        (p) => r.left < p.right + 4 && r.right > p.left - 4 && r.top < p.bottom + 3 && r.bottom > p.top - 3,
      );
      const hide = hit && priority < 1e15; // only the core is never hidden
      el.classList.toggle("collides", hide);
      if (!hide) placed.push(r);
    }
  }, [objects, cache]);
  useEffect(() => {
    const id = window.setInterval(placeTags, 300);
    return () => window.clearInterval(id);
  }, [placeTags]);

  // A metrics/status update makes the node pulse once.
  useEffect(() => {
    for (const [id, kind] of Object.entries(flashes)) {
      const anim = objects.get(id)?.userData.anim as NodeAnim | undefined;
      if (anim && kind === "updated") anim.pulse = 1.2;
    }
  }, [flashes, objects]);

  const makeObject = useCallback(
    (node: GNode) => {
      const group =
        node.kind === "engine" ? createEngine(pool, node) : node.kind === "provider" ? createProvider(pool, node) : createModel(pool, node);
      const anim = group.userData.anim as NodeAnim;
      if (!motion) anim.scale = 1;
      objects.get(node.id) && disposeNode(objects.get(node.id)!);
      objects.set(node.id, group);
      return group;
    },
    [pool, objects, motion],
  );

  // Container size (the graph needs explicit pixel dimensions).
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    setSize({ width: Math.floor(rect.width), height: Math.floor(rect.height) });
    const ro = new ResizeObserver(([entry]) => {
      setSize({ width: Math.floor(entry.contentRect.width), height: Math.floor(entry.contentRect.height) });
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // If the browser takes the GPU away (a crash, the Mac switching graphics), say so; three.js
  // redraws by itself when the context is given back.
  const onContextLostRef = useRef(onContextLost);
  onContextLostRef.current = onContextLost;
  // Same readiness as the setup below: the graph (and its canvas) only exists once the fonts are in.
  const mounted = size.width > 0 && fontReady;
  useEffect(() => {
    const fg = fgRef.current;
    if (!fg || !mounted) return;
    const canvas = (fg.renderer() as THREE.WebGLRenderer).domElement;
    const lost = (e: Event) => {
      e.preventDefault(); // allows the browser to restore the context later
      onContextLostRef.current?.(true);
    };
    const restored = () => onContextLostRef.current?.(false);
    canvas.addEventListener("webglcontextlost", lost);
    canvas.addEventListener("webglcontextrestored", restored);
    return () => {
      canvas.removeEventListener("webglcontextlost", lost);
      canvas.removeEventListener("webglcontextrestored", restored);
    };
  }, [mounted]);

  // Physics, lighting, bloom and renderer settings, once the graph exists.
  useEffect(() => {
    const fg = fgRef.current;
    if (!fg || size.width === 0) return;

    // Layout: providers are softly anchored on a sphere around the core (spread
    // evenly, biggest first), and each provider's models gather on its outer side,
    // so families read as clusters and their links don't cross the center.
    const charge = fg.d3Force("charge") as unknown as
      | { strength: (fn: (n: GNode) => number) => { distanceMax: (d: number) => void } }
      | undefined;
    charge?.strength((n) => (n.kind === "engine" ? -300 : n.kind === "provider" ? -520 : -70)).distanceMax(1400);
    const link = fg.d3Force("link") as unknown as
      | { distance: (fn: (l: GLink) => number) => { strength: (fn: (l: GLink) => number) => void } }
      | undefined;
    link
      ?.distance((l) => {
        const source = cache.get(endId(l.source));
        const target = cache.get(endId(l.target));
        if (l.kind === "member") return (source?.radius ?? 47) * 1.5 + (target?.radius ?? 15) * 2 + 70;
        if (l.kind === "lineage") return 60;
        return 1000;
      })
      .strength((l) => {
        if (l.kind === "member") return 0.55;
        if (l.kind === "lineage") return 0.01;
        return 0; // streams to the core are drawn, not pulled: the anchor force places providers
      });
    fg.d3Force("cluster", clusterForce(cache, anchors) as never);
    fg.d3Force("collide", forceCollide<GNode>((n) => n.radius * 1.45 + 14).iterations(3) as never);

    const renderer = fg.renderer() as THREE.WebGLRenderer;
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, MAX_PIXEL_RATIO));
    fg.postProcessingComposer().setPixelRatio(renderer.getPixelRatio());
    rendererRef.current = renderer;

    // Deep-space background, star field and core dust, plus bloom so every light glows.
    const scene = fg.scene();
    scene.background = new THREE.Color(BACKGROUND);
    scene.fog = new THREE.FogExp2(BACKGROUND, 0.00014);
    const space = createSpace();
    spaceRef.current = space;
    scene.add(space.group);

    const composer = fg.postProcessingComposer();
    // Gentle bloom: only the brightest highlights glow; logos and the core stay legible.
    const bloom = new UnrealBloomPass(new THREE.Vector2(size.width, size.height), 0.55, 0.55, 0.82);
    // A glow is blurry by nature: compute it at half resolution. Same look, a fraction of the GPU
    // cost, which leaves room to draw the map itself sharper.
    const bloomSetSize = bloom.setSize.bind(bloom);
    bloom.setSize = (w: number, h: number) => bloomSetSize(Math.max(1, Math.round(w / 2)), Math.max(1, Math.round(h / 2)));
    composer.addPass(bloom);
    bloomRef.current = bloom;
    composerRef.current = composer;
    quality.current = 0;

    return () => {
      scene.remove(space.group);
      space.dispose();
      spaceRef.current = null;
      composer.removePass(bloom);
      bloom.dispose();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [size.width > 0 && fontReady]);

  // One animation loop for all nodes (scale easing, idle float, pulses).
  useEffect(() => {
    let raf = 0;
    let last = performance.now();
    let frames = 0;
    let windowStart = performance.now();
    let slowWindows = 0;
    let fastWindows = 0;
    // The grace period starts when the map has data (over the network that's a few seconds after
    // the page opens), so the heavy first layout isn't mistaken for a slow GPU.
    let dataAt = 0;
    // Quality levels, best first: full resolution, 1.5×, 1.25×, 1×, then bloom off, then no
    // star field. It steps down when the GPU struggles and back up when it has room again.
    const full = Math.min(window.devicePixelRatio, MAX_PIXEL_RATIO);
    const ratios = [full, Math.min(full, 1.5), Math.min(full, 1.25), 1];
    const lastLevel = ratios.length + 1;
    // The best level that hasn't proved too slow: going back above it needs a long calm spell
    // (30 s), so the view doesn't flip between two sharpnesses every few seconds.
    let floor = 0;
    // A step down on trial: the level it left, the frame rate before, and the rates measured since.
    let trial: { from: number; before: number; samples: number[] } | null = null;
    let noStepUntil = 0;
    const applyQuality = (level: number) => {
      quality.current = level;
      const ratio = ratios[Math.min(level, ratios.length - 1)];
      rendererRef.current?.setPixelRatio(ratio);
      composerRef.current?.setPixelRatio(ratio);
      if (bloomRef.current) bloomRef.current.enabled = level < ratios.length;
      if (spaceRef.current) spaceRef.current.group.visible = level < lastLevel;
    };
    const loop = (now: number) => {
      const dt = Math.min(0.1, (now - last) / 1000);
      last = now;
      // Measure the frame rate every 2 s; two slow windows in a row lower the quality one step.
      frames++;
      if (now - windowStart > 2000) {
        const fps = (frames * 1000) / (now - windowStart);
        if (!dataAt && cache.size > 1) dataAt = now;
        const judged = dataAt > 0 && now - dataAt > QUALITY_GRACE_MS && !document.hidden;
        slowWindows = judged && fps < MIN_FPS ? slowWindows + 1 : 0;
        fastWindows = judged && fps > GOOD_FPS ? fastWindows + 1 : 0;
        if (judged && trial) {
          // Did the step down actually buy speed? If not, the slowness isn't about pixels (or
          // the glow): give the sharpness back and don't try again for 5 minutes.
          trial.samples.push(fps);
          if (trial.samples.length >= 2) {
            const after = trial.samples.reduce((a, b) => a + b, 0) / trial.samples.length;
            if (after < trial.before * 1.15) {
              applyQuality(trial.from);
              floor = trial.from;
              noStepUntil = now + 300_000;
            }
            trial = null;
          }
          slowWindows = 0;
          fastWindows = 0;
        } else if (slowWindows >= 2 && quality.current < lastLevel && now >= noStepUntil) {
          trial = { from: quality.current, before: fps, samples: [] };
          floor = Math.max(floor, quality.current + 1);
          applyQuality(quality.current + 1);
          slowWindows = 0;
        } else if (quality.current > 0 && fastWindows >= (quality.current - 1 < floor ? 15 : 3)) {
          if (quality.current - 1 < floor) floor = quality.current - 1;
          applyQuality(quality.current - 1);
          fastWindows = 0;
        }
        frames = 0;
        windowStart = now;
      }
      const t = now / 1000;
      if (motion) {
        pool.time.value = t;
        spaceRef.current?.update(t);
        // A pulse leaves its node when the head wraps around; that same instant the
        // previous one reaches the core. The node wobbles, the core gains energy.
        const core = objects.get(ENGINE_ID)?.userData.receive as ((n: number) => void) | undefined;
        for (const flow of flows.values()) {
          const head = pulseHead(t, flow.mesh.userData.rate, flow.mesh.userData.phase);
          const group = objects.get(endId(flow.link.source));
          const source = group?.userData.anim as NodeAnim | undefined;
          const fromProvider = source?.kind === "provider";
          if (head < flow.head) {
            if (source) kick(source, fromProvider ? 0.9 : 0.7);
            core?.(fromProvider ? 0.08 : 0.025);
          }
          if (source && group) {
            // Pulled toward the core as the train rolls out, released as it arrives.
            const s = Math.sin(Math.PI * head);
            source.pull = s * s;
            source.pullDir.copy(group.position).multiplyScalar(-1).normalize();
          }
          flow.head = head;
        }
      }
      for (const group of objects.values()) {
        animateNode(group.userData.anim as NodeAnim, t, dt, motion);
      }
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [objects, flows, motion, pool]);

  // Free GPU resources when the view goes away. Deferred so React's StrictMode
  // mount → unmount → mount check (dev) doesn't dispose a pool still in use.
  const disposeTimer = useRef<number | undefined>(undefined);
  useEffect(() => {
    window.clearTimeout(disposeTimer.current);
    return () => {
      disposeTimer.current = window.setTimeout(() => {
        objects.forEach(disposeNode);
        objects.clear();
        flows.clear();
        pool.dispose();
      }, 0);
    };
  }, [objects, flows, pool]);

  // Pause rendering while the tab is hidden.
  useEffect(() => {
    const onVis = () => {
      const fg = fgRef.current;
      if (!fg) return;
      if (document.hidden) fg.pauseAnimation();
      else fg.resumeAnimation();
    };
    document.addEventListener("visibilitychange", onVis);
    return () => document.removeEventListener("visibilitychange", onVis);
  }, []);

  const focus = useCallback((node: GNode, ms = 1200) => {
    const fg = fgRef.current;
    if (!fg || node.x === undefined) return;
    fitted.current = true; // the user picked a view: no automatic re-framing after this
    const target = new THREE.Vector3(node.x, node.y ?? 0, node.z ?? 0);
    // The layout is a disc facing the default camera: approach from the front so
    // the cluster keeps its context and labels sit under their logos.
    const dir = new THREE.Vector3(0, 0, 1);
    const distance = node.kind === "engine" ? 900 : 260 + node.radius * 14;
    const pos = target.clone().addScaledVector(dir, distance);
    fg.cameraPosition({ x: pos.x, y: pos.y, z: pos.z }, { x: target.x, y: target.y, z: target.z }, ms);
  }, []);

  /**
   * Frames the whole network so it fills the view. The library's zoomToFit fits
   * the 3D bounding box (depth included) and leaves a lot of empty space; this
   * fits the network's radius to the field of view instead.
   */
  const frame = useCallback((ms: number) => {
    const fg = fgRef.current;
    const box = fg?.getGraphBbox();
    if (!fg || !box) return false;
    const center = new THREE.Vector3((box.x[0] + box.x[1]) / 2, (box.y[0] + box.y[1]) / 2, (box.z[0] + box.z[1]) / 2);
    const radius = Math.max(box.x[1] - box.x[0], box.y[1] - box.y[0], box.z[1] - box.z[0]) / 2;
    if (!Number.isFinite(radius) || radius * 2 < MIN_FIT_EXTENT) return false;
    const camera = fg.camera() as THREE.PerspectiveCamera;
    const tan = Math.tan((camera.fov * Math.PI) / 360);
    const distance = Math.max(radius / tan, radius / (tan * camera.aspect)) * 1.12;
    const dir = camera.position.clone().sub(center);
    if (dir.lengthSq() < 1) dir.set(0, 0, 1);
    const pos = center.clone().addScaledVector(dir.normalize(), distance);
    fg.cameraPosition({ x: pos.x, y: pos.y, z: pos.z }, { x: center.x, y: center.y, z: center.z }, ms);
    return true;
  }, []);

  // Back to the global view: clear the focus and frame the whole network.
  const resetCamera = useCallback(() => {
    fitted.current = true;
    onClearRef.current();
    frame(1000);
  }, [frame]);

  // Frame the network once the layout has spread out. Fitting too early (nodes
  // still bunched at the origin) would put the camera inside the core's glow.
  const fitWhenSpread = frame;

  // Keep re-framing while the layout settles (it first expands, then contracts),
  // until the user takes over the camera.
  const hasNodes = graph.nodes.length > 1;
  useEffect(() => {
    if (!hasNodes || fitted.current) return;
    let tries = 0;
    let id: number;
    const attempt = () => {
      if (fitted.current || ++tries > 12) return;
      fitWhenSpread(700);
      id = window.setTimeout(attempt, 1200);
    };
    id = window.setTimeout(attempt, 1200);
    return () => window.clearTimeout(id);
  }, [hasNodes, fitWhenSpread]);

  // Any rotate / zoom / pan by the user stops the automatic framing.
  useEffect(() => {
    const controls = fgRef.current?.controls() as THREE.EventDispatcher<{ start: object }> | undefined;
    if (!controls) return;
    const stop = () => {
      fitted.current = true;
    };
    controls.addEventListener("start", stop);
    return () => controls.removeEventListener("start", stop);
  }, [size.width > 0 && fontReady]);
  useImperativeHandle(ref, () => ({ resetCamera }), [resetCamera]);

  // Selecting a model (here or from the side lists) flies the camera to it.
  useEffect(() => {
    if (!selectedId) return;
    const node = cache.get(selectedId);
    if (node) focus(node);
  }, [selectedId, cache, focus]);

  // Link ends are ids until the simulation swaps in the node objects.
  const end = useCallback((x: string | GNode) => (typeof x === "object" ? x : cache.get(x)), [cache]);
  const endId = (x: string | GNode) => (typeof x === "object" ? x.id : x);

  // Focus: the hovered node (or else the selected one) and its direct relations stay
  // bright, their links turn turquoise, everything else fades. Only material and
  // uniform changes: no React render, no graph re-processing.
  /** Hides the hovered node's own name tag while its hover card is up (they'd say the same thing). */
  const markHovered = useCallback(
    (id: string | null) => {
      for (const [nodeId, group] of objects) {
        const label = (group.userData.anim as NodeAnim | undefined)?.label as
          | (THREE.Object3D & { element?: HTMLElement })
          | undefined;
        label?.element?.classList.toggle("is-hovered", nodeId === id);
      }
    },
    [objects],
  );

  /** The node the mouse has stayed on long enough to be focused (see onHover). */
  const dwellRef = useRef<string | null>(null);
  const dwellTimer = useRef<number | undefined>(undefined);
  const selectedRef = useRef(selectedId);
  selectedRef.current = selectedId;
  const lines = useRef(new Map<string, { m: THREE.LineBasicMaterial; link: GLink }>()).current;
  const refreshHighlight = useCallback(() => {
    const focusId = dwellRef.current ?? selectedRef.current;
    const active = !!focusId && focusId !== ENGINE_ID && cache.has(focusId);
    const related = new Set<string>(active ? [focusId!, ...(neighbors.get(focusId!) ?? [])] : []);
    const focusIsModel = active && cache.get(focusId!)?.kind === "model";
    for (const [id, group] of objects) {
      const anim = group.userData.anim as NodeAnim;
      if (id === ENGINE_ID) continue;
      // Names on the map only when focusing a model (its company and lineage, a handful);
      // a company's models are listed in its hover card instead of piled up as tags.
      setFocus(anim, !active || related.has(id), active && focusIsModel && related.has(id));
    }
    markHovered(hoveredRef.current?.id ?? null); // tags created by the focus above included
    // Place the new tags as soon as they've been positioned (two frames), not on the next tick.
    requestAnimationFrame(() => requestAnimationFrame(placeTags));
    for (const { mesh, link } of flows.values()) {
      setStreamState(mesh, !active ? "normal" : related.has(endId(link.source)) ? "lit" : "dim");
    }
    for (const { m, link } of lines.values()) {
      const a = endId(link.source);
      const b = endId(link.target);
      const lit = active && (a === focusId || b === focusId);
      const style = LINE[link.kind === "lineage" ? "lineage" : "member"];
      m.color.set(lit ? LINE.lit.color : (cache.get(b)?.hue ?? THEME.muted));
      m.opacity = lit ? LINE.lit.opacity : active ? LINE.dim : style.opacity;
    }
  }, [flows, lines, objects, cache, neighbors, markHovered, placeTags]);
  useEffect(refreshHighlight, [selectedId, refreshHighlight]);

  // A family takes its logo's colour as soon as the logo has loaded: provider ring and glow,
  // model dots (unless the quality view is showing), tag dots, streams and lines.
  const colorModeRef = useRef(colorMode);
  colorModeRef.current = colorMode;
  useEffect(() => {
    pool.onLogoHue = (provider, hue) => {
      for (const n of cache.values()) {
        if (n.kind === "engine" || n.provider !== provider) continue;
        n.hue = hue;
        const anim = objects.get(n.id)?.userData.anim as NodeAnim | undefined;
        if (!anim) continue;
        setTagHue(anim, hue);
        if (n.kind === "provider" || colorModeRef.current !== "quality") setTint(anim, hue);
      }
      for (const { mesh, link } of flows.values()) {
        if (cache.get(endId(link.source))?.provider === provider) setStreamColor(mesh, hue);
      }
      refreshHighlight(); // lines read their colour from the nodes
    };
    return () => {
      pool.onLogoHue = undefined;
    };
  }, [pool, cache, objects, flows, refreshHighlight]);

  const onHover = useCallback(
    (n: GNode | null) => {
      const before = hoveredRef.current;
      if (before === n) return;
      if (before) {
        const anim = objects.get(before.id)?.userData.anim as NodeAnim | undefined;
        if (anim) anim.hovered = false;
      }
      if (n) {
        const anim = objects.get(n.id)?.userData.anim as NodeAnim | undefined;
        if (anim) anim.hovered = true;
      }
      hoveredRef.current = n;
      markHovered(n?.id ?? null);
      if (containerRef.current) containerRef.current.style.cursor = n ? "pointer" : "grab";
      // Focus (sub-model names, everything else dimmed) only once the mouse stays on a node,
      // so sweeping across the map doesn't flash labels everywhere. Leaving drops it at once.
      window.clearTimeout(dwellTimer.current);
      if (dwellRef.current) {
        dwellRef.current = null;
        refreshHighlight();
      }
      if (n) {
        dwellTimer.current = window.setTimeout(() => {
          if (hoveredRef.current !== n) return;
          dwellRef.current = n.id;
          refreshHighlight();
        }, HOVER_DWELL_MS);
      }
    },
    [objects, refreshHighlight],
  );
  useEffect(() => () => window.clearTimeout(dwellTimer.current), []);

  // Every callback handed to the graph keeps a stable identity: a new function on a
  // prop like nodeVal or linkColor makes the library re-process every node or link.
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;
  const onClearRef = useRef(onClear);
  onClearRef.current = onClear;
  const nodeVal = useCallback((n: GNode) => n.radius, []);
  // One material per line (cached by link id) so focus can light or dim each line in place.
  const linkMaterial = useCallback(
    (l: GLink) => {
      if (l.kind === "monitor") return null as unknown as THREE.Material;
      const cached = lines.get(l.id);
      if (cached) {
        cached.link = l;
        return cached.m;
      }
      const style = LINE[l.kind === "lineage" ? "lineage" : "member"];
      const m = pool.own(
        new THREE.LineBasicMaterial({
          color: end(l.target)?.hue ?? THEME.muted,
          transparent: true,
          opacity: style.opacity,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        }),
      );
      lines.set(l.id, { m, link: l });
      return m;
    },
    [lines, pool],
  );
  const onClick = useCallback(
    (n: GNode) => {
      // Models and providers open their details panel (and the camera flies to them).
      if (n.kind === "engine") resetCamera();
      else onSelectRef.current(n.id);
    },
    [resetCamera],
  );
  // Node dragging is off: a press that moved a few pixels used to grab the node and
  // re-heat the whole layout, which felt like a bug when you just meant to click.

  // Our own click detection: the library drops a click as soon as the mouse moves
  // by a single pixel while pressed, so real-world clicks were often lost.
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    // The node under the pointer is captured on press: as soon as the mouse moves
    // while pressed, the library treats it as a camera drag and reports "no hover",
    // so reading the hover on release would mistake a shaky click for empty space.
    let down: { x: number; y: number; node: GNode | null } | null = null;
    const onDown = (e: PointerEvent) => {
      if (e.button === 0) down = { x: e.clientX, y: e.clientY, node: hoveredRef.current };
    };
    const onUp = (e: PointerEvent) => {
      if (!down || e.button !== 0) return;
      const { x, y, node } = down;
      down = null;
      if (Math.hypot(e.clientX - x, e.clientY - y) > CLICK_TOLERANCE) return;
      if (node) onClick(node);
      else onClearRef.current(); // a click in empty space returns to the global view
    };
    el.addEventListener("pointerdown", onDown);
    el.addEventListener("pointerup", onUp);
    return () => {
      el.removeEventListener("pointerdown", onDown);
      el.removeEventListener("pointerup", onUp);
    };
  }, [onClick]);
  const onEngineStop = useCallback(() => {
    if (!fitted.current && fitWhenSpread(900)) fitted.current = true;
  }, [fitWhenSpread]);

  // Every node → core link is a stream of light pulses (thicker and faster for busier
  // nodes, providers more than models); the other links stay thin lines.
  // Must keep a stable identity: a new function makes the graph rebuild every link.
  const makeLink = useCallback(
    (l: GLink) => {
      if (l.kind !== "monitor") return null as unknown as THREE.Object3D;
      const hue = end(l.source)?.hue ?? CORE;
      const provider = end(l.source)?.kind === "provider";
      // Importance shows in width and brightness: provider streams are the main
      // connections, model streams stay faint (5-15 %) until they're in focus.
      const width = provider ? 0.5 + 0.9 * l.activity : 0.15 + 0.25 * l.activity;
      const rate = provider ? 0.1 + 0.16 * l.activity : 0.05 + 0.11 * l.activity; // trains per second
      const opacity = provider ? 0.22 + 0.22 * l.activity : 0.03 + 0.07 * l.activity;
      const mesh = createStream(pool, hue, width, rate, Math.random(), opacity);
      const old = flows.get(l.id);
      if (old) (old.mesh.userData.dispose as () => void)();
      flows.set(l.id, { mesh, link: l, head: 0 });
      return mesh;
    },
    [pool, flows, end],
  );

  const positionLink = useCallback(
    // The library types the link loosely here; it's one of our GLinks.
    (obj: THREE.Object3D, coords: { start: THREE.Vector3Like; end: THREE.Vector3Like }, link: object) => {
      const l = link as GLink;
      if (l.kind !== "monitor") return false;
      const sourceRadius = end(l.source)?.radius ?? 10;
      placeStream(obj as THREE.Mesh, coords.start, coords.end, sourceRadius * 1.2, ENGINE_RADIUS * 1.1);
      return true;
    },
    [end],
  );

  return (
    <div ref={containerRef} className="absolute inset-0" style={{ background: BACKGROUND }}>
      {size.width > 0 && fontReady && (
        <ForceGraph3D<GNode, GLink>
          ref={fgRef}
          width={size.width}
          height={size.height}
          graphData={graph}
          backgroundColor={BACKGROUND}
          extraRenderers={extraRenderers}
          showNavInfo={false}
          controlType="orbit"
          nodeThreeObject={makeObject}
          nodeLabel={nodeLabel}
          nodeVal={nodeVal}
          onNodeHover={onHover}
          enableNodeDrag={false}
          linkSource="source"
          linkTarget="target"
          linkThreeObject={makeLink}
          linkPositionUpdate={positionLink}
          linkMaterial={linkMaterial}
          linkWidth={0}
          d3AlphaDecay={0.025}
          d3VelocityDecay={0.38}
          warmupTicks={60}
          cooldownTicks={250}
          onEngineStop={onEngineStop}

        />
      )}
    </div>
  );
});

// Memoized: the page re-renders every 30 s for its "x min ago" labels; the 3D view needn't.
export default memo(Network3D);
