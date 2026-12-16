import json
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from psm import knowledge as k


class CandidateTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.db=k.make_db(self.root)
        self.addCleanup(self.db.close)
        with patch.object(k, "CONFIG", self.root/"missing.json"):
            self.cfg=k.read_config()
        self.day="2026-12-15"
        self.at=self.day+"T22:30:00+08:00"
        self.entry=dict(project_id=self.cfg["projectId"], cwd=str(k.SCOPE),thread="11111111-1111-1111-1111-111111111111",
                    turn="22222222-2222-2222-2222-222222222222",message="msg_example1",day=self.day,
                    title="流程证据",quote="公开反馈不能代替本人进度",note="区分来源",use_case="带上范围和证据")
        self.window=dict(since=self.cfg["ingestion_start"],until=self.at,complete=True,scanned=1)

    def add(self,*items,window=None):
        return k.record(self.db,self.cfg,list(items),window=window,at=self.at)

    def test_no_automatic_adoption(self):
        uid,=self.add(self.entry)
        self.assertEqual(self.add(dict(self.entry,title='同义新标题')),[])
        self.assertEqual(k.render(self.db,self.root)["candidate"],1)
        self.assertIn('codex://threads/',(self.root/'候选.md').read_text(encoding='utf8'))
        for cmd,res in [('adopt','adopted'),('dismiss','dismissed'),('reopen','candidate')]:
            k.decide(self.db,uid,cmd)
            self.assertEqual(self.add(self.entry),[])
            self.assertEqual(k.render(self.db,self.root)[res],1)

    def test_reject_foreign_or_private(self):
        for edits in [dict(cwd=str(k.SCOPE.parent)),dict(project_id="other"),dict(message="tool_call"),
                      dict(quote="私信请发 foo@example.org"),dict(note="https://example.org/a"),
                      dict(raw_conversation="no")]:
            with self.assertRaises(ValueError):self.add(dict(self.entry,**edits))

    def test_window(self):
        with self.assertRaises(ValueError):self.add(self.entry,window=dict(self.window,complete=False))
        self.assertEqual(k.bounds(self.db,self.cfg,self.at)["since"],self.window["since"])
        self.add(window=self.window)
        self.assertEqual(k.bounds(self.db,self.cfg,self.at)["since"],self.at)
        with self.assertRaises(ValueError):self.add(window=self.window)

    def test_conflicting_topic_atomic(self):
        with self.assertRaises(ValueError):self.add(self.entry,dict(self.entry,quote="另一种说法"),window=self.window)
        self.assertEqual(k.render(self.db,self.root)["candidate"],0)
        self.assertEqual(k.bounds(self.db,self.cfg,self.at)["since"],self.window["since"])

    def test_cap(self):
        with self.assertRaises(ValueError):self.add(*([self.entry]*4))
