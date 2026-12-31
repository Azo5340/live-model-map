import * as THREE from "three";
import { CSS2DObject } from "three/examples/jsm/renderers/CSS2DRenderer.js";
import { dominantHue, familyHues } from "./logoHue";
import { ALERT_STATUSES, BADGE, CORE, initials, plural, STATUS, THEME } from "../format";
import type { ModelStatus } from "../types";
import type { GNode, Tier } from "./graphData";

/**
 * Three.js objects for the 3D network.
 *
 * Nodes are camera-facing badges on a near-black background: providers show their
 * logo in a ring of their family colour, models are soft orbs. Size, glow and label follow a
 * three-tier hierarchy (main / secondary / minor). Each node fades smoothly when
 * the view focuses on something else. Every node is linked to a softly lit core
 * by a stream on which short trains of light roll in.
 *
 * Each node is a Group whose `body` child holds the visuals: the force
 * simulation moves the Group, the animation loop scales, wobbles, floats and
 * fades the body. Textures are shared through a ResourcePool; per-node materials
 * (needed for fading) are owned by the pool and freed with it.
 */

export interface NodeAnim {
  body: THREE.Group;
  kind: GNode["kind"];
  tier: Tier;
  /** Animated scale factor, eased toward `target` (0 → 1 when a node appears). */
  scale: number;
  target: number;
  radius: number;
  phase: number;
  hovered: boolean;
  /** Short pulse after a metrics/status update, in seconds remaining. */
  pulse: number;
  status: ModelStatus;
  /** Fluid wobble: strength (decays) and time since the last kick. */
  wobble: number;
  wobbleAge: number;
  /** How far the node is drawn toward the core (0..1) while its light train travels, and which way. */
  pull: number;
  pullDir: THREE.Vector3;
  /** Focus fading: current visibility and where it is heading (1 = full, lower = dimmed). */
  fade: number;
  fadeTarget: number;
  /** Materials whose opacity follows `fade`, with their resting opacity. */
  fadeables: { m: THREE.SpriteMaterial; base: number }[];
  disc?: THREE.Sprite;
  ring?: THREE.Sprite;
  glow?: THREE.Sprite;
  logo?: THREE.Sprite;
  glowBase: number;
  label?: THREE.Object3D;
  /** Main providers and the most downloaded models always show their name; the others only in focus. */
  labelAlways: boolean;
  /** Whether the current focus names this node. */
  labelled: boolean;
  alert?: THREE.Sprite;
  /** Builds the name label the first time it's needed (most labels are only shown in focus). */
  makeLabel?: () => THREE.Object3D;
  /** Quality view badge ring ("underrated" or "memorises"). */
  badge?: THREE.Sprite;
  badgeKind?: "underrated" | "memorises";
  animate?: (t: number, dt: number, motion: boolean) => void;
}

const TEX = 256; // canvas size for badge textures
/** Logo texture size by tier: main providers are the ones people zoom in on. */
const LOGO_SIZE = [512, 384, 256] as const;
const UP = new THREE.Vector3(0, 1, 0);
/** Length of the pulse after a metrics/status update, in seconds. */
const PULSE_S = 1.2;

/** Decorative objects (glows, rings, labels, streams) are skipped by mouse picking, which only tests node badges. */
function noPick<T extends THREE.Object3D>(...objects: T[]): void {
  for (const o of objects) o.raycast = () => {};
}

function canvas2d(size = TEX) {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size;
  return { canvas, ctx: canvas.getContext("2d")! };
}

function glowMaterial(map: THREE.Texture, color: string, opacity: number) {
  return new THREE.SpriteMaterial({
    map,
    color: new THREE.Color(color),
    transparent: true,
    opacity,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
  });
}

const FLOW_VERTEX = /* glsl */ `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

// A faint stream with a *train* of light travelling from source (v = 0) to target
// (v = 1): a headlight followed by a few cars, measured in scene units so they
// look the same on short and long links. The head position uses the same formula
// as pulseHead() so nodes move in step with their train.
const FLOW_FRAGMENT = /* glsl */ `
  uniform float uTime;
  uniform float uRate;
  uniform float uPhase;
  uniform float uOpacity;
  uniform float uLength;
  uniform vec3 uColor;
  varying vec2 vUv;
  const float TRAIN = 70.0;   // train length, scene units
  const float CAR = 14.0;     // car + gap length
  void main() {
    float head = fract(uTime * uRate + uPhase);
    float behind = (head - vUv.y) * uLength;            // distance behind the headlight
    float inTrain = step(0.0, behind) * step(behind, TRAIN);
    float c = fract(behind / CAR);
    float car = smoothstep(0.0, 0.12, c) * smoothstep(0.78, 0.6, c);
    float fade = 1.0 - 0.65 * clamp(behind / TRAIN, 0.0, 1.0);
    float train = inTrain * car * fade;
    float headlight = exp(-abs(behind) * 0.35);
    float ends = smoothstep(0.0, 0.03, vUv.y) * smoothstep(0.0, 0.03, 1.0 - vUv.y);
    float light = 0.35 + 0.9 * train + 1.1 * headlight;
    vec3 color = mix(uColor, vec3(1.0, 1.0, 1.0), clamp(0.45 * headlight + 0.15 * train, 0.0, 1.0));
    gl_FragColor = vec4(color * light, uOpacity * ends);
  }
`;

/** Where the pulse of a stream is (0 at the source, 1 at the core), same as the shader. */
export function pulseHead(t: number, rate: number, phase: number): number {
  const x = t * rate + phase;
  return x - Math.floor(x);
}

export class ResourcePool {
  /** Open tube along +Y, unit height and radius; scaled per link. */
  readonly tube = new THREE.CylinderGeometry(1, 1, 1, 6, 1, true);
  /** Shared by every stream material so one update per frame animates all of them. */
  readonly time = { value: 0 };
  readonly glow: THREE.CanvasTexture;
  private textures = new Map<string, THREE.Texture>();
  private owned = new Set<THREE.Material>();
  private disposed = false;
  /** Called when a logo's colour is known, so its family can be recoloured. */
  onLogoHue?: (provider: string, hue: string) => void;

  constructor() {
    // A soft, wide falloff: diffuse halos rather than hard white blobs.
    const { canvas, ctx } = canvas2d();
    const g = ctx.createRadialGradient(TEX / 2, TEX / 2, 0, TEX / 2, TEX / 2, TEX / 2);
    g.addColorStop(0, "rgba(255,255,255,0.85)");
    g.addColorStop(0.25, "rgba(255,255,255,0.4)");
    g.addColorStop(0.6, "rgba(255,255,255,0.08)");
    g.addColorStop(1, "rgba(255,255,255,0)");
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, TEX, TEX);
    this.glow = new THREE.CanvasTexture(canvas);
    this.glow.colorSpace = THREE.SRGBColorSpace;
  }

  private texture(key: string, draw: (ctx: CanvasRenderingContext2D) => void): THREE.CanvasTexture {
    const cached = this.textures.get(key);
    if (cached) return cached as THREE.CanvasTexture;
    const { canvas, ctx } = canvas2d();
    draw(ctx);
    const t = new THREE.CanvasTexture(canvas);
    t.colorSpace = THREE.SRGBColorSpace;
    t.anisotropy = 4;
    this.textures.set(key, t);
    return t;
  }

  /** A per-node material (its opacity animates); freed with the pool. */
  own<T extends THREE.Material>(m: T): T {
    this.owned.add(m);
    return m;
  }

  release(m: THREE.Material) {
    this.owned.delete(m);
    m.dispose();
  }

  /** A soft orb: a light center easing into the color, then a clean edge (white texture, tinted per node). */
  orbTexture(): THREE.CanvasTexture {
    return this.texture("orb", (ctx) => {
      const g = ctx.createRadialGradient(TEX / 2, TEX / 2, 0, TEX / 2, TEX / 2, TEX / 2 - 4);
      g.addColorStop(0, "rgba(255,255,255,1)");
      g.addColorStop(0.3, "rgba(255,255,255,0.92)");
      g.addColorStop(0.8, "rgba(255,255,255,0.7)");
      g.addColorStop(0.97, "rgba(255,255,255,0.55)");
      g.addColorStop(1, "rgba(255,255,255,0)");
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.arc(TEX / 2, TEX / 2, TEX / 2 - 4, 0, Math.PI * 2);
      ctx.fill();
    });
  }

  /** Circular outline with the same relative stroke for every node. */
  ringTexture(width: number): THREE.CanvasTexture {
    return this.texture(`ring:${width}`, (ctx) => {
      ctx.beginPath();
      ctx.arc(TEX / 2, TEX / 2, TEX / 2 - width / 2 - 2, 0, Math.PI * 2);
      ctx.lineWidth = width;
      ctx.strokeStyle = "#ffffff";
      ctx.stroke();
    });
  }

  /** Thin light rays radiating from the center, for the core. */
  starburst(): THREE.CanvasTexture {
    return this.texture("starburst", (ctx) => {
      ctx.translate(TEX / 2, TEX / 2);
      for (let i = 0; i < 24; i++) {
        const long = i % 2 === 0;
        const len = (TEX / 2) * (long ? 0.95 : 0.6);
        const g = ctx.createLinearGradient(0, 0, len, 0);
        g.addColorStop(0, "rgba(255,255,255,0.7)");
        g.addColorStop(1, "rgba(255,255,255,0)");
        ctx.strokeStyle = g;
        ctx.lineWidth = long ? 1.8 : 1.2;
        ctx.beginPath();
        ctx.moveTo(0, 0);
        ctx.lineTo(len, 0);
        ctx.stroke();
        ctx.rotate((Math.PI * 2) / 24);
      }
    });
  }

  /**
   * Provider logo filling a disc like a round avatar; initials on dark grey when there is no logo
   * (and until it loads). `size` is the texture size in pixels: bigger for the main providers,
   * which are seen up close.
   */
  logo(provider: string, url: string | null | undefined, size = TEX): THREE.Texture {
    const key = `logo:${provider}|${url ?? ""}|${size}`;
    const cached = this.textures.get(key);
    if (cached) return cached;
    const { canvas, ctx } = canvas2d(size);
    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.anisotropy = 8;
    this.textures.set(key, texture);

    const disc = () => {
      ctx.beginPath();
      ctx.arc(size / 2, size / 2, size / 2 - 4, 0, Math.PI * 2);
      ctx.closePath();
    };
    disc();
    ctx.fillStyle = "#1C1C1C";
    ctx.fill();
    ctx.fillStyle = THEME.text;
    ctx.font = `700 ${size * 0.32}px "Manrope Variable", Manrope, system-ui, sans-serif`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(initials(provider), size / 2, size / 2 + size * 0.02);
    texture.needsUpdate = true;

    if (url) {
      const img = new Image();
      img.crossOrigin = "anonymous";
      img.decoding = "async";
      img.onload = () => {
        if (this.disposed) return;
        ctx.clearRect(0, 0, size, size);
        ctx.save();
        disc();
        ctx.fillStyle = "#ffffff";
        ctx.fill();
        ctx.clip();
        // Hugging Face avatars are made for circular crops: fill the disc ("cover"),
        // centered and undistorted, like a profile picture.
        const scale = Math.max(size / img.width, size / img.height);
        const w = img.width * scale;
        const h = img.height * scale;
        ctx.drawImage(img, (size - w) / 2, (size - h) / 2, w, h);
        ctx.restore();
        disc();
        ctx.lineWidth = (5 * size) / TEX;
        ctx.strokeStyle = "rgba(5,5,5,0.6)";
        ctx.stroke();
        texture.needsUpdate = true;
        // The family takes the logo's colour (if it has one).
        const hue = dominantHue(img);
        if (hue && familyHues.get(provider) !== hue) {
          familyHues.set(provider, hue);
          this.onLogoHue?.(provider, hue);
        }
      };
      img.src = url;
    }
    return texture;
  }

  streamMaterial(color: string, rate: number, phase: number, opacity: number): THREE.ShaderMaterial {
    return this.own(
      new THREE.ShaderMaterial({
        uniforms: {
          uTime: this.time,
          uRate: { value: rate },
          uPhase: { value: phase },
          uOpacity: { value: opacity },
          uLength: { value: 100 },
          uColor: { value: new THREE.Color(color) },
        },
        vertexShader: FLOW_VERTEX,
        fragmentShader: FLOW_FRAGMENT,
        transparent: true,
        depthWrite: false,
        blending: THREE.AdditiveBlending,
        side: THREE.DoubleSide,
      }),
    );
  }

  dispose() {
    this.disposed = true;
    this.tube.dispose();
    this.glow.dispose();
    this.textures.forEach((t) => t.dispose());
    this.owned.forEach((m) => m.dispose());
    this.textures.clear();
    this.owned.clear();
  }
}

/** Opacity of a dimmed (out-of-focus) node. */
const DIMMED = 0.16;

// Glow strength by tier: more important nodes glow more, minor ones barely.
const GLOW = {
  provider: { opacity: [0.24, 0.15, 0.08], scale: [2.7, 2.45, 2.2] },
  model: { opacity: [0.36, 0.24, 0.15], scale: [3.2, 2.9, 2.6] },
};

function baseAnim(kind: GNode["kind"], node: GNode, body: THREE.Group): NodeAnim {
  return {
    body,
    kind,
    tier: node.tier,
    scale: 0,
    target: 1,
    radius: node.radius,
    phase: Math.random() * Math.PI * 2,
    hovered: false,
    pulse: 0,
    status: node.status,
    wobble: 0,
    wobbleAge: 0,
    pull: 0,
    pullDir: new THREE.Vector3(),
    fade: 1,
    fadeTarget: 1,
    fadeables: [],
    glowBase: 0,
    labelAlways: true,
    labelled: false,
  };
}

/** Makes a material follow the node's fading, starting from the node's current fade (it may be dimmed). */
function fadeable(anim: NodeAnim, m: THREE.SpriteMaterial) {
  anim.fadeables.push({ m, base: m.opacity });
  m.opacity *= anim.fade;
}

/** A ring that slowly breathes around a node that needs attention (degraded, down, security). */
function alertRing(pool: ResourcePool, anim: NodeAnim, status: ModelStatus) {
  const m = pool.own(glowMaterial(pool.ringTexture(10), STATUS[status].color, 0.8));
  const s = new THREE.Sprite(m);
  s.scale.setScalar(2.7);
  noPick(s);
  fadeable(anim, m);
  return s;
}

/**
 * A name tag hanging just under a node: HTML laid over the 3D view (crisp text, outside the
 * bloom), with a dot in the family hue, the name, and optionally one line underneath.
 */
function nodeTag(anim: NodeAnim, title: string, sub: string | null, hue: string, kind: "provider" | "model" | "core") {
  const el = document.createElement("div");
  el.className = `node-tag node-tag-${kind}`;
  el.style.setProperty("--hue", hue);
  const dot = document.createElement("span");
  dot.className = "node-tag-dot";
  const text = document.createElement("span");
  text.className = "node-tag-text";
  const name = document.createElement("span");
  name.className = "node-tag-name";
  name.textContent = title;
  text.append(name);
  if (sub) {
    const line = document.createElement("span");
    line.className = "node-tag-sub";
    line.textContent = sub;
    text.append(line);
  }
  el.append(dot, text);
  const wrap = document.createElement("div"); // CSS2DRenderer centres this box on the anchor
  wrap.className = "node-tag-anchor";
  if (anim.fade < 1) wrap.style.opacity = String(anim.fade); // a tag can appear on a dimmed node
  wrap.append(el);
  const tag = new CSS2DObject(wrap);
  tag.position.y = kind === "core" ? -1.5 : -1.12;
  anim.body.add(tag);
  return tag;
}

/**
 * An HTML tag isn't removed from the page with its node's group: take it out explicitly, and
 * detach it so the renderer can't put it back while the group is still in the scene.
 */
function removeTag(anim: NodeAnim) {
  if (anim.label instanceof CSS2DObject) {
    anim.label.removeFromParent();
    anim.label.element.remove();
  }
}

const isAlert = (s: ModelStatus) => ALERT_STATUSES.includes(s);

/** Makes a node wobble like a drop of fluid (and brighten briefly). */
export function kick(anim: NodeAnim, strength: number) {
  anim.wobble = Math.min(1, Math.max(anim.wobble * Math.exp(-3 * anim.wobbleAge), 0) + strength);
  anim.wobbleAge = 0;
}

export function createEngine(pool: ResourcePool, node: GNode): THREE.Group {
  const group = new THREE.Group();
  const body = new THREE.Group();
  group.add(body);

  // A diffuse white core with a gradual falloff into the network, so it stays
  // the focal point without washing out the center.
  const halo = new THREE.Sprite(pool.own(glowMaterial(pool.glow, CORE, 0.26)));
  halo.scale.setScalar(4.6);
  const nebula = new THREE.Sprite(pool.own(glowMaterial(pool.glow, "#FFFFFF", 0.05)));
  nebula.scale.setScalar(7);
  const aura = new THREE.Sprite(pool.own(glowMaterial(pool.glow, "#FFFFFF", 0.2)));
  aura.scale.setScalar(2.5);
  const rays = new THREE.Sprite(pool.own(glowMaterial(pool.starburst(), "#FFFFFF", 0.08)));
  rays.scale.setScalar(4.4);
  const heart = new THREE.Sprite(pool.own(glowMaterial(pool.glow, "#FFFFFF", 0.6)));
  heart.scale.setScalar(1.15);
  const edge = new THREE.Sprite(pool.own(glowMaterial(pool.ringTexture(5), CORE, 0.4)));
  edge.scale.setScalar(2.2);
  const inner = new THREE.Sprite(pool.own(glowMaterial(pool.ringTexture(4), "#FFFFFF", 0.22)));
  inner.scale.setScalar(1.35);

  // Ripples spread out from the core when trains arrive.
  const ripples = Array.from({ length: 4 }, () => {
    const r = new THREE.Sprite(pool.own(glowMaterial(pool.ringTexture(5), "#FFFFFF", 0)));
    r.visible = false;
    r.userData.age = 1;
    return r;
  });

  noPick(nebula, halo, rays, aura, edge, inner, ...ripples);
  body.add(nebula, halo, rays, aura, edge, inner, heart, ...ripples);

  const anim = baseAnim("engine", node, body);
  anim.label = nodeTag(anim, "Live Core", null, CORE, "core");
  let energy = 0.3;
  let sinceRipple = 0;
  let next = 0;
  group.userData.receive = (amount: number) => {
    energy = Math.min(1, energy + amount);
    if (sinceRipple > 0.5) {
      sinceRipple = 0;
      const r = ripples[next++ % ripples.length];
      r.userData.age = 0;
      r.visible = true;
    }
  };
  anim.animate = (t, dt, motion) => {
    energy = Math.max(0.25, energy * Math.exp(-0.9 * dt));
    sinceRipple += dt;
    const breathe = motion ? Math.sin(t * 1.2) : 0;
    (halo.material as THREE.SpriteMaterial).opacity = 0.22 + 0.12 * energy + 0.03 * breathe;
    (aura.material as THREE.SpriteMaterial).opacity = 0.22 + 0.12 * energy;
    (rays.material as THREE.SpriteMaterial).opacity = 0.08 + 0.1 * energy;
    heart.scale.setScalar(1.05 + 0.2 * energy + 0.04 * breathe);
    halo.scale.setScalar(6 + 1 * energy + 0.15 * breathe);
    if (motion) (rays.material as THREE.SpriteMaterial).rotation = t * 0.03;
    inner.scale.setScalar(1.35 + 0.06 * breathe);
    for (const r of ripples) {
      if (!r.visible) continue;
      r.userData.age += dt / 1.8;
      const age = r.userData.age as number;
      if (age >= 1 || !motion) {
        r.visible = false;
        continue;
      }
      r.scale.setScalar(2.2 + 4.5 * age);
      (r.material as THREE.SpriteMaterial).opacity = 0.32 * (1 - age) * (1 - age);
    }
  };
  group.userData.dispose = () => removeTag(anim);
  group.userData.anim = anim;
  return group;
}

const logoTexture = (pool: ResourcePool, node: GNode) => pool.logo(node.name, node.avatar, LOGO_SIZE[node.tier]);
const modelCount = (node: GNode) => plural(node.modelCount ?? 0, "model");

export function createProvider(pool: ResourcePool, node: GNode): THREE.Group {
  const group = new THREE.Group();
  const body = new THREE.Group();
  group.add(body);
  const anim = baseAnim("provider", node, body);

  const glowMat = pool.own(glowMaterial(pool.glow, node.hue, 0));
  const glow = new THREE.Sprite(glowMat);
  const logoMat = pool.own(new THREE.SpriteMaterial({ map: logoTexture(pool, node), transparent: true, depthWrite: false }));
  logoMat.color.set("#e6e6e6"); // near-true logo colours, still just under the bloom threshold
  const logo = new THREE.Sprite(logoMat);
  logo.scale.setScalar(2);
  logo.renderOrder = 2;
  const ringMat = pool.own(glowMaterial(pool.ringTexture(6), node.hue, 0.45));
  const ring = new THREE.Sprite(ringMat);
  ring.scale.setScalar(2.2);
  ring.renderOrder = 3;

  noPick(glow, ring);
  body.add(glow, logo, ring);

  anim.ring = ring;
  anim.glow = glow;
  anim.logo = logo;
  for (const m of [logoMat, ringMat]) fadeable(anim, m);
  // Name tag: the name, and underneath only what matters (how many models).
  anim.makeLabel = () => nodeTag(anim, node.name, modelCount(node), node.hue, "provider");
  setRank(anim, node);
  if (isAlert(node.status)) {
    anim.alert = alertRing(pool, anim, node.status);
    body.add(anim.alert);
  }
  group.userData.dispose = () => {
    [glowMat, logoMat, ringMat, anim.alert?.material].forEach((m) => m && pool.release(m));
    removeTag(anim);
  };
  group.userData.anim = anim;
  return group;
}

export function createModel(pool: ResourcePool, node: GNode): THREE.Group {
  const group = new THREE.Group();
  const body = new THREE.Group();
  group.add(body);
  const anim = baseAnim("model", node, body);

  const glowMat = pool.own(glowMaterial(pool.glow, node.hue, 0));
  const glow = new THREE.Sprite(glowMat);
  const orbMat = pool.own(
    new THREE.SpriteMaterial({ map: pool.orbTexture(), color: new THREE.Color(node.hue), transparent: true, depthWrite: false }),
  );
  const disc = new THREE.Sprite(orbMat);
  disc.scale.setScalar(2);
  disc.renderOrder = 1;
  noPick(glow);
  body.add(glow, disc);

  anim.disc = disc;
  anim.glow = glow;
  fadeable(anim, orbMat);
  anim.makeLabel = () => nodeTag(anim, node.name, null, node.hue, "model");
  setRank(anim, node);
  if (isAlert(node.status)) {
    anim.alert = alertRing(pool, anim, node.status);
    body.add(anim.alert);
  }
  group.userData.dispose = () => {
    [glowMat, orbMat, anim.alert?.material, anim.badge?.material].forEach((m) => m && pool.release(m));
    removeTag(anim);
  };
  group.userData.anim = anim;
  return group;
}

/**
 * Applies a node's rank: its glow, and whether its name is always shown (main providers and
 * the most downloaded models) or only when the focus names it.
 */
function setRank(anim: NodeAnim, node: GNode) {
  if (anim.kind === "engine") return;
  const glow = GLOW[anim.kind];
  anim.tier = node.tier;
  anim.glowBase = glow.opacity[node.tier];
  anim.glow?.scale.setScalar(glow.scale[node.tier]);
  anim.labelAlways = anim.kind === "provider" ? node.tier === 0 : !!node.featured;
  if (anim.labelAlways && !anim.label) anim.label = anim.makeLabel?.();
  if (anim.label) anim.label.visible = anim.labelAlways || anim.labelled;
}

/** Colours belong to the family; a status only adds or removes the attention ring. */
function setStatus(pool: ResourcePool, anim: NodeAnim, status: ModelStatus) {
  if (anim.status === status) return;
  anim.status = status;
  if (anim.alert) {
    anim.body.remove(anim.alert);
    anim.fadeables = anim.fadeables.filter((f) => f.m !== anim.alert!.material);
    pool.release(anim.alert.material);
    anim.alert = undefined;
  }
  if (isAlert(status)) {
    anim.alert = alertRing(pool, anim, status);
    anim.body.add(anim.alert);
  }
}

/**
 * Brings an existing node up to date with its data after a poll: size, status ring, rank and,
 * for a provider, its logo (the avatar or the tier's texture size can change) and model count.
 */
export function updateNode(pool: ResourcePool, anim: NodeAnim, node: GNode) {
  anim.radius = node.radius;
  setStatus(pool, anim, node.status);
  setRank(anim, node);
  if (node.kind !== "provider") return;
  const logo = anim.logo?.material as THREE.SpriteMaterial | undefined;
  const map = logoTexture(pool, node);
  if (logo && logo.map !== map) logo.map = map;
  const sub = anim.label instanceof CSS2DObject ? anim.label.element.querySelector(".node-tag-sub") : null;
  if (sub) sub.textContent = modelCount(node);
}

/** The node pulses once (a metrics or status update). */
export function pulse(anim: NodeAnim) {
  anim.pulse = PULSE_S;
}

/** Sets the colour of a node's name tag dot. */
export function setTagHue(anim: NodeAnim, c: string) {
  if (anim.label instanceof CSS2DObject) {
    (anim.label.element.firstElementChild as HTMLElement | null)?.style.setProperty("--hue", c);
  }
}

/** Recolors a node without changing its status (quality view, or back to the family colour). */
export function setTint(anim: NodeAnim, c: string) {
  if (anim.disc) (anim.disc.material as THREE.SpriteMaterial).color.set(c);
  if (anim.ring) (anim.ring.material as THREE.SpriteMaterial).color.set(c);
  if (anim.glow) (anim.glow.material as THREE.SpriteMaterial).color.set(c);
}

/** Adds, changes or removes the quality view's badge ring. */
export function setBadge(pool: ResourcePool, anim: NodeAnim, badge: "underrated" | "memorises" | null) {
  if (anim.badgeKind === (badge ?? undefined)) return;
  if (anim.badge) {
    anim.body.remove(anim.badge);
    anim.fadeables = anim.fadeables.filter((f) => f.m !== anim.badge!.material);
    pool.release(anim.badge.material);
    anim.badge = undefined;
    anim.badgeKind = undefined;
  }
  if (!badge) return;
  const m = pool.own(glowMaterial(pool.ringTexture(16), BADGE[badge], 1));
  const s = new THREE.Sprite(m);
  s.scale.setScalar(3.2);
  noPick(s);
  fadeable(anim, m);
  anim.body.add(s);
  anim.badge = s;
  anim.badgeKind = badge;
}

/** Focus state of a node: in focus, dimmed, or neutral (no focus anywhere), and whether the focus names it. */
export function setFocus(anim: NodeAnim, visible: boolean, labelled: boolean) {
  anim.fadeTarget = visible ? 1 : DIMMED;
  anim.labelled = labelled;
  if (labelled && !anim.label && anim.makeLabel) anim.label = anim.makeLabel();
  if (anim.label) anim.label.visible = anim.labelAlways || labelled;
}

/**
 * One frame of node animation: eased size, idle float, a slow fluid breathing,
 * the damped wobble triggered by each light train, hover emphasis and focus fading.
 */
export function animateNode(anim: NodeAnim, t: number, dt: number, motion: boolean) {
  const hover = anim.hovered ? 1.12 : 1;
  anim.pulse = Math.max(0, anim.pulse - dt);
  const swell = anim.pulse > 0 ? 1 + 0.15 * Math.sin((anim.pulse / PULSE_S) * Math.PI) : 1;
  const goal = anim.target * hover * swell;
  anim.scale = motion ? anim.scale + (goal - anim.scale) * Math.min(1, dt * 6) : goal;
  const size = Math.max(0.0001, anim.scale * anim.radius);

  let sx = 1;
  let sy = 1;
  let flash = 0;
  if (motion && anim.kind !== "engine") {
    anim.wobbleAge += dt;
    const w = anim.wobble * Math.exp(-3 * anim.wobbleAge);
    const jelly = 0.12 * w * Math.sin(16 * anim.wobbleAge);
    const breathe = 0.02 * Math.sin(t * 1.4 + anim.phase);
    const breathe2 = 0.02 * Math.sin(t * 1.4 + anim.phase + Math.PI / 2);
    sx = 1 + jelly + breathe;
    sy = 1 - jelly + breathe2;
    flash = w;
    const amp = anim.kind === "provider" ? 1.5 : 0.8;
    anim.body.position.set(Math.cos(t * 0.4 + anim.phase) * amp * 0.5, Math.sin(t * 0.5 + anim.phase) * amp, 0);
    anim.body.position.addScaledVector(anim.pullDir, anim.pull * anim.radius * 0.3);
    sy += 0.06 * anim.pull;
    sx -= 0.03 * anim.pull;
  } else {
    anim.body.position.set(0, 0, 0);
  }
  anim.body.scale.set(size * sx, size * sy, size);

  // Focus fading: ease every material toward its resting opacity × fade.
  const fadeMoving = Math.abs(anim.fade - anim.fadeTarget) > 0.004;
  if (fadeMoving) anim.fade += (anim.fadeTarget - anim.fade) * Math.min(1, dt * 7);
  if (fadeMoving) {
    for (const { m, base } of anim.fadeables) m.opacity = base * anim.fade;
    if (anim.label instanceof CSS2DObject) anim.label.element.style.opacity = String(anim.fade);
  }
  // The glow carries hover emphasis and the brief flash when a train leaves.
  if (anim.glow) {
    const boost = (anim.hovered ? 0.18 : 0) + 0.3 * flash;
    (anim.glow.material as THREE.SpriteMaterial).opacity = (anim.glowBase + boost) * anim.fade;
  }
  if (anim.alert) anim.alert.scale.setScalar(motion ? 2.5 + 0.3 * (0.5 + 0.5 * Math.sin(t * 2.5)) : 2.7);
  anim.animate?.(t, dt, motion);
}

/** Frees what a node or a stream owns: its per-object materials and, for a node, its name tag. */
export function disposeObject(object: THREE.Object3D) {
  (object.userData.dispose as (() => void) | undefined)?.();
}

/** Stream states: normal (importance-weighted), lit (focus, white) or dimmed (out of focus). */
export type StreamState = "normal" | "lit" | "dim";

/** How a stream looks: width (scene units), trains per second, and resting opacity. */
export interface StreamStyle {
  width: number;
  rate: number;
  opacity: number;
}

/**
 * A stream's look for its source's activity (0 to 1): importance shows in width, speed and
 * brightness. Provider streams are the main connections; model streams stay faint (3-10 %)
 * until they're in focus.
 */
export function streamStyle(fromProvider: boolean, activity: number): StreamStyle {
  return fromProvider
    ? { width: 0.5 + 0.9 * activity, rate: 0.1 + 0.16 * activity, opacity: 0.22 + 0.22 * activity }
    : { width: 0.15 + 0.25 * activity, rate: 0.05 + 0.11 * activity, opacity: 0.03 + 0.07 * activity };
}

/** A tube carrying trains of light from a node into the core. */
export function createStream(pool: ResourcePool, colorHex: string, style: StreamStyle, phase: number): THREE.Mesh {
  const material = pool.streamMaterial(colorHex, style.rate, phase, style.opacity);
  const mesh = new THREE.Mesh(pool.tube, material);
  noPick(mesh);
  mesh.userData.width = style.width;
  mesh.userData.rate = style.rate;
  mesh.userData.phase = phase;
  mesh.userData.opacity = style.opacity;
  mesh.userData.color = colorHex;
  mesh.userData.state = "normal";
  mesh.userData.dispose = () => pool.release(material);
  return mesh;
}

const uniforms = (mesh: THREE.Mesh) => (mesh.material as THREE.ShaderMaterial).uniforms;

/** Opacity and colour for the stream's state. */
function paintStream(mesh: THREE.Mesh) {
  const u = uniforms(mesh);
  const state = mesh.userData.state as StreamState;
  const base = mesh.userData.opacity as number;
  u.uOpacity.value = state === "lit" ? Math.min(0.9, base * 2.5 + 0.35) : state === "dim" ? base * 0.25 : base;
  u.uColor.value.set(state === "lit" ? CORE : (mesh.userData.color as string));
}

export function setStreamColor(mesh: THREE.Mesh, colorHex: string) {
  mesh.userData.color = colorHex;
  if (mesh.userData.state !== "lit") uniforms(mesh).uColor.value.set(colorHex);
}

export function setStreamState(mesh: THREE.Mesh, state: StreamState) {
  if (mesh.userData.state === state) return;
  mesh.userData.state = state;
  paintStream(mesh);
}

/** Restyles a stream when its source's activity changes; at time `t` its train stays where it is. */
export function setStreamStyle(mesh: THREE.Mesh, style: StreamStyle, t: number) {
  const d = mesh.userData;
  if (d.width === style.width && d.rate === style.rate && d.opacity === style.opacity) return;
  // Same head position at t with the new rate: fract(t × rate + phase) is unchanged.
  const phase = pulseHead(t, d.rate, d.phase) - t * style.rate;
  d.phase = phase - Math.floor(phase);
  d.rate = style.rate;
  d.width = style.width;
  d.opacity = style.opacity;
  const u = uniforms(mesh);
  u.uRate.value = d.rate;
  u.uPhase.value = d.phase;
  mesh.scale.x = mesh.scale.z = style.width;
  paintStream(mesh);
}

/** Stretches a stream between two points, stopping at the nodes' edges. */
export function placeStream(
  mesh: THREE.Mesh,
  start: THREE.Vector3Like,
  end: THREE.Vector3Like,
  startGap: number,
  endGap: number,
) {
  const s = new THREE.Vector3(start.x, start.y, start.z);
  const e = new THREE.Vector3(end.x, end.y, end.z);
  const dir = e.clone().sub(s);
  const full = dir.length();
  if (full < 1e-3) return;
  dir.divideScalar(full);
  const length = Math.max(0.1, full - startGap - endGap);
  s.addScaledVector(dir, startGap);
  mesh.position.copy(s).addScaledVector(dir, length / 2);
  mesh.quaternion.setFromUnitVectors(UP, dir);
  const width = mesh.userData.width as number;
  mesh.scale.set(width, length, width);
  uniforms(mesh).uLength.value = length;
}
