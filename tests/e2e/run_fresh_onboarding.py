"""Fresh-server onboarding in the real Electron window.

A brand-new server database holds exactly one bootstrapped administrator (``admin``, group "Our group") and no
tracked League account, as right after ``riftlab-server auth bootstrap`` on a new host. The test then walks the
complete first-account onboarding through the real desktop:

1. admin signs in: group, role "admin" and the Administration tab are present with zero tracked accounts; analytics
   and Data sync explain that no account is tracked yet; Community lists the group;
2. admin requests the first tracked account (Name#TAG) and creates an invitation in Administration;
3. the server operator resolves the request (here ``operator.approve_request`` with a synthetic identifier, standing
   in for the worker's Riot lookup, which this test never contacts);
4. admin refreshes: the new account is selected, the role is unchanged;
5. a new member registers with the invitation: role "member", no Administration tab, /admin refused, admin API
   refused by the server; the member links their own Riot ID (not tracked yet) and claims the tracked account;
6. admin approves the claim in Administration; the operator resolves the member's own link, the admin approves it,
   and the member sees it as approved.

No dummy account is ever created: until step 3 the group has no account at all.

    .venv/Scripts/python.exe tests/e2e/run_fresh_onboarding.py [--out DIR]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from run_m4_electron import PROBE, ROOT, Server, connect_steps, electron, free_port, scan_secrets  # noqa: E402
from test_server_m3 import PASSWORD  # noqa: E402

from riftlab.server.auth import operator  # noqa: E402
from riftlab.server.auth.passwords import Hasher  # noqa: E402
from riftlab.server.db import Database, migrate, schema  # noqa: E402
from riftlab.server.fixtures import build, settings_for  # noqa: E402

FIRST = "First Player#TEST"
OWN = "Friend Main#TEST"   # the member's own account, linked by the member before the group tracks it
NAV = "[...document.querySelectorAll('.nav-item')].map(n => n.innerText.trim())"
STATE = "window.riftlab.connection().then(s => ({ group: s.group, role: s.role, selection: s.selection, accounts: s.accounts.length }))"
FORBIDDEN_CALL = """window.riftlab.remote('POST', '/v1/groups/' + encodeURIComponent(%s) + '/accounts',
  { riot_id: 'Sneaky Member#TEST', region: 'americas', platform: 'na1' }).then(r => r.ok === false ? r.error.kind : 'allowed')"""


def fresh_world(directory: Path):
    """A new server database with only the bootstrapped administrator, plus the desktop's own local archive."""
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True)
    database = Database(f"sqlite:///{(directory / 'server.sqlite3').as_posix()}")
    migrate.upgrade(database)
    result, _ = operator.bootstrap(database, group_name="Our group", username="admin", display_name="Admin",
                                   password=PASSWORD, hasher=Hasher(1))
    with database.read() as connection:
        counts = {name: connection.execute(schema.__dict__[name].select()).fetchall().__len__()
                  for name in ("auth_users", "auth_groups", "league_accounts", "group_league_accounts")}
    database.dispose()
    # The desktop's standalone side needs a local archive; it is local to the test PC and never reaches the server.
    local = directory / "local.sqlite3"
    assert build(local, matches=6, social=True)["valid"]
    (directory / "riftlab.toml").write_text(
        f'riot_id = "{settings_for(local).riot_id}"\ndatabase = "{local.as_posix()}"\n', encoding="utf-8")
    facts = {"group": result["group"], "password": PASSWORD, "username": "admin", "invitation": "",
             "archive": str(local), "config": str(directory / "riftlab.toml"), "initial_rows": counts}
    (directory / "world.json").write_text(json.dumps(facts, indent=2), encoding="utf-8")  # synthetic_server: skip setup
    return facts


def admin_first_session(facts, server_url):
    steps = [{"do": "waitFor", "selector": "[data-testid=first-launch]", "timeout": 30000},
             *connect_steps(facts, server_url, username="admin"),
             {"do": "dom", "name": "admin:state", "code": STATE},
             {"do": "text", "name": "admin:session", "selector": "[data-testid=session-info]"},
             {"do": "dom", "name": "admin:nav", "code": NAV},
             {"do": "text", "name": "admin:sidebar", "selector": "[data-testid=context-selectors]"},
             {"do": "screenshot", "file": "01-admin-signed-in.png"},
             {"do": "route", "path": "/account", "waitFor": "[data-testid=account-page]"},
             {"do": "text", "name": "admin:account", "selector": "[data-testid=account-page]"},
             {"do": "screenshot", "file": "02-account.png"},
             {"do": "route", "path": "/overview", "wait": 50},
             {"do": "dom", "name": "admin:overview", "code": PROBE},
             {"do": "screenshot", "file": "03-overview-no-account.png"},
             {"do": "route", "path": "/sync", "waitFor": "[data-testid=sync-go-admin]"},
             {"do": "text", "name": "admin:sync", "selector": "#content"},
             {"do": "route", "path": "/community", "waitFor": "[data-testid=community-page]", "timeout": 20000},
             {"do": "dom", "name": "admin:community", "code": PROBE},
             {"do": "screenshot", "file": "04-community.png"},
             {"do": "route", "name": "admin:admin-page", "path": "/admin", "waitFor": "[data-testid=admin-page]"},
             {"do": "screenshot", "file": "05-administration.png"},
             {"do": "click", "selector": "[data-testid=admin-tab-accounts]", "wait": 800},
             {"do": "fill", "selector": "[data-testid=track-riot-id]", "value": FIRST},
             {"do": "click", "name": "admin:track", "selector": "[data-testid=track-submit]"},
             {"do": "waitFor", "name": "admin:requested", "selector": "[data-testid=admin-page] td", "text": FIRST, "timeout": 15000},
             {"do": "text", "name": "admin:accounts-table", "selector": "[data-testid=admin-page]"},
             {"do": "dom", "name": "admin:state-after-request", "code": STATE},
             {"do": "screenshot", "file": "06-first-account-requested.png"},
             {"do": "click", "selector": "[data-testid=admin-tab-invitations]", "wait": 800},
             {"do": "fill", "selector": "[data-testid=invite-label]", "value": "First friend"},
             {"do": "click", "name": "admin:invite", "selector": "[data-testid=invite-create]"},
             {"do": "waitFor", "name": "admin:invite-code", "selector": "[data-testid=invite-code]", "timeout": 15000},
             {"do": "dom", "name": "admin:invitation", "code": "document.querySelector('[data-testid=invite-code]').innerText.trim()"},
             # The operator resolves the request on the server.
             {"do": "signal", "signal": "resolve"},
             {"do": "awaitFile", "name": "admin:resolved", "signal": "resolve"},
             {"do": "route", "path": "/connect", "waitFor": "[data-testid=session-info]"},
             {"do": "click", "name": "admin:refresh", "selector": "button", "text": "Refresh account", "wait": 2500},
             {"do": "dom", "name": "admin:state-after-resolve", "code": STATE},
             {"do": "dom", "name": "admin:nav-after", "code": NAV},
             {"do": "route", "path": "/overview", "wait": 50},
             {"do": "dom", "name": "admin:overview-after", "code": PROBE},
             {"do": "screenshot", "file": "07-first-account-tracked.png"}]
    return steps


def member_session(facts, server_url, invitation):
    return [{"do": "waitFor", "selector": "[data-testid=first-launch]", "timeout": 30000},
            *connect_steps(facts, server_url, username=None),
            {"do": "click", "selector": "[data-testid=tab-invite]"},
            {"do": "fill", "selector": "[data-testid=register-invitation]", "value": invitation},
            {"do": "fill", "selector": "[data-testid=register-username]", "value": "friend"},
            {"do": "fill", "selector": "[data-testid=register-display]", "value": "Friend"},
            {"do": "fill", "selector": "[data-testid=register-password]", "value": facts["password"]},
            {"do": "fill", "selector": "[data-testid=register-repeat]", "value": facts["password"]},
            {"do": "click", "name": "member:register", "selector": "[data-testid=register-submit]"},
            {"do": "waitFor", "name": "member:registered", "selector": "[data-testid=session-info]", "timeout": 30000},
            {"do": "dom", "name": "member:state", "code": STATE},
            {"do": "dom", "name": "member:nav", "code": NAV},
            {"do": "route", "path": "/admin", "wait": 50},
            {"do": "dom", "name": "member:admin", "code": PROBE},
            {"do": "screenshot", "file": "10-member-no-admin.png"},
            {"do": "dom", "name": "member:admin-api", "code": FORBIDDEN_CALL % json.dumps(facts["group"])},
            {"do": "route", "path": "/sync", "wait": 50},
            {"do": "dom", "name": "member:sync", "code": PROBE},
            {"do": "route", "path": "/account", "waitFor": "[data-testid=link-form]", "timeout": 20000},
            {"do": "fill", "selector": "[data-testid=link-riot-id]", "value": OWN},
            {"do": "click", "name": "member:link", "selector": "[data-testid=link-submit]", "wait": 1500},
            {"do": "waitFor", "name": "member:link-pending", "selector": "[data-testid=link-pending]", "timeout": 15000},
            {"do": "screenshot", "file": "10b-member-linked.png"},
            {"do": "route", "path": "/account", "waitFor": "[data-testid=claim-account]", "timeout": 20000},
            {"do": "dom", "name": "member:claim-options", "code": "[...document.querySelectorAll('[data-testid=claim-account] option')].map(o => o.text)"},
            {"do": "dom", "name": "member:pick", "code": """(() => { const s = document.querySelector('[data-testid=claim-account]');
              const o = [...s.options].find(o => o.text === %s); if (!o) return false;
              Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(s, o.value);
              s.dispatchEvent(new Event('change', { bubbles: true })); return true; })()""" % json.dumps(FIRST)},
            {"do": "click", "name": "member:claim", "selector": "[data-testid=claim-submit]", "wait": 1500},
            {"do": "waitFor", "name": "member:claimed", "selector": "[data-testid=ownership]", "timeout": 15000},
            {"do": "text", "name": "member:ownership", "selector": "[data-testid=ownership]"},
            {"do": "text", "name": "member:profile", "selector": "[data-testid=account-page]"},
            {"do": "screenshot", "file": "11-member-claimed.png"}]


def admin_approve_session(facts, server_url):
    return [{"do": "waitFor", "selector": "[data-testid=first-launch]", "timeout": 30000},
            *connect_steps(facts, server_url, username="admin"),
            {"do": "route", "path": "/admin", "waitFor": "[data-testid=admin-page]"},
            {"do": "click", "selector": "[data-testid=admin-tab-claims]", "wait": 800},
            {"do": "waitFor", "name": "admin2:claim-listed", "selector": "[data-testid=claim-approve]", "timeout": 15000},
            {"do": "click", "name": "admin2:approve", "selector": "[data-testid=claim-approve]", "wait": 1500},
            {"do": "text", "name": "admin2:claims", "selector": "[data-testid=admin-page]"},
            {"do": "screenshot", "file": "20-claim-approved.png"},
            {"do": "click", "selector": "[data-testid=admin-tab-accounts]", "wait": 800},
            {"do": "text", "name": "admin2:accounts-with-link", "selector": "[data-testid=admin-page]"},
            {"do": "signal", "signal": "resolve-own"},
            {"do": "awaitFile", "name": "admin2:own-resolved", "signal": "resolve-own"},
            {"do": "click", "selector": "[data-testid=admin-tab-claims]", "wait": 1200},
            {"do": "waitFor", "name": "admin2:own-claim-approvable", "selector": "[data-testid=claim-approve]", "timeout": 15000},
            {"do": "click", "name": "admin2:approve-own", "selector": "[data-testid=claim-approve]", "wait": 1500},
            {"do": "text", "name": "admin2:claims-final", "selector": "[data-testid=admin-page]"},
            {"do": "screenshot", "file": "20b-own-claim-approved.png"},
            {"do": "click", "selector": "[data-testid=admin-tab-members]", "wait": 800},
            {"do": "text", "name": "admin2:members", "selector": "[data-testid=admin-page]"},
            {"do": "route", "path": "/community", "waitFor": "[data-testid=member-card]", "timeout": 20000},
            {"do": "dom", "name": "admin2:community-cards", "code": "document.querySelectorAll('[data-testid=member-card]').length"},
            {"do": "dom", "name": "admin2:state", "code": STATE},
            {"do": "screenshot", "file": "21-community.png"}]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT / "tests" / "e2e" / "out" / "fresh")
    args = parser.parse_args()
    out = args.out.resolve()
    shutil.rmtree(out, ignore_errors=True)
    world = out / "world"
    facts = fresh_world(world)
    server = Server(world, free_port())
    server.start()
    database = Database(f"sqlite:///{(world / 'server.sqlite3').as_posix()}")
    report = {"initial_rows": facts["initial_rows"]}

    def resolve():
        a, ga = schema.league_accounts, schema.group_league_accounts
        with database.read() as connection:
            rows = connection.execute(a.select().with_only_columns(a.c.public_id, a.c.riot_id, ga.c.status)
                                      .select_from(ga.join(a, a.c.id == ga.c.account_id))).mappings().all()
        report["before_resolve"] = [dict(r) for r in rows]
        request = next(r for r in rows if r["riot_id"] == FIRST and r["status"] == "requested")
        report["resolved"] = operator.approve_request(database, group_ref=facts["group"], account_ref=request["public_id"],
                                                      puuid="SYNTHETIC-first-player", synthetic=True)
        return report["resolved"]

    try:
        report["admin"] = electron(out / "admin", admin_first_session(facts, server.url), out / "userdata-admin", facts,
                                   handlers={"resolve": resolve})
        results = {r["step"]: r for r in report["admin"]["results"]}
        invitation = results["admin:invitation"]["value"]
        facts["invitation"] = invitation
        report["member"] = electron(out / "member", member_session(facts, server.url, invitation), out / "userdata-member", facts)
        def resolve_own():
            a, ga = schema.league_accounts, schema.group_league_accounts
            with database.read() as connection:
                ref = connection.execute(a.select().with_only_columns(a.c.public_id).select_from(ga.join(a, a.c.id == ga.c.account_id))
                                         .where(a.c.riot_id == OWN, ga.c.status == "requested")).scalar()
            report["resolved_own"] = operator.approve_request(database, group_ref=facts["group"], account_ref=ref,
                                                              puuid="SYNTHETIC-friend-main", synthetic=True)
            return report["resolved_own"]

        report["admin2"] = electron(out / "admin2", admin_approve_session(facts, server.url), out / "userdata-admin2", facts,
                                    handlers={"resolve-own": resolve_own})
        report["member2"] = electron(out / "member2", [
            {"do": "waitFor", "selector": "[data-testid=first-launch]", "timeout": 30000},
            *connect_steps(facts, server.url, username="friend"),
            {"do": "route", "path": "/account", "waitFor": "[data-testid=ownership]", "timeout": 20000},
            {"do": "text", "name": "member2:accounts", "selector": "[data-testid=account-page]"},
            {"do": "dom", "name": "member2:pending", "code": "document.querySelectorAll('[data-testid=link-pending]').length"},
            {"do": "dom", "name": "member2:state", "code": STATE},
            {"do": "screenshot", "file": "30-member-own-account-approved.png"}], out / "userdata-member2", facts)
    finally:
        server.stop()
        database.dispose()
    report["secrets"] = {d.name: scan_secrets(d, facts) for d in out.glob("userdata-*")}
    (out / "report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    summary = {name: {"failed": [r["step"] for r in run["results"] if r.get("error") or r.get("ok") is False],
                      "errors": run["errors"][:5], "steps": len(run["results"])}
               for name, run in report.items() if isinstance(run, dict) and "results" in run}
    print(json.dumps({"initial_rows": facts["initial_rows"], **summary, "secrets": report["secrets"]}, indent=2))


if __name__ == "__main__":
    sys.exit(main())
