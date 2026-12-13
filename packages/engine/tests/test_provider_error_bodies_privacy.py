"""A provider's error body stays out of the log unless the organization asked for debug_full.

An error answer from a provider is free text, and some providers echo a part of the request in it
("messages.0.content is not valid: <the text that was sent>"). Up to 1.1.4 the Anthropic adapter wrote
the first 500 characters of that body to the log in every privacy mode, without redaction, and the
request path wrote it again for any adapter whose error it caught; the OpenAI and Google adapters
wrote it too. `docs/security/privacy-modes.md` promises no prompt or response text in
`zero_prompt_logging` and `metadata_only`.

Every test plants a canary in the provider's answer. The log may say the status and a redacted
message; the canary may not appear in any log line, nor in the message of the exception that carries
the error on. `debug_full` with `OXY_DEBUG_FULL_LOGS` on is the one place the body may be logged, and it
is checked too, so the rule is not a body that disappears everywhere.
"""
import json
import secrets

import httpx
import pytest
import structlog

from providers import provider_registry
from providers.anthropic_provider import AnthropicProvider
from providers.base import ProviderHTTPError
from providers.google_provider import GoogleProvider
from providers.openai_provider import OpenAIProvider
from tests.test_provider_error_path import KEY, gateway  # noqa: F401  (the request path fixture)
from tests.test_provider_error_path import _chat

CANARY = "canary-" + secrets.token_hex(8)
MESSAGES = [{"role": "user", "content": "hi"}]
PRIVATE_MODES = [None, "metadata_only", "zero_prompt_logging", "a-mode-nobody-defined"]

CLAUDE = "claude-3-5-haiku-20241022"
GPT = "gpt-4o-mini"
GEMINI = "gemini-1.5-flash"


def _key(prefix="proof-"):
    return prefix + secrets.token_hex(12)


def _google_key():
    return "AIza" + secrets.token_urlsafe(27)[:35]


def _echoing_body():
    return {"error": {"type": "invalid_request_error", "message": "messages.0.content is not valid: " + CANARY}}


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _streamed(body):
    """An answer that is not read until someone reads it, as on the wire."""
    async def chunks():
        yield json.dumps(body).encode()
    return chunks()


def _assert_clean(logs, *carriers):
    """The canary is in no log line and in none of the exceptions' messages."""
    assert CANARY not in repr(logs), "a provider's error body reached the log"
    for carrier in carriers:
        assert CANARY not in str(carrier) and CANARY not in repr(carrier)


# ----------------------------------------------------------------------------- the scenarios
# Each plants the canary in what the provider answers and returns the exception it raised.
async def anthropic_complete(mode):
    with_status = lambda request: httpx.Response(400, json=_echoing_body())
    async with _client(with_status) as client:
        provider = AnthropicProvider(api_key=_key(), http_client=client)
        provider.privacy_mode = mode
        with pytest.raises(httpx.HTTPStatusError) as exc:
            await provider.complete(model=CLAUDE, messages=MESSAGES)
    return exc.value


async def anthropic_stream_status(mode):
    handler = lambda request: httpx.Response(400, content=_streamed(_echoing_body()))
    async with _client(handler) as client:
        provider = AnthropicProvider(api_key=_key(), http_client=client)
        provider.privacy_mode = mode
        with pytest.raises(httpx.HTTPStatusError) as exc:
            [c async for c in provider.stream(model=CLAUDE, messages=MESSAGES)]
    return exc.value


async def anthropic_stream_error_event(mode):
    event = {"type": "error", "error": {"type": "overloaded_error", "message": "could not read: " + CANARY}}
    content = ("event: error\ndata: %s\n\n" % json.dumps(event)).encode()
    handler = lambda request: httpx.Response(200, content=content, headers={"content-type": "text/event-stream"})
    async with _client(handler) as client:
        provider = AnthropicProvider(api_key=_key(), http_client=client)
        provider.privacy_mode = mode
        with pytest.raises(Exception) as exc:
            [c async for c in provider.stream(model=CLAUDE, messages=MESSAGES)]
    return exc.value


async def anthropic_stream_unreadable_line(mode):
    stop = {"type": "message_stop"}
    content = ("data: {not json: %s\n\ndata: %s\n\n" % (CANARY, json.dumps(stop))).encode()
    handler = lambda request: httpx.Response(200, content=content, headers={"content-type": "text/event-stream"})
    async with _client(handler) as client:
        provider = AnthropicProvider(api_key=_key(), http_client=client)
        provider.privacy_mode = mode
        chunks = [c async for c in provider.stream(model=CLAUDE, messages=MESSAGES)]
    assert chunks, "the stream went on past the line it could not read"
    return None


async def openai_complete(mode):
    handler = lambda request: httpx.Response(400, json=_echoing_body())
    async with _client(handler) as client:
        provider = OpenAIProvider(api_key=_key(), http_client=client)
        provider.privacy_mode = mode
        with pytest.raises(ProviderHTTPError) as exc:
            await provider.complete(model=GPT, messages=MESSAGES)
    return exc.value


async def openai_stream(mode):
    handler = lambda request: httpx.Response(400, content=_streamed(_echoing_body()))
    async with _client(handler) as client:
        provider = OpenAIProvider(api_key=_key(), http_client=client)
        provider.privacy_mode = mode
        with pytest.raises(httpx.HTTPStatusError) as exc:
            [c async for c in provider.stream(model=GPT, messages=MESSAGES)]
    return exc.value


async def google_complete(mode):
    handler = lambda request: httpx.Response(400, json=_echoing_body())
    async with _client(handler) as client:
        provider = GoogleProvider(api_key=_google_key(), http_client=client)
        provider.privacy_mode = mode
        with pytest.raises(ProviderHTTPError) as exc:
            await provider.complete(model=GEMINI, messages=MESSAGES)
    return exc.value


async def google_stream(mode):
    handler = lambda request: httpx.Response(400, json=_echoing_body())
    async with _client(handler) as client:
        provider = GoogleProvider(api_key=_google_key(), http_client=client)
        provider.privacy_mode = mode
        with pytest.raises(ProviderHTTPError) as exc:
            [c async for c in provider.stream(model=GEMINI, messages=MESSAGES)]
    return exc.value


# The scenarios in which an HTTP error status comes back, so a log line names that status and,
# in debug_full, the body.
STATUS_SCENARIOS = [anthropic_complete, anthropic_stream_status, openai_complete, openai_stream,
                    google_complete, google_stream]
ALL_SCENARIOS = STATUS_SCENARIOS + [anthropic_stream_error_event, anthropic_stream_unreadable_line]


# ----------------------------------------------------------------------------- the adapters
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", PRIVATE_MODES)
@pytest.mark.parametrize("scenario", ALL_SCENARIOS, ids=lambda s: s.__name__)
async def test_a_provider_error_body_is_not_logged_in_a_private_mode(scenario, mode, monkeypatch):
    monkeypatch.delenv("OXY_DEBUG_FULL_LOGS", raising=False)
    with structlog.testing.capture_logs() as logs:
        carried = await scenario(mode)
    _assert_clean(logs, carried)


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ALL_SCENARIOS, ids=lambda s: s.__name__)
async def test_debug_full_without_the_operators_switch_is_as_private_as_the_rest(scenario, monkeypatch):
    # debug_full is a request of the organization; text in a log needs the operator's say-so too.
    monkeypatch.delenv("OXY_DEBUG_FULL_LOGS", raising=False)
    with structlog.testing.capture_logs() as logs:
        carried = await scenario("debug_full")
    _assert_clean(logs, carried)


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", STATUS_SCENARIOS, ids=lambda s: s.__name__)
async def test_the_log_names_the_status_and_a_redacted_message_instead(scenario, monkeypatch):
    monkeypatch.delenv("OXY_DEBUG_FULL_LOGS", raising=False)
    with structlog.testing.capture_logs() as logs:
        await scenario("metadata_only")
    named = [l for l in logs if l.get("status_code") == 400]
    assert named, "the error left no line that says what the provider answered"
    assert all("error_body" not in l for l in named)
    assert any(l.get("error_message") for l in named), "no message, redacted or not"


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", STATUS_SCENARIOS, ids=lambda s: s.__name__)
async def test_debug_full_with_the_operators_switch_logs_the_body_for_troubleshooting(scenario, monkeypatch):
    monkeypatch.setenv("OXY_DEBUG_FULL_LOGS", "true")
    with structlog.testing.capture_logs() as logs:
        await scenario("debug_full")
    assert any(CANARY in str(l.get("error_body")) for l in logs), "the one mode that may log the body did not"


@pytest.mark.asyncio
async def test_debug_full_still_removes_the_providers_key_from_the_body(monkeypatch):
    monkeypatch.setenv("OXY_DEBUG_FULL_LOGS", "1")
    key = _key()
    handler = lambda request: httpx.Response(401, json={"error": {"message": "refused " + key + " " + CANARY}})
    with structlog.testing.capture_logs() as logs:
        async with _client(handler) as client:
            provider = AnthropicProvider(api_key=key, http_client=client)
            provider.privacy_mode = "debug_full"
            with pytest.raises(httpx.HTTPStatusError):
                await provider.complete(model=CLAUDE, messages=MESSAGES)
    assert key not in repr(logs)


@pytest.mark.asyncio
async def test_an_error_in_an_anthropic_stream_is_the_status_not_a_second_error():
    # The adapter read the error's body after the stream had closed, which raises a different
    # error; the status was never logged and the caller got the wrong exception.
    with structlog.testing.capture_logs() as logs:
        exc = await anthropic_stream_status("metadata_only")
    assert exc.response.status_code == 400
    assert any(l["event"] == "anthropic_stream_error" and l["status_code"] == 400 for l in logs)


# ----------------------------------------------------------------------------- the request path
@pytest.mark.parametrize("mode", ["metadata_only", "zero_prompt_logging"])
@pytest.mark.parametrize("model, env, key", [
    (CLAUDE, "ANTHROPIC_API_KEY", _key()),
    (GPT, "OPENAI_API_KEY", _key("sk-proof-")),
    (GEMINI, "GOOGLE_API_KEY", _google_key()),
], ids=["anthropic", "openai", "google"])
def test_the_request_path_logs_no_error_body_in_a_private_mode(gateway, monkeypatch, model, env, key, mode):
    monkeypatch.setitem(KEY, "privacy_mode", mode)
    monkeypatch.delenv("OXY_DEBUG_FULL_LOGS", raising=False)
    monkeypatch.setenv(env, key)
    g = gateway(400, _echoing_body())
    with structlog.testing.capture_logs() as logs:
        r = _chat(g.client, model)
    assert r.status_code == 400, r.text
    assert CANARY not in r.text, "the caller is not told what the provider echoed either"
    named = [l for l in logs if l["event"] in ("provider_http_error", "provider_http_error_structured")]
    assert named and named[0]["status_code"] == 400
    _assert_clean(logs)


@pytest.mark.parametrize("model, env, key", [
    (CLAUDE, "ANTHROPIC_API_KEY", _key()),
    (GPT, "OPENAI_API_KEY", _key("sk-proof-")),
], ids=["anthropic", "openai"])
def test_the_request_path_logs_the_body_only_in_debug_full_with_the_switch(gateway, monkeypatch, model, env, key):
    monkeypatch.setitem(KEY, "privacy_mode", "debug_full")
    monkeypatch.setenv("OXY_DEBUG_FULL_LOGS", "true")
    monkeypatch.setenv(env, key)
    g = gateway(400, _echoing_body())
    with structlog.testing.capture_logs() as logs:
        r = _chat(g.client, model)
    assert r.status_code == 400
    assert any(CANARY in str(l.get("error_body")) for l in logs)
    assert key not in repr(logs)


def test_the_registry_hands_the_organizations_privacy_mode_to_the_provider(monkeypatch):
    monkeypatch.setattr(provider_registry, "_provider_instances", {})
    client = httpx.AsyncClient()
    asked = provider_registry.get_provider_for_model(CLAUDE, _key(), client, privacy_mode="zero_prompt_logging")
    assert asked.privacy_mode == "zero_prompt_logging"
    # A provider built without the mode is as private as the strictest: no body.
    assert provider_registry.get_provider_for_model(CLAUDE, _key(), client).privacy_mode is None


# ----------------------------------------------------------------------------- the check itself
def test_the_check_sees_a_canary_a_log_line_carries():
    with structlog.testing.capture_logs() as logs:
        structlog.get_logger().error("anthropic_api_error", status_code=400, error_body=CANARY)
    with pytest.raises(AssertionError):
        _assert_clean(logs)


def test_no_adapter_or_handler_writes_an_error_body_into_a_log_line_by_hand():
    # The body goes through `provider_error_log_fields`, which knows the privacy mode. A new adapter
    # that writes `error_body=<text>` itself would bring the leak back.
    import ast
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    offenders = []
    for path in sorted((root / "providers").glob("*.py")) + [root / "routes" / "proxy.py"]:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "error_body":
                        offenders.append("%s:%d" % (path.relative_to(root), node.lineno))
    assert not offenders, "error_body written by hand at " + ", ".join(offenders)
