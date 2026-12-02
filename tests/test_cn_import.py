# -*- coding: utf-8 -*-
"""国内价目表导入：放表即导入，重复文件不重导。

背景：GW 中国店在 warhammer.com/zh-CN，前置 AWS WAF 验证码（202 + challenge 页），
无人值守抓不了；这条路只能是"导出的价目表 → 自动导入"。
"""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from infotwitter.db import Database  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "import_gw_cn", ROOT / "scripts" / "import_gw_cn.py")
gw_cn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw_cn)

HEADER = ["SS Code", "Product Code", "Description", "Barcode", "Qty",
          "Current CNR", "Current CNB", "New CNR", "New CNB"]
ROWS = [
    ("39-13", "9901", "Test Mini A", "5011921000001", 1, 300, 280, 320, 300),
    ("01-08", "9902", "Test Mini B", "5011921000002", 1, 500, 470, 520, 490),
]


def make_xlsx(path: Path, rows=ROWS) -> None:
    wb = Workbook()
    ws = wb.active
    ws.append(["GW China Price List"])
    ws.append(HEADER)
    for row in rows:
        ws.append(list(row))
    wb.save(path)


class CnImportTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.incoming = self.dir / "incoming"
        self.incoming.mkdir()
        self.db = Database(self.dir / "t.db")

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def _points(self) -> list:
        return self.db.conn.execute(
            "SELECT channel, product_id, price, observed_at FROM price_points"
            " ORDER BY channel, product_id"
        ).fetchall()

    def test_import_writes_cn_points(self):
        make_xlsx(self.incoming / "gw_cn_20261202.xlsx")
        stats = gw_cn.run_import(self.db, self.incoming)
        self.assertGreater(stats.get("price_points", 0), 0)
        rows = self._points()
        channels = {r["channel"] for r in rows}
        self.assertIn("cn_official", channels)
        self.assertIn("cn_trade", channels)
        self.assertEqual(rows[0]["observed_at"], date.today().isoformat())

    def test_same_file_not_imported_twice(self):
        make_xlsx(self.incoming / "gw_cn.xlsx")
        gw_cn.run_import(self.db, self.incoming)
        first = len(self._points())
        second = gw_cn.run_import(self.db, self.incoming)
        self.assertEqual(second.get("skipped"), "unchanged")
        self.assertEqual(len(self._points()), first, "同一份表不应重复写价格点")

    def test_no_file_is_not_failure(self):
        stats = gw_cn.run_import(self.db, self.incoming)
        self.assertEqual(stats.get("skipped"), "no_file")

    def test_age_reported(self):
        make_xlsx(self.incoming / "gw_cn.xlsx")
        gw_cn.run_import(self.db, self.incoming)
        self.assertEqual(gw_cn.cn_price_age_days(self.db.conn), 0)

    def test_dry_run_writes_nothing(self):
        make_xlsx(self.incoming / "gw_cn.xlsx")
        stats = gw_cn.run_import(self.db, self.incoming, dry_run=True)
        self.assertTrue(stats.get("dry_run"))
        self.assertEqual(len(self._points()), 0)


if __name__ == "__main__":
    unittest.main()
