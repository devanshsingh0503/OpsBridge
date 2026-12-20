"use client";

import { createAuthClient, isAuthError } from "@neon/auth/next";

export const authClient = createAuthClient();
export { isAuthError };
