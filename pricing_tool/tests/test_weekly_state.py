# -*- coding: utf-8 -*-
"""周更编排的终态与告警（S-01 / S-02 / S-03）。

2026-11-30 那次：进程在 09:56 被 Ctrl+C 杀掉，price_runs 里连一行都没有，
alert.log 也没有记录——因为状态写入放在脚本最后。

这里验证：任何一步失败，main() 都必须落一条 price_runs（status=failed）
并写 alert.log（类别=价格）。
"""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from infotwitter.db import Database  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "weekly_price_update", ROOT / "scripts" / "weekly_price_update.py")
weekly = importlib.util.module_from_spec(spec)
spec.loader.exec_module(weekly)


class _Cfg:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self._d = {"pricing.cn_max_age_days": 10 ** 9}

    def get(self, key, default=None):
        return self._d.get(key, default)


class WeeklyStateMachineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db_path = self.dir / "t.db"
        self.log_dir = self.dir / "logs"
        self.log_dir.mkdir()
        self.cfg = _Cfg(self.db_path, self.log_dir)
        self._orig = (weekly.load_config, weekly.Database, weekly.run, weekly.setup_log)
        weekly.load_config = lambda: self.cfg
        weekly.Database = lambda path: Database(path)
        weekly.setup_log = lambda: (self.log_dir / "run.log",
                                    (self.log_dir / "run.log").open("a", encoding="utf-8"))

    def tearDown(self) -> None:
        weekly.load_config, weekly.Database, weekly.run, weekly.setup_log = self._orig
        self.tmp.cleanup()

    def test_failed_step_writes_record_and_alert(self):
        weekly.run = lambda script, *a, log_fh=None: 2  # 每一步都失败
        rc = weekly.main(["--skip-crawl"])
        self.assertEqual(rc, 2, "有步骤失败应返回 2")

        db = Database(self.db_path, read_only=True)
        try:
            rows = db.conn.execute("SELECT status FROM price_runs").fetchall()
        finally:
            db.close()
        self.assertEqual(len(rows), 1, "必须留下一条 price_runs 记录")
        self.assertEqual(rows[0]["status"], "failed")

        alert = (self.log_dir / "alert.log").read_text(encoding="utf-8")
        self.assertIn("[价格]", alert)
        self.assertIn("每周价格更新未完成", alert)

    def test_all_steps_ok_marks_ok(self):
        weekly.run = lambda script, *a, log_fh=None: 0
        rc = weekly.main(["--skip-crawl"])
        self.assertEqual(rc, 0)
        db = Database(self.db_path, read_only=True)
        try:
            row = db.conn.execute("SELECT status FROM price_runs").fetchone()
        finally:
            db.close()
        self.assertEqual(row["status"], "ok")
        self.assertFalse((self.log_dir / "alert.log").exists(), "成功时不应写告警")

    def test_dry_run_writes_nothing(self):
        weekly.run = lambda *a, **k: 0
        rc = weekly.main(["--dry-run"])
        self.assertEqual(rc, 0)
        db = Database(self.db_path, read_only=True)
        try:
            n = db.conn.execute("SELECT COUNT(*) FROM price_runs").fetchone()[0]
        finally:
            db.close()
        self.assertEqual(n, 0, "dry-run 不应写 price_runs")

    def test_exception_marks_crashed(self):
        def boom(*a, **k):
            raise RuntimeError("浏览器崩了")

        weekly.run = boom
        rc = weekly.main(["--skip-crawl"])
        self.assertEqual(rc, 3, "异常应返回 3（crashed）")
        db = Database(self.db_path, read_only=True)
        try:
            row = db.conn.execute("SELECT status, stats FROM price_runs").fetchone()
        finally:
            db.close()
        self.assertEqual(row["status"], "crashed")
        self.assertIn("浏览器崩了", row["stats"])
        alert = (self.log_dir / "alert.log").read_text(encoding="utf-8")
        self.assertIn("[价格]", alert)


if __name__ == "__main__":
    unittest.main()
