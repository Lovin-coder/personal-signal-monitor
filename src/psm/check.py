"""Read-only local connectivity prerequisites and snapshot. Never report a login as tested."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
from contextlib import closing
from . import __version__, knowledge, signals

def summary(path,table,group):
    if not path.is_file():
        return None
    try:
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
            return dict(db.execute(f"SELECT {group},COUNT(*) FROM {table} GROUP BY {group}"))
    except sqlite3.Error:
        return {"unreadable":True}

def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    ap.parse_args(argv)
    base=knowledge.BASE.resolve()
    root=base/"runtime"
    home=Path.home()/".codex"/"skills"
    local=Path(os.environ["LOCALAPPDATA"]) if os.environ.get("LOCALAPPDATA") else None
    scripts=home/"interview-inbox"/"scripts"
    pending=summary(root/"signals.sqlite3","alerts","state")
    data={"psm":__version__,"python":sys.version.split()[0],
          "local_checks_only":True,"project":knowledge.read_config()["name"],
          "public_input_types":list(signals.TASKS),
          "signal_receipts":pending,"knowledge":summary(root/"knowledge/ideas.sqlite3","ideas","state"),
          "inbox":summary(local/"CodexInterviewInbox"/"inbox.db","queue","state") if local else None,
          "outreach_manifest_ready":(root/"outreach"/"state.json").is_file(),
          "optional_windows_components":{
          "163_server":bool(local and (local/"CodexMail163/server.py").is_file()),
          "resume_mail":(home/"resume-mail"/"SKILL.md").is_file(),
          **{x:(scripts/x).is_file() for x in ("inbox.py","report.py","online.py")},
          **{x:importlib.util.find_spec(x) is not None for x in ("markdown_it","bs4","pymupdf","playwright")}}}
    print(json.dumps(data,ensure_ascii=False,indent=2))
    return int(any(isinstance(data[x],dict) and data[x].get('unreadable') for x in ("inbox","knowledge","signal_receipts")))
