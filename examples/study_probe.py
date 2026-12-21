"""Offline study probes. Synthetic review in a temporary directory and a single attention head."""
from math import exp, sqrt, isclose
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from psm import review_changes as review  # noqa: E402


def review_trace(root):
    """Use the same page contract and processing functions as the real CLI."""
    filename, fmt, batch = review.PAGES["jobs"]
    events = []

    def write(note):
        snapshot = dict(format=fmt, batch=batch, reviews=[
            dict(id="JOB7", state="拟投", txt=note, materials="")])
        (root / filename).write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf8")

    def claim():
        row, = review.run(root, "claim", "jobs", ids=["JOB7"])["jobs"]["pending"]
        return row["ticket"]

    def observe(label, receipt=""):
        report = review.run(root, "pending", "jobs")["jobs"]
        if "error" in report:
            raise ValueError(report["error"])
        events.append([label, len(report["pending"]), len(report["running"]),
                       len(report["waiting"]), receipt])

    def finish(ticket, status):
        row, = review.run(root, "finish", tickets=[ticket], status=status, result="离线演示")
        return row["status"]

    write("核对周数")
    observe("第一次同步")
    old = claim()
    observe("领取旧版")
    write("同时核对每周天数")
    observe("处理期间修改备注")
    observe("旧处理人完成", finish(old, "done"))
    new = claim()
    observe("重新领取新版")
    observe("按新版完成", finish(new, "done"))
    expected = [(1, 0, ""), (0, 1, ""), (0, 1, ""), (1, 0, "superseded"),
                (0, 1, ""), (0, 0, "done")]
    if [(e[1], e[2], e[4]) for e in events] != expected or any(e[3] for e in events):
        raise AssertionError(events)
    return events


def coarse(x):
    # Symmetric toy grid. Not a hardware storage format.
    return round(x * 7) / 7


def attention(keys, values):
    # q = [sqrt(2), 0], d = 2. q @ k / sqrt(d) = k[0].
    q = [sqrt(2), 0.0]
    logits = [sum(a * b for a, b in zip(q, key)) / sqrt(len(q)) for key in keys]
    numerators = [exp(v - max(logits)) for v in logits]
    weights = [v / sum(numerators) for v in numerators]
    if not isclose(sum(weights), 1.0):
        raise AssertionError(weights)
    return weights, sum(w * v for w, v in zip(weights, values))


def kv_probe():
    # One layer, one head, one output coordinate. Last position is current.
    keys = [[0.51, 1], [0.55, -1], [-1, 0.2]]
    values = [0.27, 1, -0.5]
    rows = []
    for label, k_low, v_low in (("原值", False, False), ("只改 K", True, False),
                                 ("只改 V", False, True), ("同时改 K、V", True, True)):
        k = [[coarse(x) for x in row] for row in keys] if k_low else keys
        v = [coarse(x) for x in values] if v_low else values
        weights, output = attention(k, v)
        rows.append(dict(label=label, keys=[a[0] for a in k], values=v,
                         weights=weights, output=output))
    if rows[0]["weights"] != rows[2]["weights"] or rows[0]["weights"] == rows[1]["weights"]:
        raise AssertionError("Unexpected attention weights")
    return rows


def run():
    with TemporaryDirectory(prefix="psm-study-") as temp:
        return {"review": review_trace(Path(temp).resolve()), "kv": kv_probe()}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
