/** Server address rules for the connected desktop (pure; unit-tested in Node).
 *
 * * HTTPS is required. Plain HTTP is accepted only for a loopback host (127.0.0.0/8, ::1, localhost) and only when
 *   the user explicitly allows an unencrypted loopback connection (local development or an SSH tunnel whose own
 *   encryption protects the hop). There is no other way to disable transport security.
 * * An address is an origin: no user name or password, no path, query or fragment. Tokens are only ever sent to
 *   this exact origin, and redirects are refused.
 * * Nothing here knows any real server: there is no default or hard-coded homelab address. */

export type AddressResult =
  | { ok: true; origin: string; host: string; loopback: boolean; insecure: boolean; tailnet: boolean }
  | { ok: false; code: "invalid_address" | "https_required" | "loopback_opt_in"; message: string };

const TAILNET_V4 = (host: string) => {
  const parts = host.split(".").map(Number);
  return parts.length === 4 && parts.every(n => Number.isInteger(n) && n >= 0 && n <= 255)
    && parts[0] === 100 && parts[1] >= 64 && parts[1] <= 127;
};

export function isLoopback(host: string) {
  const bare = host.replace(/^\[|\]$/g, "").toLowerCase();
  if (bare === "localhost" || bare === "::1") return true;
  const parts = bare.split(".");
  return parts.length === 4 && parts[0] === "127" && parts.every(p => /^\d{1,3}$/.test(p) && Number(p) <= 255);
}

export function isTailnetHost(host: string) {
  const bare = host.toLowerCase();
  return TAILNET_V4(bare) || bare.endsWith(".ts.net");
}

export function parseServerAddress(input: unknown, options: { allowLoopbackHttp?: boolean } = {}): AddressResult {
  const invalid = (message: string): AddressResult => ({ ok: false, code: "invalid_address", message });
  if (typeof input !== "string") return invalid("Enter the server address.");
  const text = input.trim();
  if (!text) return invalid("Enter the server address.");
  if (text.length > 255 || /[\s\\]/.test(text)) return invalid("The address contains spaces or invalid characters.");
  const withScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(text) ? text : "https://" + text;
  let url: URL;
  try { url = new URL(withScheme); } catch { return invalid("That is not a valid address. Example: https://riftlab.example.ts.net"); }
  if (url.protocol !== "https:" && url.protocol !== "http:") return invalid("Use an https:// address.");
  if (url.username || url.password) return invalid("Do not put a user name or password in the address.");
  if (url.search || url.hash || (url.pathname !== "/" && url.pathname !== "")) {
    return invalid("Enter only the server address, without a path (for example https://riftlab.example.ts.net).");
  }
  if (!url.hostname) return invalid("The address has no host name.");
  const loopback = isLoopback(url.hostname);
  if (url.protocol === "http:") {
    if (!loopback) return { ok: false, code: "https_required", message: "This server must be reached over HTTPS. Plain HTTP is only allowed to this PC (loopback) for development or an SSH tunnel." };
    if (!options.allowLoopbackHttp) return { ok: false, code: "loopback_opt_in", message: "Unencrypted loopback connections are off. Enable “Allow unencrypted loopback” only for local development or an SSH tunnel." };
  }
  return { ok: true, origin: url.origin, host: url.hostname, loopback, insecure: url.protocol === "http:", tailnet: isTailnetHost(url.hostname) };
}

/** Remote API paths the desktop may call. Anything else is refused before a request is made. */
export function safeApiPath(path: unknown): path is string {
  return typeof path === "string" && path.length <= 600 && path.startsWith("/v1/") && !path.includes("..")
    && !path.includes("\\") && !path.includes("//") && !/[\s#]/.test(path);
}
