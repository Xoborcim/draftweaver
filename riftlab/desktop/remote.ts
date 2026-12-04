/** Authenticated client for one Draftweaver server origin. Runs only in the Electron main process.
 *
 * * The access token lives only in this object's memory. The refresh token is handed to ``persist`` (which encrypts
 *   it with Windows DPAPI through Electron safeStorage) and is otherwise only in memory. Passwords and invitation
 *   codes pass through once and are never stored.
 * * Refresh is single-flight: concurrent requests that find the access token expired wait for one refresh, so a
 *   rotated refresh token is never presented twice (which the server would treat as replay and end the session).
 * * Any refresh failure ends the local session and clears stored material: a revoked or expired session can never
 *   silently re-authenticate (the desktop never has the password to do so).
 * * Requests are bounded: timeout, concurrency limit, cancellation through AbortSignal, no redirects. */

import { classifyApiError, classifyNetworkError, RemoteError } from "./diagnostics.ts";
import { safeApiPath } from "./address.ts";

export type FetchInit = { method: string; headers: Record<string, string>; body?: string; signal: AbortSignal; redirect: "error"; cache?: "no-store" };
export type FetchResponse = { status: number; headers: { get(name: string): string | null }; text(): Promise<string> };
export type FetchLike = (url: string, init: FetchInit) => Promise<FetchResponse>;
export type Device = { label: string; platform: "windows" | "macos" | "linux" | "other" };
export type Identity = { user_id: string; device_id: string };

export const DESKTOP_VERSION = "0.8.0";
export const REQUIRED = { api: 1, revision: 2 };

export type RemoteOptions = {
  origin: string;
  fetch: FetchLike;
  persist(refreshToken: string | null, identity: Identity | null): void | Promise<void>;
  onSignedOut?(error: RemoteError): void;
  tailnet?: boolean;
  tailscaleUp?: () => boolean;
  timeoutMs?: number;
  maxConcurrent?: number;
  now?: () => number;
};

const versionAtLeast = (have: string, need: string) => {
  const a = have.split(".").map(n => parseInt(n, 10) || 0), b = need.split(".").map(n => parseInt(n, 10) || 0);
  for (let i = 0; i < 3; i++) { if ((a[i] ?? 0) !== (b[i] ?? 0)) return (a[i] ?? 0) > (b[i] ?? 0); }
  return true;
};

export class RemoteClient {
  readonly origin: string;
  private options: RemoteOptions;
  private access: { token: string; expiresAt: number } | null = null;
  private refreshToken: string | null = null;
  private identity: Identity | null = null;
  private refreshing: Promise<void> | null = null;
  private active = 0;
  private waiting: (() => void)[] = [];
  private controllers = new Set<AbortController>();
  private ended = false;
  refreshCount = 0;

  constructor(options: RemoteOptions) {
    this.options = { timeoutMs: 15000, maxConcurrent: 4, now: Date.now, ...options };
    this.origin = options.origin;
  }

  get signedIn() { return this.refreshToken !== null && !this.ended; }
  get who() { return this.identity; }

  /** Abort every in-flight request (server change, logout, account switch). */
  cancelAll() {
    for (const controller of this.controllers) controller.abort();
    this.controllers.clear();
  }

  private async slot<T>(work: () => Promise<T>): Promise<T> {
    if (this.active >= this.options.maxConcurrent!) await new Promise<void>(done => this.waiting.push(done));
    this.active++;
    try { return await work(); } finally {
      this.active--;
      this.waiting.shift()?.();
    }
  }

  /** One HTTP exchange. Network failures and API errors become RemoteError; bodies are parsed as JSON. */
  async exchange(method: string, path: string, body?: unknown, options: { token?: string; signal?: AbortSignal; timeoutMs?: number } = {}) {
    if (!safeApiPath(path)) throw new RemoteError("invalid_request", "Refused an invalid server path.");
    return this.slot(async () => {
      const controller = new AbortController();
      this.controllers.add(controller);
      const timeout = setTimeout(() => controller.abort(new Error("timeout")), options.timeoutMs ?? this.options.timeoutMs);
      const relay = () => controller.abort();
      options.signal?.addEventListener("abort", relay, { once: true });
      if (options.signal?.aborted) controller.abort();
      const headers: Record<string, string> = { accept: "application/json", "cache-control": "no-store" };
      if (body !== undefined) headers["content-type"] = "application/json";
      if (options.token) headers.authorization = "Bearer " + options.token;
      let response: FetchResponse;
      try {
        response = await this.options.fetch(this.origin + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body),
          signal: controller.signal, redirect: "error", cache: "no-store" });
      } catch (error) {
        const timedOut = controller.signal.aborted && String((controller.signal as any).reason?.message) === "timeout";
        if (timedOut) throw new RemoteError("timeout", "The server did not answer in time.");
        throw classifyNetworkError(error, { tailnet: !!this.options.tailnet, tailscaleUp: this.options.tailscaleUp?.() });
      } finally {
        clearTimeout(timeout);
        options.signal?.removeEventListener("abort", relay);
        this.controllers.delete(controller);
      }
      const text = await response.text().catch(() => "");
      let parsed: any = undefined;
      try { parsed = text ? JSON.parse(text) : undefined; } catch { parsed = undefined; }
      if (response.status >= 200 && response.status < 300) return parsed;
      if (response.status >= 300 && response.status < 400) throw new RemoteError("server", "The server answered with a redirect, which Draftweaver refuses.");
      if (parsed === undefined && response.status >= 400) {
        throw new RemoteError(response.status === 404 ? "not_riftlab" : "server", response.status === 404
          ? "The address answered, but not as a Draftweaver server." : "The server answered with an unexpected response.", { status: response.status });
      }
      const retry = Number(response.headers.get("retry-after")) || undefined;
      throw classifyApiError(response.status, parsed, retry);
    });
  }

  /** Probe before sign-in: reachability, TLS (by the transport), and API compatibility. */
  async compat() {
    const body = await this.exchange("GET", "/v1/compat", undefined, { timeoutMs: 8000 });
    if (!body || body.service !== "riftlab") throw new RemoteError("not_riftlab", "The address answered, but not as a Draftweaver server.");
    if (body.api !== REQUIRED.api || !(Number(body.revision) >= REQUIRED.revision)) {
      throw new RemoteError("incompatible", `This server offers API ${body.api}.${body.revision}; this desktop needs ${REQUIRED.api}.${REQUIRED.revision} or newer.`);
    }
    if (typeof body.minimum_desktop === "string" && !versionAtLeast(DESKTOP_VERSION, body.minimum_desktop)) {
      throw new RemoteError("incompatible", `This server needs Draftweaver desktop ${body.minimum_desktop} or newer (this is ${DESKTOP_VERSION}).`);
    }
    return { api: body.api as number, revision: body.revision as number };
  }

  private async adopt(tokens: any) {
    if (!tokens || typeof tokens.access_token !== "string" || typeof tokens.refresh_token !== "string") {
      throw new RemoteError("server", "The server returned an incomplete sign-in response.");
    }
    this.ended = false;
    const lifetime = Math.max(30, Number(tokens.expires_in) || 900);
    this.access = { token: tokens.access_token, expiresAt: this.options.now!() + (lifetime - 30) * 1000 };
    this.refreshToken = tokens.refresh_token;
    if (tokens.user_id || tokens.device_id) {
      this.identity = { user_id: tokens.user_id ?? this.identity?.user_id, device_id: tokens.device_id ?? this.identity?.device_id };
    }
    await this.options.persist(this.refreshToken, this.identity);
  }

  async login(username: string, password: string, device: Device, deviceId?: string | null) {
    const tokens = await this.exchange("POST", "/v1/auth/login", { username, password, device, ...(deviceId ? { device_id: deviceId } : {}) });
    await this.adopt(tokens);
    return this.identity!;
  }

  async register(invitation: string, username: string, displayName: string, password: string, device: Device) {
    const tokens = await this.exchange("POST", "/v1/auth/register", { invitation, username, display_name: displayName, password, device });
    await this.adopt(tokens);
    return this.identity!;
  }

  /** Resume from a stored refresh token (application restart). */
  async restore(refreshToken: string, identity: Identity | null) {
    this.refreshToken = refreshToken;
    this.identity = identity;
    this.ended = false;
    this.access = null;
    await this.refresh();
  }

  refresh(): Promise<void> {
    if (!this.refreshing) {
      const token = this.refreshToken;
      this.refreshing = (async () => {
        if (!token) throw new RemoteError("signed_out", "Sign in first.");
        try {
          const tokens = await this.exchange("POST", "/v1/auth/refresh", { refresh_token: token });
          this.refreshCount++;
          await this.adopt(tokens);
        } catch (error) {
          if (error instanceof RemoteError && (error.extra.status === 401 || error.kind === "signed_out")) await this.end(error);
          throw error;
        }
      })().finally(() => { this.refreshing = null; });
    }
    return this.refreshing;
  }

  /** End the local session: forget tokens and stored material, abort requests, tell the owner why. */
  async end(error: RemoteError) {
    if (this.ended && this.refreshToken === null) return;
    this.ended = true;
    this.access = null;
    this.refreshToken = null;
    this.cancelAll();
    await this.options.persist(null, null);
    this.options.onSignedOut?.(error);
  }

  private async token() {
    if (this.ended || !this.refreshToken) throw new RemoteError("signed_out", "Sign in first.");
    if (!this.access || this.access.expiresAt <= this.options.now!()) await this.refresh();
    return this.access!.token;
  }

  /** Authenticated request. An access token the server no longer accepts is refreshed once, then retried once. */
  async request(method: string, path: string, body?: unknown, signal?: AbortSignal) {
    const first = await this.token();
    try {
      return await this.exchange(method, path, body, { token: first, signal });
    } catch (error) {
      if (!(error instanceof RemoteError) || error.extra.status !== 401) throw error;
      if (this.access?.token === first) this.access = null;  // only the first failing request forces a refresh
      const second = await this.token();
      return this.exchange(method, path, body, { token: second, signal });
    }
  }

  async logout() {
    const token = this.access?.token;
    try {
      if (token) await this.exchange("POST", "/v1/auth/logout", undefined, { token, timeoutMs: 5000 });
    } catch { /* the local session ends regardless */ }
    await this.end(new RemoteError("signed_out", "Signed out."));
  }
}
