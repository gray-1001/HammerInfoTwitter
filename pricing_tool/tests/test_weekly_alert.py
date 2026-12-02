# -*- coding: utf-8 -*-
"""周更失败要写 alert.log（R-06）。

2026-11-23 那次周更失败：price_runs 记了 failed、任务退出码 2，
但 alert.log 里一条都没有——连续失败也无人知晓。
"""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

spec = importlib.util.spec_from_file_location(
    "weekly_price_update", ROOT / "scripts" / "weekly_price_update.py")
weekly = importlib.util.module_from_spec(spec)
spec.loader.exec_module(weekly)


class WeeklyAlertTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_alert_written_with_timestamp_and_reason(self):
        weekly._write_alert(self.root / "logs", "每周价格更新失败：codes 步骤失败")
        log = self.root / "logs" / "alert.log"
        self.assertTrue(log.exists(), "周更失败必须留下 alert.log")
        text = log.read_text(encoding="utf-8")
        self.assertIn("每周价格更新失败", text)
        # 格式与日更一致：ISO 时间 \t 日期 \t 原因
        parts = text.strip().split("\t")
        self.assertEqual(len(parts), 3, f"告警格式应为三段：{parts}")
        self.assertRegex(parts[0], r"^\d{4}-\d{2}-\d{2}T")

    def test_alert_appends_not_overwrites(self):
        weekly._write_alert(self.root / "logs", "第一条")
        weekly._write_alert(self.root / "logs", "第二条")
        text = (self.root / "logs" / "alert.log").read_text(encoding="utf-8")
        self.assertIn("第一条", text)
        self.assertIn("第二条", text)


if __name__ == "__main__":
    unittest.main()
