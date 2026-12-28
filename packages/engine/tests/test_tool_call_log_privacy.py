"""What `tool_call_logs` keeps of a tool call's arguments and result, by privacy mode.

Both are the caller's content, as a prompt is: `metadata_only` (the default) and `zero_prompt_logging`
keep neither; `debug_full` with the operator's `OXY_DEBUG_FULL_LOGS` keeps them, with detected secrets
redacted. Every test plants a canary in an argument or a result and reads every row that was written.
"""
import json
import re
import secrets
from pathlib import Path

import httpx
import pytest
from fastapi import BackgroundTasks

from core import resources
from core.privacy_logging import tool_call_columns
from routes import mcp
from tests.test_mcp_access import (AUTH, ORG, SESSION, AGENT, Answer, ToolServer, db, refused,  # noqa: F401
                                   session_row, tool)
from tests.test_provider_error_path import MODEL, gateway  # noqa: F401

CANARY = "canary-" + secrets.token_hex(8)
API_KEY = "sk-" + "a" * 48
PRIVATE_MODES = [None, "metadata_only", "zero_prompt_logging", "a-mode-nobody-defined"]


# ----------------------------------------------------------------------------- the rule itself
@pytest.mark.parametrize("mode", PRIVATE_MODES)
def test_a_private_mode_keeps_neither_arguments_nor_result(mode, monkeypatch):
    monkeypatch.setenv("OXY_DEBUG_FULL_LOGS", "true")
    assert tool_call_columns(mode, {"q": CANARY}, {"rows": [CANARY]}, mcp.redact_secrets) == {
        "input_parameters": {}, "output_result": None}


def test_debug_full_without_the_operators_switch_keeps_nothing(monkeypatch):
    monkeypatch.delenv("OXY_DEBUG_FULL_LOGS", raising=False)
    assert tool_call_columns("debug_full", {"q": CANARY}, CANARY, mcp.redact_secrets) == {
        "input_parameters": {}, "output_result": None}


@pytest.mark.parametrize("value", [{"q": CANARY, "key": API_KEY}, "the key is " + API_KEY])
def test_debug_full_with_the_switch_keeps_them_redacted(value, monkeypatch):
    monkeypatch.setenv("OXY_DEBUG_FULL_LOGS", "true")
    kept = json.dumps(tool_call_columns("debug_full", value, value, mcp.redact_secrets))
    assert API_KEY not in kept and "[REDACTED" in kept


@pytest.mark.parametrize("value", [
    {"pem": "-----BEGIN " + "PRIVATE KEY-----\nMIIEvQIBADANBgkq\n"},  # only the header is matched
    {"card": 4111111111111111},                                       # redaction breaks the JSON
])
def test_what_cannot_be_redacted_is_not_kept(value, monkeypatch):
    monkeypatch.setenv("OXY_DEBUG_FULL_LOGS", "true")
    assert tool_call_columns("debug_full", value, value, mcp.redact_secrets) == {
        "input_parameters": {"redacted": True}, "output_result": {"redacted": True}}


# ----------------------------------------------------------------------------- the MCP routes
def _org(db, mode):
    db.rows["organizations"] = [{"id": ORG, "status": "active", "privacy_mode": mode}]


async def _invoke(parameters):
    bt = BackgroundTasks()
    invocation = mcp.ToolInvocation(tool_name="delete_index", parameters=parameters, agent_session_id=SESSION)
    answer = await mcp.invoke_tool(invocation, bt, auth=AUTH)
    await bt()
    return answer


def _rows(db):
    return db.rows.get("tool_call_logs", [])


@pytest.fixture
def answering(db, monkeypatch):
    async def post(self, url, **kw):
        return Answer({"result": "found " + CANARY})

    monkeypatch.setattr(ToolServer, "post", post)
    db.rows["tools"], db.rows["agent_sessions"] = [tool()], [session_row()]
    return db


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", PRIVATE_MODES)
async def test_a_served_calls_row(answering, mode, monkeypatch):
    monkeypatch.setenv("OXY_DEBUG_FULL_LOGS", "true")
    _org(answering, mode)
    assert CANARY in json.dumps(await _invoke({"q": CANARY}))  # the caller still gets the result
    [row] = _rows(answering)
    assert row["tool_name"] == "delete_index" and row["status"] == "success"
    assert CANARY not in json.dumps(row)


@pytest.mark.asyncio
async def test_a_served_calls_row_in_debug_full(answering, monkeypatch):
    monkeypatch.setenv("OXY_DEBUG_FULL_LOGS", "true")
    _org(answering, "debug_full")
    await _invoke({"q": CANARY, "key": "value"})
    [row] = _rows(answering)
    assert row["input_parameters"]["q"] == CANARY and CANARY in json.dumps(row["output_result"])


@pytest.mark.asyncio
async def test_a_refused_calls_row(db, monkeypatch):
    monkeypatch.setenv("OXY_DEBUG_FULL_LOGS", "true")
    db.rows["tools"], db.rows["agent_sessions"] = [tool()], [session_row(status="killed")]
    await refused(_invoke({"q": CANARY}), 410)
    [row] = _rows(db)
    assert row["was_blocked"] is True and CANARY not in json.dumps(row)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["approve", "reject"])
async def test_an_approval_decisions_row(db, action):
    db.rows["tool_approvals"] = [{
        "id": "approval-1", "organization_id": ORG, "tool_id": "tool-own", "tool_name": "delete_index",
        "agent_session_id": SESSION, "status": "pending", "expires_at": "2999-01-01T00:00:00+00:00",
        "parameters": {"q": CANARY}}]
    bt = BackgroundTasks()
    await mcp.process_approval("approval-1", mcp.ApprovalAction(action=action, reason="about " + CANARY),
                               bt, auth=AUTH)
    await bt()
    [row] = _rows(db)
    assert CANARY not in json.dumps(row)
    # The fake database takes any status; Postgres takes only those the table's CHECK names.
    assert row["status"] in _allowed_statuses()
    assert (row["status"], row["was_blocked"]) == (("success", False) if action == "approve" else ("blocked", True))
    # The approval request itself keeps the arguments: a person has to read them to decide.
    assert db.rows["tool_approvals"][0]["parameters"] == {"q": CANARY}


def _allowed_statuses():
    schema = (Path(__file__).resolve().parents[3] / "db" / "schema.sql").read_text()
    table = schema.split("CREATE TABLE IF NOT EXISTS tool_call_logs (", 1)[1].split("\n);", 1)[0]
    return set(re.findall(r"'(\w+)'", table.split("CHECK (status IN (", 1)[1].split("))", 1)[0]))


# ----------------------------------------------------------------------------- the gateway
class _Table:
    def __init__(self, written, name):
        self.written, self.name = written, name

    def insert(self, row):
        self.row = row
        return self

    async def execute(self):
        self.written.append((self.name, self.row))
        return type("R", (), {"data": [self.row]})


class _Database:
    def __init__(self):
        self.written = []

    def table(self, name):
        return _Table(self.written, name)


def _tool_call():
    return {"id": "call-1", "type": "function",
            "function": {"name": "send_mail", "arguments": json.dumps({"body": CANARY, "token": API_KEY})}}


def _completion():
    return {"id": "x", "object": "chat.completion", "model": MODEL,
            "choices": [{"index": 0, "finish_reason": "tool_calls",
                         "message": {"role": "assistant", "content": None, "tool_calls": [_tool_call()]}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}


def _ask(gateway, monkeypatch, mode, stream=False):
    """One request in an agent session whose answer is a tool call that carries a secret."""
    from routes import proxy as p
    from tests import test_provider_error_path as harness

    async def context(headers, organization_id):
        return {"agent_id": AGENT, "session_id": SESSION, "agent_name": "a"}

    monkeypatch.setenv("OPENAI_API_KEY", "proof-" + secrets.token_hex(12))
    monkeypatch.setenv("OXY_DEBUG_FULL_LOGS", "true")
    monkeypatch.setitem(harness.KEY, "privacy_mode", mode)
    monkeypatch.setattr(p, "resolve_agent_context", context)
    served = gateway(200, _completion())
    database = _Database()
    monkeypatch.setattr(resources, "supabase", database)
    if stream:
        chunk = {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, **_tool_call()}]}}]}
        served.upstream.stream = lambda *a, **kw: _Streamed(chunk)
    answer = served.client.post(
        "/v1/chat/completions",
        json={"model": MODEL, "messages": [{"role": "user", "content": "hello"}], "stream": stream},
        headers={"Authorization": "Bearer oxy_live_test", "x-oxy-session-id": SESSION})
    assert answer.status_code == 200, answer.text
    return answer, [row for name, row in database.written], served


class _Streamed:
    is_error = False

    def __init__(self, chunk):
        self.chunk = chunk

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        return None

    async def aiter_lines(self):
        yield "data: " + json.dumps(self.chunk)
        yield "data: [DONE]"


@pytest.mark.parametrize("mode", ["metadata_only", "zero_prompt_logging"])
def test_the_gateways_row_for_a_tool_call(gateway, monkeypatch, mode):
    _, written, _ = _ask(gateway, monkeypatch, mode)
    [row] = [r for r in written if r.get("tool_name") == "send_mail"]
    assert row["threat_detected"] is True and row["input_parameters"] == {}
    assert CANARY not in json.dumps(written) and API_KEY not in json.dumps(written)


def test_the_gateways_row_in_debug_full(gateway, monkeypatch):
    _, written, _ = _ask(gateway, monkeypatch, "debug_full")
    [row] = [r for r in written if r.get("tool_name") == "send_mail"]
    assert CANARY in row["input_parameters"] and API_KEY not in row["input_parameters"]


@pytest.mark.parametrize("mode", ["metadata_only", "zero_prompt_logging", "debug_full"])
def test_a_streamed_tool_call_is_not_written_down(gateway, monkeypatch, mode):
    answer, written, served = _ask(gateway, monkeypatch, mode, stream=True)
    assert CANARY in answer.text  # the stream did carry the tool call
    recorded = json.dumps([written, [{k: v for k, v in r.items() if k not in ("prompt_text", "response_text")}
                                     for r in served.rows]], default=str)
    assert CANARY not in recorded and API_KEY not in recorded


# ----------------------------------------------------------------------------- one writer
ENGINE = Path(__file__).resolve().parent.parent
WRITE = re.compile(r"""["']tool_call_logs["']\s*\)[\s\\]*\.\s*(insert|upsert|update)|rest/v1/tool_call_logs""")


def test_only_one_module_writes_the_table():
    """A route that wrote tool_call_logs itself would skip the privacy mode."""
    writers = sorted(p.relative_to(ENGINE).as_posix() for p in ENGINE.rglob("*.py")
                     if not {"tests", ".venv", "venv"} & set(p.relative_to(ENGINE).parts) and WRITE.search(p.read_text()))
    assert writers == ["core/tool_call_log.py"]
