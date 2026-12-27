"""Run from a checkout. No production DB, credentials, remote tools or deliveries."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "src")]
import research
from psm import retrieval


def replay(db):
    notice = "https://example.org/jobs/1"
    current = datetime.now(retrieval.CST)
    dispatch = retrieval.dispatch
    attempted = []

    def gate(req, path):
        assert path == db
        return dispatch(req, db, current)

    def fetch(provider, tool, params):
        attempted.append(tool)
        if tool == "baidu_web_search":
            return dict(items=[dict(url=notice, title="模拟学院招聘", summary="请查原公告")])
        assert tool == "baidu_web_fetch" and params["url"] == notice
        body = "材料通过公告指定平台提交。系统开发岗招两人，额满即止。"
        if attempted.count(tool) > 1:
            body = "更正：系统开发岗招一人，额满即止。材料仍通过原平台提交。"
        return dict(items=[dict(url=notice, title="模拟学院招聘", summary=body)])

    def case(task, run, subject):
        def call(op, **args):
            return research.handle(dict(task=task,scope=dict(run=run,subject=subject),op=op,**args),db,fetch)
        return call

    def verify(call, response):
        key=response["documents"][0]["key"]
        snippet=call("excerpt",id=response["id"],key=key,hint="系统开发岗")["excerpts"][0]
        return call("verify",id=response["id"],**snippet)["proof"]["quote"]

    task="sichuan_talent_introduction"
    with patch.object(retrieval,"dispatch",side_effect=gate), patch("socket.socket.connect",side_effect=AssertionError):
        single=case("public_search_manual","manual-01","sample-A")
        hit=single("find",value="模拟学院 招聘")
        assert single("context")["mode"]=="single"
        first=case(task,"scan-01","notice-1")
        doc=first("open",value=hit["candidates"][0]["url"])
        original=verify(first,doc)
        assert doc["comparison"]["state"]=="first" and "两人" in original
        restart=case(task,"scan-01","notice-1")
        repeated=restart("open",value=notice)
        assert repeated["status"]=="recorded" and repeated["id"]==doc["id"]
        current+=timedelta(minutes=1)
        cached=case(task,"scan-02","notice-1")("open",value=notice)
        assert cached["comparison"]["state"]=="cache"
        current+=timedelta(hours=2)
        later=case(task,"scan-03","notice-1")
        updated=later("open",value=notice)
        diff=updated["comparison"]
        assert diff["state"]=="changed" and diff["previous"]==doc["id"]
        corrected=verify(later,updated)
        assert "一人" in corrected and verify(restart,doc)==original
        assert attempted==["baidu_web_search","baidu_web_fetch","baidu_web_fetch"]
        return dict(discovery=len(hit["candidates"]),restart=repeated["status"],
                    second=cached["comparison"]["state"],third=diff["state"],fields=diff["fields"],
                    before=original,after=corrected,simulated_calls=len(attempted))


if __name__=="__main__":
    with TemporaryDirectory() as temp:
        print(json.dumps(replay(Path(temp)/"isolated.db"),ensure_ascii=False,indent=2))
