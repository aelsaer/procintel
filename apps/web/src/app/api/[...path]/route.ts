import { NextRequest, NextResponse } from "next/server";
import { isIP } from "node:net";

import {
  AUTH_SESSION_COOKIE,
  openSession,
  sealSession,
  secureCookieOptions,
  type BrowserSession,
} from "@/lib/server-auth";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const HOP_BY_HOP_HEADERS = new Set([
  "connection",
  "content-length",
  "content-encoding",
  "host",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
]);

function firstForwardedValue(value: string | null): string | null {
  return value?.split(",", 1)[0]?.trim() || null;
}

function expectedBrowserOrigins(request: NextRequest): Set<string> {
  const origins = new Set([request.nextUrl.origin]);
  const protocol = firstForwardedValue(request.headers.get("x-forwarded-proto"))
    ?? request.nextUrl.protocol.replace(":", "");
  const hosts = [
    firstForwardedValue(request.headers.get("x-forwarded-host")),
    request.headers.get("host"),
  ];
  for (const host of hosts) {
    if (host) origins.add(`${protocol}://${host}`);
  }
  for (const configured of [process.env.PROCINTEL_WEB_ORIGIN, process.env.OIDC_REDIRECT_URI]) {
    if (!configured) continue;
    try {
      origins.add(new URL(configured).origin);
    } catch {
      // Invalid deployment configuration must not weaken the origin check.
    }
  }
  return origins;
}

type RefreshOutcome =
  | { kind: "session"; session: BrowserSession }
  | { kind: "rejected" }
  | { kind: "unavailable" };

// Requests that arrive together near expiry share one refresh. With refresh
// token rotation, a second refresh using the same token is revoked and would
// log the user out. The result stays cached briefly so a request that still
// carries the old cookie gets the new tokens instead of reusing the old one.
// This only coordinates requests within one web server process.
const REFRESH_RESULT_TTL_MS = 60_000;
const refreshes = new Map<string, { result: Promise<RefreshOutcome>; expiresAt: number }>();

async function requestRefresh(session: BrowserSession, refreshToken: string): Promise<RefreshOutcome> {
  const clientSecret = process.env.OIDC_CLIENT_SECRET;
  if (process.env.NODE_ENV === "production" && !clientSecret) return { kind: "rejected" };
  let response: Response;
  try {
    response = await fetch(session.tokenEndpoint, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({
        grant_type: "refresh_token",
        refresh_token: refreshToken,
        client_id: session.clientId,
        ...(clientSecret ? { client_secret: clientSecret } : {}),
      }),
      cache: "no-store",
      signal: AbortSignal.timeout(10_000),
    });
  } catch {
    return { kind: "unavailable" };
  }
  // 400/401 is the identity provider refusing the refresh token (expired,
  // revoked or reused). Anything else is the provider being unavailable.
  if (response.status === 400 || response.status === 401) return { kind: "rejected" };
  if (!response.ok) return { kind: "unavailable" };
  try {
    const body = await response.json() as {
      access_token?: string;
      refresh_token?: string;
      expires_in?: number;
    };
    if (!body.access_token) return { kind: "unavailable" };
    return {
      kind: "session",
      session: {
        ...session,
        accessToken: body.access_token,
        refreshToken: body.refresh_token ?? refreshToken,
        expiresAt: Date.now() + Math.max(body.expires_in ?? 300, 30) * 1000,
      },
    };
  } catch {
    return { kind: "unavailable" };
  }
}

function sharedRefresh(session: BrowserSession, refreshToken: string): Promise<RefreshOutcome> {
  const now = Date.now();
  for (const [key, entry] of refreshes) {
    if (entry.expiresAt <= now) refreshes.delete(key);
  }
  const existing = refreshes.get(refreshToken);
  if (existing) return existing.result;
  const result = requestRefresh(session, refreshToken);
  refreshes.set(refreshToken, { result, expiresAt: now + REFRESH_RESULT_TTL_MS });
  // Do not cache an outage: the next request should try again.
  void result.then((outcome) => {
    if (outcome.kind === "unavailable") refreshes.delete(refreshToken);
  });
  return result;
}

async function refreshSession(session: BrowserSession): Promise<RefreshOutcome> {
  if (session.expiresAt - Date.now() > 45_000) return { kind: "session", session };
  if (!session.refreshToken) {
    return session.expiresAt > Date.now() ? { kind: "session", session } : { kind: "rejected" };
  }
  const outcome = await sharedRefresh(session, session.refreshToken);
  if (outcome.kind === "session") {
    // Keep this request's own fields (for example the end-session endpoint).
    return { kind: "session", session: { ...session, ...outcome.session } };
  }
  // A short outage must not log the user out while their token still works.
  if (outcome.kind === "unavailable" && session.expiresAt - Date.now() > 5_000) {
    return { kind: "session", session };
  }
  return outcome;
}

async function proxy(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  if (MUTATING_METHODS.has(request.method)) {
    const origin = request.headers.get("origin");
    const fetchSite = request.headers.get("sec-fetch-site");
    const originRejected = origin !== null && !expectedBrowserOrigins(request).has(origin);
    if (originRejected || fetchSite === "cross-site") {
      return NextResponse.json({ detail: "Cross-site request rejected" }, { status: 403 });
    }
  }

  const originalSession = openSession<BrowserSession>(request.cookies.get(AUTH_SESSION_COOKIE)?.value);
  const refreshed = originalSession ? await refreshSession(originalSession) : null;
  if (refreshed?.kind === "unavailable") {
    // Keep the cookie: the session is still valid once the identity
    // provider answers again.
    return NextResponse.json(
      { detail: "Η υπηρεσία σύνδεσης δεν είναι διαθέσιμη. Δοκιμάστε ξανά σε λίγο." },
      { status: 503, headers: { "Cache-Control": "no-store", "Retry-After": "5" } },
    );
  }
  const session = refreshed?.kind === "session" ? refreshed.session : null;
  const { path } = await context.params;
  if (path.length === 1 && path[0] === "metrics") {
    return NextResponse.json({ detail: "Not found" }, { status: 404 });
  }
  const backendBase = (process.env.API_BASE_URL ?? "http://localhost:8000").replace(/\/$/, "");
  const target = `${backendBase}/${path.map(encodeURIComponent).join("/")}${request.nextUrl.search}`;
  const headers = new Headers(request.headers);
  for (const name of HOP_BY_HOP_HEADERS) headers.delete(name);
  headers.delete("cookie");
  headers.delete("authorization");
  headers.delete("forwarded");
  headers.delete("x-forwarded-for");
  headers.delete("x-forwarded-host");
  headers.delete("x-forwarded-proto");
  headers.delete("x-procintel-client-ip");
  const forwardedClient = request.headers
    .get("x-forwarded-for")
    ?.split(",")
    .at(-1)
    ?.trim();
  if (forwardedClient && isIP(forwardedClient)) {
    headers.set("x-procintel-client-ip", forwardedClient);
  }
  if (session) headers.set("Authorization", `Bearer ${session.accessToken}`);

  let upstream: Response;
  try {
    upstream = await fetch(target, {
      method: request.method,
      headers,
      body: request.method === "GET" || request.method === "HEAD" ? undefined : request.body,
      redirect: "manual",
      duplex: "half",
    } as RequestInit & { duplex: "half" });
  } catch {
    return NextResponse.json({ detail: "Το API δεν είναι διαθέσιμο." }, { status: 502 });
  }

  const responseHeaders = new Headers(upstream.headers);
  for (const name of HOP_BY_HOP_HEADERS) responseHeaders.delete(name);
  responseHeaders.delete("set-cookie");
  const response = new NextResponse(upstream.body, { status: upstream.status, headers: responseHeaders });
  response.headers.set("Cache-Control", response.headers.get("Cache-Control") ?? "no-store");
  if (originalSession && !session) {
    response.cookies.set(AUTH_SESSION_COOKIE, "", { ...secureCookieOptions, maxAge: 0 });
  } else if (session && session !== originalSession) {
    const sealed = sealSession(session);
    if (sealed.length > 3800) {
      response.cookies.set(AUTH_SESSION_COOKIE, "", { ...secureCookieOptions, maxAge: 0 });
    } else {
      response.cookies.set(AUTH_SESSION_COOKIE, sealed, {
        ...secureCookieOptions,
        maxAge: 12 * 60 * 60,
      });
    }
  }
  return response;
}

export const GET = proxy;
export const POST = proxy;
export const PUT = proxy;
export const PATCH = proxy;
export const DELETE = proxy;
export const HEAD = proxy;
