import datetime as dt
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import mevzuat_takip as mt  # noqa: E402

FIXTURE = Path(__file__).with_name("fixture_fihrist.html").read_text(encoding="utf-8")
URL = "https://www.resmigazete.gov.tr/05.12.2026"


class ParserTests(unittest.TestCase):
    def setUp(self):
        self.items, self.issue = mt.parse_page(FIXTURE, URL)

    def test_issue_number(self):
        self.assertEqual(self.issue, "33396")

    def test_dedup_and_count(self):
        # 9 madde bağlantısı var, 1'i tekrar; "Arşiv" navigasyon bağlantısı sayılmaz → 8 benzersiz
        self.assertEqual(len(self.items), 8)

    def test_sections_and_types(self):
        by_title = {i["title"][:12]: i for i in self.items}
        self.assertEqual(by_title["7580 Sayılı "]["section"], "Yasama")
        self.assertEqual(by_title["7580 Sayılı "]["type"], "Kanun")
        self.assertEqual(by_title["KDV Genel Uy"]["type"], "Tebliğler")
        self.assertEqual(by_title["Anayasa Mahk"]["section"], "Yargı")

    def test_absolute_urls(self):
        self.assertTrue(all(i["url"].startswith("https://www.resmigazete.gov.tr/") for i in self.items))

    def test_script_text_ignored(self):
        self.assertEqual(sum(1 for i in self.items if i["section"] == "Yasama"), 1)


class TopicTests(unittest.TestCase):
    def test_matching(self):
        c = mt.compile_topics(mt.DEFAULT_CONFIG["topics"])
        self.assertIn("Vergi", mt.match_topics("KDV Genel Uygulama Tebliği", c))
        self.assertIn("Enerji", mt.match_topics("Güneş Enerjisine Dayalı Tesisler", c))
        self.assertIn("İş Sağlığı ve Güvenliği", mt.match_topics("İŞ SAĞLIĞI VE GÜVENLİĞİ Yönetmeliği", c))
        self.assertEqual(mt.match_topics("Bir Köyün Adının Değiştirilmesi", c), [])

    def test_short_keyword_needs_word_start(self):
        c = mt.compile_topics({"X": ["KDV"]})
        self.assertEqual(mt.match_topics("Akdvar Tebliği", c), [])
        self.assertEqual(mt.match_topics("KDV İadesi", c), ["X"])


class DbAndSiteTests(unittest.TestCase):
    def test_idempotent_save_and_build(self):
        with tempfile.TemporaryDirectory() as d:
            mt.DB_PATH = Path(d) / "t.db"
            mt.SITE_DIR = Path(d) / "site"
            cfg = json.loads(json.dumps(mt.DEFAULT_CONFIG))
            compiled = mt.compile_topics(cfg["topics"])
            con = mt.open_db()
            day = dt.date(2026, 12, 5)
            items, issue = mt.parse_page(FIXTURE, URL)
            items = [i for i in items if i["section"] != "İlan"]
            first = mt.save_items(con, day, issue, False, items, compiled)
            second = mt.save_items(con, day, issue, False, items, compiled)
            con.commit()
            self.assertEqual(first, len(items))
            self.assertEqual(second, 0)
            mt.build_site(con, {**cfg, "site_days": 10000})
            html = (mt.SITE_DIR / "index.html").read_text(encoding="utf-8")
            self.assertIn("Mevzuat Takip", html)
            self.assertNotIn("__DATA__", html)
            data = json.loads((mt.SITE_DIR / "data.json").read_text(encoding="utf-8"))
            self.assertEqual(len(data["items"]), len(items))
            self.assertTrue((mt.SITE_DIR / "latest.md").read_text(encoding="utf-8").startswith("# Resmî Gazete"))


if __name__ == "__main__":
    unittest.main()
