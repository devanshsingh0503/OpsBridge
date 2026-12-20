"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { ShieldCheck } from "lucide-react";
import { useAuth } from "@/components/AuthContext";
import { apiFetch } from "@/lib/api";

const IS_DEV = process.env.NODE_ENV !== "production";

export default function LoginPage() {
  const router = useRouter();
  const { refreshAuth } = useAuth();
  const [tenantSlug, setTenantSlug] = useState(IS_DEV ? "acme-prod" : "");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const res = await apiFetch("/api/v1/auth/login", {
        method: "POST",
        body: JSON.stringify({ tenant_slug: tenantSlug, email, password }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.detail || "Invalid credentials");
      }
      await refreshAuth();
      router.push("/");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to reach OpsBridge API");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="max-w-md mx-auto mt-12 rounded-2xl border border-slate-800 bg-[#11161f] p-7 space-y-6">
      <div className="flex items-center gap-3">
        <div className="h-10 w-10 rounded-xl bg-indigo-600/20 border border-indigo-500/40 flex items-center justify-center">
          <ShieldCheck className="h-5 w-5 text-indigo-400" />
        </div>
        <div>
          <h1 className="text-xl font-semibold text-white">Sign in to OpsBridge</h1>
          <p className="text-xs text-slate-400">
            HttpOnly JWT + CSRF · PostgreSQL RLS tenant binding
          </p>
        </div>
      </div>

      <form onSubmit={handleSubmit} className="space-y-4 text-sm">
        <div>
          <label className="block text-xs text-slate-400 mb-1">Tenant Slug</label>
          <input
            value={tenantSlug}
            onChange={(e) => setTenantSlug(e.target.value)}
            required
            placeholder="your-tenant-slug"
            className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-slate-100 font-mono focus:outline-none focus:border-indigo-500"
          />
        </div>
        <div>
          <label className="block text-xs text-slate-400 mb-1">Email</label>
          <input
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
            placeholder="operator@company.com"
            className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-slate-100 focus:outline-none focus:border-indigo-500"
          />
        </div>
        <div>
          <label className="block text-xs text-slate-400 mb-1">Password</label>
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            placeholder="••••••••••••"
            className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-slate-100 focus:outline-none focus:border-indigo-500"
          />
        </div>

        {error && (
          <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
            {error}
          </div>
        )}

        <button
          disabled={submitting}
          type="submit"
          className="w-full rounded-lg bg-indigo-600 py-2.5 text-sm font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
        >
          {submitting ? "Signing in..." : "Sign in"}
        </button>
      </form>

      {IS_DEV && (
        <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3 text-[11px] text-slate-400 space-y-1 font-mono">
          <p className="text-slate-300 font-sans font-medium">
            Local Dev Seed Accounts (`acme-prod` / `beta-staging`):
          </p>
          <p>admin@acme-prod.example · engineer@acme-prod.example · viewer@acme-prod.example</p>
        </div>
      )}
    </div>
  );
}
