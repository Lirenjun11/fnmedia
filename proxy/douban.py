"""Douban metadata enrichment (optional, disabled by default).

两跳取数：``subject_suggest`` 把标题解析成 subject id，再用移动端 rexxar
JSON 接口一次拿到简介 / 分类 / 主演 / 导演 / 海报 / 剧照。两者都靠
``Referer`` 过防盗链——rexxar 缺 Referer 直接回 400，不带豆瓣 Referer 的
图片则回 418，所以这里必须伪造移动端 UA 与对应条目页的 Referer。

只补元数据，不提供任何片源；任何失败都静默降级，绝不阻塞详情页。
"""
from __future__ import annotations

import asyncio
import re
import threading
import time
import unicodedata

import httpx

import runtime

_SUGGEST = "https://movie.douban.com/j/subject_suggest"
_REXXAR = "https://m.douban.com/rexxar/api/v2/{kind}/{sid}"
_UA_MOBILE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
              "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 "
              "Mobile/15E148 Safari/604.1")
_PUNCT_RE = re.compile(r"[\s·・：:，,。.．\-—_（）()\[\]【】'\"！!?？~～]+")
_SUBJECT_RE = re.compile(r"/(movie|tv)/subject/(\d+)")
_LOCK = threading.Lock()
_CACHE: dict = {}
_INFLIGHT: dict = {}        # keyword -> 正在跑的取数任务（并发去重）
_OK_TTL = 86400.0          # 命中的元数据留 1 天（豆瓣条目很少变）
_FAIL_TTL = 600.0          # 未命中只负缓存 10 分钟，避免把偶发失败锁死
_TIMEOUT = 2.5
_STILLS = 3                # 剧照最多取几张（详情页只用第一张做横版背景）
_CREDITS = "/credits?count=12"   # 演职员（带演员头像，详情接口的 actors 没有）


def _norm(text) -> str:
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    return _PUNCT_RE.sub("", s)


def _year_of(entry: dict):
    value = str(entry.get("year") or "")
    return int(value[:4]) if value[:4].isdigit() else None


def _kind_of(entry: dict, is_tv: bool) -> tuple[str, str]:
    """从 suggest 条目里取 (kind, subject_id)：优先解析 url，退回 type 推断。"""
    hit = _SUBJECT_RE.search(str(entry.get("url") or ""))
    if hit:
        return hit.group(1), hit.group(2)
    sid = str(entry.get("id") or "").strip()
    if not sid.isdigit():
        return "", ""
    kind = "tv" if str(entry.get("type") or "").lower() in ("tv", "show") \
        else ("tv" if is_tv else "movie")
    return kind, sid


def _match(entries, title: str, year) -> dict | None:
    """按标题（去标点）+ 年份 ±1 匹配，宁缺勿错。"""
    want = _norm(title)
    if not want:
        return None
    try:
        year_num = int(str(year or "")[:4])
    except (TypeError, ValueError):
        year_num = None
    fallback = None
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if _norm(entry.get("title")) != want:
            continue
        official = _year_of(entry)
        if year_num and official and abs(official - year_num) > 1:
            continue
        if year_num and official == year_num:
            return entry
        fallback = fallback or entry
    return fallback


def _runtime_of(durations) -> int:
    for value in durations or []:
        hit = re.search(r"(\d+)\s*分钟", str(value or ""))
        if hit:
            return int(hit.group(1))
    return 0


def _still(image) -> str:
    """取图片地址：剧照是 ``{large: {url: ...}}``，演职员头像是 ``{large: url}``。"""
    if not isinstance(image, dict):
        return ""
    for key in ("large", "normal", "raw"):
        value = image.get(key)
        url = str((value.get("url") if isinstance(value, dict) else value) or "")
        if url.startswith("http"):
            return url
    return ""


def _avatars_of(credits: dict) -> dict:
    """演职员列表 -> {姓名: 头像外链}（credits 接口每项带 avatar）。"""
    out: dict = {}
    for item in (credits.get("items") or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        url = _still(item.get("avatar"))
        if name and url:
            out[name] = url
    return out


def _to_meta(row: dict, stills: list, credits: dict | None = None) -> dict:
    """rexxar 行 -> fake.detail_item 认得的 meta 结构（与 TMDB 同名）。"""
    pic = row.get("pic") if isinstance(row.get("pic"), dict) else {}
    rating = row.get("rating") if isinstance(row.get("rating"), dict) else {}
    # 详情接口的 actors 只有姓名；头像在 credits 接口里，按姓名对齐。
    avatars = _avatars_of(credits or {})
    cast = [{"name": str(a.get("name") or "").strip(),
             "avatar": avatars.get(str(a.get("name") or "").strip(), "")}
            for a in (row.get("actors") or [])
            if isinstance(a, dict) and str(a.get("name") or "").strip()]
    directors = [str(d.get("name") or "").strip()
                 for d in (row.get("directors") or [])
                 if isinstance(d, dict) and str(d.get("name") or "").strip()]
    try:
        vote = float(rating.get("value") or 0)
    except (TypeError, ValueError):
        vote = 0.0
    return {
        "overview": str(row.get("intro") or "").strip(),
        "genres": [str(g).strip() for g in (row.get("genres") or []) if str(g).strip()],
        "cast": cast[:8],
        # credits 里所有人的头像（含导演），person/list 给导演行兜底用。
        "avatars": avatars,
        "director": " / ".join(directors[:3]),
        "poster": str(pic.get("large") or ""),
        "backdrop": stills[0] if stills else "",
        "stills": stills,
        "release_date": str(row.get("year") or ""),
        "runtime": _runtime_of(row.get("durations")),
        "vote_average": vote or "",
        "original_title": str(row.get("original_title") or ""),
        "countries": [str(c).strip() for c in (row.get("countries") or [])
                      if str(c).strip()],
    }


async def _rexxar(client: httpx.AsyncClient, kind: str, sid: str,
                  stills: int = 0, path: str = "") -> dict:
    ref = f"https://m.douban.com/{kind}/subject/{sid}/"
    headers = {"User-Agent": _UA_MOBILE, "Referer": ref,
               "Accept": "application/json, text/plain, */*"}
    path = path or ("" if not stills else f"/photos?count={stills}")
    resp = await client.get(_REXXAR.format(kind=kind, sid=sid) + path,
                            headers=headers, timeout=_TIMEOUT)
    if resp.status_code != 200:
        return {}
    try:
        data = resp.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def meta(client: httpx.AsyncClient, title, year,
               is_tv: bool = False) -> dict:
    """按标题查豆瓣，返回可与 TMDB 合并的元数据。取不到返回 ``{}``。

    命中结果缓存 1 天：详情页是高频入口，每次现查豆瓣既慢又容易被限流。
    同一关键词的并发查询合并成一个任务（连点卡片不会叠出多份请求）；
    调用方超时退出**不会**取消它，后台跑完照样落缓存。
    """
    keyword = _norm(title) + "|" + str(year or "") + "|" + ("tv" if is_tv else "m")
    now = time.monotonic()
    with _LOCK:
        hit = _CACHE.get(keyword)
        if hit and now - hit[0] < (_OK_TTL if hit[1] else _FAIL_TTL):
            return dict(hit[1] or {})
    task = _INFLIGHT.get(keyword)
    if task is None or task.done():
        task = asyncio.ensure_future(_fetch(client, title, year, is_tv, keyword))
        _INFLIGHT[keyword] = task
        task.add_done_callback(lambda t, k=keyword: _INFLIGHT.pop(k, None))
    try:
        return dict(await asyncio.shield(task))
    except Exception:  # noqa: BLE001 - 任何失败都静默降级
        return {}


async def _fetch(client: httpx.AsyncClient, title, year, is_tv: bool,
                 keyword: str) -> dict:
    """真正回源的两跳（suggest → rexxar），完成后写缓存。"""
    started = time.monotonic()
    data: dict = {}
    sid = ""
    try:
        resp = await client.get(_SUGGEST, params={"q": str(title or "")[:60]},
                                headers={"User-Agent": _UA_MOBILE,
                                         "Referer": "https://movie.douban.com/"},
                                timeout=_TIMEOUT)
        entries = resp.json() if resp.status_code == 200 else []
        entry = _match(entries, title, year) if isinstance(entries, list) else None
        kind, sid = _kind_of(entry, is_tv) if entry else ("", "")
        if sid:
            row, photos, credits = await asyncio.gather(
                _rexxar(client, kind, sid),
                _rexxar(client, kind, sid, _STILLS),
                _rexxar(client, kind, sid, path=_CREDITS))
            stills = [u for u in (_still(p.get("image")) for p in
                                  (photos.get("photos") or [])[:4]) if u]
            if row:
                data = _to_meta(row, stills, credits)
    except Exception:
        data = {}
    with _LOCK:
        _CACHE[keyword] = (time.monotonic(), data)
    runtime.log(f"douban {str(title)[:16]!r} {(time.monotonic() - started) * 1000:.0f}ms "
                f"sid={sid or '-'} fields={len(data)}")
    return data


def merge(base: dict | None, extra: dict | None) -> dict:
    """把豆瓣数据并进 TMDB 结果：只在 TMDB 缺的字段上补，不覆盖更准的值。"""
    out = dict(base or {})
    for key, value in (extra or {}).items():
        if not value:
            continue
        current = out.get(key)
        if isinstance(current, list):
            if not current:
                out[key] = value
        elif isinstance(current, (int, float)):
            if not current:
                out[key] = value
        elif not str(current or "").strip():
            out[key] = value
    # 简介：TMDB 有中文短简介时不换，太短才用豆瓣（豆瓣简介通常更完整）。
    tm_ov = str((base or {}).get("overview") or "").strip()
    db_ov = str((extra or {}).get("overview") or "").strip()
    if db_ov and len(db_ov) > len(tm_ov):
        out["overview"] = db_ov
        # 明确比现有更长，才允许 fake.detail_item 无条件覆盖源站简介；
        # 否则详情页那个「<60 字才替换」的保护会把它挡掉。
        out["overview_force"] = True
    return out


def cache_size() -> int:
    return len(_CACHE)
