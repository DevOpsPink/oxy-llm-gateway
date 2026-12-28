"""
OXY ENGINE - SECURITY UTILITIES
================================
Critical security utilities for protecting sensitive data.

Features:
- SecretString: Protected string wrapper that prevents accidental logging
- log_error_safe: Safe error logging without secret leakage
- safe_text: A response body or message fit for a log line
- provider_error_log_fields: what a log line may say of a provider's error body (nothing,
  unless the organization's privacy mode is debug_full and the operator allowed it)
- database_error_summary: the status, the error's code and the request id of a failed
  database call, as short checked tokens: what a log line says instead of the body
- database_error_detail: the same, as the sentence a caller is told instead of the database's message
- mask_email, email_for_log, mail_error_log_fields: a recipient's address and a mail service's
  refusal in a log line: masked, and without the body, unless the operator turned on OXY_DEBUG_FULL_LOGS
- Encryption utilities for Redis cache

Author: Oxy contributors
"""

import hashlib
import base64
import os
import re
import structlog
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlsplit
from cryptography.fernet import Fernet

log = structlog.get_logger()


def redis_url_has_password(url: str) -> bool:
    """Whether a Redis URL carries a password, in its authority or as ?password=."""
    try:
        parts = urlsplit(url)
        return bool(parts.password or parse_qs(parts.query).get("password"))
    except ValueError:
        return False


class SecretString:
    """
    Protected string wrapper that prevents accidental logging of secrets.
    
    CRITICAL: Use this for ALL sensitive data (API keys, tokens, passwords).
    
    Features:
    - __str__ and __repr__ return "[REDACTED]"
    - Sentry/logging frameworks cannot capture the actual value
    - Must explicitly call .get() to access plaintext
    
    Example:
        api_key = SecretString("sk-proj-abc123...")
        print(api_key)  # Output: [REDACTED]
        headers = {"Authorization": f"Bearer {api_key.get()}"}  # Explicit access
    """
    
    __slots__ = ('_value',)
    
    def __init__(self, value: str):
        if not isinstance(value, str):
            raise TypeError(f"SecretString requires str, got {type(value)}")
        object.__setattr__(self, '_value', value)
    
    def get(self) -> str:
        """
        Get plaintext value.
        
        SECURITY: Only call this when you need to use the actual secret.
        Never pass the result to logging or serialization functions.
        """
        return object.__getattribute__(self, '_value')
    
    def __str__(self) -> str:
        return "[REDACTED]"
    
    def __repr__(self) -> str:
        return "SecretString([REDACTED])"
    
    def __eq__(self, other: Any) -> bool:
        if isinstance(other, SecretString):
            return self.get() == other.get()
        return False
    
    def __hash__(self) -> int:
        return hash(self.get())
    
    def __bool__(self) -> bool:
        return bool(self.get())
    
    def __len__(self) -> int:
        return len(self.get())
    
    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("SecretString is immutable")
    
    def __delattr__(self, name: str) -> None:
        raise AttributeError("SecretString is immutable")
    
    def __getstate__(self):
        """Prevent pickling with actual value."""
        return {"_value": "[REDACTED]"}
    
    def __setstate__(self, state):
        """Prevent unpickling."""
        raise RuntimeError("Cannot unpickle SecretString")


WITHHELD = "[REDACTED ERROR MESSAGE - CONTAINS SECRETS]"

# Anything containing one of these (in any case) is withheld whole: a body that echoes a key, a
# header or a credential is not worth the part of it that is harmless.
SECRET_MARKERS = (
    "sk-proj-", "sk-", "bearer ", "authorization:",
    "password=", "token=", "apikey=", "api_key=", "api-key", "secret=",
)
# Google API keys start with this exact, case-sensitive prefix.
GOOGLE_KEY_PREFIX = "AIza"


def safe_text(text: Any, limit: int = 200, scrub: tuple = ()) -> str:
    """
    A piece of text fit for a log line or an error: the values in `scrub` replaced, withheld
    whole when it still looks like it carries a secret, else cut to `limit` characters.

    This is what to call on an upstream response body, with the key the request was sent
    with in `scrub`: a server may echo a key of any shape, and only the caller knows it.
    log_error_safe, which takes a logger, an event name and an exception, is for exceptions
    (1.1.2 and before had three calls that handed it a body alone and so raised a TypeError
    instead of logging).
    """
    text = text if isinstance(text, str) else str(text)
    for secret in scrub:
        if secret and isinstance(secret, str):
            text = text.replace(secret, "[redacted]")
    lowered = text.lower()
    if GOOGLE_KEY_PREFIX in text or any(marker in lowered for marker in SECRET_MARKERS):
        return WITHHELD
    if len(text) > limit:
        return text[:limit] + "... (truncated)"
    return text


def debug_full_logs_allowed() -> bool:
    """The operator's switch for text in logs: OXY_DEBUG_FULL_LOGS set to 1, true or yes. Off unless set."""
    return os.getenv("OXY_DEBUG_FULL_LOGS", "false").lower() in ("1", "true", "yes")


def provider_text_for_log(
    text: Any,
    *,
    privacy_mode: Optional[str],
    api_key: Optional[str] = None,
    limit: int = 500,
) -> Optional[str]:
    """
    A provider's own words (an error body, a line of its stream) fit for a log line, or None.

    A provider's answer is free text and may echo part of the request, so it is text of the
    organization's, and it is logged only where text may be: privacy mode debug_full, with the
    operator's OXY_DEBUG_FULL_LOGS switch on, the same two conditions under which request_logs keeps
    prompt text. In zero_prompt_logging, metadata_only, an unknown or an unset mode the answer is
    None: the log line says the status and a redacted message and not the body.

    `text` may be a function that returns it, called only when the text may be logged (a streamed
    answer is read only on request). The key the request was sent with is removed from it.
    """
    if privacy_mode != "debug_full" or not debug_full_logs_allowed():
        return None
    if callable(text):
        text = text()
    return safe_text(text, limit, scrub=(api_key,))


def provider_error_log_fields(
    body: Any,
    *,
    privacy_mode: Optional[str],
    api_key: Optional[str] = None,
    limit: int = 500,
) -> dict:
    """Keyword arguments for the log line of a provider's error status: `error_body` when it may be logged, else none."""
    text = provider_text_for_log(body, privacy_mode=privacy_mode, api_key=api_key, limit=limit)
    return {} if text is None else {"error_body": text}


# A Postgres or PostgREST error code ("23505", "42501", "PGRST116") and a request id are short
# tokens; anything else the database answers in their place is text, and text is not logged.
_ERROR_CODE = re.compile(r"^[A-Za-z0-9_]{1,16}$")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


def database_error_summary(response: Any) -> dict:
    """
    What a log line about a failed call to the database (PostgREST) may say of the answer, always:
    `status_code`, the error's `postgrest_code` and the `request_id` of the call, the last two only
    when they are what they should be, short tokens. The body is not here: PostgREST puts the values
    of the row in it ("Key (email)=(someone@example.com) already exists."), so it goes through
    provider_error_log_fields like a provider's answer, and only in debug_full.
    """
    fields: dict = {"status_code": getattr(response, "status_code", None)}
    try:
        code = response.json().get("code")
    except Exception:
        code = None
    if isinstance(code, str) and _ERROR_CODE.match(code):
        fields["postgrest_code"] = code
    try:
        request_id = response.headers.get("x-request-id") or response.headers.get("request-id")
    except Exception:
        request_id = None
    if isinstance(request_id, str) and _REQUEST_ID.match(request_id):
        fields["request_id"] = request_id
    return fields


def database_error_detail(response: Any, what: str) -> str:
    """
    The sentence a caller is told about a failed database call, instead of the database's own message
    ("Key (email)=(someone@example.com) already exists."): what failed, the HTTP status, PostgREST's error
    code and the request id, the same tokens the log line carries, so that the one can be found from the other.
    """
    summary = database_error_summary(response)
    parts = []
    if summary.get("status_code") is not None:
        parts.append("HTTP %s" % summary["status_code"])
    if "postgrest_code" in summary:
        parts.append("code %s" % summary["postgrest_code"])
    if "request_id" in summary:
        parts.append("request id %s" % summary["request_id"])
    return "%s (%s)" % (what, ", ".join(parts)) if parts else what


def mask_email(address: Any) -> str:
    """'pat@example.com' becomes 'p***@example.com': the first letter and the domain, which is all a log line needs."""
    if not isinstance(address, str) or "@" not in address:
        return "[no address]"
    local, _, domain = address.strip().rpartition("@")
    if not local or not domain:
        return "[no address]"
    return local[0] + "***@" + domain


def email_for_log(address: Any) -> str:
    """A recipient's address as a log line carries it: masked, whole only while the operator's OXY_DEBUG_FULL_LOGS is on."""
    if isinstance(address, str) and debug_full_logs_allowed():
        return address
    return mask_email(address)


def mail_error_log_fields(response: Any, limit: int = 500) -> dict:
    """
    Keyword arguments for the log line of a mail service's refusal (SendGrid, Resend): the HTTP status, and
    the body, which may echo the recipient, only while the operator's OXY_DEBUG_FULL_LOGS is on.
    """
    fields: dict = {"status_code": getattr(response, "status_code", None)}
    if debug_full_logs_allowed():
        try:
            fields["error_body"] = safe_text(response.text, limit)
        except Exception:
            pass
    return fields


def log_error_safe(
    logger: structlog.BoundLogger,
    event: str,
    exc: Exception,
    **context
) -> None:
    """
    Safe error logging without secret leakage.
    
    CRITICAL: Use this instead of log.error(..., exc_info=True) in production.
    
    Features:
    - Does NOT log full stack trace (prevents local variable capture)
    - Logs only exception type and sanitized message
    - Truncates error messages to 200 chars
    - Redacts known secret patterns
    
    Args:
        logger: structlog logger instance
        event: Event name (e.g., "auth_failed")
        exc: Exception instance
        **context: Additional context to log
    
    Example:
        try:
            result = await api_call()
        except Exception as e:
            log_error_safe(log, "api_call_failed", e, user_id=user_id)
            raise HTTPException(...)
    """
    logger.error(
        event,
        error_type=type(exc).__name__,
        error_message=safe_text(str(exc), 200),
        exc_info=False,  # CRITICAL: Do not log stack trace
        **context
    )


class CacheEncryption:
    """
    Encryption utilities for Redis cache.
    
    CRITICAL: Encrypts sensitive data (API keys) before storing in Redis.
    Uses Fernet (symmetric encryption) with key derived from SUPABASE_KEY.
    
    Features:
    - Deterministic key derivation (same key every time)
    - Fast encryption/decryption
    - Protects against Redis compromise
    """
    
    def __init__(self, master_key: str):
        """
        Initialize encryption with master key.
        
        Args:
            master_key: Master key (typically SUPABASE_KEY) for key derivation
        """
        self._cipher = self._create_cipher(master_key)
    
    @staticmethod
    def _create_cipher(master_key: str) -> Fernet:
        """Derive encryption key from master key."""
        key_hash = hashlib.sha256(master_key.encode()).digest()
        fernet_key = base64.urlsafe_b64encode(key_hash)
        return Fernet(fernet_key)
    
    def encrypt(self, plaintext: str) -> str:
        """
        Encrypt plaintext string.
        
        Args:
            plaintext: String to encrypt
            
        Returns:
            Base64-encoded ciphertext
        """
        try:
            ciphertext_bytes = self._cipher.encrypt(plaintext.encode())
            return ciphertext_bytes.decode()
        except Exception as e:
            log.error("cache_encryption_failed", error_type=type(e).__name__)
            raise
    
    def decrypt(self, ciphertext: str) -> str:
        """
        Decrypt ciphertext string.
        
        Args:
            ciphertext: Base64-encoded ciphertext
            
        Returns:
            Plaintext string
        """
        try:
            plaintext_bytes = self._cipher.decrypt(ciphertext.encode())
            return plaintext_bytes.decode()
        except Exception as e:
            log.error("cache_decryption_failed", error_type=type(e).__name__)
            raise


def sanitize_error_for_client(error: Exception, include_details: bool = False) -> dict:
    """
    Sanitize error for client response.
    
    CRITICAL: Never expose internal error details to clients.
    
    Args:
        error: Exception instance
        include_details: If True, include sanitized error type (for development)
        
    Returns:
        dict with "error" and "type" keys
    """
    if include_details:
        error_type = type(error).__name__
        return {
            "error": "Internal server error",
            "type": "internal_error",
            "debug_type": error_type  # Only for development
        }
    
    return {
        "error": "Internal server error",
        "type": "internal_error"
    }

