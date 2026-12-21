"""Read-only windowed metrics for PSM retrieval calls, including the web baseline."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import sqlite3
import sys

if __package__:
    from .trial_stats import TASKS, boundary
else:
    from trial_stats import TASKS, boundary


DEFAULT_DB = Path(__file__).resolve().parents[1] / "runtime/retrieval.sqlite3"
PROVIDERS = ("xhs", "zhihu", "bailian", "baidu", "baidu_fetch", "firecrawl", "tavily", "web")
SKIPS = ("cache", "blocked", "busy", "stale")
FAILURES = ("error", "timeout", "verification", "login", "quota", "restricted")
STATUSES = ("success", "partial", "running", "unknown", *FAILURES, *SKIPS)
BASIS = (
    "仅含本机调度已记录的请求，按发起时间左闭右开。网页检索 web 单列作对照。"
    "成功率为完整成功除以有结论的调用，部分成功计入分母，进行中及结果未知不计入分母。"
    "缓存、拦截、忙碌和旧缓存不算实际调用。额度仅按服务商和工具明确回传的单位分别累加，"
    "缺失不推算为零。有效信息限成功或部分成功且已关联的事件，按事件指纹去重。"
    "独有指在对应表中仅一行独立取得该事件，合计按服务商判断，包含 web。"
    "没有记录不能推断零消耗或云端未检出。"
)


class Metrics:
    def __init__(self):
        self.states = Counter(dict.fromkeys(STATUSES, 0))
        self.units = defaultdict(Decimal)
        self.measured = 0
        self.events = set()

    def record(self, state, quantity, unit):
        self.states[state] += 1
        if state in SKIPS or quantity is None or not unit:
            return
        amount = Decimal(str(quantity))
        if amount.is_finite() and amount >= 0:
            self.units[unit] += amount
            self.measured += 1

    def result(self, frequency):
        states = self.states
        failed = sum(states[name] for name in FAILURES)
        finished = states["success"] + states["partial"] + failed
        calls = finished + states["running"] + states["unknown"]
        exclusive = sum(frequency[event] == 1 for event in self.events)
        return {
            "calls": calls, "success": states["success"], "partial": states["partial"],
            "failed": failed, "finished": finished,
            "success_rate": round(states["success"] / finished, 6) if finished else None,
            "states": dict(states),
            "measured_calls": self.measured, "unmeasured_calls": calls - self.measured,
            "units": {k: float(v) for k, v in sorted(self.units.items())} or None,
            "findings": len(self.events), "exclusive": exclusive,
            "shared": len(self.events) - exclusive,
        }


def summarize(groups):
    # Events repeated in one group contribute only once to its support.
    frequency = Counter(event for group in groups.values() for event in group.events)
    return {name: group.result(frequency) for name, group in sorted(groups.items())}, frequency


def report(path, since, until, all_tasks=False):
    providers = defaultdict(Metrics, {p: Metrics() for p in PROVIDERS})
    tasks = defaultdict(Metrics, {t: Metrics() for t in TASKS})
    tools = defaultdict(Metrics)
    total = Metrics()
    first = last = None
    eligible = {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only = ON")
        db.execute("BEGIN")
        # Do not fetch queries, results, account information or comment text.
        for uid, task, provider, tool, started, state, units, unit in db.execute(
            "SELECT id, task, provider, tool, started, status, units, unit FROM calls"
        ):
            if not all_tasks and task not in TASKS:
                continue
            at = boundary(started)
            if not since <= at < until:
                continue
            first = min(first or at, at)
            last = max(last or at, at)
            groups = (total, tasks[task], providers[provider], tools[f"{provider}.{tool}"])
            if state not in STATUSES:
                state = "unknown"
            for group in groups:
                key = f"{provider}.{unit}" if unit and group in (total, tasks[task]) else unit
                group.record(state, units, key)
            if state in ("success", "partial"):
                eligible[uid] = groups
        for uid, event in db.execute("SELECT call_id, event_hash FROM findings"):
            if event:
                for group in eligible.get(uid, ()):
                    group.events.add(event)

    by_provider, frequency = summarize(providers)
    return {
        "since": since.isoformat(), "until_exclusive": until.isoformat(),
        "scope": "all_tasks" if all_tasks else "trial",
        "first_recorded": first.isoformat() if first else None,
        "last_recorded": last.isoformat() if last else None,
        "basis": BASIS,
        "total": total.result(frequency), "providers": by_provider,
        "tools": summarize(tools)[0], "tasks": summarize(tasks)[0],
    }


def markdown(data):
    scope = "全部本机任务" if data["scope"] == "all_tasks" else "五项并行任务"
    lines = [f"# 本机检索统计 · {scope}", "",
             f'{data["since"]} 至 {data["until_exclusive"]}', "", BASIS, ""]
    if not data["first_recorded"]:
        lines.append("窗口内未记录请求，无法评估调用和额度。")
    else:
        lines.append(f'首末记录为 {data["first_recorded"]} 至 {data["last_recorded"]}。')
    for key, name in (("providers", "服务商"), ("tools", "工具"), ("tasks", "任务")):
        rows = dict(data[key])
        if key == "providers":
            rows["合计"] = data["total"]
        if not rows:
            continue
        lines.extend(["", f"## 按{name}统计", "",
                      f"| {name} | 调用 | 成功 | 部分 | 失败 | 结果未定 | 成功率 | 超时 | 验证 | 额度不足 | 缓存 | 拦截 | 忙碌 | 旧缓存 | 实测消耗 | 未回传调用 | 有效 | 独有 | 共享 |",
                      "|---" + "|---:" * 18 + "|"])
        for label, row in rows.items():
            rate = row["success_rate"]
            usage = ", ".join(f"{v:g} {k}" for k, v in (row["units"] or {}).items())
            states = row["states"]
            values = [label, row["calls"], row["success"], row["partial"], row["failed"],
                      row["calls"] - row["finished"], "—" if rate is None else f"{rate:.1%}",
                      states["timeout"], states["verification"], states["quota"],
                      *(states[k] for k in SKIPS), usage or ("未知" if row["calls"] else "—"),
                      row["unmeasured_calls"], row["findings"], row["exclusive"], row["shared"]]
            lines.append("| " + " | ".join(str(x).replace("|", "／") for x in values) + " |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="只读汇总本机检索与独有信息")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--since", type=boundary, required=True)
    parser.add_argument("--until", type=boundary, required=True)
    parser.add_argument("--all-tasks", action="store_true", help="另含寒假实习、面试备考等任务")
    parser.add_argument("--markdown", action="store_true", help="向标准输出打印 Markdown 表格")
    args = parser.parse_args(argv)
    if args.since >= args.until:
        parser.error("--until 须晚于 --since")
    try:
        data = report(args.db, args.since, args.until, args.all_tasks)
    except (OSError, sqlite3.Error, argparse.ArgumentTypeError, InvalidOperation, ValueError) as exc:
        print("检索统计不可用，不能按零计算。请检查本机调度记录。错误类型为 " +
              type(exc).__name__, file=sys.stderr)
        return 1
    print(markdown(data) if args.markdown else json.dumps(data, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
