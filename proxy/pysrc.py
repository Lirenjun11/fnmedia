#!/usr/bin/env python3
"""TVBox Python 源（``class Spider``）适配层。

什么样算一个 Python 源：单文件 ``.py``，里面一个 ``class Spider``，实现
``homeContent`` / ``categoryContent`` / ``detailContent`` / ``searchContent`` /
``playerContent``，各方法按 TVBox 约定返回 **JSON 字符串**。根目录的
``电影先生.py`` 就是这种写法（苹果 CMS 采集站 + Py 爬虫）。

**执行方式**：不在 uvicorn 进程里 exec。每次调用起一个一次性子进程
（``pysrc_worker.py``），超时直接 kill。原因很直白——源是第三方代码，
死循环或 ``sys.exit`` 不能把整个插件带走。代价是每次调用多 80~200ms
进程启动开销，换来的是「源崩了只崩这一条请求」。

与 drpy 源的差别：drpy 只解析规则、由我们用 httpx 抓页面；py 源自己联网
（requests 或 urllib），我们只负责把参数递进去、把 JSON 拿出来。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path

import runtime

KIND = "py"
_MAX_CODE = 800_000
_CALL_TIMEOUT = 15.0
_SEARCH_TIMEOUT = 12.0
_DETAIL_TIMEOUT = 20.0
# 同时最多 4 个子进程：20 个 py 源一起搜索时别把 NAS 打满。
_SEM = asyncio.Semaphore(4)
_WORKER = Path(__file__).resolve().parent / "pysrc_worker.py"
# 子进程的工作目录：源会往相对路径写缓存（例如 .rysp_filter_cache.json），
# 用应用根目录会被污染成「仓库里莫名多出文件」，统一丢到 state 下的临时目录。
_ROOT = Path(__file__).resolve().parent.parent
_SCRATCH = Path(os.environ.get("FNOS_MEDIA_STATE") or (_ROOT / "state")) / "pysrc"
_MARK = "@@FNMEDIA@@"
_HOST_RE = re.compile(
    r"""(?:\bHOST|\bHOST_URL|\bBASE_URL|\bhost)\s*=\s*["'](https?://[^"'\s]+)""")
_DIRECT_RE = re.compile(r"\.(?:m3u8|mp4|flv|mkv|mov|m4v)(?:$|[?#])", re.I)

# 详情小缓存：一次起播可能连续走 preset / main / 分片三条链路都问详情，
# 每次都起子进程太浪费。只缓存几十秒，源站改版不影响。
_DETAIL_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_DETAIL_TTL = 60.0
_DETAIL_MAX = 64


_SIMPLE_FNS = ("home", "category", "detail", "search", "play")
_DEF_RE = {name: re.compile(r"^\s*def\s+%s\s*\(" % name, re.M)
           for name in _SIMPLE_FNS}


def validate_code(text: str) -> str:
    """录入 / 编辑 PY 源时的静态校验（不联网、不起进程）。

    两种写法都收：TVBox 的 ``class Spider``，或参考项目那套简写
    ``home(ctx) / category(...) / detail(...) / search(...) / play(...)``。
    """
    code = str(text or "")
    if not code.strip():
        raise ValueError("源码不能为空")
    if len(code.encode("utf-8")) > _MAX_CODE:
        raise ValueError("源码超过 800 KB")
    try:
        compile(code, "<py-source>", "exec")
    except SyntaxError as exc:
        raise ValueError(f"源码语法错误：第 {exc.lineno} 行 {exc.msg}")
    if "class Spider" in code:
        return code
    if any(rx.search(code) for rx in _DEF_RE.values()):
        return code
    raise ValueError("源码需包含 class Spider，或实现 home/category/detail/search/play")


def enabled(source: dict | None) -> bool:
    if not source:
        return False
    return str(source.get("kind") or "").strip().lower() == KIND


def new_id(code: str) -> str:
    """同一份源码永远得到同一个 id，重复录入会被识别成已存在。"""
    return "py_" + hashlib.md5(str(code or "").encode("utf-8")).hexdigest()[:10]


def code_of(source: dict | None) -> str:
    return str((source or {}).get("code") or "")


def extract_host(code: str) -> str:
    """从源码里抠站点根地址（``HOST = "https://..."``）。

    只用于展示与相对图片地址补全，抠不到也不影响抓取——真正的联网由源自己
    做。所以这里是尽力而为，失败返回空串。
    """
    m = _HOST_RE.search(str(code or "")[:4000])
    if not m:
        return ""
    host = m.group(1).strip().rstrip("/")
    return host if host.startswith(("http://", "https://")) else ""


def base_url(source: dict | None) -> str:
    """相对地址（图片）补全用的根地址；没有 host 时返回空。"""
    host = str((source or {}).get("api") or "")
    if host.startswith(("http://", "https://")):
        return host.rstrip("/") + "/"
    return ""


def find_source(sid: str) -> dict | None:
    """按 id 取回完整源配置（源码只存在配置里）。"""
    import config

    for source in config.all_sources():
        if str(source.get("id") or "") == str(sid or ""):
            return source
    return None


# ------------------------------------------------------------------ 子进程调用
class PySourceError(RuntimeError):
    pass


def _parse_worker_out(raw: bytes) -> dict:
    text = raw.decode("utf-8", "replace")
    idx = text.rfind(_MARK)
    if idx < 0:
        return {"ok": False, "error": "源没有返回结果（可能被强杀或直接退出）"}
    blob = text[idx + len(_MARK):].strip().splitlines()[0] if text[idx + len(_MARK):].strip() else ""
    try:
        return json.loads(blob)
    except ValueError:
        return {"ok": False, "error": "执行器输出无法解析"}


def _scratch() -> Path:
    try:
        _SCRATCH.mkdir(parents=True, exist_ok=True)
    except OSError:
        return _ROOT
    return _SCRATCH


async def call(source: dict, method: str, *args, timeout: float = _CALL_TIMEOUT,
               extend: str = "") -> dict:
    """起一个子进程调 ``Spider.<method>``，返回 ``{"ok": bool, "data": ...}``。"""
    code = code_of(source)
    if not code:
        return {"ok": False, "error": "源文件为空"}
    payload = json.dumps({"code": code, "method": method, "args": list(args),
                          "extend": extend}, ensure_ascii=False).encode("utf-8")
    started = time.monotonic()
    async with _SEM:
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, str(_WORKER),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(_scratch()),
            )
        except (OSError, NotImplementedError) as exc:
            return {"ok": False, "error": f"无法启动 Python 执行器：{exc}"}
        try:
            out, err = await asyncio.wait_for(proc.communicate(payload),
                                              timeout=max(1.0, float(timeout)))
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await proc.wait()
            except Exception:  # noqa: BLE001 - 已在收尸
                pass
            return {"ok": False, "error": f"{method} 超时（{timeout:.0f}s）"}
        except asyncio.CancelledError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            raise
        if proc.returncode not in (0, None) and not out:
            tail = err.decode("utf-8", "replace")[-300:]
            return {"ok": False, "error": f"执行器退出码 {proc.returncode}：{tail}"}
    result = _parse_worker_out(out)
    result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    if not result.get("ok"):
        runtime.log(f"pysrc {method} failed: {str(result.get('error'))[:120]}")
    return result


def _rows(payload) -> list[dict]:
    if isinstance(payload, dict):
        rows = payload.get("list")
        if isinstance(rows, list):
            return [r for r in rows if isinstance(r, dict)]
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    return []


def _abs(base: str, url: str) -> str:
    text = str(url or "").strip()
    if not text:
        return ""
    if text.startswith(("http://", "https://")):
        return text
    if base and text.startswith("//"):
        return urllib.parse.urlsplit(base).scheme + ":" + text
    if base and not text.startswith(("data:", "magnet:", "ed2k:")):
        return urllib.parse.urljoin(base, text.lstrip("/"))
    return text


# ------------------------------------------------------------------ 对外接口
async def classes(source: dict) -> list[dict]:
    got = await call(source, "homeContent", True)
    if not got.get("ok"):
        return []
    data = got.get("data") or {}
    rows = data.get("class") if isinstance(data, dict) else None
    out = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        tid = str(row.get("type_id") or row.get("typeId") or row.get("id") or "").strip()
        name = str(row.get("type_name") or row.get("name") or "").strip()
        if tid and name:
            out.append({"id": tid, "name": name})
    return out


def titles(source: dict, rows, provider_name: str = "") -> list:
    import cms

    base = base_url(source)
    out = []
    for row in rows or []:
        vid = str(row.get("vod_id") or row.get("id") or "").strip()
        name = str(row.get("vod_name") or row.get("name") or "").strip()
        if not vid or not name:
            continue
        out.append(cms.OnlineTitle(
            provider=str(source.get("id") or ""),
            vod_id=vid,
            title=name,
            provider_name=provider_name or str(source.get("name") or "Python 源"),
            type_name=cms.clean_text(row.get("type_name") or ""),
            year=str(row.get("vod_year") or ""),
            area=str(row.get("vod_area") or ""),
            remarks=str(row.get("vod_remarks") or ""),
            score=str(row.get("vod_score") or ""),
            poster=_abs(base, row.get("vod_pic") or ""),
            overview=cms.clean_text(row.get("vod_content") or row.get("vod_blurb") or ""),
            actor=str(row.get("vod_actor") or ""),
            director=str(row.get("vod_director") or ""),
            updated=str(row.get("vod_time") or ""),
        ))
    return out


async def page(client, source: dict, tid: str, page_no: int = 1):
    """分类页：返回 ``(titles, pagecount, total)``。"""
    got = await call(source, "categoryContent", str(tid), str(page_no), True, {},
                     timeout=_CALL_TIMEOUT)
    if not got.get("ok"):
        return [], 0, 0
    data = got.get("data") or {}
    rows = _rows(data)
    if isinstance(data, dict):
        try:
            pagecount = int(data.get("pagecount") or 0)
        except (TypeError, ValueError):
            pagecount = 0
        try:
            total = int(data.get("total") or 0)
        except (TypeError, ValueError):
            total = 0
    else:
        pagecount = total = 0
    return titles(source, rows), pagecount, total


async def page_titles(client, source: dict, tid: str, page_no: int = 1) -> list:
    rows, _pagecount, _total = await page(client, source, tid, page_no)
    return rows


async def search_titles(client, source: dict, keyword: str,
                        page_no: int = 1) -> list:
    got = await call(source, "searchContent", str(keyword), False, str(page_no),
                     timeout=_SEARCH_TIMEOUT)
    if not got.get("ok"):
        return []
    rows = _rows(got.get("data"))
    return titles(source, rows, str(source.get("name") or ""))


def _lines_of(source: dict, row: dict) -> dict:
    """把 TVBox 的 ``vod_play_from`` / ``vod_play_url`` 转成本项目的线路表。"""
    import cms

    froms = str(row.get("vod_play_from") or "").strip()
    urls = str(row.get("vod_play_url") or "").strip()
    if not froms or not urls:
        return {}
    api = base_url(source) or str(source.get("api") or "")
    # TVBox py 源的分集常是内部 ID（``第01集$152491|jsm3u8|1``），保留下来，
    # 播放前由 playerContent 换真实地址（app._drpy_play_url → pysrc.play）。
    return cms.parse_play(froms, urls, api, keep_internal=True)


def drop_cache(sid: str) -> None:
    """源码改过之后，该源已缓存的详情一律作废。

    缓存键是 ``(源 id, 条目 id)``，源码换了但 id 不变，不清就会继续用旧源码
    解析出来的线路。
    """
    sid = str(sid or "")
    if not sid:
        return
    for key in [k for k in _DETAIL_CACHE if k[0] == sid]:
        _DETAIL_CACHE.pop(key, None)


async def detail(client, source: dict, vod_id: str) -> dict | None:
    """详情：``{title, cover, desc, content, lines}``，没有线路返回 None。"""
    vid = str(vod_id or "").strip()
    if not vid:
        return None
    key = (str(source.get("id") or ""), vid)
    hit = _DETAIL_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < _DETAIL_TTL:
        return hit[1]
    got = await call(source, "detailContent", [vid], timeout=_DETAIL_TIMEOUT)
    if not got.get("ok"):
        return None
    rows = _rows(got.get("data"))
    if not rows:
        return None
    row = rows[0]
    base = base_url(source)
    lines = _lines_of(source, row)
    if not lines:
        return None
    info = {
        "title": str(row.get("vod_name") or ""),
        "cover": _abs(base, row.get("vod_pic") or ""),
        "desc": str(row.get("vod_remarks") or row.get("vod_pubdate") or ""),
        "content": str(row.get("vod_content") or ""),
        "lines": lines,
    }
    if len(_DETAIL_CACHE) > _DETAIL_MAX:
        for old in list(_DETAIL_CACHE)[: _DETAIL_MAX // 4]:
            _DETAIL_CACHE.pop(old, None)
    _DETAIL_CACHE[key] = (time.monotonic(), info)
    return info


async def ensure_lines(client, store, brief: dict) -> dict:
    """给分类/搜索结果补线路（列表项只有详情，没有分集）。"""
    if not isinstance(brief, dict) or brief.get("lines"):
        return brief
    source = find_source(str(brief.get("provider") or ""))
    if not enabled(source):
        return brief
    data = await detail(client, source, str(brief.get("vod_id") or ""))
    if not data or not data.get("lines"):
        runtime.log(f"pysrc ensure: 无线路 {str(brief.get('vod_id'))[:40]}")
        return brief
    lines = {
        name: [{"title": e.title, "url": e.url, "direct": e.direct,
                "headers": e.headers} for e in eps]
        for name, eps in data["lines"].items() if eps
    }
    if not lines:
        return brief
    updated = dict(brief)
    updated["lines"] = lines
    updated["line_names"] = list(lines)
    updated["line_sources"] = {name: str(source.get("id") or "") for name in lines}
    updated["episodes"] = max(len(eps) for eps in lines.values())
    updated["is_tv"] = updated["episodes"] > 1
    first_url = lines[updated["line_names"][0]][0]["url"]
    updated["primary_ext"] = "mp4" if ".mp4" in first_url.lower() else "m3u8"
    for key, value in (("title", data.get("title")), ("poster", data.get("cover")),
                       ("overview", data.get("content"))):
        if value and (key == "title" or not updated.get(key)):
            updated[key] = str(value)
    try:
        store.put_brief(updated)
    except Exception as exc:  # noqa: BLE001 - 注册失败仍返回补好的 brief
        runtime.log(f"pysrc put_brief failed: {type(exc).__name__}")
    runtime.log(f"pysrc detail: {str(updated.get('title'))[:24]} "
                f"lines={list(lines)[:3]} eps={updated.get('episodes')}")
    return updated


async def play(source: dict, url: str, flag: str = "") -> str:
    """调 ``playerContent`` 换真实播放地址。

    返回空串表示源自己也拿不出地址（例如 ``parse=1`` 需要客户端解析器），
    调用方保持原地址并让上层报明确错误，而不是把 HTML 当清单去解析。
    """
    text = str(url or "").strip()
    if not text or _DIRECT_RE.search(text):
        return ""
    got = await call(source, "playerContent", str(flag or ""), text, None,
                     timeout=_CALL_TIMEOUT)
    if not got.get("ok"):
        return ""
    data = got.get("data") or {}
    if not isinstance(data, dict):
        return ""
    out = str(data.get("url") or data.get("playUrl") or "").strip()
    if out.startswith("//"):
        # 协议相对地址（部分源这么回）：用源站根地址补全协议。
        base = base_url(source)
        if base:
            out = urllib.parse.urlsplit(base).scheme + ":" + out
    if not out.startswith(("http://", "https://")):
        return ""
    if str(data.get("parse") or "0") in ("1", "true") and not _DIRECT_RE.search(out):
        # 需要客户端 VIP 解析器，服务端取不到直链。
        runtime.log("pysrc play: 源要求客户端解析（parse=1），无法直出")
        return ""
    return out


async def probe(client, source: dict) -> dict:
    """录入时校验：源码能跑、首页能拿到分类或列表。"""
    out = {"ok": False, "message": "", "title": "", "classes": 0}
    code = code_of(source)
    if not code:
        out["message"] = "源文件为空"
        return out
    if "class Spider" not in code:
        out["message"] = "源码里没有 class Spider（不是 TVBox Python 源）"
        return out
    rows = await classes(source)
    out["classes"] = len(rows)
    if rows:
        out["ok"] = True
        out["title"] = str(source.get("name") or "")
        return out
    # 分类抓不到时看首页列表能不能出内容（有的源 homeContent 只给 recommend）。
    got = await call(source, "homeVideoContent", timeout=_CALL_TIMEOUT)
    if got.get("ok") and _rows(got.get("data")):
        out["ok"] = True
        out["message"] = "首页能出内容，但没抓到分类"
        return out
    if not got.get("ok"):
        out["message"] = str(got.get("error") or "源执行失败")[:200]
    else:
        out["message"] = "源能执行，但首页既没分类也没内容"
    return out
