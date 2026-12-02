"""The Gemini adapter sends each request with its own organization's key.

Up to 1.1.1 the adapter used Google's SDK and handed it the key through
genai.configure, a setting of the whole process. The registry builds a provider
for each request, and an SDK call runs after other requests have been served in
between, so two organizations calling Gemini at the same time could send each
other's key: the second configure() replaced the first one's before its call left.
Measured on 1.1.1 against a recording fake, 20 of 40 alternating requests of two
organizations left with the other one's key.

The adapter now speaks Gemini's REST API through the engine's shared httpx client
and puts the key in the x-goog-api-key header of the request it belongs to. These
tests drive it the way the request path does (the registry builds the instance,
something is awaited, then the call runs) against a recording fake, and check the
rest of the adapter the SDK used to hide: the request's shape, the error paths, and
that no part of a key reaches a URL, a log line or a module-level setting.
"""
import asyncio
import json
import secrets
import sys

import httpx
import pytest
import structlog

from providers import provider_registry
from providers import google_provider
from providers.base import ProviderHTTPError
from providers.google_provider import GoogleProvider

MODEL = "gemini-1.5-flash"


def _key():
    """A well-formed Google key made up for the run: no key-shaped string sits in the repository."""
    return "AIza" + secrets.token_urlsafe(27)[:35]


KEYS = {"A": _key(), "B": _key()}


def _sse(*events):
    return "".join("data: %s\r\n\r\n" % json.dumps(e) for e in events).encode()


def _answer(text="ok", finish="STOP", prompt=3, completion=1):
    return {
        "candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": finish}],
        "usageMetadata": {"promptTokenCount": prompt, "candidatesTokenCount": completion,
                          "totalTokenCount": prompt + completion},
    }


class FakeGemini:
    """The Gemini REST API as far as the adapter uses it; records every request it gets."""

    def __init__(self, reply=None, status=200, stream_events=None):
        self.seen = []
        self.reply, self.status, self.stream_events = reply, status, stream_events

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        contents = body.get("contents") or [{"parts": [{"text": ""}]}]
        self.seen.append({
            "key": request.headers.get("x-goog-api-key"),
            "tag": contents[-1]["parts"][0]["text"],
            "url": str(request.url),
            "path": request.url.path,
            "query": dict(request.url.params),
            "body": body,
        })
        await asyncio.sleep(0.001)  # keeps concurrent requests in flight together
        if self.status != 200:
            return httpx.Response(self.status, json=self.reply or {"error": {"message": "refused"}})
        if request.url.path.endswith(":streamGenerateContent"):
            events = self.stream_events or [_answer("o", finish=None, prompt=0, completion=0), _answer("k")]
            return httpx.Response(200, content=_sse(*events), headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=self.reply or _answer())


def _client(fake):
    return httpx.AsyncClient(transport=httpx.MockTransport(fake))


async def _two_organizations(client, call, requests):
    """`requests` calls alternating between organizations A and B, all in flight at once.

    Each builds its provider through the registry as the request path does, then waits
    (the response-cache lookup and the rest of the path) before it calls out.
    """
    async def one(i):
        org = "AB"[i % 2]
        provider = provider_registry.get_provider_for_model(MODEL, KEYS[org], client)
        await asyncio.sleep(0)
        return await call(provider, org)
    return await asyncio.gather(*[one(i) for i in range(requests)])


def _crossed(fake):
    return [r for r in fake.seen if r["key"] != KEYS[r["tag"][-1]]]


# ----------------------------------------------------------------------------- the keys
@pytest.mark.asyncio
async def test_alternating_parallel_requests_of_two_organizations_keep_their_own_keys():
    fake = FakeGemini()
    async with _client(fake) as client:
        await _two_organizations(
            client, lambda p, org: p.complete(model=MODEL, messages=[{"role": "user", "content": "from " + org}]), 60)
    assert len(fake.seen) == 60
    assert not _crossed(fake), "%d of 60 requests left with the other organization's key" % len(_crossed(fake))
    assert {r["key"] for r in fake.seen} == set(KEYS.values())


@pytest.mark.asyncio
async def test_alternating_parallel_streams_of_two_organizations_keep_their_own_keys():
    fake = FakeGemini()

    async def drain(provider, org):
        return [c async for c in provider.stream(model=MODEL, messages=[{"role": "user", "content": "from " + org}])]

    async with _client(fake) as client:
        streams = await _two_organizations(client, drain, 40)
    assert len(fake.seen) == 40 and all(s[-1] == "data: [DONE]\n\n" for s in streams)
    assert not _crossed(fake), "%d of 40 streams left with the other organization's key" % len(_crossed(fake))


@pytest.mark.asyncio
async def test_the_key_is_in_the_header_and_nowhere_else():
    fake = FakeGemini()
    key = KEYS["A"]
    async with _client(fake) as client:
        provider = provider_registry.get_provider_for_model(MODEL, key, client)
        await provider.complete(model=MODEL, messages=[{"role": "user", "content": "hello"}])
        [c async for c in provider.stream(model=MODEL, messages=[{"role": "user", "content": "hello"}])]
    assert len(fake.seen) == 2
    for r in fake.seen:
        assert r["key"] == key
        assert key not in r["url"] and key not in json.dumps(r["body"])
        assert "key" not in r["query"]
    assert fake.seen[0]["path"] == "/v1beta/models/%s:generateContent" % MODEL
    assert fake.seen[1]["path"] == "/v1beta/models/%s:streamGenerateContent" % MODEL
    assert fake.seen[1]["query"] == {"alt": "sse"}


def test_the_adapter_holds_no_process_wide_setting():
    # Nothing in the engine imports the SDK, and the module holds no key between requests.
    assert "google.generativeai" not in sys.modules
    assert not hasattr(google_provider, "genai")
    provider = provider_registry.get_provider_for_model(MODEL, KEYS["A"], httpx.AsyncClient())
    assert provider.api_key == KEYS["A"]
    assert KEYS["A"] not in repr(vars(google_provider)) and KEYS["A"] not in repr(vars(GoogleProvider))
    assert KEYS["A"] not in repr(vars(provider_registry))


@pytest.mark.asyncio
async def test_no_part_of_a_key_reaches_a_log_line():
    fake = FakeGemini()
    key = KEYS["B"]
    with structlog.testing.capture_logs() as logs:
        async with _client(fake) as client:
            provider = provider_registry.get_provider_for_model(MODEL, key, client)
            await provider.complete(model=MODEL, messages=[{"role": "user", "content": "hello"}])
            [c async for c in provider.stream(model=MODEL, messages=[{"role": "user", "content": "hello"}])]
    assert logs, "the adapter logged nothing at all"
    assert key[:8] not in repr(logs)


# ----------------------------------------------------------------------------- the request
@pytest.mark.asyncio
async def test_the_request_is_gemini_shaped():
    fake = FakeGemini()
    messages = [
        {"role": "system", "content": "Be brief."},
        {"role": "system", "content": "Answer in French."},
        {"role": "user", "content": "one"},
        {"role": "assistant", "content": "two"},
        {"role": "user", "content": [{"type": "text", "text": "three"}, {"type": "text", "text": " and four"}]},
        {"role": "user", "content": ""},
    ]
    async with _client(fake) as client:
        provider = provider_registry.get_provider_for_model(MODEL, KEYS["A"], client)
        await provider.complete(model=MODEL, messages=messages, temperature=0, max_tokens=50, top_p=0.5)
    body = fake.seen[0]["body"]
    assert body["systemInstruction"] == {"parts": [{"text": "Be brief.\n\nAnswer in French."}]}
    assert [(c["role"], c["parts"][0]["text"]) for c in body["contents"]] == [
        ("user", "one"), ("model", "two"), ("user", "three and four")]
    # A temperature of 0 is a temperature: only a missing one gets the default.
    assert body["generationConfig"] == {"temperature": 0, "maxOutputTokens": 50, "topP": 0.5}
    assert {s["threshold"] for s in body["safetySettings"]} == {"BLOCK_NONE"} and len(body["safetySettings"]) == 4


@pytest.mark.asyncio
async def test_defaults_when_the_caller_names_none():
    fake = FakeGemini()
    async with _client(fake) as client:
        provider = provider_registry.get_provider_for_model(MODEL, KEYS["A"], client)
        await provider.complete(model=MODEL, messages=[{"role": "user", "content": "hi"}])
    assert fake.seen[0]["body"]["generationConfig"] == {"temperature": 0.7, "maxOutputTokens": 4096, "topP": 1.0}
    assert "systemInstruction" not in fake.seen[0]["body"]


@pytest.mark.asyncio
@pytest.mark.parametrize("model", [
    "gemini-1.5-pro/../../v1/models", "gemini-1.5-pro?key=x", "gemini-1.5-pro:other", "gemini 1.5",
    "gemini-1.5-pro#", "../gemini", "gemini-" + "x" * 200, "gemini-é", "",
])
async def test_a_model_name_cannot_change_the_path(model):
    fake = FakeGemini()
    async with _client(fake) as client:
        provider = GoogleProvider(api_key=KEYS["A"], http_client=client)
        with pytest.raises(ProviderHTTPError) as exc:
            await provider.complete(model=model, messages=[{"role": "user", "content": "hi"}])
        assert exc.value.status_code == 400
        with pytest.raises(ProviderHTTPError):
            [c async for c in provider.stream(model=model, messages=[{"role": "user", "content": "hi"}])]
    assert fake.seen == [], "a request left for %r" % model


@pytest.mark.asyncio
async def test_a_request_without_messages_is_refused_before_it_is_sent():
    fake = FakeGemini()
    async with _client(fake) as client:
        provider = GoogleProvider(api_key=KEYS["A"], http_client=client)
        for messages in ([], [{"role": "system", "content": "only a system message"}]):
            with pytest.raises(ProviderHTTPError) as exc:
                await provider.complete(model=MODEL, messages=messages)
            assert exc.value.status_code == 400
    assert fake.seen == []


@pytest.mark.asyncio
async def test_another_server_can_be_named_by_the_operator(monkeypatch):
    monkeypatch.setenv("GEMINI_API_BASE", "http://gemini-gateway.test:9000/")
    fake = FakeGemini()
    async with _client(fake) as client:
        provider = GoogleProvider(api_key=KEYS["A"], http_client=client)
        await provider.complete(model=MODEL, messages=[{"role": "user", "content": "hi"}])
    assert fake.seen[0]["url"] == "http://gemini-gateway.test:9000/v1beta/models/%s:generateContent" % MODEL


# ----------------------------------------------------------------------------- the answer
@pytest.mark.asyncio
async def test_the_answer_is_an_openai_completion_with_usage():
    fake = FakeGemini(reply=_answer("Bonjour", prompt=12, completion=5))
    async with _client(fake) as client:
        provider = GoogleProvider(api_key=KEYS["A"], http_client=client)
        out = await provider.complete(model=MODEL, messages=[{"role": "user", "content": "hi"}])
        # 1.1.1 called a cost function the pricing engine does not have: every answer became a 500.
        assert provider.calculate_cost(MODEL, 12, 5) > 0
    assert out["object"] == "chat.completion" and out["model"] == MODEL
    assert out["choices"][0]["message"] == {"role": "assistant", "content": "Bonjour"}
    assert out["choices"][0]["finish_reason"] == "stop"
    assert out["usage"] == {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17}


@pytest.mark.asyncio
@pytest.mark.parametrize("finish, expected", [
    ("STOP", "stop"), ("MAX_TOKENS", "length"), ("SAFETY", "content_filter"),
    ("RECITATION", "content_filter"), ("SOMETHING_NEW", "stop"),
])
async def test_finish_reasons_are_mapped(finish, expected):
    fake = FakeGemini(reply=_answer("x", finish=finish))
    async with _client(fake) as client:
        out = await GoogleProvider(api_key=KEYS["A"], http_client=client).complete(
            model=MODEL, messages=[{"role": "user", "content": "hi"}])
    assert out["choices"][0]["finish_reason"] == expected


@pytest.mark.asyncio
async def test_a_prompt_gemini_refused_is_a_content_filter():
    fake = FakeGemini(reply={"promptFeedback": {"blockReason": "SAFETY"}, "usageMetadata": {"promptTokenCount": 4}})
    async with _client(fake) as client:
        out = await GoogleProvider(api_key=KEYS["A"], http_client=client).complete(
            model=MODEL, messages=[{"role": "user", "content": "hi"}])
    assert out["choices"][0]["message"]["content"] == ""
    assert out["choices"][0]["finish_reason"] == "content_filter"
    assert out["usage"]["prompt_tokens"] == 4


@pytest.mark.asyncio
async def test_a_stream_is_openai_chunks_ending_with_the_finish_reason_and_usage():
    events = [_answer("Bon", finish=None, prompt=0, completion=0), _answer("jour", finish="MAX_TOKENS", prompt=12, completion=5)]
    fake = FakeGemini(stream_events=events)
    async with _client(fake) as client:
        provider = GoogleProvider(api_key=KEYS["A"], http_client=client)
        chunks = [c async for c in provider.stream(model=MODEL, messages=[{"role": "user", "content": "hi"}])]
    assert chunks[-1] == "data: [DONE]\n\n"
    parsed = [json.loads(c[6:]) for c in chunks[:-1]]
    assert all(p["object"] == "chat.completion.chunk" and p["model"] == MODEL for p in parsed)
    assert parsed[0]["choices"][0]["delta"] == {"role": "assistant"}
    assert "".join(p["choices"][0]["delta"].get("content", "") for p in parsed) == "Bonjour"
    assert parsed[-1]["choices"][0]["finish_reason"] == "length"
    assert parsed[-1]["usage"] == {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17}
    assert len({p["id"] for p in parsed}) == 1


# ----------------------------------------------------------------------------- the failures
@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 429, 500])
async def test_an_error_from_google_keeps_its_status_and_never_echoes_the_key(status):
    key = KEYS["A"]
    fake = FakeGemini(status=status, reply={"error": {"message": "refused the key " + key}})
    with structlog.testing.capture_logs() as logs:
        async with _client(fake) as client:
            provider = GoogleProvider(api_key=key, http_client=client)
            with pytest.raises(ProviderHTTPError) as exc:
                await provider.complete(model=MODEL, messages=[{"role": "user", "content": "hi"}])
            with pytest.raises(ProviderHTTPError) as exc_stream:
                [c async for c in provider.stream(model=MODEL, messages=[{"role": "user", "content": "hi"}])]
    for e in (exc.value, exc_stream.value):
        assert e.status_code == status and e.provider == "google"
        assert key not in e.message and key not in (e.safe_body or "")
    assert key not in repr(logs) and key[:8] not in repr(logs)


@pytest.mark.asyncio
async def test_a_server_that_cannot_be_reached_raises_the_transport_error():
    def refuse(request):
        raise httpx.ConnectError("no route", request=request)
    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as client:
        provider = GoogleProvider(api_key=KEYS["A"], http_client=client)
        with pytest.raises(httpx.RequestError):
            await provider.complete(model=MODEL, messages=[{"role": "user", "content": "hi"}])
        with pytest.raises(httpx.RequestError):
            [c async for c in provider.stream(model=MODEL, messages=[{"role": "user", "content": "hi"}])]


# ----------------------------------------------------------------------------- the keys themselves
def test_a_key_of_the_wrong_shape_is_refused_when_the_provider_is_built():
    with pytest.raises(ValueError):
        GoogleProvider(api_key="not-a-google-key", http_client=httpx.AsyncClient())


@pytest.mark.asyncio
async def test_a_test_key_is_answered_without_a_request():
    fake = FakeGemini()
    async with _client(fake) as client:
        provider = GoogleProvider(api_key="goog-test-anything", http_client=client)
        out = await provider.complete(model=MODEL, messages=[{"role": "user", "content": "hi"}])
        chunks = [c async for c in provider.stream(model=MODEL, messages=[{"role": "user", "content": "hi"}])]
    assert out["choices"][0]["message"]["content"] == "HARD MOCK GEMINI"
    assert chunks[-1] == "data: [DONE]\n\n"
    assert fake.seen == []


@pytest.mark.asyncio
async def test_validate_key_asks_google_with_the_key_in_the_header():
    fake = FakeGemini(reply={"models": []})
    async with _client(fake) as client:
        assert await GoogleProvider(api_key=KEYS["B"], http_client=client).validate_key() is True
    assert fake.seen[0]["key"] == KEYS["B"] and KEYS["B"] not in fake.seen[0]["url"]
    refused = FakeGemini(status=400)
    async with _client(refused) as client:
        assert await GoogleProvider(api_key=KEYS["B"], http_client=client).validate_key() is False
