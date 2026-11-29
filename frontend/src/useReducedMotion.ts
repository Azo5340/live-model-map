import { useEffect, useState } from "react";

/** True when the user asked the OS for reduced motion. */
export function useReducedMotion(): boolean {
  const [reduced, setReduced] = useState(
    () => typeof matchMedia !== "undefined" && matchMedia("(prefers-reduced-motion: reduce)").matches,
  );
  useEffect(() => {
    const mq = matchMedia("(prefers-reduced-motion: reduce)");
    const onChange = () => setReduced(mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);
  return reduced;
}

/**
 * WebGL is required for the 3D view. Returns whether the browser will create a WebGL context
 * and, when it won't, the reason it gives (e.g. GPU access turned off after crashes).
 * The test context is released right away so it doesn't count against the browser's limit.
 */
export function probeWebGL(): { ok: boolean; reason: string | null } {
  let reason: string | null = null;
  try {
    const canvas = document.createElement("canvas");
    canvas.addEventListener("webglcontextcreationerror", (e) => {
      reason = (e as WebGLContextEvent).statusMessage || reason;
    });
    const gl = canvas.getContext("webgl2") ?? canvas.getContext("webgl");
    if (!gl) return { ok: false, reason };
    gl.getExtension("WEBGL_lose_context")?.loseContext();
    return { ok: true, reason: null };
  } catch (e) {
    return { ok: false, reason: e instanceof Error ? e.message : String(e) };
  }
}
