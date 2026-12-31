/**
 * Adaptive quality: watches the frame rate and trades looks for speed on slower machines, one
 * level at a time, then steps back up when the GPU has room again. Levels are numbered from 0
 * (best); what each level means is up to the caller, who applies them.
 */

/** The frame rate is measured over windows of this length. */
const WINDOW_MS = 2000;
/** Below this frame rate the quality steps down: a slowly turning map still reads as smooth at 30. */
const MIN_FPS = 30;
/** Above this frame rate a lowered quality steps back up. */
const GOOD_FPS = 45;
/** Slow windows in a row before a step down. */
const SLOW_WINDOWS = 2;
/**
 * Fast windows in a row before a step up: a few to return to a level that hasn't proved too
 * slow, many (30 s) to go above one that has, so the view doesn't flip between two levels.
 */
const QUICK_RECOVERY = 3;
const CAREFUL_RECOVERY = 15;
/** A step down is on trial for this many windows, and kept only if it raised the frame rate this much. */
const TRIAL_WINDOWS = 2;
const MIN_GAIN = 1.15;
/** After a step down that bought nothing, the next try waits this long. */
const RETRY_MS = 300_000;

/** Pixel ratios worth trying, best first: full, 1.5×, 1.25×, 1×, each only once (a 1× screen has one). */
export function pixelRatios(full: number): number[] {
  return [...new Set([full, 1.5, 1.25, 1].map((r) => Math.min(full, r)))];
}

/** A quality controller for `levels` levels, measuring from `now` (ms). */
export function adaptiveQuality(levels: number, now: number) {
  let level = 0;
  let frames = 0;
  let windowStart = now;
  let slow = 0;
  let fast = 0;
  // The best level that hasn't proved too slow: going back above it needs a long calm spell.
  let floor = 0;
  // A step down on trial: the level it left, the frame rate before, and the rates measured since.
  let trial: { from: number; before: number; samples: number[] } | null = null;
  let noStepUntil = 0;

  /** The level to switch to after a window at `fps`, or null to stay. */
  const judge = (fps: number, t: number): number | null => {
    slow = fps < MIN_FPS ? slow + 1 : 0;
    fast = fps > GOOD_FPS ? fast + 1 : 0;
    if (trial) {
      slow = 0;
      fast = 0;
      trial.samples.push(fps);
      if (trial.samples.length < TRIAL_WINDOWS) return null;
      const { from, before, samples } = trial;
      trial = null;
      if (samples.reduce((a, b) => a + b, 0) / samples.length >= before * MIN_GAIN) return null;
      // The slowness isn't about what this step gave up: take it back, and wait before trying again.
      floor = from;
      noStepUntil = t + RETRY_MS;
      return from;
    }
    if (slow >= SLOW_WINDOWS && level < levels - 1 && t >= noStepUntil) {
      slow = 0;
      trial = { from: level, before: fps, samples: [] };
      floor = Math.max(floor, level + 1);
      return level + 1;
    }
    if (level > 0 && fast >= (level - 1 < floor ? CAREFUL_RECOVERY : QUICK_RECOVERY)) {
      fast = 0;
      floor = Math.min(floor, level - 1);
      return level - 1;
    }
    return null;
  };

  return {
    /**
     * Counts a drawn frame. At the end of a window, returns the new level if it changes, else
     * null. A window that isn't `judged` (the layout still settling, the tab hidden) passes
     * without a verdict.
     */
    frame(t: number, judged: boolean): number | null {
      frames++;
      if (t - windowStart < WINDOW_MS) return null;
      const fps = (frames * 1000) / (t - windowStart);
      frames = 0;
      windowStart = t;
      if (!judged) {
        slow = 0;
        fast = 0;
        return null;
      }
      const next = judge(fps, t);
      if (next !== null) level = next;
      return next;
    },
    /** Starts a fresh window: a hidden tab draws no frames, and that says nothing about the GPU. */
    restart(t: number) {
      frames = 0;
      windowStart = t;
    },
  };
}
