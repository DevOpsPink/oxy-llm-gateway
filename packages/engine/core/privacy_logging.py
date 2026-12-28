"""
Centralized privacy-aware logging sanitizer.

Modes:
- zero_prompt_logging: drop all raw text; keep minimal metadata only.
- metadata_only: drop raw text; keep sizes/timings/metadata.
- debug_full: may store text only if debug logging is explicitly allowed.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, Optional

from security_utils import debug_full_logs_allowed


def _debug_full_allowed_env() -> bool:
    return debug_full_logs_allowed()

DEBUG_FULL_ALLOWED = _debug_full_allowed_env()

PRIVACY_MODES = {"zero_prompt_logging", "metadata_only", "debug_full"}
DEFAULT_MODE = "metadata_only"


def tool_call_columns(
    privacy_mode: Optional[str],
    parameters: Any,
    result: Any,
    redact: Callable[[str], str],
) -> Dict[str, Any]:
    """
    What a tool_call_logs row keeps of a call's arguments and result. Both are the
    caller's content, as a prompt is: nothing unless the organization is in
    debug_full and the operator allows it, and then with detected secrets redacted.
    Every write to that table takes these two columns from here.
    """
    if privacy_mode != "debug_full" or not _debug_full_allowed_env():
        return {"input_parameters": {}, "output_result": None}
    kept = _redacted(parameters, redact)
    return {"input_parameters": {} if kept is None else kept, "output_result": _redacted(result, redact)}


def _redacted(value: Any, redact: Callable[[str], str]) -> Any:
    if value is None:
        return None
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    # A private key is matched by its header line only: redaction would leave its body.
    if "PRIVATE KEY" in text:
        return {"redacted": True}
    clean = redact(text)
    if isinstance(value, str):
        return clean
    try:
        return json.loads(clean)
    except ValueError:
        # Redaction broke the JSON (a number taken for a card number).
        return {"redacted": True}


def sanitize_event_for_logging(
    *,
    privacy_mode: Optional[str],
    event: Dict[str, Any],
    debug_full_allowed: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    Return a payload safe to persist based on privacy_mode.

    The event may contain:
    - prompt_text, response_text (optional, may be None)
    - token counts, timing, ids, model/provider, status, cost_tags, etc.
    """
    mode = privacy_mode if privacy_mode in PRIVACY_MODES else DEFAULT_MODE
    allow_debug = _debug_full_allowed_env() if debug_full_allowed is None else debug_full_allowed

    payload = {k: v for k, v in event.items() if k not in ("prompt_text", "response_text")}
    payload["privacy_mode"] = mode

    if mode == "debug_full" and allow_debug:
        # Store text as-is (respect explicit debug allowance)
        payload["prompt_snapshot"] = event.get("prompt_text")
        payload["response_snapshot"] = event.get("response_text")
    else:
        # Always drop raw text in zero_prompt_logging/metadata_only
        payload["prompt_snapshot"] = None
        payload["response_snapshot"] = None

    # Ensure no stray raw fields remain
    payload.pop("prompt_text", None)
    payload.pop("response_text", None)

    return payload
