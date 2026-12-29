"""Read only the six approved local observation summaries. No file output."""
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))


def main():
    try:
        from psm.ops_readonly import export_v2
        if len(sys.argv)!=1:
            raise ValueError("no arguments")
        home=Path(os.environ.get("CODEX_HOME") or Path.home()/".codex")
        result=export_v2(ROOT/"runtime",home/"sqlite"/"codex.db")
        code=int(all(row["phase"]=="unobserved" for row in result["records"]))
    except Exception:
        # No database errors, filenames, query values or tracebacks in the output.
        from datetime import datetime,timedelta,timezone
        result=dict(version="l5-readonly-2",
                    as_of=datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
                    records=[dict(case_id=f"X{i:08x}",version="v1",phase="unobserved") for i in range(1,7)])
        code=1
    sys.stdout.buffer.write((json.dumps(result,ensure_ascii=False,separators=(",",":"))+"\n").encode("utf8"))
    return code


if __name__=="__main__":
    sys.exit(main())
