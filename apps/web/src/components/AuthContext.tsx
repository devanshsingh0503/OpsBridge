"use client";

import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { apiFetch, type AuthUser } from "@/lib/api";
import { authClient } from "@/lib/auth/client";
import { exchangeNeonSessionForOpsBridge } from "@/lib/auth/exchange";

interface AuthContextValue {
  user: AuthUser | null;
  apiOnline: boolean;
  loading: boolean;
  refreshAuth: () => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue>({
  user: null,
  apiOnline: false,
  loading: true,
  refreshAuth: async () => {},
  logout: async () => {},
});

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [apiOnline, setApiOnline] = useState(false);
  const [loading, setLoading] = useState(true);

  const refreshAuth = useCallback(async () => {
    try {
      let res = await apiFetch("/api/v1/auth/me");
      setApiOnline(true);
      if (res.status === 401) {
        try {
          const exchanged = await exchangeNeonSessionForOpsBridge();
          if (exchanged) {
            res = await apiFetch("/api/v1/auth/me");
          }
        } catch {
          // Leave user unauthenticated if Neon session is absent or exchange fails.
        }
      }
      if (res.ok) {
        const data: AuthUser = await res.json();
        setUser(data);
      } else {
        setUser(null);
      }
    } catch {
      setApiOnline(false);
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  const logout = useCallback(async () => {
    try {
      await apiFetch("/api/v1/auth/logout", { method: "POST" });
    } catch {
      // Ignore offline error when clearing local state.
    }
    try {
      await authClient.signOut();
    } catch {
      // Ignore Neon Auth sign-out errors if no Neon session is active.
    }
    setUser(null);
  }, []);

  useEffect(() => {
    refreshAuth();
  }, [refreshAuth]);

  return (
    <AuthContext.Provider value={{ user, apiOnline, loading, refreshAuth, logout }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  return useContext(AuthContext);
}
