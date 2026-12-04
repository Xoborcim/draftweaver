// Draft Buddy dataset (v1.0 K): the recovered 25,000-match Draftweaver snapshot, bundled read-only with the app.
// The main process decompresses it and checks its SHA-256 against the value recorded at recovery
// (RECOVERY-REPORT.md, draft/PROVENANCE.md) before the renderer may use it. Nothing is downloaded or collected.
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { gunzipSync } from "node:zlib";

export const DRAFT_DATASET_SHA256 = "bab18484a45c00a704f14dc442f85e9f5add4194f3a76aa596514ee761ff91f5";
export const DRAFT_DATASET_BYTES = 20_696_769;

export type DraftDataset = { ok: true; json: string; sha256: string } | { ok: false; error: string };

export function loadDraftDataset(path: string, expected = DRAFT_DATASET_SHA256): DraftDataset {
  let raw: Buffer;
  try {
    raw = gunzipSync(readFileSync(path), { maxOutputLength: 64 * 1024 * 1024 });
  } catch {
    return { ok: false, error: "The bundled draft dataset is missing or damaged. Reinstall Draftweaver." };
  }
  const sha256 = createHash("sha256").update(raw).digest("hex");
  if (sha256 !== expected) return { ok: false, error: "The bundled draft dataset failed its integrity check and was not loaded." };
  return { ok: true, json: raw.toString("utf8"), sha256 };
}
