"""A recipient's address and the database's message stay out of the engine's log, and the database's message out of the caller's answer.

Two more places the same text reached a reader it was not for:

- The engine's four mail senders (SendGrid and Resend: payment failures, budget alerts, team invitations,
  dunning) and the SSO and invitation routes wrote the recipient's address to the log, and the senders wrote
  the mail service's refusal, which can echo it. A log line now carries the address masked ("p***@example.com":
  the first letter and the domain), and the service's body not at all, unless the operator turned on
  OXY_DEBUG_FULL_LOGS.
- The dashboard's status check and the onboarding call answered the caller with the database's own message
  ("Key (email)=(someone@example.com) already exists."). They answer with what failed, the HTTP status,
  PostgREST's error code and the request id, the tokens the log line has, so one finds the other.

Every test plants a canary, in the address or in the database's answer, and looks for it in the log and in the answer.
"""
import ast
import pathlib

import httpx
import pytest
import structlog

from core import resources
from tests.test_db_error_bodies_privacy import CANARY, CSRF, Database, _answer, _set, app  # noqa: F401  (the fixture)

ADDRESS = "%s@example.com" % CANARY
MASKED = "c***@example.com"


# ----------------------------------------------------------------------------- the helpers
@pytest.mark.parametrize("address, masked", [
    ("pat@example.com", "p***@example.com"),
    ("  Pat.Lee@Mail.Example.org ", "P***@Mail.Example.org"),
    ("a@b.co", "a***@b.co"),
    ("not-an-address", "[no address]"),
    ("@example.com", "[no address]"),
    ("pat@", "[no address]"),
    (None, "[no address]"),
    ("", "[no address]"),
])
def test_an_address_is_masked_to_its_first_letter_and_its_domain(address, masked):
    from security_utils import mask_email
    assert mask_email(address) == masked


def test_an_address_is_whole_in_the_log_only_with_the_operators_switch(monkeypatch):
    from security_utils import email_for_log
    monkeypatch.delenv("OXY_DEBUG_FULL_LOGS", raising=False)
    assert email_for_log(ADDRESS) == MASKED and CANARY not in email_for_log(ADDRESS)
    monkeypatch.setenv("OXY_DEBUG_FULL_LOGS", "true")
    assert email_for_log(ADDRESS) == ADDRESS
    assert email_for_log(None) == "[no address]"


def test_a_mail_services_refusal_is_its_status_and_the_body_only_with_the_switch(monkeypatch):
    from security_utils import mail_error_log_fields
    refusal = httpx.Response(400, json={"errors": [{"message": "invalid recipient " + ADDRESS}]})
    monkeypatch.delenv("OXY_DEBUG_FULL_LOGS", raising=False)
    assert mail_error_log_fields(refusal) == {"status_code": 400}
    monkeypatch.setenv("OXY_DEBUG_FULL_LOGS", "1")
    fields = mail_error_log_fields(refusal)
    assert fields["status_code"] == 400 and ADDRESS in fields["error_body"]


def test_the_sentence_a_caller_is_told_names_what_failed_and_not_what_the_database_said():
    from security_utils import database_error_detail
    detail = database_error_detail(_answer(409), "Database error")
    assert detail == "Database error (HTTP 409, code 23505, request id req-4f2a9c)"
    assert CANARY not in detail
    assert database_error_detail(httpx.Response(502, content=b"bad gateway"), "Database error") == "Database error (HTTP 502)"
    assert database_error_detail(_answer(400, code="Key (email)=(%s)" % CANARY, request_id=None), "Database error") == "Database error (HTTP 400)"


# ----------------------------------------------------------------------------- the mail senders
def _refusal(request=None):
    return httpx.Response(400, json={"errors": [{"message": "invalid recipient " + ADDRESS}]}, request=request or httpx.Request("POST", "http://mail/send"))


class Mail:
    """The mail service as a database-less client: every send is refused, with the address in the answer."""

    def __init__(self):
        self.sent = []

    async def post(self, url, headers=None, json=None, **kwargs):
        self.sent.append(json)
        return _refusal()


def _through_a_transport(monkeypatch):
    """Senders that open their own AsyncClient get one that talks to the refusing service."""
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: real(transport=httpx.MockTransport(lambda request: _refusal(request))))


async def _payment_failure(monkeypatch):
    from routes import billing
    monkeypatch.setenv("SENDGRID_API_KEY", "placeholder-sendgrid-key")
    monkeypatch.setattr(resources, "http_client", Mail())
    assert await billing.send_payment_failure_email(ADDRESS, "https://pay.example/invoice", 1500) is False


async def _budget_alert(monkeypatch):
    from decimal import Decimal
    from workers import budget_alerts
    monkeypatch.setenv("SENDGRID_API_KEY", "placeholder-sendgrid-key")
    monkeypatch.setattr(resources, "http_client", Mail())
    await budget_alerts.send_budget_alert_email(ADDRESS, "Pat", "Project", 95, Decimal("9.50"), Decimal("10"), 95.0)


async def _team_invite(monkeypatch):
    from routes import team
    monkeypatch.setattr(team, "RESEND_API_KEY", "placeholder-resend-key")
    monkeypatch.setattr(team, "EMAIL_ENABLED", True)
    _through_a_transport(monkeypatch)
    await team.send_team_invite_email(ADDRESS, "Org", "invite-token", "developer", "Pat")


async def _dunning(monkeypatch):
    from workers import dunning_emails
    _through_a_transport(monkeypatch)
    recipient = {"email": ADDRESS, "full_name": "Pat", "plan_tier": "team", "amount_cents": 1500, "last4": "4242"}
    template = sorted(dunning_emails.TEMPLATE_DIR.glob("*.html"))[0].name
    assert await dunning_emails.send_dunning_email(recipient, template, 3) is False


SENDERS = [_payment_failure, _budget_alert, _team_invite, _dunning]


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", SENDERS, ids=lambda s: s.__name__.strip("_"))
async def test_a_refused_mail_leaves_the_recipient_and_the_answer_out_of_the_log(monkeypatch, sender):
    monkeypatch.delenv("OXY_DEBUG_FULL_LOGS", raising=False)
    with structlog.testing.capture_logs() as logs:
        await sender(monkeypatch)
    assert CANARY not in repr(logs), "the recipient's address, or the service's answer, is in the log"
    refusals = [l for l in logs if l.get("status_code") == 400]
    assert refusals, "the refusal left no line that says its status"
    assert all("error_body" not in l for l in refusals)
    assert any(MASKED in repr(l) for l in logs), "the line does not say whom the mail was for, even masked"


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", SENDERS, ids=lambda s: s.__name__.strip("_"))
async def test_with_the_operators_switch_the_log_has_the_address_and_the_answer(monkeypatch, sender):
    monkeypatch.setenv("OXY_DEBUG_FULL_LOGS", "true")
    with structlog.testing.capture_logs() as logs:
        await sender(monkeypatch)
    assert ADDRESS in repr(logs)
    assert any(ADDRESS in str(l.get("error_body")) for l in logs)


# ----------------------------------------------------------------------------- the callers' answers
@pytest.mark.parametrize("switch, mode", [(False, "metadata_only"), (True, "metadata_only"), (True, "debug_full")])
def test_the_status_check_does_not_tell_the_caller_what_the_database_said(app, switch, mode):
    refused = _answer(400, code="42501", details="Key (email)=(%s) already exists." % ADDRESS, url="http://db/rest/v1/profiles")
    db = Database(mode=mode, answers={("GET", "profiles"): refused})
    client = app(db, switch)
    with structlog.testing.capture_logs() as logs:
        r = client.get("/management/status")
    assert CANARY not in r.text, "the database's message is in the caller's answer"
    assert CANARY not in repr(logs)
    assert r.status_code == 400
    assert r.json()["detail"] == "Database query failed (HTTP 400, code 42501, request id req-4f2a9c)"


@pytest.mark.parametrize("switch, mode", [(False, "metadata_only"), (True, "debug_full")])
def test_onboarding_does_not_tell_the_caller_what_the_database_said(app, monkeypatch, switch, mode):
    import routes.auth as auth

    async def accepted(key):
        return True

    monkeypatch.setattr(auth, "validate_openai_key", accepted)
    profile = httpx.Response(200, json=[{"id": "user-1"}], request=httpx.Request("GET", "http://db/rest/v1/profiles"))
    refused = _answer(400, code="22P02", details='invalid input syntax: "%s"' % CANARY, url="http://db/rest/v1/rpc/fn_onboard_user")
    db = Database(mode=mode, answers={("GET", "profiles"): profile, ("POST", "rpc/fn_onboard_user"): refused})
    client = app(db, switch)
    body = {"full_name": "Pat Example", "email": "pat@example.com", "openai_key": "placeholder"}
    with structlog.testing.capture_logs() as logs:
        r = client.post("/management/onboard", json=body, headers={**CSRF, "Authorization": "Bearer a-session-token"})
    assert CANARY not in r.text, "the database's message is in the caller's answer"
    assert CANARY not in repr(logs)
    assert r.status_code == 500
    assert r.json()["detail"] == "Database error (HTTP 400, code 22P02, request id req-4f2a9c)"


# ----------------------------------------------------------------------------- the check itself
ADDRESS_KEYWORDS = {"email", "recipient", "invited_email", "to_email", "user_email", "recipient_email"}


def test_no_log_line_in_the_engine_carries_an_address_that_is_not_masked():
    # The places that did are found by this; a new log line with an address in it fails here.
    root = pathlib.Path(__file__).resolve().parent.parent
    levels = {"error", "warning", "info", "debug", "exception", "critical"}
    offenders = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if rel.parts[0] in ("tests", ".venv", "node_modules"):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in levels:
                for kw in node.keywords:
                    if kw.arg in ADDRESS_KEYWORDS:
                        v = kw.value
                        masked = isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id in ("email_for_log", "get_email_fingerprint")
                        if not masked:
                            offenders.append("%s:%d" % (rel, node.lineno))
    assert not offenders, "an address is written into a log line unmasked at " + ", ".join(offenders)

