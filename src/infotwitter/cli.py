"""命令行入口。"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .adapters import collect
from .config import load_config
from .db import Database, now_iso
from .runner import run_daily

logger = logging.getLogger("infotwitter")


def setup_logging(log_dir: Path, level: str = "INFO", keep_days: int = 30) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    for handler in list(root.handlers):
        handler.close()
        root.removeHandler(handler)

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    root.addHandler(console)

    today = __import__("datetime").date.today()
    file_handler = logging.FileHandler(
        log_dir / f"run-{today.isoformat()}.log", encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    _prune_old_logs(log_dir, keep_days)

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def _prune_old_logs(log_dir: Path, keep_days: int) -> None:
    """日志保留 N 天（设计 §12），否则长跑后 logs/ 无界增长。"""
    import datetime as _dt

    cutoff = _dt.date.today() - _dt.timedelta(days=max(1, keep_days))
    for path in log_dir.glob("run-*.log"):
        token = path.stem.replace("run-", "")
        try:
            if _dt.date.fromisoformat(token) < cutoff:
                path.unlink(missing_ok=True)
        except ValueError:
            continue


def cmd_collect(args: argparse.Namespace, cfg) -> int:
    db = Database(cfg.db_path)
    db.upsert_sources(cfg.sources)
    docs, failed = collect(cfg, db)
    inserted = db.insert_raw_docs(docs)
    print(f"采集 {len(docs)} 条，新增 {inserted} 条，失败源 {len(failed)} 个")
    if failed:
        print("失败：", ", ".join(failed))
    db.close()
    return 0


def cmd_run(args: argparse.Namespace, cfg) -> int:
    stats = run_daily(
        cfg,
        dry_run=bool(args.dry_run),
        skip_push=bool(args.no_push),
        force=bool(args.force),
        reanalyze=bool(args.reanalyze),
        skip_collect=bool(args.no_collect),
    )
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    if stats.get("status") == "locked":
        # 锁冲突不是"正常结束"：返回非 0，让任务计划程序的重试与告警能看见（P1-6）
        return 4
    push = stats.get("push")
    if isinstance(push, dict) and push.get("ok") is False:
        # 失败必须体现在退出码上，否则任务计划程序永远显示成功（核查报告 BUG-15）
        return 3
    return 0


def cmd_status(args: argparse.Namespace, cfg) -> int:
    db = Database(cfg.db_path)
    today = __import__("datetime").datetime.now().date().isoformat()
    rows = db.pushes_on(today)
    print(f"数据库：{cfg.db_path}")
    print(f"今日推送记录：{len(rows)} 条")
    for r in rows:
        # delivery_ok: 1=已送达 0=失败 2=在途（进程在发送与记账之间被杀）
        state = {1: "OK", 0: "FAIL", 2: "在途"}.get(r["delivery_ok"], str(r["delivery_ok"]))
        print(f"  槽{r['slot']}  {r['title']}  {r['importance']}  {state}")
    n_story = db.conn.execute(
        "SELECT status, COUNT(*) c FROM stories GROUP BY status"
    ).fetchall()
    print("\n事件状态：")
    for r in n_story:
        print(f"  {r['status']:<10} {r['c']}")
    n_raw = db.conn.execute("SELECT COUNT(*) c FROM raw_docs").fetchone()["c"]
    n_ana = db.conn.execute("SELECT COUNT(*) c FROM raw_docs WHERE analyzed_at IS NOT NULL").fetchone()["c"]
    print(f"\n原始文档：{n_raw} 条，已分析 {n_ana} 条")
    db.close()
    return 0


def cmd_doctor(args: argparse.Namespace, cfg) -> int:
    from .doctor import FAIL, run_checks, render

    checks = run_checks(cfg, probe_push=bool(getattr(args, "probe_push", False)))
    print(render(checks))
    # 所有检查项都要参与判定：只取前 5 项会让 DB / 源健康 / 定时任务的 FAIL 静默通过
    return 0 if not any(c.status == FAIL for c in checks) else 1


def cmd_sources(args: argparse.Namespace, cfg) -> int:
    """按源查看最近 N 天的产出：条数、失败次数、平均正文长度。"""
    from .db import Database

    db = Database(cfg.db_path)
    try:
        rows = db.source_stats_summary(int(args.days))
        if not rows:
            print(f"最近 {args.days} 天没有源统计（跑一次 collect 或 run 就会写入）")
            return 0
        print(f"最近 {args.days} 天按源产出（按条数排序）")
        print(f"{'源':<22}{'条数':>6}{'失败':>6}{'均正文':>8}{'活跃天':>7}")
        print("-" * 52)
        for r in rows:
            print(
                f"{r['source_id']:<22}{r['docs'] or 0:>6}{r['fails'] or 0:>6}"
                f"{r['avg_body'] or 0:>8}{r['days'] or 0:>7}"
            )
        total = sum(r["docs"] or 0 for r in rows)
        print("-" * 52)
        print(f"合计 {total} 条，来自 {len(rows)} 个源")
    finally:
        db.close()
    return 0


def cmd_login(args: argparse.Namespace, cfg) -> int:
    """登录需要账号态的站点（目前：nga）。"""
    site = (args.site or "").strip().lower()
    if site == "nga":
        from .adapters.nga import login as nga_login
        ok = nga_login(wait_seconds=int(args.wait), proxy=cfg.proxy, user_agent=cfg.user_agent)
        return 0 if ok else 1
    print(f"未支持的站点：{site}（可选：nga）")
    return 2


def cmd_history(args: argparse.Namespace, cfg) -> int:
    from .db import Database
    from .history import export_csv, fetch_history, render_text

    db = Database(cfg.db_path)
    try:
        rows = fetch_history(db.conn, days=int(args.days))
    finally:
        db.close()

    print(render_text(rows, int(args.days)))
    if args.csv:
        out = Path(args.csv)
        n = export_csv(rows, out)
        print(f"\n已导出 {n} 条到 {out}")
    return 0


def cmd_replay(args: argparse.Namespace, cfg) -> int:
    from .db import Database
    from .replay import parse_weights, run_replay

    base = {k: float(v) for k, v in (cfg.get("scoring.weights", {}) or {}).items()}
    try:
        new = parse_weights(args.weights, base)
    except ValueError as exc:
        print(f"参数错误：{exc}")
        return 2

    db = Database(cfg.db_path)
    try:
        print(run_replay(db.conn, base, new, top=int(args.top)))
        if args.weights:
            total_old = sum(base.values())
            total_new = sum(new.values())
            if abs(total_new - total_old) > 0.01:
                print(
                    f"\n注意：新权重合计 {total_new:g}，原合计 {total_old:g}；"
                    "总分不再是 0-100 量纲，阈值需按比例调整"
                )
    finally:
        db.close()
    return 0


def cmd_serve(args: argparse.Namespace, cfg) -> int:
    from .server import serve

    port = int(args.port or cfg.get("app.report_port", 8080))
    host = str(args.host or cfg.get("app.report_host", "0.0.0.0"))
    cfg.report_dir.mkdir(parents=True, exist_ok=True)
    try:
        serve(cfg.db_path, cfg.report_dir, port, host=host)
    except OSError as exc:
        print(f"启动失败：{exc}")
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="infotwitter", description="战锤信息日报")
    parser.add_argument("--config", type=str, default=None, help="config.yaml 路径")
    parser.add_argument("--sources", type=str, default=None, help="sources.yaml 路径")
    parser.add_argument("--log-level", type=str, default="INFO")
    parser.add_argument(
        "--llm",
        type=str,
        default=None,
        choices=["deepseek", "ollama", "none", "mock"],
        help="临时覆盖 llm.provider（mock 用于离线验证链路）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_collect = sub.add_parser("collect", help="只跑采集")
    p_collect.set_defaults(func=cmd_collect)

    p_run = sub.add_parser("run", help="跑完整流水线")
    p_run.add_argument("--dry-run", action="store_true", help="只打印不发送")
    p_run.add_argument("--no-push", action="store_true", help="不推送")
    p_run.add_argument("--force", action="store_true", help="忽略当日已推送记录")
    p_run.add_argument("--reanalyze", action="store_true", help="清空历史抽取结果后重跑")
    p_run.add_argument("--no-collect", action="store_true", help="跳过采集，只用库内数据")
    p_run.set_defaults(func=cmd_run)

    p_status = sub.add_parser("status", help="查看台账与状态")
    p_status.set_defaults(func=cmd_status)

    p_doctor = sub.add_parser("doctor", help="环境自检：配置/代理/密钥/数据库/定时任务")
    p_doctor.add_argument(
        "--probe-push", action="store_true",
        help="真发一条测试推送验证 token/通道有效（会在微信里收到一条消息）",
    )
    p_doctor.set_defaults(func=cmd_doctor)

    p_sources = sub.add_parser("sources", help="按源查看产出统计")
    p_sources.add_argument("--days", type=int, default=7)
    p_sources.set_defaults(func=cmd_sources)

    p_login = sub.add_parser("login", help="登录需要账号态的站点（nga）")
    p_login.add_argument("site", type=str, help="站点标识，如 nga")
    p_login.add_argument("--wait", type=int, default=300, help="等待登录秒数")
    p_login.set_defaults(func=cmd_login)

    p_history = sub.add_parser("history", help="历史推送汇总表")
    p_history.add_argument("--days", type=int, default=14)
    p_history.add_argument("--csv", type=str, default=None, help="导出 CSV 路径")
    p_history.set_defaults(func=cmd_history)

    p_replay = sub.add_parser("replay", help="用已有分项重算排名，零成本调权重")
    p_replay.add_argument("--weights", type=str, default=None,
                          help="覆盖权重，如 buzz=8,magnitude=32")
    p_replay.add_argument("--top", type=int, default=10)
    p_replay.set_defaults(func=cmd_replay)

    p_serve = sub.add_parser("serve", help="启动日报静态服务")
    p_serve.add_argument("--port", type=int, default=None)
    p_serve.add_argument(
        "--host", type=str, default=None,
        help="监听地址，默认 0.0.0.0（手机可访问）；只给本机用可写 127.0.0.1",
    )
    p_serve.set_defaults(func=cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    # pythonw 下 sys.stdout/stderr 是 None：任务计划程序用它跑是为了不弹控制台
    # 窗口（11-30 周更就是被 Ctrl+C 杀掉的）。这里兜底到 devnull，
    # 否则 cmd_run 末尾的 print(json) 会直接抛 AttributeError。
    if sys.stdout is None:
        sys.stdout = open("nul", "w", encoding="utf-8")  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = sys.stdout

    parser = build_parser()
    args = parser.parse_args(argv)

    cfg = load_config(
        Path(args.config) if args.config else None,
        Path(args.sources) if args.sources else None,
    )
    if args.llm:
        cfg.as_dict().setdefault("llm", {})["provider"] = args.llm
    setup_logging(cfg.log_dir, args.log_level)
    logger.debug("代理：%s", cfg.proxy)
    return int(args.func(args, cfg) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
