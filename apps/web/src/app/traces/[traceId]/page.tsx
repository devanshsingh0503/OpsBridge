"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { apiFetch, DEMO_TRACE, type TraceWaterfall } from "@/lib/api";
import { useAuth } from "@/components/AuthContext";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export default function TraceDetailPage() {
  const params = useParams<{ traceId: string }>();
  const traceId = params?.traceId || "";
  const { user, apiOnline, loading } = useAuth();
  const [trace, setTrace] = useState<TraceWaterfall | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [previewMode, setPreviewMode] = useState(false);

  useEffect(() => {
    if (loading) return;
    setErrorMsg(null);
    setPreviewMode(false);

    if (!apiOnline && !user) {
      setTrace({ ...DEMO_TRACE, trace_id: traceId || DEMO_TRACE.trace_id });
      setPreviewMode(true);
      return;
    }
    if (!user) {
      setTrace(null);
      setErrorMsg("Sign in to inspect live traces.");
      return;
    }
    if (!UUID_RE.test(traceId)) {
      setTrace(null);
      setErrorMsg(`Invalid trace UUID '${traceId}'.`);
      return;
    }

    apiFetch(`/api/v1/traces/${traceId}`)
      .then(async (res) => {
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw new Error(err.detail || `HTTP ${res.status}`);
        }
        return res.json();
      })
      .then((data: TraceWaterfall) => setTrace(data))
      .catch((err: Error) => {
        setTrace(null);
        setErrorMsg(err.message || "Unable to load trace");
      });
  }, [traceId, user, apiOnline, loading]);

  const spans = trace?.spans || [];
  const startTimes = spans.map((s) => new Date(s.started_at).getTime());
  const minStart = startTimes.length ? Math.min(...startTimes) : 0;
  const maxEnd = spans.length
    ? Math.max(...spans.map((s) => new Date(s.started_at).getTime() + Number(s.duration_ms)))
    : 1;
  const totalWindowMs = Math.max(1, maxEnd - minStart);

  return (
    <div className="max-w-5xl space-y-6">
      <header className="flex items-start justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-white">Trace Waterfall Inspector</h1>
          <p className="mt-1 text-sm font-mono text-indigo-300">trace_id: {traceId}</p>
        </div>
        {previewMode && (
          <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-3 py-1 text-xs text-amber-300">
            API Offline — Preview Trace
          </span>
        )}
      </header>

      {errorMsg && (
        <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-xs text-rose-300 flex items-center justify-between">
          <span>{errorMsg}</span>
          <Link href="/traces" className="text-indigo-300 hover:underline">
            Back to Trace Lookup
          </Link>
        </div>
      )}

      {trace && (
        <>
          <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
            {[
              { label: "Total Span Time", val: `${Number(trace.total_duration_ms).toFixed(1)} ms` },
              { label: "Prompt Tokens", val: trace.total_prompt_tokens },
              { label: "Completion Tokens", val: trace.total_completion_tokens },
              { label: "Total Cost", val: `$${Number(trace.total_cost_usd).toFixed(6)}` },
            ].map((kpi) => (
              <div key={kpi.label} className="rounded-xl border border-slate-800 bg-[#11161f] p-4">
                <p className="text-xs text-slate-400">{kpi.label}</p>
                <p className="mt-1 text-xl font-semibold text-white font-mono">{kpi.val}</p>
              </div>
            ))}
          </div>

          <section className="rounded-xl border border-slate-800 bg-[#11161f] p-5 space-y-4">
            <div className="flex items-center justify-between text-xs text-slate-400">
              <h2 className="text-sm font-medium text-slate-200">True Relative Span Timeline</h2>
              <span className="font-mono">0 ms → {totalWindowMs.toFixed(0)} ms</span>
            </div>

            <div className="space-y-3">
              {trace.spans.map((span) => {
                const offsetMs = Math.max(0, new Date(span.started_at).getTime() - minStart);
                const leftPct = Math.min(96, (offsetMs / totalWindowMs) * 100);
                const widthPct = Math.max(
                  2.5,
                  Math.min(100 - leftPct, (Number(span.duration_ms) / totalWindowMs) * 100)
                );
                const color =
                  span.status === "error"
                    ? "bg-rose-500"
                    : span.span_name.startsWith("llm.")
                      ? "bg-indigo-500"
                      : span.span_name.startsWith("tool.")
                        ? "bg-emerald-500"
                        : "bg-sky-500";
                return (
                  <div key={span.id} className="space-y-1">
                    <div className="grid grid-cols-12 items-center gap-4 text-xs">
                      <div className="col-span-3 font-mono text-slate-200 truncate">
                        {span.span_name}
                      </div>
                      <div className="col-span-6 h-6 rounded bg-slate-900 border border-slate-800 relative overflow-hidden">
                        <div
                          className={`h-3.5 rounded absolute top-1 ${color}`}
                          style={{ left: `${leftPct}%`, width: `${widthPct}%` }}
                        />
                      </div>
                      <div className="col-span-3 text-right font-mono text-slate-400">
                        {Number(span.duration_ms).toFixed(1)}ms
                        {Number(span.cost_usd) > 0
                          ? ` · $${Number(span.cost_usd).toFixed(5)}`
                          : ""}
                      </div>
                    </div>
                    <p className="text-[11px] font-mono text-slate-500 pl-1">
                      {JSON.stringify(span.metadata_json)}
                    </p>
                  </div>
                );
              })}
            </div>
          </section>
        </>
      )}
    </div>
  );
}
