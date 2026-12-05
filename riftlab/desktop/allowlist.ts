/** What the renderer may ask the main process for. Everything else is refused before any request is made. */

/** Renderer data contract (served locally or by the active provider). */
export const LOCAL_PATH = /^\/(?:health|settings|coverage|analytics|history|duo|team|sync|training|exports|matches|champions|players|search|activity|records|insights|roles|sessions|workspace|assets|derived|live)(?:[/?].*)?$/;

export function dataRequestAllowed(method: unknown, path: unknown): path is string {
  return (method === "GET" || method === "POST") && typeof path === "string" && path.length <= 2000
    && !path.includes("\\") && !path.includes("..") && LOCAL_PATH.test(path);
}

// Account and administration endpoints. Never /v1/auth/* (sign-in and refresh happen in the main process only),
// never analytics endpoints directly (those go through the provider), never anything outside /v1.
const ID = "[A-Za-z0-9_-]{1,48}";
const REMOTE_ALLOWED: [string, RegExp][] = [
  ["GET", /^\/v1\/me(?:\/devices|\/accounts)?$/], ["PATCH", /^\/v1\/me$/],
  ["DELETE", new RegExp("^/v1/me/devices/" + ID + "$")], ["POST", /^\/v1\/me\/devices\/revoke-all$/],
  ["POST", /^\/v1\/me\/accounts$/], ["POST", /^\/v1\/me\/accounts\/link$/], ["DELETE", new RegExp("^/v1/me/accounts/" + ID + "$")],
  ["PUT", new RegExp("^/v1/me/accounts/" + ID + "/(?:main|sharing)$")],
  ["GET", new RegExp("^/v1/groups/" + ID + "(?:/members|/invitations|/accounts|/claims|/sync-status)?$")],
  ["GET", new RegExp("^/v1/groups/" + ID + "/audit(?:\\?limit=\\d{1,3})?$")],
  ["GET", new RegExp("^/v1/groups/" + ID + "/accounts/" + ID + "/ranks$")],
  ["PATCH", new RegExp("^/v1/groups/" + ID + "(?:/members/" + ID + ")?$")],
  ["DELETE", new RegExp("^/v1/groups/" + ID + "/members/" + ID + "$")],
  ["POST", new RegExp("^/v1/groups/" + ID + "/(?:invitations|accounts)$")],
  ["DELETE", new RegExp("^/v1/groups/" + ID + "/(?:invitations|accounts|claims)/" + ID + "$")],
  ["POST", new RegExp("^/v1/groups/" + ID + "/claims/" + ID + "/verify$")],
  // M5 synchronization: status and refresh for accounts the server lets the caller see; administrators' controls
  // (backfill, settings, overview) are separate routes the server refuses to members. The post-game request is made
  // by the main process only and is not available to the renderer.
  ["GET", new RegExp("^/v1/groups/" + ID + "/accounts/" + ID + "/sync(?:/settings)?$")],
  ["POST", new RegExp("^/v1/groups/" + ID + "/accounts/" + ID + "/sync/(?:refresh|backfill)$")],
  ["PATCH", new RegExp("^/v1/groups/" + ID + "/accounts/" + ID + "/sync/settings$")],
  ["GET", new RegExp("^/v1/groups/" + ID + "/sync/overview$")],
  // v1.0 Community directory: group members' display cards (group-scoped, read-only).
  ["GET", new RegExp("^/v1/groups/" + ID + "/community$")],
  ["GET", /^\/v1\/sync\/requests(?:\?limit=\d{1,2})?$/],
  ["GET", new RegExp("^/v1/sync/requests/" + ID + "$")], ["POST", new RegExp("^/v1/sync/requests/" + ID + "/cancel$")],
];

export const remoteAllowed = (method: unknown, path: unknown) =>
  typeof method === "string" && typeof path === "string" && path.length <= 300 && REMOTE_ALLOWED.some(([m, p]) => m === method && p.test(path));
