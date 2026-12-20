"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Mail, ShieldCheck } from "lucide-react";
import { useAuth } from "@/components/AuthContext";
import { apiFetch } from "@/lib/api";
import { authClient, isAuthError } from "@/lib/auth/client";
import { exchangeNeonSessionForOpsBridge } from "@/lib/auth/exchange";

type AuthMode = "signin" | "signup" | "otp";

function extractErrorMessage(err: unknown, fallback: string): string {
  if (isAuthError(err)) {
    return err.message || fallback;
  }
  if (err && typeof err === "object" && "message" in err && typeof err.message === "string") {
    return err.message || fallback;
  }
  return fallback;
}

export default function LoginPage() {
  const router = useRouter();
  const { user, refreshAuth } = useAuth();

  const [mode, setMode] = useState<AuthMode>("signin");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [otp, setOtp] = useState("");
  const [otpSent, setOtpSent] = useState(false);
  const [showTenantInput, setShowTenantInput] = useState(false);
  const [tenantSlug, setTenantSlug] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("neon_callback") === "1") {
      setSubmitting(true);
      exchangeNeonSessionForOpsBridge()
        .then(async (tok) => {
          if (!tok) {
            setError("GitHub sign-in did not establish a session. Check OAuth configuration.");
            return;
          }
          await refreshAuth();
          router.replace("/");
        })
        .catch((err) => {
          setError(extractErrorMessage(err, "Unable to complete sign-in"));
        })
        .finally(() => setSubmitting(false));
      return;
    }
    if (user) {
      router.replace("/");
    }
  }, [user, refreshAuth, router]);

  const handleGitHubSignIn = async () => {
    setError(null);
    setInfo(null);
    setSubmitting(true);
    try {
      const res = await authClient.signIn.social({
        provider: "github",
        callbackURL: `${window.location.origin}/login?neon_callback=1`,
      });
      if (res?.error) {
        throw new Error(res.error.message || "GitHub login is not configured yet");
      }
    } catch (err) {
      setError(
        extractErrorMessage(
          err,
          "GitHub sign-in failed. Confirm GitHub OAuth credentials are configured in Neon Auth."
        )
      );
      setSubmitting(false);
    }
  };

  const handleEmailSignIn = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setInfo(null);
    setSubmitting(true);
    try {
      // Explicit tenant slug uses direct workspace password login.
      if (tenantSlug.trim()) {
        const res = await apiFetch("/api/v1/auth/login", {
          method: "POST",
          body: JSON.stringify({ tenant_slug: tenantSlug.trim(), email, password }),
        });
        if (!res.ok) {
          const data = await res.json().catch(() => ({}));
          throw new Error(data.detail || "Invalid credentials");
        }
        await refreshAuth();
        router.push("/");
        return;
      }

      let neonSignedIn = false;
      try {
        const res = await authClient.signIn.email({ email, password });
        if (!res?.error) {
          neonSignedIn = true;
        }
      } catch {
        neonSignedIn = false;
      }

      if (neonSignedIn) {
        const tok = await exchangeNeonSessionForOpsBridge();
        if (!tok) throw new Error("Failed to obtain Neon Auth session token");
        await refreshAuth();
        router.push("/");
        return;
      }

      // Fallback for pre-seeded / admin-created workspace password users.
      const legacyRes = await apiFetch("/api/v1/auth/login", {
        method: "POST",
        body: JSON.stringify({ email, password }),
      });
      if (!legacyRes.ok) {
        const data = await legacyRes.json().catch(() => ({}));
        throw new Error(data.detail || "Invalid email or password");
      }
      await refreshAuth();
      router.push("/");
    } catch (err) {
      setError(extractErrorMessage(err, "Invalid email or password"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleEmailSignUp = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setInfo(null);
    setSubmitting(true);
    try {
      const res = await authClient.signUp.email({
        email,
        password,
        name: name.trim() || email.split("@")[0],
      });
      if (res?.error) {
        throw new Error(res.error.message || "Unable to create account");
      }
      const tok = await exchangeNeonSessionForOpsBridge();
      if (!tok) {
        setInfo("Account created! Check your email if verification is enabled, then sign in.");
        return;
      }
      await refreshAuth();
      router.push("/");
    } catch (err) {
      setError(extractErrorMessage(err, "Unable to create account"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleSendOtp = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setInfo(null);
    setSubmitting(true);
    try {
      const res = await authClient.emailOtp.sendVerificationOtp({
        email,
        type: "sign-in",
      });
      if (res?.error) {
        throw new Error(res.error.message || "Unable to send verification code");
      }
      setOtpSent(true);
      setInfo(`Sent a 6-digit login code to ${email}`);
    } catch (err) {
      setError(extractErrorMessage(err, "Unable to send verification code"));
    } finally {
      setSubmitting(false);
    }
  };

  const handleVerifyOtp = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setInfo(null);
    setSubmitting(true);
    try {
      const res = await authClient.signIn.emailOtp({ email, otp: otp.trim() });
      if (res?.error) {
        throw new Error(res.error.message || "Invalid or expired code");
      }
      const tok = await exchangeNeonSessionForOpsBridge();
      if (!tok) throw new Error("Failed to obtain Neon Auth session token");
      await refreshAuth();
      router.push("/");
    } catch (err) {
      setError(extractErrorMessage(err, "Invalid or expired code"));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="max-w-md mx-auto mt-10 rounded-2xl border border-slate-800 bg-[#11161f] p-7 space-y-5">
      <div className="flex items-center gap-3">
        <div className="h-10 w-10 rounded-xl bg-indigo-600/20 border border-indigo-500/40 flex items-center justify-center">
          <ShieldCheck className="h-5 w-5 text-indigo-400" />
        </div>
        <div>
          <h1 className="text-xl font-semibold text-white">Sign in to OpsBridge</h1>
          <p className="text-xs text-slate-400">
            Email, OTP & GitHub OAuth · Neon Auth + PostgreSQL RLS
          </p>
        </div>
      </div>

      <button
        type="button"
        disabled={submitting}
        onClick={handleGitHubSignIn}
        className="w-full flex items-center justify-center gap-2.5 rounded-lg border border-slate-700 bg-slate-900 py-2.5 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
      >
        <svg className="h-4 w-4" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <path
            fillRule="evenodd"
            clipRule="evenodd"
            d="M12 2C6.477 2 2 6.484 2 12.017c0 4.425 2.865 8.18 6.839 9.504.5.092.682-.217.682-.483 0-.237-.008-.868-.013-1.703-2.782.605-3.369-1.343-3.369-1.343-.454-1.158-1.11-1.466-1.11-1.466-.908-.62.069-.608.069-.608 1.003.07 1.53 1.032 1.53 1.032.892 1.53 2.341 1.088 2.91.832.092-.647.35-1.088.636-1.338-2.22-.253-4.555-1.113-4.555-4.951 0-1.093.39-1.988 1.029-2.688-.103-.253-.446-1.272.098-2.65 0 0 .84-.27 2.75 1.026A9.564 9.564 0 0112 6.844c.85.004 1.705.115 2.504.337 1.909-1.296 2.747-1.027 2.747-1.027.546 1.379.202 2.398.1 2.651.64.7 1.028 1.595 1.028 2.688 0 3.848-2.339 4.695-4.566 4.943.359.309.678.92.678 1.855 0 1.338-.012 2.419-.012 2.747 0 .268.18.58.688.482A10.019 10.019 0 0022 12.017C22 6.484 17.522 2 12 2z"
          />
        </svg>
        Continue with GitHub
      </button>

      <div className="flex items-center gap-3 text-[11px] text-slate-500">
        <div className="h-px flex-1 bg-slate-800" />
        <span>or use email</span>
        <div className="h-px flex-1 bg-slate-800" />
      </div>

      <div className="grid grid-cols-3 rounded-lg border border-slate-800 bg-slate-900/70 p-1 text-xs">
        {[
          { id: "signin", label: "Sign in" },
          { id: "signup", label: "Create account" },
          { id: "otp", label: "Email code" },
        ].map((tab) => (
          <button
            key={tab.id}
            type="button"
            onClick={() => {
              setMode(tab.id as AuthMode);
              setError(null);
              setInfo(null);
            }}
            className={`rounded-md py-1.5 font-medium transition ${
              mode === tab.id
                ? "bg-indigo-600 text-white"
                : "text-slate-400 hover:text-slate-200"
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {mode === "signin" && (
        <form onSubmit={handleEmailSignIn} className="space-y-3.5 text-sm">
          <div>
            <label className="block text-xs text-slate-400 mb-1">Email</label>
            <input
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
              placeholder="you@company.com"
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

          {showTenantInput && (
            <div>
              <label className="block text-xs text-slate-400 mb-1">
                Tenant Slug (optional)
              </label>
              <input
                value={tenantSlug}
                onChange={(e) => setTenantSlug(e.target.value)}
                placeholder="acme-prod"
                className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-slate-100 font-mono focus:outline-none focus:border-indigo-500"
              />
            </div>
          )}

          <button
            disabled={submitting}
            type="submit"
            className="w-full rounded-lg bg-indigo-600 py-2.5 text-sm font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            {submitting ? "Signing in..." : "Sign in with Email"}
          </button>

          <button
            type="button"
            onClick={() => setShowTenantInput((v) => !v)}
            className="w-full text-center text-[11px] text-slate-400 hover:text-slate-200"
          >
            {showTenantInput ? "Hide tenant slug" : "Specify tenant slug (multi-workspace)"}
          </button>
        </form>
      )}

      {mode === "signup" && (
        <form onSubmit={handleEmailSignUp} className="space-y-3.5 text-sm">
          <div>
            <label className="block text-xs text-slate-400 mb-1">Full Name</label>
            <input
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
              placeholder="Devansh Singh"
              className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-slate-100 focus:outline-none focus:border-indigo-500"
            />
          </div>
          <div>
            <label className="block text-xs text-slate-400 mb-1">Email</label>
            <input
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
              placeholder="you@company.com"
              className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-slate-100 focus:outline-none focus:border-indigo-500"
            />
          </div>
          <div>
            <label className="block text-xs text-slate-400 mb-1">Password (min 8 chars)</label>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
              minLength={8}
              placeholder="••••••••••••"
              className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-slate-100 focus:outline-none focus:border-indigo-500"
            />
          </div>
          <button
            disabled={submitting}
            type="submit"
            className="w-full rounded-lg bg-indigo-600 py-2.5 text-sm font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            {submitting ? "Creating workspace..." : "Create Account & Workspace"}
          </button>
        </form>
      )}

      {mode === "otp" && (
        <form onSubmit={otpSent ? handleVerifyOtp : handleSendOtp} className="space-y-3.5 text-sm">
          <div>
            <label className="block text-xs text-slate-400 mb-1">Email</label>
            <input
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
              disabled={otpSent}
              placeholder="you@company.com"
              className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-slate-100 focus:outline-none focus:border-indigo-500 disabled:opacity-60"
            />
          </div>
          {otpSent && (
            <div>
              <label className="block text-xs text-slate-400 mb-1">6-Digit Code</label>
              <input
                type="text"
                value={otp}
                onChange={(e) => setOtp(e.target.value)}
                required
                placeholder="123456"
                className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-slate-100 font-mono tracking-widest focus:outline-none focus:border-indigo-500"
              />
            </div>
          )}
          <button
            disabled={submitting}
            type="submit"
            className="w-full flex items-center justify-center gap-2 rounded-lg bg-indigo-600 py-2.5 text-sm font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            <Mail className="h-4 w-4" />
            {submitting
              ? "Please wait..."
              : otpSent
                ? "Verify Code & Sign in"
                : "Send 6-Digit Email Code"}
          </button>
          {otpSent && (
            <button
              type="button"
              onClick={() => {
                setOtpSent(false);
                setOtp("");
              }}
              className="w-full text-center text-[11px] text-slate-400 hover:text-slate-200"
            >
              Use a different email
            </button>
          )}
        </form>
      )}

      {info && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-300">
          {info}
        </div>
      )}

      {error && (
        <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
          {error}
        </div>
      )}
    </div>
  );
}
