/** Session vault: the refresh token for one server origin, encrypted with OS-backed protection.
 *
 * In the desktop, ``encrypt``/``decrypt`` are Electron ``safeStorage`` (Windows: DPAPI, bound to the signed-in Windows
 * user). The file holds only ciphertext plus non-secret identifiers. If OS encryption is unavailable the vault refuses
 * to persist and the session lasts only while the application runs. Nothing here is readable by the renderer. */

import { createHash } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";

export type Cipher = { available(): boolean; encrypt(plain: string): Buffer; decrypt(cipher: Buffer): string };
export type Stored = { refreshToken: string; userId: string | null; deviceId: string | null };

export const scopeKey = (origin: string) => createHash("sha256").update("riftlab-session\n" + origin).digest("hex").slice(0, 32);

export class SessionVault {
  private directory: string;
  private cipher: Cipher;
  constructor(directory: string, cipher: Cipher) {
    this.directory = directory;
    this.cipher = cipher;
  }

  get persistent() { return this.cipher.available(); }

  private file(origin: string) { return join(this.directory, scopeKey(origin) + ".session"); }

  save(origin: string, stored: Stored | null) {
    const path = this.file(origin);
    if (stored === null) { this.clear(origin); return false; }
    if (!this.cipher.available()) { this.clear(origin); return false; }
    mkdirSync(this.directory, { recursive: true });
    const record = { v: 1, origin, user_id: stored.userId, device_id: stored.deviceId,
      refresh: this.cipher.encrypt(stored.refreshToken).toString("base64") };
    const temporary = path + ".tmp";
    writeFileSync(temporary, JSON.stringify(record), { mode: 0o600 });
    renameSync(temporary, path);
    return true;
  }

  load(origin: string): Stored | null {
    const path = this.file(origin);
    if (!existsSync(path) || !this.cipher.available()) return null;
    try {
      const record = JSON.parse(readFileSync(path, "utf8"));
      if (record.v !== 1 || record.origin !== origin || typeof record.refresh !== "string") { this.clear(origin); return null; }
      const refreshToken = this.cipher.decrypt(Buffer.from(record.refresh, "base64"));
      if (!/^rlr_[A-Za-z0-9_-]{20,}$/.test(refreshToken)) { this.clear(origin); return null; }
      return { refreshToken, userId: record.user_id ?? null, deviceId: record.device_id ?? null };
    } catch {
      this.clear(origin);  // unreadable (other Windows user, corrupted): never retried, the user signs in again
      return null;
    }
  }

  clear(origin: string) {
    rmSync(this.file(origin), { force: true });
    rmSync(this.file(origin) + ".tmp", { force: true });
  }
}
