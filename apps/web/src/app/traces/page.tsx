"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Activity, ArrowRight } from "lucide-react";
import { useAuth } from "@/components/AuthContext";
import { apiFetch, DEMO_INCIDENTS, type Incident } from "@/lib/api";

export default function TraceLookupPage() {
  const router = useRouter();
  const { user, apiOnline, loading } = useAuth();
  const [traceId, setTraceId] = useState("");
  const [recent, setRecent] = useState<Incident[]>([]);

  useEffect(() => {
    if (loading) return;
    if (user) {
      apiFetch("/api/v1/incidents?limit=8")
        .then((res) => (res.ok ? res.json() : []))
        .then((rows: Incident[]) => setRecent(Array.isArray(rows) ? rows : []))
        .catch(() => setRecent([]));
    } else if (!apiOnline) {
      setRecent(DEMO_INCIDENTS);
    } else {
      setRecent([]);
    }
  }, [user, apiOnline, loading]);

  const handleLookup = (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = traceId.trim();
    if (cleaned) router.push(`/traces/${encodeURIComponent(cleaned)}`);
  };

  return (
    <div className="max-w-4xl space-y-6">
      <header>
        <h1 className="text-2xl font-semibold text-white">Trace Waterfall Inspector</h1>
        <p className="mt-1 text-sm text-slate-400">
          Inspect per-span latency, token counts, and USD cost across webhook ingestion, Hybrid RAG tools, and LLM triage.
        </p>
      </header>

      <form
        onSubmit={handleLookup}
        className="rounded-xl border border-slate-800 bg-[#11161f] p-5 flex gap-3 items-center"
      >
        <Activity className="h-4 w-4 text-indigo-400 shrink-0" />
        <input
          value={traceId}
          onChange={(e) => setTraceId(e.target.value)}
          placeholder="Enter trace_id UUID..."
          className="flex-1 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs font-mono text-slate-100 focus:outline-none focus:border-indigo-500"
        />
        <button
          type="submit"
          className="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-medium text-white hover:bg-indigo-500"
        >
          Inspect
          <ArrowRight className="h-3.5 w-3.5" />
        </button>
      </form>

      <section className="rounded-xl border border-slate-800 bg-[#11161f] p-5 space-y-3">
        <h2 className="text-sm font-medium text-slate-200">Recent Incident Traces</h2>
        {apiOnline && !user ? (
          <p className="text-xs text-slate-400">
            <Link href="/login" className="text-indigo-400 hover:underline">
              Sign in
            </Link>{" "}
            to view live traces for your tenant.
          </p>
        ) : recent.length === 0 ? (
          <p className="text-xs text-slate-500">No recent incident traces recorded.</p>
        ) : (
          <div className="divide-y divide-slate-800 text-xs">
            {recent.map((inc) => (
              <Link
                key={inc.id}
                href={`/traces/${inc.trace_id}`}
                className="py-2.5 flex items-center justify-between gap-4 hover:bg-slate-800/40 px-2 rounded"
              >
                <span className="text-slate-200 truncate">{inc.title}</span>
                <span className="font-mono text-indigo-300 shrink-0">{inc.trace_id}</span>
              </Link>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
