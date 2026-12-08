# -*- coding: utf-8 -*-
"""pushed_stories 去重表测试：台账可清，去重记忆保留。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from infotwitter.db import Database, now_iso  # noqa: E402


class PushedHistoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "t.db")
        for sid in ("s1", "s2"):
            self.db.conn.execute(
                "INSERT INTO stories (id, canonical_title, first_seen_at, last_seen_at)"
                " VALUES (?,?,?,?)",
                (sid, sid, "2026-12-08T10:00:00+08:00", "2026-12-08T10:00:00+08:00"),
            )
        self.db.conn.commit()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _record(self, date="2026-12-08", slot=1):
        self.db.record_push({
            "push_date": date, "slot": slot, "story_id": "s1",
            "title": "Model release", "importance": 60.0,
            "channel": "pushplus", "sent_at": now_iso(), "delivery_ok": 1,
        })

    def test_dedup_survives_ledger_clear(self):
        self._record()
        self.assertIn("s1", self.db.pushed_story_ids(30))
        self.db.conn.execute("DELETE FROM pushes")
        self.db.conn.commit()
        self.assertIn("s1", self.db.pushed_story_ids(30),
                      "清空台账后仍应认为这条推过")
        self.assertIn("Model release", self.db.recent_pushed_titles(3))

    def test_force_except_date(self):
        self._record()
        ids = self.db.pushed_story_ids(30, except_date="2026-12-08")
        self.assertNotIn("s1", ids, "--force 重推当天应放行")

    def test_batch_records_history_only_when_delivered(self):
        sent = self.db.begin_push_batch([{
            "push_date": "2026-12-08", "slot": 2, "story_id": "s2",
            "title": "Rules update", "importance": 55.0,
            "channel": "pushplus", "payload": "x",
        }], now_iso())
        # 在途时还不算推过
        self.assertNotIn("s2", self.db.pushed_story_ids(30))
        self.db.finish_push_batch(sent, True)
        self.db.conn.execute("DELETE FROM pushes")
        self.db.conn.commit()
        self.assertIn("s2", self.db.pushed_story_ids(30))

    def test_failed_batch_not_recorded(self):
        sent = self.db.begin_push_batch([{
            "push_date": "2026-12-08", "slot": 3, "story_id": "s1",
            "title": "Broken", "importance": 50.0,
            "channel": "pushplus", "payload": "x",
        }], now_iso())
        self.db.finish_push_batch(sent, False)
        self.assertNotIn("s1", self.db.pushed_story_ids(30),
                         "失败批次必须允许重试")


if __name__ == "__main__":
    unittest.main()
