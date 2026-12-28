"""
The one writer of tool_call_logs.

A call's arguments and result are the caller's content, so what a row keeps of them
follows the organization's privacy mode (core/privacy_logging.tool_call_columns).
Every route writes the table through here, so no route can skip the rule:
tests/test_tool_call_log_privacy.py fails on a write anywhere else.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from core import resources
from core.privacy_logging import tool_call_columns


async def write_tool_call_log(
    *,
    privacy_mode: Optional[str],
    parameters: Any,
    result: Any,
    redact: Callable[[str], str],
    **columns: Any,
) -> None:
    """One row. `columns` are the row's other columns, which hold nothing of the call's content."""
    await resources.supabase.table("tool_call_logs").insert({
        **columns,
        **tool_call_columns(privacy_mode, parameters, result, redact),
    }).execute()
