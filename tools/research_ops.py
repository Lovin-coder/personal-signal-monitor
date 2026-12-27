"""One local, read-only inspection. No mailbox, notification, repair or task launch."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from psm import research_ops, retrieval


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",type=Path,default=retrieval.DB)
    parser.add_argument("--task",choices=sorted(retrieval.policy.TASKS))
    parser.add_argument("--hours",type=int,default=24)
    parser.add_argument("--event",action="store_true",help="include sanitized owner state from JSON stdin")
    args=parser.parse_args()
    try:
        event=json.loads(sys.stdin.buffer.read().decode("utf-8-sig")) if args.event else None
        result=research_ops.inspect(args.db,task=args.task,hours=args.hours,event=event)
    except Exception as exc:
        print(json.dumps({"advice":["UNKNOWN"],"error":type(exc).__name__,"read_only":True}))
        return 1
    print(json.dumps(result,ensure_ascii=False,separators=(",",":")))
    return 0


if __name__=="__main__":
    sys.exit(main())
