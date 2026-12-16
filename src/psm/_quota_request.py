"""Isolated read-only query, launched under the installed research MCP's venv.

Never send caller-supplied URLs or return account credentials, headers or text.
"""
import json
from pathlib import Path
import sys
import time

ENDPOINT = "https://developer.zhihu.com/api/v1/quota"


def request(names):
    if not names or not set(names) <= {"zhihu_search", "global_search"}:
        return {"error": "INVALID_SCOPE"}
    # Reuse the connector's existing local authentication path, never the CLI or logs.
    # sys.prefix is the venv directory even when the interpreter is a symlink.
    base = Path(sys.prefix).resolve().parent
    if base.name != "CodexResearchMCP":
        return {"error": "NO_CONNECTOR"}
    sys.path.insert(0, str(base))
    import providers
    import httpx
    key = providers.get("zhihu")
    if not key:
        return {"error": "NO_AUTH"}
    with httpx.Client(timeout=10, follow_redirects=False) as client:
        response = client.get(ENDPOINT, params={"APIIDs": ",".join(names)}, headers={
            "Authorization": "Bearer " + key, "X-Request-Timestamp": str(int(time.time()))})
    try:
        data = {k.lower(): v for k, v in response.json().items()}
    except (ValueError, AttributeError):
        data = {}
    code = str(data.get("code", ""))
    if not response.is_success or code not in ("0", "200"):
        if code not in ("0", "200") and code.isascii() and code.isdigit() and len(code) <= 6:
            return {"error": code}
        return {"error": str(response.status_code) if not response.is_success else "INVALID_RESPONSE"}
    result = {}
    for item in data.get("data") or []:
        if not isinstance(item, dict):
            continue
        row = {k.lower().replace("_", ""): v for k, v in item.items()}
        name = row.get("apiid")
        if name not in names:
            continue
        if name in result:
            return {"error": "INVALID_RESPONSE"}
        result[name] = {}
        for src, dst in (("totalquota", "total"), ("totalused", "used"), ("remainingquota", "remaining")):
            value = str(row.get(src, ""))
            if value.isascii() and value.isdigit() and len(value) <= 10:
                result[name][dst] = int(value)
    return {"quotas": result}


if __name__ == "__main__":
    try:
        output = request(sys.argv[1:])
    except Exception:
        output = {"error": "QUOTA_QUERY_FAILED"}
    print(json.dumps(output))
