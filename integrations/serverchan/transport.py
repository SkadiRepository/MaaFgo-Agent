"""Optional Server酱 notification transport.

The public ``send`` function is deliberately silent: it never raises, prints,
or writes files, and only returns one of ``sent``, ``invalid_key``,
``rejected``, or ``unavailable``.
"""

import http.client
import json
import math
import re
import ssl
import time
from urllib.parse import urlencode

MAX_RESPONSE_BYTES = 64 * 1024
MAX_RETRIES = 2
_RETRY_BACKOFF_SECONDS = (0.25, 0.5)

_RESULTS = frozenset({"sent", "invalid_key", "rejected", "unavailable"})

# Keys are matched as whole ASCII strings. ``fullmatch`` (rather than ``$``)
# rejects trailing newlines and every path/control/query character.
_SCX_RE = re.compile(r"scx-([1-9][0-9]{0,19})-([A-Za-z0-9_-]+)")
_SCTP_RE = re.compile(r"sctp([0-9]+)t([A-Za-z0-9_-]+)")
_SCT_RE = re.compile(r"SCT([A-Za-z0-9_-]+)")


def _resolve_target(key: object) -> tuple[str, str] | None:
    """Return the fixed (host, path) for a valid SendKey, else None."""
    if not isinstance(key, str):
        return None

    match = _SCX_RE.fullmatch(key)
    if match is not None:
        uid = match.group(1)
        return f"{uid}.max.ft07.com", f"/{key}.send"

    match = _SCTP_RE.fullmatch(key)
    if match is not None:
        uid = match.group(1)
        return f"{uid}.push.ft07.com", f"/send/{key}.send"

    if _SCT_RE.fullmatch(key) is not None:
        return "sctapi.ftqq.com", f"/{key}.send"

    return None


def _is_zero(value: object) -> bool:
    """Accept only a JSON integer zero, never false/0.0/'0'."""
    return type(value) is int and value == 0


def _is_success_payload(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False

    # Any explicit top-level error signal makes the response a rejection.
    if "code" in payload and not _is_zero(payload["code"]):
        return False
    if "errno" in payload and not _is_zero(payload["errno"]):
        return False

    # A top-level code 0 can still hide a delivery failure in data.errno.
    data = payload.get("data")
    if isinstance(data, dict) and "errno" in data and not _is_zero(data["errno"]):
        return False

    # At least one documented top-level success marker must be present.
    return _is_zero(payload.get("code")) or _is_zero(payload.get("errno"))


def _response_is_success(raw: bytes) -> bool:
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except Exception:
        return False
    return _is_success_payload(payload)


def _attempt(
    target: tuple[str, str], payload: bytes, timeout: float
) -> tuple[str, bool]:
    """Perform one POST. Returns (result, retryable)."""
    host, path = target
    conn = None
    response = None
    try:
        context = ssl.create_default_context()
        conn = http.client.HTTPSConnection(host, timeout=timeout, context=context)
        conn.request(
            "POST",
            path,
            body=payload,
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
                "Accept": "application/json",
            },
        )
        response = conn.getresponse()
        status = getattr(response, "status", None)
        if not isinstance(status, int):
            getcode = getattr(response, "getcode", None)
            if callable(getcode):
                status = getcode()

        if 500 <= status <= 599:
            return "unavailable", True
        if not 200 <= status <= 299:
            # Redirects are never followed; 3xx is a rejection like other
            # non-2xx responses.
            return "rejected", False

        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if not isinstance(raw, (bytes, bytearray)) or len(raw) > MAX_RESPONSE_BYTES:
            return "rejected", False
        if _response_is_success(bytes(raw)):
            return "sent", False
        return "rejected", False
    except (OSError, http.client.HTTPException):
        # Connection, TLS, timeout, and incomplete-read failures are transient.
        return "unavailable", True
    except Exception:
        return "unavailable", False
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:
                pass
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _send(
    key: object,
    title: object,
    body: object,
    *,
    timeout: object,
    retries: object,
) -> str:
    target = _resolve_target(key)
    if target is None:
        return "invalid_key"
    if not isinstance(title, str) or not isinstance(body, str):
        return "unavailable"

    try:
        payload = urlencode(
            {"title": title, "desp": body},
            encoding="utf-8",
            errors="strict",
        ).encode("ascii")
    except Exception:
        return "unavailable"

    try:
        timeout_value = float(timeout)
    except Exception:
        return "unavailable"
    if not math.isfinite(timeout_value) or timeout_value <= 0:
        return "unavailable"

    if isinstance(retries, bool):
        retries_value = 0
    else:
        try:
            retries_value = int(retries)
        except Exception:
            retries_value = 0
    retries_value = max(0, min(MAX_RETRIES, retries_value))
    attempts = retries_value + 1

    last_result = "unavailable"
    for attempt in range(attempts):
        result, retryable = _attempt(target, payload, timeout_value)
        if result not in _RESULTS:
            result, retryable = "unavailable", False
        last_result = result
        if not retryable:
            return result
        if attempt + 1 < attempts:
            delay = _RETRY_BACKOFF_SECONDS[
                min(attempt, len(_RETRY_BACKOFF_SECONDS) - 1)
            ]
            try:
                time.sleep(delay)
            except Exception:
                pass

    return last_result if last_result in _RESULTS else "unavailable"


def send(
    key: str, title: str, body: str, *, timeout: float = 4, retries: int = 1
) -> str:
    """Send one Server酱 notification without surfacing secrets or errors."""
    try:
        return _send(key, title, body, timeout=timeout, retries=retries)
    except Exception:
        return "unavailable"
