import type { Checkup, EvalSummary, Graph, Todo, TodoItem } from "./types";

/** A request still unanswered after this long is given up, so the next poll can run. */
const TIMEOUT_MS = 30_000;

// The check-up pipeline publishes these files next to the site (data/*.json).
// The query string busts GitHub Pages' cache so each poll sees the latest pass.
async function getJSON<T>(name: string): Promise<T> {
  const url = `${import.meta.env.BASE_URL}data/${name}.json?t=${Date.now()}`;
  const res = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(TIMEOUT_MS) });
  if (!res.ok) throw new Error(`${res.status} ${res.statusText} — ${name}.json`);
  return res.json();
}

/** The map needs models.json; the other files are undefined when they can't be read. */
export interface Snapshot {
  graph: Graph;
  checkups?: Checkup[];
  todo?: TodoItem[];
  /** Reasoning evaluation; also undefined until its first run. */
  evaluation?: EvalSummary;
}

const optional = <T>(name: string): Promise<T | undefined> => getJSON<T>(name).catch(() => undefined);

export async function fetchSnapshot(): Promise<Snapshot> {
  const [graph, checkups, todo, evaluation] = await Promise.all([
    getJSON<Snapshot["graph"]>("models"),
    optional<Checkup[]>("checkups"),
    optional<Todo>("todo"),
    optional<EvalSummary>("eval"),
  ]);
  return { graph, checkups, todo: todo?.items, evaluation };
}
