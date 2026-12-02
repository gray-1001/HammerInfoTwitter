# -*- coding: utf-8 -*-
"""每周新品：抓目录 → 补货号 → 补进商品目录 → 翻译 → 匹配写价。

为什么要单独一个编排：这五步以前都是手动按顺序跑的，任何一步漏掉都会让
"新品"进不了价格体系（比如只抓了目录不补货号，就永远匹配不上）。

用法：
    python scripts/weekly_price_update.py                # 完整一轮
    python scripts/weekly_price_update.py --skip-crawl    # 跳过抓取，用库里现有数据
    python scripts/weekly_price_update.py --dry-run       # 只打印每步会做什么

2026-12-02 改造（S-01 / S-02 / S-11）：
- 输出自己写 `logs/price-weekly-YYYYMMDD-HHMMSS.log`，不再依赖 shell 重定向。
  任务改用 pythonw 运行后没有控制台窗口，窗口被误关不会再把进程杀掉
  （11-30 的 0xC000013A 就是控制台被关）。
- 开局就落一条 `price_runs(status=running)`，结束 / 异常 / 中断都会更新成终态，
  进程被杀也至少能在库里看到"这一轮开始过、没跑完"。
- 任一步失败、抓取不完整（失败率 >20% 或连续 5 页失败）都写 alert.log（类别=价格）。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import traceback
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from infotwitter.config import load_config  # noqa: E402
from infotwitter.db import CST, Database, now_iso  # noqa: E402
from infotwitter.pricing.importers import _iso_week  # noqa: E402

SCRIPTS = ROOT / "scripts"

# 子步骤必须用带控制台的 python.exe：pythonw 下 sys.stdout 是 None，
# 子进程的 print 会直接抛 AttributeError。
PY = sys.executable
if Path(PY).name.lower() == "pythonw.exe":
    PY = str(Path(PY).with_name("python.exe"))


class _Tee:
    """同时写控制台与日志文件；任一不可用都不影响另一个。"""

    def __init__(self, *streams: object) -> None:
        self._streams = [s for s in streams if s is not None]

    def write(self, text: str) -> int:
        for stream in self._streams:
            try:
                stream.write(text)  # type: ignore[attr-defined]
            except (OSError, ValueError):
                continue
        return len(text)

    def flush(self) -> None:
        for stream in self._streams:
            try:
                stream.flush()  # type: ignore[attr-defined]
            except (OSError, ValueError):
                continue


def setup_log() -> tuple[Path, object]:
    """把 stdout/stderr 同时写到按次日志文件，返回 (路径, 文件句柄)。"""
    cfg = load_config()
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    path = cfg.log_dir / f"price-weekly-{datetime.now(CST):%Y%m%d-%H%M%S}.log"
    handle = path.open("a", encoding="utf-8", buffering=1)
    console = sys.stdout
    stream = _Tee(console, handle)
    sys.stdout = stream  # type: ignore[assignment]
    sys.stderr = stream  # type: ignore[assignment]
    return path, handle


def run(script: str, *args: str, log_fh: object = None) -> int:
    """跑一个子脚本，输出同时进日志文件。失败不抛异常，返回退出码由调用方决定。"""
    cmd = [PY, str(SCRIPTS / script), *args]
    print(f"\n$ {' '.join([Path(script).name, *args])}", flush=True)
    t0 = time.time()
    kwargs: dict[str, object] = {}
    if log_fh is not None:
        kwargs = {"stdout": log_fh, "stderr": subprocess.STDOUT}
    proc = subprocess.run(cmd, cwd=str(ROOT), **kwargs)  # noqa: PLW1510
    print(f"  → 退出码 {proc.returncode}，用时 {time.time() - t0:.0f}s", flush=True)
    return proc.returncode


def _snapshot(db: Database) -> dict[str, int]:
    return {
        "catalog": db.conn.execute("SELECT COUNT(*) FROM overseas_catalog").fetchone()[0],
        "products": db.conn.execute("SELECT COUNT(*) FROM products").fetchone()[0],
        "priced": db.conn.execute(
            "SELECT COUNT(DISTINCT product_id) FROM price_points WHERE channel='gw_uk'"
        ).fetchone()[0],
    }


def _cn_price_age_days(db: Database) -> int:
    """国内官店价距今天数（用于陈旧告警）。"""
    from datetime import date

    row = db.conn.execute(
        "SELECT MAX(observed_at) FROM price_points WHERE channel='cn_official'"
    ).fetchone()
    last = str(row[0] or "")[:10]
    if not last:
        return 10 ** 6
    try:
        return (date.today() - date.fromisoformat(last)).days
    except ValueError:
        return 10 ** 6


def run_update(db: Database, cfg: object, args: argparse.Namespace,
               step: object = run) -> dict[str, object]:
    """执行六步流水线，返回 stats（不写 price_runs，由 main 统一收口）。"""
    since = (datetime.now(CST) - timedelta(days=args.days)).replace(microsecond=0).isoformat()
    before = _snapshot(db)
    stats: dict[str, object] = {
        "started": now_iso(), "since": since, "before": before, "steps": {},
    }
    print(f"=== 每周新品更新（{since[:10]} 之后）===")
    print(f"起始：目录 {before['catalog']} 条 / 商品 {before['products']} 个 / "
          f"有海外价 {before['priced']} 个")

    # 1) 抓目录（整站分类页）。抓不到（站点宕机/限流）就停在这里，不要带着旧数据硬跑
    if not args.skip_crawl:
        crawl_args = ["--limit-pages", str(args.crawl_pages)] if args.crawl_pages else []
        rc = step("crawl_overseas_catalog.py", *crawl_args)
        stats["steps"]["crawl"] = rc
        if rc != 0:
            # 抓取失败（站点宕机/限流/失败率过高）就不要继续：只用旧数据跑一遍
            # 会假装"本周无新品"
            print("  ⚠ 抓取失败，本轮中止（避免用旧数据冒充新品）")
            stats["aborted"] = "crawl"
            return stats

    # 2) 给本周新增的目录行补货号
    stats["steps"]["codes"] = step(
        "fill_catalog_codes.py", "--limit", "400", "--since-days", str(args.days))
    # 3) 把有货号、主表没有的新品补进商品目录（涂料按用户要求排除）
    stats["steps"]["import"] = step("import_new_products.py", "--since-days", str(args.days))
    # 4) 翻译新商品
    stats["steps"]["translate"] = step(
        "translate_products.py", "--batch", "20", "--workers", "2")
    # 5) 匹配 + 写价格点
    stats["steps"]["match"] = step("match_catalog.py", "--write-points")
    # 6) 国内价目表（官网有 WAF 验证码抓不了，改成「放表即导入」）
    stats["steps"]["cn_import"] = step("import_gw_cn.py")

    after = _snapshot(db)
    stats["after"] = after
    stats["finished"] = now_iso()
    stats["delta"] = {k: after[k] - before[k] for k in after}

    # 国内价陈旧检查：没有新价目表时，这里必须让"半个月没更新"可见
    cn_age = _cn_price_age_days(db)
    stats["cn_price_age_days"] = cn_age
    max_age = int(cfg.get("pricing.cn_max_age_days", 14) or 14)
    if cn_age > max_age:
        stats["cn_stale"] = True
        print(f"  ⚠ 国内官店价已 {cn_age} 天未更新（阈值 {max_age} 天）")

    print("\n=== 本轮结果 ===")
    print(f"  目录   {before['catalog']:>6} → {after['catalog']:>6}（{stats['delta']['catalog']:+}）")
    print(f"  商品   {before['products']:>6} → {after['products']:>6}（{stats['delta']['products']:+}）")
    print(f"  有价   {before['priced']:>6} → {after['priced']:>6}（{stats['delta']['priced']:+}）")
    print("\n=== 各步退出码 ===")
    for name, code in stats["steps"].items():
        print(f"  {name:<10} {'OK' if code == 0 else f'失败({code})'}")
    return stats


def _write_alert(log_dir: Path, reason: str, category: str = "价格") -> None:
    """把周更失败写进与日更同一份 alert.log（格式：ISO 时间 \\t 日期 \\t [类别] 原因）。"""
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        today = datetime.now(CST).date().isoformat()
        with (log_dir / "alert.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{now_iso()}\t{today}\t[{category}] {reason}\n")
    except OSError as exc:  # noqa: BLE001
        print(f"⚠ 写告警日志失败：{exc}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-crawl", action="store_true")
    ap.add_argument("--days", type=int, default=7, help="把多少天内新出现的目录行当作新品")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--crawl-pages", type=int, default=0, help="只抓前 N 个分类页（0=全部）")
    args = ap.parse_args(argv)

    log_path, log_fh = setup_log()
    print(f"日志：{log_path}")

    cfg = load_config()
    db = Database(cfg.db_path)
    step = partial(run, log_fh=log_fh)

    if args.dry_run:
        since = (datetime.now(CST) - timedelta(days=args.days)).replace(microsecond=0).isoformat()
        new_rows = db.conn.execute(
            "SELECT COUNT(*) FROM overseas_catalog WHERE first_seen_at >= ?", (since,)
        ).fetchone()[0]
        missing = db.conn.execute(
            "SELECT COUNT(*) FROM overseas_catalog WHERE first_seen_at >= ?"
            " AND length(coalesce(product_code,''))=0 AND price>0", (since,)
        ).fetchone()[0]
        print(f"\n[dry-run] 本周新出现的目录行 {new_rows} 条，其中待补货号 {missing} 条")
        db.close()
        log_fh.close()
        return 0

    started = now_iso()
    run_id = None
    status = "crashed"
    stats: dict[str, object] = {}
    try:
        cur = db.conn.execute(
            "INSERT INTO price_runs (week, started_at, stats, status) VALUES (?,?,?,?)",
            (_iso_week(), started, json.dumps({"weekly": {"state": "running"}}), "running"),
        )
        db.conn.commit()
        run_id = cur.lastrowid

        stats = run_update(db, cfg, args, step)
        failed = {k: v for k, v in (stats.get("steps") or {}).items() if v != 0}
        if stats.get("aborted") or failed:
            status = "failed"
        else:
            status = "ok"
    except KeyboardInterrupt:
        # 控制台窗口被关 / Ctrl+C：尽量留痕（窗口被强关时可能来不及执行）
        status = "crashed"
        stats["error"] = "interrupted"
        print("\n⚠ 运行被中断")
    except Exception as exc:  # noqa: BLE001
        status = "crashed"
        stats["error"] = f"{type(exc).__name__}: {exc}"
        traceback.print_exc()
    finally:
        stats.setdefault("finished", now_iso())
        payload = json.dumps({"weekly": stats}, ensure_ascii=False)
        try:
            if run_id is not None:
                db.conn.execute(
                    "UPDATE price_runs SET status=?, finished_at=?, stats=? WHERE id=?",
                    (status, now_iso(), payload, run_id),
                )
            else:
                db.conn.execute(
                    "INSERT INTO price_runs (week, started_at, finished_at, stats, status)"
                    " VALUES (?,?,?,?,?)",
                    (_iso_week(), started, now_iso(), payload, status),
                )
            db.conn.commit()
        except Exception as exc:  # noqa: BLE001
            print(f"⚠ 写 price_runs 失败：{exc}")
        db.close()

        if status != "ok":
            failed_steps = {k: v for k, v in (stats.get("steps") or {}).items() if v != 0}
            before = stats.get("before") or {}
            after = stats.get("after") or {}
            detail = stats.get("aborted") or failed_steps or stats.get("error") or ""
            _write_alert(
                cfg.log_dir,
                f"每周价格更新未完成（{status}）：{detail}；"
                f"目录 {before.get('catalog', '?')}→{after.get('catalog', '?')}，"
                f"有价 {before.get('priced', '?')}→{after.get('priced', '?')}",
            )
        elif stats.get("cn_stale"):
            # 周更本身成功，但国内价没更新——这条必须单独可见，
            # 否则"国内价半个月不动"永远不会有人发现。
            _write_alert(
                cfg.log_dir,
                f"国内官店价已 {stats.get('cn_price_age_days')} 天未更新："
                f"把新的 GW 价目表（xlsx）放进 data/incoming/，下次周更会自动导入",
            )
        log_fh.close()

    return 0 if status == "ok" else (2 if status == "failed" else 3)


if __name__ == "__main__":
    raise SystemExit(main())
