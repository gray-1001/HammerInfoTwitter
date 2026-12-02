# -*- coding: utf-8 -*-
"""国内价目表导入（每周一由周更自动调用）。

为什么不是爬虫：GW 中国店铺在 `warhammer.com/zh-CN`，前置 AWS WAF 验证码
（实测 HTTP 202 + 4691 字节 challenge 页，无人值守浏览器过不了 captcha）；
国内也没有独立的可抓域名（games-workshop.com.cn / shop.warhammer.com.cn 均已失效）。

因此这条链路是「放表即导入」：
  1. 从 GW 中国店/经销商导出价目表（xlsx）；
  2. 放进 `data/incoming/`（文件名随意，建议带日期）；
  3. 每周一 09:00 的周更会自动导入，写入 `cn_official` / `cn_trade` 价格点，
     观测日期取文件修改日期。

用法：
    python scripts/import_gw_cn.py            # 有新文件就导入
    python scripts/import_gw_cn.py --dry-run  # 只看会导入哪个文件
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.stdout.reconfigure(encoding="utf-8")

from infotwitter.config import load_config  # noqa: E402
from infotwitter.db import CST, Database  # noqa: E402
from infotwitter.pricing.importers import (  # noqa: E402
    _iso_week,
    import_gw_excel,
    record_price_run,
)


def _last_import(conn: object) -> dict:
    row = conn.execute(
        "SELECT stats FROM price_runs WHERE stats LIKE '%cn_excel%' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if not row or not row["stats"]:
        return {}
    try:
        return json.loads(row["stats"]).get("cn_excel") or {}
    except (ValueError, TypeError):
        return {}


def find_newest(incoming: Path) -> Path | None:
    """目录里最新的价目表（跳过 Excel 的 ~$ 临时文件）。"""
    if not incoming.exists():
        return None
    files = [
        p for p in incoming.iterdir()
        if p.is_file() and p.suffix.lower() in (".xlsx", ".xls")
        and not p.name.startswith("~$")
    ]
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


def run_import(db: Database, incoming: Path, dry_run: bool = False) -> dict:
    """有新文件才导入；返回统计（skipped=no_file/unchanged 时不动库）。"""
    newest = find_newest(incoming)
    if newest is None:
        return {"skipped": "no_file", "dir": str(incoming)}

    mtime = newest.stat().st_mtime
    last = _last_import(db.conn)
    if last and float(last.get("mtime") or 0) >= mtime:
        return {"skipped": "unchanged", "file": newest.name}

    observed = datetime.fromtimestamp(mtime, CST).date().isoformat()
    if dry_run:
        return {"dry_run": True, "file": newest.name, "observed_at": observed}

    result = import_gw_excel(db.conn, newest, observed_at=observed)
    record_price_run(db.conn, _iso_week(), {
        "cn_excel": {"file": newest.name, "mtime": mtime, "observed_at": observed},
        **result,
    })
    return {"file": newest.name, "observed_at": observed, **result}


def cn_price_age_days(conn: object) -> int:
    """国内官店价距今天数；没有任何国内价时返回一个很大的数。"""
    row = conn.execute(
        "SELECT MAX(observed_at) FROM price_points WHERE channel='cn_official'"
    ).fetchone()
    last = str(row[0] or "")[:10]
    if not last:
        return 10 ** 6
    try:
        return (date.today() - date.fromisoformat(last)).days
    except ValueError:
        return 10 ** 6


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    cfg = load_config()
    db = Database(cfg.db_path)
    incoming = ROOT / str(cfg.get("pricing.cn_incoming_dir", "data/incoming"))
    try:
        stats = run_import(db, incoming, args.dry_run)
        age = cn_price_age_days(db.conn)
        print(f"国内官店价最新观测：{age} 天前")
        print(json.dumps(stats, ensure_ascii=False))
        if stats.get("skipped") == "no_file":
            print(f"提示：把 GW 国内价目表（xlsx）放进 {incoming} 即可自动导入")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"导入失败：{type(exc).__name__}: {exc}")
        return 2
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
