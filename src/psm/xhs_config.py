"""Resource settings only. Accounts, access and recovery rules are not configurable here."""
import json
from pathlib import Path

FILE = Path(__file__).resolve().parents[2] / "config/retrieval.json"
DEFAULTS = {
    "window_seconds": 1800,
    "global_limit": 30,
    "instance_limit": 18,
    "global_concurrency": 2,
    "instance_concurrency": 1,
    "task_limits": {
        "public_search_manual": 16,
        "phd_admissions": 16,
        "interview_inbox": 16,
        "bank_and_cmb_internship": 14,
        "winter_internship": 14,
        "hainan666": 8
    },
    "queue": {
        "enabled": True,
        "busy_wait_seconds": 60,
        "detail_wait_seconds": 90,
        "manual_budget_wait_seconds": 300,
        "priority": {
            "interview_inbox": 3,
            "public_search_manual": 2,
            "phd_admissions": 2,
            "bank_and_cmb_internship": 1,
            "winter_internship": 1,
            "hainan666": 0
        }
    },
    "comments": {
        "standard": {
            "limit": 20,
            "reply_limit": 8
        },
        "focused": {
            "limit": 40,
            "reply_limit": 15
        },
        "deep": {
            "limit": 60,
            "reply_limit": 25
        }
    },
    "cache_seconds": {
        "search": 1800,
        "detail": 1800,
        "live_search": 1200,
        "live_detail": 1200,
        "history_search": 3600,
        "history_detail": 7200,
        "profile": 7200,
        "partial": 300
    }
}

def _object(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate settings")
    return values


def _merge(base, changes):
    if not isinstance(changes, dict) or changes.keys() - base.keys():
        raise ValueError("unknown settings")
    result = {}
    for name, default in base.items():
        value = changes.get(name, default)
        if isinstance(default, dict):
            value = _merge(default, value)
        elif type(value) is not type(default) or (type(value) is int and not 0 <= value <= 86400):
            raise ValueError("invalid value")
        result[name] = value
    return result


def load(path=FILE):
    if not path.exists():
        return _merge(DEFAULTS, {})
    parsed = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_object)
    if not isinstance(parsed, dict) or set(parsed) != {"xhs"}:
        raise ValueError("expected xhs settings")
    cfg = _merge(DEFAULTS, parsed["xhs"])
    if (not 1 <= cfg["instance_limit"] <= cfg["global_limit"]
            or not 1 <= cfg["window_seconds"]
            or cfg["global_concurrency"] not in (1, 2) or cfg["instance_concurrency"] != 1
            or not all(1 <= n <= cfg["global_limit"] for n in cfg["task_limits"].values())):
        raise ValueError("invalid limits")
    queue = cfg["queue"]
    if max(queue["priority"].values()) > 3 or any(
            v > 600 for k, v in queue.items() if k.endswith("_seconds")):
        raise ValueError("invalid queue settings")
    prev = (0, 0)
    for tier in cfg["comments"].values():
        a, b = tier["limit"], tier["reply_limit"]
        if not (prev[0] <= a <= 300 and prev[1] <= b <= 300 and a and b):
            raise ValueError("invalid comment depth")
        prev = a, b
    if min(cfg["cache_seconds"].values()) < 1 or cfg["cache_seconds"]["partial"] > 300:
        raise ValueError("invalid cache settings")
    return cfg


# Each command-line RPC starts a fresh process. An invalid edit must not block
# other providers, a pending end/receipt, or silently grant XHS access.
ERROR = None
try:
    CONFIG = load()
except (OSError, ValueError, RecursionError):
    ERROR = "invalid_config"
    CONFIG = DEFAULTS
