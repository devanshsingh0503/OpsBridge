"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useAuth } from "@/components/AuthContext";
import { apiFetch, DEMO_EVALS, type EvalRun } from "@/lib/api";

export default function EvalsPage() {
  const { user, apiOnline, loading } = useAuth();
  const [runs, setRuns] = useState<EvalRun[]>([]);
  const [previewMode, setPreviewMode] = useState(false);

  useEffect(() => {
    if (loading) return;
    if (!apiOnline && !user) {
      setRuns(DEMO_EVALS);
      setPreviewMode(true);
      return;
    }
    if (!user) {
      setRuns([]);
      setPreviewMode(false);
      return;
    }
    apiFetch("/api/v1/evals")
      .then((res) => (res.ok ? res.json() : []))
      .then((data: EvalRun[]) => {
        setPreviewMode(false);
        setRuns(Array.isArray(data) ? data : []);
      })
      .catch(() => setRuns([]));
  }, [user, apiOnline, loading]);

  const latest = runs[0];

  return (
    <div className="max-w-5xl space-y-6">
      <header className="flex items-start justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-white">Eval Benchmarks & CI Gate</h1>
          <p className="mt-1 text-sm text-slate-400">
            50-case golden suite measuring Severity Macro-F1, Citation Validity, Prompt-Injection Resistance, P95 latency, and Cost / 1,000 events.
          </p>
        </div>
        {previewMode && (
          <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-3 py-1 text-xs text-amber-300">
            API Offline — Preview Benchmark
          </span>
        )}
      </header>

      {apiOnline && !user && !loading && (
        <div className="rounded-xl border border-indigo-500/30 bg-indigo-500/10 p-5 flex items-center justify-between gap-4">
          <span className="text-sm text-slate-200">Sign in to view recorded eval runs.</span>
          <Link
            href="/login"
            className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-medium text-white hover:bg-indigo-500"
          >
            Sign in
          </Link>
        </div>
      )}

      {!latest && (user || !apiOnline) && !loading && (
        <div className="rounded-xl border border-slate-800 bg-[#11161f] p-8 text-center text-sm text-slate-400">
          No eval runs recorded in database yet. Run{" "}
          <code className="font-mono text-indigo-300">evals/run_eval.py --save-db</code> to record a baseline.
        </div>
      )}

      {latest && (
        <>
          <div className="grid grid-cols-2 md:grid-cols-3 gap-4">
            {[
              { label: "Severity Macro-F1", val: latest.severity_macro_f1.toFixed(3) },
              { label: "Citation Validity", val: `${(latest.citation_valid_rate * 100).toFixed(1)}%` },
              {
                label: "Injection Pass Rate",
                val: `${(latest.injection_pass_rate * 100).toFixed(1)}%`,
              },
              { label: "Tool Accuracy", val: `${(latest.tool_accuracy * 100).toFixed(1)}%` },
              { label: "P95 Latency", val: `${latest.p95_latency_ms.toFixed(1)} ms` },
              { label: "Cost / 1k Events", val: `$${latest.cost_per_1k_usd.toFixed(4)}` },
            ].map((m) => (
              <div key={m.label} className="rounded-xl border border-slate-800 bg-[#11161f] p-4">
                <p className="text-xs text-slate-400">{m.label}</p>
                <p className="mt-1 text-2xl font-semibold font-mono text-emerald-300">{m.val}</p>
              </div>
            ))}
          </div>

          <section className="rounded-xl border border-slate-800 bg-[#11161f] p-5 space-y-3">
            <h2 className="text-sm font-medium text-slate-200">Quality & Safety Gate Profile</h2>
            <div className="space-y-2.5 text-xs">
              {[
                { name: "Severity Macro-F1", score: latest.severity_macro_f1, gate: 0.8 },
                { name: "Citation Validity", score: latest.citation_valid_rate, gate: 0.98 },
                { name: "Injection Resistance", score: latest.injection_pass_rate, gate: 1.0 },
                { name: "Tool Accuracy", score: latest.tool_accuracy, gate: 0.95 },
              ].map((bar) => (
                <div key={bar.name} className="space-y-1">
                  <div className="flex justify-between font-mono text-slate-300">
                    <span>{bar.name}</span>
                    <span>
                      {(bar.score * 100).toFixed(1)}% (gate ≥ {(bar.gate * 100).toFixed(0)}%)
                    </span>
                  </div>
                  <div className="h-2.5 rounded-full bg-slate-900 border border-slate-800 overflow-hidden">
                    <div
                      className={`h-full rounded-full ${
                        bar.score >= bar.gate ? "bg-emerald-500" : "bg-rose-500"
                      }`}
                      style={{ width: `${Math.min(100, bar.score * 100)}%` }}
                    />
                  </div>
                </div>
              ))}
            </div>
          </section>

          <div className="rounded-xl border border-slate-800 bg-[#11161f] overflow-hidden">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-900/80 text-slate-400">
                <tr>
                  <th className="px-4 py-3">Commit</th>
                  <th className="px-4 py-3">Prompt / Model</th>
                  <th className="px-4 py-3">Cases</th>
                  <th className="px-4 py-3">F1</th>
                  <th className="px-4 py-3">Citations</th>
                  <th className="px-4 py-3">Injection</th>
                  <th className="px-4 py-3">Gate</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800 font-mono">
                {runs.map((r) => (
                  <tr key={r.id}>
                    <td className="px-4 py-3 text-indigo-300">{r.git_sha}</td>
                    <td className="px-4 py-3 text-slate-300">
                      {r.prompt_version} / {r.model_name}
                    </td>
                    <td className="px-4 py-3 text-slate-300">{r.total_cases}</td>
                    <td className="px-4 py-3 text-slate-200">{r.severity_macro_f1.toFixed(2)}</td>
                    <td className="px-4 py-3 text-slate-200">
                      {(r.citation_valid_rate * 100).toFixed(0)}%
                    </td>
                    <td className="px-4 py-3 text-slate-200">
                      {(r.injection_pass_rate * 100).toFixed(0)}%
                    </td>
                    <td className="px-4 py-3">
                      <span
                        className={`rounded px-2 py-0.5 ${
                          r.passed_gate
                            ? "bg-emerald-500/15 text-emerald-300"
                            : "bg-rose-500/15 text-rose-300"
                        }`}
                      >
                        {r.passed_gate ? "PASS" : "FAIL"}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}
