"""The database's error body stays out of the log unless the organization asked for debug_full.

PostgREST answers a failed write with the values of the row in its body: a duplicate key says
"Key (key_hash)=(<the key's hash>) already exists.", a duplicate profile "Key (email)=(<the address>)
already exists.". Up to 1.1.5 the engine wrote that body to the log in six places, in every privacy
mode: the dashboard's key creation (twice), its status check, the lookup of a provider's key, the
vault's decryption, and the sign-up's profile. A log line about a failed database call now says the
status, the error's code and the request id; the body only for an organization in privacy mode
debug_full while the operator's OXY_DEBUG_FULL_LOGS is on, and never when the call is not for an
organization (a sign-up).

Every test plants a canary in the body of the database's answer and looks for it in the log.
"""
import ast
import pathlib
import secrets

import httpx
import pytest
import structlog
from fastapi.testclient import TestClient

from core import resources

CANARY = "canary-" + secrets.token_hex(8)
REQUEST_ID = "req-4f2a9c"
CSRF = {"X-CSRF-Token": "t"}
COOKIES = {"csrf_token": "t"}
# (the operator's switch, the organization's mode) -> may the body be in the log
CONDITIONS = [
    pytest.param(False, "debug_full", False, id="switch-off-debug_full"),
    pytest.param(False, "metadata_only", False, id="switch-off-metadata_only"),
    pytest.param(True, "metadata_only", False, id="switch-on-metadata_only"),
    pytest.param(True, "zero_prompt_logging", False, id="switch-on-zero_prompt_logging"),
    pytest.param(True, "a-mode-nobody-defined", False, id="switch-on-unknown-mode"),
    pytest.param(True, "debug_full", True, id="switch-on-debug_full"),
]


def _answer(status=409, code="23505", details=None, request_id=REQUEST_ID, url="http://db/rest/v1/x"):
    body = {
        "code": code,
        "details": details or "Key (key_hash)=(%s) already exists." % CANARY,
        "hint": None,
        "message": 'duplicate key value violates unique constraint "api_keys_key_hash_key"',
    }
    headers = {"x-request-id": request_id} if request_id else {}
    return httpx.Response(status, json=body, headers=headers, request=httpx.Request("POST", url))


class Database:
    """A PostgREST that answers what it is told per (method, table) and the organization's mode."""

    def __init__(self, mode="metadata_only", answers=None):
        self.mode = mode
        self.answers = answers or {}
        self.calls = []

    def _respond(self, method, url, params=None):
        table = url.rsplit("/rest/v1/", 1)[-1]
        self.calls.append((method, table))
        if (method, table) in self.answers:
            return self.answers[(method, table)]
        if table == "organizations":
            return httpx.Response(200, json=[{"privacy_mode": self.mode}], request=httpx.Request(method, url))
        return httpx.Response(200, json=[], request=httpx.Request(method, url))

    async def get(self, url, params=None, headers=None, **kwargs):
        return self._respond("GET", url, params)

    async def post(self, url, headers=None, json=None, **kwargs):
        return self._respond("POST", url)

    def asked_for_the_mode(self):
        return ("GET", "organizations") in self.calls


def _set(monkeypatch, switch, db):
    monkeypatch.setattr(resources, "http_client", db)
    if switch:
        monkeypatch.setenv("OXY_DEBUG_FULL_LOGS", "true")
    else:
        monkeypatch.delenv("OXY_DEBUG_FULL_LOGS", raising=False)


# ----------------------------------------------------------------------------- the summary
def test_the_summary_is_the_status_the_code_and_the_request_id():
    from security_utils import database_error_summary
    summary = database_error_summary(_answer())
    assert summary == {"status_code": 409, "postgrest_code": "23505", "request_id": REQUEST_ID}
    assert CANARY not in repr(summary)


def test_a_code_or_a_request_id_that_is_text_is_not_in_the_summary():
    from security_utils import database_error_summary
    hostile = _answer(code="Key (email)=(%s) already exists" % CANARY, request_id="x " + CANARY)
    summary = database_error_summary(hostile)
    assert summary == {"status_code": 409}
    assert CANARY not in repr(summary)
    assert database_error_summary(httpx.Response(502, content=b"<html>bad gateway</html>")) == {"status_code": 502}


# ----------------------------------------------------------------------------- the gate
@pytest.mark.asyncio
@pytest.mark.parametrize("switch, mode, body_logged", CONDITIONS)
async def test_the_body_is_in_the_fields_only_for_debug_full_with_the_switch(monkeypatch, switch, mode, body_logged):
    from dependencies import db_error_log_fields
    db = Database(mode=mode)
    _set(monkeypatch, switch, db)
    fields = await db_error_log_fields(_answer(), "org-1")
    assert fields["status_code"] == 409 and fields["postgrest_code"] == "23505"
    assert (CANARY in fields.get("error_body", "")) is body_logged
    if not body_logged:
        assert CANARY not in repr(fields)


@pytest.mark.asyncio
async def test_with_the_switch_off_no_organization_mode_is_looked_up(monkeypatch):
    from dependencies import db_error_log_fields
    db = Database(mode="debug_full")
    _set(monkeypatch, False, db)
    await db_error_log_fields(_answer(), "org-1")
    assert not db.asked_for_the_mode()


@pytest.mark.asyncio
async def test_a_call_that_is_not_for_an_organization_never_logs_the_body(monkeypatch):
    from dependencies import db_error_log_fields
    db = Database(mode="debug_full")
    _set(monkeypatch, True, db)
    fields = await db_error_log_fields(_answer())
    assert "error_body" not in fields and CANARY not in repr(fields)


@pytest.mark.asyncio
async def test_a_mode_that_cannot_be_read_is_as_private_as_the_default(monkeypatch):
    from dependencies import db_error_log_fields
    db = Database(answers={("GET", "organizations"): httpx.Response(500, json={"message": CANARY}, request=httpx.Request("GET", "http://db/rest/v1/organizations"))})
    _set(monkeypatch, True, db)
    with structlog.testing.capture_logs() as logs:
        fields = await db_error_log_fields(_answer(), "org-1")
    assert "error_body" not in fields
    assert CANARY not in repr(fields)


# ----------------------------------------------------------------------------- the dashboard's routes
@pytest.fixture
def app(monkeypatch):
    import main
    from dependencies import get_current_user_id

    def build(db, switch):
        _set(monkeypatch, switch, db)
        monkeypatch.setattr(main.limiter, "enabled", False)

        async def permission(user_id, organization_id, required_role="developer"):
            return True

        async def orgs(user_id):
            return [{"organization_id": "org-1"}]

        monkeypatch.setattr(main, "check_organization_permission", permission)
        monkeypatch.setattr(main, "get_user_organizations", orgs)
        main.app.dependency_overrides[get_current_user_id] = lambda: "user-1"
        client = TestClient(main.app, base_url="http://localhost", raise_server_exceptions=False)
        client.cookies.update(COOKIES)
        return client

    yield build
    main.app.dependency_overrides.clear()


def _create_key(client):
    return client.post("/management/key", params={"projectId": "proj-1", "name": "k"}, headers=CSRF)


PROJECT = httpx.Response(200, json=[{"organization_id": "org-1"}], request=httpx.Request("GET", "http://db/rest/v1/projects"))


@pytest.mark.parametrize("switch, mode, body_logged", CONDITIONS)
def test_a_key_the_database_refuses_leaves_its_hash_out_of_the_log(app, switch, mode, body_logged):
    db = Database(mode=mode, answers={("GET", "projects"): PROJECT, ("POST", "api_keys"): _answer(409)})
    client = app(db, switch)
    with structlog.testing.capture_logs() as logs:
        r = _create_key(client)
    assert (CANARY in repr(logs)) is body_logged, "the key's hash is in the log, or the debug_full body is not"
    assert r.status_code == 500 and CANARY not in r.text
    (event,) = [l for l in logs if l["event"] == "supabase_key_create_error"]
    assert event["status_code"] == 409 and event["postgrest_code"] == "23505" and event["request_id"] == REQUEST_ID
    assert (CANARY in str(event.get("error_body"))) is body_logged


@pytest.mark.parametrize("switch, mode, body_logged", CONDITIONS)
def test_an_error_status_raised_while_a_key_is_made_is_logged_by_status_and_code(app, switch, mode, body_logged):
    # The project lookup fails: raise_for_status raises, and the handler for the error is the one that logged the body.
    refused = _answer(500, code="XX000", url="http://db/rest/v1/projects")
    db = Database(mode=mode, answers={("GET", "projects"): refused})
    client = app(db, switch)
    with structlog.testing.capture_logs() as logs:
        r = _create_key(client)
    assert CANARY not in repr(logs), "the database's error body is in the log"
    assert r.status_code == 500 and CANARY not in r.text
    (event,) = [l for l in logs if l["event"] == "key_create_http_error"]
    assert event["status_code"] == 500 and event["postgrest_code"] == "XX000"
    # The organization is not known yet at this point, so its mode cannot allow the body.
    assert "error_body" not in event


@pytest.mark.parametrize("switch, mode", [(False, "metadata_only"), (True, "metadata_only"), (True, "debug_full")])
def test_the_status_check_logs_the_status_and_the_code_not_the_body(app, switch, mode):
    refused = _answer(400, code="42501", url="http://db/rest/v1/profiles")
    db = Database(mode=mode, answers={("GET", "profiles"): refused})
    client = app(db, switch)
    with structlog.testing.capture_logs() as logs:
        client.get("/management/status")
    assert CANARY not in repr(logs), "the database's error body is in the log"
    (event,) = [l for l in logs if l["event"] == "management_status_http_error"]
    assert event["status_code"] == 400 and event["postgrest_code"] == "42501"


@pytest.mark.parametrize("switch, mode", [(False, "metadata_only"), (True, "metadata_only"), (True, "debug_full")])
def test_a_sign_up_the_database_refuses_leaves_the_email_out_of_the_log(app, switch, mode):
    details = "Key (email)=(%s@example.com) already exists." % CANARY
    db = Database(mode=mode, answers={
        ("GET", "profiles"): httpx.Response(200, json=[], request=httpx.Request("GET", "http://db/rest/v1/profiles")),
        ("POST", "profiles"): _answer(409, details=details, url="http://db/rest/v1/profiles"),
    })
    client = app(db, switch)
    body = {"full_name": "Pat Example", "email": "pat@example.com", "openai_key": "placeholder"}
    with structlog.testing.capture_logs() as logs:
        r = client.post("/management/onboard", json=body, headers=CSRF)
    # A sign-up has no organization yet: not even debug_full logs its body.
    assert CANARY not in repr(logs), "the sign-up's email is in the log"
    assert r.status_code == 500
    (event,) = [l for l in logs if l["event"] == "profile_creation_failed"]
    assert event["status_code"] == 409 and event["postgrest_code"] == "23505"


# ----------------------------------------------------------------------------- the provider key's lookup
@pytest.mark.asyncio
@pytest.mark.parametrize("switch, mode, body_logged", CONDITIONS)
@pytest.mark.parametrize("stage", ["providers", "vault"])
async def test_the_lookup_of_a_provider_key_logs_the_status_and_the_code_not_the_body(monkeypatch, stage, switch, mode, body_logged):
    from routes import proxy
    monkeypatch.setenv("OPENAI_API_KEY", "placeholder-environment-key")  # the fallback, so the lookup answers
    providers_ok = httpx.Response(200, json=[{"key_secret_id": "secret-1"}], request=httpx.Request("GET", "http://db/rest/v1/providers"))
    answers = {("GET", "providers"): _answer(500, code="XX000", url="http://db/rest/v1/providers")} if stage == "providers" else {
        ("GET", "providers"): providers_ok,
        ("POST", "rpc/fn_decrypt_provider_key"): _answer(400, code="22023", url="http://db/rest/v1/rpc/fn_decrypt_provider_key"),
    }
    db = Database(mode=mode, answers=answers)
    _set(monkeypatch, switch, db)
    event_name = "provider_key_fetch_error" if stage == "providers" else "vault_decryption_failed"
    with structlog.testing.capture_logs() as logs:
        await proxy.get_provider_api_key("org-1", "openai")
    assert (CANARY in repr(logs)) is body_logged, "the database's error body is in the log, or the debug_full one is not"
    (event,) = [l for l in logs if l["event"] == event_name]
    assert event["postgrest_code"] in ("XX000", "22023") and event["status_code"] in (500, 400)
    assert (CANARY in str(event.get("error_body"))) is body_logged


# ----------------------------------------------------------------------------- the check itself
def test_the_check_sees_a_canary_a_log_line_carries():
    with structlog.testing.capture_logs() as logs:
        structlog.get_logger().error("supabase_key_create_error", status_code=409, body=CANARY)
    assert CANARY in repr(logs)


def _reads_a_body(node):
    """`x.text`, `x.text[:n]`, `str(x.text)`, either side of a conditional: an answer's body read straight into a log line."""
    if isinstance(node, ast.Attribute):
        return node.attr == "text"
    if isinstance(node, ast.Subscript):
        return _reads_a_body(node.value)
    if isinstance(node, ast.IfExp):
        return _reads_a_body(node.body) or _reads_a_body(node.orelse)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "str" and node.args:
        return _reads_a_body(node.args[0])
    return False


# The e-mail senders' lines (SendGrid and Resend answer with text about a message, not rows of the database)
# are another class: they name the recipient already, and are left as they are.
MAIL_SENDERS = {"sendgrid_api_error", "sendgrid_budget_alert_error", "dunning_email_failed", "team_invite_email_failed"}


def test_no_log_line_in_the_engine_reads_the_databases_answer_by_hand():
    # The places that did (key creation, the status check, the provider key and the vault, the sign-up and
    # onboarding, the profile, the team's invitations, the dunning query) are found by this; the next one
    # would bring the leak back.
    root = pathlib.Path(__file__).resolve().parent.parent
    levels = {"error", "warning", "info", "debug", "exception", "critical"}
    offenders = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if rel.parts[0] in ("tests", ".venv", "node_modules"):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in levels:
                event = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) else None
                if event in MAIL_SENDERS:
                    continue
                for kw in node.keywords:
                    if kw.arg and _reads_a_body(kw.value):
                        offenders.append("%s:%d" % (rel, node.lineno))
    assert not offenders, "a response body is written into a log line by hand at " + ", ".join(offenders)


# ----------------------------------------------------------------------------- onboarding and the profile
def _onboard(client):
    body = {"full_name": "Pat Example", "email": "pat@example.com", "openai_key": "placeholder"}
    return client.post("/management/onboard", json=body, headers={**CSRF, "Authorization": "Bearer a-session-token"})


@pytest.mark.parametrize("switch, mode", [(False, "metadata_only"), (True, "metadata_only"), (True, "debug_full")])
@pytest.mark.parametrize("status, event_name", [(404, "onboard_rpc_not_found"), (400, "onboard_supabase_error")])
def test_the_onboarding_rpc_that_fails_is_logged_by_status_and_code(app, monkeypatch, switch, mode, status, event_name):
    import routes.auth as auth

    async def accepted(key):
        return True

    monkeypatch.setattr(auth, "validate_openai_key", accepted)
    profile = httpx.Response(200, json=[{"id": "user-1"}], request=httpx.Request("GET", "http://db/rest/v1/profiles"))
    refused = _answer(status, code="PGRST202" if status == 404 else "22P02",
                      details='invalid input syntax: "%s"' % CANARY, url="http://db/rest/v1/rpc/fn_onboard_user")
    db = Database(mode=mode, answers={("GET", "profiles"): profile, ("POST", "rpc/fn_onboard_user"): refused})
    client = app(db, switch)
    with structlog.testing.capture_logs() as logs:
        _onboard(client)
    # A new user has no organization: not even debug_full logs the body.
    assert CANARY not in repr(logs), "the database's error body is in the log"
    (event,) = [l for l in logs if l["event"] == event_name]
    assert event["status_code"] == status and "postgrest_code" in event
