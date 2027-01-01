import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import admin
import db
import web


class PanelDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "panel.db"

    def test_init_creates_tables_and_is_repeatable(self):
        conn = db.init(str(self.path))
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("orders", names)
        self.assertIn("users", names)
        conn.close()
        db.init(str(self.path)).close()

    def test_meta_round_trip(self):
        conn = db.init(str(self.path))
        db.put(conn, "test-key", "sample")
        conn.commit()
        self.assertEqual(db.get(conn, "test-key"), "sample")
        self.assertEqual(db.get(conn, "missing", "fallback"), "fallback")
        conn.close()

    def test_recommendation_rules_defaults_save_and_bounds(self):
        conn = db.init(str(self.path))
        self.assertEqual(web.rule_settings(conn), web.RULE_DEFAULTS)
        values = {key: str(value) for key, value in web.RULE_DEFAULTS.items()}
        values.update(stop_mult="3", cut_mult="1.6", boost_step_pct="12")
        saved = web.save_rule_settings(conn, values)
        self.assertEqual(saved["stop_mult"], 3)
        self.assertEqual(saved["cut_mult"], 1.6)
        self.assertEqual(saved["boost_step_pct"], 12)
        self.assertEqual(web.rule_settings(conn), saved)
        values["stop_mult"] = "1"
        with self.assertRaises(ValueError):
            web.save_rule_settings(conn, values)
        values["stop_mult"] = "11"
        with self.assertRaises(ValueError):
            web.save_rule_settings(conn, values)
        conn.close()

    def test_setup_link_stores_only_digest_and_is_one_time(self):
        link = admin.create_setup_link("https://dashboard.example", path=str(self.path))
        conn = db.connect(str(self.path))
        token = parse_qs(urlsplit(link).query)["t"][0]
        stored = db.get(conn, "setup")
        self.assertNotIn(token, stored)
        self.assertTrue(web.H.token_ok(None, conn, token))
        self.assertFalse(web.H.token_ok(None, conn, "wrong-token"))
        conn.execute("INSERT INTO users VALUES(?,?,?)", ("owner", b"s" * 16, b"h" * 64))
        conn.commit()
        conn.close()
        with self.assertRaises(RuntimeError):
            admin.create_setup_link("https://dashboard.example", path=str(self.path))


class DisplayHelpersTests(unittest.TestCase):
    def test_item_and_size(self):
        self.assertEqual(web.item("linen_shirt_M"), "linen shirt")
        self.assertEqual(web.size("linen_shirt_M"), "M")
        self.assertEqual(web.size("one-size"), "—")


if __name__ == "__main__":
    unittest.main()
