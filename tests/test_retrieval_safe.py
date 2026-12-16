"""Synthetic public examples only. No network access or user profile required."""
import json
import unittest

from psm.retrieval_safe import clean_text, clean_url, safe_payload


class RetrievalSafetyTests(unittest.TestCase):
    def test_public_job_links_keep_job_parameters(self):
        url = ("https://JOBS.Example.org/detail?jobId=123&city=%E6%88%90%E9%83%BD&"
               "utm_campaign=internship&gclid=demo&xsec_token=demo&sign=demo&"
               "X-Amz-Signature=demo&access%255ftoken=demo&apiKey=demo#token=demo")
        self.assertEqual(clean_url(url), "https://jobs.example.org/detail?jobId=123&city=%E6%88%90%E9%83%BD")
        self.assertEqual(clean_url("https://career.example.org/?data=ABx1_223-"),
                         "https://career.example.org/?data=ABx1_223-")
        self.assertEqual(clean_url("http://example.org/post?role=1&callback=https%3A%2F%2Fx.test%2F%3Fsecret%3Ddemo"),
                         "http://example.org/post?role=1")

    def test_reject_unusable_or_private_references(self):
        for bad in ("https://[::1]/test", "file:///tmp/local", "javascript:alert(1)",
                    "http://localhost/x", "http://x.local", "http://127.0.0.1/",
                    "http://192.168.1.1", "http://169.254.169.254", "http://0x7f000001",
                    "http://127.1", "http://127.0.0.1.", "http://[::ffff:127.0.0.1]",
                    "https://name:pwd@example.org/", "https://www.example.org:invalid/",
                    "https://example.org/path%3Ftoken%3Dx", "https://example.org/secret/demo",
                    "https://example.org\\@another.invalid/", "https://example.org/\x00x",
                    "https://example.org/%0ax", "https://example.org/" + "x" * 2048,
                    "http://bad[host", "", False, None, ["x"]):
            with self.subTest(value=bad):
                self.assertEqual(clean_url(bad), "")

    def test_private_text_and_control_removal(self):
        for sample in ("联系：+86 138 0000 0000", "电话：13800000000", "微信号:demo123", "QQ:1234567",
                       "回复 @留言用户：有进展", "demo%2540example.org", "＠留言用户：已电话确认",
                       "API_KEY:demo", "Authorization: Bearer demo", "xsec_token=demo",
                       "cookie: sid=demo; browser=demo", "https://example.org/?access_token=demo",
                       "xsec%255Ftoken%253Ddemo", '{"apiKey":"demo"}', "Bearer demo",
                       "api&#95;key=demo", "API key: demo", "AB" + "demo-" * 9, "Bearer\tdemo"):
            with self.subTest(sample=sample):
                excerpt = clean_text(sample)
                self.assertNotRegex(excerpt, r"demo|留言用户|@|138|0000|1234567")
        self.assertEqual(clean_text("已\x00\u200b确认\u202e\n"), "已确认")
        self.assertEqual(clean_text("abc" * 500), "abc" * 200)
        self.assertEqual(clean_text("abc", 2), "ab")
        self.assertEqual(clean_text({"body": "demo"}), "")

    def test_only_public_fields_retained_and_reply_ids_stable(self):
        # Digits inside a valid public ID must not be mistaken for a phone number.
        note = "ab192487000000000201e400"
        url = "https://www.xiaohongshu.com/explore/" + note
        result = safe_payload({
            "items": [dict(id=note, title="实习", date=1796990354000, author="公开作者", comment_count=1,
                           url=url+"?track=demo&xsec_token=demo#demo", extra={"login": "demo"},
                           summary="已确认", xsecToken="demo", raw="demo")],
            "comments": [dict(id="r1", parent_id="c1", date="2026-12-15", text="已开",
                              author="demo", nickname="demo", subComments=[{"text":"demo"}])],
            "partial": False, "account": "demo",
        })
        self.assertNotIn("demo", json.dumps(result))
        self.assertEqual(result, {
            "items": [dict(id=note, title="实习", date=1796990354000, author="公开作者", url=url,
                           summary="已确认", comment_count=1)],
            "comments": [dict(id="r1", parent_id="c1", date="2026-12-15", text="已开")],
            "partial": False,
        })
        self.assertEqual(safe_payload(result), result)

    def test_malformed_and_overlong_payload(self):
        with self.assertRaises(ValueError):
            safe_payload([])
        self.assertEqual(safe_payload({"items":[{"id":"x"*100}]})["items"][0]["id"], "x"*100)
        for bad in ("", "xsec_token=demo", "token-demo", "sk-demo", "id" * 55, "AB" + "demo-" * 9,
                    "private@org.test", "a\nb", "0/1", True, {"id": "demo"}):
            result = safe_payload({"comments":[dict(id=bad, text="sample")]})
            self.assertTrue(result["partial"])
            self.assertEqual(result["comments"], [])
        result = safe_payload({"comments":[dict(id=i, text="hello", date=i) for i in range(350)],
                               "items":[dict(title="brief", url="file://a") for _ in range(150)]})
        self.assertTrue(result["partial"])
        self.assertEqual(len(result["items"]), 80)
        self.assertEqual(len(result["comments"]), 300)
        self.assertEqual(result["comments"][0]["id"], "0")
        self.assertEqual(result["comments"][0]["parent_id"], "")
        self.assertTrue(safe_payload({"comments": [dict(id="1", text="x"*481)]})["partial"])
        self.assertTrue(safe_payload({"items": "wrong", "comments": [None]})["partial"])


if __name__ == "__main__":
    unittest.main()
