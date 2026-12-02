"""A provider's error is an answer, not a crash.

Up to 1.1.2 three places called `log_error_safe(body)` with one argument, and the
function takes a logger, an event name and an exception. Every error status from
OpenAI, and from any provider whose adapter lets `httpx.HTTPStatusError` through
(Anthropic's does), therefore raised a TypeError inside the handler that was meant
to turn it into a structured answer: the caller got a 500 and the audit row said
nothing, and an error in a stream never reached the log.

`safe_text` is what those places wanted: a body fit for a log line, cut short and
withheld whole when it looks like it carries a secret.
"""
import json
import secrets
from types import SimpleNamespace

import httpx
import pytest
import structlog
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import resources
from providers import provider_registry
from providers.base import ProviderHTTPError
from providers.openai_provider import OpenAIProvider
from security_utils import log_error_safe

MODEL = "gpt-4o-mini"


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _openai_key():
    return "sk-" + secrets.token_urlsafe(24)


# ----------------------------------------------------------------------------- the helper
def test_safe_text_cuts_a_long_body():
    from security_utils import safe_text
    assert safe_text("x" * 900, 500) == "x" * 500 + "... (truncated)"
    assert safe_text("short", 500) == "short"


@pytest.mark.parametrize("body", [
    '{"error": {"message": "Incorrect API key provided: sk-proj-abc123"}}',
    "Authorization: Basic Zm9vOmJhcg==",
    "Bearer abc.def.ghi was refused",
    "token=abc123",
])
def test_safe_text_withholds_a_body_that_carries_a_secret(body):
    from security_utils import safe_text
    out = safe_text(body)
    assert out == "[REDACTED ERROR MESSAGE - CONTAINS SECRETS]"
    assert "abc" not in out


@pytest.mark.parametrize("body", [
    "AUTHORIZATION: Basic Zm9vOmJhcg==", "x-API-Key: abc", "Api-Key abc", "BEARER abc", "Password=hunter2",
    "refused AIzaSyD1234567890abcdefghijklmnopqrstu",
])
def test_safe_text_does_not_depend_on_case_or_on_the_header_a_server_echoes(body):
    from security_utils import safe_text
    assert safe_text(body) == "[REDACTED ERROR MESSAGE - CONTAINS SECRETS]"


def test_safe_text_removes_the_key_a_request_was_sent_with_whatever_its_shape():
    from security_utils import safe_text
    key = "proof-" + secrets.token_urlsafe(18)  # no prefix the markers know
    out = safe_text("Incorrect API key provided: %s. Check your settings." % key, 500, scrub=(key,))
    assert key not in out and out == "Incorrect API key provided: [redacted]. Check your settings."
    assert safe_text("fine", 500, scrub=("", None)) == "fine"


def test_log_error_safe_and_safe_text_agree_on_what_a_secret_is():
    from security_utils import safe_text
    with structlog.testing.capture_logs() as logs:
        log_error_safe(structlog.get_logger(), "x_failed", ValueError("password=hunter2"))
    assert logs[0]["error_message"] == safe_text("password=hunter2")


# ----------------------------------------------------------------------------- the OpenAI adapter
@pytest.mark.asyncio
async def test_an_openai_error_status_is_a_structured_error_not_a_type_error():
    body = {"error": {"message": "You exceeded your current quota", "type": "insufficient_quota"}}

    def handler(request):
        return httpx.Response(429, json=body, headers={"x-request-id": "req_1"})

    with structlog.testing.capture_logs() as logs:
        async with _client(handler) as client:
            provider = OpenAIProvider(api_key=_openai_key(), http_client=client)
            with pytest.raises(ProviderHTTPError) as exc:
                await provider.complete(model=MODEL, messages=[{"role": "user", "content": "hi"}])
    assert exc.value.status_code == 429 and exc.value.provider == "openai"
    assert "quota" in exc.value.safe_body
    assert [l for l in logs if l["event"] == "openai_api_error"][0]["status_code"] == 429


@pytest.mark.asyncio
async def test_an_openai_error_that_echoes_a_key_is_withheld_from_the_log_and_the_error():
    key = _openai_key()

    def handler(request):
        return httpx.Response(401, json={"error": {"message": "Incorrect API key provided: " + key}})

    with structlog.testing.capture_logs() as logs:
        async with _client(handler) as client:
            provider = OpenAIProvider(api_key=key, http_client=client)
            with pytest.raises(ProviderHTTPError) as exc:
                await provider.complete(model=MODEL, messages=[{"role": "user", "content": "hi"}])
    assert exc.value.status_code == 401
    assert key not in exc.value.safe_body and key[:6] not in repr(logs)


@pytest.mark.asyncio
async def test_an_openai_compatible_server_that_echoes_a_key_of_any_shape_is_not_logged_with_it():
    key = "proof-" + secrets.token_urlsafe(18)  # a key an operator's own server issued

    def handler(request):
        return httpx.Response(401, json={"error": {"message": "invalid key " + key}})

    async def streamed():
        yield json.dumps({"error": {"message": "invalid key " + key}}).encode()

    def stream_handler(request):
        return httpx.Response(401, content=streamed())

    with structlog.testing.capture_logs() as logs:
        async with _client(handler) as client:
            with pytest.raises(ProviderHTTPError) as exc:
                await OpenAIProvider(api_key=key, http_client=client).complete(
                    model=MODEL, messages=[{"role": "user", "content": "hi"}])
        async with _client(stream_handler) as client:
            with pytest.raises(httpx.HTTPStatusError):
                [c async for c in OpenAIProvider(api_key=key, http_client=client).stream(
                    model=MODEL, messages=[{"role": "user", "content": "hi"}])]
    assert key not in exc.value.safe_body and "invalid key" in exc.value.safe_body
    assert key not in repr(logs) and [l["event"] for l in logs if "error" in l["event"]]


@pytest.mark.asyncio
async def test_an_openai_error_in_a_stream_is_logged_and_raised_as_the_status():
    async def body():
        yield json.dumps({"error": {"message": "slow down"}}).encode()

    def handler(request):
        # A streamed answer is not read until someone reads it, as on the wire.
        return httpx.Response(429, content=body(), headers={"x-request-id": "req_2"})

    with structlog.testing.capture_logs() as logs:
        async with _client(handler) as client:
            provider = OpenAIProvider(api_key=_openai_key(), http_client=client)
            with pytest.raises(httpx.HTTPStatusError) as exc:
                [c async for c in provider.stream(model=MODEL, messages=[{"role": "user", "content": "hi"}])]
    assert exc.value.response.status_code == 429
    (event,) = [l for l in logs if l["event"] == "openai_stream_error"]
    assert event["status_code"] == 429 and "slow down" in event["error_body"]


# ----------------------------------------------------------------------------- the request path
KEY = {
    "organization_id": "org-1", "project_id": "proj-1", "user_id": "user-1", "key_id": "key-1",
    "budget_limit": 0, "api_key": "oxy_live_test", "plan_tier": "free", "org_paused": False,
    "privacy_mode": "metadata_only", "dlp_mode": "block",
}


class Redis:
    async def incr(self, name):
        return 1

    def __getattr__(self, name):
        async def nothing(*args, **kwargs):
            return None
        return nothing


class Res:
    def __init__(self, status, data):
        self.status_code, self._data, self.text = status, data, json.dumps(data)

    def json(self):
        return self._data


class Upstream:
    """No provider key stored (the environment's is used); every call to the provider answers `status`."""

    def __init__(self, status, body):
        self.status, self.body, self.calls = status, body, []

    async def get(self, url, params=None, headers=None, timeout=None):
        return Res(200, [])

    async def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append(url)
        return httpx.Response(self.status, json=self.body, request=httpx.Request("POST", url))

    def stream(self, *args, **kwargs):  # pragma: no cover - the request path tests do not stream
        raise AssertionError("not used")


@pytest.fixture
def gateway(monkeypatch):
    from routes import proxy as p
    rows = []

    async def caller():
        return dict(KEY)

    async def record(**kwargs):
        rows.append(kwargs)

    async def org_status(org_id):
        return {"status": "active"}

    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(p, "get_user_and_key_from_api_key", lambda: caller())
    monkeypatch.setattr(p, "get_org_status", org_status)
    monkeypatch.setattr(p, "record_request", record)
    monkeypatch.setattr(resources, "redis", Redis())
    monkeypatch.setattr(resources, "supabase", None)
    # Other tests install providers by hand and leave them there; this one wants the real adapters.
    monkeypatch.setattr(provider_registry, "_provider_instances", {})
    app = FastAPI()
    app.include_router(p.router)

    def make(status, body):
        upstream = Upstream(status, body)
        monkeypatch.setattr(resources, "http_client", upstream)
        return SimpleNamespace(client=TestClient(app, raise_server_exceptions=False), rows=rows, upstream=upstream)
    return make


def _chat(client, model):
    return client.post("/v1/chat/completions", json={"model": model, "messages": [{"role": "user", "content": "hello"}]},
                       headers={"Authorization": "Bearer oxy_live_test"})


@pytest.mark.parametrize("model, env", [
    (MODEL, "OPENAI_API_KEY"),
    ("claude-3-5-haiku-20241022", "ANTHROPIC_API_KEY"),
])
@pytest.mark.parametrize("status", [401, 429, 500])
def test_a_provider_error_reaches_the_caller_as_its_own_status(gateway, monkeypatch, model, env, status):
    monkeypatch.setenv(env, "sk-proof-" + secrets.token_urlsafe(18))
    g = gateway(status, {"error": {"message": "refused"}})
    with structlog.testing.capture_logs() as logs:
        r = _chat(g.client, model)
    assert r.status_code == status, r.text
    error = r.json()["detail"]["error"]
    assert error["code"] == "PROVIDER_HTTP_ERROR" and error["provider"] in ("openai", "anthropic")
    assert [l for l in logs if l["event"] in ("provider_http_error", "provider_http_error_structured")]


@pytest.mark.parametrize("model, env", [
    (MODEL, "OPENAI_API_KEY"),
    ("claude-3-5-haiku-20241022", "ANTHROPIC_API_KEY"),
])
def test_the_request_path_does_not_log_the_key_a_provider_echoes(gateway, monkeypatch, model, env):
    key = "proof-" + secrets.token_urlsafe(18)
    monkeypatch.setenv(env, key)
    g = gateway(401, {"error": {"message": "invalid key " + key}})
    with structlog.testing.capture_logs() as logs:
        r = _chat(g.client, model)
    assert r.status_code == 401
    mine = [l for l in logs if l["event"] in ("provider_http_error", "provider_http_error_structured")]
    assert mine and key not in repr(mine)


# ----------------------------------------------------------------------------- the calls themselves
def test_every_log_error_safe_call_in_the_engine_passes_a_logger_an_event_and_an_exception():
    # The three that did not were found by reading the engine for the TypeError in the tests above;
    # this keeps a fourth from being written.
    import ast
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    wrong = []
    for path in root.rglob("*.py"):
        if "node_modules" in path.parts or ".venv" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call):
                f = node.func
                name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
                if name == "log_error_safe":
                    given = len(node.args) + sum(1 for k in node.keywords if k.arg in ("logger", "event", "exc"))
                    if given < 3:
                        wrong.append("%s:%d" % (path.relative_to(root), node.lineno))
    assert not wrong, "log_error_safe takes (logger, event, exc); called without them at " + ", ".join(wrong)
