"""Project entry point for the installed Windows interview inbox.

Only scan and take can read mail. Delivery actions update the original local
queue, never send a message, and must not be retried automatically.
"""

import argparse
import json
import os
import re
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path


KEYED = ("take", "sending", "sent", "skip", "local", "uncertain", "release")
COMMANDS = ("doctor", "status", "scan", *KEYED)


def _error(reason):
    print(json.dumps({"ok": False, "error": reason}))
    return 1


def _status(database):
    # The skill's connect() creates missing directories, tables and databases.
    # A diagnostic must not initialize a new cursor or repair a damaged store.
    if not database.is_file():
        return _error("inbox_state_missing")
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=8)) as db:
            counts = dict(db.execute("SELECT state, count(*) FROM queue GROUP BY state"))
    except sqlite3.Error:
        return _error("inbox_state_unreadable")
    print(json.dumps(counts))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=COMMANDS)
    parser.add_argument("key", nargs="?", help="20 lowercase hexadecimal digits for a queue action")
    args = parser.parse_args(argv)
    if args.action in KEYED:
        if not re.fullmatch(r"[0-9a-f]{20}", args.key or ""):
            parser.error("expected one valid queue key")
    elif args.key is not None:
        parser.error("this action takes no key")

    base = Path(os.environ.get("LOCALAPPDATA", ""))
    if not base.is_absolute():
        return _error("absolute_LOCALAPPDATA_required")
    database = base / "CodexInterviewInbox" / "inbox.db"
    if args.action == "status":
        return _status(database)

    app = base / "CodexMail163"
    python = app / "venv" / "Scripts" / "python.exe"
    script = Path.home() / ".codex" / "skills" / "interview-inbox" / "scripts" / "inbox.py"
    checks = {
        "interpreter": python.is_file(),
        "skill": script.is_file(),
        "mcp_server": (app / "server.py").is_file(),
    }
    if args.action == "doctor":
        ready = all(checks.values())
        print(json.dumps({"ok": ready, **checks, "state_exists": database.is_file()}))
        return 0 if ready else 1
    if not checks["interpreter"] or not checks["skill"]:
        return _error("inbox_installation_incomplete")
    if args.action in ("scan", "take") and not checks["mcp_server"]:
        return _error("inbox_mcp_server_missing")

    command = [str(python), "-E", "-s", "-X", "utf8", str(script), args.action]
    if args.key is not None:
        command.append(args.key)
    # The installed script owns the cursor, claims, timeouts, and transitions.
    # Inherit stdout directly so no extra copy of message content is retained.
    try:
        return subprocess.run(command, shell=False, stdin=subprocess.DEVNULL, check=False).returncode
    except OSError:
        return _error("inbox_process_start_failed")


if __name__ == "__main__":
    raise SystemExit(main())
