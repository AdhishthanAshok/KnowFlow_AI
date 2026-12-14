"use client";

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import { useRouter } from "next/navigation";
import {
  authApi,
  AuthMeResponse,
  clearStoredSession,
  getStoredSession,
  LoginRequest,
  RegisterRequest,
  saveStoredSession,
  setUnauthorizedHandler,
  SwitchTenantRequest,
  TokenResponse,
} from "@/lib/api";

interface AuthContextValue {
  user: AuthMeResponse | null;
  isLoading: boolean;
  isAuthenticated: boolean;
  login: (payload: LoginRequest) => Promise<AuthMeResponse>;
  register: (payload: RegisterRequest) => Promise<AuthMeResponse>;
  switchTenant: (payload: SwitchTenantRequest) => Promise<AuthMeResponse>;
  logout: () => void;
  refreshUser: () => Promise<AuthMeResponse | null>;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const [user, setUser] = useState<AuthMeResponse | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(true);

  const logout = useCallback(() => {
    clearStoredSession();
    setUser(null);
    router.replace("/login");
  }, [router]);

  const refreshUser = useCallback(async (): Promise<AuthMeResponse | null> => {
    const session = getStoredSession();
    if (!session) {
      setUser(null);
      setIsLoading(false);
      return null;
    }

    try {
      const profile = await authApi.me();
      setUser(profile);
      return profile;
    } catch {
      clearStoredSession();
      setUser(null);
      return null;
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      clearStoredSession();
      setUser(null);
      router.replace("/login");
    });

    void refreshUser();

    return () => {
      setUnauthorizedHandler(null);
    };
  }, [refreshUser, router]);

  const completeAuth = useCallback(
    async (tokens: TokenResponse): Promise<AuthMeResponse> => {
      saveStoredSession(tokens);
      const profile = await authApi.me();
      setUser(profile);
      setIsLoading(false);
      return profile;
    },
    []
  );

  const login = useCallback(
    async (payload: LoginRequest): Promise<AuthMeResponse> => {
      const tokens = await authApi.login(payload);
      return completeAuth(tokens);
    },
    [completeAuth]
  );

  const register = useCallback(
    async (payload: RegisterRequest): Promise<AuthMeResponse> => {
      const tokens = await authApi.register(payload);
      return completeAuth(tokens);
    },
    [completeAuth]
  );

  const switchTenant = useCallback(
    async (payload: SwitchTenantRequest): Promise<AuthMeResponse> => {
      const tokens = await authApi.switchTenant(payload);
      return completeAuth(tokens);
    },
    [completeAuth]
  );

  const value = useMemo<AuthContextValue>(
    () => ({
      user,
      isLoading,
      isAuthenticated: Boolean(user),
      login,
      register,
      switchTenant,
      logout,
      refreshUser,
    }),
    [user, isLoading, login, register, switchTenant, logout, refreshUser]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error("useAuth must be used within an AuthProvider.");
  }
  return context;
}
