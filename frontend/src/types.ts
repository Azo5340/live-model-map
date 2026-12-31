export interface Metrics {
  cost_per_1k_tokens: number | null;
  context_window: number | null;
  elo_score: number | null;
  /** Best OpenRouter provider's uptime over the last 30 min, in %. */
  availability_pct?: number | null;
}

export interface Usage {
  download_count_24h: number | null;
}

export interface AIModel {
  id: string;
  name: string;
  provider: string;
  parent_model_id: string | null;
  metrics: Metrics;
  usage: Usage;
  status: ModelStatus | null;
  status_detail: string | null;
  security?: SecurityScan | null;
  updated_at: string;
}

/** Hugging Face's scan of the model repo's files (malware, unsafe pickles). */
interface SecurityScan {
  scanned: boolean;
  issues: { path: string; level: "unsafe" | "suspicious" }[];
}

export type ModelStatus = "operational" | "degraded" | "down" | "security_incident" | "unknown";

export interface Graph {
  nodes: AIModel[];
  links: { source: string; target: string }[];
  /** Provider logos from Hugging Face, keyed by provider name. */
  providers?: Providers;
}

export type Providers = Record<string, { avatar: string | null; checked_at: string }>;

export interface Checkup {
  ts: string;
  duration_s: number;
  full: boolean;
  total: number;
  checked_status: number;
  added_count: number;
  status_changes: { id: string; name: string; from: ModelStatus | null; to: ModelStatus }[];
  metric_changes: number;
  errors: string[];
  error_count: number;
}

export type TodoKind = "security_incident" | "down" | "degraded" | "new_model";

export interface TodoItem {
  id: string;
  kind: TodoKind;
  title: string;
  model_id: string;
  model_name: string;
  detail: string | null;
  since: string;
}

export interface Todo {
  items: TodoItem[];
}

/** One score on a set of problems, with its 95% margin of error. */
export interface EvalScore {
  k: number;
  n: number;
  lo: number;
  hi: number;
}

/** Results of the daily reasoning evaluation for one model (eval.json). */
export interface ModelEval {
  known: EvalScore | null;
  modified: EvalScore | null;
  /** Harder versions with one or two extra steps (GSM-Symbolic P1 and P2). */
  harder?: EvalScore | null;
  drop: { mean: number; lo: number; hi: number } | null;
  memorises: boolean;
  truncated: number;
  /** Median tokens written per answer, hidden reasoning included. */
  tokens?: number | null;
  claimed_gsm8k: number | null;
  quality: { value: number; lo: number | null; hi: number | null; source: "both" | "measured" | "arena" } | null;
  /** Clearly out-reasons a model downloaded at least 10× more (the models are listed in `beats`). */
  underrated: boolean;
  beats?: string[];
  tied_with: string[];
  downloads: number;
}

export interface EvalSummary {
  generated_at: string;
  budget_usd: number;
  spent_usd: number;
  problems: number;
  /** Harder problems asked (P1 and P2 together). */
  harder?: number;
  /** Longest reply allowed, in tokens; absent from older eval.json files, whose limit was 4,000. */
  max_tokens?: number;
  scale: "arena" | "separate";
  popularity: { spearman: number; lo: number; hi: number; n: number } | null;
  /**
   * Widest token gap among the most accurate models where the verbose one is no more accurate
   * than the lean one (the 95% upper bound of its accuracy edge is at most 2 points).
   */
  efficiency?: {
    lean: string;
    verbose: string;
    /** Ratio of median tokens per answer (verbose / lean), with its 95% CI. */
    ratio: number;
    lo: number;
    hi: number;
    /** Median tokens per answer on the questions both answered. */
    lean_tokens: number;
    verbose_tokens: number;
    /** Share answered right (0–1) on those same questions; absent from older eval.json files. */
    lean_accuracy?: number;
    verbose_accuracy?: number;
  } | null;
  headline: string | null;
  names: Record<string, string>;
  models: Record<string, ModelEval>;
}
