/** Connection manager: the desktop's connected/standalone state, owned by the Electron main process.
 *
 * Persists only non-secret configuration (mode, server origin, the loopback opt-in, the device id the server
 * assigned, the last selected group and account per server user). Session material goes to the SessionVault.
 * Every change of identity (server, user, group, account, mode) bumps ``generation``; the renderer drops all data it
 * holds when it sees a new generation, and responses that started under an older generation are discarded. */

import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";
import { parseServerAddress } from "./address.ts";
import { diagnose, type Diagnosis, RemoteError } from "./diagnostics.ts";
import { remoteProvider, type Selection, sourceOf } from "./provider.ts";
import { type Device, type FetchLike, RemoteClient } from "./remote.ts";
import { SessionVault } from "./vault.ts";

export type Mode = "unset" | "standalone" | "connected";
export type Status = "idle" | "connecting" | "online" | "offline" | "signed_out";

type Config = {
  version: 1;
  mode: Mode;
  server: { origin: string; allowLoopbackHttp: boolean } | null;
  devices: Record<string, string>;
  /** Last group (and, when one was chosen, account) per server user. A group is remembered without an account. */
  selections: Record<string, { group: string; account?: string }>;
  deviceLabel?: string;
};

export type Deps = {
  configPath: string;
  vault: SessionVault;
  fetchFor(origin: string): FetchLike;
  local(method: string, path: string, body?: unknown): Promise<any>;
  tailscaleUp(): boolean;
  device(): Device;
  localArchive(): Promise<boolean>;
  now?: () => number;
  schedule?: (fn: () => unknown, ms: number) => unknown;
  unschedule?: (handle: unknown) => void;
  onChange?(state: PublicState): void;
  testPin?: boolean;
};

export type PublicState = ReturnType<ConnectionManager["state"]>;

const BACKOFF = [2000, 4000, 8000, 16000, 32000, 60000, 60000, 60000];
const NETWORK = new Set(["unreachable", "timeout", "dns", "tailscale_disconnected", "tls", "offline"]);
const ENDED = new Set(["signed_out", "session_expired", "session_revoked", "device_revoked", "password_changed", "account_suspended"]);

export class ConnectionManager {
  private deps: Deps;
  private config: Config;
  private client: RemoteClient | null = null;
  private status: Status = "idle";
  private user: Record<string, any> | null = null;
  private groups: Record<string, any>[] = [];
  private accounts: Record<string, any>[] = [];
  private claims: Record<string, any>[] = [];
  /** The group the user is working in: identity and authorization (role) come from here, never from an account. */
  private activeGroup: string | null = null;
  /** The League account whose analytics are viewed; null when the group tracks no account yet. */
  private selection: Selection | null = null;
  private lastRefresh: number | null = null;
  private lastError: Diagnosis | null = null;
  private notice: Diagnosis | null = null;
  private attempt = 0;
  private timer: unknown = null;
  private nextAttemptAt: number | null = null;
  private hasLocalArchive = false;
  private compat: { api: number; revision: number } | null = null;
  generation = 0;

  constructor(deps: Deps) {
    this.deps = { now: Date.now, schedule: (fn, ms) => setTimeout(fn, ms), unschedule: handle => clearTimeout(handle as any), ...deps };
    this.config = this.read();
  }

  // ---------------------------------------------------------------------------------------- persistence
  private read(): Config {
    const empty: Config = { version: 1, mode: "unset", server: null, devices: {}, selections: {} };
    try {
      if (!existsSync(this.deps.configPath)) return empty;
      const parsed = JSON.parse(readFileSync(this.deps.configPath, "utf8"));
      if (parsed?.version !== 1) return empty;
      const server = parsed.server && parseServerAddress(parsed.server.origin, { allowLoopbackHttp: !!parsed.server.allowLoopbackHttp });
      return { ...empty, ...parsed, server: server && server.ok ? { origin: server.origin, allowLoopbackHttp: !!parsed.server.allowLoopbackHttp } : null,
        mode: ["unset", "standalone", "connected"].includes(parsed.mode) ? parsed.mode : "unset" };
    } catch { return empty; }
  }

  private write() {
    mkdirSync(dirname(this.deps.configPath), { recursive: true });
    const temporary = this.deps.configPath + ".tmp";
    writeFileSync(temporary, JSON.stringify(this.config, null, 2), { mode: 0o600 });
    renameSync(temporary, this.deps.configPath);
  }

  // ---------------------------------------------------------------------------------------- state
  get mode() { return this.config.mode; }
  get connected() { return this.config.mode === "connected"; }

  state() {
    const server = this.config.server ? parseServerAddress(this.config.server.origin, { allowLoopbackHttp: this.config.server.allowLoopbackHttp }) : null;
    const group = this.groups.find(g => g.id === this.activeGroup);
    return {
      mode: this.config.mode, status: this.status, generation: this.generation,
      server: server && server.ok ? { origin: server.origin, insecureLoopback: server.insecure, tailnet: server.tailnet, compat: this.compat } : null,
      user: this.user ? { id: this.user.id, username: this.user.username, display_name: this.user.display_name,
        password_change_required: !!this.user.password_change_required, device_id: this.user.device_id } : null,
      groups: this.groups.map(g => ({ id: g.id, name: g.name, role: g.role })),
      group: group ? { id: group.id, name: group.name, role: group.role } : null,
      role: group?.role ?? null,
      accounts: this.accounts.map(a => ({ id: a.id, riot_id: a.riot_id, region: a.region, platform: a.platform, ownership: a.ownership, status: a.status })),
      claims: this.claims.filter(c => c.status !== "ended").map(c => ({ id: c.id, account: c.account, riot_id: c.riot_id, group: c.group, status: c.status, main: c.main })),
      selection: this.selection, lastRefresh: this.lastRefresh, lastError: this.lastError, notice: this.notice,
      reconnect: this.nextAttemptAt ? { attempt: this.attempt, at: this.nextAttemptAt, of: BACKOFF.length } : null,
      persistentSession: this.deps.vault.persistent, localArchive: this.hasLocalArchive, testPin: !!this.deps.testPin,
      deviceLabel: this.config.deviceLabel ?? this.deps.device().label,
    };
  }

  private changed(identity = false) {
    if (identity) this.generation++;
    this.deps.onChange?.(this.state());
  }

  private stopReconnect() {
    if (this.timer) this.deps.unschedule!(this.timer);
    this.timer = null;
    this.nextAttemptAt = null;
    this.attempt = 0;
  }

  // ---------------------------------------------------------------------------------------- lifecycle
  async init() {
    this.hasLocalArchive = await this.deps.localArchive().catch(() => false);
    if (this.config.mode === "connected" && this.config.server) await this.resume();
    else this.changed();
  }

  private newClient(origin: string) {
    this.client?.cancelAll();
    const parsed = parseServerAddress(origin, { allowLoopbackHttp: this.config.server?.allowLoopbackHttp });
    const client: RemoteClient = new RemoteClient({
      origin, fetch: this.deps.fetchFor(origin), tailnet: parsed.ok && parsed.tailnet, tailscaleUp: this.deps.tailscaleUp,
      persist: (refreshToken, identity) => {
        if (refreshToken === null) { this.deps.vault.clear(origin); return; }
        this.deps.vault.save(origin, { refreshToken, userId: identity?.user_id ?? null, deviceId: identity?.device_id ?? null });
        if (identity?.device_id) { this.config.devices[origin] = identity.device_id; this.write(); }
      },
      onSignedOut: error => { if (this.client === client) this.signedOut(error); },
    });
    this.client = client;
    return client;
  }

  private signedOut(error: RemoteError) {
    const kind = error.kind;
    if (kind === "device_revoked" && this.config.server) { delete this.config.devices[this.config.server.origin]; this.write(); }
    this.user = null; this.groups = []; this.accounts = []; this.claims = []; this.activeGroup = null; this.selection = null;
    this.status = "signed_out";
    this.notice = kind === "signed_out" && error.message === "Signed out." ? null : diagnose(error);
    this.stopReconnect();
    this.changed(true);
  }

  /** Application start or reconnection: restore the stored session, if any. */
  private async resume() {
    const origin = this.config.server!.origin;
    const client = this.client?.origin === origin ? this.client : this.newClient(origin);
    this.status = "connecting";
    this.changed();
    try {
      this.compat = await client.compat();
      if (!client.signedIn) {
        const stored = this.deps.vault.load(origin);
        if (!stored) { this.status = "signed_out"; this.lastError = null; this.changed(true); return; }
        await client.restore(stored.refreshToken, stored.userId && stored.deviceId ? { user_id: stored.userId, device_id: stored.deviceId } : null);
      }
      await this.loadIdentity();
      this.online();
    } catch (error) {
      this.failed(error);
    }
  }

  private online() {
    this.status = "online";
    this.lastError = null;
    this.lastRefresh = this.deps.now!();
    this.stopReconnect();
    this.changed();
  }

  private failed(error: unknown) {
    const remote = error instanceof RemoteError ? error : new RemoteError("server", String((error as any)?.message ?? error));
    if (ENDED.has(remote.kind)) return;  // signedOut() already handled it
    if (remote.kind === "cancelled" || remote.kind === "context_changed") return;
    this.lastError = diagnose(remote);
    if (NETWORK.has(remote.kind)) {
      this.status = "offline";
      this.scheduleReconnect();
    } else if (this.status === "connecting") {
      this.status = this.client?.signedIn ? "offline" : "signed_out";
    }
    this.changed();
  }

  private scheduleReconnect() {
    if (this.timer || this.attempt >= BACKOFF.length) { if (this.attempt >= BACKOFF.length) this.nextAttemptAt = null; return; }
    const delay = BACKOFF[this.attempt++];
    this.nextAttemptAt = this.deps.now!() + delay;
    this.timer = this.deps.schedule!(() => { this.timer = null; this.nextAttemptAt = null; return this.resume(); }, delay);
  }

  /** Manual "Reconnect": restart the bounded backoff from the beginning. */
  async reconnect() {
    if (!this.connected || !this.config.server) return this.state();
    this.stopReconnect();
    await this.resume();
    return this.state();
  }

  private async loadIdentity() {
    const client = this.client!;
    const me = await client.request("GET", "/v1/me");
    this.user = me;
    if (me.password_change_required) { this.groups = []; this.accounts = []; this.activeGroup = null; this.selection = null; return; }
    const groups = (await client.request("GET", "/v1/groups")).groups ?? [];
    this.claims = (await client.request("GET", "/v1/me/accounts")).accounts ?? [];
    const before = this.identityKey();
    const removed = this.activeGroup && !groups.some((g: any) => g.id === this.activeGroup);
    this.groups = groups;
    const key = `${client.origin}|${me.id}`;
    const saved = this.config.selections[key];
    // The group is chosen first and on its own: a group that tracks no League account is still the user's group,
    // with the user's role in it (an administrator must be able to add the first tracked account).
    const group = groups.find((g: any) => g.id === (this.activeGroup ?? saved?.group)) ?? groups[0];
    if (removed) this.notice = diagnose(new RemoteError("membership_removed", ""));
    if (!group) { this.accounts = []; this.activeGroup = null; this.selection = null; if (before !== this.identityKey()) this.generation++; return; }
    this.activeGroup = group.id;
    this.accounts = (await client.request("GET", `/v1/groups/${encodeURIComponent(group.id)}/accounts`)).accounts ?? [];
    const tracked = this.accounts.filter(a => a.status === "tracked");
    const mains = new Set(this.claims.filter(c => c.main && c.group === group.id).map(c => c.account));
    const wanted = this.selection?.group === group.id ? this.selection!.account : saved?.group === group.id ? saved.account : undefined;
    const account = tracked.find(a => a.id === wanted) ?? tracked.find(a => mains.has(a.id)) ?? tracked[0];
    this.selection = account ? { group: group.id, account: account.id, riotId: account.riot_id, region: account.region } : null;
    this.remember(key);
    if (this.identityKey() !== before) this.generation++;
  }

  private identityKey() {
    return `${this.activeGroup ?? ""}/${this.selection?.account ?? ""}`;
  }

  private remember(key: string) {
    if (!this.activeGroup) return;
    const next = this.selection ? { group: this.activeGroup, account: this.selection.account } : { group: this.activeGroup };
    const current = this.config.selections[key];
    if (current?.group === next.group && current?.account === (next as any).account) return;
    this.config.selections[key] = next;
    this.write();
  }

  // ---------------------------------------------------------------------------------------- user actions
  async testServer(address: string, allowLoopbackHttp: boolean) {
    const parsed = parseServerAddress(address, { allowLoopbackHttp });
    if (!parsed.ok) return { ok: false, diagnosis: { ...diagnose(new RemoteError(parsed.code, parsed.message)), detail: parsed.message } };
    const probe = new RemoteClient({ origin: parsed.origin, fetch: this.deps.fetchFor(parsed.origin), tailnet: parsed.tailnet,
      tailscaleUp: this.deps.tailscaleUp, persist: () => undefined });
    const started = this.deps.now!();
    try {
      const compat = await probe.compat();
      return { ok: true, origin: parsed.origin, insecure: parsed.insecure, tailnet: parsed.tailnet, compat, ms: this.deps.now!() - started };
    } catch (error) {
      const remote = error as RemoteError;
      return { ok: false, origin: parsed.origin, diagnosis: { ...diagnose(remote), detail: remote.message || diagnose(remote).detail } };
    }
  }

  /** Save (or change) the server. Changing it ends the old session and clears everything tied to it. */
  async setServer(address: string, allowLoopbackHttp: boolean) {
    const tested = await this.testServer(address, allowLoopbackHttp);
    if (!tested.ok) return tested;
    const origin = tested.origin!;
    const previous = this.config.server?.origin;
    if (previous && previous !== origin) {
      if (this.client?.signedIn) await this.client.logout().catch(() => undefined);
      this.deps.vault.clear(previous);
      delete this.config.devices[previous];
      for (const key of Object.keys(this.config.selections)) if (key.startsWith(previous + "|")) delete this.config.selections[key];
      this.client = null;
    }
    this.config.server = { origin, allowLoopbackHttp: !!tested.insecure && allowLoopbackHttp };
    this.config.mode = "connected";
    this.write();
    this.user = null; this.groups = []; this.accounts = []; this.claims = []; this.activeGroup = null; this.selection = null; this.notice = null;
    this.compat = tested.compat ?? null;
    if (!this.client || this.client.origin !== origin) this.newClient(origin);
    if (!this.client!.signedIn) {
      const stored = this.deps.vault.load(origin);
      if (stored) { await this.resume(); return { ...tested, state: this.state() }; }
      this.status = "signed_out";
    }
    this.changed(true);
    return { ...tested, state: this.state() };
  }

  private requireClient() {
    if (!this.config.server) throw new RemoteError("invalid_address", "Set up the server address first.");
    return this.client?.origin === this.config.server.origin ? this.client : this.newClient(this.config.server.origin);
  }

  async login(username: string, password: string) {
    const client = this.requireClient();
    this.notice = null;
    try {
      await client.login(username, password, this.deps.device(), this.config.devices[client.origin] ?? null);
    } catch (error) {
      if (error instanceof RemoteError && error.kind === "conflict") throw error;
      throw error;
    }
    this.config.mode = "connected"; this.write();
    await this.afterSignIn();
    return this.state();
  }

  async register(invitation: string, username: string, displayName: string, password: string) {
    const client = this.requireClient();
    this.notice = null;
    await client.register(invitation, username, displayName, password, this.deps.device());
    this.config.mode = "connected"; this.write();
    await this.afterSignIn();
    return this.state();
  }

  private async afterSignIn() {
    try { await this.loadIdentity(); this.online(); } catch (error) { this.failed(error); }
    this.changed(true);
  }

  /** Change the password. The server ends every session of the user (this one too), so sign in again with the new
   * password right away; the passwords pass through this process only and are never stored. */
  async changePassword(current: string, next: string) {
    const client = this.requireClient();
    const username = this.user?.username;
    if (!client.signedIn || !username) throw new RemoteError("signed_out", "Sign in first.");
    await client.request("POST", "/v1/me/password", { current_password: current, new_password: next });
    await client.end(new RemoteError("signed_out", "Signed out."));
    return this.login(username, next);
  }

  async logout() {
    if (this.client) await this.client.logout();
    else if (this.config.server) this.deps.vault.clear(this.config.server.origin);
    this.user = null; this.groups = []; this.accounts = []; this.claims = []; this.activeGroup = null; this.selection = null;
    this.status = this.config.server ? "signed_out" : "idle";
    this.notice = null;
    this.stopReconnect();
    this.changed(true);
    return this.state();
  }

  async useStandalone() {
    this.client?.cancelAll();
    this.stopReconnect();
    this.config.mode = "standalone";
    this.write();
    this.status = "idle";
    this.changed(true);
    return this.state();
  }

  async useConnected() {
    if (!this.config.server) throw new RemoteError("invalid_address", "Set up the server address first.");
    this.config.mode = "connected";
    this.write();
    await this.resume();
    this.changed(true);
    return this.state();
  }

  async select(group: string, account?: string) {
    if (!this.connected || !this.client?.signedIn) throw new RemoteError("signed_out", "Sign in first.");
    if (!this.groups.some(g => g.id === group)) throw new RemoteError("not_found", "Unknown group.");
    this.client.cancelAll();
    if (this.activeGroup !== group) {
      this.accounts = (await this.client.request("GET", `/v1/groups/${encodeURIComponent(group)}/accounts`)).accounts ?? [];
    }
    this.activeGroup = group;
    const target = this.accounts.find(a => a.id === account && a.status === "tracked") ?? this.accounts.find(a => a.status === "tracked");
    this.selection = target ? { group, account: target.id, riotId: target.riot_id, region: target.region } : null;
    if (this.user) this.remember(`${this.client.origin}|${this.user.id}`);
    this.changed(true);
    return this.state();
  }

  /** Re-read identity, groups and accounts (after admin changes or on a timer). */
  async refreshIdentity() {
    if (!this.connected || !this.client?.signedIn) return this.state();
    const before = this.generation;
    try { await this.loadIdentity(); this.online(); } catch (error) { this.failed(error); }
    this.changed(this.generation !== before);
    return this.state();
  }

  // ---------------------------------------------------------------------------------------- requests
  /** Account and administration calls from the renderer (narrow allowlist enforced by the caller). */
  async api(method: string, path: string, body?: unknown) {
    const client = this.requireClient();
    try {
      const result = await client.request(method, path, body);
      this.lastRefresh = this.deps.now!();
      if (this.status !== "online") this.online();
      return result;
    } catch (error) {
      this.failed(error);
      throw error;
    }
  }

  /** A renderer data request: private data locally, analytics from the active provider. */
  async data(method: string, path: string, body?: unknown) {
    const source = sourceOf({ method, path }, this.connected);
    if (source !== "server") return { data: await this.deps.local(method, path, body), source };
    const generation = this.generation;
    const client = this.requireClient();
    // Offline first: a saved session that could not be resumed because the server is unreachable is not "signed out".
    if (this.status === "offline") throw new RemoteError("offline", this.lastError?.detail ?? "The server cannot be reached right now.");
    if (!client.signedIn) throw new RemoteError("signed_out", "Sign in to the server, or switch to standalone mode.");
    try {
      const data = await remoteProvider({ method, path, body }, {
        selection: this.selection, local: this.deps.local,
        remote: (verb, target, payload) => client.request(verb, target, payload),
      });
      if (generation !== this.generation) throw new RemoteError("context_changed", "The account or server changed while loading.");
      this.lastRefresh = this.deps.now!();
      if (this.status !== "online") this.online();
      return { data, source, at: this.lastRefresh };
    } catch (error) {
      if (generation !== this.generation) throw new RemoteError("context_changed", "The account or server changed while loading.");
      if (error instanceof RemoteError && (error.kind === "not_found" || error.kind === "forbidden") && this.selection) {
        await this.refreshIdentity().catch(() => undefined);  // removed membership or untracked account: re-check
        if (generation !== this.generation) throw new RemoteError("membership_removed", diagnose(new RemoteError("membership_removed", "")).detail);
      }
      this.failed(error);
      throw error;
    }
  }
}
