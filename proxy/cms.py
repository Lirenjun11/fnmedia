#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import hashlib
import html as html_lib
import re
import time
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from collections import OrderedDict
from dataclasses import dataclass, field, replace

import httpx

import config
import drpy
import hongguo
import pysrc
import runtime

_MEDIA = re.compile(r"\.(m3u8|mp4|flv|mkv|ts)(\?|$)", re.I)
_UA = "Mozilla/5.0 (compatible; fnmedia-ext/0.1)"
_TAG_RE = re.compile(r"<[^>]*>")
_WS_RE = re.compile(r"\s+")


def clean_text(value: str) -> str:
    text = html_lib.unescape(str(value or "")).replace("\xa0", " ")
    text = re.sub(r"(?i)<\s*(br|/p|/div|/li)\s*/?>", "\n", text)
    text = _TAG_RE.sub(" ", text)
    lines = [_WS_RE.sub(" ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


@dataclass
class Episode:
    title: str
    url: str
    direct: bool = True
    headers: dict = field(default_factory=dict)


@dataclass
class OnlineTitle:
    provider: str
    vod_id: str
    title: str
    provider_name: str = ""
    type_name: str = ""
    year: str = ""
    area: str = ""
    remarks: str = ""
    score: str = ""
    poster: str = ""
    overview: str = ""
    actor: str = ""
    director: str = ""
    updated: str = ""
    lines: dict = field(default_factory=dict)
    # 线路名 -> provider：合并卡里线路来自不同源，账号授权裁剪必须靠它。
    line_sources: dict = field(default_factory=dict)
    # 缓存页会把 ``lines``（一页上万个分集地址）丢掉，只留这个集数，
    # 这样剧集卡片的 TV 标记/总集数不会因为裁剪而变成电影。
    ep_hint: int = 0
    # 同名合并卡里「搜索结果不带分集」的其它来源（drpy / Python 源 / 红果）。
    # 这些源要再查一次详情才有线路，搜索阶段硬查会把延迟摊到每个结果上；
    # 折中做法是把它们挂在这张卡上，等点开详情/起播时再补线路。
    # 元素：``{"provider": str, "vod_id": str, "provider_name": str}``。
    deferred: list = field(default_factory=list)

    @property
    def online_id(self) -> str:
        return f"{self.provider}:{self.vod_id}"


_TV_WORDS = ("电视剧", "连续剧", "日剧", "韩剧", "美剧", "英剧", "泰剧", "国剧",
             "国产剧", "港剧", "台剧", "日本剧", "韩国剧", "欧美剧", "海外剧",
             "港台剧", "动漫", "番剧", "动画剧", "综艺", "短剧")
_MOVIE_WORDS = ("电影", "影片", "剧情片", "动作片", "喜剧片", "爱情片", "科幻片",
                "恐怖片", "纪录片")
# 短剧单独成类：红果这类源全是短剧，片名又常和正经剧重名（《匆匆那年》
# 就有 2014 剧集 + 同名短剧），按「同名即合并」会把短剧线路混进正剧。
_SHORT_WORDS = ("短剧", "微短剧", "竖屏剧", "小程序剧")

# 合并规则版本：卡上带这个号，规则改了以后旧卡（含落盘缓存）直接作废重建，
# 否则用户本地还留着按老规则合并的错线路。
MERGE_VERSION = 2


def kind_of(t: OnlineTitle) -> str:
    """观影类型：``short`` 短剧 / ``movie`` 电影 / ``tv`` 剧集 / ``""`` 信息不足。

    分集数比类型名更可信：采集站常把剧集标成「电影」，但有几十集的必然是剧；
    电影几乎都是单集。先看分集，再看类型词。
    """
    typ = t.type_name or ""
    if any(w in typ for w in _SHORT_WORDS):
        return "short"
    if episode_count(t) > 1:
        return "tv"
    if any(w in typ for w in _MOVIE_WORDS):
        return "movie"
    if any(w in typ for w in _TV_WORDS):
        return "tv"
    return ""


def brief_kind(brief: dict) -> str:
    """卡片 brief 的观影类型（规则同 ``kind_of``），补源时用来校验是否同一作品。"""
    typ = str((brief or {}).get("type_name") or "")
    if any(w in typ for w in _SHORT_WORDS):
        return "short"
    if int((brief or {}).get("episodes") or 0) > 1:
        return "tv"
    if any(w in typ for w in _MOVIE_WORDS):
        return "movie"
    if any(w in typ for w in _TV_WORDS):
        return "tv"
    return ""


def source_kind(provider: str) -> str:
    """整个源只出一种类型的（红果 = 全短剧）返回它，其余返回空。"""
    source = hongguo.find_source(str(provider or ""))
    return "short" if source and hongguo.enabled(source) else ""


def same_kind(brief: dict, provider: str) -> bool:
    """这个来源和这张卡是不是同一类作品（防红果短剧并进同名剧集）。"""
    want = brief_kind(brief)
    got = source_kind(provider)
    if not want or not got:
        return True
    return want == got


def is_tv(t: OnlineTitle) -> bool:
    typ = t.type_name or ""
    if any(w in typ for w in _MOVIE_WORDS):
        return False
    return episode_count(t) > 1 or any(w in typ for w in _TV_WORDS)


def line_names(t: OnlineTitle) -> list[str]:
    return [name for name, eps in t.lines.items() if eps]


def episode_count(t: OnlineTitle) -> int:
    names = line_names(t)
    return max(max((len(t.lines[n]) for n in names), default=0),
               int(t.ep_hint or 0))


def parse_play(play_from: str, play_url: str, api: str,
               keep_internal: bool = False) -> dict:
    parts = (play_url or "").split("$$$")
    froms = (play_from or "").split("$$$")
    parsed = urllib.parse.urlparse(api)
    referer = f"{parsed.scheme}://{parsed.netloc}/"
    out: dict[str, list[Episode]] = {}
    for i, group in enumerate(parts):
        name = (froms[i] if i < len(froms) and froms[i] else f"线路{i + 1}").strip()
        eps = []
        for raw in group.split("#"):
            if "$" not in raw:
                continue
            ep_name, url = raw.split("$", 1)
            url = url.strip()
            if not url.startswith(("http://", "https://")):
                # TVBox py 源的分集常常是内部 ID（如 ``152491|jsm3u8|1``），
                # 播放时由源自己的 playerContent 换真实地址。默认仍然丢弃
                # （CMS 采集站的脏数据），py 源传 keep_internal 才保留——
                # 否则整条线路被丢成 lines=0，播放环节直接 404。
                if not (keep_internal and url and not url.startswith("hgplay://")):
                    continue
                eps.append(Episode(title=ep_name.strip() or f"第{len(eps) + 1}集",
                                   url=url, direct=False, headers={}))
                continue
            eps.append(Episode(title=ep_name.strip() or f"第{len(eps) + 1}集",
                               url=url, direct=bool(_MEDIA.search(url)),
                               headers={"Referer": referer, "User-Agent": _UA}))
        if eps:
            out[name] = eps
    return out


def _xml_to_json(text: str) -> dict | None:
    if not text.lstrip().startswith("<"):
        return None
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    node = root.find(".//list")
    if node is None:
        return {"code": 1, "list": []}

    def txt(el, name):
        child = el.find(name)
        return (child.text or "").strip() if child is not None else ""

    rows = []
    for video in node.findall("video"):
        froms, groups = [], []
        for dd in video.findall(".//dl/dd"):
            flag = (dd.get("flag") or "").strip() or f"线路{len(froms) + 1}"
            play = (dd.text or "").strip()
            if play:
                froms.append(flag)
                groups.append(play)
        rows.append({
            "vod_id": txt(video, "id"), "vod_name": txt(video, "name"),
            "type_name": txt(video, "type"), "vod_year": txt(video, "year"),
            "vod_area": txt(video, "lang") or txt(video, "area"),
            "vod_remarks": txt(video, "note"), "vod_score": txt(video, "score"),
            "vod_pic": txt(video, "pic"), "vod_content": txt(video, "des"),
            "vod_actor": txt(video, "actor"), "vod_director": txt(video, "director"),
            "vod_play_from": "$$$".join(froms), "vod_play_url": "$$$".join(groups),
        })
    return {"code": 1, "list": rows}


def map_vod(v: dict, source: dict) -> OnlineTitle | None:
    title = str(v.get("vod_name") or "").strip()
    if not title or not v.get("vod_id"):
        return None
    lines = parse_play(str(v.get("vod_play_from") or ""),
                       str(v.get("vod_play_url") or ""), source["api"])
    if not lines:
        return None
    poster = str(v.get("vod_pic") or "").strip()
    if poster and not poster.startswith(("http://", "https://")):
        parsed = urllib.parse.urlparse(source["api"])
        poster = urllib.parse.urljoin(
            f"{parsed.scheme}://{parsed.netloc}/", poster.lstrip("/"))
    return OnlineTitle(
        provider=source["id"], vod_id=str(v["vod_id"]), title=title,
        provider_name=str(source.get("name") or source.get("id") or ""),
        type_name=clean_text(v.get("type_name") or ""),
        year=str(v.get("vod_year") or ""),
        area=str(v.get("vod_area") or ""), remarks=str(v.get("vod_remarks") or ""),
        score=str(v.get("vod_score") or ""), poster=poster,
        overview=clean_text(v.get("vod_content") or v.get("vod_blurb") or ""),
        actor=str(v.get("vod_actor") or ""), director=str(v.get("vod_director") or ""),
        updated=str(v.get("vod_time") or v.get("vod_time_add") or ""),
        lines=lines,
    )


_NORM_RE = re.compile(r"[\s·・:：,，。.．\-—_（）()\[\]【】'\"!！?？~～]+")


def _norm_title(text) -> str:
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    return _NORM_RE.sub("", s)


def norm_title(text) -> str:
    """片名规范化（去标点/空白/大小写），供跨源匹配与虚拟库绑定复用。"""
    return _norm_title(text)


def _year4(t: OnlineTitle) -> str:
    value = str(t.year or "")[:4]
    return value if value.isdigit() else ""


def _merge_bucket(bucket: list[OnlineTitle]) -> list[OnlineTitle]:
    first_by_provider: dict[str, OnlineTitle] = {}
    extra: list[OnlineTitle] = []
    for t in bucket:
        if t.provider in first_by_provider:
            extra.append(t)
        else:
            first_by_provider[t.provider] = t
    if len(first_by_provider) <= 1:
        return bucket
    ordered = sorted(first_by_provider.values(), key=lambda x: x.provider)
    # 搜索结果自带分集的源（CMS）直接并线；不带分集的源（drpy / Python /
    # 红果）挂成 deferred，等详情页再补 —— 早先「有分集的才合并」会把
    # 这些源整个踢出去各自成卡，用户开了跨源聚合仍看到一堆同名卡。
    ready = [t for t in ordered if t.lines]
    pending = [t for t in ordered if not t.lines]
    primary = ready[0] if ready else pending[0]
    lines: dict[str, list] = {}
    line_sources: dict[str, str] = {}
    for t in ready:
        prefix = str(t.provider_name or t.provider).strip()
        for name, eps in t.lines.items():
            key = name if t is primary else f"{prefix}：{name}"
            n = 2
            while key in lines:
                key = f"{prefix}：{name}·{n}"
                n += 1
            lines[key] = eps
            line_sources[key] = t.provider
    deferred = [{"provider": t.provider, "vod_id": t.vod_id,
                 "provider_name": str(t.provider_name or t.provider).strip()}
                for t in ordered if t is not primary and not t.lines]
    return ([replace(primary, lines=lines, line_sources=line_sources,
                     deferred=deferred)]
            + extra)



def _kind_buckets(bucket: list[OnlineTitle]) -> list[list[OnlineTitle]]:
    """按观影类型再切一刀：短剧 / 电影 / 剧集是不同作品，不能共用一条线路表。

    信息不足（type_name 空、又没分集）的条目跟着唯一的那一类走——采集站
    经常不填类型，硬拆会让同一部片子碎成几张卡；但只要有明确的短剧混进来，
    短剧必须单独成卡。
    """
    known: dict[str, list[OnlineTitle]] = {}
    unknown: list[OnlineTitle] = []
    for t in bucket:
        kind = kind_of(t)
        if kind:
            known.setdefault(kind, []).append(t)
        else:
            unknown.append(t)
    if not known:
        return [bucket]
    if len(known) == 1:
        return [next(iter(known.values())) + unknown]
    out: list[list[OnlineTitle]] = []
    long_kinds = [k for k in known if k != "short"]
    for kind, items in known.items():
        # 电影 / 剧集 / 短剧同时出现时，信息不足的只往「唯一的长片类型」并；
        # 有两种长片类型（电影 + 剧集）时它没有依据，单独成卡，宁多不混。
        if unknown and kind != "short" and len(long_kinds) == 1:
            items = items + unknown
        out.append(items)
    if unknown and len(long_kinds) > 1:
        out.append(unknown)
    return out


def merge_titles(titles: list[OnlineTitle]) -> list[OnlineTitle]:
    """同名影片跨源合并为一张卡，线路名带上来源前缀。

    先按片名、再按年份、最后按观影类型分桶：同名不同作品的（《匆匆那年》
    2014 电影 / 2014 剧集 / 红果同名短剧）必须各成一张卡。
    """
    groups: dict[str, list[OnlineTitle]] = {}
    for t in titles:
        groups.setdefault(_norm_title(t.title), []).append(t)
    out: list[OnlineTitle] = []
    for group in groups.values():
        by_year: dict[str, list[OnlineTitle]] = {}
        for t in group:
            by_year.setdefault(_year4(t), []).append(t)
        years = [year for year in by_year if year]
        if len(years) > 1:
            buckets = list(by_year.values())
        elif len(years) == 1 and "" in by_year:
            buckets = [by_year[years[0]] + by_year[""]]
        else:
            buckets = [group]
        for bucket in buckets:
            for part in _kind_buckets(bucket):
                out.extend(_merge_bucket(part))
    return out


async def fetch_lines(client: httpx.AsyncClient, provider: str, vod_id: str,
                      timeout: float = 8.0) -> dict[str, list[dict]]:
    """按 provider + vod_id 回源取线路，返回 brief 里的纯 dict 结构。

    同名合并卡的其它来源（drpy / Python / 红果）由各自适配层补线路，这里
    只管苹果 CMS 接口的源；取不到返回空 dict，调用方按「该来源无贡献」处理。
    """
    pid = str(provider or "")
    vid = str(vod_id or "")
    if not pid or not vid:
        return {}
    source = next((s for s in config.enabled_sources()
                   if str(s.get("id")) == pid), None)
    if (not source or hongguo.enabled(source) or drpy.enabled(source)
            or pysrc.enabled(source) or not source.get("api")):
        return {}
    try:
        resp = await client.get(source["api"],
                                params={"ac": "detail", "ids": vid},
                                headers={"User-Agent": _UA}, timeout=timeout)
        if resp.status_code != 200:
            return {}
        data = (_xml_to_json(resp.text) if "/at/xml" in source["api"].lower()
                else resp.json())
    except Exception:  # noqa: BLE001 - 回源失败当作没有线路
        return {}
    rows = data.get("list") if isinstance(data, dict) else None
    for row in rows or []:
        if str(row.get("vod_id") or "") != vid:
            continue
        title = map_vod(row, source)
        if not title or not title.lines:
            continue
        return {name: [{"title": e.title, "url": e.url, "direct": e.direct,
                        "headers": e.headers} for e in eps]
                for name, eps in title.lines.items() if eps}
    return {}


async def ensure_lines(client: httpx.AsyncClient, store,
                       brief: dict | None, timeout: float = 8.0) -> dict | None:
    """CMS 源条目缺分集时，按 ``vod_id`` 回源取一次详情。

    内存里只给近期条目留完整线路，老条目被卸成元数据 stub；没有这一步，
    重启后点开 bd/bd12 的卡片会因为没有 lines 而起播失败（红果/drpy
    各自有 ensure_lines，CMS 原来没有）。
    """
    if not brief or brief.get("lines"):
        return None
    pid = str(brief.get("provider") or "")
    vod_id = str(brief.get("vod_id") or "")
    lines = await fetch_lines(client, pid, vod_id, timeout=timeout)
    if not lines:
        return None
    updated = dict(brief)
    updated["lines"] = lines
    updated["line_names"] = list(lines)
    updated["line_sources"] = {name: pid for name in lines}
    updated["episodes"] = max(len(eps) for eps in lines.values())
    updated["primary_ext"] = ("mp4" if ".mp4" in
                              str(lines[updated["line_names"][0]][0].get("url", "")).lower()
                              else "m3u8")
    store.put_brief(updated)
    return updated


async def fill_lines(client: httpx.AsyncClient, store,
                     brief: dict | None) -> dict | None:
    """按条目自己的来源补一次分集地址（红果 / JS / Python / CMS 统一入口）。

    条目可能只是一条 stub：``lines`` 被卸掉了（store 只给最近 ``RICH_MAX``
    条留完整分集，浏览缓存也只落元数据），但标题、线路名、vod_id 都在。
    详情/起播拿到的 stub 必须先回源补一次分集，否则要么判成「没有片源」，
    要么把整条判死（客户端显示「该影片已被移除或不存在」）。补不到返回
    None，调用方保留原条目。
    """
    if not brief or brief.get("lines"):
        return None
    pid = str(brief.get("provider") or "")
    source = hongguo.find_source(pid)
    if hongguo.enabled(source):
        return await hongguo.ensure_lines(client, store, brief)
    source = pysrc.find_source(pid)
    if pysrc.enabled(source):
        return await pysrc.ensure_lines(client, store, brief)
    source = drpy.find_source(pid)
    if drpy.enabled(source):
        return await drpy.ensure_lines(client, store, brief)
    # CMS 源（bd/bd12 等）：内存吃紧时线路会被卸掉，重启后也要能播。
    return await ensure_lines(client, store, brief)


async def search_source(client: httpx.AsyncClient, source: dict,
                        keyword: str, timeout: float) -> list[OnlineTitle]:
    # 自托管红果服务走自己的 /api/search，不认苹果 CMS 的 ac=detail&wd=。
    if hongguo.enabled(source):
        try:
            return await hongguo.search_titles(client, source, keyword)
        except Exception:  # noqa: BLE001 - 单源失败不影响其它源
            return []
    # drpy 单文件源：按规则里的 searchUrl 抓 HTML 列表。
    if drpy.enabled(source):
        try:
            return await drpy.search_titles(client, source, keyword)
        except Exception:  # noqa: BLE001 - 单源失败不影响其它源
            return []
    # Python 源（TVBox class Spider）：调它自己的 searchContent。
    if pysrc.enabled(source):
        try:
            return await pysrc.search_titles(client, source, keyword)
        except Exception:  # noqa: BLE001 - 单源失败不影响其它源
            return []
    try:
        resp = await client.get(source["api"], params={"ac": "detail", "wd": keyword},
                                headers={"User-Agent": _UA}, timeout=timeout)
        if resp.status_code != 200:
            return []
        data = _xml_to_json(resp.text) if "/at/xml" in source["api"].lower() else resp.json()
    except Exception:  
        return []
    if not isinstance(data, dict) or str(data.get("code")) != "1":
        return []
    out = []
    for row in data.get("list") or []:
        try:
            item = map_vod(row, source)
        except Exception:  
            continue
        if item:
            out.append(item)
    return out


_CACHE: dict[tuple, tuple[float, list[OnlineTitle]]] = {}
_INFLIGHT: dict[tuple, asyncio.Task] = {}
_CACHE_TTL = 60.0
# 单次搜索的硬上限（秒）。``search_timeout`` 设成 20 也只是「最多等 20 秒」，
# 但手机端 10 秒左右就会断开（nginx 记录成 499），等满 20 秒等于必然失败。
SEARCH_HARD_LIMIT = 6.0
# store 里同时保留完整分集地址的条目数。800 条带线路要 135MB，
# 96 条约 16MB；被卸掉的条目仍可按 guid 打开，只是首次播放要补一次详情。
RICH_MAX = 96
# 多源结果只缓存几秒，用于吸收 App 重复请求；用户稍后重搜必须重新聚合，
# 否则慢源/失败源缺失的那份结果会被反复展示。
_MULTI_CACHE_TTL = 5.0
# 「慢源」= Python 源（起子进程 + 源站联网）和 drpy 源（自己抓页面）。
# 实测同一关键词 0.8~3.7 秒波动极大，按 CMS 源的 2 秒预算掐会时不时整轮
# 缺席——合并卡里少了这个来源的线路，用户看到的就是「同名影片没有某源」。
_SLOW_BUDGET = 4.0
# 慢源搜索结果按「源 + 关键词」缓存十分钟：回退重搜很常见，不必每次都等。
_SLOW_TTL = 600.0
_SLOW_MAX = 120
_SLOW_CACHE: dict[tuple[str, str], tuple[float, list[OnlineTitle]]] = {}


def _slow_source(source: dict | None) -> bool:
    """这条源是不是「慢源」：搜索要起子进程或自己抓页面。"""
    return pysrc.enabled(source) or drpy.enabled(source)


async def _search_one_source(client: httpx.AsyncClient, source: dict,
                             keyword: str, timeout: float) -> list[OnlineTitle]:
    """单源搜索；慢源额外按「源 + 关键词」缓存十分钟。

    慢源一次要 1~4 秒，用户回退或重复搜同一个词很常见：不缓存的话每次都
    重吃一遍延迟，而且经常卡在预算边缘被掐掉，合并卡上就少这个来源。
    """
    if not _slow_source(source):
        return await search_source(client, source, keyword, timeout=timeout)
    key = (str(source.get("id") or ""), keyword)
    hit = _SLOW_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < _SLOW_TTL:
        return list(hit[1])
    rows = await search_source(client, source, keyword, timeout=timeout)
    if rows:
        _SLOW_CACHE[key] = (time.monotonic(), list(rows))
        while len(_SLOW_CACHE) > _SLOW_MAX:
            _SLOW_CACHE.pop(next(iter(_SLOW_CACHE)), None)
    return rows


async def search_all(client: httpx.AsyncClient, sources: list[dict], keyword: str,
                     timeout: float = 2.5, concurrency: int = 8,
                     enough: int = 120) -> list[OnlineTitle]:
    keyword = (keyword or "").strip()
    if not keyword or not sources:
        return []
    # 缓存必须带上源集合：只按关键词缓存的话，禁用旧源、启用新源后同一
    # 关键词仍会命中旧源的结果，用户会看到“禁用的源还能播”。
    sig = tuple(sorted((str(s.get("id") or ""), str(s.get("api") or ""))
                       for s in sources))
    cache_key = (keyword, sig)
    ttl = _CACHE_TTL if len(sources) <= 1 else _MULTI_CACHE_TTL
    hit = _CACHE.get(cache_key)
    if hit and hit[1] and time.monotonic() - hit[0] < ttl:
        return hit[1]
    task = _INFLIGHT.get(cache_key)
    if task and not task.done():
        return await task

    async def run() -> list[OnlineTitle]:
        # 多源时并发至少 8（最多 12）：并发过小会导致排在后面的源在总预算内
        # 根本轮不到，表现就是「启用的源越多，结果越不全」。
        sem = asyncio.Semaphore(min(max(concurrency, 8), 12, len(sources)))
        loop = asyncio.get_running_loop()
        # 单源预算：按配置比例给，但必须留出余量。CMS 源正常 1~3 秒，
        # 掐太紧（以前是 2 秒封顶）会把主力源切掉，搜索只剩零星几条。
        per_source = min(max(1.5, timeout * 0.8), SEARCH_HARD_LIMIT)
        # 慢源（Python / drpy）单独给宽预算：它们本来就要起子进程或抓页面，
        # 用 CMS 源的预算掐等于「有这部片也搜不到」。慢源在场的这次搜索，
        # 总预算也要跟着放宽，否则循环先 break，慢源的结果照样拿不到。
        slow_budget = min(max(per_source, _SLOW_BUDGET), SEARCH_HARD_LIMIT)
        has_slow = any(_slow_source(s) for s in sources)
        budget = min(timeout, SEARCH_HARD_LIMIT)
        if has_slow:
            budget = max(budget, min(slow_budget + 0.3, SEARCH_HARD_LIMIT))
        # 总预算最多 8 秒：手机端 10 秒左右就会放弃请求，等再久也只会变成
        # nginx 里的 499（用户看到「搜索失败」），不如按预算把已有结果给出去。
        deadline = loop.time() + max(0.5, budget)
        completed = True
        slow_miss: list[str] = []

        async def one(src):
            limit = slow_budget if _slow_source(src) else per_source
            async with sem:
                try:
                    # drpy / 红果的搜索自己连着打多页，不吃上面这个 timeout；
                    # 不额外掐断的话，一个慢源就能把整次搜索拖到十几秒，
                    # 手机端会先超时断开（nginx 里是一串 499），用户看到
                    # 「搜索失败」。这里统一按单源预算硬断。
                    return await asyncio.wait_for(
                        _search_one_source(client, src, keyword, limit),
                        timeout=limit + 0.5)
                except Exception:  # noqa: BLE001 - 单源超时/失败不影响其它源
                    if _slow_source(src):
                        slow_miss.append(str(src.get("name") or src.get("id") or ""))
                    return []

        tasks = [asyncio.create_task(one(s)) for s in sources]
        found: list[OnlineTitle] = []
        try:
            for fut in asyncio.as_completed(tasks):
                remain = deadline - loop.time()
                if remain <= 0:
                    completed = False
                    break
                try:
                    found.extend(await asyncio.wait_for(fut, timeout=remain))
                except Exception:  
                    continue
                if len(found) >= enough:
                    completed = False
                    break
        finally:
            for t in tasks:
                if not t.done():
                    completed = False
                    t.cancel()
        dedup, seen = [], set()
        for item in found:
            key = (item.provider, item.vod_id)
            if key not in seen:
                seen.add(key)
                dedup.append(item)
        # 精确/包含关键词的结果排前面，减少“搜出来一堆不相关”的观感。
        norm_kw = _norm_title(keyword)
        dedup.sort(key=lambda t: (
            0 if _norm_title(t.title) == norm_kw else
            1 if norm_kw in _norm_title(t.title) else 2,
            str(t.provider)))
        # 只缓存完整轮询到的结果；超时/提前截断的部分结果不落缓存，
        # 否则用户会在 2 分钟内一直看到同一份不全的结果。
        if dedup and completed:
            if len(_CACHE) > 200:
                _CACHE.clear()
            _CACHE[cache_key] = (time.monotonic(), dedup)
        if slow_miss:
            runtime.log(f"search slow-src miss: {'/'.join(slow_miss)} "
                        f"kw={keyword[:12]}")
        return dedup

    task = asyncio.create_task(run())
    _INFLIGHT[cache_key] = task
    try:
        return await task
    finally:
        _INFLIGHT.pop(cache_key, None)


def clear_cache() -> int:
    n = len(_CACHE)
    _CACHE.clear()
    _SLOW_CACHE.clear()
    return n


def _episode_peak(brief: dict) -> int:
    """条目里最长一条线路的分集数（用于判断两个 brief 谁更完整）。"""
    lines = (brief or {}).get("lines") or {}
    peak = max((len(eps) for eps in lines.values() if isinstance(eps, list)),
               default=0)
    try:
        return max(peak, int((brief or {}).get("episodes") or 0))
    except (TypeError, ValueError):
        return peak


class TitleStore:

    def __init__(self, max_items: int = 2000, ttl: float = 86400.0):
        self._items: dict[str, dict] = {}
        self._media: dict[str, tuple[str, int]] = {}
        self._episode: dict[str, tuple[str, int]] = {}
        self._season: dict[str, str] = {}
        self._max = max_items
        self._ttl = ttl
        # 分集地址才是内存大头（实测一条剧集平均 242 集 / 173KB）。
        # 只给最近使用的少量条目保留完整 lines，其余卸成元数据 stub；
        # 播放入口的 _online_brief 会按需要重新补一次详情。
        self._rich: OrderedDict[str, None] = OrderedDict()

    def _unrich(self, guid: str) -> None:
        """把条目卸成元数据 stub，释放它的分集地址与逐集反查映射。"""
        brief = self._items.get(guid)
        self._rich.pop(guid, None)
        if not isinstance(brief, dict) or not brief.get("lines"):
            return
        from fake import ep_media_guid, ep_video_guid, episode_guid
        for idx in range(max(1, int(brief.get("episodes") or 1))):
            eg = episode_guid(guid, idx)
            self._episode.pop(eg, None)
            self._media.pop(ep_media_guid(eg), None)
            self._media.pop(ep_video_guid(eg), None)
        # 剧/片级的 media/video 映射必须留着（每条只有 2 项）：客户端从
        # 「继续观看」或播放器续播时只带 media_guid，映射被一起卸掉就反查
        # 不到条目，play/info 直接透传官方，客户端报「影片已被移除」。
        # 内存大头是逐集映射（一部剧 242 集 × 3 项），只卸这一层就够。
        slim = dict(brief)
        slim["lines"] = {}
        self._items[guid] = slim

    def _trim_rich(self) -> None:
        """超出 RICH_MAX 的最久未用条目卸掉分集地址。"""
        while len(self._rich) > RICH_MAX:
            self._unrich(next(reversed(self._rich)))

    def touch(self, guid: str) -> None:
        if guid in self._rich:
            self._rich.move_to_end(guid, last=False)

    @staticmethod
    def guid_of(t: OnlineTitle) -> str:
        return hashlib.md5(f"on_{t.provider}_{t.vod_id}".encode()).hexdigest()

    def _keep_richer(self, guid: str, brief: dict,
                     acl_on: bool | None = None) -> dict:
        """账号权限开启时，不允许把已有条目覆盖成「线路更少」的版本。

        TitleStore 是进程级共享的：账号 A（授权源少）搜索一次，会把账号 B
        之前搜到的多源合并卡覆盖成单源，B 的线路凭空消失。这里只在开启
        ACL 时做「不降级」保护；关闭时保持原有的覆盖行为。
        """
        if acl_on is None:
            try:
                acl_on = bool(config.get().get("acl_enabled"))
            except Exception:  # noqa: BLE001 - 配置读取失败按原行为处理
                acl_on = False
        old = self._items.get(guid)
        if not isinstance(old, dict):
            return brief
        old_v = int(old.get("merge_v") or 0)
        new_v = int(brief.get("merge_v") or 0)
        if new_v != old_v:
            # 合并规则换版本：新规则的卡直接替换旧的（旧卡可能把同名短剧的
            # 线路混进正剧）；反过来旧版本数据不能把新卡覆盖回去。
            return brief if new_v > old_v else old
        # 不分账号：分类页缓存为了省内存不带分集地址，命中缓存后返回的是
        # 无线路的条目，不能把 store 里已补好的可播条目覆盖成“不能播”。
        if old.get("lines") and not brief.get("lines"):
            return old
        # 反向的「升级」必须放行：轻量 stub 没有分集、line_names 却可能
        # 和补回的详情完全一样，下面的 ACL 同名判断会把它当降级挡掉。
        if not old.get("lines") and brief.get("lines"):
            return brief
        if not acl_on:
            return brief
        old_names = set(old.get("line_names") or [])
        new_names = set(brief.get("line_names") or [])
        if old_names and new_names and new_names <= old_names:
            # 同名线路下分集更多是「补全」而不是降级：红果等源的详情接口
            # 偶尔只回前几集（上游抖动/试看），这份短分集表一旦进 store，
            # 后面补回来的完整分集就会被这里当降级挡掉，表现正是
            # 「只能播放前面几集」。分集数变多时一律放行。
            if _episode_peak(brief) > _episode_peak(old):
                return brief
            # 线路没变多，但这次搜索可能挂上了新的「待补来源」（比如上一轮
            # Python 源被超时掐掉、这一轮补回来了）。只比线路名会把这份
            # deferred 一起丢掉，那张卡就永远补不上这个来源了。
            have = {str(v) for v in (old.get("line_sources") or {}).values()}
            known = [str(d.get("provider")) for d in (old.get("deferred") or [])
                     if isinstance(d, dict)]
            extra = [dict(d) for d in (brief.get("deferred") or [])
                     if isinstance(d, dict)
                     and str(d.get("provider") or "") not in have
                     and str(d.get("provider") or "") not in known]
            if not extra:
                return old
            richer = dict(old)
            richer["deferred"] = list(old.get("deferred") or []) + extra
            return richer
        return brief

    def _register(self, guid: str, brief: dict, acl_on: bool | None = None) -> dict:
        """注册一条 brief 及其 guid 反查表；有线路就进近期 LRU。"""
        from fake import (brief_of, media_guid, video_guid, ep_media_guid,
                          ep_video_guid, episode_guid, season_guid)
        brief = self._keep_richer(guid, brief, acl_on)
        self._items[guid] = brief
        self._season[season_guid(guid)] = guid
        self._media[media_guid(guid)] = (guid, 0)
        self._media[video_guid(guid)] = (guid, 0)
        # 没有分集的条目不建逐集反查表：800 条 × 242 集会多出几十万个
        # 字典项，而它要等 ``_online_brief`` 补回线路才有用。
        if brief.get("lines"):
            for idx in range(max(1, int(brief.get("episodes") or 1))):
                eg = episode_guid(guid, idx)
                self._episode[eg] = (guid, idx)
                self._media[ep_media_guid(eg)] = (guid, idx)
                self._media[ep_video_guid(eg)] = (guid, idx)
            self._rich[guid] = None
            # touch() 用 last=False 把最近使用的放前面，末尾才是最久未用。
            self._rich.move_to_end(guid, last=False)
        elif brief.get("is_tv"):
            # 还没补到分集的剧集（红果等源要先查详情才有线路）：至少把第 1 集
            # 的反查表建出来。客户端经常先按标题起播、再拿第 1 集 guid 起播，
            # 查不到条目就只能透传官方报「视频文件不存在」。
            eg = episode_guid(guid, 0)
            self._episode[eg] = (guid, 0)
            self._media[ep_media_guid(eg)] = (guid, 0)
            self._media[ep_video_guid(eg)] = (guid, 0)
        return brief

    def remember(self, titles: list[OnlineTitle]) -> list[dict]:
        out = []
        from fake import (brief_of, media_guid, video_guid, ep_media_guid,
                          ep_video_guid, episode_guid, season_guid)
        try:
            acl_on = bool(config.get().get("acl_enabled"))
        except Exception:  # noqa: BLE001
            acl_on = False
        for t in titles:
            guid = self.guid_of(t)
            out.append(self._register(guid, brief_of(t, guid), acl_on))
        self._trim_rich()
        if len(self._items) > self._max:
            for key in list(self._items)[: max(1, self._max // 4)]:
                self._drop(key)
        if out:
            # 搜索/虚拟库浏览到的条目顺手落盘：内存 store 重启即空，
            # 客户端缓存的卡片再点开时会反查不到 brief（详情直接报错）。
            try:
                import briefcache
                briefcache.remember(out)
            except Exception:  # noqa: BLE001 - 缓存失败不影响本次结果
                pass
        return out

    def get(self, guid: str) -> dict | None:
        self.touch(guid)
        return self._items.get(guid)

    def purge(self, predicate) -> int:
        """按条件清掉条目（源被删除/禁用后，避免旧线路继续可播）。"""
        removed = 0
        for guid, brief in list(self._items.items()):
            try:
                hit = predicate(brief)
            except Exception:  # noqa: BLE001 - 判定函数异常按不删除处理
                hit = False
            if hit:
                self._drop(guid)
                removed += 1
        return removed

    def put_brief(self, brief: dict) -> dict:
        """按 brief 自带的 guid 注册一条可播放数据。

        搜索结果用 remember()（guid 由源+vodi 派生）；虚拟媒体库的榜单条目
        用稳定的 chart guid，需要把搜源命中的线路挂到这个 guid 上，播放链
        才能照常按 guid 反查 media/episode。返回注册后的 brief。
        """
        guid = str(brief.get("guid") or "")
        if not guid:
            return brief
        out = self._register(guid, brief)
        self._trim_rich()
        if len(self._items) > self._max:
            for key in list(self._items)[: max(1, self._max // 4)]:
                self._drop(key)
        return out

    def resolve_media(self, mg: str) -> tuple[str, int] | None:
        return self._media.get(mg)

    def resolve_episode(self, eg: str) -> tuple[str, int] | None:
        return self._episode.get(eg)

    def resolve_season(self, sg: str) -> str | None:
        return self._season.get(sg)

    def count(self) -> int:
        return len(self._items)

    def _drop(self, guid: str) -> None:
        brief = self._items.pop(guid, None)
        self._rich.pop(guid, None)
        if brief is None:
            return
        from fake import (media_guid, video_guid, ep_media_guid, ep_video_guid,
                          episode_guid, season_guid)
        self._season.pop(season_guid(guid), None)
        self._media.pop(media_guid(guid), None)
        self._media.pop(video_guid(guid), None)
        for idx in range(max(1, int(brief.get("episodes") or 1))):
            eg = episode_guid(guid, idx)
            self._episode.pop(eg, None)
            self._media.pop(ep_media_guid(eg), None)
            self._media.pop(ep_video_guid(eg), None)
