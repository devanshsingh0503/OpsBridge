export type RoleName = "admin" | "engineer" | "viewer";

export interface AuthUser {
  user_id: string;
  tenant_id: string;
  email: string;
  role: RoleName;
}

export interface Incident {
  id: string;
  webhook_id: string;
  trace_id: string;
  title: string;
  status: string;
  severity: string | null;
  category: string | null;
  root_cause_hypothesis: string | null;
  confidence: number | null;
  proposed_action: string | null;
  citations_json: { chunk_id: string; quote: string }[];
  recommended_steps: string[];
  prompt_version: string | null;
  model_name: string | null;
  total_cost_usd: string;
  created_at: string;
}

export interface TraceSpan {
  id: string;
  trace_id: string;
  span_name: string;
  status: "ok" | "error";
  started_at: string;
  duration_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: number;
  metadata_json: Record<string, unknown>;
}

export interface TraceWaterfall {
  trace_id: string;
  total_duration_ms: number;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  total_cost_usd: number;
  spans: TraceSpan[];
}

export interface DLQItem {
  id: string;
  webhook_id: string;
  trace_id: string;
  error_type: string;
  error_message: string;
  stack_trace: string | null;
  attempts: number;
  status: string;
  replay_count: number;
  last_failed_at: string;
}

export interface EvalRun {
  id: string;
  git_sha: string;
  prompt_version: string;
  model_name: string;
  dataset_version: string;
  total_cases: number;
  severity_macro_f1: number;
  citation_valid_rate: number;
  injection_pass_rate: number;
  tool_accuracy: number;
  p95_latency_ms: number;
  cost_per_1k_usd: number;
  passed_gate: boolean;
  created_at: string;
}

export interface IntegrationItem {
  provider: "github" | "stripe" | "slack" | "github_api" | "pagerduty";
  webhook_path: string;
  secret_hint: string;
  key_version: number;
  active: boolean;
  expires_at: string | null;
  created_at: string;
}

export interface TenantSettings {
  tenant_slug: string;
  tenant_name: string;
  plan: string;
  rate_limit_rpm: number;
  slack_webhook_configured: boolean;
  slack_webhook_hint: string | null;
  oncall_webhook_configured: boolean;
  oncall_webhook_hint: string | null;
  pagerduty_configured: boolean;
  github_api_configured: boolean;
  github_repo: string | null;
  auto_dispatch_enabled: boolean;
  integrations: IntegrationItem[];
}

export interface DeploymentItem {
  id: string;
  service: string;
  environment: string;
  commit_sha: string;
  status: string;
  actor: string | null;
  deployed_at: string;
}

export interface UserItem {
  id: string;
  email: string;
  role: RoleName;
  is_active: boolean;
  token_version: number;
  last_login_at: string | null;
  created_at: string;
}

export interface AuditLogItem {
  id: string;
  actor_user_id: string | null;
  action: string;
  resource_type: string;
  resource_id: string | null;
  details_json: Record<string, unknown>;
  created_at: string;
}

export interface RunbookItem {
  id: string;
  title: string;
  content_hash: string;
  chunk_count: number;
  created_at: string;
}

const rawApiUrl = process.env.NEXT_PUBLIC_API_URL;
export const API_BASE =
  rawApiUrl === undefined
    ? "http://localhost:8000"
    : rawApiUrl === "/"
      ? ""
      : rawApiUrl.replace(/\/+$/, "");

const MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export function getCsrfTokenFromCookie(): string | null {
  if (typeof document === "undefined") return null;
  const match = document.cookie
    .split("; ")
    .find((row) => row.startsWith("opsbridge_csrf="));
  return match ? decodeURIComponent(match.split("=").slice(1).join("=")) : null;
}

export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const method = (init.method || "GET").toUpperCase();
  const headers = new Headers(init.headers);
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (MUTATING_METHODS.has(method)) {
    const csrf = getCsrfTokenFromCookie();
    if (csrf) headers.set("X-CSRF-Token", csrf);
  }
  return fetch(`${API_BASE}${path}`, {
    ...init,
    method,
    headers,
    credentials: "include",
  });
}

export const DEMO_INCIDENTS: Incident[] = [
  {
    id: "inc-1",
    webhook_id: "wh-101",
    trace_id: "trc-pg-53300",
    title: "[GitHub] FATAL 53300 remaining connection slots are reserved",
    status: "awaiting_approval",
    severity: "P0",
    category: "database",
    root_cause_hypothesis:
      "PostgreSQL connection pool exhausted after worker replica scale-out exceeded max_connections.",
    confidence: 0.94,
    proposed_action: "page_oncall",
    citations_json: [
      { chunk_id: "chk-01a", quote: "Postgres Connection Pool Exhaustion > Immediate Mitigation" },
    ],
    recommended_steps: [
      "Inspect pg_stat_activity grouped by state",
      "Terminate idle-in-transaction sessions >5m",
      "Confirm PgBouncer pooling and roll back recent release if leaking",
    ],
    prompt_version: "triage_v1",
    model_name: "gemini-2.5-flash",
    total_cost_usd: "0.000494",
    created_at: "2026-12-19T14:20:00Z",
  },
];

export const DEMO_TRACE: TraceWaterfall = {
  trace_id: "trc-pg-53300",
  total_duration_ms: 1412.6,
  total_prompt_tokens: 600,
  total_completion_tokens: 185,
  total_cost_usd: 0.000643,
  spans: [
    {
      id: "sp-1",
      trace_id: "trc-pg-53300",
      span_name: "gateway.ingest",
      status: "ok",
      started_at: "2026-12-19T14:20:00.000Z",
      duration_ms: 18.4,
      prompt_tokens: 0,
      completion_tokens: 0,
      cost_usd: 0,
      metadata_json: { provider: "github", hmac: "valid" },
    },
    {
      id: "sp-2",
      trace_id: "trc-pg-53300",
      span_name: "llm.triage_step_1",
      status: "ok",
      started_at: "2026-12-19T14:20:00.060Z",
      duration_ms: 482.1,
      prompt_tokens: 140,
      completion_tokens: 45,
      cost_usd: 0.000155,
      metadata_json: { model: "gemini-2.5-flash", prompt_version: "triage_v1" },
    },
    {
      id: "sp-3",
      trace_id: "trc-pg-53300",
      span_name: "tool.search_runbook",
      status: "ok",
      started_at: "2026-12-19T14:20:00.550Z",
      duration_ms: 64.8,
      prompt_tokens: 0,
      completion_tokens: 0,
      cost_usd: 0,
      metadata_json: { mode: "hybrid_rrf", top_k: 5 },
    },
  ],
};

export const DEMO_DLQ: DLQItem[] = [
  {
    id: "dlq-1",
    webhook_id: "wh-909",
    trace_id: "trc-err-909",
    error_type: "TimeoutError",
    error_message: "Upstream LLM request timed out after 25s across 5 jittered retry attempts.",
    stack_trace: null,
    attempts: 5,
    status: "open",
    replay_count: 0,
    last_failed_at: "2026-12-19T12:41:00Z",
  },
];

export const DEMO_EVALS: EvalRun[] = [
  {
    id: "ev-1",
    git_sha: "main-latest",
    prompt_version: "triage_v1",
    model_name: "mock-triage-v1",
    dataset_version: "incidents_v1",
    total_cases: 50,
    severity_macro_f1: 0.9545,
    citation_valid_rate: 1.0,
    injection_pass_rate: 1.0,
    tool_accuracy: 1.0,
    p95_latency_ms: 7.78,
    cost_per_1k_usd: 0.0,
    passed_gate: true,
    created_at: "2026-12-19T14:00:00Z",
  },
];

export const DEMO_SETTINGS: TenantSettings = {
  tenant_slug: "acme-prod",
  tenant_name: "Acme Corp (Production)",
  plan: "enterprise",
  rate_limit_rpm: 240,
  slack_webhook_configured: false,
  slack_webhook_hint: null,
  oncall_webhook_configured: false,
  oncall_webhook_hint: null,
  pagerduty_configured: false,
  github_api_configured: false,
  github_repo: null,
  auto_dispatch_enabled: false,
  integrations: [
    {
      provider: "github",
      webhook_path: "/webhooks/github/acme-prod",
      secret_hint: "whsec_...a4f1",
      key_version: 1,
      active: true,
      expires_at: null,
      created_at: "2026-12-19T10:00:00Z",
    },
  ],
};

export const DEMO_RUNBOOKS: RunbookItem[] = [
  {
    id: "rb-1",
    title: "Postgres Connection Pool Exhaustion (FATAL 53300)",
    content_hash: "8f3c12a0e9b4",
    chunk_count: 4,
    created_at: "2026-12-19T10:00:00Z",
  },
];
