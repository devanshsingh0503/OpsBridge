"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import {
  CheckCircle2,
  ExternalLink,
  ListChecks,
  RefreshCw,
  Search,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import { useAuth } from "@/components/AuthContext";
import { apiFetch, DEMO_INCIDENTS, type Incident } from "@/lib/api";

const SEVERITY_BADGE: Record<string, string> = {
  P0: "bg-red-500/15 text-red-300 border-red-500/40",
  P1: "bg-amber-500/15 text-amber-300 border-amber-500/40",
  P2: "bg-sky-500/15 text-sky-300 border-sky-500/40",
  P3: "bg-slate-500/15 text-slate-300 border-slate-500/40",
};

const PAGE_SIZE = 50;

export default function IncidentsPage() {
  const { user, apiOnline, loading } = useAuth();
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [previewMode, setPreviewMode] = useState(false);
  const [filter, setFilter] = useState("all");
  const [query, setQuery] = useState("");
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [hasMore, setHasMore] = useState(false);

  const canMutate = Boolean(user && (user.role === "admin" || user.role === "engineer"));

  const loadIncidents = useCallback(
    async (offset = 0, append = false) => {
      if (loading) return;
      if (!apiOnline && !user) {
        setIncidents(DEMO_INCIDENTS);
        setPreviewMode(true);
        setHasMore(false);
        return;
      }
      if (!user) {
        setIncidents([]);
        setPreviewMode(false);
        setHasMore(false);
        return;
      }

      const statusParam = filter !== "all" ? `&status=${encodeURIComponent(filter)}` : "";
      const res = await apiFetch(
        `/api/v1/incidents?limit=${PAGE_SIZE}&offset=${offset}${statusParam}`
      );
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        setActionMsg(err.detail || "Unable to load incidents");
        return;
      }
      const data: Incident[] = await res.json();
      setPreviewMode(false);
      setHasMore(data.length === PAGE_SIZE);
      setIncidents((prev) => (append ? [...prev, ...data] : data));
    },
    [user, apiOnline, loading, filter]
  );

  useEffect(() => {
    loadIncidents(0, false);
  }, [loadIncidents]);

  useEffect(() => {
    if (!autoRefresh || !user) return;
    const id = setInterval(() => {
      loadIncidents(0, false);
    }, 15_000);
    return () => clearInterval(id);
  }, [autoRefresh, user, loadIncidents]);

  const handleDecision = async (id: string, decision: "approve" | "reject") => {
    setActionMsg(null);
    if (!canMutate) return;
    const res = await apiFetch(`/api/v1/incidents/${id}/${decision}`, { method: "POST" });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      setActionMsg(err.detail || "Action denied");
      return;
    }
    const updated = await res.json();
    setIncidents((prev) =>
      prev.map((inc) => (inc.id === id ? { ...inc, status: updated.status } : inc))
    );
  };

  const visible = incidents.filter((inc) => {
    const matchesStatus = filter === "all" || inc.status === filter;
    const q = query.trim().toLowerCase();
    const matchesQuery =
      !q ||
      inc.title.toLowerCase().includes(q) ||
      (inc.root_cause_hypothesis || "").toLowerCase().includes(q) ||
      (inc.category || "").toLowerCase().includes(q);
    return matchesStatus && matchesQuery;
  });

  return (
    <div className="max-w-6xl space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold text-white tracking-tight">Live Incidents</h1>
          <p className="mt-1 text-sm text-slate-400">
            HMAC-verified webhooks triaged via Hybrid RAG (pgvector + FTS RRF) with human-in-the-loop approval.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {previewMode && (
            <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-3 py-1 text-xs text-amber-300">
              API Offline — Preview Data
            </span>
          )}
          {user && (
            <>
              <button
                onClick={() => setAutoRefresh((v) => !v)}
                className={`rounded-lg border px-2.5 py-1 text-xs ${
                  autoRefresh
                    ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                    : "border-slate-700 text-slate-400"
                }`}
              >
                Auto-refresh {autoRefresh ? "ON" : "OFF"}
              </button>
              <button
                onClick={() => loadIncidents(0, false)}
                className="flex items-center gap-1 rounded-lg border border-slate-700 px-2.5 py-1 text-xs text-slate-300 hover:bg-slate-800"
              >
                <RefreshCw className="h-3 w-3" />
                Refresh
              </button>
            </>
          )}
        </div>
      </header>

      {apiOnline && !user && !loading && (
        <div className="rounded-xl border border-indigo-500/30 bg-indigo-500/10 p-5 flex items-center justify-between gap-4">
          <div className="text-sm text-slate-200">
            Sign in to view and approve live tenant incidents.
          </div>
          <Link
            href="/login"
            className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-medium text-white hover:bg-indigo-500 shrink-0"
          >
            Sign in
          </Link>
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
        {[
          { label: "Loaded Incidents", val: incidents.length },
          {
            label: "Awaiting Approval",
            val: incidents.filter((i) => i.status === "awaiting_approval").length,
          },
          { label: "P0 Critical", val: incidents.filter((i) => i.severity === "P0").length },
          {
            label: "Avg Triage Cost",
            val: `$${(
              incidents.reduce((sum, i) => sum + Number(i.total_cost_usd || 0), 0) /
              Math.max(1, incidents.length)
            ).toFixed(5)}`,
          },
        ].map((card) => (
          <div key={card.label} className="rounded-xl border border-slate-800 bg-[#11161f] p-4">
            <p className="text-xs text-slate-400">{card.label}</p>
            <p className="mt-1 text-2xl font-semibold text-white font-mono">{card.val}</p>
          </div>
        ))}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap gap-2">
          {[
            "all",
            "awaiting_approval",
            "approved",
            "dispatched",
            "rejected",
            "triage_failed",
            "auto_resolved",
          ].map((st) => (
            <button
              key={st}
              onClick={() => setFilter(st)}
              className={`rounded-lg px-3 py-1.5 text-xs font-medium border transition ${
                filter === st
                  ? "bg-indigo-600/20 text-indigo-300 border-indigo-500/40"
                  : "border-slate-800 text-slate-400 hover:text-slate-200"
              }`}
            >
              {st.replace("_", " ")}
            </button>
          ))}
        </div>

        <div className="relative w-full sm:w-72">
          <Search className="h-3.5 w-3.5 text-slate-500 absolute left-3 top-2.5" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Filter title, root cause, category..."
            className="w-full rounded-lg border border-slate-800 bg-[#11161f] pl-8 pr-3 py-1.5 text-xs text-slate-200 focus:outline-none focus:border-indigo-500"
          />
        </div>
      </div>

      {actionMsg && (
        <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
          {actionMsg}
        </div>
      )}

      {visible.length === 0 && (user || !apiOnline) && !loading && (
        <div className="rounded-xl border border-slate-800 bg-[#11161f] p-8 text-center text-sm text-slate-400">
          No incidents found for the selected filter.
        </div>
      )}

      <div className="space-y-4">
        {visible.map((inc) => (
          <article
            key={inc.id}
            className="rounded-xl border border-slate-800 bg-[#11161f] p-5 space-y-3"
          >
            <div className="flex items-start justify-between gap-4">
              <div className="space-y-1">
                <div className="flex items-center gap-2 flex-wrap">
                  <span
                    className={`rounded border px-2 py-0.5 text-xs font-mono font-semibold ${
                      SEVERITY_BADGE[inc.severity || "P3"]
                    }`}
                  >
                    {inc.severity || "PENDING"}
                  </span>
                  <span className="rounded bg-slate-800 px-2 py-0.5 text-xs text-slate-300">
                    {inc.category || "uncategorized"}
                  </span>
                  <span className="rounded bg-slate-800/80 px-2 py-0.5 text-xs text-slate-400 font-mono">
                    {inc.status}
                  </span>
                  {inc.confidence !== null && (
                    <span className="text-xs text-slate-400">
                      Confidence:{" "}
                      <strong className="text-slate-200">
                        {Math.round(inc.confidence * 100)}%
                      </strong>
                    </span>
                  )}
                </div>
                <h2 className="text-base font-medium text-white">{inc.title}</h2>
              </div>
              <Link
                href={`/traces/${inc.trace_id}`}
                className="flex items-center gap-1.5 rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800 shrink-0"
              >
                <span>Trace</span>
                <ExternalLink className="h-3.5 w-3.5" />
              </Link>
            </div>

            <p className="text-sm text-slate-300">{inc.root_cause_hypothesis}</p>

            {inc.recommended_steps && inc.recommended_steps.length > 0 && (
              <div className="rounded-lg border border-slate-800 bg-slate-900/50 p-3 space-y-1.5">
                <p className="flex items-center gap-1.5 text-[11px] font-medium text-slate-300">
                  <ListChecks className="h-3.5 w-3.5 text-indigo-400" />
                  Recommended Runbook Steps
                </p>
                <ol className="list-decimal list-inside space-y-1 text-xs text-slate-400">
                  {inc.recommended_steps.map((step, idx) => (
                    <li key={idx}>{step}</li>
                  ))}
                </ol>
              </div>
            )}

            {inc.citations_json.length > 0 && (
              <div className="flex items-center gap-2 text-xs text-emerald-300/90 bg-emerald-500/10 border border-emerald-500/20 rounded-lg px-3 py-2">
                <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
                <span>
                  Verified Citation ({inc.citations_json[0].chunk_id}):{" "}
                  {inc.citations_json[0].quote}
                </span>
              </div>
            )}

            <div className="flex items-center justify-between pt-1">
              <p className="text-xs font-mono text-slate-500">
                model={inc.model_name || "n/a"} · prompt={inc.prompt_version || "n/a"} · cost=$
                {inc.total_cost_usd}
              </p>

              {inc.status === "awaiting_approval" && (
                <div className="flex items-center gap-2">
                  <button
                    disabled={!canMutate}
                    title={canMutate ? "Reject action" : "Sign in as admin or engineer"}
                    onClick={() => handleDecision(inc.id, "reject")}
                    className="flex items-center gap-1.5 rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800 disabled:opacity-40 disabled:cursor-not-allowed"
                  >
                    <XCircle className="h-3.5 w-3.5 text-rose-400" />
                    Reject
                  </button>
                  <button
                    disabled={!canMutate}
                    title={canMutate ? "Approve and dispatch" : "Sign in as admin or engineer"}
                    onClick={() => handleDecision(inc.id, "approve")}
                    className="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-40 disabled:cursor-not-allowed"
                  >
                    <CheckCircle2 className="h-3.5 w-3.5" />
                    Approve & Dispatch ({inc.proposed_action})
                  </button>
                </div>
              )}
            </div>
          </article>
        ))}
      </div>

      {hasMore && (
        <div className="flex justify-center">
          <button
            onClick={() => loadIncidents(incidents.length, true)}
            className="rounded-lg border border-slate-700 px-4 py-2 text-xs text-slate-300 hover:bg-slate-800"
          >
            Load more incidents
          </button>
        </div>
      )}
    </div>
  );
}
