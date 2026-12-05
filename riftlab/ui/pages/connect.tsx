/** Connected-mode screens: server setup and sign-in, the account page, group administration and the server-side
 * data status. Everything here talks to the main process; tokens and passwords never stay in the renderer (password
 * fields are cleared as soon as they are submitted). Server authorization is authoritative: these screens only show
 * what the server returns for the signed-in user and hide nothing the server would refuse anyway. */

import React, { useEffect, useState } from "react";
import {
  type Connection, DataTable, Empty, Failure, Loading, Panel, Row, ago, cls, connectionAction, dateTime, remote, useConnection, useData, useToast,
} from "../core";
import { useCrumbs } from "../router";

export type Diagnosis = { kind: string; title: string; detail: string; hint?: string };
export const when = (iso?: string | null) => iso ? dateTime(Date.parse(iso)) : "—";
export const errorOf = (error: any): Diagnosis => ({ kind: error?.kind ?? "error", title: TITLES[error?.kind] ?? "Request failed", detail: error?.message ?? String(error) });
const TITLES: Record<string, string> = {
  invalid_credentials: "Sign-in failed", rate_limited: "Too many attempts", invalid_request: "Check the form", conflict: "Already exists",
  forbidden: "No permission", not_found: "Not found", unreachable: "Server unreachable", timeout: "Connection timed out", tls: "Invalid certificate",
  tailscale_disconnected: "Tailscale disconnected", dns: "Server name not found", incompatible: "Incompatible server", not_riftlab: "Not a Draftweaver server",
  https_required: "HTTPS required", invalid_address: "Invalid server address", loopback_opt_in: "Unencrypted loopback is off",
  password_change_required: "Password change required", session_revoked: "Session ended", device_revoked: "Device revoked",
};

export function Diagnostic({ diagnosis, testid = "diagnosis" }: { diagnosis: Diagnosis | null; testid?: string }) {
  if (!diagnosis) return null;
  return <div className="failure state-error diagnosis" role="alert" data-testid={testid} data-kind={diagnosis.kind}>
    <strong>{diagnosis.title}</strong><p>{diagnosis.detail}</p>{diagnosis.hint && <p className="fine">{diagnosis.hint}</p>}</div>;
}

/** Run an async action with busy and error state; errors are shown, never thrown into React. */
export function useAction() {
  const [busy, setBusy] = useState(false), [error, setError] = useState<Diagnosis | null>(null);
  const run = async <T,>(work: () => Promise<T>): Promise<T | undefined> => {
    setBusy(true); setError(null);
    try { return await work(); } catch (e) { setError(errorOf(e)); return undefined; } finally { setBusy(false); }
  };
  return { busy, error, setError, run };
}

/* ======================================================================================== setup and sign-in */

export function ConnectPage() {
  const c = useConnection();
  useCrumbs([{ label: "Connection" }], []);
  if (!c) return <Loading label="Reading connection settings…" />;
  return <div className="page connect-page" data-testid="connect-page">
    {c.mode === "unset" && <div className="setup-intro" data-testid="first-launch">
      <h1>Welcome to Draftweaver</h1>
      <p>Use Draftweaver on its own with the match archive on this PC, or connect to your group's Draftweaver server to see the
        analytics it keeps for your group. You can switch at any time; private data (notes, bookmarks, training, overlay
        and League client settings) always stays on this PC.</p>
    </div>}
    <div className="grid2">
      <ServerPanel connection={c} />
      {c.mode === "connected" && c.server ? <SessionPanel connection={c} /> : <ModePanel connection={c} />}
    </div>
    {c.mode === "connected" && c.server && <ModePanel connection={c} />}
  </div>;
}

function ModePanel({ connection: c }: { connection: Connection }) {
  const { busy, error, run } = useAction();
  return <Panel title="Mode">
    <p className="fine">Current: <strong data-testid="mode">{c.mode === "connected" ? "Connected to a server" : c.mode === "standalone" ? "Standalone (local archive)" : "Not chosen yet"}</strong></p>
    <p className="fine">Standalone mode reads the SQLite archive on this PC and uses no server.
      {c.localArchive ? "" : " No local archive was found yet; you can still choose standalone and import one later."}</p>
    <div className="row-actions">
      <button className={c.mode === "standalone" ? "ghost" : ""} disabled={busy || c.mode === "standalone"} data-testid="use-standalone"
        onClick={() => run(() => connectionAction("standalone"))}>Use standalone mode</button>
      {c.server && c.mode !== "connected" && <button className="ghost" disabled={busy} data-testid="use-connected"
        onClick={() => run(() => connectionAction("connected"))}>Connect to {c.server.origin}</button>}
    </div>
    <Diagnostic diagnosis={error} />
  </Panel>;
}

function ServerPanel({ connection: c }: { connection: Connection }) {
  const [address, setAddress] = useState(c.server?.origin ?? "");
  const [loopback, setLoopback] = useState(!!c.server?.insecureLoopback);
  const [result, setResult] = useState<Row | null>(null);
  const [confirm, setConfirm] = useState(false);
  const { busy, error, run } = useAction();
  useEffect(() => { if (c.server?.origin) setAddress(c.server.origin); }, [c.server?.origin]);
  const changing = !!c.server && !!c.user && address.trim() !== "" && !address.trim().startsWith(c.server.origin) ;
  const test = () => run(async () => setResult(await connectionAction("test", { address, allowLoopbackHttp: loopback })));
  const save = () => run(async () => {
    const outcome = await connectionAction("server", { address, allowLoopbackHttp: loopback });
    setResult(outcome); setConfirm(false);
  });
  return <Panel title="Server" info="The address your group administrator gave you. Draftweaver never installs or configures Tailscale.">
    <form className="stack" onSubmit={e => { e.preventDefault(); changing && !confirm ? setConfirm(true) : save(); }}>
      <label className="field block"><span>Server address</span>
        <input data-testid="server-address" value={address} onChange={e => { setAddress(e.target.value); setResult(null); }}
          placeholder="https://draftweaver.your-tailnet.ts.net" spellCheck={false} autoComplete="off" /></label>
      <label className="check"><input type="checkbox" data-testid="allow-loopback" checked={loopback} onChange={e => setLoopback(e.target.checked)} />
        Allow unencrypted HTTP to this PC only (127.0.0.1 — SSH tunnel or local development)</label>
      <p className="fine">Remote servers must use HTTPS with a valid certificate. Draftweaver never turns certificate checks off.</p>
      <div className="row-actions">
        <button type="button" className="ghost" disabled={busy || !address.trim()} onClick={test} data-testid="test-server">Test connection</button>
        <button type="submit" disabled={busy || !address.trim()} data-testid="save-server">{c.server ? (changing ? "Change server" : "Save and reconnect") : "Save and continue"}</button>
        {busy && <span className="spinner" />}
      </div>
      {confirm && <div className="conn-banner warn" data-testid="confirm-server-change">
        Changing the server signs you out of {c.server!.origin} and removes its saved session and selections from this PC.
        Private local data is not affected. <button type="submit" className="small" data-testid="confirm-change">Change server</button>
        <button type="button" className="ghost small" onClick={() => setConfirm(false)}>Cancel</button></div>}
    </form>
    {result?.ok && <div className="test-result ok" data-testid="test-result" data-ok="true">
      <strong>Draftweaver server found</strong> at {result.origin} — API {result.compat?.api}.{result.compat?.revision}, answered in {result.ms} ms.
      {result.insecure && <span className="badge gold">Unencrypted loopback</span>}{result.tailnet && <span className="badge soft">Tailscale address</span>}</div>}
    {result && !result.ok && <Diagnostic diagnosis={result.diagnosis} testid="test-result" />}
    <Diagnostic diagnosis={error} />
    {c.server && c.mode === "connected" && <p className="fine">Saved server: <span data-testid="saved-server">{c.server.origin}</span>
      {c.server.insecureLoopback && " (loopback over plain HTTP)"}{c.testPin && " · test certificate pin active (test mode)"}</p>}
  </Panel>;
}

function SessionPanel({ connection: c }: { connection: Connection }) {
  const [tab, setTab] = useState<"login" | "invite">("login");
  const { busy, error, run } = useAction();
  if (c.user) {
    return <Panel title="Session">
      <dl className="facts" data-testid="session-info">
        <dt>Signed in as</dt><dd><strong>{c.user.display_name}</strong> (@{c.user.username})</dd>
        <dt>Status</dt><dd data-testid="session-status">{c.status}</dd>
        <dt>Group</dt><dd>{c.group?.name ?? "No group"}{c.role && <span className="badge soft">{c.role}</span>}</dd>
        <dt>Viewing</dt><dd>{c.selection?.riotId ?? "No tracked account"}</dd>
        <dt>Last refresh</dt><dd>{c.lastRefresh ? ago(c.lastRefresh) : "—"}</dd>
        <dt>Session storage</dt><dd>{c.persistentSession ? "Encrypted with Windows (DPAPI) — stays signed in after restart" : "This run only (Windows encryption unavailable)"}</dd>
      </dl>
      {c.lastError && c.status !== "online" && <Diagnostic diagnosis={c.lastError} testid="connection-error" />}
      <div className="row-actions">
        <button className="ghost" disabled={busy} onClick={() => run(() => connectionAction("reconnect"))} data-testid="reconnect">Reconnect</button>
        <button className="ghost" disabled={busy} onClick={() => run(() => connectionAction("refresh"))}>Refresh account</button>
        <button disabled={busy} onClick={() => run(() => connectionAction("logout"))} data-testid="logout">Sign out</button>
      </div>
      <Diagnostic diagnosis={error} />
    </Panel>;
  }
  return <Panel title="Sign in" actions={<div className="segmented" role="tablist">
    <button role="tab" className={tab === "login" ? "on" : ""} aria-selected={tab === "login"} onClick={() => setTab("login")} data-testid="tab-login">Sign in</button>
    <button role="tab" className={tab === "invite" ? "on" : ""} aria-selected={tab === "invite"} onClick={() => setTab("invite")} data-testid="tab-invite">I have an invitation</button></div>}>
    {c.notice && <Diagnostic diagnosis={c.notice} testid="session-notice" />}
    {c.status === "connecting" && <Loading label="Connecting…" rows={1} />}
    {c.status === "offline" && c.lastError && <Diagnostic diagnosis={c.lastError} testid="connection-error" />}
    {tab === "login" ? <LoginForm busy={busy} run={run} /> : <InviteForm busy={busy} run={run} />}
    <Diagnostic diagnosis={error} testid="sign-in-error" />
  </Panel>;
}

type Run = <T>(work: () => Promise<T>) => Promise<T | undefined>;

function LoginForm({ busy, run }: { busy: boolean; run: Run }) {
  const [username, setUsername] = useState(""), [password, setPassword] = useState("");
  const submit = () => { const secret = password; setPassword(""); return run(() => connectionAction("login", { username, password: secret })); };
  return <form className="stack" onSubmit={e => { e.preventDefault(); submit(); }} data-testid="login-form">
    <label className="field block"><span>User name</span><input data-testid="login-username" value={username} onChange={e => setUsername(e.target.value)} autoComplete="username" /></label>
    <label className="field block"><span>Password</span><input data-testid="login-password" type="password" value={password} onChange={e => setPassword(e.target.value)} autoComplete="current-password" /></label>
    <div className="row-actions"><button type="submit" disabled={busy || !username || !password} data-testid="login-submit">Sign in</button>{busy && <span className="spinner" />}</div>
    <p className="fine">Your password is sent only to this server and is never stored on this PC.</p>
  </form>;
}

function InviteForm({ busy, run }: { busy: boolean; run: Run }) {
  const [invitation, setInvitation] = useState(""), [username, setUsername] = useState(""), [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState(""), [repeat, setRepeat] = useState("");
  const mismatch = repeat !== "" && password !== repeat;
  const submit = () => {
    const secret = password, code = invitation.trim();
    setPassword(""); setRepeat(""); setInvitation("");  // neither the password nor the invitation is kept after redemption
    return run(() => connectionAction("register", { invitation: code, username, displayName, password: secret }));
  };
  return <form className="stack" onSubmit={e => { e.preventDefault(); submit(); }} data-testid="invite-form">
    <label className="field block"><span>Invitation code</span><input data-testid="register-invitation" value={invitation} onChange={e => setInvitation(e.target.value)} autoComplete="off" spellCheck={false} /></label>
    <label className="field block"><span>User name</span><input data-testid="register-username" value={username} onChange={e => setUsername(e.target.value)} autoComplete="username" /></label>
    <label className="field block"><span>Display name</span><input data-testid="register-display" value={displayName} onChange={e => setDisplayName(e.target.value)} /></label>
    <label className="field block"><span>Password</span><input data-testid="register-password" type="password" value={password} onChange={e => setPassword(e.target.value)} autoComplete="new-password" /></label>
    <label className="field block"><span>Repeat password</span><input data-testid="register-repeat" type="password" value={repeat} onChange={e => setRepeat(e.target.value)} autoComplete="new-password" /></label>
    {mismatch && <p className="fine warn-text">The passwords differ.</p>}
    <div className="row-actions"><button type="submit" disabled={busy || !invitation || !username || !displayName || !password || mismatch} data-testid="register-submit">Create account</button>{busy && <span className="spinner" />}</div>
    <p className="fine">Registration is by invitation only. The invitation code is used once and is not kept on this PC.</p>
  </form>;
}

/* ======================================================================================== account */

/** Load a server resource through the account/admin allowlist; distinct loading, error and empty states. */
export function useRemote<T = Row>(path: string | null, deps: unknown[] = []) {
  const [state, setState] = useState<{ data?: T; error?: Diagnosis; busy: boolean }>({ busy: !!path });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!path) { setState({ busy: false }); return; }
    let live = true;
    setState(s => ({ ...s, busy: true }));
    remote("GET", path).then(data => live && setState({ data, busy: false }), error => live && setState({ error: errorOf(error), busy: false }));
    return () => { live = false; };
  }, [path, tick, ...deps]);
  return { ...state, reload: () => setTick(t => t + 1) };
}

export function RemoteBlock<T>({ state, children, label }: { state: { data?: T; error?: Diagnosis; busy: boolean; reload(): void }; children(data: T): React.ReactNode; label?: string }) {
  if (state.error) return <Failure error={state.error.detail} kind={state.error.kind} retry={state.reload} />;
  if (state.data === undefined) return <Loading label={label} rows={2} />;
  return <>{children(state.data)}</>;
}

function NotConnected({ what }: { what: string }) {
  return <div className="page"><Empty title={`${what} needs a server connection`}>
    These settings live on your group's Draftweaver server. Local preferences are under Settings.
    <br /><a href="#/connect">Set up or sign in to a server</a></Empty></div>;
}

export const ownership = (status?: string | null, verification?: string | null) =>
  verification === "admin_approved" || status === "verified" ? "Admin-approved (not Riot-verified)" : status === "claimed" ? "Claimed (awaiting admin approval)" : status ?? "—";

export function AccountPage() {
  const c = useConnection();
  const toast = useToast();
  useCrumbs([{ label: "Account" }], []);
  const live = c?.mode === "connected" && !!c.user;
  const local = useData<Row>("/settings?scope=local");
  if (!c) return <Loading />;
  if (!live) return <div className="page"><IdentityPanel connection={c} local={local.data} /><NotConnected what="Account management" /></div>;
  return <div className="page account-page" data-testid="account-page">
    {c.user!.password_change_required && <div className="conn-banner warn" data-testid="password-required">Your administrator requires a new password before you can see group data.</div>}
    <div className="grid2">
      <ProfilePanel connection={c} toast={toast} />
      <IdentityPanel connection={c} local={local.data} />
    </div>
    <PasswordPanel toast={toast} />
    {!c.user!.password_change_required && <ClaimsPanel connection={c} toast={toast} />}
    <DevicesPanel toast={toast} />
  </div>;
}

/** The four identities, side by side, so nobody mistakes one for another. */
function IdentityPanel({ connection: c, local }: { connection: Connection; local?: Row }) {
  const live = useData<Row>("/live/state");
  const player = live.data?.session?.player ?? live.data?.session?.riot_id ?? null;
  return <Panel title="Who is who" info="Draftweaver keeps these identities separate. Switching the viewed account never changes which League client the overlay and live collection use.">
    <dl className="facts" data-testid="identities">
      <dt>Draftweaver user</dt><dd data-testid="identity-user">{c.user ? `${c.user.display_name} (@${c.user.username})` : "Not signed in (standalone)"}</dd>
      <dt>Viewed analytics account</dt><dd data-testid="identity-viewed">{c.mode === "connected" ? c.selection?.riotId ?? "None selected" : local?.riot_id ?? "Local archive account"}
        <span className="badge soft">{c.mode === "connected" ? "server data" : "local archive"}</span></dd>
      <dt>Your claimed accounts</dt><dd>{c.claims.length ? c.claims.map(cl => <span key={cl.id} className="tag" title={ownership(cl.status, cl.status === "verified" ? "admin_approved" : null)}>
        {cl.riot_id}{cl.main ? " · main" : ""}</span>) : "—"}</dd>
      <dt>League client on this PC</dt><dd data-testid="identity-local">{player ? String(player) : local?.riot_id ? `${local.riot_id} (local archive owner)` : local === undefined || live.busy ? "Checking…" : "Not detected"}
        <span className="badge soft">local only</span></dd>
    </dl>
    <p className="fine">Live collection, the overlay and League client credentials stay on this PC. Nothing from the League
      client is sent to the server, and live telemetry is never uploaded.</p>
  </Panel>;
}

function ProfilePanel({ connection: c, toast }: { connection: Connection; toast(m: string): void }) {
  const [name, setName] = useState(c.user!.display_name);
  const { busy, error, run } = useAction();
  return <Panel title="Profile">
    <form className="stack" onSubmit={e => { e.preventDefault(); run(async () => { await remote("PATCH", "/v1/me", { display_name: name }); await connectionAction("refresh"); toast("Display name updated."); }); }}>
      <label className="field block"><span>Display name</span><input data-testid="display-name" value={name} onChange={e => setName(e.target.value)} maxLength={48} /></label>
      <p className="fine">User name: @{c.user!.username} · Group role: {c.role ?? "—"}</p>
      <div className="row-actions"><button type="submit" disabled={busy || !name.trim() || name === c.user!.display_name} data-testid="save-display-name">Save</button></div>
    </form>
    <Diagnostic diagnosis={error} />
  </Panel>;
}

function PasswordPanel({ toast }: { toast(m: string): void }) {
  const [current, setCurrent] = useState(""), [next, setNext] = useState(""), [repeat, setRepeat] = useState("");
  const { busy, error, run } = useAction();
  const submit = () => {
    const a = current, b = next;
    setCurrent(""); setNext(""); setRepeat("");
    return run(async () => { await connectionAction("password", { current: a, next: b }); toast("Password changed. Other devices were signed out."); });
  };
  return <Panel title="Password" info="Changing the password signs out every device. This PC signs in again with the new password.">
    <form className="inline-form" onSubmit={e => { e.preventDefault(); submit(); }} data-testid="password-form">
      <input type="password" placeholder="Current password" value={current} onChange={e => setCurrent(e.target.value)} autoComplete="current-password" data-testid="password-current" />
      <input type="password" placeholder="New password" value={next} onChange={e => setNext(e.target.value)} autoComplete="new-password" data-testid="password-new" />
      <input type="password" placeholder="Repeat new password" value={repeat} onChange={e => setRepeat(e.target.value)} autoComplete="new-password" data-testid="password-repeat" />
      <button type="submit" disabled={busy || !current || !next || next !== repeat} data-testid="password-submit">Change password</button>
    </form>
    <Diagnostic diagnosis={error} />
  </Panel>;
}

function ClaimsPanel({ connection: c, toast }: { connection: Connection; toast(m: string): void }) {
  const mine = useRemote<Row>("/v1/me/accounts", [c.generation]);
  const { busy, error, run } = useAction();
  const [pick, setPick] = useState("");
  const tracked = c.accounts.filter(a => a.status === "tracked");
  const [riotId, setRiotId] = useState(""), [platform, setPlatform] = useState("na1");
  const act = (work: () => Promise<unknown>, message: string) => run(async () => { await work(); await connectionAction("refresh"); mine.reload(); toast(message); });
  const link = () => act(async () => {
    const result = await remote("POST", "/v1/me/accounts/link", { group: c.group?.id, riot_id: riotId.trim(), region: REGION_OF[platform], platform });
    setRiotId("");
    return result;
  }, "League account linked. A group administrator approves ownership.");
  return <Panel title="My League accounts" info="Linking or claiming says an account is yours. A group administrator may approve it; that approval is not a Riot verification.">
    {c.group && <form className="inline-form" data-testid="link-form" onSubmit={e => { e.preventDefault(); link(); }}>
      <input placeholder="Your Riot ID (Name#TAG)" value={riotId} onChange={e => setRiotId(e.target.value)} maxLength={40} data-testid="link-riot-id" />
      <select aria-label="Server" value={platform} onChange={e => setPlatform(e.target.value)} data-testid="link-platform">{PLATFORMS.map(p => <option key={p} value={p}>{p.toUpperCase()}</option>)}</select>
      <button type="submit" disabled={busy || !/^[^#]{3,}#[^#]{2,}$/.test(riotId.trim())} data-testid="link-submit">Link my account</button></form>}
    <p className="fine">Link your own League account by Riot ID. If your group does not track it yet, the server looks it up the next
      time the operator resolves requests; your matches appear once it is tracked.</p>
    <RemoteBlock state={mine} label="Loading your accounts…">{data => {
      const rows = (data.accounts ?? []).filter((r: Row) => r.status !== "ended");
      return rows.length ? <DataTable dense rows={rows} columns={[
        { key: "riot_id", label: "Account", render: r => <>{r.riot_id}{r.main && <span className="badge gold">Main</span>}</>, sort: r => r.riot_id },
        { key: "group", label: "Group", render: r => c.groups.find(g => g.id === r.group)?.name ?? r.group },
        { key: "status", label: "Ownership", render: r => <><span className={cls("badge", r.status === "verified" ? "green" : "soft")} data-testid="ownership">{ownership(r.status, r.verification)}</span>
          {r.account_status === "requested" && <span className="badge gold" data-testid="link-pending" title="The server has not looked up this Riot ID yet.">Waiting for lookup</span>}</> },
        { key: "actions", label: "", render: r => <span className="row-actions tight">
          {!r.main && <button className="ghost small" disabled={busy} onClick={() => act(() => remote("PUT", `/v1/me/accounts/${r.id}/main`), "Main account set.")}>Set as main</button>}
          <button className="ghost small" disabled={busy} onClick={() => act(() => remote("DELETE", `/v1/me/accounts/${r.id}`), "Claim ended.")}>End claim</button></span> },
      ]} /> : <Empty title="No linked accounts">Link your League account above, or claim a tracked account below if it is yours.</Empty>;
    }}</RemoteBlock>
    {tracked.length > 0 && <form className="inline-form" onSubmit={e => { e.preventDefault(); if (pick) act(() => remote("POST", "/v1/me/accounts", { group: c.group?.id, account: pick }), "Claim recorded."); }}>
      <select value={pick} onChange={e => setPick(e.target.value)} data-testid="claim-account"><option value="">Claim a tracked account…</option>
        {tracked.map(a => <option key={a.id} value={a.id}>{a.riot_id}</option>)}</select>
      <button type="submit" disabled={busy || !pick} data-testid="claim-submit">Claim</button></form>}
    <Diagnostic diagnosis={error} />
  </Panel>;
}

function DevicesPanel({ toast }: { toast(m: string): void }) {
  const devices = useRemote<Row>("/v1/me/devices");
  const { busy, error, run } = useAction();
  const act = (work: () => Promise<unknown>, message: string) => run(async () => { await work(); devices.reload(); toast(message); });
  return <Panel title="Sessions and devices" actions={<button className="ghost small" disabled={busy} data-testid="revoke-others"
    onClick={() => act(() => remote("POST", "/v1/me/devices/revoke-all", { keep_current: true }), "Other devices were signed out.")}>Sign out other devices</button>}>
    <RemoteBlock state={devices} label="Loading devices…">{data => <DataTable dense rows={data.devices ?? []} empty="No devices." columns={[
      { key: "label", label: "Device", render: r => <>{r.label}{r.current && <span className="badge">This PC</span>}</>, sort: r => r.label },
      { key: "platform", label: "Platform", render: r => r.platform ?? "—" },
      { key: "last", label: "Last seen", render: r => when(r.last_seen_at), sort: r => r.last_seen_at },
      { key: "state", label: "State", render: r => r.revoked_at ? <span className="badge red">Revoked {when(r.revoked_at)}</span> : <span className="badge green">Active</span> },
      { key: "actions", label: "", render: r => !r.revoked_at && !r.current ? <button className="ghost small" disabled={busy} data-testid="revoke-device"
        onClick={() => act(() => remote("DELETE", `/v1/me/devices/${r.id}`), "Device revoked.")}>Revoke</button> : null },
    ]} />}</RemoteBlock>
    <Diagnostic diagnosis={error} />
  </Panel>;
}

/* ======================================================================================== administration */

export function AdminPage() {
  const c = useConnection();
  useCrumbs([{ label: "Administration" }], []);
  if (!c) return <Loading />;
  if (c.mode !== "connected" || !c.user) return <NotConnected what="Group administration" />;
  const group = c.group?.id;
  if (!group) return <div className="page"><Empty title="No group">You are not a member of any group on this server.</Empty></div>;
  if (c.role !== "admin") return <div className="page"><Failure kind="forbidden" error="Only group administrators can manage the group. Ask an administrator for changes." /></div>;
  return <AdminScreens key={group + ":" + c.generation} group={group} connection={c} />;
}

function AdminScreens({ group, connection: c }: { group: string; connection: Connection }) {
  const toast = useToast();
  const base = `/v1/groups/${encodeURIComponent(group)}`;
  const [tab, setTab] = useState<"members" | "invitations" | "accounts" | "claims" | "status" | "audit">("members");
  return <div className="page admin-page" data-testid="admin-page">
    <div className="tabs" role="tablist">{([["members", "Members"], ["invitations", "Invitations"], ["accounts", "Tracked accounts"], ["claims", "Ownership claims"],
      ["status", "Server data"], ["audit", "Audit log"]] as const).map(([key, label]) =>
      <button key={key} role="tab" aria-selected={tab === key} className={tab === key ? "on" : ""} onClick={() => setTab(key)} data-testid={"admin-tab-" + key}>{label}</button>)}</div>
    {tab === "members" && <MembersAdmin base={base} me={c.user!.id} toast={toast} />}
    {tab === "invitations" && <InvitationsAdmin base={base} toast={toast} />}
    {tab === "accounts" && <AccountsAdmin base={base} toast={toast} />}
    {tab === "claims" && <ClaimsAdmin base={base} toast={toast} />}
    {tab === "status" && <StatusAdmin base={base} />}
    {tab === "audit" && <AuditAdmin base={base} />}
    <p className="fine">Administration covers this group only. Server operation (database, backups, the Riot API key,
      collection) is done by the server operator on the server, never from the desktop.</p>
  </div>;
}

function MembersAdmin({ base, me, toast }: { base: string; me: string; toast(m: string): void }) {
  const members = useRemote<Row>(base + "/members");
  const { busy, error, run } = useAction();
  const act = (work: () => Promise<unknown>, message: string) => run(async () => { await work(); members.reload(); await connectionAction("refresh"); toast(message); });
  return <Panel title="Members">
    <RemoteBlock state={members}>{data => <DataTable dense rows={data.members ?? []} empty="No members." columns={[
      { key: "name", label: "Member", render: r => <>{r.display_name} <small className="muted">@{r.username}</small>{r.id === me && <span className="badge">You</span>}</>, sort: r => r.display_name },
      { key: "role", label: "Role", render: r => <span className={cls("badge", r.role === "admin" ? "gold" : "soft")}>{r.role}</span> },
      { key: "status", label: "Status", render: r => <span className={cls("badge", r.status === "active" ? "green" : "red")}>{r.status}</span> },
      { key: "joined", label: "Joined", render: r => when(r.joined_at), sort: r => r.joined_at },
      { key: "actions", label: "", render: r => r.id === me ? null : <span className="row-actions tight">
        <button className="ghost small" disabled={busy} onClick={() => act(() => remote("PATCH", `${base}/members/${r.id}`, { role: r.role === "admin" ? "member" : "admin" }), "Role changed.")}>{r.role === "admin" ? "Make member" : "Make admin"}</button>
        <button className="ghost small" disabled={busy} onClick={() => act(() => remote("PATCH", `${base}/members/${r.id}`, { status: r.status === "active" ? "suspended" : "active" }), r.status === "active" ? "Member suspended." : "Member reinstated.")}>{r.status === "active" ? "Suspend" : "Reinstate"}</button>
        <button className="ghost small danger" disabled={busy} data-testid="remove-member" onClick={() => { if (confirm(`Remove ${r.display_name} from the group?`)) act(() => remote("DELETE", `${base}/members/${r.id}`), "Member removed."); }}>Remove</button></span> },
    ]} />}</RemoteBlock>
    <Diagnostic diagnosis={error} />
  </Panel>;
}

function InvitationsAdmin({ base, toast }: { base: string; toast(m: string): void }) {
  const list = useRemote<Row>(base + "/invitations");
  const [label, setLabel] = useState(""), [hours, setHours] = useState("72");
  const [created, setCreated] = useState<Row | null>(null);
  const { busy, error, run } = useAction();
  useEffect(() => () => setCreated(null), []);
  return <Panel title="Invitations" info="Registration is invitation-only. The code is shown once; give it to the person directly.">
    <form className="inline-form" onSubmit={e => { e.preventDefault(); run(async () => {
      setCreated(await remote("POST", base + "/invitations", { label: label || null, ttl_hours: Number(hours) || null })); setLabel(""); list.reload(); }); }}>
      <input placeholder="Label (who it is for)" value={label} onChange={e => setLabel(e.target.value)} maxLength={64} data-testid="invite-label" />
      <label className="field">Valid for <input type="number" min={1} max={720} value={hours} onChange={e => setHours(e.target.value)} style={{ width: 70 }} /> hours</label>
      <button type="submit" disabled={busy} data-testid="invite-create">Create invitation</button></form>
    {created && <div className="test-result ok" data-testid="invite-created"><strong>Invitation created.</strong> Code (shown once):
      <code className="secret" data-testid="invite-code">{created.invitation}</code>
      <button className="ghost small" onClick={() => navigator.clipboard?.writeText(created.invitation).then(() => toast("Copied."))}>Copy</button>
      <button className="ghost small" onClick={() => setCreated(null)}>Hide</button>
      <span className="fine">Expires {when(created.expires_at)}.</span></div>}
    <Diagnostic diagnosis={error} />
    <RemoteBlock state={list}>{data => <DataTable dense rows={data.invitations ?? []} empty="No invitations yet." columns={[
      { key: "label", label: "Label", render: r => r.label ?? "—" },
      { key: "state", label: "State", render: r => <span className={cls("badge", r.state === "pending" ? "gold" : r.state === "redeemed" ? "green" : "soft")}>{r.state}</span> },
      { key: "created", label: "Created", render: r => when(r.created_at), sort: r => r.created_at },
      { key: "expires", label: "Expires", render: r => when(r.expires_at) },
      { key: "redeemed", label: "Redeemed", render: r => r.redeemed_at ? when(r.redeemed_at) : "—" },
      { key: "actions", label: "", render: r => r.state === "pending" ? <button className="ghost small" disabled={busy} data-testid="invite-revoke"
        onClick={() => run(async () => { await remote("DELETE", `${base}/invitations/${r.id}`); list.reload(); toast("Invitation revoked."); })}>Revoke</button> : null },
    ]} />}</RemoteBlock>
  </Panel>;
}

const PLATFORMS = ["na1", "euw1", "eun1", "kr", "jp1", "br1", "la1", "la2", "oc1", "tr1", "ru", "ph2", "sg2", "th2", "tw2", "vn2", "me1"];
const REGION_OF: Record<string, string> = { na1: "americas", br1: "americas", la1: "americas", la2: "americas", euw1: "europe", eun1: "europe", tr1: "europe", ru: "europe", me1: "europe",
  kr: "asia", jp1: "asia", oc1: "sea", ph2: "sea", sg2: "sea", th2: "sea", tw2: "sea", vn2: "sea" };

function AccountsAdmin({ base, toast }: { base: string; toast(m: string): void }) {
  const list = useRemote<Row>(base + "/accounts");
  const [riotId, setRiotId] = useState(""), [platform, setPlatform] = useState("na1");
  const { busy, error, run } = useAction();
  const act = (work: () => Promise<unknown>, message: string) => run(async () => { await work(); list.reload(); await connectionAction("refresh"); toast(message); });
  return <Panel title="Tracked League accounts" info="Tracking makes an account's server analytics visible to group members. It does not start any Riot API collection from this PC.">
    <form className="inline-form" onSubmit={e => { e.preventDefault(); act(async () => { await remote("POST", base + "/accounts", { riot_id: riotId.trim(), region: REGION_OF[platform], platform }); setRiotId(""); }, "Account tracked."); }}>
      <input placeholder="Riot ID (Name#TAG)" value={riotId} onChange={e => setRiotId(e.target.value)} maxLength={64} data-testid="track-riot-id" />
      <select value={platform} onChange={e => setPlatform(e.target.value)}>{PLATFORMS.map(p => <option key={p} value={p}>{p.toUpperCase()}</option>)}</select>
      <button type="submit" disabled={busy || !/^.{3,}#.{2,}$/.test(riotId.trim())} data-testid="track-submit">Track account</button></form>
    <Diagnostic diagnosis={error} />
    <RemoteBlock state={list}>{data => <DataTable dense rows={data.accounts ?? []} empty="No tracked accounts." columns={[
      { key: "riot_id", label: "Account", render: r => r.riot_id, sort: r => r.riot_id },
      { key: "platform", label: "Platform", render: r => String(r.platform ?? "").toUpperCase() },
      { key: "status", label: "Status", render: r => <span className={cls("badge", r.status === "tracked" ? "green" : "soft")}>{r.status}</span> },
      { key: "ownership", label: "Ownership", render: r => r.owner ? <>@{r.owner} · <span className="fine">{ownership(r.ownership, r.verification)}</span></>
        : r.ownership === "claimed" ? <span className="fine">{ownership("claimed")}</span> : <span className="muted">Unclaimed</span> },
      { key: "actions", label: "", render: r => r.status === "tracked" ? <button className="ghost small danger" disabled={busy}
        onClick={() => { if (confirm(`Stop tracking ${r.riot_id} in this group?`)) act(() => remote("DELETE", `${base}/accounts/${r.id}`), "Account removed from the group."); }}>Stop tracking</button> : null },
    ]} />}</RemoteBlock>
  </Panel>;
}

function ClaimsAdmin({ base, toast }: { base: string; toast(m: string): void }) {
  const list = useRemote<Row>(base + "/claims");
  const { busy, error, run } = useAction();
  const act = (work: () => Promise<unknown>, message: string) => run(async () => { await work(); list.reload(); await connectionAction("refresh"); toast(message); });
  return <Panel title="Ownership claims" info="Approving records that you, a group administrator, accept the claim. It is labelled as admin-approved and never as Riot-verified.">
    <RemoteBlock state={list}>{data => <DataTable dense rows={data.claims ?? []} empty="No open claims." columns={[
      { key: "riot_id", label: "Account", render: r => r.riot_id, sort: r => r.riot_id },
      { key: "user", label: "Claimed by", render: r => "@" + r.username },
      { key: "status", label: "Status", render: r => <span className={cls("badge", r.status === "verified" ? "green" : "gold")}>{ownership(r.status, r.status === "verified" ? "admin_approved" : null)}</span> },
      { key: "created", label: "Claimed", render: r => when(r.created_at) },
      { key: "actions", label: "", render: r => <span className="row-actions tight">
        {r.status !== "verified" && r.account_status === "requested" && <span className="badge gold" title="Approve once the server has looked up this Riot ID.">Waiting for lookup</span>}
        {r.status !== "verified" && r.account_status !== "requested" && <button className="small" disabled={busy} data-testid="claim-approve" onClick={() => act(() => remote("POST", `${base}/claims/${r.id}/verify`), "Claim approved (admin-approved, not Riot-verified).")}>Approve</button>}
        <button className="ghost small" disabled={busy} onClick={() => act(() => remote("DELETE", `${base}/claims/${r.id}`), "Claim rejected.")}>{r.status === "verified" ? "Revoke" : "Reject"}</button></span> },
    ]} />}</RemoteBlock>
    <Diagnostic diagnosis={error} />
  </Panel>;
}

function StatusAdmin({ base }: { base: string }) {
  const status = useRemote<Row>(base + "/sync-status");
  return <Panel title="Server data status">
    <RemoteBlock state={status}>{data => <>
      <p className="fine">Collection on the server: <strong>{data.collection}</strong> · queued jobs: {data.queued_jobs} · worker last seen: {when(data.worker_last_seen_at)}</p>
      <DataTable dense rows={data.accounts ?? []} empty="No tracked accounts." columns={[
        { key: "riot_id", label: "Account", render: r => r.riot_id, sort: r => r.riot_id },
        { key: "matches", label: "Archived matches", render: r => r.archived_matches, sort: r => r.archived_matches, align: "right" },
        { key: "updated", label: "Last change", render: r => when(r.updated_at), sort: r => r.updated_at },
      ]} /></>}</RemoteBlock>
  </Panel>;
}

function AuditAdmin({ base }: { base: string }) {
  const events = useRemote<Row>(base + "/audit?limit=100");
  return <Panel title="Audit log" info="Group events kept by the server for 180 days.">
    <RemoteBlock state={events}>{data => <DataTable dense rows={data.events ?? []} empty="No events." columns={[
      { key: "at", label: "When", render: r => when(r.at), sort: r => r.at },
      { key: "event", label: "Event", render: r => <code>{r.event}</code> },
      { key: "outcome", label: "Outcome", render: r => <span className={cls("badge", r.outcome === "success" ? "soft" : "red")}>{r.outcome}</span> },
      { key: "actor", label: "By", render: r => r.actor_username ? "@" + r.actor_username : "—" },
    ]} />}</RemoteBlock>
  </Panel>;
}

/* ======================================================================================== connected data status */

/** Data sync page in connected mode: collection happens on the server, so this PC shows the server's coverage only. */
export function ServerDataPage() {
  const c = useConnection();
  const coverage = useData<Row>("/coverage");
  useCrumbs([{ label: "Server data" }], []);
  return <div className="page" data-testid="server-data-page">
    <Panel title="Data source">
      <p>Connected to <strong>{c?.server?.origin}</strong>. Match collection runs on the server; this PC never calls the Riot API in connected mode,
        and nothing from this PC is uploaded when you connect.</p>
      <p className="fine">Viewing {c?.selection?.riotId ?? "no account"} · last refresh {c?.lastRefresh ? ago(c.lastRefresh) : "—"}</p>
    </Panel>
    <Panel title="Coverage on the server">
      {coverage.error ? <Failure error={coverage.error} kind={coverage.kind} retry={coverage.refresh} /> : !coverage.data ? <Loading /> :
        <dl className="facts"><dt>Account</dt><dd>{coverage.data.account}</dd><dt>Archived matches</dt><dd>{coverage.data.discovered ?? 0}</dd>
          <dt>Oldest</dt><dd>{coverage.data.oldest_match ?? "—"}</dd><dt>Newest</dt><dd>{coverage.data.newest_match ?? "—"}</dd></dl>}
    </Panel>
    {c?.localArchive && <p className="fine">To collect into your own local archive, switch to standalone mode on the Connection page.</p>}
  </div>;
}
