# -*- coding: utf-8 -*-
"""12-08 整改的回归测试（T-01/05/06/09/10）。"""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from infotwitter.config import load_config  # noqa: E402
from infotwitter.content import USELESS_HOSTS  # noqa: E402
from infotwitter.db import CST  # noqa: E402
from infotwitter.pipeline import (  # noqa: E402
    _build_story,
    normalize_title_zh,
    score_story,
    select_slots,
)
from infotwitter.render import _cn_level, build_push_message  # noqa: E402


def _story(sid: str, title: str, *, title_zh: str = "", score: float = 50.0,
           event_type: str = "rules", hours_ago: int = 2,
           category: str = "40k") -> dict:
    now = datetime.now(CST)
    return {
        "id": sid, "canonical_title": title, "title_zh": title_zh,
        "event_type": event_type, "category": category, "impact_scope": "global",
        "authenticity": "L1",
        "first_seen_at": (now - timedelta(hours=hours_ago)).isoformat(),
        "published_at": (now - timedelta(hours=hours_ago + 1)).isoformat(),
        "time_source": "article", "importance_total": score,
        "magnitude_raw": 3.0, "actionability_raw": 3.0, "n_sources": 1,
        "source_ids": ["whc_news"], "primary_url": "https://example.com/x",
        "summary": "这是一条测试摘要，用来通过展示性校验。", "why_matters": "为什么重要",
    }


class SameDayDedupTest(unittest.TestCase):
    """T-01：12-08 的「核心规则更新」两条必须只留一条。"""

    def setUp(self) -> None:
        self.cfg = load_config()

    def test_chinese_same_event_merged(self):
        stories = [
            _story("official", "Warhammer 40,000 December core rules update",
                   title_zh="Warhammer 40,000 十二月核心规则更新本周上线", score=61.6),
            _story("analysis", "Warhammer 40K core rules changes explained",
                   title_zh="Warhammer 40K 核心规则大改：指挥点修复与隐蔽规则调整", score=58.4),
            _story("other1", "New Custodes models revealed", title_zh="禁军新模型公布", score=50),
            _story("other2", "Kill Team preorders open", title_zh="杀戮小队开启预售", score=49),
        ]
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[])
        ids = [s["id"] for s in slots["general"]]
        self.assertEqual(len([i for i in ids if i in ("official", "analysis")]), 1,
                         f"同一事件占了两槽：{ids}")


class TimeAnomalyTest(unittest.TestCase):
    """T-05：published 晚于 first_seen 时 freshness 不能满分。"""

    def test_anomaly_caps_freshness(self):
        cfg = load_config()
        now = datetime.now(CST)
        story = {
            "authenticity": "L1", "magnitude_raw": 3.0, "n_sources": 1,
            "actionability_raw": 3.0, "category": "40k",
            "first_seen_at": (now - timedelta(days=2)).isoformat(),
            "published_at": now.isoformat(),  # 晚于 first_seen
            "time_source": "article",
        }
        result = score_story(story, cfg, {})
        breakdown = __import__("json").loads(result["score_breakdown"])
        self.assertTrue(breakdown["time_anomaly"])
        self.assertLessEqual(breakdown["freshness"], 2.5)


class SummaryFallbackTest(unittest.TestCase):
    """T-06：LLM 没给摘要时，用 feed 正文片段兜底。"""

    def test_feed_snippet_used(self):
        doc = {
            "id": 1, "source_id": "whc_news", "title": "New kit announced",
            "body": "Games Workshop has revealed a brand new kit for the "
                    "Adeptus Custodes, available for pre-order next Saturday worldwide.",
            "published_at": "2026-12-08T08:00:00+08:00",
            "discovered_at": "2026-12-08T09:00:00+08:00",
            "fetched_at": "2026-12-08T09:00:00+08:00",
            "url": "https://example.com/a", "tier": "L1", "time_source": "feed",
        }
        analysis = {"summary": "", "why_matters": "", "event_type": "mini",
                    "category": "40k", "magnitude": 3, "actionability": 3}
        story = _build_story([(doc, analysis)])
        self.assertTrue(story["summary"].strip(), "摘要为空时应回退到正文片段")
        self.assertIn("Adeptus Custodes", story["summary"])


class CnLevelTest(unittest.TestCase):
    """T-10：中文社区槽只显示等级。"""

    def test_levels(self):
        self.assertEqual(_cn_level(84), "强推")
        self.assertEqual(_cn_level(65), "推荐")
        self.assertEqual(_cn_level(50), "值得一看")
        self.assertEqual(_cn_level(None), "")


class UselessHostsTest(unittest.TestCase):
    """T-09：无效域名不再进抓取队列。"""

    def test_imdb_and_merch_skipped(self):
        for host in ("www.imdb.com", "imdb.com", "merch.warhammer.com"):
            self.assertIn(host, USELESS_HOSTS, host)


if __name__ == "__main__":
    unittest.main()

class RelativeGradeTest(unittest.TestCase):
    """评级按当日候选池相对排序，弱日不出现 A/B 通胀。"""

    def setUp(self) -> None:
        self.cfg = load_config()

    def test_grades_differ_within_day(self):
        stories = [
            _story("s1", "Top story of the day", score=68),
            _story("s2", "Second story", score=58),
            _story("s3", "Third story", score=52),
            _story("s4", "Fourth story", score=47),
        ] + [_story(f"p{i}", f"Pool story {i}", score=45 - i) for i in range(8)]
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[])
        grades = [s.get("_grade") for s in slots["general"]]
        self.assertGreaterEqual(len({g for g in grades if g}), 2, f"同一天评级应有区分：{grades}")

    def test_weak_day_has_no_a(self):
        stories = [_story(f"w{i}", f"Weak story {i}", score=50 - i) for i in range(8)]
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[])
        grades = [s.get("_grade") for s in slots["general"]]
        self.assertNotIn("A", grades, f"最高 50 分不该出现 A：{grades}")

class GuaranteedSlotTest(unittest.TestCase):
    """mini / 非 40K 的保底槽：分高就该顶掉最弱的一条。"""

    def setUp(self) -> None:
        self.cfg = load_config()

    def _four(self, prefix: str = "r"):
        titles = ["Ork boys get new rules", "Eldar tanks preview",
                  "Tau drones update", "Necron overlord lore"]
        return [
            _story(f"{prefix}{i}", titles[i], score=60 - i,
                   event_type="rules")
            for i in range(4)
        ]

    def test_mini_replaces_weakest(self):
        stories = self._four() + [
            _story("mini1", "New Space Marine squad revealed", score=62,
                   event_type="mini"),
        ]
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[])
        ids = [s["id"] for s in slots["general"]]
        self.assertEqual(len(ids), 4)
        self.assertIn("mini1", ids, f"模型新品应占一席：{ids}")
        self.assertNotIn("r3", ids, f"应被顶掉最弱的一条：{ids}")

    def test_non_40k_gets_slot(self):
        stories = self._four() + [
            _story("aos1", "Seraphon new models", score=61,
                   event_type="mini", category="aos"),
        ]
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[])
        ids = [s["id"] for s in slots["general"]]
        self.assertIn("aos1", ids, f"AoS 应占一席：{ids}")

    def test_no_downgrade_when_candidate_weaker(self):
        stories = self._four() + [
            _story("mini2", "Weak model post", score=30, event_type="mini"),
        ]
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[])
        ids = [s["id"] for s in slots["general"]]
        self.assertNotIn("mini2", ids, f"低于次条阈值不该顶掉别人：{ids}")

class MiniAlwaysTest(unittest.TestCase):
    """每天必须有模型：当天没有就从历史补，哪怕分数低于已选条目。"""

    def setUp(self) -> None:
        self.cfg = load_config()

    def _four(self):
        titles = ["Ork rules", "Eldar preview", "Tau update", "Necron lore"]
        return [_story(f"r{i}", titles[i], score=60 - i, event_type="rules")
                for i in range(4)]

    def test_history_mini_fills_empty_day(self):
        stories = self._four()
        history = [_story("old_mini", "Old model release", score=45,
                          event_type="mini"), ]
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[],
                             mini_history=history)
        ids = [s["id"] for s in slots["general"]]
        self.assertIn("old_mini", ids, f"历史模型应补进来：{ids}")

    def test_history_mini_replaces_even_if_weaker(self):
        stories = self._four()
        history = [_story("old_mini", "Old model release", score=30,
                          event_type="mini")]
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[],
                             mini_history=history)
        ids = [s["id"] for s in slots["general"]]
        self.assertIn("old_mini", ids, f"无模型日必须补一条：{ids}")
        self.assertEqual(len(ids), 4)

    def test_no_mini_anywhere_keeps_selection(self):
        stories = self._four()
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[],
                             mini_history=[])
        ids = [s["id"] for s in slots["general"]]
        self.assertEqual(len(ids), 4)
        self.assertNotIn("old_mini", ids)

class MiniNotAlwaysTopTest(unittest.TestCase):
    """模型保底不等于置顶：分数低就排在后面。"""

    def setUp(self) -> None:
        self.cfg = load_config()

    def test_weak_history_mini_goes_last(self):
        titles = ["Ork rules", "Eldar preview", "Tau update", "Necron lore"]
        stories = [_story(f"r{i}", titles[i], score=60 - i, event_type="rules")
                   for i in range(4)]
        history = [_story("old_mini", "Old model release", score=45,
                          event_type="mini")]
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[],
                             mini_history=history)
        ids = [s["id"] for s in slots["general"]]
        self.assertEqual(len(ids), 4)
        self.assertEqual(ids[-1], "old_mini", f"低分模型应排最后：{ids}")

    def test_strong_mini_can_be_first(self):
        titles = ["Ork rules", "Eldar preview", "Tau update", "Necron lore"]
        stories = [_story(f"r{i}", titles[i], score=50 - i, event_type="rules")
                   for i in range(4)]
        history = [_story("big_mini", "Big model release", score=70,
                          event_type="mini")]
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[],
                             mini_history=history)
        ids = [s["id"] for s in slots["general"]]
        self.assertEqual(ids[0], "big_mini", f"最高分模型应排第一：{ids}")

    def test_old_high_score_mini_sinks(self):
        titles = ["Ork rules", "Eldar preview", "Tau update", "Necron lore"]
        stories = [_story(f"r{i}", titles[i], score=60 - i, event_type="rules")
                   for i in range(4)]
        history = [_story("old_high", "Old but high", score=70,
                          event_type="mini", hours_ago=240)]
        slots = select_slots(stories, self.cfg, set(), [], recent_titles=[],
                             mini_history=history)
        ids = [s["id"] for s in slots["general"]]
        self.assertIn("old_high", ids)
        self.assertEqual(ids[-1], "old_high", f"老模型按衰减分应排最后：{ids}")

class PushHtmlStyleTest(unittest.TestCase):
    """推送 HTML：强制白底、不显示保底标签。"""

    def setUp(self) -> None:
        self.cfg = load_config()

    def _slots(self, reason: str):
        item = _story("s1", "Model release", score=60, event_type="mini")
        item["_slot_reason"] = reason
        return {"mode": "normal", "general": [item], "cn": None}

    def test_white_background(self):
        html = build_push_message(self._slots("qualified"), "2026-12-08", "", "html", 20000)
        self.assertIn("background-color:#ffffff", html)

    def test_no_mini_slot_label(self):
        html = build_push_message(self._slots("mini_slot"), "2026-12-08", "", "html", 20000)
        self.assertNotIn("模型保底", html)

    def test_old_mini_still_labeled(self):
        html = build_push_message(self._slots("mini_old"), "2026-12-08", "", "html", 20000)
        self.assertIn("往期模型", html)

class TitleNormalizeTest(unittest.TestCase):
    """机器直译的别扭标题要被改顺。"""

    def test_advent_countdown(self):
        self.assertEqual(normalize_title_zh("圣诞倒数7：Throne Questoris 节选"),
                         "圣诞倒数第 7 天：Throne Questoris 节选")

    def test_advent_daojishi(self):
        self.assertEqual(normalize_title_zh("圣诞倒计时6：无尽法术规则更新"),
                         "圣诞倒数第 6 天：无尽法术规则更新")

    def test_calendar_word_removed(self):
        self.assertEqual(normalize_title_zh("圣诞倒数日历第 7 天：节选"),
                         "圣诞倒数第 7 天：节选")

    def test_plain_title_untouched(self):
        self.assertEqual(normalize_title_zh("新刺客模型公开"), "新刺客模型公开")
