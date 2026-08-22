export type Model = { model_id: string; provider: string; display_name: string; family: string; generation: string; enabled: boolean; input_price_per_1m: number | null; output_price_per_1m: number | null; price_currency?: string; price_verified_at?: string | null; price_effective_date?: string | null; price_source?: string | null; notes?: string };
export type Task = { task_id: string; benchmark_version: string; validity: string; task_type: string; difficulty: string; allowed_tools: string[]; prompt: string };
export type Experiment = { experiment_id: string; name: string; mode: string; status: string; manifest_hash: string | null; manifest: Record<string, any>; planned_runs?: number; run_counts?: Record<string, number>; retry_summary?: { counts: Record<string, number>; total: number; queued: number; in_progress: number; retryable_failures: number }; cost_tracking?: { complete: boolean; status: string; currency: string; missing_model_ids: string[]; message: string }; actual_cost_usd: number; created_at: string };
export type Run = { run_id: string; model_id: string; provider: string; harness_id: string; task_id: string; status: string; score: number | null; cost_usd: number; total_tokens: number; tool_calls: number; failure_type?: string; error_code?: string; execution_latency_ms: number };

const parse = async <T,>(response: Response): Promise<T> => {
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(body.detail ?? `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
};

export const api = {
  get: <T,>(path: string) => fetch(`/api${path}`).then(parse<T>),
  post: <T,>(path: string, body?: unknown) => fetch(`/api${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) }).then(parse<T>),
  patch: <T,>(path: string, body: unknown) => fetch(`/api${path}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then(parse<T>)
};
