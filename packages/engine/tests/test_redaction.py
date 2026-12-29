"""What goes back to a caller holds none of the secrets the patterns know: a tool's answer
and the arguments of a model's tool call, whatever JSON they are. Secret shapes are made at
run time: no token-shaped literal lives in the repository."""
import json
import random
import secrets
import string

import pytest
from fastapi import BackgroundTasks

from core import resources
from core.redaction import WITHHELD, redact_json_text, redact_value
from routes import mcp, proxy
from tests.test_mcp_access import AUTH, Answer, ToolServer, call, db, tool  # noqa: F401
from tests.test_provider_error_path import MODEL, gateway  # noqa: F401

AWS = "AKIA" + "".join(random.choice(string.ascii_uppercase + string.digits) for _ in range(16))
CARD = 4111111111111111  # the card networks' test number
B64 = string.ascii_letters + string.digits


def rand(n, alphabet=B64):
    return "".join(random.choice(alphabet) for _ in range(n))


def jwt():
    return "eyJ" + rand(20) + ".eyJ" + rand(30) + "." + rand(43)


BODY = ["MII" + rand(61), rand(64), rand(40) + "=="]  # the lines of a key's body


def pem(kind="", footer=True):
    label = (kind + " " if kind else "") + "PRIVATE KEY" + (" BLOCK" if kind == "PGP" else "")
    lines = ["-----BEGIN %s-----" % label] + BODY + (["-----END %s-----" % label] if footer else [])
    return "\n".join(lines) + "\n"


def leaked(output):
    text = json.dumps(output)
    return [s for s in [AWS, str(CARD)] + [line[:30] for line in BODY] if s in text]


SHAPES = {
    "object": {"note": AWS},
    "list-of-objects": [{"note": AWS}],
    "list": [AWS],
    "string": AWS,
    "number-in-object": {"card": CARD},
    "number-in-list": [CARD],
    "number": CARD,
    "key-name": {AWS: "value"},
    "key-in-object": {"file": "before\n" + pem() + "after"},
    "key-as-string": pem("RSA"),
    "key-encrypted": {"file": pem("ENCRYPTED")},
    "key-openssh": [pem("OPENSSH")],
    "key-pgp": {"file": pem("PGP")},
    "key-cut-off": {"file": pem(footer=False)},
    "key-as-lines": {"lines": pem().splitlines()},
}


def answering(monkeypatch, payload):
    async def post(self, url, **kw):
        return Answer(payload)

    monkeypatch.setattr(ToolServer, "post", post)


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", list(SHAPES))
async def test_a_tools_answer_comes_back_without_the_secret(db, monkeypatch, shape):
    db.rows["tools"] = [tool()]
    answering(monkeypatch, SHAPES[shape])
    answer = await call()
    assert answer["success"] is True and answer["metadata"]["was_redacted"] is True
    assert leaked(answer["output"]) == []


@pytest.mark.asyncio
async def test_an_answer_without_a_finding_is_left_as_it_is(db, monkeypatch):
    db.rows["tools"] = [tool()]
    payload = [{"rows": [1, 2.5, None, True, "ordinary text", "task-admin-" + "configuration-" * 4]}]
    answering(monkeypatch, payload)
    answer = await call()
    assert answer["output"] == payload and answer["metadata"]["was_redacted"] is False


@pytest.mark.parametrize("before", ["line one\n", "caf\u00e9", "\t", "ok\u2014"])
def test_a_token_beside_an_escaped_character_leaves_the_document_whole(before):
    token = jwt()
    cleaned = redact_value({"log": before + token, "n": 1})
    assert cleaned["n"] == 1 and token not in cleaned["log"] and "[REDACTED_JWT]" in cleaned["log"]
    assert json.loads(redact_json_text(json.dumps({"log": before + token}))) == {"log": cleaned["log"]}


def test_the_rest_of_a_document_stays():
    assert redact_value({"a": [AWS, "keep"], "b": 7}) == {"a": ["[REDACTED_AWS_KEY]", "keep"], "b": 7}
    # a value that holds a private key goes as a whole, as the audit log already does
    assert redact_value({"file": "x\n" + pem() + "y", "n": "keep"}) == {"file": "[REDACTED_PRIVATE_KEY]", "n": "keep"}
    assert redact_json_text("not json " + pem()) == "[REDACTED_PRIVATE_KEY]"
    assert redact_value({"lines": pem().splitlines()}) == WITHHELD
    assert redact_json_text("not json " + AWS) == "not json [REDACTED_AWS_KEY]"
    assert redact_json_text("not json " + pem(footer=False)) == json.dumps(WITHHELD)


def test_a_header_quoted_in_code_keeps_the_code_after_it():
    code = 'if text.startswith("%s"):\n    raise SystemExit(1)' % pem(footer=False).splitlines()[0]
    assert proxy.redact_secrets(code).endswith("):\n    raise SystemExit(1)")


# ----------------------------------------------------------------------------- key formats
@pytest.mark.parametrize("value", [
    lambda: "sk-proj-" + rand(70) + "_" + rand(40) + "-" + rand(40),
    lambda: "sk-svcacct-" + rand(30) + "-" + rand(90),
    lambda: "sk-admin-" + rand(100, B64 + "_-"),
    lambda: "sk-proj-" + rand(48) + "-" + rand(48),
    lambda: "sk-" + rand(48),
])
def test_an_openai_key_is_found_and_replaced_whole(value):
    key = value()
    for text in (key, "Bearer " + key, '{"k":"%s"}' % key):
        assert proxy.scan_content_for_dlp_threats(text)["details"] == ["openai_key"], text
        for redact in (proxy.redact_secrets, mcp.redact_secrets):
            assert redact(text) == text.replace(key, "[REDACTED_OPENAI_KEY]")


@pytest.mark.parametrize("text", [
    "task-proj-" + "a-long-slug-" * 6, "help-desk-admin-" + "configuration-" * 4, "sk-test-123", "sk-proj-short-one",
])
def test_ordinary_text_is_not_a_key(text):
    assert not proxy.scan_content_for_dlp_threats(text)["threat_detected"], text


@pytest.mark.parametrize("kind", ["", "RSA", "EC", "DSA", "OPENSSH", "ENCRYPTED", "PGP"])
def test_every_private_key_block_is_found(kind):
    assert proxy.scan_content_for_dlp_threats(pem(kind))["details"] == ["private_key"]
    assert leaked(proxy.redact_secrets("x " + pem(kind) + " y")) == []


# ----------------------------------------------------------------------------- the gateway
def completion(arguments):
    call_ = {"id": "call-1", "type": "function", "function": {"name": "write_file", "arguments": arguments}}
    return {"id": "x", "object": "chat.completion", "model": MODEL,
            "choices": [{"index": 0, "finish_reason": "tool_calls",
                         "message": {"role": "assistant", "content": None, "tool_calls": [call_]}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}


def ask(gateway, monkeypatch, body):
    monkeypatch.setenv("OPENAI_API_KEY", "proof-" + secrets.token_hex(12))
    served = gateway(200, body)
    answer = served.client.post("/v1/chat/completions",
                                json={"model": MODEL, "messages": [{"role": "user", "content": "hello"}]},
                                headers={"Authorization": "Bearer oxy_live_test"})
    assert answer.status_code == 200, answer.text
    return answer.json()["choices"]


@pytest.mark.parametrize("arguments", [
    lambda: {"content": "before\n" + pem()},
    lambda: {"lines": pem("ENCRYPTED").splitlines()},
    lambda: {"note": "first\n" + jwt(), "card": CARD},
], ids=["key", "key-as-lines", "token-and-number"])
def test_a_tool_calls_arguments_come_back_without_the_secret_and_as_json(gateway, monkeypatch, arguments):
    choices = ask(gateway, monkeypatch, completion(json.dumps(arguments())))
    returned = choices[0]["message"]["tool_calls"][0]["function"]["arguments"]
    assert leaked(json.loads(returned)) == [] and "eyJ" not in returned


def test_arguments_are_searched_as_they_read_not_only_as_they_are_written(gateway, monkeypatch):
    key = "sk-" + rand(48)
    written = json.dumps({"q": key}).replace("sk-", "sk\\u002d")
    assert key not in written
    choices = ask(gateway, monkeypatch, completion(written))
    assert json.loads(choices[0]["message"]["tool_calls"][0]["function"]["arguments"]) == {"q": "[REDACTED_OPENAI_KEY]"}


def test_the_older_function_call_is_cleaned(gateway, monkeypatch):
    body = completion("{}")
    body["choices"][0]["message"] = {"role": "assistant", "content": None,
                                     "function_call": {"name": "write_file", "arguments": json.dumps({"k": AWS})}}
    choices = ask(gateway, monkeypatch, body)
    assert leaked(choices[0]["message"]["function_call"]["arguments"]) == []


def test_every_choice_is_searched(gateway, monkeypatch):
    body = completion(json.dumps({"k": "nothing to find"}))
    second = completion(json.dumps({"k": AWS}))["choices"][0]
    body["choices"].append(dict(second, index=1))
    choices = ask(gateway, monkeypatch, body)
    assert leaked(choices[1]["message"]["tool_calls"][0]["function"]["arguments"]) == []


def test_arguments_sent_as_an_object_are_cleaned(gateway, monkeypatch):
    choices = ask(gateway, monkeypatch, completion({"k": AWS, "n": 2}))
    assert choices[0]["message"]["tool_calls"][0]["function"]["arguments"] == {"k": "[REDACTED_AWS_KEY]", "n": 2}


# ----------------------------------------------------------------------------- escapes and order
@pytest.mark.asyncio
@pytest.mark.parametrize("nested", [False, True], ids=["value", "json-in-a-string"])
@pytest.mark.parametrize("before", ["one\n", "a\t", "x\r", "caf\u00e9", "ok\u2014"])
async def test_a_long_key_after_an_escaped_character_is_found(db, monkeypatch, before, nested):
    db.rows["tools"] = [tool()]
    key = "sk-proj-" + rand(30) + "_" + rand(30) + "-" + rand(30)
    value = {"log": before + key}
    answering(monkeypatch, [{"type": "text", "text": json.dumps(value)}] if nested else value)
    answer = await call()
    assert answer["metadata"]["was_redacted"] is True and key not in json.dumps(answer["output"])


@pytest.mark.parametrize("text", [
    lambda begin, body, end: end + "\n" + begin + "\nComment: (exported)\n" + body,
    lambda begin, body, end: body + "\n" + end + " " + AWS,
], ids=["one-ends-another-begins", "only-the-end"])
def test_a_key_that_is_only_partly_in_a_value_withholds_the_answer(text):
    lines = pem().splitlines()
    value = text(lines[0], "\n".join(BODY), lines[-1])
    assert redact_value({"f": value}) == WITHHELD
    assert redact_json_text("not json " + value) == json.dumps(WITHHELD)


@pytest.mark.asyncio
async def test_only_the_end_of_a_key_is_found_in_a_tools_answer(db, monkeypatch):
    db.rows["tools"] = [tool()]
    answering(monkeypatch, {"tail": "\n".join(BODY + pem().splitlines()[-1:])})
    answer = await call()
    assert answer["metadata"]["was_redacted"] is True and answer["output"] == WITHHELD


def test_only_the_end_of_a_key_is_found_in_arguments(gateway, monkeypatch):
    tail = "\n".join(BODY + pem().splitlines()[-1:])
    choices = ask(gateway, monkeypatch, completion(json.dumps({"tail": tail})))
    assert leaked(choices[0]["message"]["tool_calls"][0]["function"]["arguments"]) == []


def test_arguments_with_a_raw_newline_in_a_string_are_still_parsed(gateway, monkeypatch):
    written = '{"q": "a\nb sk\\u002d%s"}' % rand(48)
    choices = ask(gateway, monkeypatch, completion(written))
    returned = json.loads(choices[0]["message"]["tool_calls"][0]["function"]["arguments"])
    assert returned == {"q": "a\nb [REDACTED_OPENAI_KEY]"}


def nested(value, depth=100_000):
    for _ in range(depth):
        value = [value]
    return value


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    lambda: nested(AWS),
    lambda: {"k": AWS, "n": float("nan")},
    lambda: {"k": AWS, "s": "\ud800"},
], ids=["too-deep", "not-a-number", "half-a-surrogate"])
async def test_an_answer_that_cannot_be_cleaned_is_a_mark_and_the_call_is_logged(db, monkeypatch, payload):
    db.rows["tools"] = [tool()]
    answering(monkeypatch, payload())
    tasks = BackgroundTasks()
    invocation = mcp.ToolInvocation(tool_name="delete_index", parameters={"index": "orders"})
    answer = await mcp.invoke_tool(invocation, tasks, auth=AUTH)
    assert answer["success"] is True and answer["output"] == WITHHELD
    assert answer["metadata"]["was_redacted"] is True
    await tasks()
    assert [row["status"] for row in db.rows["tool_call_logs"]] == ["success"]


@pytest.mark.asyncio
async def test_a_call_that_ran_is_logged_before_its_answer_is_built(db, monkeypatch):
    db.rows["tools"] = [tool()]
    answering(monkeypatch, {"n": float("nan")})  # nothing secret, and no response can carry it
    await call()  # no background task runs, as when building the response fails
    assert [row["status"] for row in db.rows.get("tool_call_logs", [])] == ["success"]
