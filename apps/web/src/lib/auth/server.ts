import { createNeonAuth, type NeonAuth } from "@neon/auth/next/server";

let cachedAuth: NeonAuth | null = null;

/** Lazily initialize Neon Auth so Next.js build succeeds without runtime cookie secrets. */
export function getNeonAuth(): NeonAuth {
  if (cachedAuth) return cachedAuth;
  const baseUrl = process.env.NEON_AUTH_BASE_URL?.trim();
  const secret = process.env.NEON_AUTH_COOKIE_SECRET?.trim();
  if (!baseUrl) {
    throw new Error("NEON_AUTH_BASE_URL is not configured");
  }
  if (!secret || secret.length < 32) {
    throw new Error("NEON_AUTH_COOKIE_SECRET must be at least 32 characters");
  }
  cachedAuth = createNeonAuth({
    baseUrl,
    cookies: { secret },
  });
  return cachedAuth;
}
