import argparse
import importlib
from . import __version__


def main(argv=None):
    modules = ("knowledge", "signals", "winter_review", "inbox", "outreach", "retrieval", "outages", "check")
    cli = argparse.ArgumentParser(prog="psm", description="PSM 个人任务与资料管理")
    cli.add_argument("--version", action="version", version=__version__)
    cli.add_argument("command", choices=modules)
    cli.add_argument("args", nargs=argparse.REMAINDER)
    a = cli.parse_args(argv)
    return importlib.import_module("psm."+a.command).main(a.args)


if __name__ == "__main__":
    raise SystemExit(main())
