"""M3 HTTP routes. Validation, bounds and error mapping only: every permission decision is made in the services.

Endpoint inventory and permission matrix: docs/selfhosted/12-m3-operations.md. Request bodies, headers and query
strings are never logged; validation errors name fields but never echo submitted values (they may be passwords).
"""

from __future__ import annotations

from ipaddress import ip_address
import logging

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from riftlab.server.auth import AuthError, invalid_token
from riftlab.server.auth.groups import Access, GroupService
from riftlab.server.auth.ratelimit import RateLimited
from riftlab.server.auth.service import AuthService, Client, Principal
from riftlab.server.logs import event
from riftlab.server.community import Community
from riftlab.server.protected import MAX_LIMIT, MAX_OFFSET, DesktopViews, ProtectedAnalytics, filters

log = logging.getLogger("riftlab.api")
MAX_BODY = 16 * 1024


# ------------------------------------------------------------------------------------------------ request bodies
class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_max_length=256)


class Device(Body):
    label: str | None = Field(None, max_length=64)
    platform: str | None = Field(None, max_length=16)


class Login(Body):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)
    device: Device | None = None
    device_id: str | None = Field(None, max_length=32)


class Register(Body):
    invitation: str = Field(max_length=64)
    username: str = Field(max_length=64)
    display_name: str = Field(max_length=64)
    password: str = Field(max_length=256)
    device: Device | None = None


class Refresh(Body):
    refresh_token: str = Field(max_length=64)


class Profile(Body):
    display_name: str = Field(max_length=64)


class PasswordChange(Body):
    current_password: str = Field(max_length=256)
    new_password: str = Field(max_length=256)


class RevokeAll(Body):
    keep_current: bool = False


class Claim(Body):
    group: str = Field(max_length=32)
    account: str = Field(max_length=32)


class Sharing(Body):
    shared: bool


class Settings(Body):
    name: str | None = Field(None, max_length=64)
    invitation_ttl_hours: int | None = None
    max_members: int | None = None


class MemberChange(Body):
    role: str | None = Field(None, max_length=16)
    status: str | None = Field(None, max_length=16)


class InvitationRequest(Body):
    label: str | None = Field(None, max_length=64)
    ttl_hours: int | None = None


class OwnAccount(Body):
    group: str = Field(max_length=32)
    riot_id: str = Field(max_length=64)
    region: str = Field(max_length=16)
    platform: str = Field(max_length=8)


class AccountRequest(Body):
    riot_id: str = Field(max_length=64)
    region: str = Field(max_length=16)
    platform: str = Field(max_length=8)


class SyncSettings(Body):
    enabled: bool | None = None
    periodic: bool | None = None
    members_may_refresh: bool | None = None
    backfill_max_matches: int | None = Field(None, ge=0, le=5000)


class Backfill(Body):
    matches: int = Field(ge=1, le=5000)


class PostGame(Body):
    """What the desktop reports after a game: which of the caller's own accounts, and when. No telemetry, no LCU
    data, no Riot ID or PUUID (the server already knows the account)."""
    group: str = Field(max_length=32)
    account: str = Field(max_length=32)
    game_start_ms: int = Field(ge=1_500_000_000_000, le=4_000_000_000_000)
    duration_s: int | None = Field(None, ge=60, le=7200)
    champion_id: int | None = Field(None, ge=1, le=5000)
    queue_id: int | None = Field(None, ge=0, le=5000)


# ------------------------------------------------------------------------------------------------ plumbing
def error_response(status, code, message, *, retry_after=None, reason=None):
    headers = {}
    if retry_after:
        headers["Retry-After"] = str(int(retry_after))
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    body = {"code": code, "message": message}
    if reason:
        body["reason"] = reason
    return JSONResponse({"error": body}, status_code=status, headers=headers)


class TeamExplore(Body):
    members: list[str] = Field(min_length=5, max_length=9)
    queue: int = 440
    days: int | None = Field(None, ge=1, le=3650)
    weights: dict[str, float] | None = None


class BodyLimit:
    """ASGI middleware: reject request bodies over ``limit`` bytes (declared or streamed)."""

    def __init__(self, app, limit=MAX_BODY):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        declared = dict(scope.get("headers") or {}).get(b"content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > self.limit):
            return await error_response(413, "too_large", "The request body is too large.")(scope, receive, send)
        received = 0

        async def limited():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.limit:
                    raise _TooLarge()
            return message
        try:
            await self.app(scope, limited, send)
        except _TooLarge:
            await error_response(413, "too_large", "The request body is too large.")(scope, receive, send)


class _TooLarge(Exception):
    pass


def install(app, config, database, *, auth: AuthService, groups: GroupService, analytics: ProtectedAnalytics,
            sync=None):
    trusted = set(config.trusted_proxies)

    def client_address(request: Request):
        peer = request.client.host if request.client else "unknown"
        if peer in trusted:
            forwarded = [item.strip() for item in request.headers.get("x-forwarded-for", "").split(",") if item.strip()]
            if forwarded:
                try:
                    return str(ip_address(forwarded[-1]))
                except ValueError:
                    return peer
        return peer

    @app.middleware("http")
    async def transport(request, call_next):
        if config.require_https and not request.url.path in ("/v1/health", "/v1/ready"):
            peer = request.client.host if request.client else ""
            if peer not in trusted or request.headers.get("x-forwarded-proto", "").lower() != "https":
                return error_response(400, "https_required", "Use the HTTPS address of this server.")
        return await call_next(request)

    @app.exception_handler(AuthError)
    async def auth_error(_request, error: AuthError):
        return error_response(error.status, error.code, error.message, retry_after=error.retry_after,
                              reason=getattr(error, "reason", None))

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request, error: RequestValidationError):
        fields = sorted({".".join(str(part) for part in item.get("loc", ())[1:]) or "body" for item in error.errors()})
        return error_response(400, "invalid_request", "Invalid or missing fields: " + ", ".join(fields[:8]))

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_request, error: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(error.status_code, "error")
        message = {404: "Not found.", 405: "Method not allowed."}.get(error.status_code, "Request failed.")
        return error_response(error.status_code, code, message)

    @app.exception_handler(Exception)
    async def unexpected(_request, error: Exception):
        event(log, "unhandled API error", logging.ERROR, error=type(error).__name__)
        return error_response(500, "internal", "Internal error.")

    def client(request: Request) -> Client:
        return auth.client(client_address(request))

    def principal(request: Request) -> Principal:
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise AuthError(401, "unauthenticated", "Sign in first.")
        result = auth.authenticate(token.strip())
        try:
            with database.transaction() as connection:
                auth.limiter.hit(connection, "api_user", str(result.user_id))
        except RateLimited as error:
            raise AuthError(429, "rate_limited", "Too many requests. Try again shortly.",
                            retry_after=error.retry_after) from None
        return result

    def active(who: Principal = Depends(principal)) -> Principal:
        if who.must_change_password:
            raise AuthError(403, "password_change_required", "Change your password before continuing.")
        return who

    def access(who: Principal = Depends(active)) -> Access:
        return groups.access(who)

    v1 = APIRouter(prefix="/v1")

    # -------------------------------------------------------------------------------------------- auth
    @v1.post("/auth/register", status_code=201)
    def register(body: Register, request: Request):
        return auth.register(body.invitation, body.username, body.display_name, body.password,
                             body.device.model_dump() if body.device else None, client(request))

    @v1.post("/auth/login")
    def login(body: Login, request: Request):
        return auth.login(body.username, body.password, body.device.model_dump() if body.device else None,
                          client(request), device_ref=body.device_id)

    @v1.post("/auth/refresh")
    def refresh(body: Refresh, request: Request):
        return auth.refresh(body.refresh_token, client(request))

    @v1.post("/auth/logout", status_code=204)
    def logout(request: Request, who: Principal = Depends(principal)):
        auth.logout(who, client(request))
        return Response(status_code=204)

    # -------------------------------------------------------------------------------------------- me
    @v1.get("/me")
    def me(who: Principal = Depends(principal)):
        return auth.me(who)

    @v1.patch("/me")
    def update_me(body: Profile, who: Principal = Depends(active)):
        return auth.update_profile(who, body.display_name)

    @v1.post("/me/password")
    def change_password(body: PasswordChange, request: Request, who: Principal = Depends(principal)):
        return auth.change_password(who, body.current_password, body.new_password, client(request))

    @v1.get("/me/devices")
    def devices(who: Principal = Depends(active)):
        return {"devices": auth.devices(who)}

    @v1.delete("/me/devices/{device_id}", status_code=204)
    def revoke_device(device_id: str, request: Request, who: Principal = Depends(active)):
        auth.revoke_device(who, device_id, client(request))
        return Response(status_code=204)

    @v1.post("/me/devices/revoke-all")
    def revoke_all(body: RevokeAll, request: Request, who: Principal = Depends(active)):
        return auth.revoke_all(who, client(request), keep_current=body.keep_current)

    @v1.get("/me/accounts")
    def my_accounts(caller: Access = Depends(access)):
        return {"accounts": groups.my_accounts(caller)}

    @v1.post("/me/accounts", status_code=201)
    def claim(body: Claim, request: Request, caller: Access = Depends(access)):
        return groups.claim(caller, body.group, body.account, client(request))

    @v1.post("/me/accounts/link", status_code=201)
    def link_own(body: OwnAccount, request: Request, caller: Access = Depends(access)):
        return groups.link_own_account(caller, body.group, body.riot_id, body.region, body.platform, client(request))

    @v1.delete("/me/accounts/{claim_id}", status_code=204)
    def end_claim(claim_id: str, request: Request, caller: Access = Depends(access)):
        groups.end_claim(caller, claim_id, client(request))
        return Response(status_code=204)

    @v1.put("/me/accounts/{claim_id}/main", status_code=204)
    def set_main(claim_id: str, request: Request, caller: Access = Depends(access)):
        groups.set_main(caller, claim_id, client(request))
        return Response(status_code=204)

    @v1.put("/me/accounts/{claim_id}/sharing")
    def sharing(claim_id: str, body: Sharing, request: Request, caller: Access = Depends(access)):
        return groups.set_sharing(caller, claim_id, body.shared, client(request))

    # -------------------------------------------------------------------------------------------- groups
    @v1.get("/groups")
    def my_groups(caller: Access = Depends(access)):
        return {"groups": groups.my_groups(caller)}

    @v1.get("/groups/{group_id}")
    def group(group_id: str, caller: Access = Depends(access)):
        return groups.group(caller, group_id)

    @v1.patch("/groups/{group_id}")
    def update_group(group_id: str, body: Settings, request: Request, caller: Access = Depends(access)):
        return groups.update_settings(caller, group_id, body.model_dump(exclude_none=True), client(request))

    @v1.get("/groups/{group_id}/members")
    def members(group_id: str, caller: Access = Depends(access), limit: int = Query(100, ge=1, le=MAX_LIMIT),
                offset: int = Query(0, ge=0, le=MAX_OFFSET)):
        return {"members": groups.members(caller, group_id, limit=limit, offset=offset)}

    @v1.patch("/groups/{group_id}/members/{user_id}")
    def update_member(group_id: str, user_id: str, body: MemberChange, request: Request,
                      caller: Access = Depends(access)):
        return groups.update_member(caller, group_id, user_id, role=body.role, status=body.status, client=client(request))

    @v1.delete("/groups/{group_id}/members/{user_id}", status_code=204)
    def remove_member(group_id: str, user_id: str, request: Request, caller: Access = Depends(access)):
        groups.remove_member(caller, group_id, user_id, client(request))
        return Response(status_code=204)

    @v1.get("/groups/{group_id}/invitations")
    def invitations(group_id: str, caller: Access = Depends(access), limit: int = Query(50, ge=1, le=MAX_LIMIT),
                    offset: int = Query(0, ge=0, le=MAX_OFFSET)):
        return {"invitations": groups.invitations(caller, group_id, limit=limit, offset=offset)}

    @v1.post("/groups/{group_id}/invitations", status_code=201)
    def create_invitation(group_id: str, body: InvitationRequest, request: Request, caller: Access = Depends(access)):
        return groups.create_invitation(caller, group_id, body.label, client(request), ttl_hours=body.ttl_hours)

    @v1.delete("/groups/{group_id}/invitations/{invitation_id}", status_code=204)
    def revoke_invitation(group_id: str, invitation_id: str, request: Request, caller: Access = Depends(access)):
        groups.revoke_invitation(caller, group_id, invitation_id, client(request))
        return Response(status_code=204)

    @v1.get("/groups/{group_id}/accounts")
    def accounts(group_id: str, caller: Access = Depends(access)):
        return {"accounts": groups.accounts(caller, group_id)}

    @v1.post("/groups/{group_id}/accounts", status_code=201)
    def request_account(group_id: str, body: AccountRequest, request: Request, caller: Access = Depends(access)):
        return groups.request_account(caller, group_id, body.riot_id, body.region, body.platform, client(request))

    @v1.delete("/groups/{group_id}/accounts/{account_id}", status_code=204)
    def untrack(group_id: str, account_id: str, request: Request, caller: Access = Depends(access)):
        groups.untrack_account(caller, group_id, account_id, client(request))
        return Response(status_code=204)

    @v1.get("/groups/{group_id}/claims")
    def claims(group_id: str, caller: Access = Depends(access)):
        return {"claims": groups.claims(caller, group_id)}

    @v1.post("/groups/{group_id}/claims/{claim_id}/verify")
    def verify(group_id: str, claim_id: str, request: Request, caller: Access = Depends(access)):
        return groups.verify_claim(caller, group_id, claim_id, client(request))

    @v1.delete("/groups/{group_id}/claims/{claim_id}", status_code=204)
    def end_claim_admin(group_id: str, claim_id: str, request: Request, caller: Access = Depends(access)):
        groups.end_claim_as_admin(caller, group_id, claim_id, client(request))
        return Response(status_code=204)

    @v1.get("/groups/{group_id}/audit")
    def audit_log(group_id: str, caller: Access = Depends(access), limit: int = Query(50, ge=1, le=MAX_LIMIT),
                  before: int | None = Query(None, ge=1)):
        return {"events": groups.audit_events(caller, group_id, limit=limit, before=before)}

    @v1.get("/groups/{group_id}/sync-status")
    def sync_status(group_id: str, caller: Access = Depends(access)):
        result = groups.sync_status(caller, group_id)
        if sync is not None:
            result["collection"] = sync.mode()
        return result

    # -------------------------------------------------------------------------------------------- M5 synchronization
    if sync is not None:
        @v1.get("/groups/{group_id}/accounts/{account_id}/sync")
        def account_sync(group_id: str, account_id: str, caller: Access = Depends(access)):
            return sync.status(caller, group_id, account_id)

        @v1.post("/groups/{group_id}/accounts/{account_id}/sync/refresh", status_code=202)
        def account_refresh(group_id: str, account_id: str, request: Request, caller: Access = Depends(access)):
            return sync.refresh(caller, group_id, account_id, client(request))

        @v1.post("/groups/{group_id}/accounts/{account_id}/sync/backfill", status_code=202)
        def account_backfill(group_id: str, account_id: str, body: Backfill, request: Request,
                             caller: Access = Depends(access)):
            return sync.backfill(caller, group_id, account_id, body.matches, client(request))

        @v1.get("/groups/{group_id}/accounts/{account_id}/sync/settings")
        def account_sync_settings(group_id: str, account_id: str, caller: Access = Depends(access)):
            return sync.settings(caller, group_id, account_id)

        @v1.patch("/groups/{group_id}/accounts/{account_id}/sync/settings")
        def account_sync_update(group_id: str, account_id: str, body: SyncSettings, request: Request,
                                caller: Access = Depends(access)):
            return sync.update_settings(caller, group_id, account_id, body.model_dump(), client(request))

        @v1.get("/groups/{group_id}/sync/overview")
        def sync_overview(group_id: str, caller: Access = Depends(access)):
            return sync.overview(caller, group_id)

        @v1.post("/sync/post-game", status_code=202)
        def post_game(body: PostGame, request: Request, caller: Access = Depends(access)):
            return sync.post_game(caller, body.group, body.account, body.model_dump(), client(request))

        @v1.get("/sync/requests")
        def my_sync_requests(caller: Access = Depends(access), limit: int = Query(20, ge=1, le=50)):
            return {"requests": sync.my_requests(caller, limit=limit)}

        @v1.get("/sync/requests/{request_id}")
        def sync_request(request_id: str = Path(max_length=32), caller: Access = Depends(access)):
            return sync.request(caller, request_id)

        @v1.post("/sync/requests/{request_id}/cancel")
        def sync_cancel(request: Request, request_id: str = Path(max_length=32), caller: Access = Depends(access)):
            return sync.cancel(caller, request_id, client(request))

    # -------------------------------------------------------------------------------------------- analytics
    def analytics_filters(queue: int | None = Query(None), role: str | None = Query(None, max_length=16),
                          champion: str | None = Query(None, max_length=32),
                          patch: str | None = Query(None, max_length=8),
                          since_ms: int | None = Query(None), until_ms: int | None = Query(None)):
        return filters(queue, role, champion, patch, since_ms, until_ms)

    for name in ProtectedAnalytics.SECTIONS:
        def section_route(group_id: str, account_id: str, caller: Access = Depends(access),
                          params: dict = Depends(analytics_filters), _name=name):
            return analytics.section(caller, group_id, account_id, _name, params)
        v1.add_api_route(f"/groups/{{group_id}}/accounts/{{account_id}}/{name}", section_route, methods=["GET"],
                         name=f"analytics_{name}")

    @v1.get("/groups/{group_id}/accounts/{account_id}/matches")
    def matches(group_id: str, account_id: str, caller: Access = Depends(access),
                params: dict = Depends(analytics_filters), limit: int = Query(50, ge=1, le=MAX_LIMIT),
                offset: int = Query(0, ge=0, le=MAX_OFFSET)):
        return analytics.matches(caller, group_id, account_id, params, limit=limit, offset=offset)

    @v1.get("/groups/{group_id}/accounts/{account_id}/matches/{match_id}")
    def match(group_id: str, account_id: str, match_id: str, caller: Access = Depends(access)):
        return analytics.match(caller, group_id, account_id, match_id)

    @v1.get("/groups/{group_id}/accounts/{account_id}/matchups")
    def matchups(group_id: str, account_id: str, champion: str = Query(max_length=32),
                 caller: Access = Depends(access), params: dict = Depends(analytics_filters)):
        params.pop("champion", None)
        return analytics.matchups(caller, group_id, account_id, champion, params)

    @v1.get("/groups/{group_id}/accounts/{account_id}/duo")
    def duo(group_id: str, account_id: str, caller: Access = Depends(access), queue: int | None = Query(None),
            last: int | None = Query(None), days: int | None = Query(None), min_games: int = Query(5)):
        return analytics.duo(caller, group_id, account_id, queue=queue, last=last, days=days, min_games=min_games)

    @v1.get("/groups/{group_id}/accounts/{account_id}/team")
    def team(group_id: str, account_id: str, caller: Access = Depends(access), queue: int = Query(440),
             days: int | None = Query(None), member: str | None = Query(None, max_length=48)):
        return analytics.team(caller, group_id, account_id, queue=queue, days=days, member=member)

    @v1.get("/groups/{group_id}/accounts/{account_id}/ranks")
    def ranks(group_id: str, account_id: str, caller: Access = Depends(access),
              limit: int = Query(100, ge=1, le=MAX_LIMIT)):
        return analytics.ranks(caller, group_id, account_id, limit=limit)

    # ------------------------------------------------------------------------------- desktop views (M4)
    # The screens of the connected desktop: same functions as the standalone desktop, same authorization.
    views = DesktopViews(analytics)
    community = Community(analytics.database, views)

    @v1.get("/groups/{group_id}/community")
    def community_directory(group_id: str, caller: Access = Depends(access)):
        return community.directory(caller, group_id)
    base = "/groups/{group_id}/accounts/{account_id}/views"

    @v1.get(base + "/analytics")
    def view_analytics(group_id: str, account_id: str, caller: Access = Depends(access),
                       params: dict = Depends(analytics_filters)):
        return views.analytics(caller, group_id, account_id, params)

    @v1.get(base + "/explorer")
    def view_explorer(group_id: str, account_id: str, caller: Access = Depends(access),
                      params: dict = Depends(analytics_filters), result: str | None = Query(None, max_length=8),
                      teammate: str | None = Query(None, max_length=64),
                      teammate_champion: str | None = Query(None, max_length=32),
                      opponent_champion: str | None = Query(None, max_length=32),
                      q: str | None = Query(None, max_length=60), ids: str | None = Query(None, max_length=4400),
                      limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0, le=MAX_OFFSET)):
        return views.explorer(caller, group_id, account_id, params, result=result, teammate=teammate,
                              teammate_champion=teammate_champion, opponent_champion=opponent_champion, q=q, ids=ids,
                              offset=offset, limit=limit)

    @v1.get(base + "/matches/{match_id}")
    def view_match(group_id: str, account_id: str, match_id: str, caller: Access = Depends(access)):
        return views.match(caller, group_id, account_id, match_id)

    @v1.get(base + "/champions/{champion_name}")
    def view_champion(group_id: str, account_id: str, champion_name: str = Path(max_length=32),
                      caller: Access = Depends(access), params: dict = Depends(analytics_filters)):
        params.pop("champion", None)
        return views.champion(caller, group_id, account_id, champion_name, params)

    @v1.get(base + "/roles")
    def view_roles(group_id: str, account_id: str, caller: Access = Depends(access)):
        return views.roles(caller, group_id, account_id)

    @v1.get(base + "/matches/{match_id}/contribution")
    def view_contribution(group_id: str, account_id: str, match_id: str, caller: Access = Depends(access)):
        return views.contribution(caller, group_id, account_id, match_id)

    @v1.get(base + "/insights")
    def view_insights(group_id: str, account_id: str, caller: Access = Depends(access),
                      role: str | None = Query(None, max_length=16), queue: int | None = Query(None)):
        return views.insights(caller, group_id, account_id, role=role, queue=queue)

    @v1.get(base + "/records")
    def view_records(group_id: str, account_id: str, caller: Access = Depends(access),
                     role: str | None = Query(None, max_length=16), queue: int | None = Query(None)):
        return views.records(caller, group_id, account_id, role=role, queue=queue)

    @v1.get(base + "/sessions")
    def view_sessions(group_id: str, account_id: str, caller: Access = Depends(access), ranked: bool = Query(True)):
        return views.sessions(caller, group_id, account_id, ranked=ranked)

    @v1.get(base + "/activity")
    def view_activity(group_id: str, account_id: str, caller: Access = Depends(access)):
        return views.activity(caller, group_id, account_id)

    @v1.get(base + "/search")
    def view_search(group_id: str, account_id: str, caller: Access = Depends(access),
                    q: str = Query("", max_length=60)):
        return views.search(caller, group_id, account_id, q)

    @v1.get(base + "/status")
    def view_status(group_id: str, account_id: str, caller: Access = Depends(access)):
        return views.status(caller, group_id, account_id)

    @v1.get(base + "/team/members/{member}")
    def view_team_profile(group_id: str, account_id: str, member: str = Path(max_length=48),
                          caller: Access = Depends(access), queue: int = Query(420), days: int | None = Query(None),
                          mode: str = Query("all", max_length=8), cohort: str = Query("self", max_length=200)):
        return views.team_profile(caller, group_id, account_id, member, queue=queue, days=days, mode=mode,
                                  cohort=tuple(cohort.split(",")))

    @v1.get(base + "/team/pairs")
    def view_team_pairs(group_id: str, account_id: str, caller: Access = Depends(access),
                        left: str = Query(max_length=48), right: str = Query(max_length=48), queue: int = Query(440),
                        days: int | None = Query(None)):
        return views.team_pairs(caller, group_id, account_id, left, right, queue=queue, days=days)

    @v1.post(base + "/team/explore")
    def view_team_explore(group_id: str, account_id: str, body: TeamExplore, caller: Access = Depends(access)):
        return views.team_explore(caller, group_id, account_id, body.members, queue=body.queue, days=body.days,
                                  weights=body.weights)

    app.include_router(v1)
    return v1


__all__ = ["install", "BodyLimit", "invalid_token"]
