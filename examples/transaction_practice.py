"""Interactive SQLite practice. Only temporary files, two connections, no external calls."""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory


def practice(folder, name, interactive):
    def pause(prompt):
        print("\n◆", prompt)
        if interactive:
            input("先预测，按回车执行 ▶ ")

    def verify(observed, expected):
        if observed != expected:
            raise AssertionError((observed, expected))
        print("观测", observed)

    def busy(db, statement):
        try:
            db.execute(statement)
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc):
                raise
            print("观察到写锁冲突或提交等待：", exc)
            return
        raise AssertionError("应当出现锁冲突")

    def pair(db):
        return db.execute("SELECT (SELECT count(*) FROM jobs), (SELECT count(*) FROM alerts)").fetchone()

    def state(db):
        return db.execute("SELECT state FROM alerts WHERE id=7").fetchone()[0]

    path = folder / (name + ".sqlite")
    def connect():
        return sqlite3.connect(path, isolation_level=None, timeout=0)

    with closing(connect()) as a, closing(connect()) as b:
        verify(a.execute("PRAGMA journal_mode=" + name).fetchone()[0], name)
        a.executescript("""
        CREATE TABLE jobs(code TEXT NOT NULL UNIQUE);
        CREATE TABLE alerts(id INTEGER PRIMARY KEY, state TEXT NOT NULL);
        """)
        insert = "INSERT INTO jobs VALUES ('R7')"
        claim = "UPDATE alerts SET state='claimed' WHERE id=7 AND state='pending'"
        print("甲和乙各有一条连接。实验设等待 0 秒，便于观察忙锁。")
        pause("不显式开事务。甲写入岗位后就断开，乙会看到几行岗位、几行提醒？")
        with closing(connect()) as once:
            once.execute(insert)
            verify(once.in_transaction, False)
        verify(pair(b), (1, 0))
        a.execute("DELETE FROM jobs")
        pause("甲 BEGIN IMMEDIATE 后插入岗位，尚未提交。乙能读到吗？乙写其他岗位呢？")
        with closing(connect()) as once:
            once.execute("BEGIN IMMEDIATE")
            once.execute(insert)
            verify(pair(b), (0, 0))
            busy(b, "INSERT INTO jobs VALUES ('OTHER')")
        print("未提交即断开连接后，乙看到的岗位和提醒数")
        verify(pair(b), (0, 0))
        pause("甲重做并把两行一起提交。乙再插同一岗位，锁冲突还是唯一性冲突？")
        a.execute("BEGIN IMMEDIATE")
        a.execute(insert)
        a.execute("INSERT INTO alerts VALUES (7, 'pending')")
        a.commit()
        verify(pair(b), (1, 1))
        try:
            b.execute(insert)
        except sqlite3.IntegrityError as error:
            print("已取得写权，但唯一键重复：", error)
        else:
            raise AssertionError("唯一键失效")
        verify(b.execute(insert.replace("INSERT", "INSERT OR IGNORE")).rowcount, 0)
        pause("甲已改为 claimed 但没提交。乙能读到什么？能写另一张表吗？")
        a.execute("BEGIN IMMEDIATE")
        verify(a.execute(claim).rowcount, 1)
        verify((state(a), state(b)), ("claimed", "pending"))
        busy(b, "INSERT INTO jobs VALUES ('OTHER')")
        a.commit()
        b.execute("BEGIN IMMEDIATE")
        verify(state(b), "claimed")
        verify(b.execute(claim).rowcount, 0)
        b.commit()
        print("乙的第一次普通读只提供候选。获得写权后重新看，已经不能领取。")
        a.execute("UPDATE alerts SET state='pending'")
        pause("甲乙都读到 pending，随后各执行一次带旧状态条件的 UPDATE。各改几行？")
        verify((state(a), state(b)), ("pending", "pending"))
        verify((a.execute(claim).rowcount, b.execute(claim).rowcount), (1, 0))
        a.execute("UPDATE alerts SET state='pending'")
        pause("甲在写事务内假装寄信，然后丢失响应并回滚。乙能否再领？外部已有几封？")
        mail = []
        a.execute("BEGIN IMMEDIATE")
        verify(a.execute(claim).rowcount, 1)
        mail.append("模拟外部效果")
        busy(b, "BEGIN IMMEDIATE")
        a.rollback()
        verify((state(b), len(mail)), ("pending", 1))
        verify(b.execute(claim).rowcount, 1)
        print("若乙据此再寄就会重复。数据库回滚无法撤销外部效果。")
        pause("乙开启读事务并读取旧状态。甲写入完成状态，能立即提交吗？")
        b.execute("BEGIN")
        verify(state(b), "claimed")
        a.execute("BEGIN IMMEDIATE")
        a.execute("UPDATE alerts SET state='done'")
        if name == "delete":
            busy(a, "COMMIT")
            verify(a.in_transaction, True)
        else:
            a.commit()
            print("WAL 模式，甲已提交，乙仍读旧快照")
        verify(state(b), "claimed")
        b.commit()
        if a.in_transaction:
            a.commit()
        verify(state(b), "done")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["delete", "wal", "both"], default="delete")
    parser.add_argument("--check", action="store_true", help="run without prompts")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="practice-") as directory:
        for mode in (["delete", "wal"] if args.mode == "both" else [args.mode]):
            practice(Path(directory), mode, not args.check)
