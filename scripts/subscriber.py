# -*- coding: utf-8 -*-
"""群组订阅管理 CLI：同步 / 登记到期 / 续费 / 自动清理。

用法：
    python scripts/subscriber.py sync                 # 拉群成员进本地表
    python scripts/subscriber.py list                 # 看到期情况
    python scripts/subscriber.py set Bro --days 30    # 登记 30 天
    python scripts/subscriber.py set Bro --until 2027-01-08
    python scripts/subscriber.py renew Bro --days 30  # 续费（自动解黑）
    python scripts/subscriber.py cleanup --dry-run    # 预览要清理谁
    python scripts/subscriber.py cleanup              # 真清理（移出+拉黑）
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.stdout.reconfigure(encoding="utf-8")

from infotwitter.config import load_config  # noqa: E402
from infotwitter.subscription import (  # noqa: E402
    OpenApiError,
    PushPlusOpenApi,
    Store,
    cleanup,
    find_member,
    pick_candidate,
    set_expiry,
    sync,
    sync_friends,
    unregistered,
)


def _deps(cfg):
    store_path = ROOT / str(cfg.get("push.subscription_store", "data/subscribers.json"))
    api = PushPlusOpenApi(
        str(cfg.get("push.pushplus_token", "") or ""),
        str(cfg.get("push.pushplus_secret_key", "") or ""),
    )
    return api, Store.load(store_path), str(cfg.get("push.pushplus_topic", "") or "")


def _default_days(cfg) -> int:
    try:
        return int(cfg.get("push.subscription_default_days", 14) or 14)
    except (TypeError, ValueError):
        return 14


def _days_left(rec: dict) -> str:
    exp = rec.get("expiresAt") or ""
    if not exp:
        return "—"
    try:
        left = (datetime.strptime(exp, "%Y-%m-%d").date() - date.today()).days
    except ValueError:
        return "?"
    return f"{left} 天"


def cmd_sync(cfg, args) -> int:
    api, store, topic = _deps(cfg)
    stats = sync(api, store, topic)
    print(f"群组 #{stats['topic_id']}：成员 {stats['members']}，新增 {stats['added']}，离群 {stats['left']}")
    print(f"本地表：{store.path}")
    return 0


def cmd_list(cfg, args) -> int:
    api, store, topic = _deps(cfg)
    if not store.members:
        print("本地表为空，先跑 sync")
        return 0
    print(f"{'昵称':<14}{'加入':<12}{'到期':<12}{'剩余':<8}状态")
    for rec in sorted(store.members.values(), key=lambda r: r.get("joinedAt") or ""):
        status = rec.get("status", "")
        expiry = "永久" if status == "unlimited" else (rec.get("expiresAt") or "—")
        left = "—" if status == "unlimited" else _days_left(rec)
        print(f"{rec.get('nickName',''):<14}{rec.get('joinedAt',''):<12}"
              f"{expiry:<12}{left:<8}{status}")
    return 0


def _pick(store: Store, keyword: str):
    hits = find_member(store, keyword)
    if not hits:
        print(f"找不到匹配「{keyword}」的成员")
        return None
    if len(hits) > 1:
        print("匹配到多个成员，请用更精确的昵称或 openId 前缀：")
        for open_id, rec in hits:
            print(f"  {rec.get('nickName')}  {open_id[:10]}…")
        return None
    return hits[0]


def cmd_set(cfg, args) -> int:
    api, store, topic = _deps(cfg)
    picked = _pick(store, args.keyword)
    if not picked:
        return 2
    open_id, rec = picked
    rec = set_expiry(store, open_id, days=args.days or _default_days(cfg),
                     until=args.until, forever=args.forever)
    try:
        if rec.get("relationId"):
            remark = "永久" if rec.get("status") == "unlimited" else f"到期{rec['expiresAt']}"
            api.edit_remark(rec["relationId"], remark)
        when = "永久" if rec.get("status") == "unlimited" else f"到期 {rec['expiresAt']}"
        print(f"已登记：{rec.get('nickName')}  {when}")
    except OpenApiError as exc:
        print(f"本地已登记，但写群备注失败：{exc}")
    return 0


def cmd_renew(cfg, args) -> int:
    api, store, topic = _deps(cfg)
    picked = _pick(store, args.keyword)
    if not picked:
        return 2
    open_id, rec = picked
    days = args.days or _default_days(cfg)
    base = date.today()
    if rec.get("expiresAt"):
        try:
            base = max(base, datetime.strptime(rec["expiresAt"], "%Y-%m-%d").date())
        except ValueError:
            pass
    new_expiry = base + timedelta(days=days)
    rec["expiresAt"] = new_expiry.isoformat()
    rec["status"] = "active"
    store.save()
    # 被拉黑的先解黑，否则对方重新扫码进不来
    try:
        topic_info = api.find_topic(topic)
        for item in api.blacklist(topic_info.get("topicId")):
            if str(item.get("openId")) == open_id:
                api.remove_blacklist(item.get("id"))
                print("已解除黑名单，请让对方重新扫码入群")
                break
        if rec.get("relationId"):
            api.edit_remark(rec["relationId"], f"到期{new_expiry.isoformat()}")
    except OpenApiError as exc:
        print(f"本地已续费，但接口操作失败：{exc}")
    print(f"已续费：{rec.get('nickName')} 到期 {new_expiry.isoformat()}")
    return 0


def cmd_friends(cfg, args) -> int:
    """拉好友列表，按昵称把好友令牌匹配到订阅人（用于到期私信）。"""
    api, store, topic = _deps(cfg)
    sync(api, store, topic)
    stats = sync_friends(store, api)
    print(f"好友 {stats['friends']} 人；匹配到订阅人 {stats['matched']}，"
          f"重名 {stats['ambiguous']}，未匹配 {stats['unmatched']}")
    for rec in store.members.values():
        mark = "✓" if rec.get("friendToken") else "✗"
        print(f"  {mark} {rec.get('nickName','')}  {rec.get('status','')}")
    return 0


def cmd_pending(cfg, args) -> int:
    api, store, topic = _deps(cfg)
    sync(api, store, topic)
    pool = unregistered(store)
    if not pool:
        print("没有待登记成员")
        return 0
    print("待登记成员（按加入时间倒序）：")
    for i, rec in enumerate(pool, 1):
        print(f"  {i}. {rec.get('nickName')}  加入 {rec.get('joinedAt')}")
    return 0


def cmd_add(cfg, args) -> int:
    """一条命令完成：同步 → 挑人 → 登记到期 → 写群备注。"""
    api, store, topic = _deps(cfg)
    sync(api, store, topic)
    pool = unregistered(store)
    if not pool:
        print("没有待登记成员（可能都已登记）")
        return 0

    target = pick_candidate(store, name=args.name, last=args.last)
    if target is None:
        print("待登记成员有多个，请用 --name 指定，或 --last 取最新：")
        for i, rec in enumerate(pool, 1):
            print(f"  {i}. {rec.get('nickName')}  加入 {rec.get('joinedAt')}")
        if not sys.stdin.isatty():
            return 2
        try:
            raw = input("选择编号（直接回车=最新）: ").strip() or "1"
            idx = int(raw)
        except (ValueError, EOFError):
            return 2
        target = pool[idx - 1] if 0 < idx <= len(pool) else pool[0]

    rec = set_expiry(store, target["openId"], days=args.days or _default_days(cfg),
                     until=args.until, forever=args.forever)
    if rec.get("relationId"):
        try:
            remark = "永久" if rec.get("status") == "unlimited" else f"到期{rec['expiresAt']}"
            api.edit_remark(rec["relationId"], remark)
        except OpenApiError as exc:
            print(f"本地已登记，但写群备注失败：{exc}")
    when = "永久" if rec.get("status") == "unlimited" else f"到期 {rec['expiresAt']}"
    print(f"已登记：{rec.get('nickName')}  {when}")
    print("提示：对方需要重新扫码才能收到后续消息的情况只发生在被拉黑后")
    return 0


def cmd_cleanup(cfg, args) -> int:
    api, store, topic = _deps(cfg)
    grace = args.purge_unregistered_days
    if grace is None:
        grace = int(cfg.get("push.unregistered_grace_days", 0) or 0)
    res = cleanup(api, store, topic_code=topic, dry_run=args.dry_run,
                  purge_unregistered_after=grace)
    if res["expired"]:
        print(f"{'[预览] ' if args.dry_run else ''}到期成员 {len(res['expired'])} 个：")
        for rec in res["expired"]:
            print(f"  {rec.get('nickName')}  到期 {rec.get('expiresAt')}")
    else:
        print("没有到期的成员")
    if res["purged"]:
        print(f"{'[预览] ' if args.dry_run else ''}超宽限未登记 {len(res['purged'])} 个：")
        for rec in res["purged"]:
            print(f"  {rec.get('nickName')}  加入 {rec.get('joinedAt')}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("sync").set_defaults(func=cmd_sync)
    sub.add_parser("list").set_defaults(func=cmd_list)

    p_set = sub.add_parser("set")
    p_set.add_argument("keyword")
    p_set.add_argument("--days", type=int, default=None)
    p_set.add_argument("--until")
    p_set.add_argument("--forever", action="store_true", help="永久（不设到期日）")
    p_set.set_defaults(func=cmd_set)

    p_renew = sub.add_parser("renew")
    p_renew.add_argument("keyword")
    p_renew.add_argument("--days", type=int, default=None)
    p_renew.set_defaults(func=cmd_renew)

    sub.add_parser("friends").set_defaults(func=cmd_friends)

    sub.add_parser("pending").set_defaults(func=cmd_pending)

    p_add = sub.add_parser("add")
    p_add.add_argument("--name", help="按昵称匹配（可只写一部分）")
    p_add.add_argument("--last", action="store_true", help="直接取最新加入的未登记成员")
    p_add.add_argument("--days", type=int, default=None)
    p_add.add_argument("--forever", action="store_true")
    p_add.add_argument("--until")
    p_add.set_defaults(func=cmd_add)

    p_clean = sub.add_parser("cleanup")
    p_clean.add_argument("--dry-run", action="store_true")
    p_clean.add_argument("--purge-unregistered-days", type=int, default=None)
    p_clean.set_defaults(func=cmd_cleanup)

    args = ap.parse_args(argv)
    cfg = load_config()
    try:
        return int(args.func(cfg, args) or 0)
    except OpenApiError as exc:
        print(f"接口错误：{exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
