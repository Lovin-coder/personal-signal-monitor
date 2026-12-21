"""Daily free-only allowance per Zhihu search API. All SQLite updates use the caller's lock."""
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess

from .signals import CST

SEARCH = ("zhihu_search", "global_search")
SCHEMA = """
CREATE TABLE IF NOT EXISTS zhihu_daily(
    day TEXT NOT NULL, tool TEXT NOT NULL, total INTEGER, used INTEGER,
    remaining INTEGER, available INTEGER, checked_at TEXT, check_error TEXT, retry_ts REAL,
    PRIMARY KEY(day,tool));
CREATE TABLE IF NOT EXISTS call_diagnostics(
    call_id TEXT PRIMARY KEY REFERENCES calls(id), reason TEXT, error_code TEXT);
"""


class QuotaError(Exception):
    pass


def fetch(names):
    """Run with the local connector's Python, not the project's Python environment."""
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    python = local / "CodexResearchMCP/venv/Scripts/python.exe"
    if not local.is_absolute() or not python.is_file():
        raise QuotaError("NO_CONNECTOR")
    result = subprocess.run(
        [str(python), "-I", "-B", "-X", "utf8", str(Path(__file__).with_name("_quota_request.py")), *names],
        stdin=subprocess.DEVNULL, capture_output=True, encoding="utf8", timeout=18, check=True)
    response = json.loads(result.stdout)
    if response.get("error"):
        raise QuotaError(response["error"])
    return response["quotas"]


def error_code(value):
    # Error codes are metadata. Never accept arbitrary error text or opaque IDs.
    if isinstance(value, (str, int)) and re.fullmatch(r"-?[0-9]{1,6}", str(value)) and int(value) not in (0,200):
        return str(value)
    if isinstance(value, str) and value in {
        "InvalidParameter", "InvalidApiKey", "Throttling", "Throttling.RateQuota",
        "Throttling.AllocationQuota", "Arrearage", "AccessDenied", "ServiceUnavailable",
        "InternalError", "InvalidParameterValue", "InvalidRequest", "PermissionDenied",
        "InvalidParameter.DataInspection", "InvalidAccessKeyId.NotFound", "Forbidden", "NotFound",
        "InternalServerError", "BadRequest", "UnsupportedOperation", "RequestTimeout", "Timeout",
        "GatewayTimeout", "Throttling.RateLimit", "LimitExceeded", "TooManyRequests",
        "RateLimitExceeded", "InsufficientBalance", "QuotaExceeded", "FreeTierOnly",
        "AllocationQuota.FreeTierOnly", "AllocationQuotaExceeded", "Throttling.RejectInArrearage",
        "DataInspectionFailed", "ModelNotFound", "InvalidAccessKeyId", "InvalidArgument",
        "NO_CONNECTOR", "NO_AUTH", "INVALID_SCOPE", "INVALID_RESPONSE", "QUOTA_QUERY_FAILED",
        "QUOTA_MISSING", "DAY_CHANGED",
        "RATE_LIMIT_SEARCH_QPS", "QUOTA_USER_DAILY_FREE", "BILLING_INSUFFICIENT_BALANCE",
        "TAVILY_FREE_LIMIT", "TAVILY_USAGE_UNAVAILABLE", "INVALID_RESERVATION",
    }:
        return value
    return None


def check(names):
    try:
        payload = fetch(names)
        if not isinstance(payload, dict):
            raise ValueError
    except QuotaError as exc:
        code = error_code(str(exc)) or "QUOTA_QUERY_FAILED"
        return {name: code for name in names}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        return {name: "QUOTA_QUERY_FAILED" for name in names}
    out = {}
    for name in names:
        if name not in payload:
            out[name] = "QUOTA_MISSING"
            continue
        row = payload[name]
        if not isinstance(row, dict) or not all(
                type(row.get(k)) is int and 0 <= row[k] <= 10**10
                for k in ("total", "used", "remaining")) or (
                row["remaining"] != max(0, row["total"] - row["used"])):
            out[name] = "INVALID_RESPONSE"
            continue
        out[name] = {k: row[k] for k in ("total", "used", "remaining")}
    return out


def day(clock):
    return clock.astimezone(CST).date().isoformat()


def midnight(clock):
    tomorrow = clock.astimezone(CST).date() + dt.timedelta(days=1)
    return dt.datetime.combine(tomorrow, dt.time(), tzinfo=CST).isoformat()


def read(db, tool, clock):
    return db.execute("SELECT * FROM zhihu_daily WHERE day=? AND tool=?",
                      (day(clock), tool)).fetchone()


def update(db, tool, clock, observation):
    # Even a stale concurrent response must never add back an already reserved call.
    key = day(clock), tool
    stamp = clock.astimezone(CST).isoformat()
    if isinstance(observation, str):
        db.execute("""INSERT INTO zhihu_daily(day,tool,checked_at,check_error,retry_ts)
                      VALUES(?,?,?,?,?) ON CONFLICT(day,tool) DO UPDATE SET
                      checked_at=excluded.checked_at,check_error=excluded.check_error,
                      retry_ts=excluded.retry_ts WHERE available IS NULL OR available>0""",
                   (*key, stamp, observation, clock.timestamp()+60))
        return
    db.execute("""INSERT INTO zhihu_daily(day,tool,total,used,remaining,available,checked_at)
                  VALUES(?,?,?,?,?,?,?) ON CONFLICT(day,tool) DO UPDATE SET
                  total=excluded.total,used=excluded.used,remaining=excluded.remaining,
                  available=min(coalesce(available,excluded.available),excluded.available),
                  checked_at=excluded.checked_at,check_error=NULL,retry_ts=NULL""",
               (*key, observation["total"], observation["used"], observation["remaining"],
                observation["remaining"], stamp))


def exhausted(db, tool, clock):
    db.execute("""INSERT INTO zhihu_daily(day,tool,available) VALUES(?,?,0)
                  ON CONFLICT(day,tool) DO UPDATE SET available=0,check_error=NULL,retry_ts=NULL""",
               (day(clock), tool))


def status(db, clock):
    result = {}
    for tool in SEARCH:
        row = read(db, tool, clock)
        info = dict(row) if row else {"day": day(clock), "tool": tool, "available": None}
        retry = info.pop("retry_ts", None)
        info["retry_at"] = (midnight(clock) if info["available"] == 0 else
                            dt.datetime.fromtimestamp(retry, CST).isoformat() if retry else None)
        result[tool] = info
    return result
