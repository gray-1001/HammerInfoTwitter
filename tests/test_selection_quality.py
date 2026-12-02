# -*- coding: utf-8 -*-
"""针对 04 号核查报告成立项的回归测试。

覆盖：
- 跨语言重复占槽（P0-1）：diversify 改用 title_zh 后只留一条
- 空摘要推送（P0-2）：有足够可展示候选时，空摘要条目被降级
- 游戏配额被分类错误绕过（漏项）：Darktide 标成 rules 仍算游戏内容
- 中文槽也受游戏配额约束（漏项）
- 空摘要渲染占位（P0-2 展示侧）
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from infotwitter.config import load_config  # noqa: E402
from infotwitter.db import CST  # noqa: E402
from infotwitter.pipeline import is_game_like, select_slots  # noqa: E402
from infotwitter.render import build_report  # noqa: E402


def _story(sid: str, title: str, *, title_zh: str = "", score: float = 50.0,
           event_type: str = "rules", hours_ago: int = 2,
           summary: str = "摘要：这条新闻讲了什么。", why: str = "为什么重要",
           scope: str = "global", magnitude: float = 3.0) -> dict:
    now = datetime.now(CST)
    return {
        "id": sid,
        "canonical_title": title,
        "title_zh": title_zh,
        "event_type": event_type,
        "category": "40k",
        "impact_scope": scope,
        "authenticity": "L1",
        "first_seen_at": (now - timedelta(hours=hours_ago)).isoformat(),
        "published_at": (now - timedelta(hours=hours_ago + 1)).isoformat(),
        "time_source": "article",
        "importance_total": score,
        "magnitude_raw": magnitude,
        "actionability_raw": 3.0,
        "n_sources": 1,
        "source_ids": ["whc_news"],
        "primary_url": "https://example.com/x",
        "summary": summary,
        "why_matters": why,
    }


class CrossLanguageDuplicateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config()

    def test_same_event_two_languages_takes_one_slot(self):
        """11-24 槽1/槽2：中文转载 + 英文原发，按译名判重后只留一条。"""
        stories = [
            _story("zh", "《战锤40K：战争黎明4》「指挥官版」宣传片公布！",
                   title_zh="《战锤40K：战争黎明4》指挥官版宣传片公布",
                   score=61.4, event_type="game"),
            _story("en", "Warhammer 40,000: Dawn of War 4 - Official Commander Edition",
                   title_zh="《战锤40K：战争黎明4》官方指挥官版预告片",
                   score=59.4, event_type="game"),
            _story("other1", "New Custodes models revealed", title_zh="禁军新模型公布",
                   score=50, event_type="mini"),
            _story("other2", "Ruleshammer: coherency explained", title_zh="规则解读：单位连贯性",
                   score=48),
        ]
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[])
        ids = [s["id"] for s in slots["general"]]
        picked = [i for i in ids if i in ("zh", "en")]
        self.assertEqual(len(picked), 1, f"同一事件占了多槽：{ids}")


class EmptySummaryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config()

    def test_empty_summary_demoted_when_described_exist(self):
        stories = [
            _story("empty", "Huge news without summary", score=90,
                   summary="", why=""),
        ] + [
            _story(f"d{i}", f"Other news {i}", score=50 - i) for i in range(4)
        ]
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[])
        ids = [s["id"] for s in slots["general"]]
        self.assertNotIn("empty", ids, "有足够可展示候选时不应推空摘要条目")
        self.assertGreaterEqual(slots["stats"]["empty_summary_skipped"], 1)

    def test_empty_summary_still_fills_when_nothing_else(self):
        stories = [
            _story("e1", "Custodes shield captain revealed", score=70, summary="", why=""),
            _story("e2", "Ork squig herd rules", score=68, summary="", why=""),
            _story("e3", "Necron monolith datasheet", score=66, summary="", why=""),
            _story("e4", "Tau hammerhead points change", score=64, summary="", why=""),
        ]
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[])
        self.assertEqual(len(slots["general"]), 4, "全都没有摘要时仍需保证槽位有内容")

    def test_report_shows_placeholder(self):
        item = {**_story("x", "Bare news", score=70, summary="", why="")}
        slots = {"mode": "normal", "general": [item], "product": [], "cn": None,
                 "product_rows": [], "stats": {}}
        with tempfile.TemporaryDirectory() as tmp:
            path = build_report(
                slots, "2026-12-02", Path(tmp),
                run_stats={"collected": 1, "inserted": 1, "stories": 1, "skipped_collect": False},
                llm_stats={"provider": "deepseek", "calls": 1, "tokens": 10, "failures": 0},
                failed_sources=[], write_latest=False,
            )
            html = path.read_text(encoding="utf-8")
        self.assertIn("本条暂无摘要", html)


class GameQuotaBypassTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config()

    def test_mislabeled_game_still_counted(self):
        """Darktide 被标成 rules，仍应占用游戏配额（12-01 的真实情况）。"""
        self.assertTrue(is_game_like({"event_type": "rules",
                                      "title_zh": "《战锤40K：暗潮》公布新职业",
                                      "canonical_title": "Darktide Unveils New Sister"}))
        stories = [
            _story("g1", "Dawn of War 4 trailer", title_zh="战争黎明4 预告", score=70,
                   event_type="game"),
            _story("g2", "Darktide Unveils New Sister", title_zh="暗潮新职业公布", score=68,
                   event_type="rules"),   # 错标
            _story("g3", "Space Marine 2 update", title_zh="星际战士2 更新", score=66,
                   event_type="game"),
            _story("m1", "New Custodes models", title_zh="禁军新模型", score=50,
                   event_type="mini"),
            _story("r1", "Ruleshammer coherency", title_zh="规则解读", score=46),
        ]
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[])
        game_ids = [s["id"] for s in slots["general"] if is_game_like(s)]
        quota = int(self.cfg.get("slots.max_game", 2) or 0)
        self.assertLessEqual(len(game_ids), quota, f"游戏内容 {game_ids} 超过配额 {quota}")

    def test_cn_slot_respects_quota(self):
        """中文槽也不能再塞一条游戏内容。"""
        cfg = load_config()
        data = dict(cfg._data)
        data["thresholds"] = {**(data.get("thresholds") or {}),
                              "cn_slot_min": 0, "cn_min_magnitude": 0}
        cfg2 = type(cfg)(data, cfg.sources)
        stories = [
            _story("g1", "Dawn of War 4 trailer", title_zh="战争黎明4", score=70,
                   event_type="game"),
            _story("g2", "Darktide new class", title_zh="暗潮新职业", score=68,
                   event_type="rules"),
            _story("m1", "Custodes models", title_zh="禁军模型", score=50, event_type="mini"),
            _story("cn1", "PSP 战锤小队指令 汉化版发布", title_zh="PSP 战锤小队指令 汉化版发布",
                   score=60, event_type="game", scope="cn_community", magnitude=4.0),
        ]
        slots = select_slots(stories, cfg2, set(), [], recent_titles=[])
        games = [s["id"] for s in slots["general"] if is_game_like(s)]
        if slots.get("cn") is not None:
            games.append(slots["cn"]["id"])
        self.assertLessEqual(len(games), 2, f"含中文槽共 {games} 条游戏内容")


class RenderPolishTest(unittest.TestCase):
    def test_repeated_date_range_collapsed(self):
        from infotwitter.render import _dedupe_date_range

        self.assertEqual(
            _dedupe_date_range("指挥官版可于11月30日提前解锁，游戏将于12月3日（标准版）至 12月3日发售。"),
            "指挥官版可于11月30日提前解锁，游戏将于12月3日（标准版）发售。",
        )

    def test_real_range_kept(self):
        from infotwitter.render import _dedupe_date_range

        text = "活动从11月30日至12月3日举行"
        self.assertEqual(_dedupe_date_range(text), text)

    def test_street_stale_days(self):
        from infotwitter.render import _street_stale_days

        self.assertEqual(_street_stale_days({}), 0)
        self.assertEqual(_street_stale_days({"street_last_date": ""}), 0)
        self.assertGreater(_street_stale_days({"street_last_date": "2026-11-18"}), 7)


if __name__ == "__main__":
    unittest.main()
