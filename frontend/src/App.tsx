import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { Snapshot } from "./api";
import CheckupLog from "./components/CheckupLog";
import AboutCard from "./components/AboutCard";
import FindingsCard from "./components/FindingsCard";
import MapLegend from "./components/MapLegend";
import MethodPanel from "./components/MethodPanel";
import ModelSearch from "./components/ModelSearch";
import ProviderPanel from "./components/ProviderPanel";
import SidePanel from "./components/SidePanel";
import TodoList from "./components/TodoList";
import { ago, plural, providerOfNodeId, STATUS, statusOf } from "./format";
import type { Network3DHandle } from "./network3d/Network3D";
import type { AIModel, Checkup, EvalSummary, ModelStatus, Providers, TodoItem } from "./types";
import { useLiveData } from "./useLiveData";
import { probeWebGL, useReducedMotion } from "./useReducedMotion";

// three.js is large: load the 3D view on its own so the rest of the page paints first.
const Network3D = lazy(() => import("./network3d/Network3D"));

/** How long a model stays marked as just updated; the map pulses its node once. */
const FLASH_MS = 1500;
/** The check-up runs every 15 min; well past that, GitHub probably skipped or paused it. */
const STALE_MS = 40 * 60_000;
type Tab = "issues" | "new" | "history";

export default function App() {
  const [models, setModels] = useState<Map<string, AIModel>>(new Map());
  const [providers, setProviders] = useState<Providers>({});
  const [checkups, setCheckups] = useState<Checkup[]>([]);
  const [todo, setTodo] = useState<TodoItem[]>([]);
  const [tab, setTab] = useState<Tab>("issues");
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [flashes, setFlashes] = useState<ReadonlySet<string>>(new Set());
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [evaluation, setEvaluation] = useState<EvalSummary | null>(null);
  const [colorMode, setColorMode] = useState<"status" | "quality">("status");
  const [methodOpen, setMethodOpen] = useState(false);
  const closeMethod = useCallback(() => setMethodOpen(false), []);
  const [, setTick] = useState(0);
  const reducedMotion = useReducedMotion();
  const network = useRef<Network3DHandle>(null);
  const sidebarClose = useRef<HTMLButtonElement>(null);
  const modelsRef = useRef(models);
  modelsRef.current = models;
  // WebGL can be missing from the start (browser turned it off) or taken away later (GPU crash):
  // both show what happened and a way to bring the 3D view back without reloading.
  const [gl, setGl] = useState(probeWebGL);
  const webgl = gl.ok;
  const [glLost, setGlLost] = useState(false);
  const [viewKey, setViewKey] = useState(0);
  const retry3D = useCallback(() => {
    const probe = probeWebGL();
    setGl(probe);
    setGlLost(false);
    if (probe.ok) setViewKey((k) => k + 1);
  }, []);

  const flash = useCallback((id: string) => {
    setFlashes((f) => new Set(f).add(id));
    window.setTimeout(
      () =>
        setFlashes((f) => {
          const next = new Set(f);
          next.delete(id);
          return next;
        }),
      FLASH_MS,
    );
  }, []);

  // Each poll returns the whole map; diff it against what's on screen to animate changes.
  // A file that couldn't be read this time keeps what it showed before.
  const onSnapshot = useCallback(
    (s: Snapshot) => {
      const before = modelsRef.current;
      for (const m of s.graph.nodes) {
        const old = before.get(m.id);
        if (old && old.updated_at !== m.updated_at) flash(m.id);
      }
      setModels(new Map(s.graph.nodes.map((m) => [m.id, m])));
      setProviders((prev) => {
        const next = s.graph.providers ?? {};
        return JSON.stringify(prev) === JSON.stringify(next) ? prev : next;
      });
      if (s.checkups) setCheckups(s.checkups);
      if (s.todo) setTodo(s.todo);
      const next = s.evaluation;
      if (next) setEvaluation((prev) => (prev?.generated_at === next.generated_at ? prev : next));
    },
    [flash],
  );

  const { state: fetchState, error: loadError } = useLiveData(onSnapshot);

  // Refresh the "X min ago" labels.
  useEffect(() => {
    const id = window.setInterval(() => setTick((t) => t + 1), 30_000);
    return () => window.clearInterval(id);
  }, []);

  // On small screens the sidebar opens over the map: move focus into it.
  useEffect(() => {
    if (sidebarOpen) sidebarClose.current?.focus();
  }, [sidebarOpen]);

  const selected = selectedId ? models.get(selectedId) : undefined;
  const selectedProvider = selectedId ? providerOfNodeId(selectedId) : null;
  // Map clicks, the search and the lists all select through here. Closing the panel gives focus
  // back to whatever opened it (a list item, a search result), since the panel takes it on opening.
  const selectedRef = useRef(selectedId);
  selectedRef.current = selectedId;
  const returnFocus = useRef<HTMLElement | null>(null);
  const select = useCallback((id: string) => {
    if (selectedRef.current === null && document.activeElement instanceof HTMLElement) {
      returnFocus.current = document.activeElement;
    }
    setSelectedId(id);
    setSidebarOpen(false);
  }, []);
  const clearSelection = useCallback(() => {
    setSelectedId(null);
    returnFocus.current?.focus({ preventScroll: true });
    returnFocus.current = null;
  }, []);

  // Escape returns to the global view, unless it's closing the method dialog or clearing the search.
  const methodOpenRef = useRef(false);
  methodOpenRef.current = methodOpen;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || methodOpenRef.current) return;
      if (e.target instanceof HTMLInputElement && e.target.value) return;
      clearSelection();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [clearSelection]);

  const statusCounts = useMemo(() => {
    const counts = Object.fromEntries(Object.keys(STATUS).map((k) => [k, 0])) as Record<ModelStatus, number>;
    for (const m of models.values()) counts[statusOf(m)]++;
    return counts;
  }, [models]);
  const providerCount = useMemo(() => new Set([...models.values()].map((m) => m.provider)).size, [models]);

  const lastCheckup = checkups[0];
  const stale = lastCheckup && Date.now() - new Date(lastCheckup.ts).getTime() > STALE_MS;
  const statusColor =
    fetchState === "error" || stale
      ? STATUS.down.color
      : fetchState === "loading"
        ? STATUS.degraded.color
        : lastCheckup
          ? STATUS.operational.color
          : STATUS.unknown.color;
  // The lists, split by what they mean: problems now, models just added, and the check-up log.
  const issues = todo.filter((t) => t.kind !== "new_model");
  const newModels = todo.filter((t) => t.kind === "new_model");
  const tabs: { id: Tab; label: string }[] = [
    { id: "issues", label: `Issues${issues.length ? ` ${issues.length}` : ""}` },
    { id: "new", label: `New${newModels.length ? ` ${newModels.length}` : ""}` },
    { id: "history", label: "History" },
  ];

  return (
    <div className="flex h-full flex-col">
      <header className="flex items-center gap-3 border-b border-white/5 bg-ink px-4 py-2.5">
        <button
          className="flex items-center gap-1.5 rounded-lg border border-slate-700 px-2 py-0.5 text-sm text-slate-300 sm:hidden"
          onClick={() => setSidebarOpen((v) => !v)}
          aria-expanded={sidebarOpen}
          aria-label="About, search and lists"
        >
          ☰ <span className="text-xs">About</span>
        </button>
        <h1 className="text-[19px] font-medium tracking-tight">Live Model Map</h1>
        <span className="hidden text-sm text-slate-400 md:inline">
          {plural(models.size, "model")} · {plural(providerCount, "provider")}
        </span>

        <div className="ml-auto flex items-center gap-3">
          <span className="hidden items-center gap-1.5 text-xs text-slate-400 sm:flex" title={loadError ?? undefined}>
            <span className="h-2 w-2 rounded-full" style={{ background: statusColor }} />
            {fetchState === "error"
              ? "Data unreachable"
              : fetchState === "loading"
                ? "Loading…"
                : lastCheckup
                  ? `Last check-up ${ago(lastCheckup.ts)}`
                  : "No check-up yet"}
          </span>
        </div>
      </header>

      <div className="relative flex min-h-0 flex-1">
        {sidebarOpen && (
          // Tapping beside the open sidebar closes it; keyboard users have its Close button.
          <div aria-hidden onClick={() => setSidebarOpen(false)} className="absolute inset-0 z-20 bg-black/50 sm:hidden" />
        )}
        <aside
          aria-label="Overview and lists"
          className={`${
            sidebarOpen ? "flex" : "hidden"
          } absolute inset-y-0 left-0 z-30 w-72 shrink-0 flex-col border-r border-white/5 bg-panel sm:static sm:flex sm:w-56 lg:w-72`}
        >
          <div className="flex justify-end border-b border-slate-800 px-2 py-1 sm:hidden">
            <button
              ref={sidebarClose}
              onClick={() => setSidebarOpen(false)}
              className="rounded px-2 py-1 text-sm text-slate-300 hover:text-slate-100"
            >
              ✕ Close
            </button>
          </div>
          <ModelSearch models={models} onSelect={select} />
          <div className="min-h-0 flex-1 overflow-y-auto">
            <AboutCard
              models={models.size}
              providers={providerCount}
              issues={statusCounts.degraded + statusCounts.down + statusCounts.security_incident}
              updated={lastCheckup ? ago(lastCheckup.ts) : null}
            />
            {evaluation && <FindingsCard evaluation={evaluation} onOpenMethod={() => setMethodOpen(true)} />}
            <div role="group" aria-label="Lists" className="sticky top-0 z-10 flex gap-1 border-b border-slate-800 bg-panel p-2">
              {tabs.map((t) => (
                <button
                  key={t.id}
                  onClick={() => setTab(t.id)}
                  aria-pressed={tab === t.id}
                  className={`flex-1 whitespace-nowrap rounded-lg px-1.5 py-1 text-xs ${
                    tab === t.id ? "bg-white/[0.08] text-white" : "text-slate-400 hover:text-white"
                  }`}
                >
                  {t.label}
                </button>
              ))}
            </div>
            {tab === "issues" && (
              <TodoList items={issues} onSelect={select} empty="No issues right now: every model we can check is running." />
            )}
            {tab === "new" && <TodoList items={newModels} onSelect={select} empty="No new models in the last few days." />}
            {tab === "history" && <CheckupLog checkups={checkups} />}
          </div>
        </aside>

        <main className="relative min-w-0 flex-1 overflow-hidden">
          {webgl ? (
            <Suspense fallback={<div className="absolute inset-0 grid place-items-center text-sm text-slate-400">Loading the 3D network…</div>}>
              <Network3D
                key={viewKey}
                onContextLost={setGlLost}
                ref={network}
                models={models}
                providers={providers}
                selectedId={selectedId}
                flashes={flashes}
                onSelect={select}
                onClear={clearSelection}
                reducedMotion={reducedMotion}
                colorMode={evaluation ? colorMode : "status"}
                evaluation={evaluation}
              />
            </Suspense>
          ) : (
            <div className="absolute inset-0 grid place-items-center p-6 text-center text-sm text-slate-400">
              <div className="max-w-md space-y-3">
                <p className="text-base text-slate-100">Your browser has turned off 3D graphics</p>
                <p>
                  The map needs WebGL. Quitting and reopening the browser usually brings it back; if not, check that
                  hardware acceleration is on in its settings. The lists on the left still work.
                </p>
                {gl.reason && <p className="text-xs text-slate-400">Browser says: {gl.reason}</p>}
                <button
                  onClick={retry3D}
                  className="rounded-lg border border-white/15 px-3 py-1.5 text-slate-100 hover:border-white/40"
                >
                  Try again
                </button>
              </div>
            </div>
          )}
          {webgl && glLost && (
            <div className="absolute inset-x-3 bottom-4 z-20 mx-auto flex max-w-md items-center gap-3 rounded-xl border border-white/15 bg-panel/95 px-4 py-3 text-sm">
              <p className="flex-1 text-slate-300">The browser interrupted the 3D view. It usually comes back on its own.</p>
              <button
                onClick={retry3D}
                className="shrink-0 rounded-lg border border-white/15 px-3 py-1.5 text-slate-100 hover:border-white/40"
              >
                Restart 3D
              </button>
            </div>
          )}

          <div className="pointer-events-none absolute right-3 top-3 z-10 flex flex-col items-end gap-2">
            {evaluation && (
              <div className="pointer-events-auto flex rounded-lg border border-white/5 bg-panel/90 p-0.5 text-xs">
                {(["status", "quality"] as const).map((mode) => (
                  <button
                    key={mode}
                    onClick={() => setColorMode(mode)}
                    aria-pressed={colorMode === mode}
                    className={`rounded-lg px-2.5 py-1 ${
                      colorMode === mode ? "bg-white/[0.08] text-white" : "text-slate-400 hover:text-white"
                    }`}
                  >
                    {mode === "status" ? "Network" : "Quality"}
                  </button>
                ))}
              </div>
            )}
            <MapLegend mode={evaluation ? colorMode : "status"} statusCounts={statusCounts} />
            {webgl && (
              <button
                onClick={() => network.current?.resetCamera()}
                className="pointer-events-auto rounded-lg border border-white/5 bg-panel/90 px-3 py-1.5 text-xs text-slate-300 hover:border-white/15 hover:text-slate-100"
              >
                Reset view
              </button>
            )}
          </div>

          <div className="pointer-events-none absolute bottom-10 left-3 right-3 z-10 flex flex-col gap-2 sm:right-auto sm:max-w-md">
            {fetchState === "error" && models.size === 0 && (
              <Notice color={STATUS.down.color}>
                No data found: the first check-up may not have run yet. ({loadError})
              </Notice>
            )}
            {stale && (
              <Notice color={STATUS.degraded.color}>
                No check-up for {ago(lastCheckup.ts).replace(" ago", "")}. GitHub may have paused the workflow (see the
                repository's Actions tab).
              </Notice>
            )}
          </div>
        </main>

        {selected && (
          <div className="absolute inset-0 z-20 md:static md:inset-auto">
            <SidePanel model={selected} evaluation={evaluation} onClose={clearSelection} />
          </div>
        )}
        {selectedProvider && (
          <div className="absolute inset-0 z-20 md:static md:inset-auto">
            <ProviderPanel
              provider={selectedProvider}
              models={models}
              providers={providers}
              onSelect={select}
              onClose={clearSelection}
            />
          </div>
        )}
      </div>
      {methodOpen && evaluation && <MethodPanel evaluation={evaluation} onClose={closeMethod} />}
    </div>
  );
}

/** A problem with the data itself, shown over the map. */
function Notice({ color, children }: { color: string; children: ReactNode }) {
  return (
    <p className="flex items-start gap-2 rounded-lg border border-white/10 bg-panel/95 px-3 py-2 text-sm text-slate-200">
      <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full" style={{ background: color }} />
      <span>{children}</span>
    </p>
  );
}
