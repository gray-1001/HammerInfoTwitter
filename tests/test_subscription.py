# -*- coding: utf-8 -*-
"""订阅管理逻辑测试（不触网，用假 API）。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from infotwitter.subscription import (  # noqa: E402
    Store,
    cleanup,
    due_soon,
    sync_friends,
    find_member,
    mark_reminded,
    pick_candidate,
    set_expiry,
    sync,
    unregistered,
)


class FakeApi:
    def __init__(self, members):
        self._members = members
        self.deleted: list[int] = []
        self.blacklisted: list[int] = []
        self.remarks: dict[int, str] = {}

    def find_topic(self, code):
        return {"topicId": 42, "topicCode": code}

    def members(self, topic_id):
        return self._members

    def delete_member(self, relation_id):
        self.deleted.append(int(relation_id))

    def blacklist_member(self, relation_id):
        self.blacklisted.append(int(relation_id))

    def blacklist(self, topic_id):
        return []

    def remove_blacklist(self, blacklist_id):
        pass

    def edit_remark(self, relation_id, remark):
        self.remarks[int(relation_id)] = remark


def member(open_id="o1", name="Bro", rid=301358, joined="2026-12-01"):
    return {"openId": open_id, "nickName": name, "id": rid,
            "followTime": joined + " 10:00:00", "isFollow": 1, "remark": ""}


class SubscriptionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "subs.json"
        self.store = Store.load(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sync_adds_unregistered(self):
        api = FakeApi([member()])
        stats = sync(api, self.store, "114514", now=date(2026, 12, 8))
        self.assertEqual(stats["added"], 1)
        rec = self.store.members["o1"]
        self.assertEqual(rec["status"], "unregistered")
        self.assertEqual(rec["joinedAt"], "2026-12-01")

    def test_sync_marks_left(self):
        self.store.members["o1"] = {"openId": "o1", "nickName": "Bro", "relationId": 1,
                                    "joinedAt": "2026-12-01", "expiresAt": "2026-12-31",
                                    "status": "active", "note": ""}
        sync(FakeApi([]), self.store, "114514")
        self.assertEqual(self.store.members["o1"]["status"], "left")

    def test_set_expiry_days_and_until(self):
        sync(FakeApi([member()]), self.store, "114514")
        rec = set_expiry(self.store, "o1", days=30, now=date(2026, 12, 8))
        self.assertEqual(rec["expiresAt"], "2027-01-07")
        self.assertEqual(rec["status"], "active")
        rec = set_expiry(self.store, "o1", until="2027-02-01")
        self.assertEqual(rec["expiresAt"], "2027-02-01")

    def test_cleanup_removes_only_expired(self):
        self.store.members = {
            "o1": {"openId": "o1", "nickName": "Old", "relationId": 11,
                   "joinedAt": "2026-11-01", "expiresAt": "2026-12-01",
                   "status": "active", "note": ""},
            "o2": {"openId": "o2", "nickName": "New", "relationId": 22,
                   "joinedAt": "2026-12-05", "expiresAt": "2027-01-05",
                   "status": "active", "note": ""},
        }
        api = FakeApi([])
        res = cleanup(api, self.store, topic_code="114514", now=date(2026, 12, 8))
        self.assertEqual(len(res["expired"]), 1)
        self.assertEqual(api.deleted, [11])
        self.assertEqual(api.blacklisted, [11])
        self.assertEqual(self.store.members["o1"]["status"], "expired")
        self.assertEqual(self.store.members["o2"]["status"], "active")

    def test_cleanup_dry_run_touches_nothing(self):
        self.store.members = {
            "o1": {"openId": "o1", "nickName": "Old", "relationId": 11,
                   "joinedAt": "2026-11-01", "expiresAt": "2026-12-01",
                   "status": "active", "note": ""},
        }
        api = FakeApi([])
        res = cleanup(api, self.store, topic_code="114514",
                      now=date(2026, 12, 8), dry_run=True)
        self.assertEqual(len(res["expired"]), 1)
        self.assertEqual(api.deleted, [])
        self.assertEqual(self.store.members["o1"]["status"], "active")

    def test_purge_unregistered_after_grace(self):
        self.store.members = {
            "o1": {"openId": "o1", "nickName": "Free", "relationId": 11,
                   "joinedAt": "2026-11-20", "expiresAt": "",
                   "status": "unregistered", "note": ""},
        }
        api = FakeApi([])
        res = cleanup(api, self.store, topic_code="114514",
                      now=date(2026, 12, 8), purge_unregistered_after=3)
        self.assertEqual(len(res["purged"]), 1)
        self.assertEqual(api.deleted, [11])

    def test_find_member_by_nickname(self):
        sync(FakeApi([member()]), self.store, "114514")
        hits = find_member(self.store, "br")
        self.assertEqual(len(hits), 1)

    def test_store_persists(self):
        sync(FakeApi([member()]), self.store, "114514")
        again = Store.load(self.path)
        self.assertIn("o1", again.members)


if __name__ == "__main__":
    unittest.main()

class PickCandidateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store.load(Path(self.tmp.name) / "s.json")
        self.store.members = {
            "o1": {"openId": "o1", "nickName": "小明", "joinedAt": "2026-12-05",
                   "status": "unregistered", "expiresAt": "", "relationId": 1},
            "o2": {"openId": "o2", "nickName": "阿强", "joinedAt": "2026-12-08",
                   "status": "unregistered", "expiresAt": "", "relationId": 2},
            "o3": {"openId": "o3", "nickName": "老用户", "joinedAt": "2026-11-01",
                   "status": "active", "expiresAt": "2027-01-01", "relationId": 3},
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_unregistered_sorted_desc(self):
        names = [r["nickName"] for r in unregistered(self.store)]
        self.assertEqual(names, ["阿强", "小明"])

    def test_pick_by_name(self):
        self.assertEqual(pick_candidate(self.store, name="阿强")["openId"], "o2")

    def test_pick_last(self):
        self.assertEqual(pick_candidate(self.store, last=True)["openId"], "o2")

    def test_ambiguous_returns_none(self):
        self.assertIsNone(pick_candidate(self.store))

class ForeverAndReminderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store.load(Path(self.tmp.name) / "s.json")
        self.store.members = {
            "owner": {"openId": "owner", "nickName": "Bro", "joinedAt": "2026-12-01",
                      "expiresAt": "", "status": "unregistered", "relationId": 1},
            "u1": {"openId": "u1", "nickName": "小明", "joinedAt": "2026-12-01",
                   "expiresAt": "2026-12-10", "status": "active", "relationId": 2},
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_forever_set(self):
        rec = set_expiry(self.store, "owner", forever=True)
        self.assertEqual(rec["status"], "unlimited")
        self.assertEqual(rec["expiresAt"], "")

    def test_due_soon(self):
        soon = due_soon(self.store, days=2, now=date(2026, 12, 8))
        self.assertEqual([r["openId"] for r in soon], ["u1"])
        self.assertEqual(soon[0]["daysLeft"], 2)

    def test_due_soon_not_repeated_same_day(self):
        mark_reminded(self.store, ["u1"], now=date(2026, 12, 8))
        soon = due_soon(self.store, days=2, now=date(2026, 12, 8))
        self.assertEqual(soon, [])
        again = due_soon(self.store, days=2, now=date(2026, 12, 9))
        self.assertEqual([r["openId"] for r in again], ["u1"])

    def test_unlimited_never_expires(self):
        set_expiry(self.store, "owner", forever=True)
        soon = due_soon(self.store, days=30, now=date(2026, 12, 8))
        self.assertNotIn("owner", [r["openId"] for r in soon])

class SyncFriendsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store.load(Path(self.tmp.name) / "s.json")
        self.store.members = {
            "o1": {"openId": "o1", "nickName": "小明", "status": "active",
                   "expiresAt": "2026-12-20", "joinedAt": "2026-12-01"},
            "o2": {"openId": "o2", "nickName": "阿强", "status": "active",
                   "expiresAt": "2026-12-21", "joinedAt": "2026-12-02"},
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_match_by_nickname(self):
        class Api:
            def friends(self):
                return [{"nickName": "小明", "token": "ft-1"}]
        stats = sync_friends(self.store, Api())
        self.assertEqual(stats["matched"], 1)
        self.assertEqual(self.store.members["o1"]["friendToken"], "ft-1")
        self.assertFalse(self.store.members["o2"].get("friendToken"))

    def test_duplicate_names_ambiguous(self):
        class Api:
            def friends(self):
                return [{"nickName": "小明", "token": "a"}, {"nickName": "小明", "token": "b"}]
        stats = sync_friends(self.store, Api())
        self.assertEqual(stats["ambiguous"], 1)
        self.assertFalse(self.store.members["o1"].get("friendToken"))
