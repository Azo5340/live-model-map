import { forceCollide } from "d3-force-3d";
import { forwardRef, memo, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from "react";
import ForceGraph3D, { type ForceGraphMethods } from "react-force-graph-3d";
import * as THREE from "three";
import { UnrealBloomPass } from "three/examples/jsm/postprocessing/UnrealBloomPass.js";
import { CSS2DRenderer } from "three/examples/jsm/renderers/CSS2DRenderer.js";
import { CORE, isUnderrated, NO_DATA, plural, qualityColor, THEME } from "../format";
import type { AIModel, EvalSummary, ModelEval, Providers } from "../types";
import { adaptiveQuality, pixelRatios } from "./adaptiveQuality";
import { buildGraph, endId, ENGINE_ID, ENGINE_RADIUS, structureKey, type GLink, type GNode } from "./graphData";
import { clusterForce, providerAnchors } from "./layout";
import {
  animateNode,
  createEngine,
  createModel,
  createProvider,
  createStream,
  disposeObject,
  kick,
  placeStream,
  pulse,
  pulseHead,
  ResourcePool,
  setBadge,
  setFocus,
  setStreamColor,
  setStreamState,
  setStreamStyle,
  setTagHue,
  setTint,
  streamStyle,
  updateNode,
  type NodeAnim,
  type StreamState,
} from "./objects";
import { createSpace } from "./space";
import { tooltip } from "./tooltip";

export interface Network3DHandle {
  resetCamera: () => void;
}

interface Props {
  models: Map<string, AIModel>;
  providers: Providers;
  selectedId: string | null;
  /** Ids of models updated in the last few seconds. */
  flashes: ReadonlySet<string>;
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
/** Full sharpness on Retina screens (2×); the adaptive quality lowers it if the GPU struggles. */
const MAX_PIXEL_RATIO = 2;
/** The first seconds are the layout settling (heavy and temporary): frame rate isn't judged then. */
const QUALITY_GRACE_MS = 8000;
/** How long the mouse must stay on a node before its sub-models are named and the rest dims. */
const HOVER_DWELL_MS = 450;
/** A press and release this close together (px) is a click, not a camera drag. */
const CLICK_TOLERANCE = 6;
/** Name tag placement priorities: the core's tag is never hidden, the focus's tags come next. */
const CORE_TAG = Infinity;
const FOCUS_TAG = 1e12;

// Thin connection lines: barely visible at rest (12-14 %), white when in focus. At rest
// they take their family's hue.
const LINE = {
  member: { opacity: 0.12 },
  lineage: { opacity: 0.14 },
  lit: { color: CORE, opacity: 0.6 },
  dim: 0.02,
};

type Flow = { mesh: THREE.Mesh; link: GLink; head: number };
type Line = { m: THREE.LineBasicMaterial; link: GLink };

/** What the view is focused on (the node the mouse rests on, else the selected one) and its direct relations. */
interface Focus {
  id: string | null;
  related: Set<string>;
  /** Focusing a model names its provider and lineage on the map. */
  onModel: boolean;
}

/** In focus, a node and its relations stay bright and everything else dims. The core never dims. */
function focusNode(id: string, anim: NodeAnim, f: Focus) {
  if (id === ENGINE_ID) return;
  // Names on the map only when focusing a model (its provider and lineage, a handful);
  // a provider's models are listed in its hover card instead of piled up as tags.
  setFocus(anim, !f.id || f.related.has(id), f.onModel && f.related.has(id));
}

const streamState = (link: GLink, f: Focus): StreamState =>
  !f.id ? "normal" : f.related.has(endId(link.source)) ? "lit" : "dim";

function paintLine({ m, link }: Line, f: Focus, cache: Map<string, GNode>) {
  const target = endId(link.target);
  const lit = !!f.id && (endId(link.source) === f.id || target === f.id);
  m.color.set(lit ? LINE.lit.color : (cache.get(target)?.hue ?? THEME.muted));
  m.opacity = lit ? LINE.lit.opacity : f.id ? LINE.dim : LINE[link.kind === "lineage" ? "lineage" : "member"].opacity;
}

/** The library's tags on its scene objects: what kind of graph object it is, and its data. */
type GraphObject = THREE.Object3D & { __graphObjType?: "node" | "link"; __data?: unknown };
const raycaster = new THREE.Raycaster();
const pointer = new THREE.Vector2();

const Network3D = forwardRef<Network3DHandle, Props>(function Network3D(
  { models, providers, selectedId, flashes, onSelect, onClear, reducedMotion, colorMode, evaluation, onContextLost },
  ref,
) {
  const fgRef = useRef<ForceGraphMethods<GNode, GLink> | undefined>(undefined);
  // Name tags are HTML laid over the canvas (crisp, outside the bloom). They never take the
  // mouse, and screen readers skip them: the map as a whole has a label.
  const extraRenderers = useMemo(() => {
    const css = new CSS2DRenderer();
    css.domElement.style.pointerEvents = "none";
    css.domElement.setAttribute("aria-hidden", "true");
    // The renderer gives each tag a z-index by depth (up to hundreds). Keep those inside this
    // layer, so the hover card (z-index 10, a sibling) always draws above every tag.
    css.domElement.style.zIndex = "1";
    return [css];
  }, []);
  const containerRef = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  // Hover lives in a ref, not state: a re-render on every hover would make the graph re-process
  // all nodes and links, which makes camera moves stutter.
  const hoveredRef = useRef<GNode | null>(null);
  // Logo initials are drawn into canvases with the font, so wait for it (max 2 s) before building the scene.
  const [fontReady, setFontReady] = useState(false);
  useEffect(() => {
    const timeout = new Promise((r) => setTimeout(r, 2000));
    Promise.race([document.fonts.load('700 48px "Manrope Variable"'), timeout])
      .catch(() => {})
      .finally(() => setFontReady(true));
  }, []);
  // The graph (and its canvas) exists once the container has a size and the font is in.
  const mounted = size.width > 0 && fontReady;
  const pool = useMemo(() => new ResourcePool(), []);
  const cache = useRef(new Map<string, GNode>()).current;
  const linkCache = useRef(new Map<string, GLink>()).current;
  const objects = useRef(new Map<string, THREE.Group>()).current;
  const flows = useRef(new Map<string, Flow>()).current;
  // One material per line (by link id) so focus can light or dim each line in place.
  const lines = useRef(new Map<string, Line>()).current;
  const fitted = useRef(false);
  const spaceRef = useRef<ReturnType<typeof createSpace> | null>(null);
  const bloomRef = useRef<UnrealBloomPass | null>(null);
  const motion = !reducedMotion;
  // Callbacks handed to the graph read the latest props through refs, so they keep a stable
  // identity: a new function on a prop like nodeThreeObject or linkMaterial makes the library
  // re-process (or rebuild) every node or link.
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;
  const onClearRef = useRef(onClear);
  onClearRef.current = onClear;
  const selectedRef = useRef(selectedId);
  selectedRef.current = selectedId;
  /** The node the mouse has stayed on long enough to be focused (see onHover). */
  const dwellRef = useRef<string | null>(null);
  const dwellTimer = useRef<number | undefined>(undefined);

  // Rebuild the graph only when nodes or links appear or disappear; node and link objects
  // are reused so positions survive and new nodes grow in smoothly.
  const key = structureKey(models);
  const graph = useMemo(() => buildGraph(models, providers, cache, linkCache), [key]);

  // Provider anchors (each provider keeps its slot) and direct relations, recomputed only when the structure changes.
  const slots = useRef(new Map<string, number>()).current;
  const anchors = useRef(new Map<string, THREE.Vector3>());
  anchors.current = useMemo(() => providerAnchors(graph.nodes, slots), [graph, slots]);
  const neighbors = useMemo(() => {
    const map = new Map<string, Set<string>>();
    const add = (a: string, b: string) => map.set(a, (map.get(a) ?? new Set()).add(b));
    for (const l of graph.links) {
      if (l.kind === "monitor") continue; // everything talks to the core; that's not a "direct" relation
      add(endId(l.source), endId(l.target));
      add(endId(l.target), endId(l.source));
    }
    return map;
  }, [graph]);
  const neighborsRef = useRef(neighbors);
  neighborsRef.current = neighbors;

  const focusState = useCallback((): Focus => {
    const id = dwellRef.current ?? selectedRef.current;
    if (!id || id === ENGINE_ID || !cache.has(id)) return { id: null, related: new Set(), onModel: false };
    return { id, related: new Set([id, ...(neighborsRef.current.get(id) ?? [])]), onModel: cache.get(id)!.kind === "model" };
  }, [cache]);

  // Nodes and links that left the map. The library takes their objects out of the scene, but a
  // name tag (two levels down) would stay on the page, and these maps would keep animating them.
  useEffect(() => {
    const nodeIds = new Set(graph.nodes.map((n) => n.id));
    for (const [id, group] of objects) {
      if (nodeIds.has(id)) continue;
      disposeObject(group);
      objects.delete(id);
    }
    const linkIds = new Set(graph.links.map((l) => l.id));
    for (const [id, flow] of flows) {
      if (linkIds.has(id)) continue;
      disposeObject(flow.mesh);
      flows.delete(id);
    }
    for (const [id, line] of lines) {
      if (linkIds.has(id)) continue;
      pool.release(line.m);
      lines.delete(id);
    }
  }, [graph, objects, flows, lines, pool]);

  // Every poll: refresh sizes, statuses, ranks, logos and activity in place, without touching the layout.
  useEffect(() => {
    buildGraph(models, providers, cache, linkCache);
    for (const n of cache.values()) {
      const anim = objects.get(n.id)?.userData.anim as NodeAnim | undefined;
      if (anim) updateNode(pool, anim, n);
    }
    for (const { mesh, link } of flows.values()) {
      const source = cache.get(endId(link.source));
      setStreamColor(mesh, source?.hue ?? CORE);
      setStreamStyle(mesh, streamStyle(source?.kind === "provider", link.activity), pool.time.value);
    }
  }, [models, providers, cache, linkCache, objects, flows, pool]);

  // Quality view: model orbs colored by measured quality (grey when untested), with badges.
  // New nodes read it through the ref; the effect below repaints the existing ones.
  const qualityView = useMemo(() => {
    if (colorMode !== "quality" || !evaluation) return null;
    const values = Object.values(evaluation.models).flatMap((e: ModelEval) => (e.quality ? [e.quality.value] : []));
    return { models: evaluation.models, min: Math.min(...values), max: Math.max(...values) };
  }, [colorMode, evaluation]);
  const qualityViewRef = useRef(qualityView);
  qualityViewRef.current = qualityView;
  const paintModel = useCallback(
    (n: GNode, anim: NodeAnim) => {
      if (n.kind !== "model") return;
      const view = qualityViewRef.current;
      const e = view?.models[n.id];
      setTint(anim, !view ? n.hue : e?.quality ? qualityColor(e.quality.value, view.min, view.max) : NO_DATA);
      setBadge(pool, anim, !view ? null : e?.memorises ? "memorises" : isUnderrated(e) ? "underrated" : null);
    },
    [pool],
  );
  // Runs after the status refresh above, and only recolors materials: the graph isn't rebuilt.
  useEffect(() => {
    for (const n of cache.values()) {
      const anim = objects.get(n.id)?.userData.anim as NodeAnim | undefined;
      if (anim) paintModel(n, anim);
    }
  }, [qualityView, models, cache, objects, paintModel]);

  const familyOf = useCallback(
    (provider: string) =>
      [...cache.values()].filter((m) => m.kind === "model" && m.provider === provider).sort((a, b) => b.volume - a.volume),
    [cache],
  );
  const nodeLabel = useCallback((n: GNode) => tooltip(n, qualityViewRef.current, familyOf), [familyOf]);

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
      const focus = anim.fadeTarget === 1 && !anim.labelAlways ? FOCUS_TAG : 0;
      const priority = nodeId === ENGINE_ID ? CORE_TAG : focus + (n?.volume ?? 0) * (n?.kind === "provider" ? 2 : 1);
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
      const hide = hit && priority !== CORE_TAG;
      el.classList.toggle("collides", hide);
      if (!hide) placed.push(r);
    }
  }, [objects, cache]);
  useEffect(() => {
    const id = window.setInterval(placeTags, 300);
    return () => window.clearInterval(id);
  }, [placeTags]);

  // A metrics/status update makes the node pulse once. Only entries new since the last change
  // count: an entry expiring changes the object too, and shouldn't pulse the others again.
  const pulsed = useRef<ReadonlySet<string>>(new Set());
  useEffect(() => {
    for (const id of flashes) {
      if (pulsed.current.has(id)) continue;
      const anim = objects.get(id)?.userData.anim as NodeAnim | undefined;
      if (anim) pulse(anim);
    }
    pulsed.current = flashes;
  }, [flashes, objects]);

  // The library adds a new node's object after React's effects have run, so it starts with the
  // current view state (focus, quality colours) instead of waiting for the next change.
  const makeObject = useCallback(
    (node: GNode) => {
      const group =
        node.kind === "engine" ? createEngine(pool, node) : node.kind === "provider" ? createProvider(pool, node) : createModel(pool, node);
      const anim = group.userData.anim as NodeAnim;
      focusNode(node.id, anim, focusState());
      paintModel(node, anim);
      const old = objects.get(node.id);
      if (old) disposeObject(old);
      objects.set(node.id, group);
      return group;
    },
    [pool, objects, focusState, paintModel],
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

  // The screen's pixel density changes when the window moves to another screen, or with the page zoom.
  const [dpr, setDpr] = useState(() => window.devicePixelRatio);
  useEffect(() => {
    const mq = matchMedia(`(resolution: ${dpr}dppx)`);
    const update = () => setDpr(window.devicePixelRatio);
    mq.addEventListener("change", update);
    return () => mq.removeEventListener("change", update);
  }, [dpr]);
  const fullRatio = Math.min(dpr, MAX_PIXEL_RATIO);

  // If the browser takes the GPU away (a crash, the Mac switching graphics), say so; three.js
  // redraws by itself when the context is given back.
  const onContextLostRef = useRef(onContextLost);
  onContextLostRef.current = onContextLost;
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

  // Physics, lighting and bloom, once the graph exists.
  useEffect(() => {
    const fg = fgRef.current;
    if (!fg || !mounted) return;

    // Layout: providers are softly anchored on a disc around the core (see providerAnchors),
    // and each provider's models gather on its outer side, so families read as clusters and
    // their links don't cross the center.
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

    return () => {
      scene.remove(space.group);
      space.dispose();
      spaceRef.current = null;
      composer.removePass(bloom);
      bloom.dispose();
      bloomRef.current = null;
    };
  }, [mounted]);

  // Adaptive quality. Levels, best first: each pixel ratio down to 1×, then bloom off, then no
  // star field. Starts again from the best level when the screen's pixel density changes.
  useEffect(() => {
    const fg = fgRef.current;
    if (!fg || !mounted) return;
    const renderer = fg.renderer() as THREE.WebGLRenderer;
    const composer = fg.postProcessingComposer();
    const ratios = pixelRatios(fullRatio);
    const quality = adaptiveQuality(ratios.length + 2, performance.now());
    const apply = (level: number) => {
      const ratio = ratios[Math.min(level, ratios.length - 1)];
      renderer.setPixelRatio(ratio);
      composer.setPixelRatio(ratio);
      if (bloomRef.current) bloomRef.current.enabled = level < ratios.length;
      if (spaceRef.current) spaceRef.current.group.visible = level < ratios.length + 1;
    };
    apply(0);
    // The grace period starts when the map has data (over the network that's a few seconds after
    // the page opens), so the heavy first layout isn't mistaken for a slow GPU.
    let dataAt = 0;
    let raf = 0;
    const tick = (now: number) => {
      if (!dataAt && cache.size > 1) dataAt = now;
      const level = quality.frame(now, dataAt > 0 && now - dataAt > QUALITY_GRACE_MS && !document.hidden);
      if (level !== null) apply(level);
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    const onVisibility = () => {
      if (!document.hidden) quality.restart(performance.now());
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      cancelAnimationFrame(raf);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [mounted, fullRatio, cache]);

  // One animation loop for all nodes (scale easing, idle float, pulses).
  useEffect(() => {
    let raf = 0;
    let last = performance.now();
    const loop = (now: number) => {
      const dt = Math.min(0.1, (now - last) / 1000);
      last = now;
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
        objects.forEach(disposeObject);
        objects.clear();
        flows.clear();
        lines.clear();
        pool.dispose();
      }, 0);
    };
  }, [objects, flows, lines, pool]);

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
   * Frames the whole network so it fills the view, once the layout has spread out (framing
   * nodes still bunched at the origin would put the camera inside the core's glow). The
   * library's zoomToFit fits the 3D bounding box (depth included) and leaves a lot of empty
   * space; this fits the network's radius to the field of view instead.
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

  // Keep re-framing while the layout settles (it first expands, then contracts),
  // until the user takes over the camera.
  const hasNodes = graph.nodes.length > 1;
  useEffect(() => {
    if (!hasNodes || fitted.current) return;
    let tries = 0;
    let id: number;
    const attempt = () => {
      if (fitted.current || ++tries > 12) return;
      frame(700);
      id = window.setTimeout(attempt, 1200);
    };
    id = window.setTimeout(attempt, 1200);
    return () => window.clearTimeout(id);
  }, [hasNodes, frame]);

  // Any rotate / zoom / pan by the user stops the automatic framing.
  useEffect(() => {
    const controls = fgRef.current?.controls() as THREE.EventDispatcher<{ start: object }> | undefined;
    if (!controls) return;
    const stop = () => {
      fitted.current = true;
    };
    controls.addEventListener("start", stop);
    return () => controls.removeEventListener("start", stop);
  }, [mounted]);
  useImperativeHandle(ref, () => ({ resetCamera }), [resetCamera]);

  // Selecting a model (here or from the side lists) flies the camera to it.
  useEffect(() => {
    if (!selectedId) return;
    const node = cache.get(selectedId);
    if (node) focus(node);
  }, [selectedId, cache, focus]);

  const end = useCallback((x: string | GNode) => (typeof x === "object" ? x : cache.get(x)), [cache]);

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

  // Focus: the hovered node (or else the selected one) and its direct relations stay
  // bright, their links turn white, everything else fades. Only material and uniform
  // changes: no React render, no graph re-processing.
  const refreshHighlight = useCallback(() => {
    const f = focusState();
    for (const [id, group] of objects) focusNode(id, group.userData.anim as NodeAnim, f);
    markHovered(hoveredRef.current?.id ?? null); // tags created by the focus above included
    // Place the new tags as soon as they've been positioned (two frames), not on the next tick.
    requestAnimationFrame(() => requestAnimationFrame(placeTags));
    for (const { mesh, link } of flows.values()) setStreamState(mesh, streamState(link, f));
    for (const line of lines.values()) paintLine(line, f, cache);
  }, [flows, lines, objects, cache, focusState, markHovered, placeTags]);
  useEffect(refreshHighlight, [selectedId, graph, refreshHighlight]);

  // A family takes its logo's colour as soon as the logo has loaded: provider ring and glow,
  // model dots (unless the quality view is showing), tag dots, streams and lines.
  useEffect(() => {
    pool.onLogoHue = (provider, hue) => {
      for (const n of cache.values()) {
        if (n.kind === "engine" || n.provider !== provider) continue;
        n.hue = hue;
        const anim = objects.get(n.id)?.userData.anim as NodeAnim | undefined;
        if (!anim) continue;
        setTagHue(anim, hue);
        if (n.kind === "provider" || !qualityViewRef.current) setTint(anim, hue);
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
    [objects, markHovered, refreshHighlight],
  );
  useEffect(() => () => window.clearTimeout(dwellTimer.current), []);

  const linkMaterial = useCallback(
    (l: GLink) => {
      if (l.kind === "monitor") return null as unknown as THREE.Material;
      const cached = lines.get(l.id);
      if (cached) {
        cached.link = l;
        return cached.m;
      }
      const line = {
        m: pool.own(new THREE.LineBasicMaterial({ transparent: true, depthWrite: false, blending: THREE.AdditiveBlending })),
        link: l,
      };
      paintLine(line, focusState(), cache);
      lines.set(l.id, line);
      return line.m;
    },
    [lines, pool, cache, focusState],
  );
  const onClick = useCallback(
    (n: GNode) => {
      // Models and providers open their details panel (and the camera flies to them).
      if (n.kind === "engine") resetCamera();
      else onSelectRef.current(n.id);
    },
    [resetCamera],
  );

  /** The node drawn at a point of the page, if any. */
  const nodeAt = useCallback((x: number, y: number): GNode | null => {
    const fg = fgRef.current;
    if (!fg) return null;
    const rect = (fg.renderer() as THREE.WebGLRenderer).domElement.getBoundingClientRect();
    pointer.set(((x - rect.left) / rect.width) * 2 - 1, -((y - rect.top) / rect.height) * 2 + 1);
    raycaster.setFromCamera(pointer, fg.camera());
    for (const hit of raycaster.intersectObjects(fg.scene().children, true)) {
      let o: GraphObject | null = hit.object;
      while (o && o.__graphObjType === undefined) o = o.parent;
      if (o?.__graphObjType === "node") return o.__data as GNode;
    }
    return null;
  }, []);

  // Our own click detection: the library drops a click as soon as the mouse moves by a single
  // pixel while pressed, which loses many ordinary clicks.
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    // The node is picked on press, by a raycast of our own. The library's hover can't be used:
    // once the pointer moves while pressed it reports "no hover" (a camera drag), and it only
    // updates on its next frame, so after a touch (no pointer move before the press) it still
    // names the node of the previous tap.
    let down: { x: number; y: number; node: GNode | null } | null = null;
    const onDown = (e: PointerEvent) => {
      if (e.button === 0) down = { x: e.clientX, y: e.clientY, node: nodeAt(e.clientX, e.clientY) };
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
  }, [onClick, nodeAt]);
  const onEngineStop = useCallback(() => {
    if (!fitted.current && frame(900)) fitted.current = true;
  }, [frame]);

  // Every node → core link is a stream of light pulses (thicker and faster for busier
  // nodes, providers more than models); the other links stay thin lines. Like nodes, a new
  // stream starts with the current focus state.
  const makeLink = useCallback(
    (l: GLink) => {
      if (l.kind !== "monitor") return null as unknown as THREE.Object3D;
      const source = end(l.source);
      const mesh = createStream(pool, source?.hue ?? CORE, streamStyle(source?.kind === "provider", l.activity), Math.random());
      setStreamState(mesh, streamState(l, focusState()));
      const old = flows.get(l.id);
      if (old) disposeObject(old.mesh);
      flows.set(l.id, { mesh, link: l, head: 0 });
      return mesh;
    },
    [pool, flows, end, focusState],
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
    <div
      ref={containerRef}
      className="absolute inset-0"
      style={{ background: BACKGROUND }}
      role="img"
      aria-label={`3D map of ${plural(models.size, "open AI model")}, grouped by provider around a live core. Every model is also listed in the sidebar search.`}
    >
      {mounted && (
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
          onNodeHover={onHover}
          // Off: a press that moves a few pixels would grab the node and re-heat the whole
          // layout, which feels like a bug when you just mean to click.
          enableNodeDrag={false}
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
