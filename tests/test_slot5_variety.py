# -*- coding: utf-8 -*-
"""槽 5 每日轮换：不重复最近展示、排除涂料。

对应 2026-11-29 核查发现的「价格推送每天几乎一样」：
- 排序键把只有 3-4 条街价的商品永久钉在前两位（01-08/01-11 连续 8 天出现）；
- 涂料按用户要求不进价格速览。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from infotwitter.config import load_config  # noqa: E402
from infotwitter.db import Database  # noqa: E402
from infotwitter.pricing.summary import build_slot5_rows  # noqa: E402


class Slot5VarietyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "t.db")
        self.cfg = load_config()
        # 12 个模型商品 + 3 个涂料商品，每个都有海外价
        rows = [(f"m{i:02d}", f"Model kit {i}", "mini") for i in range(12)]
        rows += [(f"p{i:02d}", f"Paint pot {i}", "paint") for i in range(3)]
        for pid, name, cat in rows:
            self.db.conn.execute(
                "INSERT INTO products (id, name_en, product_line, category, status,"
                " first_seen_at, updated_at) VALUES (?,?,?,?,'active',?,?)",
                (pid, name, "40k", cat, "2026-11-20", "2026-11-20"),
            )
            self.db.conn.execute(
                "INSERT INTO price_points (product_id, channel, platform, price,"
                " currency, price_cny, observed_at, confidence)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (pid, "gw_uk", "Element Games", 30.0, "GBP", 276.0, "2026-11-23", "high"),
            )
            self.db.conn.execute(
                "INSERT INTO price_points (product_id, channel, platform, price,"
                " currency, price_cny, observed_at, confidence)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (pid, "cn_official", "GW China RRP", 300.0, "CNY", 300.0, "2026-11-17", "high"),
            )
        self.db.conn.commit()

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def _mark_pushed(self, ids: list[str], days_ago: int = 1) -> None:
        day = (date.today() - timedelta(days=days_ago)).isoformat()
        self.db.conn.execute(
            "INSERT INTO pushes (push_date, slot, story_id, sku_ids, title, channel,"
            " payload, sent_at, delivery_ok) VALUES (?,?,?,?,?,?,?,?,1)",
            (day, 5, None, json.dumps(ids), "模型价格速览", "pushplus", "p", day + "T12:00:00+08:00"),
        )
        self.db.conn.commit()

    def test_paint_excluded(self):
        rows = build_slot5_rows(self.db.conn, self.cfg, limit=5)
        self.assertTrue(rows)
        cats = {
            self.db.conn.execute("SELECT category FROM products WHERE id=?",
                                 (r["id"],)).fetchone()["category"]
            for r in rows
        }
        self.assertNotIn("paint", cats, "涂料不应进入价格速览")

    def test_recent_products_excluded(self):
        first = [r["id"] for r in build_slot5_rows(self.db.conn, self.cfg, limit=5)]
        self._mark_pushed(first)
        second = [r["id"] for r in build_slot5_rows(self.db.conn, self.cfg, limit=5)]
        self.assertFalse(set(first) & set(second),
                         f"昨天的商品又出现了：{set(first) & set(second)}")

    def test_falls_back_when_everything_excluded(self):
        """全部商品都刚推过时，宁可重复也不能空着。"""
        all_ids = [f"m{i:02d}" for i in range(12)]
        self._mark_pushed(all_ids)
        rows = build_slot5_rows(self.db.conn, self.cfg, limit=5)
        self.assertTrue(rows, "排除光了也要有兜底，不能返回空")

    def test_limit_respected(self):
        rows = build_slot5_rows(self.db.conn, self.cfg, limit=3)
        self.assertLessEqual(len(rows), 3)


if __name__ == "__main__":
    unittest.main()
