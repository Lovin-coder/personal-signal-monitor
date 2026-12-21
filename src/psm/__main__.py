import argparse
import importlib
from . import __version__


def main(argv=None):
    modules = ("knowledge", "signals", "winter_review", "job_review", "review_changes",
               "inbox", "outreach", "retrieval", "outages", "check", "watch")
    cli = argparse.ArgumentParser(prog="psm", description="PSM 个人任务与资料管理")
    cli.add_argument("--version", action="version", version=__version__)
    cli.add_argument("command", choices=modules)
    cli.add_argument("args", nargs=argparse.REMAINDER)
    a = cli.parse_args(argv)
    module = "note_watch" if a.command=="watch" else a.command
    return importlib.import_module("psm."+module).main(a.args)


if __name__ == "__main__":
    raise SystemExit(main())
