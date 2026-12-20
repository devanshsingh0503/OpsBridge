"use client";

import { apiFetch } from "@/lib/api";
import { authClient } from "@/lib/auth/client";

/** Retrieve a short-lived Neon Auth EdDSA JWT and exchange it for OpsBridge RLS session cookies. */
export async function exchangeNeonSessionForOpsBridge(): Promise<string | null> {
  let jwtToken: string | null = null;

  try {
    const tokenRes = await authClient.token();
    if (tokenRes?.data?.token) {
      jwtToken = tokenRes.data.token;
    }
  } catch {
    // Fallback to getSession header below.
  }

  if (!jwtToken) {
    let headerJwt: string | null = null;
    const sessionRes = await authClient.getSession({
      fetchOptions: {
        onSuccess: (ctx) => {
          const hdr = ctx.response.headers.get("set-auth-jwt");
          if (hdr) headerJwt = hdr;
        },
      },
    });
    const sessionObj = sessionRes?.data?.session as { token?: string } | undefined;
    jwtToken = headerJwt || sessionObj?.token || null;
  }

  if (!jwtToken) {
    try {
      const resp = await fetch("/api/auth/token", { credentials: "include" });
      if (resp.ok) {
        const body = (await resp.json()) as { token?: string };
        if (body?.token) jwtToken = body.token;
      }
    } catch {
      // Final fallback failed.
    }
  }

  if (!jwtToken) {
    return null;
  }

  const exchangeRes = await apiFetch("/api/v1/auth/neon-exchange", {
    method: "POST",
    headers: { Authorization: `Bearer ${jwtToken}` },
  });
  if (!exchangeRes.ok) {
    const err = await exchangeRes.json().catch(() => ({}));
    throw new Error(err.detail || "Unable to initialize OpsBridge tenant session");
  }
  return jwtToken;
}
