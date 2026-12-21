"""Exercise the real receipt endpoint, using only temporary mirrors and a private port."""
import http.client
from importlib.util import spec_from_file_location, module_from_spec
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest

from psm.review_changes import PAGES, run

spec = spec_from_file_location('local_review_sync', Path(__file__).resolve().parents[1]/"tools/review_sync.py")
sync = module_from_spec(spec)
spec.loader.exec_module(sync)


class ProgressTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.server = sync.ReviewServer(self.root, port=0)
        self.addCleanup(self.server.server_close)
        Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def send(self, page, value, token_for=None, expected=200):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            conn.request("POST", "/"+page, json.dumps(value),
                         {"Origin":"null", "Content-Type":"application/json",
                          "X-Review-Key":self.server.tokens[token_for or page]})
            response = conn.getresponse()
            self.assertEqual(response.status, expected)
            return json.loads(response.read() or b'{}')
        finally:
            conn.close()

    def test_read_only_unavailable_stale_and_wrong_key(self):
        rev = self.send('winter', {})['revision']
        query = dict(progress=True, revision=rev)
        self.send('winter', query, expected=503)
        self.assertFalse((self.root/'review-progress.sqlite3').exists())
        self.send('winter', query, token_for="jobs", expected=403)
        self.send('winter', dict(query, data={}), expected=400)
        self.send('winter', dict(query, revision='stale'), expected=409)
        (self.root/'review-progress.sqlite3').write_bytes(b'corrupt')
        self.send('winter', query, expected=503)

    def test_same_pending_and_no_accidental_progress(self):
        for page, ident in [('jobs','JOB24'), ('winter','PSMWIN24'), ('phd','D024')]:
            snap = self.send(page, {})
            row = (dict(id=ident, stage='保留', contentReview='待审核', note='private', body='draft')
                   if page=='phd' else dict(id=ident, state='拟投', txt='private', materials='准备投递材料'))
            field = 'review' if page=='phd' else 'reviews'
            snap['data'][field].append(row)
            saved = self.send(page, snap)
            query = dict(progress=True, revision=saved['revision'])
            def check():
                baseline = run(self.root, 'pending', page=page)[page]
                before = {p:p.read_bytes() for p in [self.root/PAGES[page][0], self.root/'review-progress.sqlite3']}
                result = self.send(page, query)
                for path, data in before.items():
                    self.assertEqual(data, path.read_bytes())
                for key in ('private','draft','ticket','result','values','secret'):
                    self.assertNotIn(key, json.dumps(result))
                self.assertEqual(result['revision'], query['revision'])
                status = result['progress']
                self.assertEqual(status['pending'], [{k:v for k,v in x.items() if k in ('id','kind','before','changed')}
                                                      for x in baseline['pending']])
                return status
            self.assertEqual(check()['pending'][0]['id'],ident)
            ticket = run(self.root,'claim',page=page)[page]['pending'][0]['ticket']
            self.assertEqual(check()['running'],[ident])
            run(self.root,'finish',tickets=[ticket],status='waiting',result='secret')
            self.assertEqual(check()['waiting'],[ident])
            self.assertFalse(check()['pending'])
            ticket = run(self.root,'retry',page=page,ids=[ident])[page]['pending'][0]['ticket']
            run(self.root,'finish',tickets=[ticket],status='done',result='done')
            self.assertFalse(check()['pending'])
            row['note' if page=='phd' else 'txt']=''
            updated = self.send(page, dict(saved,data=snap['data']))
            self.send(page, query, expected=409)
            query['revision']=updated['revision']
            self.assertEqual(check()['pending'][0]['changed'],['note' if page=='phd' else 'txt'])
            snap['data'][field]=[]
            query['revision']=self.send(page,dict(updated,data=snap['data']))['revision']
            self.assertEqual(check()['missing'],[ident])
