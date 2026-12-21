import type { AccessControlProvider, AuthProvider } from "@refinedev/core";
import { ApiError, api } from "@/lib/api";
import { clearOidcSession, startLogoutRedirect } from "@/lib/oidc";

export const ACCESS_TOKEN_KEY = "procintel_access_token";
export const LOCAL_SESSION_KEY = "procintel_local_session";

function clearClientSession() {
  if (typeof window === "undefined") return;
  clearOidcSession();
  window.localStorage.removeItem(LOCAL_SESSION_KEY);
}

const SESSION_CHECK_RETRY_MS = [1_000, 3_000];

/** No answer, a timeout, rate limiting or a server error: not a verdict on the session. */
export function isServerTrouble(error: unknown): boolean {
  if (!(error instanceof ApiError)) return false;
  return error.status === 0 || error.status === 408 || error.status === 429 || error.status >= 500;
}

async function getMeRetryingBusyServer() {
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await api.getMe();
    } catch (error) {
      const delay = SESSION_CHECK_RETRY_MS[attempt];
      if (delay === undefined || !isServerTrouble(error)) throw error;
      await new Promise((resolve) => setTimeout(resolve, delay));
    }
  }
}

export const procurementAuthProvider: AuthProvider = {
  login: async ({ token, mode, redirectTo }: { token?: string; mode?: "local"; redirectTo?: string }) => {
    if (token && typeof window !== "undefined") {
      // Remove bearer tokens left by pre-BFF releases; new sessions never
      // expose credentials to JavaScript.
      window.localStorage.removeItem(ACCESS_TOKEN_KEY);
    }
    try {
      await api.getMe();
      if (mode === "local" && typeof window !== "undefined") {
        // This is only a non-secret development UX marker. OIDC credentials
        // remain exclusively in the encrypted HttpOnly cookie.
        window.localStorage.setItem(LOCAL_SESSION_KEY, "true");
      }
      try {
        // §40.3 names "login" as an audited action; a failure to record it
        // must not fail a login that otherwise succeeded.
        await api.acknowledgeLogin();
      } catch {
        // best-effort
      }
      return { success: true, redirectTo: redirectTo ?? "/" };
    } catch (error) {
      if (token) clearClientSession();
      return { success: false, error: error as Error };
    }
  },
  logout: async () => {
    const oidcRedirectStarted = startLogoutRedirect();
    if (!oidcRedirectStarted) clearClientSession();
    return { success: true, redirectTo: oidcRedirectStarted ? undefined : "/login" };
  },
  check: async () => {
    if (typeof window !== "undefined") {
      const hasLegacyToken = Boolean(window.localStorage.getItem(ACCESS_TOKEN_KEY));
      const hasLocalSession = window.localStorage.getItem(LOCAL_SESSION_KEY) === "true";
      const oidcConfigured = Boolean(await (await import("@/lib/oidc")).getOidcConfig());
      if (!oidcConfigured && !hasLegacyToken && !hasLocalSession) return { authenticated: false };
    }
    try {
      await getMeRetryingBusyServer();
      return { authenticated: true };
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) clearClientSession();
      // A busy or unreachable server says nothing about the session. Sending
      // the user to the login screen then looked like being logged out; keep
      // them on the page, where each panel shows its own error.
      if (isServerTrouble(error)) return { authenticated: true, error: error as Error };
      return { authenticated: false, error: error as Error };
    }
  },
  getPermissions: async () => (await api.getMe()).role,
  getIdentity: async () => {
    const me = await api.getMe();
    return { id: me.subject, name: me.email ?? me.subject, role: me.role, tenant: me.tenant_name };
  },
  onError: async (error) => ({ error }),
};

const writeActions = new Set(["create", "edit", "delete"]);

export const procurementAccessControlProvider: AccessControlProvider = {
  can: async ({ action }) => {
    const me = await api.getMe();
    const forbidden = me.role === "VIEWER" && writeActions.has(action);
    return { can: !forbidden, reason: forbidden ? "Ο ρόλος VIEWER έχει μόνο δικαίωμα ανάγνωσης." : undefined };
  },
};
