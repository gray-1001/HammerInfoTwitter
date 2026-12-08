# -*- coding: utf-8 -*-
"""PushPlus 群组推送与链接开关的回归测试。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from infotwitter.config import load_config  # noqa: E402
from infotwitter.notify import PushPlusNotifier, build_notifier  # noqa: E402
from infotwitter.render import build_push_text  # noqa: E402


class _Resp:
    content = b'{"code":200}'

    def json(self):
        return {"code": 200}


class _FakeClient:
    def __init__(self):
        self.payload = None

    def post(self, url, json=None):
        self.payload = json
        return _Resp()


class PushPlusTopicTest(unittest.TestCase):
    def test_topic_in_payload(self):
        n = PushPlusNotifier("token-abc", topic="114514")
        fake = _FakeClient()
        n._client = fake
        ok, _ = n.send("标题", "正文")
        self.assertTrue(ok)
        self.assertEqual(fake.payload["topic"], "114514")
        self.assertEqual(fake.payload["token"], "token-abc")

    def test_no_topic_means_personal(self):
        n = PushPlusNotifier("token-abc")
        fake = _FakeClient()
        n._client = fake
        n.send("标题", "正文")
        self.assertNotIn("topic", fake.payload)

    def test_build_notifier_reads_topic(self):
        cfg = load_config()
        data = cfg.as_dict()
        data.setdefault("push", {}).update({
            "channel": "pushplus",
            "pushplus_token": "token-abc",
            "pushplus_template": "html",
            "pushplus_topic": "114514",
        })
        notifier = build_notifier(cfg)
        self.assertIsInstance(notifier, PushPlusNotifier)
        self.assertEqual(notifier.topic, "114514")


class ReportLinkSwitchTest(unittest.TestCase):
    def test_link_omitted_when_empty(self):
        slots = {"mode": "normal", "general": [], "cn": None}
        text = build_push_text(slots, "2026-12-08", "", 20000)
        self.assertNotIn("完整版", text)

    def test_link_kept_when_given(self):
        slots = {"mode": "normal", "general": [], "cn": None}
        text = build_push_text(slots, "2026-12-08", "https://example.com/a.html", 20000)
        self.assertIn("完整版 → https://example.com/a.html", text)


if __name__ == "__main__":
    unittest.main()

class PushPlusFriendTest(unittest.TestCase):
    def test_to_overrides_topic(self):
        n = PushPlusNotifier("token-abc", topic="114514", to="friend-xyz")
        fake = _FakeClient()
        n._client = fake
        n.send("标题", "正文")
        self.assertEqual(fake.payload["to"], "friend-xyz")
        self.assertNotIn("topic", fake.payload)
