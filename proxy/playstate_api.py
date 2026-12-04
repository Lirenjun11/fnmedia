"""Official playback-state endpoints for virtual online items."""
from __future__ import annotations

import json
import urllib.parse

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

import fake
import hls
import playcache
import playstate
import runtime
import tmdb
import upstream

router = APIRouter()


async def _passthrough(request: Request):
    try:
        return await upstream.forward(request, request.app.state.up)
    except Exception:
        return JSONResponse({"code": -1, "msg": "official service unavailable",
                            "data": None}, status_code=502)


async def _body(request: Request) -> dict:
    try:
        value = json.loads(await request.body() or b"{}")
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


def _canonical(request: Request, guid: str):
    store = request.app.state.store
    # 内存条目被淘汰或服务刚重启时，从落盘缓存补回来再反查。
    playcache.ensure(store, guid)
    ep = store.resolve_episode(guid)
    target = ep[0] if ep else guid
    return store.get(target), target


def _ua(request: Request) -> str:
    return request.headers.get("user-agent", "")


def _guid(body: dict) -> str:
    return str(body.get("guid") or body.get("item_guid") or "")


def _ok(guid: str) -> JSONResponse:
    return JSONResponse({"code": 0, "msg": "", "data": {"guid": guid}})


@router.put("/v/api/v1/item/favorite")
async def favorite_add(request: Request):
    body = await _body(request)
    guid = _guid(body)
    brief, canonical = _canonical(request, guid)
    if not brief:
        return await _passthrough(request)
    playstate.add_favorite(canonical, brief)
    playcache.remember(brief)
    return _ok(guid)


@router.delete("/v/api/v1/item/favorite")
async def favorite_del(request: Request):
    body = await _body(request)
    guid = _guid(body)
    brief, canonical = _canonical(request, guid)
    if not brief:
        return await _passthrough(request)
    playstate.remove_favorite(canonical)
    return _ok(guid)


@router.post("/v/api/v1/item/watched")
async def watched_set(request: Request):
    body = await _body(request)
    guid = _guid(body)
    brief, canonical = _canonical(request, guid)
    if not brief:
        return await _passthrough(request)
    try:
        want = int(body.get("watched", body.get("is_watched", 1)))
    except (TypeError, ValueError):
        want = 1
    if want == 0:
        playstate.remove_watched(canonical)
    else:
        playstate.set_watched(canonical)
        playcache.remember(brief)
    return _ok(guid)


@router.delete("/v/api/v1/item/watched")
async def watched_del(request: Request):
    body = await _body(request)
    guid = _guid(body)
    brief, canonical = _canonical(request, guid)
    if not brief:
        return await _passthrough(request)
    playstate.remove_watched(canonical)
    return _ok(guid)


@router.post("/v/api/v1/favorite/list")
async def favorite_list(request: Request):
    body = await _body(request)
    local = await _passthrough(request)
    try:
        payload = json.loads(local.body)
    except (ValueError, AttributeError):
        return local
    if not isinstance(payload, dict):
        return local
    bucket = payload.get("data")
    if not isinstance(bucket, dict):
        return local
    cards = []
    for guid in playstate.favorite_guids():
        brief = request.app.state.store.get(guid)
        if not brief:
            playcache.ensure(request.app.state.store, guid)
            brief = request.app.state.store.get(guid)
        if not brief:
            continue
        cards.append(playstate.apply(fake.search_card(brief), guid))
    cards = fake.normalize_cards(cards, _ua(request))
    official = bucket.get("list") or []
    merged = cards + list(official)
    try:
        page = max(1, int(body.get("page") or 1))
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = max(1, int(body.get("page_size") or len(merged) or 50))
    except (TypeError, ValueError):
        page_size = max(1, len(merged) or 50)
    start = (page - 1) * page_size
    bucket["total"] = len(merged)
    bucket["list"] = merged[start:start + page_size]
    payload["code"] = 0
    payload["msg"] = ""
    return JSONResponse(payload)


def _play_identity(store, body: dict):
    """解析播放身份，返回 (剧 guid, 集序号, 集 guid)。

    官方 Web 端把剧 guid 放在 `guid`、集 guid 放在 `item_guid`，手机端有时
    只给 media/video guid。先解析能定位到具体集的字段，再退回裸标题 guid，
    否则 item_guid 是剧 guid 时会提前返回第 1 集，丢掉 media_guid 里的集号。
    """
    for key in ("item_guid", "guid", "media_guid", "video_guid"):
        value = str(body.get(key) or "")
        if not value:
            continue
        ep = store.resolve_episode(value)
        if ep:
            return ep[0], ep[1], value
        media = store.resolve_media(value)
        if media:
            return media[0], media[1], fake.episode_guid(media[0], media[1])
    for key in ("item_guid", "guid"):
        value = str(body.get(key) or "")
        if value and store.get(value):
            return value, 0, ""
    return "", 0, ""


@router.post("/v/api/v1/play/record")
async def play_record(request: Request):
    body = await _body(request)
    store = request.app.state.store
    canonical, index, episode = _play_identity(store, body)
    brief = store.get(canonical) if canonical else None
    if not brief:
        resp = await _passthrough(request)
        print(f"[dbg] record pass {resp.status_code} keys={sorted(body)[:8]} "
              f"body={str(getattr(resp, 'body', b''))[:140]}", flush=True)
        return resp
    meta = hls.get_playlist_meta((canonical, 0, index)) or {}
    playstate.record({**body, "item_guid": canonical,
                      "episode_guid": episode}, brief,
                     float(meta.get("duration") or 0))
    playcache.remember(brief)
    link = str(body.get("play_link") or "")
    where = ""
    if link:
        try:
            parts = urllib.parse.urlsplit(link)
            where = f"{parts.scheme}://{parts.netloc}{parts.path}"
        except ValueError:
            where = ""
    runtime.log(f"play/record: {brief.get('title', '')[:30]} ep{index + 1} "
                f"ts={body.get('ts')!r} dur={body.get('duration')!r} "
                f"link={where[:140]!r} "
                f"keys={','.join(sorted(str(k) for k in body)[:10])}")
    return JSONResponse({"code": 0, "msg": "", "data": True})


@router.delete("/v/api/v1/play/record")
async def play_record_del(request: Request):
    body = await _body(request)
    raw = body.get("item_guid") or body.get("guid") or []
    ids = raw if isinstance(raw, list) else [raw]
    online = []
    for guid in ids:
        brief, canonical = _canonical(request, str(guid or ""))
        if brief and canonical not in online:
            online.append(canonical)
    if not online:
        return await _passthrough(request)
    playstate.delete_records(online)
    return JSONResponse({"code": 0, "msg": "", "data": True})


_HISTORY_TIME_KEYS = ("update_time", "updated_at", "update_at", "last_time",
                      "time", "create_time", "mtime", "ts", "_updated_at")


def _row_time(row: dict) -> float:
    """取一行记录的「最后观看时间」（Unix 秒），取不到返回 0。"""
    for key in _HISTORY_TIME_KEYS:
        try:
            value = float(row.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if value > 1e12:          # 毫秒时间戳
            value /= 1000.0
        if 1e9 < value < 2e9:     # 合理的 Unix 秒（2001-2033）
            return value
    return 0.0


def _merge_history(pairs: list, local: list) -> list:
    """把虚拟条目历史与官方本地历史合成一列，按最近观看倒序。

    客户端「继续观看」只渲染首屏若干条。以前是 ``cards + local``，本地记录
    永远排在最后，虚拟记录一多就把「刚看完的这部本地影片」挤出可见范围，
    表现就是「退出播放后继续观看里没有它」。能拿到时间戳就按时间混排；
    拿不到可靠时间戳时本地记录排前面——宁可压虚拟记录，也不能让本地记录消失。

    ``pairs`` 是 ``(时间戳, 卡片)``；本地行一律 ``(None, 行)`` 传进来。
    """
    local_pairs = [(_row_time(row) or None, row) for row in local]
    merged = list(pairs) + local_pairs
    if local and all(stamp for stamp, _ in merged):
        merged.sort(key=lambda item: item[0] or 0, reverse=True)
    elif local:
        merged = local_pairs + list(pairs)
    return [row for _, row in merged]


@router.get("/v/api/v1/play/list")
async def play_list(request: Request):
    local = await _passthrough(request)
    try:
        local_items = json.loads(local.body).get("data") or []
    except (ValueError, AttributeError):
        return local
    if not isinstance(local_items, list):
        local_items = []
    ua = _ua(request)
    cards, stamps = [], []
    missing = 0
    for guid, rec in playstate.history_records():
        brief = request.app.state.store.get(guid)
        if not brief:
            playcache.ensure(request.app.state.store, guid)
            brief = request.app.state.store.get(guid)
        if not brief:
            # 源被删除/禁用，或落盘缓存缺失：没有可播放线路，跳过这条。
            missing += 1
            continue
        # 历史列表只读 TMDB 缓存（零网络），未命中的丢后台预热，
        # 下次进「继续观看」就能拿到横版背景，列表本身不被拖慢。
        meta = tmdb.cached(brief)
        if meta is None:
            tmdb.prefetch_brief(brief)
        card = fake.history_card(brief, rec, meta)
        stamps.append(_row_time(card))
        card.pop("_updated_at", None)
        cards.append(card)
    if missing:
        runtime.log(f"play/list: {missing} 条历史无可播放数据（缓存缺失或源已删除）")
    online_guids = {row.get("guid") for row in cards}
    local_only = [row for row in local_items
                  if isinstance(row, dict) and row.get("guid") not in online_guids]
    cards = fake.normalize_cards(cards, ua)
    # normalize_card 对 TV 端只留白名单字段（会洗掉官方本地行），所以只洗虚拟卡。
    merged = _merge_history(list(zip(stamps, cards)), local_only)
    if local_only:
        print(f"[dbg] play/list local keys={sorted(local_only[0])}", flush=True)
    print(f"[dbg] play/list local={len(local_items)} online={len(cards)} "
          f"missing={missing} out={len(merged)} "
          f"lg={[str(r.get('guid') or r.get('item_guid'))[:8] for r in local_items[:5]]} "
          f"auth={'y' if request.headers.get('authorization') else 'n'}", flush=True)
    return JSONResponse({"code": 0, "msg": "", "data": merged},
                        headers={"Content-Type": "application/json; charset=utf-8"})


@router.get("/v/api/v1/media/itemfile/{guid}")
async def media_itemfile(guid: str, request: Request):
    brief, _ = _canonical(request, guid)
    if not brief:
        return await _passthrough(request)
    return JSONResponse({"code": 0, "msg": "", "data": {}})
