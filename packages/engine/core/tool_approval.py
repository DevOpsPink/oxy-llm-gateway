"""
A person approves one exact tool call (docs/adr/0001-tool-approval.md).

A request is the canonical JSON of everything that decides what runs. The database hashes
and stores that text (fn_claim_tool_approval), the person reads it (shown) and, once it is
approved, the body sent to the tool server is built from the stored text (request_body).
A changed byte is a new request.
"""

from __future__ import annotations

import json
import unicodedata
from datetime import datetime, timezone
from typing import Any, Dict, Optional

MAX_REQUEST_BYTES = 64 * 1024

# Characters a person cannot see, cannot tell from a space, or that reorder what they see: the
# Unicode categories for controls, formats (bidirectional marks and tags among them), line and
# paragraph separators, spaces other than U+0020, private and unassigned code points, and the
# blank letters and selectors outside those categories.
_HIDDEN_CATEGORIES = {"Cc", "Cf", "Cs", "Co", "Cn", "Zs", "Zl", "Zp"}
_HIDDEN_RANGES = (
    (0x034F, 0x034F), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F), (0x2800, 0x2800),
    (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0), (0xE0100, 0xE01EF),
)


class RequestTooLarge(ValueError):
    """The whole call has to fit what a person can be asked to read."""


def canonical_json(value: Any) -> str:
    """Sorted keys, no spaces, UTF-8 characters as they are. NaN and infinity are refused."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def canonical_request(
    *,
    organization_id: str,
    tool_id: str,
    destination: str,
    tool_name: str,
    parameters: Dict[str, Any],
    agent_session_id: str,
    requested_by: str,
) -> str:
    """The text that is hashed, stored and shown. Raises ValueError for a value JSON or UTF-8
    cannot carry, RequestTooLarge above MAX_REQUEST_BYTES."""
    text = canonical_json({
        "agent_session_id": agent_session_id,
        "destination": destination,
        "organization_id": str(organization_id),
        "parameters": parameters,
        "requested_by": str(requested_by),
        "tool_id": str(tool_id),
        "tool_name": tool_name,
    })
    if len(text.encode("utf-8")) > MAX_REQUEST_BYTES:  # a lone surrogate raises here
        raise RequestTooLarge(f"the call is larger than {MAX_REQUEST_BYTES} bytes")
    return text


def request_body(stored: str) -> bytes:
    """The body sent to the tool server, from the stored request and nothing else."""
    request = json.loads(stored)
    return canonical_json({"tool": request["tool_name"], "parameters": request["parameters"]}).encode("utf-8")


def _hidden(char: str) -> bool:
    if char == " ":
        return False
    if unicodedata.category(char) in _HIDDEN_CATEGORIES:
        return True
    # A right-to-left letter or Arabic digit is visible, and reorders what stands around it.
    if unicodedata.bidirectional(char) in ("R", "AL", "AN"):
        return True
    code = ord(char)
    return any(low <= code <= high for low, high in _HIDDEN_RANGES)


def _escaped(char: str) -> str:
    units = char.encode("utf-16-be", "surrogatepass")
    return "".join("\\u%04x" % int.from_bytes(units[i:i + 2], "big") for i in range(0, len(units), 2))


def shown(stored: Optional[str]) -> Optional[str]:
    """The stored request as a person should read it: every hidden character written as
    \\uXXXX. It is still JSON and parses to the same request."""
    if stored is None:
        return None
    return "".join(_escaped(c) if _hidden(c) else c for c in stored)


def shown_in_slack(text: Optional[str]) -> str:
    """`shown`, for a Slack message: the text stays plain text there."""
    return ((shown(text) or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace("`", "\\u0060"))


def effective_status(row: Dict[str, Any], now: Optional[datetime] = None) -> str:
    """The stored status, or "expired" for a waiting or approved request past its time. The
    database decides what runs, by its own clock; this is what a reader is told."""
    status = row.get("status")
    expires_at = row.get("expires_at")
    if status in ("pending", "approved") and expires_at:
        deadline = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
        if (now or datetime.now(timezone.utc)) >= deadline:
            return "expired"
    return status


def approval_view(row: Dict[str, Any]) -> Dict[str, Any]:
    """What the API tells about a request. The call itself is given only as `shown`, and the
    tool's name, which its server chose, is written the same way."""
    return {
        "id": row.get("id"),
        "organization_id": row.get("organization_id"),
        "tool_id": row.get("tool_id"),
        "tool_name": shown(row.get("tool_name")),
        "agent_session_id": row.get("agent_session_id"),
        "requested_by": row.get("requested_by"),
        "risk_level": row.get("risk_level"),
        "status": effective_status(row),
        "created_at": row.get("created_at"),
        "expires_at": row.get("expires_at"),
        "decided_by": row.get("approved_by"),
        "decided_at": row.get("approved_at"),
        "rejection_reason": row.get("rejection_reason"),
        "used_at": row.get("used_at"),
        "outcome": row.get("outcome"),
        "request_sha256": row.get("request_hash"),
        "request": shown(row.get("request_canonical")),
    }
