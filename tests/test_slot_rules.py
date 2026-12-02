# -*- coding: utf-8 -*-
"""选槽新规则：游戏配额、跨天近似去重。

对应 2026-11-29 运行期核查的 R-03 / R-04：
- R-03：9 天 40 条推送里 game 占 52.5%，模型/规则类被挤掉 → 加每日硬配额；
- R-04：同一事件换一天重新聚类会换 story_id，只靠 pushed_ids 挡不住 →
  按近几天已推送标题的相似度再挡一次。
"""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from infotwitter.config import load_config  # noqa: E402
from infotwitter.db import CST  # noqa: E402
from infotwitter.pipeline import is_recent_duplicate, select_slots  # noqa: E402


def _story(sid: str, title: str, *, score: float = 50.0, event_type: str = "rules",
           hours_ago: int = 2) -> dict:
    now = datetime.now(CST)
    return {
        "id": sid,
        "canonical_title": title,
        "title_zh": "",
        "event_type": event_type,
        "category": "40k",
        "impact_scope": "global",
        "authenticity": "L1",
        "first_seen_at": (now - timedelta(hours=hours_ago)).isoformat(),
        "published_at": (now - timedelta(hours=hours_ago + 1)).isoformat(),
        "time_source": "article",
        "importance_total": score,
        "magnitude_raw": 3.0,
        "actionability_raw": 3.0,
        "n_sources": 1,
        "source_ids": ["whc_news"],
        "primary_url": "https://example.com/x",
        "summary": "这是一条测试摘要，用来让候选通过展示性校验。",
        "why_matters": "为什么重要",
    }


class GameQuotaTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config()

    def test_game_quota_limits_slots(self):
        """即使游戏新闻分数最高，也不能占满 4 个通用槽。"""
        stories = [
            _story(f"g{i}", f"Dawn of War 4 news number {i}", score=70, event_type="game")
            for i in range(4)
        ] + [_story("m1", "New Custodes models revealed", score=45, event_type="mini")]
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[])
        games = [s for s in slots["general"] if s.get("event_type") == "game"]
        quota = int(self.cfg.get("slots.max_game", 2) or 0)
        self.assertLessEqual(len(games), quota, f"game 槽位 {len(games)} 超过配额 {quota}")
        self.assertTrue(any(s["id"] == "m1" for s in slots["general"]),
                        "非游戏内容应当在配额之外补进来")

    def test_quota_zero_means_unlimited(self):
        cfg = load_config()
        data = dict(cfg._data)
        data["slots"] = {**(data.get("slots") or {}), "max_game": 0}
        cfg2 = type(cfg)(data, cfg.sources)
        stories = [
            _story("g1", "Dawn of War 4 trailer released", score=70, event_type="game"),
            _story("g2", "Darktide new class announced", score=68, event_type="game"),
            _story("g3", "Space Marine 2 patch notes", score=66, event_type="game"),
            _story("g4", "Total War DLC roadmap", score=64, event_type="game"),
        ]
        slots = select_slots(stories, cfg2, set(), [], recent_titles=[])
        self.assertEqual(len(slots["general"]), 4)


class RecentDedupTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config()

    def test_similarity_helper(self):
        self.assertTrue(is_recent_duplicate(
            "《战锤40K：战争黎明4》公布指挥官版预告片",
            ["战锤40,000：战争黎明4 官方指挥官版预告片"], 0.4))
        self.assertFalse(is_recent_duplicate(
            "New Custodes models revealed", ["Dawn of War 4 trailer"], 0.5))

    def test_recent_title_excluded_from_slots(self):
        """近 3 天推过的近似标题不能再入选，即使分数更高。"""
        stories = [
            _story("dup", "《战锤40K：战争黎明4》公布指挥官版预告片", score=80,
                   event_type="game"),
            _story("fresh", "New Custodes models revealed", score=45, event_type="mini"),
        ]
        slots = select_slots(
            stories, self.cfg, set(), [],
            recent_titles=["战锤40,000：战争黎明4 官方指挥官版预告片"],
        )
        ids = [s["id"] for s in slots["general"]]
        self.assertNotIn("dup", ids, "跨天近似重复应当被挡掉")
        self.assertIn("fresh", ids)

    def test_stats_reports_skipped(self):
        stories = [_story("dup", "《战锤40K：战争黎明4》公布指挥官版预告片", score=80)]
        slots = select_slots(stories, self.cfg, set(), [],
                             recent_titles=["战争黎明4 官方指挥官版预告片"])
        # 相似度可能不达阈值，这里只要求字段存在且为整数
        self.assertIsInstance(slots.get("stats", {}).get("recent_dup_skipped"), int)


if __name__ == "__main__":
    unittest.main()
