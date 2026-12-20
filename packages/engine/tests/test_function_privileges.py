"""Default privileges of database functions made later, and the provider-key function's own checks.

db/schema.sql revokes PUBLIC's default EXECUTE without IN SCHEMA (a per-schema
REVOKE only undoes a per-schema GRANT), for each role that creates functions, and
the function that decrypts a provider key checks its caller's role and its
organization itself. The proofs (proofs/run_proofs.py, "surface") run all of it
on a real PostgreSQL behind PostgREST; these tests read the file and the engine's
call as text, so a change that undoes either fails before any stack starts.
"""
import json
import re
from pathlib import Path

import pytest

from core import resources
from routes.proxy import get_provider_api_key

DB = Path(__file__).resolve().parent.parent.parent.parent / "db"
SCHEMA = (DB / "schema.sql").read_text(encoding="utf-8")

ORG = "7b1f1c52-4d1a-4f43-9a52-0f0f0f0f0f01"
SECRET = "c4b8c1d2-6a2b-4e5f-8a10-0a0a0a0a0a02"


class Res:
    def __init__(self, status, data):
        self.status_code, self._data, self.text = status, data, json.dumps(data)

    def json(self):
        return self._data


class Http:
    """The providers row of the organization, and the vault's answer; every POST is kept."""

    def __init__(self):
        self.posts = []

    async def get(self, url, params=None, headers=None, timeout=None):
        return Res(200, [{"key_secret_id": SECRET}])

    async def post(self, url, json=None, headers=None, timeout=None):
        self.posts.append((url, json))
        return Res(200, {"decrypted_secret": "the-organizations-own-key-0123456789"})


def _statement(start, end="$$;"):
    i = SCHEMA.index(start)
    return SCHEMA[i:SCHEMA.index(end, i) + len(end)]


@pytest.mark.asyncio
async def test_the_engine_names_the_organization_when_it_asks_the_vault(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    http = Http()
    monkeypatch.setattr(resources, "http_client", http)
    assert await get_provider_api_key(ORG, "openai") == "the-organizations-own-key-0123456789"
    (url, body), = http.posts
    assert url.endswith("/rpc/fn_decrypt_provider_key"), url
    assert body == {"p_secret_id": SECRET, "p_organization_id": ORG}


def test_the_default_function_privileges_are_revoked_for_every_role_that_creates_functions():
    block = _statement("DO $$\nDECLARE r TEXT;", "END $$;")
    assert "FOREACH r IN ARRAY ARRAY['postgres', 'supabase_admin']" in block
    # The global form: no IN SCHEMA between the role and REVOKE.
    assert re.search(r"ALTER DEFAULT PRIVILEGES FOR ROLE %I REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC, anon, authenticated", block), block


def test_no_function_default_is_left_to_a_revoke_that_cannot_work():
    # A per-schema REVOKE of the PUBLIC default changes nothing: it only undoes a per-schema GRANT.
    assert "ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;" not in SCHEMA


def test_the_function_that_decrypts_a_provider_key_checks_its_caller_and_its_organization():
    fn = _statement("CREATE OR REPLACE FUNCTION fn_decrypt_provider_key(")
    assert "p_secret_id UUID, p_organization_id UUID" in fn
    assert "'service_role'" in fn, "the caller's role is not checked"
    assert re.search(r"FROM providers WHERE key_secret_id = p_secret_id AND organization_id = p_organization_id", fn), \
        "the secret is not tied to the organization"
    assert fn.count("ERRCODE = '42501'") == 2
    # Only the two-argument function exists: the one-argument version checked nothing.
    defined = re.findall(r"CREATE OR REPLACE FUNCTION\s+(?:public\.)?fn_decrypt_provider_key\s*\((.*?)\)", SCHEMA, re.S)
    assert [d.count(",") for d in defined] == [1], defined
    assert "DROP FUNCTION IF EXISTS fn_decrypt_provider_key(UUID);" in SCHEMA
