"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  AlertTriangle,
  BarChart3,
  Layers,
  LogIn,
  LogOut,
  Settings,
  ShieldCheck,
} from "lucide-react";
import { useAuth } from "@/components/AuthContext";

const NAV_ITEMS = [
  { href: "/", label: "Live Incidents", icon: AlertTriangle },
  { href: "/traces", label: "Trace Waterfall", icon: Activity },
  { href: "/dlq", label: "DLQ Replay", icon: Layers },
  { href: "/evals", label: "Eval Benchmarks", icon: BarChart3 },
  { href: "/settings", label: "Settings & RBAC", icon: Settings },
];

export function Sidebar() {
  const pathname = usePathname();
  const { user, apiOnline, logout } = useAuth();

  return (
    <aside className="w-60 shrink-0 border-r border-slate-800 bg-[#0d1117] px-4 py-6 flex flex-col justify-between">
      <div>
        <div className="flex items-center gap-2.5 px-2 mb-8">
          <div className="h-8 w-8 rounded-lg bg-indigo-600/20 border border-indigo-500/40 flex items-center justify-center">
            <ShieldCheck className="h-4 w-4 text-indigo-400" />
          </div>
          <div>
            <p className="text-sm font-semibold text-white tracking-tight">OpsBridge</p>
            <p className="text-[11px] text-slate-400">Multi-Tenant AI SRE</p>
          </div>
        </div>

        <nav className="space-y-1">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active =
              item.href === "/"
                ? pathname === "/"
                : pathname.startsWith(item.href.split("/").slice(0, 2).join("/"));
            return (
              <Link
                key={item.href}
                href={item.href}
                className={`flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm transition ${
                  active
                    ? "bg-indigo-600/15 text-indigo-300 border border-indigo-500/30"
                    : "text-slate-400 hover:text-slate-200 hover:bg-slate-800/60 border border-transparent"
                }`}
              >
                <Icon className="h-4 w-4" />
                <span>{item.label}</span>
              </Link>
            );
          })}
        </nav>
      </div>

      <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-3 text-xs space-y-2">
        <div className="flex items-center justify-between">
          <span className="text-slate-400">Session</span>
          <span
            className={`rounded px-1.5 py-0.5 text-[10px] font-mono ${
              apiOnline
                ? "bg-emerald-500/15 text-emerald-300"
                : "bg-amber-500/15 text-amber-300"
            }`}
          >
            {apiOnline ? "API LIVE" : "OFFLINE"}
          </span>
        </div>

        {user ? (
          <>
            <p className="font-mono text-slate-200 truncate" title={user.email}>
              {user.email}
            </p>
            <p className="text-[11px] text-emerald-400 font-mono">role: {user.role}</p>
            <button
              onClick={logout}
              className="mt-1 w-full flex items-center justify-center gap-1.5 rounded border border-slate-700 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
            >
              <LogOut className="h-3 w-3" />
              Sign out
            </button>
          </>
        ) : (
          <>
            <p className="text-[11px] text-slate-400">Not signed in</p>
            <Link
              href="/login"
              className="w-full flex items-center justify-center gap-1.5 rounded bg-indigo-600 py-1.5 text-[11px] font-medium text-white hover:bg-indigo-500"
            >
              <LogIn className="h-3 w-3" />
              Sign in (JWT)
            </Link>
          </>
        )}
      </div>
    </aside>
  );
}
