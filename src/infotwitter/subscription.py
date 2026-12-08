# -*- coding: utf-8 -*-
"""PushPlus 群组订阅管理：同步成员、登记到期、续费、到期自动移出。

为什么需要它：PushPlus 群组不进人不会自动退，到期不清就会一直白拿。
普通发送接口管不了成员，必须走开放接口（secretKey + 安全 IP + AccessKey）。

本地用 `data/subscribers.json` 记订阅状态，key 是微信 openId：
  active        已登记、未到期
  unregistered  在群里但没登记到期日（可能是没付款/朋友）
  expired       已到期并被移出 + 拉黑
  left          自己退群了
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

BASE = "https://www.pushplus.plus"
TOPIC_TYPE_MINE = 0
REMARK_MAX = 20


class OpenApiError(RuntimeError):
    """开放接口返回非 200。"""


@dataclass
class Store:
    """本地订阅表（JSON 文件）。"""

    path: Path
    members: dict[str, dict[str, Any]] = field(default_factory=dict)
    updated_at: str = ""

    @classmethod
    def load(cls, path: Path) -> "Store":
        if not path.exists():
            return cls(path=path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return cls(path=path)
        return cls(path=path, members=data.get("members") or {},
                   updated_at=str(data.get("updated_at") or ""))

    def save(self) -> None:
        self.updated_at = datetime.now().isoformat(timespec="seconds")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"updated_at": self.updated_at, "members": self.members},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


class PushPlusOpenApi:
    """开放接口的最小封装（只做订阅管理用到的几个）。"""

    def __init__(self, token: str, secret: str, *, client: Any = None,
                 timeout: float = 20.0):
        self.token = token.strip()
        self.secret = (secret or "").strip()
        self._client = client
        self._timeout = timeout
        self._access: str | None = None

    # ---------- 底层 ----------
    def _http(self):
        if self._client is None:
            import httpx

            self._client = httpx.Client(timeout=self._timeout)
        return self._client

    def _post(self, path: str, payload: dict | None = None, params: dict | None = None,
              authed: bool = True) -> Any:
        headers = {}
        if authed:
            headers["access-key"] = self.access_key()
        resp = self._http().post(BASE + path, json=payload or {}, params=params,
                                 headers=headers)
        data = resp.json() if resp.content else {}
        if data.get("code") != 200:
            raise OpenApiError(
                f"{path} → code={data.get('code')} msg={data.get('msg')} "
                f"data={data.get('data')}"
            )
        return data.get("data")

    def _get(self, path: str, params: dict | None = None) -> Any:
        resp = self._http().get(BASE + path, params=params,
                                headers={"access-key": self.access_key()})
        data = resp.json() if resp.content else {}
        if data.get("code") != 200:
            raise OpenApiError(
                f"{path} → code={data.get('code')} msg={data.get('msg')} "
                f"data={data.get('data')}"
            )
        return data.get("data")

    # ---------- 鉴权 ----------
    def access_key(self) -> str:
        if self._access:
            return self._access
        if not self.token or not self.secret:
            raise OpenApiError("缺少 PushPlus token 或 secretKey")
        data = self._post("/api/common/openApi/getAccessKey",
                          {"token": self.token, "secretKey": self.secret},
                          authed=False)
        self._access = (data or {}).get("accessKey")
        if not self._access:
            raise OpenApiError("getAccessKey 未返回 accessKey")
        return self._access

    # ---------- 群组 ----------
    def find_topic(self, code: str) -> dict[str, Any]:
        data = self._post("/api/open/topic/list",
                          {"current": 1, "pageSize": 50,
                           "params": {"topicType": TOPIC_TYPE_MINE}})
        for item in (data or {}).get("list") or []:
            if str(item.get("topicCode")) == str(code):
                return item
        raise OpenApiError(f"找不到群组编码 {code}")

    def members(self, topic_id: int | str, page_size: int = 50) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        page = 1
        while True:
            data = self._post("/api/open/topicUser/subscriberList", {
                "current": page, "pageSize": page_size,
                "params": {"topicId": int(topic_id)},
            })
            chunk = (data or {}).get("list") or []
            out.extend(chunk)
            pages = int((data or {}).get("pages") or 1)
            if page >= pages or not chunk:
                break
            page += 1
        return out

    def delete_member(self, relation_id: int | str) -> None:
        self._post("/api/open/topicUser/deleteTopicUser",
                   params={"topicRelationId": int(relation_id)})

    def blacklist_member(self, relation_id: int | str) -> None:
        self._post("/api/open/topicUser/addBlacklist",
                   params={"topicRelationId": int(relation_id)})

    def blacklist(self, topic_id: int | str) -> list[dict[str, Any]]:
        data = self._post("/api/open/topicUser/blacklistList", {
            "current": 1, "pageSize": 50, "params": {"topicId": int(topic_id)},
        })
        return (data or {}).get("list") or []

    def remove_blacklist(self, blacklist_id: int | str) -> None:
        self._post("/api/open/topicUser/removeBlacklist",
                   params={"id": int(blacklist_id)})

    def friends(self, page_size: int = 50) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        page = 1
        while True:
            data = self._post("/api/open/friend/list",
                              {"current": page, "pageSize": page_size})
            chunk = (data or {}).get("list") or []
            out.extend(chunk)
            pages = int((data or {}).get("pages") or 1)
            if page >= pages or not chunk:
                break
            page += 1
        return out

    def edit_remark(self, relation_id: int | str, remark: str) -> None:
        self._post("/api/open/topicUser/editRemark",
                   {"id": int(relation_id), "remark": remark[:REMARK_MAX]})


# ---------------- 本地逻辑 ----------------
def _today(now: date | None = None) -> date:
    return now or date.today()


def sync(api: PushPlusOpenApi, store: Store, topic_code: str,
         now: date | None = None) -> dict[str, Any]:
    """把群成员同步进本地表；新成员标记 unregistered。"""
    topic = api.find_topic(topic_code)
    topic_id = topic.get("topicId")
    members = api.members(topic_id)
    online = set()
    added = 0
    for m in members:
        open_id = str(m.get("openId") or "")
        if not open_id:
            continue
        online.add(open_id)
        rec = store.members.get(open_id)
        if rec is None:
            store.members[open_id] = {
                "openId": open_id,
                "nickName": m.get("nickName") or "",
                "relationId": m.get("id"),
                "joinedAt": (m.get("followTime") or "")[:10],
                "expiresAt": "",
                "status": "unregistered",
                "note": "",
            }
            added += 1
        else:
            rec.update({
                "nickName": m.get("nickName") or rec.get("nickName", ""),
                "relationId": m.get("id"),
            })
            if rec.get("status") in ("expired", "left", "pending_rejoin"):
                # 重新进群了（续费后扫码，或没被拉黑就重进）
                rec["status"] = "active" if rec.get("expiresAt") else "unregistered"
    left = 0
    for open_id, rec in store.members.items():
        if open_id not in online and rec.get("status") in ("active", "unregistered"):
            rec["status"] = "left"
            left += 1
    store.save()
    return {"topic_id": topic_id, "members": len(members), "added": added, "left": left}


def find_member(store: Store, keyword: str) -> list[tuple[str, dict[str, Any]]]:
    """按昵称子串或 openId 前缀匹配。"""
    kw = (keyword or "").strip().lower()
    if not kw:
        return []
    hits = []
    for open_id, rec in store.members.items():
        if kw in (rec.get("nickName") or "").lower() or open_id.lower().startswith(kw):
            hits.append((open_id, rec))
    return hits


def unregistered(store: Store) -> list[dict[str, Any]]:
    """待登记成员（在群里但还没设到期日），按加入时间倒序。"""
    items = [r for r in store.members.values() if r.get("status") == "unregistered"]
    items.sort(key=lambda r: r.get("joinedAt") or "", reverse=True)
    return items


def pick_candidate(store: Store, *, name: str | None = None,
                   last: bool = False) -> dict[str, Any] | None:
    """从待登记成员里挑一个：按昵称匹配 / 取最新 / 只有一个时直接选。"""
    pool = unregistered(store)
    if name:
        hits = [r for r in pool
                if name.lower() in (r.get("nickName") or "").lower()]
        return hits[0] if len(hits) == 1 else None
    if last:
        return pool[0] if pool else None
    return pool[0] if len(pool) == 1 else None


def set_expiry(store: Store, open_id: str, *, days: int | None = None,
               until: str | None = None, forever: bool = False,
               now: date | None = None) -> dict[str, Any]:
    today = _today(now)
    if forever:
        rec = store.members[open_id]
        rec["expiresAt"] = ""
        rec["status"] = "unlimited"
        store.save()
        return rec
    if until:
        try:
            expiry = datetime.strptime(until, "%Y-%m-%d").date()
        except ValueError as exc:
            raise ValueError(f"日期格式应为 YYYY-MM-DD：{until}") from exc
    elif days:
        expiry = today + timedelta(days=days)
    else:
        raise ValueError("需要 --days 或 --until")
    rec = store.members[open_id]
    rec["expiresAt"] = expiry.isoformat()
    rec["status"] = "active"
    rec.pop("lastReminder", None)
    store.save()
    return rec


def sync_friends(store: Store, api: "PushPlusOpenApi") -> dict[str, int]:
    """把好友令牌按昵称匹配到订阅人（好友列表没有 openId，只能按昵称对）。"""
    friends = api.friends()
    by_name: dict[str, list[dict[str, Any]]] = {}
    for f in friends:
        by_name.setdefault((f.get("nickName") or "").strip(), []).append(f)
    matched = 0
    ambiguous = 0
    for rec in store.members.values():
        name = (rec.get("nickName") or "").strip()
        cands = by_name.get(name) or []
        if len(cands) == 1:
            rec["friendToken"] = cands[0].get("token") or ""
            matched += 1
        elif len(cands) > 1:
            ambiguous += 1
    store.save()
    return {"friends": len(friends), "matched": matched,
            "ambiguous": ambiguous, "unmatched": len(store.members) - matched}


def due_soon(store: Store, days: int = 2, now: date | None = None) -> list[dict[str, Any]]:
    """N 天内到期的成员（当天已提醒过的不重复）。"""
    today = _today(now)
    out: list[dict[str, Any]] = []
    for rec in store.members.values():
        if rec.get("status") != "active":
            continue
        exp = rec.get("expiresAt") or ""
        if not exp:
            continue
        try:
            expiry = datetime.strptime(exp, "%Y-%m-%d").date()
        except ValueError:
            continue
        left = (expiry - today).days
        if 0 < left <= days and rec.get("lastReminder") != today.isoformat():
            out.append({**rec, "daysLeft": left})
    out.sort(key=lambda r: r["expiresAt"])
    return out


def mark_reminded(store: Store, open_ids: list[str], now: date | None = None) -> None:
    today = _today(now).isoformat()
    for open_id in open_ids:
        if open_id in store.members:
            store.members[open_id]["lastReminder"] = today
    store.save()


def cleanup(api: PushPlusOpenApi, store: Store, *, topic_code: str,
            now: date | None = None, dry_run: bool = False,
            purge_unregistered_after: int = 0) -> dict[str, Any]:
    """到期成员移出群组并拉黑；可选清理长期未登记的成员。"""
    today = _today(now)
    topic = api.find_topic(topic_code)
    topic_id = topic.get("topicId")
    expired: list[dict[str, Any]] = []
    purged: list[dict[str, Any]] = []
    for open_id, rec in list(store.members.items()):
        if rec.get("status") != "active":
            continue
        exp = rec.get("expiresAt") or ""
        if exp and exp >= today.isoformat():
            continue
        if not exp:
            continue
        expired.append(rec)
        if not dry_run:
            relation = rec.get("relationId")
            try:
                if relation:
                    api.delete_member(relation)
                    api.blacklist_member(relation)
                rec["status"] = "expired"
            except OpenApiError as exc:  # 接口失败：保留 active，下次再试
                log.warning("移出 %s 失败：%s", rec.get("nickName"), exc)

    if purge_unregistered_after > 0:
        cutoff = today - timedelta(days=purge_unregistered_after)
        for open_id, rec in list(store.members.items()):
            if rec.get("status") != "unregistered":
                continue
            joined = rec.get("joinedAt") or ""
            if not joined:
                continue
            try:
                joined_date = datetime.strptime(joined, "%Y-%m-%d").date()
            except ValueError:
                continue
            if joined_date > cutoff:
                continue
            purged.append(rec)
            if not dry_run:
                relation = rec.get("relationId")
                try:
                    if relation:
                        api.delete_member(relation)
                    rec["status"] = "left"
                    rec["note"] = "未登记到期日，按宽限期移出"
                except OpenApiError as exc:  # noqa: BLE001
                    log.warning("清理未登记成员 %s 失败：%s", rec.get("nickName"), exc)

    if not dry_run:
        store.save()
    return {"topic_id": topic_id, "expired": expired, "purged": purged,
            "dry_run": dry_run}
