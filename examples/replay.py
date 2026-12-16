"""Replay two independent consumers against throwaway databases, without a network."""
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from psm import retrieval, signals, winter_review  # noqa: E402


def replay(folder):
    task = "winter_internship"
    other = "bank_and_cmb_internship"
    note = "f" * 24
    now = datetime(2030, 1, 1, 10, tzinfo=retrieval.CST)
    cache = folder / "retrieval.sqlite3"

    def begin(who):
        return retrieval.dispatch({
            "op": "begin", "task": who, "provider": "xhs", "tool": "get_feed_detail",
            "params": {"feed_id": note, "load_all_comments": False},
        }, cache, now)

    def end(ticket, wording):
        return retrieval.dispatch({
            "op": "end", "id": ticket["id"], "status": "success",
            "payload": {
                "items": [{"id": note, "title": "示例实习"}],
                "comments": [{"id": "reply", "parent_id": "main", "text": wording}],
            },
        }, cache, now)

    def observe(db, result, revision):
        # In practice the caller checks relevance, source and materiality here.
        text = result["payload"]["comments"][0]["text"]
        item = dict(kind="internship", key="示例企业/冬季批次/示例市/研发岗",
                    title="示例实习", summary=text, comment_id="reply", source="report",
                    url="https://example.org/demo", change=revision)
        retrieval.dispatch({"op": "credit", "task": task, "id": result["id"],
                            "event": f'internship/{item["key"]}/{revision}'}, cache, now)
        with db:
            return signals.ingest(db, dict(task=task, status="ok", items=[item]), now.isoformat())

    with closing(sqlite3.connect(folder / "signals.sqlite3")) as db:
        db.row_factory = sqlite3.Row
        db.executescript(signals.SCHEMA)
        first = begin(task)
        blocked = begin(other)
        initial = end(first, "提供住宿")
        reused = begin(other)
        assert (first["status"], blocked["status"], reused["status"]) == ("running", "busy", "cache")
        assert initial["delta"]["new"] == reused["delta"]["new"] == ["reply"]
        assert begin(other)["delta"]["unchanged"] == 1
        print("1. A running → success | B busy → cache | 两项任务分别读到评论")
        # B saw the comment, but a housing update is not a recruiting stage change.
        assert observe(db, initial, "首次")["alerts"] == 1
        assert observe(db, initial, "首次")["new_items"] == 0
        print("2. 重放同一证据 → 仅一条待处理提醒")
        now += timedelta(minutes=20)
        changed = end(begin(task), "更正，仅提供餐补，住宿自理")
        assert changed["delta"]["edited"] == begin(other)["delta"]["edited"] == ["reply"]
        assert observe(db, changed, "住宿政策更正")["alerts"] == 1
        rows = signals.records(db, "deliveries", now.isoformat())
        assert {r["id"]: r["state"] for r in rows} == {1: "superseded", 2: "pending"}
        row, = winter_review.collect(db, {})
        assert row["idx"] == "PSMWIN1" and row["code"] == "PSMWIN2"
        print("3. 两边均发现修订 → 原提醒 superseded，新提醒 pending，审核编号仍为 PSMWIN1")
        now += timedelta(minutes=21)
        attempt = begin(task)
        retrieval.dispatch({"op": "end", "id": attempt["id"], "status": "verification"}, cache, now)
        older = begin(other)
        assert older["status"] == "stale" and not older["manual"] and "delta" not in older
        assert older["retry_at"] == (now + timedelta(minutes=30)).isoformat()
        print("4. 模拟验证暂停 → 另一任务仅读到 stale，不推进游标，不发通知")


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Run without -O so the playback checks are active.")
    with TemporaryDirectory(prefix="psm-replay-") as folder:
        replay(Path(folder))
