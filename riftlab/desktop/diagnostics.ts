/** Connection diagnostics: turn transport and API failures into specific, actionable explanations.
 * Never includes tokens, passwords or response bodies; only error codes and the server's generic messages. */

export type ErrorKind =
  | "invalid_address" | "https_required" | "loopback_opt_in" | "tailscale_disconnected" | "unreachable" | "dns"
  | "timeout" | "tls" | "incompatible" | "not_riftlab" | "invalid_credentials" | "signed_out" | "session_expired"
  | "session_revoked" | "device_revoked" | "password_changed" | "account_suspended" | "membership_removed"
  | "forbidden" | "not_found" | "rate_limited" | "busy" | "server" | "invalid_request" | "conflict"
  | "password_change_required" | "unavailable" | "offline" | "cancelled" | "context_changed" | "no_data";

export type Diagnosis = { kind: ErrorKind; title: string; detail: string; hint?: string };

export type ErrorExtra = { status?: number; code?: string; reason?: string; retryAfter?: number; netCode?: string };

export class RemoteError extends Error {
  kind: ErrorKind;
  extra: ErrorExtra;
  constructor(kind: ErrorKind, message: string, extra: ErrorExtra = {}) {
    super(message);
    this.name = "RemoteError";
    this.kind = kind;
    this.extra = extra;
  }
}

/** Chromium network error names (Electron net.fetch) and Node/undici codes. */
export function classifyNetworkError(error: unknown, context: { tailnet: boolean; tailscaleUp?: boolean }): RemoteError {
  const text = String((error as any)?.message ?? error ?? "");
  const code = String((error as any)?.cause?.code ?? (error as any)?.code ?? "");
  const net = (text.match(/net::(ERR_[A-Z_]+)/) || [])[1] || code;
  if ((error as any)?.name === "AbortError" || /aborted|ERR_ABORTED/.test(text)) {
    return new RemoteError("cancelled", "The request was cancelled.", { netCode: net });
  }
  if (/REDIRECT|redirect/i.test(net + " " + text)) {
    return new RemoteError("server", "The server answered with a redirect, which Draftweaver refuses (tokens are only sent to the configured address).", { netCode: net });
  }
  if (/ERR_CERT|CERT_|SSL|ERR_SSL|SELF_SIGNED|UNABLE_TO_VERIFY|ERR_BAD_SSL|ERR_CERTIFICATE/i.test(net + " " + text)) {
    const reason = /DATE|EXPIRED/.test(net) ? "The certificate has expired or is not yet valid."
      : /COMMON_NAME|NAME_INVALID|ALTNAME|HOSTNAME/.test(net) ? "The certificate does not match the server address."
      : /AUTHORITY|SELF_SIGNED|UNABLE_TO_VERIFY|ISSUER/.test(net) ? "The certificate is not issued by a trusted authority."
      : "The certificate could not be verified.";
    return new RemoteError("tls", reason + " Draftweaver never connects without a valid certificate.", { netCode: net });
  }
  if (/TIMED_OUT|ETIMEDOUT|TimeoutError|timeout/i.test(net + " " + text)) {
    if (context.tailnet && context.tailscaleUp === false) return tailscaleDown(net);
    return new RemoteError("timeout", "The server did not answer in time.", { netCode: net });
  }
  if (/NAME_NOT_RESOLVED|ENOTFOUND|EAI_AGAIN|NAME_RESOLUTION/.test(net)) {
    if (context.tailnet && context.tailscaleUp === false) return tailscaleDown(net);
    return new RemoteError("dns", "The server name could not be resolved.", { netCode: net });
  }
  if (/CONNECTION_REFUSED|ECONNREFUSED|CONNECTION_RESET|ECONNRESET|ADDRESS_UNREACHABLE|EHOSTUNREACH|ENETUNREACH|INTERNET_DISCONNECTED|NETWORK_CHANGED|CONNECTION_CLOSED|EMPTY_RESPONSE|CONNECTION_FAILED|ERR_FAILED|fetch failed/i.test(net + " " + text)) {
    if (context.tailnet && context.tailscaleUp === false) return tailscaleDown(net);
    return new RemoteError("unreachable", "The server is not reachable.", { netCode: net });
  }
  return new RemoteError("unreachable", "The connection failed.", { netCode: net || undefined });
}

const tailscaleDown = (net: string) => new RemoteError("tailscale_disconnected",
  "This is a Tailscale address, and Tailscale does not appear to be connected on this PC.", { netCode: net });

/** Tailscale assigns addresses in 100.64.0.0/10. Used only to explain failures; never to configure Tailscale. */
export function tailscaleInterfaceUp(interfaces: Record<string, { address: string; family: string | number }[] | undefined>) {
  return Object.values(interfaces).some(list => (list ?? []).some(entry => {
    if (entry.family !== "IPv4" && entry.family !== 4) return false;
    const [a, b] = entry.address.split(".").map(Number);
    return a === 100 && b >= 64 && b <= 127;
  }));
}

/** Map an API error body ({"error": {"code", "message", "reason"}}) and status to a kind. */
export function classifyApiError(status: number, body: any, retryAfter?: number): RemoteError {
  const code = body?.error?.code as string | undefined;
  const reason = body?.error?.reason as string | undefined;
  const message = typeof body?.error?.message === "string" ? body.error.message : "The server refused the request.";
  const extra = { status, code, reason, retryAfter };
  if (status === 401 && code === "invalid_credentials") return new RemoteError("invalid_credentials", message, extra);
  if (status === 401) {
    const kind = ({ session_expired: "session_expired", device_revoked: "device_revoked", password_changed: "password_changed",
      refresh_replay: "session_revoked", session_revoked: "session_revoked", account_suspended: "account_suspended" } as Record<string, ErrorKind>)[reason ?? ""];
    return new RemoteError(kind ?? "signed_out", message, extra);
  }
  if (status === 403 && code === "password_change_required") return new RemoteError("password_change_required", message, extra);
  if (status === 403) return new RemoteError("forbidden", message, extra);
  if (status === 404 && code === "no_data") return new RemoteError("no_data", message, extra);
  if (status === 404) return new RemoteError("not_found", message, extra);
  // A route the app knows but the server lacks: the server runs an older Draftweaver version.
  if (status === 405) return new RemoteError("invalid_request",
    "The group server does not support this yet. Ask the server operator to update Draftweaver.", extra);
  if (status === 409) return new RemoteError("conflict", message, extra);
  if (status === 429) return new RemoteError("rate_limited", message, extra);
  if (status === 400 && code === "https_required") return new RemoteError("https_required", message, extra);
  if (status === 400 || status === 422) return new RemoteError("invalid_request", message, extra);
  if (status === 503) return new RemoteError("busy", message, extra);
  return new RemoteError("server", status >= 500 ? "The server had an internal problem." : message, extra);
}

export const DIAGNOSES: Record<string, Omit<Diagnosis, "kind">> = {
  invalid_address: { title: "Invalid server address", detail: "Check the address your group administrator gave you.", hint: "It looks like https://name.your-tailnet.ts.net" },
  https_required: { title: "HTTPS required", detail: "Draftweaver only connects to remote servers over HTTPS with a valid certificate." },
  loopback_opt_in: { title: "Unencrypted loopback is off", detail: "Plain HTTP is only allowed to this PC, and only after you enable it for development or an SSH tunnel." },
  tailscale_disconnected: { title: "Tailscale disconnected", detail: "The server uses a Tailscale address. Connect Tailscale on this PC, then reconnect.", hint: "Draftweaver does not install or configure Tailscale." },
  unreachable: { title: "Server unreachable", detail: "The address answered with no Draftweaver server, or the server is down.", hint: "Check that the server is running and that this PC can reach it." },
  dns: { title: "Server name not found", detail: "The server name could not be resolved.", hint: "Check the address, or your Tailscale MagicDNS connection." },
  timeout: { title: "Connection timed out", detail: "The server did not answer in time." },
  tls: { title: "Invalid certificate", detail: "The server's certificate could not be verified, so Draftweaver did not connect." },
  incompatible: { title: "Incompatible server", detail: "This server's API version is not supported by this Draftweaver desktop." },
  not_riftlab: { title: "Not a Draftweaver server", detail: "The address answered, but not as a Draftweaver server." },
  invalid_credentials: { title: "Sign-in failed", detail: "The user name or password is wrong." },
  signed_out: { title: "Signed out", detail: "Your session is no longer valid. Sign in again." },
  session_expired: { title: "Session expired", detail: "Your session reached its maximum age. Sign in again." },
  session_revoked: { title: "Session ended", detail: "This session was ended on the server (sign-out, or the session was used from another place). Sign in again." },
  device_revoked: { title: "Device revoked", detail: "This device was removed from your account. Sign in again to register it." },
  password_changed: { title: "Password changed", detail: "Your password was changed, which signs out every device. Sign in with the new password." },
  account_suspended: { title: "Account suspended", detail: "Your account is suspended. Contact your group administrator." },
  membership_removed: { title: "No longer a group member", detail: "You were removed from this group, or it no longer exists. Its data was cleared from this window." },
  offline: { title: "Server offline", detail: "The server cannot be reached right now." },
  unavailable: { title: "Not available when connected", detail: "This screen needs your local archive. Switch to standalone mode to use it." },
};

export function diagnose(error: { kind: ErrorKind; message?: string }): Diagnosis {
  const known = DIAGNOSES[error.kind];
  return known ? { kind: error.kind, ...known, detail: known.detail } : { kind: error.kind, title: "Request failed", detail: error.message ?? "" };
}
