"""The dashboard's agent form sends what the engine takes.

Up to 1.1.11 it sent no project_id and seven keys the model does not have. The file read here is
checked against the form's own function in packages/ui (lib/agent-create.test.ts).
"""
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from core import resources
from routes.agents import AgentCreate, create_agent

BODY = json.loads((Path(__file__).resolve().parents[2] / "ui/src/lib/agent-create.example.json").read_text())


def test_the_model_takes_the_forms_body_and_drops_none_of_it():
    assert set(BODY) <= set(AgentCreate.model_fields), "a key the engine would drop without a word"
    taken = AgentCreate(**BODY)
    assert {key: getattr(taken, key) for key in BODY} == BODY


class Table:
    """The chain create_agent uses. The insert answers as the database does for a name it has."""

    ROWS = {"organizations": [{"subscription_plan": None}], "agents": [], "projects": {"id": BODY["project_id"]}}

    def __init__(self, name):
        self.data, self.inserting = self.ROWS[name], False

    def select(self, *args, **kwargs):
        return self

    eq = neq = limit = single = select

    def insert(self, row):
        self.inserting = True
        return self

    async def execute(self):
        if not self.inserting:
            return SimpleNamespace(data=self.data)
        request = httpx.Request("POST", "http://database/rest/v1/agents")
        answer = httpx.Response(409, json={"code": "23505", "message": "duplicate key"}, request=request)
        raise httpx.HTTPStatusError("Client error '409 Conflict'", request=request, response=answer)


@pytest.mark.asyncio
async def test_a_name_already_taken_is_said_so(monkeypatch):
    """It was answered 500 "Failed to create agent": the route looked for words the client's error lacks."""
    monkeypatch.setattr(resources, "supabase", SimpleNamespace(table=Table))
    with pytest.raises(HTTPException) as refused:
        await create_agent(AgentCreate(**BODY), auth={"organization_id": "org", "user_id": "user", "role": "owner"})
    assert (refused.value.status_code, refused.value.detail) == (409, "Agent with this name already exists")
