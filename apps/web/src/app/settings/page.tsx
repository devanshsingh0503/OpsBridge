"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Bell, BookOpen, History, KeyRound, Rocket, UploadCloud, Users } from "lucide-react";
import { useAuth } from "@/components/AuthContext";
import {
  apiFetch,
  DEMO_RUNBOOKS,
  DEMO_SETTINGS,
  type AuditLogItem,
  type DeploymentItem,
  type RoleName,
  type RunbookItem,
  type TenantSettings,
  type UserItem,
} from "@/lib/api";

export default function SettingsPage() {
  const { user, apiOnline, loading } = useAuth();
  const [settings, setSettings] = useState<TenantSettings | null>(null);
  const [runbooks, setRunbooks] = useState<RunbookItem[]>([]);
  const [deployments, setDeployments] = useState<DeploymentItem[]>([]);
  const [users, setUsers] = useState<UserItem[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditLogItem[]>([]);
  const [previewMode, setPreviewMode] = useState(false);

  const [graceHours, setGraceHours] = useState(24);
  const [rotatedSecretBanner, setRotatedSecretBanner] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const [slackUrl, setSlackUrl] = useState("");
  const [oncallUrl, setOncallUrl] = useState("");
  const [githubRepo, setGithubRepo] = useState("");
  const [autoDispatch, setAutoDispatch] = useState(false);
  const [rateLimitRpm, setRateLimitRpm] = useState(120);

  const [credProvider, setCredProvider] = useState<"pagerduty" | "github_api">("pagerduty");
  const [credSecret, setCredSecret] = useState("");

  const [depService, setDepService] = useState("api");
  const [depEnv, setDepEnv] = useState("production");
  const [depSha, setDepSha] = useState("");
  const [depStatus, setDepStatus] = useState("succeeded");

  const [newUserEmail, setNewUserEmail] = useState("");
  const [newUserPassword, setNewUserPassword] = useState("");
  const [newUserRole, setNewUserRole] = useState<RoleName>("engineer");

  const [title, setTitle] = useState("");
  const [markdownContent, setMarkdownContent] = useState("");

  const isAdmin = Boolean(user && user.role === "admin");
  const canOperate = Boolean(user && (user.role === "admin" || user.role === "engineer"));

  const loadAll = useCallback(async () => {
    if (loading) return;
    if (!apiOnline && !user) {
      setSettings(DEMO_SETTINGS);
      setRunbooks(DEMO_RUNBOOKS);
      setDeployments([]);
      setPreviewMode(true);
      return;
    }
    if (!user) {
      setSettings(null);
      setRunbooks([]);
      setDeployments([]);
      setUsers([]);
      setAuditLogs([]);
      setPreviewMode(false);
      return;
    }

    setPreviewMode(false);
    const [sRes, rRes, dRes] = await Promise.all([
      apiFetch("/api/v1/settings/integrations"),
      apiFetch("/api/v1/runbooks"),
      apiFetch("/api/v1/settings/deployments?limit=10"),
    ]);
    if (sRes.ok) {
      const sData: TenantSettings = await sRes.json();
      setSettings(sData);
      setGithubRepo(sData.github_repo || "");
      setAutoDispatch(sData.auto_dispatch_enabled);
      setRateLimitRpm(sData.rate_limit_rpm);
    }
    if (rRes.ok) setRunbooks(await rRes.json());
    if (dRes.ok) setDeployments(await dRes.json());

    if (user.role === "admin") {
      const uRes = await apiFetch("/api/v1/settings/users");
      if (uRes.ok) setUsers(await uRes.json());
    }
    if (user.role === "admin" || user.role === "engineer") {
      const aRes = await apiFetch("/api/v1/settings/audit-logs?limit=20");
      if (aRes.ok) setAuditLogs(await aRes.json());
    }
  }, [user, apiOnline, loading]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const handleRotate = async (
    provider: "github" | "stripe" | "slack" | "github_api" | "pagerduty",
    explicitSecret?: string
  ) => {
    setRotatedSecretBanner(null);
    setStatusMsg(null);
    if (!isAdmin) return;
    const body: Record<string, unknown> = { grace_hours: graceHours };
    if (explicitSecret) body.new_secret = explicitSecret;
    const res = await apiFetch(`/api/v1/settings/integrations/${provider}/rotate`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      setStatusMsg(err.detail || "Secret update failed (admin required)");
      return;
    }
    const data = await res.json();
    setRotatedSecretBanner(
      `Saved ${data.provider} secret (shown once, v${data.key_version}, grace ${data.grace_hours}h): ${data.new_secret_plaintext_once}`
    );
    await loadAll();
  };

  const handleSaveCredential = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!credSecret.trim()) return;
    await handleRotate(credProvider, credSecret.trim());
    setCredSecret("");
  };

  const handleSaveTenantConfig = async (e: React.FormEvent) => {
    e.preventDefault();
    setStatusMsg(null);
    if (!isAdmin) return;
    const payload: Record<string, unknown> = {
      github_repo: githubRepo,
      auto_dispatch_enabled: autoDispatch,
      rate_limit_rpm: Number(rateLimitRpm),
    };
    if (slackUrl.trim() !== "") payload.slack_webhook_url = slackUrl.trim();
    if (oncallUrl.trim() !== "") payload.oncall_webhook_url = oncallUrl.trim();

    const res = await apiFetch("/api/v1/settings/tenant", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      setStatusMsg(err.detail || "Failed to update tenant settings");
      return;
    }
    setSlackUrl("");
    setOncallUrl("");
    setStatusMsg("Tenant configuration updated and audit-logged.");
    await loadAll();
  };

  const handleRecordDeployment = async (e: React.FormEvent) => {
    e.preventDefault();
    setStatusMsg(null);
    if (!canOperate) return;
    const res = await apiFetch("/api/v1/settings/deployments", {
      method: "POST",
      body: JSON.stringify({
        service: depService,
        environment: depEnv,
        commit_sha: depSha,
        status: depStatus,
      }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      setStatusMsg(err.detail || "Failed to record deployment");
      return;
    }
    setDepSha("");
    setStatusMsg("Deployment recorded for AI triage correlation.");
    await loadAll();
  };

  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    setStatusMsg(null);
    if (!isAdmin) return;
    const res = await apiFetch("/api/v1/settings/users", {
      method: "POST",
      body: JSON.stringify({
        email: newUserEmail,
        password: newUserPassword,
        role: newUserRole,
      }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      setStatusMsg(err.detail || "Failed to create user");
      return;
    }
    setNewUserEmail("");
    setNewUserPassword("");
    setStatusMsg("User provisioned.");
    await loadAll();
  };

  const handleToggleUser = async (u: UserItem) => {
    setStatusMsg(null);
    const res = await apiFetch(`/api/v1/settings/users/${u.id}`, {
      method: "PATCH",
      body: JSON.stringify({ is_active: !u.is_active }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      setStatusMsg(err.detail || "Unable to update user");
      return;
    }
    await loadAll();
  };

  const handleUploadRunbook = async (e: React.FormEvent) => {
    e.preventDefault();
    setStatusMsg(null);
    if (!canOperate) return;
    const res = await apiFetch("/api/v1/runbooks", {
      method: "POST",
      body: JSON.stringify({ title: title || null, markdown_content: markdownContent }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      setStatusMsg(err.detail || "Upload failed");
      return;
    }
    const uploaded = await res.json();
    setStatusMsg(`Indexed '${uploaded.title}' (${uploaded.chunks_written} chunks).`);
    setTitle("");
    setMarkdownContent("");
    await loadAll();
  };

  return (
    <div className="max-w-5xl space-y-6">
      <header className="flex items-start justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-white">Tenant Settings, Secrets & RBAC</h1>
          {settings && (
            <p className="mt-1 text-sm text-slate-400">
              Tenant <span className="font-mono text-indigo-300">{settings.tenant_slug}</span> · plan{" "}
              <span className="font-mono">{settings.plan}</span> · {settings.rate_limit_rpm} RPM cap
            </p>
          )}
        </div>
        {previewMode && (
          <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-3 py-1 text-xs text-amber-300">
            API Offline — Preview Mode
          </span>
        )}
      </header>

      {apiOnline && !user && !loading && (
        <div className="rounded-xl border border-indigo-500/30 bg-indigo-500/10 p-5 flex items-center justify-between gap-4">
          <span className="text-sm text-slate-200">
            Sign in to view tenant integration secrets, RBAC users, and runbooks.
          </span>
          <Link
            href="/login"
            className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-medium text-white hover:bg-indigo-500"
          >
            Sign in
          </Link>
        </div>
      )}

      {rotatedSecretBanner && (
        <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-4 text-xs font-mono text-emerald-300 break-all">
          {rotatedSecretBanner}
        </div>
      )}

      {statusMsg && (
        <div className="rounded-xl border border-indigo-500/30 bg-indigo-500/10 p-3 text-xs text-indigo-200">
          {statusMsg}
        </div>
      )}

      {settings && (
        <>
          <section className="rounded-xl border border-slate-800 bg-[#11161f] p-5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <KeyRound className="h-4 w-4 text-indigo-400" />
                <h2 className="text-sm font-medium text-white">
                  Webhook Endpoints & Encrypted Credentials
                </h2>
              </div>
              <label className="text-xs text-slate-400 flex items-center gap-2">
                Grace overlap:
                <select
                  value={graceHours}
                  onChange={(e) => setGraceHours(Number(e.target.value))}
                  disabled={!isAdmin}
                  className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-xs text-slate-200"
                >
                  <option value={24}>24h</option>
                  <option value={72}>72h</option>
                  <option value={0}>0h (immediate)</option>
                </select>
              </label>
            </div>
            <div className="space-y-2 text-xs font-mono">
              {settings.integrations.map((item) => (
                <div
                  key={`${item.provider}-${item.key_version}`}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-800 bg-slate-900/60 px-3 py-2.5"
                >
                  <span className="text-slate-100 uppercase w-24">{item.provider}</span>
                  <span className="text-indigo-300">{item.webhook_path}</span>
                  <span className="text-slate-400">
                    {item.secret_hint} (v{item.key_version})
                    {item.expires_at
                      ? ` · expires ${new Date(item.expires_at).toLocaleString()}`
                      : ""}
                  </span>
                  {!item.expires_at &&
                    (item.provider === "github" ||
                      item.provider === "stripe" ||
                      item.provider === "slack") && (
                      <button
                        disabled={!isAdmin}
                        title={isAdmin ? "Rotate signing secret" : "Admin role required"}
                        onClick={() => handleRotate(item.provider)}
                        className="rounded border border-slate-700 px-2.5 py-1 text-[11px] font-sans text-slate-200 hover:bg-slate-800 disabled:opacity-40 disabled:cursor-not-allowed"
                      >
                        Rotate Secret
                      </button>
                    )}
                </div>
              ))}
            </div>

            {isAdmin && (
              <form
                onSubmit={handleSaveCredential}
                className="pt-2 grid grid-cols-1 md:grid-cols-4 gap-2 text-xs"
              >
                <select
                  value={credProvider}
                  onChange={(e) => setCredProvider(e.target.value as "pagerduty" | "github_api")}
                  className="rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 text-slate-200"
                >
                  <option value="pagerduty">
                    PagerDuty Routing Key ({settings.pagerduty_configured ? "configured" : "unset"})
                  </option>
                  <option value="github_api">
                    GitHub API Token ({settings.github_api_configured ? "configured" : "unset"})
                  </option>
                </select>
                <input
                  type="password"
                  required
                  minLength={16}
                  value={credSecret}
                  onChange={(e) => setCredSecret(e.target.value)}
                  placeholder="Enter outbound API token / routing key (min 16 chars)"
                  className="md:col-span-2 rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 font-mono text-slate-200"
                />
                <button
                  type="submit"
                  className="rounded-lg bg-indigo-600 px-3 py-2 font-medium text-white hover:bg-indigo-500"
                >
                  Encrypt & Store Token
                </button>
              </form>
            )}
          </section>

          <section className="rounded-xl border border-slate-800 bg-[#11161f] p-5 space-y-4">
            <div className="flex items-center gap-2">
              <Bell className="h-4 w-4 text-amber-400" />
              <h2 className="text-sm font-medium text-white">
                Outbound Notification & Rate-Limit Config
              </h2>
            </div>
            <form
              onSubmit={handleSaveTenantConfig}
              className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs"
            >
              <div>
                <label className="block text-slate-400 mb-1">
                  Slack Webhook URL{" "}
                  {settings.slack_webhook_configured
                    ? `(configured: ${settings.slack_webhook_hint})`
                    : "(not set)"}
                </label>
                <input
                  value={slackUrl}
                  onChange={(e) => setSlackUrl(e.target.value)}
                  disabled={!isAdmin}
                  placeholder="https://hooks.slack.com/services/..."
                  className="w-full rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 font-mono text-slate-200 disabled:opacity-50"
                />
              </div>
              <div>
                <label className="block text-slate-400 mb-1">
                  On-Call Webhook URL{" "}
                  {settings.oncall_webhook_configured
                    ? `(configured: ${settings.oncall_webhook_hint})`
                    : "(optional fallback if no PagerDuty key)"}
                </label>
                <input
                  value={oncallUrl}
                  onChange={(e) => setOncallUrl(e.target.value)}
                  disabled={!isAdmin}
                  placeholder="https://events.oncall.example/v1/trigger"
                  className="w-full rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 font-mono text-slate-200 disabled:opacity-50"
                />
              </div>
              <div>
                <label className="block text-slate-400 mb-1">GitHub Repository (owner/repo)</label>
                <input
                  value={githubRepo}
                  onChange={(e) => setGithubRepo(e.target.value)}
                  disabled={!isAdmin}
                  placeholder="acme/prod-infra"
                  className="w-full rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 font-mono text-slate-200 disabled:opacity-50"
                />
              </div>
              <div>
                <label className="block text-slate-400 mb-1">Webhook Rate Limit (RPM)</label>
                <input
                  type="number"
                  min={10}
                  max={10000}
                  value={rateLimitRpm}
                  onChange={(e) => setRateLimitRpm(Number(e.target.value))}
                  disabled={!isAdmin}
                  className="w-full rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 font-mono text-slate-200 disabled:opacity-50"
                />
              </div>
              <div className="md:col-span-2 flex items-center justify-between gap-3">
                <label className="flex items-center gap-2 text-slate-300">
                  <input
                    type="checkbox"
                    checked={autoDispatch}
                    onChange={(e) => setAutoDispatch(e.target.checked)}
                    disabled={!isAdmin}
                  />
                  Enable auto-dispatch
                </label>
                <button
                  disabled={!isAdmin}
                  type="submit"
                  className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-40"
                >
                  Save Tenant Config
                </button>
              </div>
            </form>
          </section>

          <section className="rounded-xl border border-slate-800 bg-[#11161f] p-5 space-y-4">
            <div className="flex items-center gap-2">
              <Rocket className="h-4 w-4 text-sky-400" />
              <h2 className="text-sm font-medium text-white">
                Recent Deployments (Live AI `get_recent_deploy` Context)
              </h2>
            </div>
            {canOperate && (
              <form
                onSubmit={handleRecordDeployment}
                className="grid grid-cols-1 md:grid-cols-5 gap-2 text-xs"
              >
                <input
                  required
                  value={depService}
                  onChange={(e) => setDepService(e.target.value)}
                  placeholder="service (e.g. api)"
                  className="rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 font-mono text-slate-200"
                />
                <input
                  required
                  value={depEnv}
                  onChange={(e) => setDepEnv(e.target.value)}
                  placeholder="production"
                  className="rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 font-mono text-slate-200"
                />
                <input
                  required
                  minLength={4}
                  value={depSha}
                  onChange={(e) => setDepSha(e.target.value)}
                  placeholder="commit SHA (e.g. a1b2c3d)"
                  className="rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 font-mono text-slate-200"
                />
                <select
                  value={depStatus}
                  onChange={(e) => setDepStatus(e.target.value)}
                  className="rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 text-slate-200"
                >
                  <option value="succeeded">succeeded</option>
                  <option value="failed">failed</option>
                  <option value="rolled_back">rolled_back</option>
                  <option value="started">started</option>
                </select>
                <button
                  type="submit"
                  className="rounded-lg bg-indigo-600 px-3 py-2 font-medium text-white hover:bg-indigo-500"
                >
                  Record Deploy
                </button>
              </form>
            )}
            <div className="divide-y divide-slate-800 text-xs font-mono">
              {deployments.length === 0 ? (
                <p className="text-slate-500 font-sans py-1">
                  No deployments recorded yet (GitHub `deployment_status`/`workflow_run` webhooks also populate this automatically).
                </p>
              ) : (
                deployments.map((d) => (
                  <div key={d.id} className="py-2 flex items-center justify-between gap-4">
                    <span className="text-slate-200">
                      {d.service} ({d.environment}) · {d.commit_sha.slice(0, 12)}
                    </span>
                    <span className="text-indigo-300">{d.status}</span>
                    <span className="text-slate-500">
                      {new Date(d.deployed_at).toLocaleString()}
                    </span>
                  </div>
                ))
              )}
            </div>
          </section>

          <section className="rounded-xl border border-slate-800 bg-[#11161f] p-5 space-y-4">
            <div className="flex items-center gap-2">
              <BookOpen className="h-4 w-4 text-emerald-400" />
              <h2 className="text-sm font-medium text-white">Indexed Hybrid-RAG Runbooks</h2>
            </div>

            <form onSubmit={handleUploadRunbook} className="space-y-3">
              <input
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                disabled={!canOperate}
                placeholder="Runbook title (optional — defaults to # H1 heading)"
                className="w-full rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 text-xs text-slate-200 focus:outline-none focus:border-indigo-500 disabled:opacity-50"
              />
              <textarea
                value={markdownContent}
                onChange={(e) => setMarkdownContent(e.target.value)}
                disabled={!canOperate}
                required
                rows={4}
                placeholder="# Service Outage Guide&#10;## Symptoms&#10;...&#10;## Mitigation&#10;..."
                className="w-full rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 text-xs font-mono text-slate-200 focus:outline-none focus:border-indigo-500 disabled:opacity-50"
              />
              <button
                disabled={!canOperate}
                type="submit"
                className="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-40"
              >
                <UploadCloud className="h-3.5 w-3.5" />
                Chunk, Embed & Index Runbook
              </button>
            </form>

            <div className="divide-y divide-slate-800 text-xs">
              {runbooks.map((rb) => (
                <div key={rb.id} className="py-2.5 flex items-center justify-between gap-4">
                  <span className="text-slate-200">{rb.title}</span>
                  <span className="font-mono text-slate-500">
                    {rb.chunk_count} chunks · {rb.content_hash.slice(0, 10)}
                  </span>
                </div>
              ))}
            </div>
          </section>

          {isAdmin && (
            <section className="rounded-xl border border-slate-800 bg-[#11161f] p-5 space-y-4">
              <div className="flex items-center gap-2">
                <Users className="h-4 w-4 text-sky-400" />
                <h2 className="text-sm font-medium text-white">Tenant Users & RBAC</h2>
              </div>
              <form
                onSubmit={handleCreateUser}
                className="grid grid-cols-1 md:grid-cols-4 gap-2 text-xs"
              >
                <input
                  type="email"
                  required
                  value={newUserEmail}
                  onChange={(e) => setNewUserEmail(e.target.value)}
                  placeholder="user@company.com"
                  className="rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 text-slate-200"
                />
                <input
                  type="password"
                  required
                  minLength={12}
                  value={newUserPassword}
                  onChange={(e) => setNewUserPassword(e.target.value)}
                  placeholder="Min 12 chars password"
                  className="rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 text-slate-200"
                />
                <select
                  value={newUserRole}
                  onChange={(e) => setNewUserRole(e.target.value as RoleName)}
                  className="rounded-lg border border-slate-800 bg-slate-900 px-3 py-2 text-slate-200"
                >
                  <option value="engineer">engineer</option>
                  <option value="viewer">viewer</option>
                  <option value="admin">admin</option>
                </select>
                <button
                  type="submit"
                  className="rounded-lg bg-indigo-600 px-3 py-2 font-medium text-white hover:bg-indigo-500"
                >
                  Add User
                </button>
              </form>

              <div className="divide-y divide-slate-800 text-xs">
                {users.map((u) => (
                  <div key={u.id} className="py-2.5 flex items-center justify-between gap-4">
                    <div className="font-mono">
                      <span className="text-slate-200">{u.email}</span>{" "}
                      <span className="text-indigo-300">({u.role})</span>{" "}
                      <span className={u.is_active ? "text-emerald-400" : "text-rose-400"}>
                        {u.is_active ? "active" : "disabled"}
                      </span>
                    </div>
                    {u.id !== user?.user_id && (
                      <button
                        onClick={() => handleToggleUser(u)}
                        className="rounded border border-slate-700 px-2.5 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
                      >
                        {u.is_active ? "Revoke & Disable" : "Re-enable"}
                      </button>
                    )}
                  </div>
                ))}
              </div>
            </section>
          )}

          {canOperate && auditLogs.length > 0 && (
            <section className="rounded-xl border border-slate-800 bg-[#11161f] p-5 space-y-3">
              <div className="flex items-center gap-2">
                <History className="h-4 w-4 text-slate-400" />
                <h2 className="text-sm font-medium text-white">Recent Audit Trail</h2>
              </div>
              <div className="divide-y divide-slate-800 text-xs font-mono">
                {auditLogs.map((log) => (
                  <div key={log.id} className="py-2 flex items-center justify-between gap-4">
                    <span className="text-indigo-300">{log.action}</span>
                    <span className="text-slate-400 truncate">
                      {log.resource_type} {JSON.stringify(log.details_json)}
                    </span>
                    <span className="text-slate-500 shrink-0">
                      {new Date(log.created_at).toLocaleString()}
                    </span>
                  </div>
                ))}
              </div>
            </section>
          )}
        </>
      )}
    </div>
  );
}
