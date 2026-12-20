"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { RotateCcw, Trash2 } from "lucide-react";
import { useAuth } from "@/components/AuthContext";
import { apiFetch, DEMO_DLQ, type DLQItem } from "@/lib/api";

const PAGE_SIZE = 50;

export default function DLQPage() {
  const { user, apiOnline, loading } = useAuth();
  const [items, setItems] = useState<DLQItem[]>([]);
  const [previewMode, setPreviewMode] = useState(false);
  const [statusFilter, setStatusFilter] = useState("open");
  const [errMsg, setErrMsg] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState(false);

  const canMutate = Boolean(user && (user.role === "admin" || user.role === "engineer"));

  const loadDlq = useCallback(
    async (offset = 0, append = false) => {
      if (loading) return;
      if (!apiOnline && !user) {
        setItems(DEMO_DLQ);
        setPreviewMode(true);
        setHasMore(false);
        return;
      }
      if (!user) {
        setItems([]);
        setPreviewMode(false);
        setHasMore(false);
        return;
      }
      const res = await apiFetch(
        `/api/v1/dlq?status=${encodeURIComponent(statusFilter)}&limit=${PAGE_SIZE}&offset=${offset}`
      );
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        setErrMsg(data.detail || "Unable to fetch DLQ items");
        return;
      }
      const data: DLQItem[] = await res.json();
      setPreviewMode(false);
      setHasMore(data.length === PAGE_SIZE);
      setItems((prev) => (append ? [...prev, ...data] : data));
    },
    [user, apiOnline, loading, statusFilter]
  );

  useEffect(() => {
    loadDlq(0, false);
  }, [loadDlq]);

  const handleReplay = async (id: string) => {
    setErrMsg(null);
    if (!canMutate) return;
    const res = await apiFetch(`/api/v1/dlq/${id}/replay`, { method: "POST" });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      setErrMsg(data.detail || "Replay blocked");
      return;
    }
    setItems((prev) =>
      prev.map((item) =>
        item.id === id
          ? { ...item, status: "replaying", replay_count: item.replay_count + 1 }
          : item
      )
    );
  };

  const handleDiscard = async (id: string) => {
    setErrMsg(null);
    if (!canMutate) return;
    const res = await apiFetch(`/api/v1/dlq/${id}/discard`, { method: "POST" });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      setErrMsg(data.detail || "Discard blocked");
      return;
    }
    setItems((prev) =>
      prev.map((item) => (item.id === id ? { ...item, status: "discarded" } : item))
    );
  };

  return (
    <div className="max-w-5xl space-y-6">
      <header className="flex items-start justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-white">Dead-Letter Queue (DLQ)</h1>
          <p className="mt-1 text-sm text-slate-400">
            Exhausted retries and permanent poison payloads with atomic, audit-logged replay or discard.
          </p>
        </div>
        {previewMode && (
          <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-3 py-1 text-xs text-amber-300">
            API Offline — Preview Queue
          </span>
        )}
      </header>

      {apiOnline && !user && !loading && (
        <div className="rounded-xl border border-indigo-500/30 bg-indigo-500/10 p-5 flex items-center justify-between gap-4">
          <span className="text-sm text-slate-200">Sign in to inspect and replay DLQ items.</span>
          <Link
            href="/login"
            className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-medium text-white hover:bg-indigo-500"
          >
            Sign in
          </Link>
        </div>
      )}

      <div className="flex flex-wrap gap-2">
        {["open", "replaying", "resolved", "discarded", "all"].map((st) => (
          <button
            key={st}
            onClick={() => setStatusFilter(st)}
            className={`rounded-lg px-3 py-1.5 text-xs font-medium border transition ${
              statusFilter === st
                ? "bg-indigo-600/20 text-indigo-300 border-indigo-500/40"
                : "border-slate-800 text-slate-400 hover:text-slate-200"
            }`}
          >
            {st}
          </button>
        ))}
      </div>

      {errMsg && (
        <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
          {errMsg}
        </div>
      )}

      {items.length === 0 && (user || !apiOnline) && !loading && (
        <div className="rounded-xl border border-slate-800 bg-[#11161f] p-8 text-center text-sm text-slate-400">
          No DLQ items in &apos;{statusFilter}&apos; state.
        </div>
      )}

      <div className="space-y-3">
        {items.map((item) => (
          <div
            key={item.id}
            className="rounded-xl border border-slate-800 bg-[#11161f] p-5 space-y-3"
          >
            <div className="flex items-start justify-between gap-4">
              <div className="space-y-1.5 min-w-0">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="rounded bg-rose-500/15 border border-rose-500/30 px-2 py-0.5 text-xs font-mono text-rose-300">
                    {item.error_type}
                  </span>
                  <span className="text-xs font-mono text-slate-400">
                    attempts={item.attempts} · replays={item.replay_count} · status={item.status}
                  </span>
                </div>
                <p className="text-sm text-slate-200 break-words">{item.error_message}</p>
                <div className="flex items-center gap-3 text-xs font-mono text-slate-500 flex-wrap">
                  <span>webhook={item.webhook_id}</span>
                  <Link href={`/traces/${item.trace_id}`} className="text-indigo-400 hover:underline">
                    trace={item.trace_id}
                  </Link>
                  {item.stack_trace && (
                    <button
                      onClick={() => setExpandedId(expandedId === item.id ? null : item.id)}
                      className="text-slate-300 hover:underline"
                    >
                      {expandedId === item.id ? "Hide stack trace" : "View stack trace"}
                    </button>
                  )}
                </div>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                {(item.status === "open" || item.status === "replaying") && (
                  <button
                    disabled={!canMutate}
                    title={canMutate ? "Discard poison item" : "Sign in as admin or engineer"}
                    onClick={() => handleDiscard(item.id)}
                    className="flex items-center gap-1 rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800 disabled:opacity-40 disabled:cursor-not-allowed"
                  >
                    <Trash2 className="h-3.5 w-3.5 text-rose-400" />
                    Discard
                  </button>
                )}
                <button
                  disabled={item.status !== "open" || !canMutate}
                  title={canMutate ? "Replay DLQ job" : "Sign in as admin or engineer"}
                  onClick={() => handleReplay(item.id)}
                  className="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-40 disabled:cursor-not-allowed"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  {item.status === "open" ? "Replay" : item.status}
                </button>
              </div>
            </div>

            {expandedId === item.id && item.stack_trace && (
              <pre className="rounded-lg border border-slate-800 bg-slate-950 p-3 text-[11px] font-mono text-slate-300 overflow-x-auto max-h-64">
                {item.stack_trace}
              </pre>
            )}
          </div>
        ))}
      </div>

      {hasMore && (
        <div className="flex justify-center">
          <button
            onClick={() => loadDlq(items.length, true)}
            className="rounded-lg border border-slate-700 px-4 py-2 text-xs text-slate-300 hover:bg-slate-800"
          >
            Load more DLQ items
          </button>
        </div>
      )}
    </div>
  );
}
