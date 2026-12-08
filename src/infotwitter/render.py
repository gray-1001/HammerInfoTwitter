"""排版：微信推送文本（受 2048 字节限制）与 HTML 日报页。"""
from __future__ import annotations

import html as html_mod
import json
import logging
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .db import CST
from .tokens import feedback_token

log = logging.getLogger(__name__)

TEMPLATE_DIR = Path(__file__).parent / "templates"
CIRCLED = "①②③④⑤⑥⑦⑧⑨"

# 推送里只允许 http/https，避免 javascript: 之类的链接进入 href
ALLOWED_URL_SCHEMES = ("http://", "https://")

EVENT_LABELS = {
    "edition": "新版本",
    "rules": "规则",
    "mini": "模型新品",
    "novel": "出版",
    "film": "影视",
    "game": "电子游戏",
    "business": "公司动态",
    "event": "赛事活动",
    "rumor": "传闻",
    "other": "综合",
}


def event_label(event_type: str | None) -> str:
    return EVENT_LABELS.get(str(event_type or "").lower(), "综合")


def safe_url(url: str | None) -> str:
    """只放行 http/https，其余返回空串（不渲染链接）。"""
    text = (url or "").strip()
    return text if text.lower().startswith(ALLOWED_URL_SCHEMES) else ""

_env = Environment(
    loader=FileSystemLoader(str(TEMPLATE_DIR)),
    autoescape=select_autoescape(["html", "j2"]),
    trim_blocks=True,
    lstrip_blocks=True,
)
# 模板里所有 href 都过这个过滤器：报告页在局域网上，一个被篡改的源就能塞
# javascript: 链接进来，读者点一下就执行（P2-3）
_env.filters["safe_url"] = safe_url


def _clip(text: str, limit: int) -> str:
    text = (text or "").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


GRADE_COLORS = {"A": "#1a7f4b", "B": "#2f6fb5", "C": "#b5761a", "D": "#888"}

# 按事件类型换一句提示的 emoji，避免整篇都是同一个灯泡
EVENT_EMOJI = {
    "edition": "🆕", "rules": "📜", "mini": "🧱", "novel": "📚", "game": "🎮",
    "event": "🏆", "business": "💰", "film": "🎬", "rumor": "⚠️", "other": "💡",
}


def _grade(score: Any) -> str:
    """把 0-100 分换成 A/B/C/D 推荐等级（对外不再暴露分数）。"""
    try:
        value = float(score)
    except (TypeError, ValueError):
        return "D"
    if value >= 65:
        return "A"
    if value >= 55:
        return "B"
    if value >= 47:
        return "C"
    return "D"


def _grade_of(item: dict[str, Any]) -> str:
    """优先用选槽阶段算好的当日相对评级，没有就按分数兜底。"""
    grade = str(item.get("_grade") or "").upper()
    if grade in ("A", "B", "C", "D"):
        return grade
    return _grade(item.get("_decayed") or item.get("importance_total") or 0)


def _emoji(item: dict[str, Any]) -> str:
    """按事件类型选提示 emoji；传闻单独用警示符号。"""
    if item.get("_slot_reason") == "rumor":
        return "⚠️"
    return EVENT_EMOJI.get(str(item.get("event_type") or "other"), "💡")


def _publish_note(item: dict[str, Any], date: str = "") -> str:
    """所有条目都标注发布时间（跨年时带年份）。"""
    pub = str(item.get("published_at") or item.get("first_seen_at") or "")[:10]
    if len(pub) != 10:
        return ""
    if date and len(str(date)) >= 4 and pub[:4] != str(date)[:4]:
        return f" · 发布于 {pub}"
    return f" · 发布于 {pub[5:]}"


def _shown_score(item: dict[str, Any]) -> float:
    '''展示分：二级补位（本周稍早）用衰减后的分数，与排序口径保持一致。'''
    decayed = item.get("_decayed")
    return float(decayed if decayed is not None else (item.get("importance_total") or 0))


SLOT_REASON_LABEL = {
    "mini_old": "往期模型",
    "rumor": "未证实",
    "backlog": "历史推荐",
    "aged": "本周稍早",   # 48h 之外、一周之内，48h 内容不足时补位
}

MODE_LABELS = {
    "normal": "正常",
    "aged_fill": "本周补位",
    "aged_only": "全为本周稍早",
    "secondary_fill": "次级补位",
    "rumor_fill": "传闻补位",
    "cn_fill": "中文补位",
    "backlog_fill": "历史补位",
    "backlog_only": "全为历史",
    "sparse": "内容偏少",
    "empty": "无内容",
}


MODEL_DIM_LABELS = {
    "authority": "来源权威",
    "magnitude": "事件量级",
    "buzz": "传播热度",
    "actionability": "可行动性",
    "freshness": "时效",
    "interest": "个人相关",
}

CN_DIM_LABELS = {
    "affinity": "中文社区影响面",
    "obtainability": "可获得性",
    "source_trust": "来源可信",
    "scarcity": "稀缺性",
    "freshness": "时效",
}


def _age_note(item: dict[str, Any], date: str) -> str:
    """文章发布日期比日报日期早 2 天以上时，标出来让读者自己判断新旧。

    选槽按「首次出现」分层（设计 §20），所以一篇 6 天前发布、今天才被发现
    的文章确实会进「今日」日报。不标日期会让读者以为是今天的新闻。
    """
    pub = str(item.get("published_at") or "")[:10]
    if len(pub) != 10 or len(str(date or "")) < 10:
        return ""
    try:
        days = (datetime.strptime(str(date)[:10], "%Y-%m-%d")
                - datetime.strptime(pub, "%Y-%m-%d")).days
    except ValueError:
        return ""
    if days < 2:
        return ""
    return f" · 发布于 {pub[5:]}"


def _item_block(index: int, item: dict[str, Any], level: int, summary_limit: int = 60,
                date: str = "") -> str:
    """level 0=完整 1=去 why 2=去摘要 3=仅标题

    summary_limit 按通道的字节预算决定，不再一律砍到 60 字（设计 §2.1 允许 ≤120 字）。
    """
    mark = CIRCLED[index] if index < len(CIRCLED) else f"{index + 1}."
    title = _clip(item.get("title_zh") or item.get("canonical_title") or "", 34)
    lines = [f"{mark} {title}"]
    if level <= 0 and item.get("why_matters"):
        lines.append(f"   {_emoji(item)} {_clip(item['why_matters'], 40)}")
    if level <= 1 and item.get("summary"):
        lines.append(f"   {_clip(_dedupe_date_range(item['summary']), summary_limit)}")
    tag = f"   {_grade_of(item)} · {event_label(item.get('event_type'))}"
    # 只在需要提醒读者时标注；cn_fill 等内部补位原因不暴露给用户
    label = SLOT_REASON_LABEL.get(item.get("_slot_reason") or "")
    if label and level <= 2:
        tag += f" · {label}"
    if level <= 2:
        tag += _publish_note(item, date)
        lines.append(tag)
    return "\n".join(lines)


def build_push_text(
    slots: dict[str, Any],
    date: str,
    report_url: str,
    max_bytes: int = 2048,
    allow_split: bool = False,
) -> str:
    """构造推送文本，超限时逐级降级。

    allow_split=True 时保留完整文本，交给会分段发送的通道处理。
    """
    header = f"【战锤日报 {date[5:]}】"
    general = slots.get("general") or []
    product = slots.get("product") or []
    cn = slots.get("cn")
    # 2048 字节（企微）只能容纳约 60 字摘要；PushPlus 的 2 万字额度没必要砍到 60
    summary_limit = 120 if max_bytes >= 8000 else 60

    def compose(level: int) -> str:
        parts = [header]
        if not general:
            parts.append("今日无高价值信息。")
        for i, item in enumerate(general):
            parts.append(_item_block(i, item, level, summary_limit, date))
        if 0 < len(general) < 4 and level <= 1:
            parts.append(f"（今日仅 {len(general)} 条达标，其余为低价值信息）")

        parts.append("")

        if cn:
            parts.append("")
            cn_title = _clip(cn.get("title_zh") or cn.get("canonical_title") or "", 30)
            cn_level = _cn_level(cn.get("cn_score"))
            head = f"⑤ 【中文社区】{cn_title}"
            if cn_level:
                head += f" · 社区推荐：{cn_level}"
            parts.append(head)
            pub = _publish_note(cn, date).strip(" ·")
            if pub:
                parts.append(f"   {pub}")
            if level <= 1 and cn.get("why_matters"):
                parts.append(f"   {_emoji(cn)} {_clip(cn['why_matters'], 40)}")

        parts.append("")
        if report_url:
            parts.append(f"完整版 → {report_url}")
        return "\n".join(parts)

    text = compose(0)
    for level in (1, 2, 3):
        if len(text.encode("utf-8")) <= max_bytes:
            break
        text = compose(level)

    if len(text.encode("utf-8")) > max_bytes:
        if allow_split:
            # 通道会自己分段，别在这里截断
            return text
        # 最后手段：硬截断，但必须保住「完整版」链接——设计 §10.1 的兜底
        footer = f"\n…（已截断）\n完整版 → {report_url}"
        budget = max_bytes - len(footer.encode("utf-8"))
        if budget < 40:
            # 上限小到连链接都放不下：退回纯截断，不能超限
            encoded = text.encode("utf-8")[: max(0, max_bytes - 20)]
            return encoded.decode("utf-8", "ignore") + "\n…（已截断）"
        encoded = text.encode("utf-8")[:budget]
        text = encoded.decode("utf-8", "ignore") + footer
    return text


def build_push_html(
    slots: dict[str, Any],
    date: str,
    report_url: str,
    max_bytes: int = 20000,
) -> str:
    """给 PushPlus 的 HTML 版推送。

    微信公众号对 CSS 支持有限，这里只用最保守的标签：
    <b> / <span style> / <br> / <hr> / <a>，避免 flex、grid、伪类。

    设计 §10.1 要求的「为什么重要」与 §8.4 要求的「未证实/历史推荐」徽章
    在 HTML 版必须与文本版一致，否则用户实际收到的版本会丢失这些信息。
    """
    general = slots.get("general") or []
    product = slots.get("product") or []
    product_rows = slots.get("product_rows") or []
    cn = slots.get("cn")
    summary_limit = 400

    def esc(text: str) -> str:
        # quote=True 才能防住 href="..." 的属性注入
        return html_mod.escape(text or "", quote=True)

    def link(url: str, label: str, size: int = 12) -> str:
        safe = safe_url(url)
        if not safe:
            return ""
        return (
            f'<div style="margin-top:4px"><a href="{esc(safe)}" '
            f'style="color:#2f6fb5;font-size:{size}px">{label}</a></div>'
        )

    # 强制白底：微信暗色模式会把透明背景套成深色，深色文字就看不见了
    parts: list[str] = ['<div style="background-color:#ffffff;color:#222222;padding:4px 2px;">']
    parts.append(
        f'<div style="font-size:15px;line-height:1.7;color:#222">'
        f'<b style="font-size:17px">战锤日报 · {date[5:]}</b>'
        f'<span style="color:#999;font-size:12px">　{MODE_LABELS.get(slots.get("mode", ""), "")}</span>'
        f"</div>"
    )

    for i, item in enumerate(general):
        mark = CIRCLED[i] if i < len(CIRCLED) else f"{i + 1}."
        title = esc(_clip(item.get("title_zh") or item.get("canonical_title") or "", 40))
        grade = _grade_of(item)
        grade_color = GRADE_COLORS.get(grade, "#888")
        summary = esc(_clip(item.get("summary") or "", summary_limit))
        why = esc(_clip(item.get("why_matters") or "", 60))
        url = item.get("primary_url") or ""
        reason = SLOT_REASON_LABEL.get(item.get("_slot_reason") or "")

        block = [
            '<div style="margin:14px 0 0">',
            f'<b style="font-size:15px;color:#111">{mark} {title}</b><br>',
            f'<span style="color:{grade_color};font-size:12px;font-weight:bold">{grade}</span>'
            f'<span style="color:#999;font-size:12px"> · {esc(event_label(item.get("event_type")))}'
            f'{esc(_publish_note(item, date))}</span>',
        ]
        if reason:
            block.append(
                f'<span style="color:#b5761a;font-size:12px;font-weight:bold"> · {esc(reason)}</span>'
            )
        if why:
            block.append(
                f'<div style="color:#555;font-size:13px;margin-top:4px">{_emoji(item)} {why}</div>'
            )
        if summary:
            block.append(f'<div style="color:#333;font-size:14px;margin-top:4px">{summary}</div>')
        block.append(link(url, "原文链接 →"))
        block.append("</div>")
        parts.append("".join(block))

    # 槽 6
    if cn:
        parts.append('<hr style="border:none;border-top:1px solid #e5e5e5;margin:14px 0 10px">')
        parts.append(
            f'<b style="font-size:14px">⑤ 【中文社区】</b>'
            f'<b style="font-size:14px;color:#111">{esc(_clip(cn.get("title_zh") or cn.get("canonical_title") or "", 34))}</b><br>'
            f'<span style="color:#999;font-size:12px">社区推荐：{_cn_level(cn.get("cn_score")) or "—"}'
            f'{esc(_publish_note(cn, date))}</span>'
        )
        if cn.get("why_matters"):
            parts.append(
                f'<div style="color:#555;font-size:13px;margin-top:3px">'
                f'{_emoji(cn)} {esc(_clip(cn["why_matters"], 60))}</div>'
            )
        if cn.get("summary"):
            parts.append(
                f'<div style="color:#333;font-size:13px;margin-top:3px">'
                f'{esc(_clip(cn["summary"], 300))}</div>'
            )
        parts.append(link(cn.get("primary_url") or "", "原文链接 →", 12))

    parts.append('<hr style="border:none;border-top:1px solid #e5e5e5;margin:16px 0 8px">')
    parts.append(link(report_url, "查看完整版（含评分明细）→", 12))
    parts.append("</div>")

    html = "".join(parts)
    data = html.encode("utf-8")
    if len(data) > max_bytes:
        # 按块（</div>）边界回退，避免切在标签或中文中间造成残标签
        cut = data[: max(0, max_bytes - 80)]
        idx = cut.rfind(b"</div>")
        if idx > 0:
            html = cut[: idx + len(b"</div>")].decode("utf-8", "ignore")
        else:
            html = cut.decode("utf-8", "ignore")
        html += (
            '<div style="color:#999;font-size:12px;margin-top:8px">…（内容超长已截断）</div>'
        )
    return html


def build_push_title(slots: dict[str, Any], date: str) -> str:
    """推送消息的标题（纯文本）。

    必须由排版层显式给出：HTML 版正文没有换行，Notifier 从"首行"取标题
    只会拿到一段标签源码（核查报告 BUG-02）。
    """
    base = f"【战锤日报 {date[5:]}】"
    tags: list[str] = []
    mode = MODE_LABELS.get(slots.get("mode", ""), "")
    if mode and mode != "正常":
        tags.append(mode)
    count = len(slots.get("general") or [])
    if 0 < count < 4:
        tags.append(f"仅{count}条")
    return base + (" " + " · ".join(tags) if tags else "")


def build_push_message(
    slots: dict[str, Any],
    date: str,
    report_url: str,
    content_type: str = "text",
    max_bytes: int = 2048,
    allow_split: bool = False,
) -> str:
    """按通道能力选择纯文本或 HTML 排版。

    allow_split=True 表示通道自己会分段发送（企业微信），此时不做硬截断，
    否则 Notifier 里的分段逻辑永远不会被触发（核查报告 BUG-29）。
    """
    if content_type == "html":
        return build_push_html(slots, date, report_url, max_bytes)
    return build_push_text(slots, date, report_url, max_bytes, allow_split=allow_split)


def _cn_level(score: Any) -> str:
    """中文社区槽只显示等级，不暴露 0-100 分数（与通用槽口径不同，比数字会误导）。"""
    try:
        value = float(score)
    except (TypeError, ValueError):
        return ""
    if value >= 75:
        return "强推"
    if value >= 62:
        return "推荐"
    return "值得一看"


def _dedupe_date_range(text: str) -> str:
    """去掉「12月3日（标准版）至 12月3日」这类重复日期。

    LLM 生成摘要时偶尔会写出首尾同一天的区间（12-01 推送里就有一条）。
    只在两端日期完全相同的时候折叠，真实的「11月30日至12月3日」不动。
    """
    if not text:
        return text

    def _repl(m: re.Match) -> str:
        start, middle, end = m.group(1), m.group(2), m.group(3)
        return (start + middle).rstrip() if start == end else m.group(0)

    return re.sub(
        r"(\d{1,2}月\d{1,2}日)([^。；，]{0,12}?)(?:至|到)\s*(\d{1,2}月\d{1,2}日)",
        _repl, text,
    )


def build_report(
    slots: dict[str, Any],
    date: str,
    out_dir: Path,
    run_stats: dict[str, Any],
    llm_stats: dict[str, Any],
    failed_sources: list[str],
    source_names: dict[str, str] | None = None,
    effective_threshold: float = 60.0,
    llm_enabled: bool = True,
    write_latest: bool = True,
    weights: dict[str, float] | None = None,
    cn_weights: dict[str, float] | None = None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    tpl = _env.get_template("report.html.j2")
    names = source_names or {}
    # 防御：这个参数是「失败源 id 列表」。曾经上游把它覆盖成整数，
    # 结果整轮在推送前崩掉（11-21 12:00）。渲染不该因为一个展示字段炸掉整条推送。
    if not isinstance(failed_sources, (list, tuple, set)):
        log.warning("failed_sources 类型异常（%s），按空处理",
                    type(failed_sources).__name__)
        failed_sources = []

    def enrich(item: dict[str, Any]) -> dict[str, Any]:
        item = dict(item)
        raw = item.get("score_breakdown")
        if isinstance(raw, str):
            try:
                item["breakdown"] = json.loads(raw)
            except json.JSONDecodeError:
                item["breakdown"] = {}
        elif isinstance(raw, dict):
            item["breakdown"] = raw
        else:
            item["breakdown"] = {}

        # 展示分：二级补位用的是衰减后的分数，报告页必须和推送显示同一个数（N-03）
        item["shown_score"] = _shown_score(item)
        item["grade"] = _grade_of(item)
        item["event_label"] = event_label(item.get("event_type"))
        item["publish_note"] = _publish_note(item, date)
        item["why_emoji"] = _emoji(item)
        if item.get("cn_score") is not None:
            item["cn_level"] = _cn_level(item.get("cn_score"))
        item["decay_factor"] = (
            round(item["shown_score"] / item["importance_total"], 3)
            if item.get("importance_total") else 1.0
        )

        if item.get("summary"):
            item["summary"] = _dedupe_date_range(item["summary"])

        # 空摘要不能留白：读者至少要知道"这条没有摘要、去看原文"（P0-2）。
        # 选槽已经会挡掉空摘要候选，这里兜底历史数据与补位池。
        if not (item.get("summary") or "").strip() and not (item.get("why_matters") or "").strip():
            item["summary"] = "（本条暂无摘要，点击原文查看）"

        ids = item.get("source_ids") or []
        if isinstance(ids, str):
            try:
                ids = json.loads(ids)
            except json.JSONDecodeError:
                ids = [ids]
        item["source_labels"] = [names.get(s, s) for s in ids]

        # 中文社区卡的明细也是 JSON 字符串，模板要按 dict 用
        raw_cn = item.get("cn_breakdown")
        if isinstance(raw_cn, str):
            try:
                item["cn_breakdown"] = json.loads(raw_cn)
            except json.JSONDecodeError:
                item["cn_breakdown"] = {}
        elif not isinstance(raw_cn, dict):
            item["cn_breakdown"] = {}

        # 规则模式下 quote 就是标题，重复显示没有意义
        quote = (item.get("quote_en") or "").strip()
        title = (item.get("canonical_title") or "").strip()
        if quote and quote[:60] == title[:60]:
            item["quote_en"] = ""
        return item

    html = tpl.render(
        date=date,
        mode=slots.get("mode", "normal"),
        mode_label=MODE_LABELS.get(slots.get("mode", "normal"), slots.get("mode", "")),
        threshold=round(effective_threshold, 0),
        rules_mode=not llm_enabled,
        general=[enrich(x) for x in slots.get("general") or []],
        cn=enrich(slots["cn"]) if slots.get("cn") else None,
        stats=slots.get("stats", {}),
        run_stats=run_stats,
        llm_stats=llm_stats,
        failed_sources=[names.get(f, f) for f in failed_sources],
        generated_at=datetime.now(CST).strftime("%Y-%m-%d %H:%M"),
        event_labels=EVENT_LABELS,
        slot_reason_labels=SLOT_REASON_LABEL,
        dim_labels=MODEL_DIM_LABELS,
        cn_dim_labels=CN_DIM_LABELS,
        cn_weights=cn_weights or {},
        weights=weights or {},
        feedback_token=feedback_token(date),
    )
    path = out_dir / f"{date}.html"
    path.write_text(html, encoding="utf-8")

    if write_latest:
        latest = out_dir / "latest.html"
        latest.write_text(html, encoding="utf-8")
    return path


