#!/usr/bin/env python3
from __future__ import annotations

import base64
import hashlib
import math
import re
from datetime import date, datetime

import cms
import skipmarks

TAG = "【在线】"

TV_CARD_KEEP = (
    "guid", "video_guid", "lan", "imdb_id", "trim_id", "tv_title",
    "parent_guid", "parent_title", "title", "type", "poster",
    "is_favorite", "watched", "watched_ts", "vote_average", "media_stream",
    "release_date", "season_number", "episode_number", "air_date",
    "number_of_seasons", "number_of_episodes",
    "local_number_of_seasons", "local_number_of_episodes", "status",
    "overview", "ancestor_guid", "ancestor_name", "ancestor_category",
    "ts", "duration", "single_child_guid", "file_name", "path", "runtime",
    "media_guid", "audio_guid", "subtitle_guid", "is_watched", "logos",
    "can_play", "play_item_guid", "play_error", "posters", "backdrops",
)


def h(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


def media_guid(guid: str) -> str:
    return h("media:" + guid)


def video_guid(guid: str) -> str:
    return h("video:" + guid)


def season_guid(guid: str, season: int = 1) -> str:
    return h(f"season{season}:{guid}")


def episode_guid(guid: str, index: int) -> str:
    return h(f"ep:{guid}:{index}")


def ep_media_guid(eg: str) -> str:
    return h("media:" + eg)


def ep_video_guid(eg: str) -> str:
    return h("video:" + eg)


def poster_path(url: str) -> str:
    if not url or not url.startswith("http"):
        return ""
    token = base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
    return f"/online/{token}.jpg"


# 卡片/详情里所有图片字段都必须走本站代理：豆瓣、TMDB 等图床都有 Referer
# 防盗链，客户端直连只会拿到 403，详情页顶部背景就是一片黑。
IMAGE_FIELDS = ("poster", "backdrops", "posters", "logos")
_URL_RE = re.compile(r"https?://[^\s,\[\]\"'<>]+")
_PROXY_RE = re.compile(r"/online/[A-Za-z0-9_\-]+\.jpg")


def adopt_images(row: dict) -> dict:
    """把图片字段统一成客户端可访问的地址。

    1. 外链（豆瓣 / TMDB / 官方图床）换成 /online/<token>.jpg，由本站带
       Referer 取图，绕开防盗链；
    2. 既不是外链、也不是以 / 开头的相对路径（官方库里常见的图片 ID 或
       hash），客户端拼出来必然是 404，直接退回 CMS 海报；
    3. poster 字段本身始终是我们生成的代理地址，可作为最终兜底。
    """
    for key in IMAGE_FIELDS:
        value = row.get(key)
        if isinstance(value, str):
            if "http" not in value:
                continue
            row[key] = _URL_RE.sub(lambda m: poster_path(m.group(0)), value)
        elif isinstance(value, list):
            row[key] = [poster_path(v) if isinstance(v, str) and
                        v.startswith("http") else v for v in value]
    fallback = str(row.get("poster") or "")
    if not fallback:
        backdrops = row.get("backdrops")
        if isinstance(backdrops, str):
            # CMS 没给海报、但借到了外链剧照：取第一张反哺海报位
            # （backdrops 可能是 JSON 数组字符串，不能整段塞进 poster）。
            hit = _PROXY_RE.search(backdrops)
            if hit:
                row["poster"] = hit.group(0)
                fallback = hit.group(0)
    for key in ("backdrops", "posters"):
        value = row.get(key)
        if isinstance(value, list):
            if not any(str(v or "").strip() for v in value):
                row[key] = fallback
            continue
        text = str(value or "").strip()
        if not text:
            row[key] = fallback
        elif not text.startswith("/") and "/online/" not in text:
            row[key] = fallback
    return row


def is_tv_client(ua: str) -> bool:
    low = (ua or "").lower()
    return "com.trim.tv" in low or "trim.tv" in low


def is_browser_client(ua: str) -> bool:
    low = (ua or "").lower()
    if any(m in low for m in ("com.trim", "fnos", "okhttp", "cfnetwork",
                              "dart", "exoplayer", "ijkplayer", "mediaplayer")):
        return False
    return any(m in low for m in ("mozilla", "applewebkit", "safari",
                                  "chrome", "firefox", "edg/"))


def _date(v) -> str:
    s = str(v if v is not None else "").strip()
    if not s or s.lower() in ("0", "none", "null", "-", "nan"):
        return ""
    m = re.fullmatch(r"(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?", s)
    try:
        if m:
            return date(int(m[1]), int(m[2] or 1), int(m[3] or 1)).isoformat()
        if re.match(r"^\d{4}-\d{2}-\d{2}[T ]", s):
            return datetime.fromisoformat(s.replace("Z", "+00:00")).date().isoformat()
    except (TypeError, ValueError):
        return ""
    return ""


def normalize_card(row: dict, ua: str) -> dict:
    if not is_tv_client(ua) or not isinstance(row, dict):
        return row
    out = {k: row[k] for k in TV_CARD_KEEP if k in row}
    out["status"] = "1"
    out["release_date"] = _date(row.get("release_date", ""))
    out["air_date"] = _date(row.get("air_date", ""))
    out.setdefault("path", "")
    out.setdefault("runtime", 0)
    if not out.get("video_guid") and out.get("guid"):
        out["video_guid"] = video_guid(out["guid"])
    return out


def normalize_cards(rows: list, ua: str) -> list:
    return [normalize_card(r, ua) for r in rows] if is_tv_client(ua) else rows


def normalize_detail(obj, ua: str):
    if not is_tv_client(ua):
        return obj

    def walk(o):
        if isinstance(o, dict):
            return {k: (_date(v) if k in ("release_date", "air_date")
                        else "1" if k == "status" else walk(v))
                    for k, v in o.items()}
        if isinstance(o, list):
            return [walk(x) for x in o]
        return o

    return walk(obj)


def brief_of(t: cms.OnlineTitle, guid: str) -> dict:
    lines = {
        name: [{"title": e.title, "url": e.url, "direct": e.direct,
                "headers": e.headers} for e in eps]
        for name, eps in t.lines.items() if eps
    }
    names = cms.line_names(t)
    # 合并卡的线路来自不同源；单源卡没有映射时按 primary provider 补全。
    line_sources = dict(t.line_sources or {})
    for name in names:
        line_sources.setdefault(name, t.provider)
    first = (t.lines.get(names[0]) or []) if names else []
    first_url = first[0].url if first else ""
    return {
        "guid": guid, "provider": t.provider,
        "provider_name": t.provider_name or t.provider, "vod_id": t.vod_id,
        "title": t.title, "type_name": t.type_name, "year": t.year,
        "area": t.area, "remarks": t.remarks, "score": t.score,
        "poster": t.poster, "overview": t.overview, "actor": t.actor,
        "director": t.director, "updated": t.updated, "lines": lines,
        "is_tv": cms.is_tv(t), "episodes": cms.episode_count(t),
        "line_names": names, "line_sources": line_sources,
        # 同名合并卡里还没补线路的来源（drpy / Python / 红果）：详情或起播时
        # 由 app._expand_deferred 补进 lines，线路名带「源名称：线路名」。
        "deferred": [dict(d) for d in (t.deferred or []) if isinstance(d, dict)],
        # 合并规则版本：老规则合并出来的卡（比如把红果短剧混进同名剧集）会
        # 因为版本不同被新搜索结果直接替换，不必等用户手动清缓存。
        "merge_v": cms.MERGE_VERSION,
        "primary_ext": "mp4" if ".mp4" in first_url.lower() else "m3u8",
    }


def search_card(b: dict) -> dict:
    # 红果这类短剧和同名正剧是两部作品，列表里名字一模一样会让人以为
    # 是同一条；后缀只影响搜索列表展示（详情页/豆瓣匹配仍用原始片名）。
    note = b.get("remarks") or ("短剧" if cms.brief_kind(b) == "short" else "")
    return {
        "guid": b["guid"], "video_guid": video_guid(b["guid"]),
        "path": "", "runtime": 0, "lan": "zh-CN", "imdb_id": "", "trim_id": "",
        "tv_title": "", "parent_guid": "", "parent_title": "",
        "title": TAG + b["title"] + (f" ·{note}" if note else ""),
        "type": "TV" if b.get("is_tv") else "Movie",
        "genres": [], "poster": poster_path(b.get("poster", "")),
        "poster_width": 0, "poster_height": 0, "is_favorite": 0,
        "watched": 0, "watched_ts": 0,
        "vote_average": str(b.get("score") or "0"),
        "media_stream": {"resolutions": None, "audio_type": None,
                         "color_range_type": None},
        "release_date": b.get("year") or "", "season_number": 0,
        "episode_number": 0, "air_date": b.get("year") or "",
        "number_of_seasons": 1 if b.get("is_tv") else 0,
        "number_of_episodes": b.get("episodes", 0),
        "local_number_of_seasons": 0, "local_number_of_episodes": 0,
        "status": "在线", "overview": cms.clean_text(b.get("overview") or "")[:1000],
        "ancestor_guid": "", "ancestor_name": "🌐在线资源",
        "ancestor_category": "TV" if b.get("is_tv") else "Movie",
        "ts": 0, "duration": 0, "single_child_guid": "", "file_name": "",
    }


def detail_item(b: dict, meta: dict | None = None) -> dict:
    """在线条目详情。

    ``meta`` 是 TMDB 缓存命中的元数据（可为 None）：简介过短时替换为 TMDB
    简介，分类/主演/导演优先用 TMDB，海报与横版背景用官方图床（更清晰）。
    字段契约不变 —— ``genres`` 仍是整型数组（客户端要求），类型名并入简介。
    """
    meta = meta if isinstance(meta, dict) else {}
    ov = cms.clean_text(b.get("overview") or "")
    tm_ov = cms.clean_text(meta.get("overview") or "")
    # 源站简介常常只有一行；TMDB 中文简介更完整时才替换。豆瓣简介由
    # douban.merge 标了 overview_force（确认比现有更长）时无条件采用。
    if tm_ov and (len(ov) < 60 or meta.get("overview_force")):
        ov = tm_ov
    genres = [g.strip() for g in (meta.get("genres") or [])
              if isinstance(g, str) and g.strip()]
    cast = [c.get("name") for c in (meta.get("cast") or [])
            if isinstance(c, dict) and c.get("name")][:8]
    _remember_cast(b.get("guid"), meta)
    remember_meta(b.get("guid"), meta)
    extra = []
    category = " / ".join(genres[:6]) or b.get("type_name")
    if category:
        extra.append(f"分类：{category}")
    actor = " / ".join(cast) or b.get("actor")
    if actor:
        extra.append(f"主演：{actor}")
    director = meta.get("director") or b.get("director")
    if director:
        extra.append(f"导演：{director}")
    if b.get("updated"):
        extra.append(f"更新：{b['updated']}")
    if extra:
        ov = (ov + "\n\n" if ov else "") + "\n".join(extra)
    poster = poster_path(meta.get("poster") or b.get("poster") or "")
    backdrop = poster_path(meta.get("backdrop") or "") or poster
    vote = meta.get("vote_average") or b.get("score") or "0"
    return {
        "guid": b["guid"], "imdb_id": "", "trim_id": "", "tv_title": "",
        "parent_title": "", "title": b["title"], "logos": "",
        "poster": poster,
        "original_title": meta.get("original_title") or "",
        "backdrops": backdrop, "posters": poster,
        "poster_width": 0, "poster_height": 0,
        "vote_average": str(vote), "genres": [],
        "content_ratings": "",
        "release_date": meta.get("release_date") or b.get("year") or "",
        "runtime": int(meta.get("runtime") or 0),
        "production_countries": [b["area"]] if b.get("area") else [],
        "overview": ov, "is_favorite": 0, "is_watched": 0, "watched_ts": 0,
        "air_date": b.get("year") or "", "season_number": 0,
        # 季/集数必须与 season/list、episode/list 伪造出的结构一致，
        # 不能直接采用 TMDB 的season 数，否则客户端会去找不存在的季。
        "number_of_seasons": 1 if b.get("is_tv") else 0,
        "number_of_episodes": b.get("episodes", 0),
        "local_number_of_episodes": b.get("episodes", 0) if b.get("is_tv") else 0,
        "local_number_of_seasons": 1 if b.get("is_tv") else 0,
        # 线路还没补出来（源站超时/限流）时明确标成不可播：以前一律给 1，
        # 客户端会显示播放按钮，点下去拿到空的分集流，只表现成「点了没反应」。
        "can_play": 1 if b.get("lines") else 0,
        "type": "TV" if b.get("is_tv") else "Movie",
        "play_error": "" if b.get("lines") else "暂无在线片源", "parent_guid": "", "ancestor_guid": "",
        "ancestor_name": "🌐在线资源",
        "ancestor_category": "TV" if b.get("is_tv") else "Movie",
        "play_item_guid": b["guid"], "duration": 0, "logic_type": 0,
        "status": "在线",
        "media_stream": {"resolutions": None, "audio_type": None,
                         "color_range_type": None},
    }


def _base_item(**kw):
    row = {
        "guid": "", "lan": "zh-CN", "imdb_id": "", "trim_id": "", "tv_title": "",
        "parent_guid": "", "parent_title": "", "title": "", "type": "Episode",
        "poster": "", "poster_width": 0, "poster_height": 0, "is_favorite": 0,
        "watched": 0, "watched_ts": 0, "vote_average": "0",
        "media_stream": {"resolutions": None, "audio_type": None,
                         "color_range_type": None},
        "release_date": "", "season_number": 1, "episode_number": 0,
        "air_date": "", "number_of_seasons": 0, "number_of_episodes": 0,
        "local_number_of_seasons": 0, "local_number_of_episodes": 0,
        "status": "1", "ancestor_guid": "", "ancestor_name": "🌐在线资源",
        "ancestor_category": "TV", "ts": 0, "duration": 0,
        "single_child_guid": "", "file_name": "", "overview": "", "genres": [],
        "path": "", "runtime": 0, "subtitle_streams": [],
    }
    row.update(kw)
    return row


def season_list(b: dict, meta: dict | None = None, resume: int = 0) -> list[dict]:
    if not b.get("is_tv"):
        return []
    meta = meta if isinstance(meta, dict) else {}
    poster = poster_path(meta.get("poster") or b.get("poster", ""))
    backdrop = poster_path(meta.get("backdrop") or "") or poster
    names = b.get("line_names") or []
    eps = b["lines"].get(names[0], []) if names else []
    # 季卡上的播放按钮：有播放记录就指向看过的那一集，没有就播第一集；
    # can_play 必须给明确的 1/0，缺字段会被当成不可播而把按钮置灰。
    idx = max(0, min(int(resume or 0), len(eps) - 1)) if eps else 0
    play = episode_guid(b["guid"], idx) if eps else ""
    return [_base_item(
        guid=season_guid(b["guid"]), type="Season", title="第 1 季",
        parent_guid=b["guid"], parent_title=b["title"], tv_title=b["title"],
        season_number=1, number_of_seasons=1,
        can_play=1 if eps else 0, play_item_guid=play,
        single_child_guid=play if len(eps) == 1 else "",
        local_number_of_seasons=1,
        poster=poster, posters=poster, backdrops=backdrop,
        overview=str(meta.get("overview") or b.get("overview") or "")[:1000],
        vote_average=str(meta.get("vote_average") or b.get("score") or "0"),
        release_date=str(meta.get("release_date") or b.get("year") or ""),
        runtime=int(meta.get("runtime") or 0),
    )]


_EP_PREFIX = re.compile(
    r"^\s*(?:第\s*[\d一二三四五六七八九十百零]+\s*[集话話期]|ep?\s*\d+|s\d+e\d+)\s*[-·:：.、]?\s*",
    re.I)


def _ep_extra(title, index: int) -> str:
    """分集标题里除「第 N 集」以外还有内容的，当分集简介用。"""
    raw = str(title or "").strip()
    extra = _EP_PREFIX.sub("", raw).strip(" -·:：.、")
    if extra == str(index + 1) or extra.strip("0") == "":
        return ""
    return extra


def _episode_row(b: dict, eps: list, index: int) -> dict:
    ep = eps[index] if 0 <= index < len(eps) else {}
    eg = episode_guid(b["guid"], index)
    poster = poster_path(b.get("poster", ""))
    year = b.get("year") or ""
    total = len(eps)
    extra = _ep_extra(ep.get("title"), index)
    whole = str(b.get("overview") or "")[:600]
    if extra:
        overview = (extra + "\n\n" + whole)[:1000] if whole else extra
    elif index == 0 and whole:
        # 第一集给整部剧的简介；其余集不重复同一段（客户端会显示成一模一样）。
        overview = whole
    else:
        overview = f"第 {index + 1} 集 · 共 {total} 集"
    return _base_item(
        guid=eg, type="Episode", title=extra or f"第{index + 1}集",
        parent_guid=season_guid(b["guid"]), parent_title="第 1 季",
        tv_title=b["title"], season_number=1, episode_number=index + 1,
        number_of_seasons=1, can_play=1, play_item_guid=eg, play_error="",
        overview=overview,
        release_date=year, air_date=year,
        vote_average=str(b.get("score") or "0"),
        poster=poster, posters=poster, backdrops=poster,
        media_guid=ep_media_guid(eg), video_guid=ep_video_guid(eg),
        audio_guid="", subtitle_guid="",
    )


def episode_item(b: dict, index: int) -> dict:
    names = b.get("line_names") or []
    eps = b["lines"].get(names[0], []) if names else []
    return _episode_row(b, eps, index)


def season_item(b: dict, meta: dict | None = None, resume: int = 0) -> dict:
    rows = season_list(b, meta, resume)
    if not rows:
        return {}
    row = rows[0]
    total = len(episode_list(b))
    row["number_of_episodes"] = total
    row["local_number_of_episodes"] = total
    return row


def episode_list(b: dict) -> list[dict]:
    if not b.get("is_tv"):
        return []
    names = b.get("line_names") or []
    eps = b["lines"].get(names[0], []) if names else []
    return [_episode_row(b, eps, i) for i in range(len(eps))]


_TIERS = ((2160, "4k"), (1440, "2k"), (1080, "1080p"), (720, "720p"),
          (480, "480p"), (360, "360p"), (240, "240p"))

# 适配层只给档位标签（如红果的 x-stream-quality: 1080p / 360p）时换算成像素。
_RES_SIZES = {
    "4k": (3840, 2160), "2160p": (3840, 2160),
    "2k": (2560, 1440), "1440p": (2560, 1440),
    "1080p": (1920, 1080), "720p": (1280, 720),
    "540p": (960, 540), "480p": (854, 480),
    "360p": (640, 360), "240p": (426, 240),
}


def resolution_type(height: int) -> str:
    for value, label in _TIERS:
        if height >= value * 0.85:
            return label
    return "240p"


def _aspect_ratio(width, height) -> str:
    """按真实宽高算显示比例（竖屏短剧是 9:16，写死 16:9 会被客户端裁切）。"""
    try:
        w, h = int(width or 0), int(height or 0)
    except (TypeError, ValueError):
        return "16:9"
    if w <= 0 or h <= 0:
        return "16:9"
    divisor = math.gcd(w, h)
    return f"{w // divisor}:{h // divisor}"


def stream_list(b: dict, mg: str, vg: str, meta: dict | None = None) -> dict:
    ext = b.get("primary_ext") or "m3u8"
    wrapper = "MP4" if ext == "mp4" else "HLS"
    meta = meta if isinstance(meta, dict) else {}
    width, height, bps = 1920, 1080, 0
    resolution = "1080p"
    meta_width = int(meta.get("width") or 0)
    meta_height = int(meta.get("height") or 0)
    if (meta_width <= 0 or meta_height <= 0) and meta.get("resolution"):
        size = _RES_SIZES.get(str(meta["resolution"]).strip().lower())
        if size:
            meta_width, meta_height = size
    if meta_height > 0:
        width = meta_width or width
        height = meta_height
        resolution = resolution_type(min(width, height))
    meta_bps = int(meta.get("bandwidth") or 0)
    if meta_bps > 0:
        bps = meta_bps
    codec = str(meta.get("codec") or "").strip().lower()
    if codec in ("hevc", "h265"):
        codec_name, profile = "hevc", "Main"
    elif codec == "av1":
        codec_name, profile = "av1", "Main"
    else:
        codec_name, profile = "h264", "High"
    return {
        "files": [{
            "guid": mg, "path": f"在线/{b['title']}.{ext}",
            "file_name": b["title"] + f".{ext}", "size": 0, "timestamp": 0,
            "type": 1, "sort_num": 0, "can_play": 1, "play_error": "",
            "create_time": 0, "update_time": 0, "parent_fv_guid": "",
            "file_birth_time": 0, "progress_thumb_hash_dir": "",
        }],
        "video_streams": [{
            "media_guid": mg, "title": "", "guid": vg,
            "resolution_type": resolution, "color_range_type": "SDR",
            "codec_name": codec_name, "codec_type": "video", "color_range": "tv",
            "profile": profile, "index": 0, "width": width, "height": height,
            "coded_width": width, "coded_height": height,
            "display_aspect_ratio": _aspect_ratio(width, height),
            "pix_fmt": "yuv420p", "level": "40", "color_space": "",
            "color_transfer": "", "color_primaries": "",
            "duration": int(meta.get("duration") or 0),
            "dv_profile": 0, "refs": 1, "r_frame_rate": "25 fps",
            "avg_frame_rate": "25 fps", "bits_per_raw_sample": "8", "bps": bps,
            "progressive": 1, "bit_depth": 8, "wrapper": wrapper,
            "create_time": 0, "update_time": 0, "rotation": 0, "ext1": 0,
            "is_bluray": False,
        }],
        "audio_streams": [], "subtitle_streams": [],
    }


_LINE_BR_BASE = 90_000_000
_LINE_BR_OFFSET = 100_020
_LINE_BR_STEP = 10_001
_LINE_BR_SPAN = 800_000


def line_code(name: str) -> int:
    digest = hashlib.md5(str(name).encode("utf-8")).hexdigest()[:8]
    return _LINE_BR_BASE + _LINE_BR_OFFSET + int(digest, 16) % _LINE_BR_SPAN


def line_index(value, names: list[str]) -> int | None:
    if not names:
        return None
    raw = str(value if value is not None else "").strip()
    if not raw:
        return None
    legacy = re.fullmatch(r"L(\d+)", raw, re.I)
    if legacy:
        idx = int(legacy.group(1))
        return idx if 0 <= idx < len(names) else None
    try:
        code = int(raw)
    except ValueError:
        try:
            code = int(float(raw))
        except ValueError:
            return None
    if _LINE_BR_BASE <= code < 91_000_000:
        if code >= _LINE_BR_BASE + _LINE_BR_OFFSET:
            for i, name in enumerate(names):
                if line_code(name) == code:
                    return i
            return None
        idx = (code - _LINE_BR_BASE) // _LINE_BR_STEP
        return idx if 0 <= idx < len(names) else None
    if 0 <= code < len(names):
        return code
    return None


_LINE_LABELS = {
    "lzm3u8": "量子", "tpm3u8": "淘片", "hhm3u8": "豪华",
    "ffm3u8": "非凡", "wjm3u8": "无尽", "snm3u8": "丝诺",
    "dyttm3u8": "电影天堂", "bfzym3u8": "暴风", "360zy": "360",
}


def line_label(name: str) -> str:
    raw = str(name or "")
    mapped = _LINE_LABELS.get(raw.lower())
    if mapped:
        return mapped
    # CMS 拆出的变体线路名是「线路标识 + 空格 + 画质/音轨」，
    # 如 lzm3u8 原声 / ffm3u8 HD；先映射基础线路名，再拼回后缀。
    m = re.match(r"^([A-Za-z0-9]+)([\s\-·]+)(.+)$", raw)
    if m:
        mapped = _LINE_LABELS.get(m.group(1).lower())
        if mapped:
            return f"{mapped}{m.group(2)}{m.group(3)}"
    return raw


def line_display(b: dict, name: str) -> str:
    raw = str(name or "")
    if "：" in raw:
        prefix, _, suffix = raw.partition("：")
        return f"{prefix}：{line_label(suffix)}"
    label = line_label(raw)
    provider = str(b.get("provider_name") or b.get("provider") or "").strip()
    return f"{provider}：{label}" if provider else label


def qualities(b: dict) -> list[dict]:
    names = b.get("line_names") or []
    if len(names) < 2:
        return []
    return [{"resolution": line_display(b, name), "bitrate": line_code(name),
             "progressive": True, "is_m3u8": False} for name in names]


def stream_list_payload(b: dict, mg: str, vg: str,
                        meta: dict | None = None) -> dict:
    data = stream_list(b, mg, vg, meta)
    quals = qualities(b)
    if quals:
        data["video_streams"][0]["resolution_type"] = quals[0]["resolution"]
        data["video_streams"][0]["bps"] = quals[0]["bitrate"]
    data["qualities"] = quals
    data["cloud_storage_info"] = None
    return data


def stream_payload(b: dict, mg: str, vg: str, meta: dict | None = None,
                   line: int = 0) -> dict:
    data = stream_list(b, mg, vg, meta)
    video = data["video_streams"][0]
    quals = qualities(b)
    if quals:
        line = max(0, min(int(line or 0), len(quals) - 1))
        video["resolution_type"] = quals[line]["resolution"]
        video["bps"] = quals[line]["bitrate"]
    else:
        quals = [{
            "resolution": video["resolution_type"] or "原画",
            "bitrate": video["bps"],
            "progressive": True,
            "is_m3u8": False,
        }]
    return {
        "file_stream": data["files"][0], "video_stream": video,
        "audio_streams": [], "subtitle_streams": [],
        "qualities": quals, "cloud_storage_info": None,
    }


def _split_person_names(value) -> list:
    return [n.strip() for n in re.split(r"[/、,，;；]", str(value or ""))
            if n.strip()][:30]


_CAST_AVATAR: dict = {}
# 详情页算出来的海报/评分/简介：选集页（season/list、季详情）直接复用，
# 免得为了几张图再等一次豆瓣/源站。
_ITEM_META: dict = {}
_META_KEYS = ("poster", "backdrop", "overview", "vote_average", "runtime",
              "release_date", "cast", "avatars")


def remember_meta(guid, meta) -> None:
    if not guid or not isinstance(meta, dict):
        return
    keep = {k: meta.get(k) for k in _META_KEYS if meta.get(k)}
    if not keep:
        return
    if len(_ITEM_META) > 800:
        _ITEM_META.clear()
    _ITEM_META[str(guid)] = keep


def item_meta(guid) -> dict:
    """取详情页记下的元数据（没算过返回空 dict）。"""
    return dict(_ITEM_META.get(str(guid or "")) or {})


def _remember_cast(guid, meta) -> None:
    """记下演员名单与头像（顺序按豆瓣），person/list 直接用这份。

    客户端把 ``profile_path`` 当站内相对地址取图（官方库存的是
    ``/ee/09/xxx.webp`` 这类路径），所以头像必须换成 ``/online/`` 代理地址，
    否则豆瓣图床的防盗链会把它挡成空白头像。
    """
    if not guid or not isinstance(meta, dict):
        return
    profiles = {str(n): poster_path(u) for n, u in
                (meta.get("avatars") or {}).items() if n and u}
    actors = []
    for person in (meta.get("cast") or []):
        if not isinstance(person, dict):
            continue
        name = str(person.get("name") or "").strip()
        if not name:
            continue
        profile = profiles.get(name) or poster_path(person.get("avatar") or "")
        if profile:
            profiles.setdefault(name, profile)
        actors.append((name, profile))
    if not actors and not profiles:
        return
    if len(_CAST_AVATAR) > 800:
        _CAST_AVATAR.clear()
    _CAST_AVATAR[str(guid)] = {"actors": actors, "profiles": profiles}


def _person_row(guid: str, name: str, job: str, role: str, order: int,
                profile: str = "") -> dict:
    return {
        "item_guid": guid, "person_guid": "", "role": role, "job": job,
        "order": order, "department": "", "trim_id": "", "imdb_id": "",
        "tmdb_id": 0, "lan": "zh-CN", "name": name, "original_name": name,
        "also_know_as": "", "biography": "", "known_for_department": "",
        "profile_path": profile, "gender": 0,
    }


def person_list(b: dict, meta: dict | None = None) -> dict:
    """演职员列表：导演在前、演员在后，``profile_path`` 填 /online/ 头像。

    演员顺序优先用豆瓣的（详情页算过就命中内存，路由也可以现传 meta）；
    都拿不到才退回 brief 里的演员名字串，这时没有头像。
    """
    meta = meta if isinstance(meta, dict) else {}
    cached = _CAST_AVATAR.get(str(b.get("guid") or "")) or {}
    profiles = dict(cached.get("profiles") or {})
    for name, url in (meta.get("avatars") or {}).items():
        if name and url:
            profiles.setdefault(str(name), poster_path(url))
    actors = []
    for person in (meta.get("cast") or []):
        if isinstance(person, dict) and person.get("name"):
            name = str(person["name"]).strip()
            actors.append((name, profiles.get(name, "")))
    if not actors:
        actors = list(cached.get("actors") or [])
    if not actors:
        actors = [(n, "") for n in _split_person_names(b.get("actor") or "")]
    out = []
    order = 1
    for name in _split_person_names(b.get("director") or ""):
        out.append(_person_row(b.get("guid", ""), name, "Director", "", order,
                               profiles.get(name, "")))
        order += 1
    for name, profile in actors[:24]:
        out.append(_person_row(b.get("guid", ""), name, "Actor", "", order,
                               profile))
        order += 1
    return {"total": len(out), "list": out[:30]}


def play_info(b: dict, mg: str, vg: str, guid: str,
              meta: dict | None = None) -> dict:
    return {
        "grand_guid": "", "guid": guid, "parent_guid": "",
        "play_config": skipmarks.play_config(guid), "ts": 0,
        "type": "TV" if b.get("is_tv") else "Movie",
        "video_guid": vg, "audio_guid": "", "subtitle_guid": "",
        "media_guid": mg, "item": detail_item(b, meta),
        "direct_link_audio_index": -1,
    }


def episode_play_info(b: dict, index: int, guid: str) -> dict:
    # 跳过标记按「基础影片」存：同一部剧换集/换线路共享同一份秒数；候选键
    # 带上季 guid 与集 guid，内存索引被淘汰导致归一化失败时仍能读回。
    series = str(b.get("guid") or "")
    keys = (series, season_guid(series), guid) if series else (guid,)
    return {
        "grand_guid": "", "guid": guid,
        "parent_guid": season_guid(b["guid"]),
        "play_config": skipmarks.play_config(*keys), "ts": 0, "type": "Episode",
        "video_guid": ep_video_guid(guid), "audio_guid": "", "subtitle_guid": "",
        "media_guid": ep_media_guid(guid), "item": episode_item(b, index),
        "direct_link_audio_index": -1,
    }


def history_card(b: dict, rec: dict, meta: dict | None = None) -> dict:
    row = search_card(b)
    # 继续观看/播放历史按横幅排版：有 TMDB 横图就用横图，避免竖版海报被裁。
    backdrop = poster_path((meta or {}).get("backdrop") or "")
    if backdrop:
        row["poster"] = backdrop
        row["backdrops"] = backdrop
        row["posters"] = backdrop
    pos = int(rec.get("ts") or 0)
    row["ts"] = pos
    # 继续观看卡片的进度条读 watched_ts（与 play/info 的续播字段同一语义）。
    row["watched_ts"] = pos
    row["duration"] = int(rec.get("duration") or 0)
    row["_updated_at"] = int(rec.get("updated_at") or 0)
    return row


def play_response(mg: str, vg: str, link: str, wrapper: str = "HLS") -> dict:
    return {
        "code": 0, "msg": "", "data": {
            "audio_guid": "", "audio_index": -1, "hls_time": 6,
            "is_subtitle_external": 0, "media_guid": mg,
            "play_link": link, "subtitle_guid": "", "subtitle_index": -1,
            "subtitle_link": "", "video_guid": vg, "video_index": 0,
            "wrapper": wrapper, "non_fatal_errno": None, "video_encoder": "",
            "not_supported_resolution": "", "supported_highest_resolution": "",
        },
    }


def ok(data) -> dict:
    return {"code": 0, "msg": "", "data": data}
