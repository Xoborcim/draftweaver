import { app, BrowserWindow, dialog, ipcMain, protocol } from "electron";
import { ChildProcess, spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";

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
    server.once("error", () => { clearTimeout(timeout); fail(new Error("Install RiftLab’s Python dependencies.")); });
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
  if (!["GET", "POST"].includes(method) || typeof path !== "string" || path.includes("\\") || path.includes("..")
      || !/^\/(?:health|settings|coverage|analytics|history|duo|team|sync|training|exports|matches|champions|players|search|activity|records|sessions|workspace|assets|derived)(?:[/?].*)?$/.test(path)) {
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

ipcMain.handle("riftlab:request", (event, method, path, body) => { trusted(event); return request(method, path, body); });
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
    title: "Open RiftLab archive", properties: ["openFile"], filters: [{ name: "SQLite archive", extensions: ["sqlite3", "sqlite", "db"] }],
  });
  if (choice.canceled) return false;
  writeFileSync(preferencePath(), choice.filePaths[0], "utf8");
  await startBackend();
  main?.reload();
  return true;
});

app.whenReady().then(async () => {
  try {
    protocol.handle("rlasset", request => assetResponse(request.url));
    await startBackend();
    main = new BrowserWindow({
      width: 1470, height: 960, minWidth: 950, minHeight: 650, backgroundColor: "#0b0f14", title: "RiftLab",
      autoHideMenuBar: true,
      webPreferences: { preload: join(__dirname, "preload.cjs"), contextIsolation: true, sandbox: true, nodeIntegration: false },
    });
    main.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
    main.webContents.on("will-navigate", event => event.preventDefault());
    await main.loadFile(join(__dirname, "index.html"));
    if (process.env.RIFTLAB_SMOKE_DIR) await smoke(main, process.env.RIFTLAB_SMOKE_DIR);
  } catch (error) {
    dialog.showErrorBox("Unable to open RiftLab", error instanceof Error ? error.message : "Could not start RiftLab.");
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
  writeFileSync(join(directory, "smoke.json"), JSON.stringify({ errors, report }, null, 2));
  app.quit();
}

app.on("window-all-closed", () => app.quit());
app.on("before-quit", () => child?.kill());
