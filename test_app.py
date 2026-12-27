import json, unittest
from datetime import date
from app import analyze, SAMPLES, BoxClient, BoxError, PAGE

TODAY = date(2026, 12, 27)

class Analyzer(unittest.TestCase):
    def test_gym_trap(self):
        r = analyze(SAMPLES["gym"][1], "gym.txt", TODAY)
        self.assertTrue(r["auto_renew"]); self.assertEqual(r["notice_days"], 90)
        self.assertEqual(r["renewal"], "2027-01-15")
        self.assertEqual(r["cancel_by"], "2026-10-17")  # already passed
        self.assertLess(r["days_left"], 0); self.assertEqual(r["verdict"], "TRAPPED")
        self.assertGreaterEqual(r["score"], 70)
        self.assertIn("non-renewal", r["letter"]); self.assertIn("2026-10-17", r["report_md"])
    def test_saas_watch(self):
        r = analyze(SAMPLES["saas"][1], "saas.txt", TODAY)
        self.assertEqual(r["cancel_by"], "2027-01-30"); self.assertGreater(r["days_left"], 0)
        self.assertIn(r["verdict"], ("WATCH IT", "TRAPPED", "MANAGEABLE"))
        self.assertIn(1188.0, r["amounts"])
    def test_friendly_hosting(self):
        r = analyze(SAMPLES["hosting"][1], "host.txt", TODAY)
        self.assertFalse(r["auto_renew"]); self.assertLess(r["score"], 45)
    def test_empty_text_no_crash(self):
        r = analyze("", "x.txt", TODAY)
        self.assertEqual(r["score"], 0); self.assertIsNone(r["cancel_by"])
    def test_date_formats(self):
        r = analyze("Renews on 2027-06-01. Give 45 days notice to cancel.", "a", TODAY)
        self.assertEqual(r["renewal"], "2027-06-01"); self.assertEqual(r["notice_days"], 45)
        self.assertEqual(r["cancel_by"], "2027-04-17")

    def test_insurance_and_exposure(self):
        r = analyze(SAMPLES["insurance"][1], "ins.txt", TODAY)
        self.assertTrue(r["auto_renew"]); self.assertEqual(r["notice_days"], 45)
        self.assertEqual(r["cancel_by"], "2027-03-06")
        g = analyze(SAMPLES["gym"][1], "gym.txt", TODAY)
        self.assertEqual(g["exposure"], 588.0)  # $49/mo annualised
        self.assertIn("NEXT term", g["next_action"])
        h = analyze(SAMPLES["hosting"][1], "h.txt", TODAY)
        self.assertTrue(h["next_action"])

class Tutorial(unittest.TestCase):
    def test_guide_and_coach_present(self):
        for text in ("How to use ClauseClaus","Santa guide","Dossier — pick a contract","Verdict — see the trap","Letter — prepare escape","Box — file the loop","clauseclaus-coach","Replay Santa coach"):
            self.assertIn(text, PAGE)

class FakeResp:
    def __init__(self, body): self._b = body; self.status = 200
    def read(self): return self._b
    def __enter__(self): return self
    def __exit__(self, *a): pass

class BoxGateway(unittest.TestCase):
    def test_list_download_upload_paths(self):
        calls = []
        def opener(req, timeout=0):
            calls.append((req.get_method(), req.full_url, req.data))
            if req.full_url.endswith("/items?fields=id,name,type,size,modified_at&limit=100"):
                return FakeResp(json.dumps({"entries": [{"id": "1", "name": "gym.txt", "type": "file"}]}).encode())
            if req.full_url.endswith("/2.0/files/1/content"):
                return FakeResp(b"contract body")
            if req.full_url.endswith("/upload/files/content"):
                return FakeResp(json.dumps({"entries": [{"id": "9", "name": "r.md"}]}).encode())
            raise AssertionError(req.full_url)
        box = BoxClient("http://sprite.internal/v1/gateway/box/conn123", opener)
        self.assertEqual(box.list_folder()[0]["name"], "gym.txt")
        self.assertEqual(box.download_text("1"), "contract body")
        up = box.upload("r.md", "# hi")
        self.assertEqual(up["id"], "9")
        # attributes must come before file part (Box gateway requirement)
        body = calls[-1][2].decode()
        self.assertLess(body.index('name="attributes"'), body.index('name="file"'))
        # no Authorization header is ever set by the Sprite
        self.assertTrue(all("Authorization" not in str(c) for c in calls))
    def test_unconfigured_is_honest(self):
        with self.assertRaises(BoxError):
            BoxClient("").list_folder()

if __name__ == "__main__":
    unittest.main(verbosity=2)
