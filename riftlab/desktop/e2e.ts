/** Test-only driver for the real Electron window (RIFTLAB_TEST_MODE=1 and RIFTLAB_E2E_PLAN=<plan.json>).
 *
 * The plan is a list of steps written by the integration test harness. Steps act through the rendered interface
 * (typing into inputs, clicking buttons, navigating) the way a user would, record what the window shows, take
 * screenshots, and synchronise with the harness through files (for example "the harness stopped the API now").
 * Results go to <directory>/e2e.json. Nothing here runs unless both environment variables are set. */

import type { BrowserWindow } from "electron";
import { existsSync, writeFileSync, readFileSync } from "node:fs";
import { join } from "node:path";
import type { ConnectionManager } from "./connection";

type Step = Record<string, any> & { do: string };
type Options = {
  window: BrowserWindow; connection: ConnectionManager; plan: string;
  local(method: string, path: string, body?: unknown): Promise<any>;
  overlayStatus(): unknown; stopBackend(): void; startBackend(): Promise<void>; metrics(): any[];
};

const wait = (ms: number) => new Promise(done => setTimeout(done, ms));

export async function runConnectedE2E(options: Options) {
  const plan = JSON.parse(readFileSync(options.plan, "utf8"));
  const directory: string = plan.directory;
  const results: Record<string, any>[] = [];
  const errors: string[] = [];
  const started = Date.now();
  const { window } = options;
  window.webContents.on("console-message", (event: any) => {
    const level = event.level ?? event.params?.level;
    if (level === "error" || level === 3) errors.push(String(event.message ?? event.params?.message).slice(0, 300));
  });
  window.webContents.on("render-process-gone", (_e, details) => errors.push("renderer gone: " + details.reason));
  const js = (code: string) => window.webContents.executeJavaScript(code, true);
  const save = () => writeFileSync(join(directory, "e2e.json"), JSON.stringify({ results, errors, ms: Date.now() - started }, null, 2));

  const waitFor = async (selector: string, text: string | undefined, timeout: number) => {
    const deadline = Date.now() + timeout;
    while (Date.now() < deadline) {
      const found = await js(`(() => { const nodes = [...document.querySelectorAll(${JSON.stringify(selector)})];
        return nodes.some(n => ${text === undefined ? "true" : `n.innerText.includes(${JSON.stringify(text)})`}); })()`);
      if (found) return true;
      await wait(100);
    }
    return false;
  };

  for (const step of plan.steps as Step[]) {
    const t0 = Date.now();
    const record: Record<string, any> = { step: step.name ?? step.do, do: step.do };
    try {
      switch (step.do) {
        case "route":
          await js(`location.hash = ${JSON.stringify("#" + step.path)}; void 0`);
          if (step.waitFor) record.ok = await waitFor(step.waitFor, step.text, step.timeout ?? 15000);
          else await wait(step.wait ?? 1500);
          break;
        case "fill":
          record.ok = await js(`(() => { const el = document.querySelector(${JSON.stringify(step.selector)}); if (!el) return false;
            const proto = el.tagName === "SELECT" ? HTMLSelectElement.prototype : el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
            if (el.type === "checkbox") { if (el.checked !== ${JSON.stringify(Boolean(step.value))}) el.click(); return true; }
            Object.getOwnPropertyDescriptor(proto, "value").set.call(el, ${JSON.stringify(String(step.value ?? ""))});
            el.dispatchEvent(new Event(el.tagName === "SELECT" ? "change" : "input", { bubbles: true })); return true; })()`);
          break;
        case "click":
          record.ok = await js(`(() => { const nodes = [...document.querySelectorAll(${JSON.stringify(step.selector)})]
            .filter(n => ${step.text ? `n.innerText.includes(${JSON.stringify(step.text)})` : "true"});
            if (!nodes.length || nodes[0].disabled) return false; nodes[0].click(); return true; })()`);
          if (step.wait) await wait(step.wait);
          break;
        case "waitFor":
          record.ok = await waitFor(step.selector, step.text, step.timeout ?? 15000);
          break;
        case "text":
          record.text = await js(`(document.querySelector(${JSON.stringify(step.selector ?? "body")})?.innerText ?? "").slice(0, ${step.max ?? 3000})`);
          break;
        case "dom":
          record.value = await js(step.code);
          break;
        case "state":
          record.state = options.connection.state();
          break;
        case "local":
          record.value = await options.local("GET", step.path);
          break;
        case "overlay":
          record.value = options.overlayStatus();
          break;
        case "screenshot":
          await wait(step.settle ?? 400);
          writeFileSync(join(directory, step.file), (await window.webContents.capturePage()).toPNG());
          record.file = step.file;
          break;
        case "resize":  // representative window sizes (test mode only)
          window.setContentSize(Number(step.width), Number(step.height));
          await wait(step.settle ?? 300);
          record.size = window.getContentSize();
          break;
        case "metrics":
          record.metrics = options.metrics().map(m => ({ type: m.type, memoryMB: Math.round(m.memory.workingSetSize / 1024), cpu: m.cpu.percentCPUUsage }));
          break;
        case "signal":
          writeFileSync(join(directory, "signal-" + step.signal), String(Date.now()));
          break;
        case "awaitFile": {
          const deadline = Date.now() + (step.timeout ?? 120000);
          while (!existsSync(join(directory, "go-" + step.signal)) && Date.now() < deadline) await wait(200);
          record.ok = existsSync(join(directory, "go-" + step.signal));
          break;
        }
        case "action":
          record.value = await options.connection[step.action as "reconnect"]?.apply(options.connection, (step.args ?? []) as []);
          break;
        case "wait":
          await wait(step.ms);
          break;
        case "reload":
          window.webContents.reload();
          await wait(step.wait ?? 2500);
          break;
        default:
          record.error = "unknown step";
      }
    } catch (error) {
      record.error = String((error as any)?.message ?? error).slice(0, 300);
    }
    record.ms = Date.now() - t0;
    results.push(record);
    save();
  }
  save();
}
