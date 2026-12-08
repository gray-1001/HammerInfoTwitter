# -*- coding: utf-8 -*-
"""把某天已推送的内容重新发一次（默认今天）。

用途：验证新的推送通道（例如 PushPlus 群组）、或补发一次。
特点：不重新采集、不重新分析、不改台账——内容来自当天的 `pushes` 记录，
      但用当前模板重新排版（比如价格槽移除后的编号、中文社区等级）。

用法：
    python scripts/resend_today.py                 # 今天
    python scripts/resend_today.py --date 2026-12-08
    python scripts/resend_today.py --dry-run       # 只打印，不发送
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.stdout.reconfigure(encoding="utf-8")

from infotwitter.config import load_config  # noqa: E402
from infotwitter.db import CST, Database  # noqa: E402
from infotwitter.notify import build_notifier  # noqa: E402
from infotwitter.pipeline import score_cn_story  # noqa: E402
from infotwitter.render import build_push_message, build_push_title  # noqa: E402


def _story(row: dict) -> dict:
    story = dict(row)
    ids = story.get("source_ids")
    if isinstance(ids, str):
        try:
            story["source_ids"] = json.loads(ids)
        except json.JSONDecodeError:
            story["source_ids"] = [ids]
    story["n_sources"] = int(story.get("n_sources") or 1)
    return story


def _age_days(story: dict) -> float:
    ref = story.get("published_at") or story.get("first_seen_at")
    try:
        dt = datetime.fromisoformat(str(ref))
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, (datetime.now(CST) - dt).total_seconds() / 86400)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None, help="推送日期 YYYY-MM-DD，默认今天")
    ap.add_argument("--dry-run", action="store_true", help="只打印不发送")
    ap.add_argument("--preview", action="store_true",
                    help="发送最近一次 dry-run 生成的预览（默认行为）")
    ap.add_argument("--ledger", action="store_true",
                    help="重放当天台账里的实际推送内容（旧版，含当时的问题）")
    args = ap.parse_args(argv)

    cfg = load_config()
    date = args.date or datetime.now(CST).date().isoformat()

    preview_path = cfg.report_dir / "_dryrun" / f"push-{date}.html"
    use_preview = args.preview or (not args.ledger and preview_path.exists())
    if use_preview:
        path = preview_path
        if not path.exists():
            print(f"没有预览文件：{path}\n先跑一次 run.py run --no-collect --dry-run")
            return 2
        title = f"【战锤日报 {date[5:]}】"
        text = path.read_text(encoding="utf-8")
        notifier = build_notifier(cfg)
        print(f"来源：预览（重新选槽）{path.name}（{len(text)} 字符）")
        print(f"通道 {notifier.name}  topic={getattr(notifier, 'topic', '') or '（个人）'}")
        if args.dry_run:
            print("---- dry-run，不发送 ----")
            return 0
        ok, msg = notifier.send(title, text)
        close = getattr(notifier, "close", None)
        if close:
            close()
        print("发送结果:", ok, msg)
        return 0 if ok else 1

    print(f"来源：台账（当天实际推送内容）{date}")
    db = Database(cfg.db_path, read_only=True)
    try:
        rows = db.conn.execute(
            "SELECT p.slot, p.importance, s.* FROM pushes p"
            " LEFT JOIN stories s ON s.id = p.story_id"
            " WHERE p.push_date=? ORDER BY p.slot",
            (date,),
        ).fetchall()
    finally:
        db.close()

    if not rows:
        print(f"{date} 没有推送记录，无法重发")
        return 2

    general: list[dict] = []
    cn: dict | None = None
    for row in rows:
        if row["id"] is None:  # 历史价格行没有 story
            continue
        story = _story(row)
        story["_decayed"] = row["importance"]
        if row["slot"] <= 4:
            general.append(story)
        elif cn is None:
            scored = score_cn_story(story, cfg)
            cn = {
                **story,
                "cn_score": scored["cn_score"],
                "cn_breakdown": scored["cn_breakdown"],
                "age_days": round(_age_days(story), 1),
            }

    slots = {"mode": "normal", "general": general, "cn": cn}
    notifier = build_notifier(cfg)
    title = build_push_title(slots, date)
    # 群组场景不带内网链接；等有公网域名后由 push.include_report_link 控制
    text = build_push_message(
        slots, date, "", notifier.content_type, notifier.max_bytes,
        allow_split=(notifier.name == "wecom_bot"),
    )

    print(f"日期 {date}  通道 {notifier.name}  topic={getattr(notifier, 'topic', '') or '（个人）'}")
    print(f"标题 {title}")
    print(f"内容 {len(text)} 字符 / {len(text.encode('utf-8'))} 字节")
    if args.dry_run:
        print("---- dry-run，不发送 ----")
        print(text[:1000])
        return 0

    ok, msg = notifier.send(title, text)
    close = getattr(notifier, "close", None)
    if close:
        close()
    print("发送结果:", ok, msg)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
