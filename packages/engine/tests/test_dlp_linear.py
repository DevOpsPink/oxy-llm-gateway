"""The DLP scan takes time in proportion to the prompt, whatever the prompt is.

Up to 1.1.0 two of its patterns restarted at every character of a long run of
the characters they accept and scanned the run to its end each time: quadratic.
The email pattern of the email + api_key combination (CodeQL py/polynomial-redos,
routes/proxy.py) on '%' * n, and the JWT pattern on 'eyJ' * n. The scan runs on
the event loop before the provider is called, and a message may be a million
characters (MAX_MESSAGE_LENGTH): one request held every other request for
seconds to minutes: 200,000 characters took 30 to 45 s each, and the time
grows with the square of the length.

Each case below took several seconds on 1.1.0 and takes milliseconds now; the
limit leaves a hundredfold margin either way.
"""
import re
import time

import pytest

from core import DLP_PATTERNS, EMAIL_PATTERN
from routes.mcp import redact_secrets as mcp_redact, scan_for_secrets as mcp_scan
from routes.proxy import redact_secrets, scan_content_for_dlp_threats, scan_for_secrets

N = 100_000
LIMIT_S = 0.5
# A key block's first line, put together at run time as the other token shapes are.
KEY_HEADER = "-----%s PRIVATE KEY-----" % "BEGIN"

HOSTILE = {
    "a run of '%' (email)": "%" * N,
    "a run of 'eyJ' (jwt)": "eyJ" * (N // 3),
    "address characters without an @": "a." * (N // 2),
    "an @ before a long domain without a dot": "a@" + "b" * N,
    "many @ in a row": "a@" * (N // 2),
    "eyJ runs split by dots": ("eyJ" * 50 + ".") * (N // 151),
    "many key headers": (KEY_HEADER + "(") * (N // 28),
    "a key header and no end": KEY_HEADER + "a " * (N // 2),
    "a run of '-----BEGIN '": "-----BEGIN " * (N // 11),
    "a run of 'sk-proj-'": "sk-proj-" * (N // 8),
}


def timed(fn, *args):
    start = time.perf_counter()
    fn(*args)
    return time.perf_counter() - start


@pytest.mark.parametrize("name", list(HOSTILE))
def test_the_request_scan_is_linear_on_hostile_input(name):
    text = HOSTILE[name]
    messages = [{"role": "user", "content": text + " api_key=abcdefgh12345678"}]
    assert timed(scan_for_secrets, messages) < LIMIT_S, name
    assert timed(scan_content_for_dlp_threats, text) < LIMIT_S, name
    assert timed(redact_secrets, text) < LIMIT_S, name
    assert timed(mcp_scan, text) < LIMIT_S, name
    assert timed(mcp_redact, text) < LIMIT_S, name


@pytest.mark.parametrize("name", list(DLP_PATTERNS))
def test_no_dlp_pattern_is_quadratic_on_a_run_of_its_own_prefix(name):
    pattern = DLP_PATTERNS[name]
    # The literal a pattern starts with, repeated: what made 'eyJ' quadratic.
    m = re.match(r"(?:\(\?<![^)]*\))?(?:\(\?=[^?]*\?)?([A-Za-z_-]+)", pattern)
    prefix = m.group(1) if m else "4111 "
    text = prefix * (N // max(len(prefix), 1))
    assert timed(re.findall, pattern, text, re.IGNORECASE) < LIMIT_S, name


def test_what_the_patterns_found_before_they_still_find():
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
    for text in (jwt, "Bearer " + jwt, "token=" + jwt, '{"t":"%s"}' % jwt, "a" + jwt, "x_-9" + jwt):
        assert scan_content_for_dlp_threats(text)["threat_detected"], text
        assert "[REDACTED_JWT]" in redact_secrets(text), text
    assert re.findall(EMAIL_PATTERN, "mail alice.b+x@mail.example.co.uk now, bob@ex.io.") == [
        "alice.b+x@mail.example.co.uk", "bob@ex.io"]
    combo = scan_for_secrets([{"role": "user", "content": "write to ops@example.com, api_key=abcd1234efgh5678"}])
    assert combo["threat_detected"] and "email" in combo["details"]
    assert not scan_for_secrets([{"role": "user", "content": "write to ops@example.com"}])["threat_detected"]
