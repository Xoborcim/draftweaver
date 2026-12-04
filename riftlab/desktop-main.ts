import { app, BrowserWindow, dialog, globalShortcut, ipcMain, Notification, protocol, safeStorage, screen, session as electronSession } from "electron";
import { ChildProcess, spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { hostname, networkInterfaces } from "node:os";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";
import { anchorFromBounds, overlayBounds as placeOverlay } from "./overlay-geometry";
import { ConnectionManager } from "./desktop/connection";
import { RemoteError, tailscaleInterfaceUp } from "./desktop/diagnostics";
import type { FetchLike } from "./desktop/remote";
import { SessionVault } from "./desktop/vault";
import { pinVerdict } from "./desktop/pin";
import { runConnectedE2E } from "./desktop/e2e";
import { dataRequestAllowed, remoteAllowed } from "./desktop/allowlist";
import { cleanPrefs, PostGameEvent, PostGamePrefs, PostGameWatcher } from "./desktop/postgame";
import { loadDraftDataset } from "./desktop/draft";

const project = process.env.RIFTLAB_PROJECT || resolve(__dirname, "..", "..");
const python = join(project, ".venv", "Scripts", "python.exe");
let child: ChildProcess | undefined;
let session: { port: number; secret: string } | undefined;
let main: BrowserWindow | undefined;

// Official Data Dragon images reach the renderer through this protocol. The main process forwards a validated path
// to the authenticated local backend, which owns caching and the CDN. No credential ever enters an asset URL.
protocol.registerSchemesAsPrivileged([{ scheme: "rlasset", privileges: { standard: true, secure: true, supportFetchAPI: true } }]);
const ASSET_PATH = /^\/(champion|splash|ability|item|summoner|rune|profileicon|map)\/[A-Za-z0-9._%-]{1,40}\/[A-Za-z0-9._%-]{1,80}$/;

async function assetResponse(url: string) {
  const parsed = new URL(url);
  if (parsed.hostname !== "img" || !ASSET_PATH.test(parsed.pathname) || !session) return new Response(null, { status: 404 });
  try {
    const upstream = await fetch("http://127.0.0.1:" + session.port + "/assets/img" + parsed.pathname, {
      redirect: "error", headers: { "x-riftlab-session": session.secret },
    });
    if (!upstream.ok) return new Response(null, { status: 404 });
    return new Response(await upstream.arrayBuffer(), { status: 200, headers: {
      "content-type": upstream.headers.get("content-type") ?? "image/png", "cache-control": "private, max-age=604800" } });
  } catch {
    return new Response(null, { status: 404 });
  }
}

// Test-only: isolate settings, live sessions and caches from the real profile.
if (process.env.RIFTLAB_USER_DATA) app.setPath("userData", process.env.RIFTLAB_USER_DATA);

const preferencePath = () => join(app.getPath("userData"), "archive-path.txt");
const stripKey = () => {
  const env = { ...process.env };
  delete env.RIOT_API_KEY;
  return env;
};

async function startBackend() {
  session = undefined;
  child?.kill();
  const path = existsSync(preferencePath()) ? readFileSync(preferencePath(), "utf8").trim() : process.env.RIFTLAB_DATABASE;
  const args = ["-m", "riftlab.desktop_server", "--state-dir", app.getPath("userData")];
  if (path) args.push("--database", path);
  const secret = randomBytes(32).toString("hex");
  const server = spawn(python, args, { cwd: project, env: { ...stripKey(), RIFTLAB_DESKTOP_SECRET: secret },
    windowsHide: true, stdio: ["ignore", "pipe", "ignore"] });
  child = server;
  session = await new Promise((done, fail) => {
    const reader = createInterface({ input: server.stdout! });
    const timeout = setTimeout(() => { server.kill(); fail(new Error("The local backend timed out.")); }, 15000);
    server.once("error", () => { clearTimeout(timeout); fail(new Error("Install Draftweaver’s Python dependencies.")); });
    server.once("exit", () => { clearTimeout(timeout); fail(new Error("The local backend stopped.")); });
    reader.once("line", line => {
      clearTimeout(timeout);
      reader.close();
      if (!/^\d+$/.test(line)) fail(new Error("Invalid backend address."));
      else done({ port: Number(line), secret });
    });
  });
  for (let attempt = 0; attempt < 20; attempt++) {
    try { await request("GET", "/health"); return; } catch { await new Promise(done => setTimeout(done, 125)); }
  }
  throw new Error("The local backend did not become ready.");
}

function trusted(event: Electron.IpcMainInvokeEvent) {
  if (!main || event.sender !== main.webContents || !event.senderFrame
      || event.senderFrame.routingId !== main.webContents.mainFrame.routingId
      || event.senderFrame.processId !== main.webContents.mainFrame.processId) {
    throw new Error("Unauthorized request.");
  }
}

async function request(method: string, path: string, data?: unknown) {
  if (!session) throw new Error("The local backend is unavailable.");
  if (!dataRequestAllowed(method, path)) {  // one allowlist for the renderer bridge and this backend call
    throw new Error("Invalid local request.");
  }
  const response = await fetch("http://127.0.0.1:" + session.port + path, {
    method, redirect: "error", headers: { "x-riftlab-session": session.secret, "content-type": "application/json" },
    body: method === "POST" ? JSON.stringify(data ?? {}) : undefined,
  });
  const body = await response.json();
  if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : "The local request failed.");
  return body;
}

/* ------------------------------------------------------------------------------------------ connected mode
 * The main process owns the server connection. Tokens never reach the renderer: it sees connection state, data in
 * the standalone shapes, and (for account and administration screens) the server's JSON responses. */
let connection: ConnectionManager | undefined;

// Remote traffic uses its own network session: no shared cookies or cache with the windows, Chromium certificate
// verification against the Windows trust store, redirects refused. The only exception is an explicit test-mode pin
// (RIFTLAB_TEST_MODE=1 plus the SHA-256 fingerprint of one test certificate), which the interface announces.
const testPin = process.env.RIFTLAB_TEST_MODE === "1" && /^sha256\/[A-Za-z0-9+/=]{40,}$/.test(process.env.RIFTLAB_TEST_TRUSTED_CERT ?? "")
  ? process.env.RIFTLAB_TEST_TRUSTED_CERT! : null;

function remoteFetch(): FetchLike {
  const remote = electronSession.fromPartition("riftlab-remote", { cache: false });
  // The pin replaces only the certificate authority for that one certificate; validity dates and the host name are
  // still checked (desktop/pin.ts). Every other certificate gets Chromium's own verdict.
  if (testPin) remote.setCertificateVerifyProc((request, done) => done(pinVerdict(request, testPin)));
  return async (url, init) => {
    const response = await remote.fetch(url, { method: init.method, headers: init.headers, body: init.body, signal: init.signal,
      redirect: "error", cache: "no-store", credentials: "omit" } as any);
    return { status: response.status, headers: response.headers, text: () => response.text() };
  };
}

function setupConnection() {
  const fetcher = remoteFetch();
  connection = new ConnectionManager({
    configPath: join(app.getPath("userData"), "connection.json"),
    vault: new SessionVault(join(app.getPath("userData"), "credentials"), {
      available: () => safeStorage.isEncryptionAvailable(),
      encrypt: plain => safeStorage.encryptString(plain),
      decrypt: data => safeStorage.decryptString(data),
    }),
    fetchFor: () => fetcher,
    local: (method, path, body) => request(method, path, body),
    tailscaleUp: () => tailscaleInterfaceUp(networkInterfaces() as any),
    device: () => ({ label: ("Draftweaver desktop · " + hostname()).slice(0, 48),
      platform: process.platform === "win32" ? "windows" : process.platform === "darwin" ? "macos" : "linux" }),
    localArchive: async () => Boolean((await request("GET", "/settings")).found),
    onChange: state => { if (main && !main.isDestroyed()) main.webContents.send("riftlab:connection", state); },
    testPin: Boolean(testPin),
  });
  return connection.init();
}

const failure = (error: unknown) => {
  const kind = error instanceof RemoteError ? error.kind : "local";
  const message = error instanceof Error ? error.message : "The request failed.";
  return { ok: false, error: { kind, message: message.slice(0, 400), retryAfter: error instanceof RemoteError ? error.extra.retryAfter : undefined } };
};

ipcMain.handle("riftlab:request", async (event, method, path, body) => {
  trusted(event);
  if (!dataRequestAllowed(method, path)) {
    return failure(new Error("Invalid request."));
  }
  try {
    const result = connection ? await connection.data(method, path, body) : { data: await request(method, path, body), source: "local" };
    return { ok: true, ...result };
  } catch (error) { return failure(error); }
});

// Draft Buddy: the bundled, integrity-checked dataset (read once, kept in memory; no network, no game client).
// Not cached here: the renderer keeps the parsed copy, so the 20 MB string is not held twice.
ipcMain.handle("riftlab:draft-dataset", event => {
  trusted(event);
  return loadDraftDataset(join(__dirname, "draft-data.json.gz"));
});

ipcMain.handle("riftlab:remote", async (event, method, path, body) => {
  trusted(event);
  if (!connection || !remoteAllowed(method, path)) {
    return failure(new RemoteError("forbidden", "This server request is not available in the desktop."));
  }
  try {
    const data = await connection.api(method, path, body);
    if (method !== "GET") await connection.refreshIdentity();
    return { ok: true, data };
  } catch (error) { return failure(error); }
});

ipcMain.handle("riftlab:connection", event => { trusted(event); return connection?.state() ?? null; });

/* ------------------------------------------------------------------------------------------ post-game review
 * Connected mode only. When the local live collector reports a finished game, the account the League client actually
 * reported is mapped to one of the user's own verified accounts and a narrow post-game request goes to the server
 * (account, group, start time, duration: no telemetry, no LCU data). Once the server has verified the match, the
 * desktop offers its review. Nothing pops up while another game is running. Preferences are local to this PC. */
const prefsPath = () => join(app.getPath("userData"), "post-game.json");
const reportedPath = () => join(app.getPath("userData"), "post-game-reported.json");
let postGamePrefs: PostGamePrefs = cleanPrefs(null);
let postGameReported: string[] = [];
let postGameTimer: NodeJS.Timeout | undefined;
let postGameLast: PostGameEvent[] = [];
const readJson = (path: string) => { try { return JSON.parse(readFileSync(path, "utf8")); } catch { return null; } };
const reported = {
  has: (id: string) => postGameReported.includes(id),
  add: (id: string) => {
    postGameReported = [...postGameReported.filter(item => item !== id), id].slice(-500);
    try { writeFileSync(reportedPath(), JSON.stringify(postGameReported)); } catch { /* best effort */ }
  },
};
let watcher: PostGameWatcher | undefined;

function openReview(event: PostGameEvent) {
  if (!main || main.isDestroyed() || !event.matchId) return;
  const go = async () => {
    if (event.group && event.account) await connection?.select(event.group, event.account).catch(() => undefined);
    main!.webContents.send("riftlab:navigate", "/review/" + encodeURIComponent(event.matchId!));
  };
  void go();
}

function postGameNotify(event: PostGameEvent) {
  postGameLast = [event, ...postGameLast].slice(0, 20);
  if (main && !main.isDestroyed()) main.webContents.send("riftlab:post-game", event);
  if (event.kind !== "ready") return;
  if (postGamePrefs.autoOpen) openReview(event);
  else if (postGamePrefs.notify && Notification.isSupported()) {
    const note = new Notification({ title: "Your match is ready to review", body: "The server verified your last game. Click to open the post-game review.", silent: true });
    note.on("click", () => { main?.show(); openReview(event); });
    note.show();
  }
}

function startPostGame() {
  postGamePrefs = cleanPrefs(readJson(prefsPath()));
  const saved = readJson(reportedPath());
  postGameReported = Array.isArray(saved) ? saved.filter(item => typeof item === "string").slice(-500) : [];
  watcher = new PostGameWatcher({
    local: path => request("GET", path), api: (method, path, body) => connection!.api(method, path, body),
    connection: () => connection?.state() ?? null, prefs: () => postGamePrefs, reported, notify: postGameNotify,
    allowSimulated: process.env.RIFTLAB_TEST_MODE === "1" && process.env.RIFTLAB_POSTGAME_SIMULATED === "1",
  });
  const tick = async () => {
    try { await watcher!.tick(); } catch { /* the next tick retries */ }
    postGameTimer = setTimeout(tick, Number(process.env.RIFTLAB_POSTGAME_POLL_MS) || 15000);
  };
  postGameTimer = setTimeout(tick, 3000);
}

ipcMain.handle("riftlab:post-game", (event, change?: unknown) => {
  trusted(event);
  if (change && typeof change === "object") {
    postGamePrefs = cleanPrefs({ ...postGamePrefs, ...(change as object) });
    try { writeFileSync(prefsPath(), JSON.stringify(postGamePrefs)); } catch { /* keep in memory */ }
  }
  return { prefs: postGamePrefs, recent: postGameLast, pending: watcher ? watcher.pending.size + watcher.held.length : 0 };
});

const text = (value: unknown, max: number) => {
  if (typeof value !== "string" || value.length > max) throw new RemoteError("invalid_request", "Invalid input.");
  return value;
};
ipcMain.handle("riftlab:connection-action", async (event, action: string, args: any = {}) => {
  trusted(event);
  if (!connection) return failure(new Error("Starting up."));
  try {
    switch (action) {
      case "test": return { ok: true, data: await connection.testServer(text(args.address, 255), Boolean(args.allowLoopbackHttp)) };
      case "server": return { ok: true, data: await connection.setServer(text(args.address, 255), Boolean(args.allowLoopbackHttp)) };
      case "login": return { ok: true, data: await connection.login(text(args.username, 64), text(args.password, 128)) };
      case "register": return { ok: true, data: await connection.register(text(args.invitation, 80), text(args.username, 64),
        text(args.displayName, 48), text(args.password, 128)) };
      case "password": return { ok: true, data: await connection.changePassword(text(args.current, 128), text(args.next, 128)) };
      case "logout": return { ok: true, data: await connection.logout() };
      case "standalone": return { ok: true, data: await connection.useStandalone() };
      case "connected": return { ok: true, data: await connection.useConnected() };
      case "select": return { ok: true, data: await connection.select(text(args.group, 48), args.account ? text(args.account, 48) : undefined) };
      case "reconnect": return { ok: true, data: await connection.reconnect() };
      case "refresh": return { ok: true, data: await connection.refreshIdentity() };
      default: return failure(new RemoteError("invalid_request", "Unknown action."));
    }
  } catch (error) { return failure(error); }
});

ipcMain.handle("riftlab:credential", event => {
  trusted(event);
  return new Promise((done, fail) => {
    const prompt = spawn(join(project, ".venv", "Scripts", "pythonw.exe"), ["-m", "riftlab", "credential"],
                         { cwd: project, env: stripKey(), stdio: "ignore" });
    prompt.once("error", () => fail(new Error("Could not open the Windows credential dialog.")));
    prompt.once("exit", code => done(code === 0));
  });
});
ipcMain.handle("riftlab:export-directory", async event => {
  trusted(event);
  const choice = await dialog.showOpenDialog(main!, { title: "Choose export folder", properties: ["openDirectory","createDirectory"] });
  return choice.canceled ? null : choice.filePaths[0];
});
ipcMain.handle("riftlab:select-archive", async event => {
  trusted(event);
  if (["running", "cancelling"].includes((await request("GET", "/sync")).state)) {
    throw new Error("Pause sync before switching archives.");
  }
  const choice = await dialog.showOpenDialog(main!, {
    title: "Open Draftweaver archive", properties: ["openFile"], filters: [{ name: "SQLite archive", extensions: ["sqlite3", "sqlite", "db"] }],
  });
  if (choice.canceled) return false;
  writeFileSync(preferencePath(), choice.filePaths[0], "utf8");
  await startBackend();
  main?.reload();
  return true;
});


/* ------------------------------------------------------------------------------------------ live overlay
 * A separate transparent, always-on-top window. It is never attached to or injected into the game; Windows
 * borderless-windowed mode is the supported configuration. Content comes from /live/overlay, which applies the
 * compliance gates. Position is stored as a display ID plus a relative position inside that display's work area,
 * in device-independent pixels, so it survives DPI changes and monitor rearrangement. */
let overlay: BrowserWindow | undefined;
let overlayPreview = false, overlayUserHidden = false, overlayHotkey = "", overlayHotkeyOk = false;
let overlayConfigKey = "", overlayIgnoresMouse = false, overlayTimer: NodeJS.Timeout | undefined, overlayMoveTimer: NodeJS.Timeout | undefined;
let overlayContent = { width: 200, height: 80 }, overlayApplying = false, overlayLastPayload: any;

function overlayBounds(config: any) {
  const displays = screen.getAllDisplays();
  return placeOverlay(displays, screen.getPrimaryDisplay(), overlayContent, config.scale ?? 1, config.anchor);
}

function ensureOverlay() {
  if (overlay && !overlay.isDestroyed()) return overlay;
  overlay = new BrowserWindow({
    width: 220, height: 90, transparent: true, frame: false, resizable: false, skipTaskbar: true, focusable: false,
    alwaysOnTop: true, hasShadow: false, show: false, backgroundColor: "#00000000", title: "Draftweaver overlay",
    webPreferences: { preload: join(__dirname, "overlay-preload.cjs"), contextIsolation: true, sandbox: true,
      nodeIntegration: false, backgroundThrottling: false },
  });
  overlay.setAlwaysOnTop(true, "screen-saver");
  overlay.setVisibleOnAllWorkspaces(true);
  overlay.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  overlay.webContents.on("will-navigate", event => event.preventDefault());
  overlay.on("moved", () => {
    if (overlayApplying || !overlay || !overlayLastPayload?.overlay || overlayLastPayload.overlay.locked) return;
    clearTimeout(overlayMoveTimer);
    overlayMoveTimer = setTimeout(() => saveOverlayAnchor(), 400);
  });
  overlay.on("closed", () => { overlay = undefined; overlayConfigKey = ""; });
  overlay.loadFile(join(__dirname, "overlay.html"));
  return overlay;
}

async function saveOverlayAnchor() {
  if (!overlay) return;
  const bounds = overlay.getBounds();
  const anchor = anchorFromBounds(screen.getDisplayMatching(bounds), bounds);
  try { await request("POST", "/live/settings", { overlay: { anchor } }); } catch { /* keep the window where it is */ }
}

function applyOverlay(config: any) {
  const window = ensureOverlay();
  const key = JSON.stringify([config, overlayContent]);
  if (key === overlayConfigKey) return;
  overlayConfigKey = key;
  overlayApplying = true;
  window.webContents.setZoomFactor(config.scale ?? 1);
  window.setOpacity(config.opacity ?? 0.9);
  overlayIgnoresMouse = Boolean(config.locked && config.click_through);
  window.setIgnoreMouseEvents(overlayIgnoresMouse, { forward: true });
  window.setFocusable(!config.locked);
  window.setBounds(overlayBounds(config));
  overlayApplying = false;
  if (config.hotkey !== overlayHotkey) {
    if (overlayHotkey) globalShortcut.unregister(overlayHotkey);
    overlayHotkey = config.hotkey;
    try { overlayHotkeyOk = globalShortcut.register(overlayHotkey, () => { overlayUserHidden = !overlayUserHidden; pollOverlay(); }); }
    catch { overlayHotkeyOk = false; }
  }
}

async function pollOverlay() {
  clearTimeout(overlayTimer);
  let delay = 4000;
  try {
    const payload = await request("GET", "/live/overlay");
    overlayLastPayload = payload;
    const config = payload.overlay;
    if (!config.enabled && !overlayPreview) {
      if (overlay && !overlay.isDestroyed()) overlay.destroy();
      if (overlayHotkey) { globalShortcut.unregister(overlayHotkey); overlayHotkey = ""; }
    } else {
      applyOverlay(config);
      const visible = overlayPreview || (!overlayUserHidden && (payload.visible || !config.auto_hide));
      overlay!.webContents.send("overlay:state", { payload, preview: overlayPreview, locked: config.locked });
      if (visible && !overlay!.isVisible()) overlay!.showInactive();
      if (!visible && overlay!.isVisible()) overlay!.hide();
      delay = visible ? 1000 : 4000;
    }
  } catch { delay = 5000; }
  overlayTimer = setTimeout(pollOverlay, delay);
}

ipcMain.on("overlay:size", (event, width: number, height: number) => {
  if (!overlay || event.sender !== overlay.webContents || !Number.isFinite(width) || !Number.isFinite(height)) return;
  const next = { width: Math.min(600, Math.max(60, Math.round(width))), height: Math.min(600, Math.max(24, Math.round(height))) };
  if (next.width !== overlayContent.width || next.height !== overlayContent.height) {
    overlayContent = next;
    if (overlayLastPayload?.overlay) applyOverlay(overlayLastPayload.overlay);
  }
});
ipcMain.handle("riftlab:overlay-preview", (event, on: boolean) => { trusted(event); overlayPreview = Boolean(on); pollOverlay(); return overlayPreview; });
ipcMain.handle("riftlab:displays", event => {
  trusted(event);
  const primary = screen.getPrimaryDisplay().id;
  return screen.getAllDisplays().map((d, index) => ({ id: d.id, label: d.label || "Display " + (index + 1), primary: d.id === primary,
    scaleFactor: d.scaleFactor, bounds: d.bounds, workArea: d.workArea }));
});
ipcMain.handle("riftlab:overlay-status", event => {
  trusted(event);
  const exists = Boolean(overlay && !overlay.isDestroyed());
  return { exists, visible: exists && overlay!.isVisible(), bounds: exists ? overlay!.getBounds() : null, clickThrough: overlayIgnoresMouse,
    alwaysOnTop: exists && overlay!.isAlwaysOnTop(), focusable: exists && overlay!.isFocusable(), preview: overlayPreview,
    userHidden: overlayUserHidden, hotkey: overlayHotkey, hotkeyRegistered: overlayHotkeyOk };
});

app.whenReady().then(async () => {
  try {
    protocol.handle("rlasset", request => assetResponse(request.url));
    await startBackend();
    await setupConnection();
    main = new BrowserWindow({
      width: 1470, height: 960, minWidth: 950, minHeight: 650, backgroundColor: "#0b0f14", title: "Draftweaver",
      autoHideMenuBar: true,
      webPreferences: { preload: join(__dirname, "preload.cjs"), contextIsolation: true, sandbox: true, nodeIntegration: false },
    });
    main.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
    main.on("closed", () => app.quit());
    main.webContents.on("will-navigate", event => event.preventDefault());
    await main.loadFile(join(__dirname, "index.html"));
    pollOverlay();
    startPostGame();
    if (process.env.RIFTLAB_SMOKE_DIR) await smoke(main, process.env.RIFTLAB_SMOKE_DIR);
    if (process.env.RIFTLAB_TEST_MODE === "1" && process.env.RIFTLAB_E2E_PLAN) {
      await runConnectedE2E({ window: main, connection: connection!, plan: process.env.RIFTLAB_E2E_PLAN, local: request,
        overlayStatus: () => ({ exists: Boolean(overlay && !overlay.isDestroyed()) }), stopBackend: () => child?.kill(),
        startBackend, metrics: () => app.getAppMetrics() });
      app.quit();
    }
  } catch (error) {
    dialog.showErrorBox("Unable to open Draftweaver", error instanceof Error ? error.message : "Could not start Draftweaver.");
    app.quit();
  }
});
/** Test-only window smoke run (RIFTLAB_SMOKE_DIR): visits routes in the real window, saves screenshots and errors. */
async function smoke(window: BrowserWindow, directory: string) {
  const wait = (ms: number) => new Promise(done => setTimeout(done, ms));
  const errors: string[] = [];
  window.webContents.on("console-message", (event: any) => {
    const level = event.level ?? event.params?.level;
    if (level === "error" || level === 3) errors.push(String(event.message ?? event.params?.message));
  });
  window.webContents.on("render-process-gone", (_e, details) => errors.push("renderer gone: " + details.reason));
  const routes = (process.env.RIFTLAB_SMOKE_ROUTES || "/overview").split(",");
  const report: Record<string, unknown>[] = [];
  await wait(2500);
  for (const route of routes) {
    await window.webContents.executeJavaScript(`location.hash = ${JSON.stringify("#" + route)}; void 0`);
    await wait(Number(process.env.RIFTLAB_SMOKE_WAIT || 4000));
    const state = await window.webContents.executeJavaScript(`({ text: document.querySelector("main")?.innerText.slice(0, 400) ?? "",
      failures: [...document.querySelectorAll(".failure")].map(e => e.textContent), images: [...document.images].filter(i => i.complete && i.naturalWidth > 0).length,
      brokenImages: document.querySelectorAll(".asset.fallback").length })`);
    const image = await window.webContents.capturePage();
    const name = route.replace(/[^a-z0-9]+/gi, "_").replace(/^_|_$/g, "") || "root";
    writeFileSync(join(directory, name + ".png"), image.toPNG());
    report.push({ route, ...state });
  }
  let live: Record<string, unknown> | undefined;
  if (process.env.RIFTLAB_SMOKE_LIVE) live = await smokeLive(window, directory, wait);
  writeFileSync(join(directory, "smoke.json"), JSON.stringify({ errors, report, live }, null, 2));
  app.quit();
}

/** Test-only live run against the simulator: enables gates in the isolated profile, captures the overlay window. */
async function smokeLive(window: BrowserWindow, directory: string, wait: (ms: number) => Promise<unknown>) {
  const result: Record<string, unknown> = {};
  const primary = screen.getPrimaryDisplay();
  const metrics = () => app.getAppMetrics().map(m => ({ type: m.type, cpu: m.cpu.percentCPUUsage, memoryMB: Math.round(m.memory.workingSetSize / 1024) }));
  await request("POST", "/live/settings", { collector_enabled: false });
  await wait(4000); app.getAppMetrics(); await wait(10000);
  result.idleMetrics = metrics();
  await request("POST", "/live/settings", { collector_enabled: true, post_game_only: false, realtime_overlay: true, realtime_milestones: true,
    overlay: { enabled: true, layout: "training", locked: true, click_through: true, anchor: { display: primary.id, x: 0.985, y: 0.08 } } });
  for (let i = 0; i < 30; i++) { const s = await request("GET", "/live/state"); if (s.session?.state === "active") break; await wait(1000); }
  await window.webContents.executeJavaScript(`location.hash = "#/live"; void 0`);
  await wait(6000);
  result.state = await request("GET", "/live/state");
  result.overlayPayload = await request("GET", "/live/overlay");
  result.status = { exists: Boolean(overlay), visible: overlay?.isVisible(), bounds: overlay?.getBounds(), clickThrough: overlayIgnoresMouse,
    alwaysOnTop: overlay?.isAlwaysOnTop(), focusable: overlay?.isFocusable(), hotkey: overlayHotkey, hotkeyRegistered: overlayHotkeyOk,
    display: { id: primary.id, workArea: primary.workArea, scaleFactor: primary.scaleFactor }, displays: screen.getAllDisplays().length };
  if (overlay) writeFileSync(join(directory, "overlay-training.png"), (await overlay.webContents.capturePage()).toPNG());
  writeFileSync(join(directory, "live-status.png"), (await window.webContents.capturePage()).toPNG());
  await window.webContents.executeJavaScript(`location.hash = "#/live?tab=diagnostics"; void 0`);
  await wait(4500);
  writeFileSync(join(directory, "live-diagnostics.png"), (await window.webContents.capturePage()).toPNG());
  result.diagnostics = await request("GET", "/live/diagnostics");
  app.getAppMetrics(); await wait(15000);
  result.activeMetrics = metrics();
  result.activeLive = (await request("GET", "/live/state")).metrics;
  for (const layout of ["minimal", "expanded", "milestones"]) {
    await request("POST", "/live/settings", { overlay: { layout } });
    await wait(2500);
    if (overlay) writeFileSync(join(directory, `overlay-${layout}.png`), (await overlay.webContents.capturePage()).toPNG());
  }
  await request("POST", "/live/settings", { overlay: { layout: "training", locked: false, anchor: { display: primary.id, x: 0.02, y: 0.5 } } });
  await wait(2500);
  result.unlocked = { clickThrough: overlayIgnoresMouse, focusable: overlay?.isFocusable(), bounds: overlay?.getBounds() };
  if (overlay) { overlay.setPosition(primary.workArea.x + 300, primary.workArea.y + 200); overlay.emit("moved"); }
  await wait(1500);
  result.savedAnchorAfterMove = (await request("GET", "/live/state")).settings.overlay.anchor;
  await request("POST", "/live/settings", { overlay: { locked: true } });
  for (let i = 0; i < 120; i++) { const s = await request("GET", "/live/state"); if (!s.session) break; await wait(1000); }
  await wait(2500);
  result.afterGame = { visible: overlay?.isVisible(), sessions: await request("GET", "/live/sessions") };
  const sessions = result.afterGame as any;
  if (sessions.sessions[0]) {
    await window.webContents.executeJavaScript(`location.hash = "#/live/session/${sessions.sessions[0].id}"; void 0`);
    await wait(5000);
    writeFileSync(join(directory, "post-game-report.png"), (await window.webContents.capturePage()).toPNG());
  }
  await window.webContents.executeJavaScript(`location.hash = "#/live?tab=overlay"; void 0`);
  await wait(4000);
  writeFileSync(join(directory, "overlay-settings.png"), (await window.webContents.capturePage()).toPNG());
  return result;
}

app.on("window-all-closed", () => app.quit());
app.on("before-quit", () => { globalShortcut.unregisterAll(); overlay?.destroy(); child?.kill(); });
