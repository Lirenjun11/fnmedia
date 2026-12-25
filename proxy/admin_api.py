#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import urllib.parse
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

import acl
import briefcache
import cms
import catalog
import charts
import config
import danmaku
import drpy
import hls
import hongguo
import hotupdate
import playcache
import pysrc
import runtime
import subscription
import tmdb
import upcheck
import vlib

router = APIRouter(prefix="/v/api/ext")
COOKIE = "fnos_media_admin"


def guard(request: Request) -> None:
    token = config.token()
    if (request.headers.get("x-admin-token") != token
            and request.cookies.get(COOKIE) != token):
        raise HTTPException(status_code=401, detail="未授权：请重新打开管理页")


def ok(data) -> dict:
    return {"code": 0, "msg": "", "data": data}


def fail(msg: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"code": -1, "msg": msg, "data": None}, status_code=status)


async def body_json(request: Request) -> dict:
    try:
        raw = await request.body()
        value = json.loads(raw or b"{}")
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


# ---------------------------------------------------------------- NAS 文件选择
# 管理页在浏览器里跑，原生 <input type="file"> 只能选本机文件；JS / PY 源文件
# 常常放在 NAS 共享目录里，所以由服务端（root）列目录 / 读文本。只允许存储卷
# 根目录下的文件，且读取只开放源码文本扩展名与 400 KB 上限。
_FS_DEFAULT_ROOTS = tuple(
    [f"/vol{i}" for i in range(1, 10)]
    + [f"/volume{i}" for i in range(1, 10)]
    + ["/home", "/mnt", "/media"]
)
_FS_EXTS = {
    "js": {".js", ".mjs", ".txt"},
    "py": {".py", ".txt"},
    "all": {".js", ".mjs", ".py", ".txt"},
}
_FS_MAX_BYTES = 400_000
_FS_MAX_ENTRIES = 2000


def _fs_roots() -> list[Path]:
    """可浏览的 NAS 存储卷根目录（测试可用 FNOS_FS_ROOTS 覆盖）。"""
    override = os.environ.get("FNOS_FS_ROOTS", "")
    raw = ([p.strip() for p in override.split(os.pathsep) if p.strip()]
           if override else list(_FS_DEFAULT_ROOTS))
    roots: list[Path] = []
    seen: set[str] = set()
    for item in raw:
        try:
            p = Path(item).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        key = str(p)
        if key in seen or not p.is_dir():
            continue
        seen.add(key)
        roots.append(p)
    return roots


def _fs_exts(kind: str) -> set[str]:
    return _FS_EXTS.get(str(kind or "").lower(), _FS_EXTS["all"])


def _fs_inside(path: Path, roots: list[Path]) -> bool:
    return any(path == root or root in path.parents for root in roots)


def _fs_resolve(raw: str, roots: list[Path] | None = None) -> Path:
    roots = roots if roots is not None else _fs_roots()
    if not roots:
        raise HTTPException(status_code=404, detail="未发现可浏览的 NAS 存储卷")
    text = str(raw or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="缺少路径")
    try:
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            raise HTTPException(status_code=400, detail="路径必须是绝对路径")
        resolved = candidate.resolve(strict=True)
    except HTTPException:
        raise
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(status_code=404, detail="路径不存在")
    if not _fs_inside(resolved, roots):
        raise HTTPException(status_code=403, detail="只能选择 NAS 存储卷内的文件")
    return resolved


@router.get("/nas/list")
async def nas_list(request: Request):
    """列出 NAS 存储卷目录（管理员）；kind=js / py 过滤文件后缀。"""
    guard(request)
    roots = _fs_roots()
    if not roots:
        return fail("未发现可浏览的 NAS 存储卷（/vol1 等）", 404)
    raw = str(request.query_params.get("path") or "").strip()
    exts = _fs_exts(str(request.query_params.get("kind") or "all"))
    if not raw:
        entries = []
        for root in roots:
            try:
                mtime = int(root.stat().st_mtime)
            except OSError:
                mtime = 0
            entries.append({"name": str(root), "path": str(root), "is_dir": True,
                            "size": 0, "mtime": mtime})
        return ok({"path": "", "parent": "", "roots": [str(r) for r in roots],
                   "entries": entries, "truncated": False})
    try:
        path = _fs_resolve(raw, roots)
    except HTTPException as exc:
        return fail(str(exc.detail), exc.status_code)
    if not path.is_dir():
        return fail("该路径不是目录")

    def _key(p: Path):
        try:
            is_dir = p.is_dir()
        except OSError:
            is_dir = False
        return (not is_dir, p.name.lower())

    try:
        children = sorted(path.iterdir(), key=_key)
    except OSError as exc:
        return fail(f"无法读取目录：{exc.strerror or exc}")
    entries = []
    truncated = False
    for child in children:
        if child.name.startswith("."):
            continue
        try:
            resolved = child.resolve(strict=True)
            if not _fs_inside(resolved, roots):
                continue
            is_dir = resolved.is_dir()
            if not is_dir and resolved.suffix.lower() not in exts:
                continue
            if len(entries) >= _FS_MAX_ENTRIES:
                truncated = True
                break
            st = resolved.stat()
            entries.append({
                "name": child.name, "path": str(resolved), "is_dir": is_dir,
                "size": 0 if is_dir else int(st.st_size),
                "mtime": int(st.st_mtime),
            })
        except (OSError, RuntimeError):
            continue
    parent = "" if path in roots else str(path.parent)
    return ok({"path": str(path), "parent": parent,
               "roots": [str(r) for r in roots],
               "entries": entries, "truncated": truncated})


@router.get("/nas/read")
async def nas_read(request: Request):
    """读取 NAS 上的 JS / PY / TXT 源文件文本（管理员，上限 400 KB）。"""
    guard(request)
    raw = str(request.query_params.get("path") or "").strip()
    if not raw:
        return fail("缺少文件路径")
    try:
        path = _fs_resolve(raw)
    except HTTPException as exc:
        return fail(str(exc.detail), exc.status_code)
    if not path.is_file():
        return fail("该路径不是文件")
    if path.suffix.lower() not in _FS_EXTS["all"]:
        return fail("只支持 .js / .mjs / .py / .txt 文件")
    try:
        size = path.stat().st_size
    except OSError as exc:
        return fail(f"无法读取文件：{exc.strerror or exc}")
    if size > _FS_MAX_BYTES:
        return fail(f"文件过大（{max(1, round(size / 1024))} KB，上限 400 KB）")
    try:
        data = path.read_bytes()
    except OSError as exc:
        return fail(f"无法读取文件：{exc.strerror or exc}")
    if len(data) > _FS_MAX_BYTES:
        return fail("文件过大（上限 400 KB）")
    text: str | None = None
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return fail("文件不是 UTF-8 / GBK 文本，无法载入")
    if not text.strip():
        return fail("文件内容为空")
    return ok({"name": path.name, "path": str(path),
               "size": len(data), "text": text})


def _version() -> str:
    try:
        version_file = Path(__file__).resolve().parent.parent / "VERSION"
        return version_file.read_text(encoding="utf-8").strip() or "0.0.2.25"
    except OSError:
        return "0.0.2.25"


def _public_config() -> dict:
    cfg = config.get()
    cfg.pop("admin_token", None)
    # 旧版本留下的设备绑定对本机之外无意义，导出时一并剥掉。
    cfg.pop("acl_devices", None)
    return cfg


def _acl_summary() -> dict:
    ident = acl.current()
    grant = (config.get().get("acl_grants") or {}).get(ident.uid) or {}
    return {
        "enabled": acl.enabled(),
        "known": ident.known,
        "uid": ident.uid,
        "name": ident.name,
        "via": ident.via,
        "reason": ident.reason,
        "libs": len(grant.get("libs") or []),
        "sources": len(grant.get("sources") or []),
        "sources_total": len(config.enabled_sources()),
    }


async def _import_subscription_scripts(obj, base: str = "",
                                        known_urls: set[str] | None = None
                                        ) -> tuple[list[dict], int]:
    """把订阅里的远程脚本源（type=3 的 .py / drpy 规则）下载下来导入。

    默认**停用**：脚本是第三方代码，订阅作者换了内容我们也不知道，
    让用户在「片源配置」里确认来源后自己启用。返回 (源列表, 失败数)。

    已导入过的（按 ``script_url`` 记）直接跳过，所以重复拉取会渐进补齐
    剩下的脚本，而不是每次都在前 30 个上打转。
    """
    known = {str(u).lower() for u in (known_urls or set())}
    all_cands = subscription.script_sites(obj, base)
    cands = [c for c in all_cands if c["url"].lower() not in known][:30]
    if not cands:
        return [], 0
    sem = asyncio.Semaphore(4)
    failed = 0

    async def one(cand: dict) -> dict | None:
        nonlocal failed
        async with sem:
            try:
                text = await subscription.fetch(cand["url"], timeout=6.0,
                                                max_bytes=800 * 1024)
            except Exception as exc:  # noqa: BLE001 - 单个脚本失败不影响整份订阅
                failed += 1
                runtime.log(f"subscription script failed: {cand['url']} {exc}")
                return None
        if cand["kind"] == "py":
            try:
                pysrc.validate_code(text)
            except ValueError as exc:
                failed += 1
                runtime.log(f"subscription py rejected: {cand['url']} {exc}")
                return None
            sid = pysrc.new_id(text)
            host = pysrc.extract_host(text)
            return {
                "id": sid, "name": cand["name"][:60],
                "api": host or cand["url"], "detail": host,
                "kind": pysrc.KIND, "code": text,
                "script_url": cand["url"],
                "from": "subscription", "enabled": False,
            }
        try:
            rule = drpy.parse_rule(text)
        except drpy.JsRuleError as exc:
            failed += 1
            runtime.log(f"subscription js rejected: {cand['url']} {exc}")
            return None
        host = drpy._host(rule, {})
        return {
            "id": drpy.new_id(host, str(rule.get("title") or "")),
            "name": str(rule.get("title") or cand["name"])[:60],
            "api": host or cand["url"], "kind": drpy.KIND, "rule": text,
            "script_url": cand["url"],
            "from": "subscription", "enabled": False,
        }

    rows = await asyncio.gather(*(one(c) for c in cands))
    out, seen = [], set()
    for row in rows:
        if not row or row["id"] in seen:
            continue
        seen.add(row["id"])
        out.append(row)
    return out, failed

async def fetch_and_apply(url: str | None = None,
                          text: str | None = None) -> dict:
    cfg = config.get()
    source_url = (url or cfg.get("subscription_url") or "").strip()
    if text is None:
        if not source_url:
            raise ValueError("未配置订阅地址")
        text = await subscription.fetch(source_url)
    obj = subscription.decode_payload(text)
    items, report = subscription.normalize(obj)
    for item in items:
        item["enabled"] = not item.get("adult")
        item["from"] = "subscription"
    known = {s.get("script_url") for s in cfg.get("sources", []) if s.get("script_url")}
    scripts, script_failed = await _import_subscription_scripts(obj, source_url, known)
    if scripts:
        items.extend(scripts)
        report["scripts"] = len(scripts)
    if script_failed:
        report["skipped_reasons"]["远程脚本下载或校验失败"] = script_failed
    manual = [dict(s) for s in cfg.get("sources", [])
              if s.get("from") == "manual"]
    merged, stats = subscription.merge_all(items, manual)
    cfg["sources"] = merged
    cfg["config_text"] = json.dumps(obj, ensure_ascii=False, indent=2)
    cfg["last_update"] = int(time.time())
    if source_url:
        cfg["subscription_url"] = source_url
    config.save(cfg)
    enabled_count = sum(1 for item in items if item.get("enabled"))
    return {**report, **stats, "enabled": enabled_count, "url": source_url}


@router.get("/update/check")
async def update_check(request: Request):
    guard(request)
    result = await upcheck.check(
        config.get().get("update_repo"), _version(),
        force=request.query_params.get("force") == "1")
    return ok(result)


@router.get("/update/status")
async def update_status(request: Request):
    """热更新进度：下载中 / 安装中 / 完成 / 失败（重启后从落盘状态恢复）。"""
    return ok(hotupdate.status())


@router.post("/update/apply")
async def update_apply(request: Request):
    """下载 release 的 FPK 安装包并自动热更新；立即返回，前端轮询 status。"""
    guard(request)
    body = await body_json(request)
    if body.get("confirm") is not True:
        return fail("需要在管理页确认后才能执行更新", 403)
    result = await upcheck.check(
        config.get().get("update_repo"), _version(), force=True)
    if result.get("error"):
        return fail("暂时无法获取更新信息，请稍后重试")
    if not result.get("has_update"):
        return fail("当前已是最新版本，无需更新")
    if not result.get("pkg"):
        return fail("该版本未提供安装包，请前往发布页下载")
    try:
        started = await hotupdate.start_update(result)
    except hotupdate.HotUpdateError as exc:
        return fail(str(exc))
    return ok(started)


@router.get("/bootstrap")
async def bootstrap(request: Request):
    cfg = _public_config()
    # 规则 / 源码正文可达数百 KB，列表里只给元数据；编辑时再按 id 单独取。
    sources = [{k: v for k, v in s.items() if k not in ("rule", "code")}
               for s in config.all_sources()]
    enabled = [s for s in sources if s.get("enabled")]
    return ok({
        "version": _version(),
        "uptime": round(time.time() - runtime.STARTED_AT, 1),
        "online_enabled": bool(enabled),
        "sources_total": len(sources),
        "sources_enabled": len(enabled),
        "titles_cached": request.app.state.store.count(),
        "last_update": cfg.get("last_update", 0),
        "config": cfg,
        "sources": sources,
        "vlib": vlib_status(),
        "acl": _acl_summary(),
    })


@router.patch("/config")
async def patch_config(request: Request):
    guard(request)
    body = await body_json(request)
    result = config.patch(body)
    # 片源映射变更后立即后台重建路由，不必等 6 小时定时刷新；
    # 失败保留旧路由，不阻塞管理页保存。
    if any(k in body for k in ("vlib_sources", "vlib_categories",
                              "vlib_class_ids", "vlib_split")):
        asyncio.create_task(catalog.catalog.refresh_routes(
            request.app.state.src,
            vlib.mapped_sources() or config.enabled_sources(),
            split=vlib.split_by_source()))
    # 弹幕开关/端口一改就让组件跟上：关掉立刻停进程，打开按需拉起，
    # 不用等扩展重启（用户在管理页勾完就该生效）。
    if any(k in body for k in ("danmaku_enabled", "danmaku_autostart",
                               "danmaku_api_base", "danmaku_port")):
        asyncio.create_task(apply_danmaku(result))
    return ok({"config": {k: v for k, v in result.items()
                          if k != "admin_token"}})


async def apply_danmaku(cfg: dict) -> None:
    """把弹幕配置落到进程：总开关关 → 停；开 + 自启 → 懒启动。"""
    try:
        if not cfg.get("danmaku_enabled"):
            await asyncio.to_thread(danmaku.stop)
            return
        if not cfg.get("danmaku_autostart", True):
            return
        if danmaku.external() or danmaku.installed():
            await danmaku.ensure_running()
    except Exception as exc:  # noqa: BLE001 - 后台任务不影响保存结果
        runtime.log(f"danmaku apply failed: {type(exc).__name__}: {exc}")


@router.post("/sources/hongguo")
async def add_hongguo_source(request: Request):
    """录入一个自托管的红果服务（hongguo-web）作为片源。

    只认 `/health` 自报 `service=hongguo-web` 的地址，避免把任意网址当成源；
    录入后它和普通片源一样参与搜索、详情、播放、账号授权与虚拟库源映射。
    ``remote`` 可选：hongguo-web 里的数据源 id（红果/七猫/西饭…），带上后
    该条目固定使用那个数据源；同一个部署可以录多条，各算一个独立片源。
    """
    guard(request)
    body = await body_json(request)
    url = str(body.get("api") or body.get("url") or "").strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        return fail("地址必须以 http(s) 开头")
    token = str(body.get("token") or "").strip()[:200]
    remote = str(body.get("remote") or "").strip()[:60]
    candidate = {
        "id": hongguo.new_id(url, remote),
        "name": str(body.get("name") or "").strip()[:60],
        "api": url,
        "kind": hongguo.KIND,
        "token": token,
        "detail": url,
        "from": "manual",
        "enabled": bool(body.get("enabled", True)),
    }
    if remote:
        candidate["remote"] = remote
    cfg = config.get()
    if any(s.get("id") == candidate["id"] for s in cfg["sources"]):
        return fail("该地址已录入" if not remote
                    else f"该服务的数据源 {remote} 已录入")
    probe = await hongguo.probe(request.app.state.src, candidate)
    if not probe.get("ok"):
        return fail(probe.get("message") or "连不上该红果服务")
    if not candidate["name"]:
        host = urllib.parse.urlparse(url).netloc or "hongguo"
        name = ""
        if remote:
            for row in await hongguo.remote_sources(request.app.state.src,
                                                    candidate):
                if row["id"] == remote:
                    name = row["name"]
                    break
        candidate["name"] = name or (f"红果·{remote}" if remote
                                     else f"红果（{host}）")
    if probe.get("version"):
        candidate["version"] = probe["version"]
    cfg["sources"].append(candidate)
    config.save(cfg)
    runtime.log(f"hongguo source added: {candidate['name']} "
                f"remote={remote or '-'} "
                f"v{probe.get('version') or '?'} active={probe.get('active') or '?'}")
    return ok({"source": candidate, "probe": probe})


@router.get("/sources/hongguo/remote")
async def list_hongguo_remote(request: Request):
    """列出 hongguo-web 里的数据源，供录入页选择要接入哪一个。"""
    guard(request)
    url = request.query_params.get("url", "").strip().rstrip("/")
    token = request.query_params.get("token", "").strip()[:200]
    if not url.startswith(("http://", "https://")):
        return fail("地址必须以 http(s) 开头")
    probe_src = {"api": url, "token": token}
    health = await hongguo.probe(request.app.state.src, probe_src)
    if not health.get("ok"):
        return fail(health.get("message") or "连不上该红果服务")
    rows = await hongguo.remote_sources(request.app.state.src, probe_src)
    return ok({"health": health, "sources": rows})


@router.post("/sources/drpy")
async def add_drpy_source(request: Request):
    """录入一个 drpy2 单文件源（``var rule = {...}`` 的 ``.js``）。

    只解析规则里的对象字面量，再用 selectolax 执行选择器，不引入 Node、也不
    执行 ``lazy`` 里的 JS：播放地址走内置的通用播放页解析。磁力站（链接是
    ``magnet:`` 的源）可以直接录入，但播放会明确提示不支持。
    """
    guard(request)
    body = await body_json(request)
    rule_text = str(body.get("rule") or body.get("js") or "").strip()
    if not rule_text:
        return fail("请粘贴 .js 源内容（var rule = {...}）")
    if len(rule_text) > 400_000:
        return fail("规则文件过大")
    try:
        rule = drpy.parse_rule(rule_text)
    except drpy.JsRuleError as exc:
        return fail(f"规则解析失败：{exc}")
    host = drpy._host(rule, {})
    if not host.startswith(("http://", "https://")):
        return fail("规则里的 host 不合法")
    candidate = {
        "id": drpy.new_id(host, str(rule.get("title") or "")),
        "name": str(body.get("name") or rule.get("title") or "").strip()[:60],
        "api": host,
        "kind": drpy.KIND,
        "rule": rule_text,
        "detail": host,
        "from": "manual",
        "enabled": bool(body.get("enabled", True)),
    }
    cfg = config.get()
    if any(s.get("id") == candidate["id"] for s in cfg["sources"]):
        return fail("该 JS 源已录入")
    probe = await drpy.probe(request.app.state.src, candidate)
    if not probe.get("ok"):
        return fail(probe.get("message") or "该规则对应的站点打不开")
    cfg["sources"].append(candidate)
    config.save(cfg)
    runtime.log(f"drpy source added: {candidate['name']} "
                f"host={host} classes={probe.get('classes')}")
    return ok({"source": {k: v for k, v in candidate.items() if k != "rule"},
               "probe": probe})


@router.post("/sources/py")
async def add_py_source(request: Request):
    """录入一个 TVBox Python 源（``class Spider`` 的 ``.py`` 单文件）。

    源码整段存进配置，调用时起一次性子进程执行（超时直接 kill），不把第三方
    代码跑在服务进程里。方法返回值按 TVBox 约定解析成分类 / 列表 / 详情 /
    播放地址，接入方式与 drpy 源一致。
    """
    guard(request)
    body = await body_json(request)
    code = str(body.get("code") or body.get("py") or "")
    try:
        pysrc.validate_code(code)
    except ValueError as exc:
        return fail(str(exc))
    sid = pysrc.new_id(code)
    host = pysrc.extract_host(code)
    candidate = {
        "id": sid,
        "name": str(body.get("name") or "").strip()[:60]
        or (f"Python 源（{urllib.parse.urlparse(host).netloc}）" if host
            else "Python 源"),
        "api": host or f"pysrc://{sid}",
        "kind": pysrc.KIND,
        "code": code,
        "detail": host,
        "from": "manual",
        "enabled": bool(body.get("enabled", True)),
    }
    cfg = config.get()
    if any(s.get("id") == sid for s in cfg["sources"]):
        return fail("该 Python 源已录入")
    probe = await pysrc.probe(request.app.state.src, candidate)
    if not probe.get("ok"):
        return fail(probe.get("message") or "源执行失败，拿不到分类或列表")
    cfg["sources"].append(candidate)
    config.save(cfg)
    runtime.log(f"pysrc added: {candidate['name']} classes={probe.get('classes')}")
    return ok({"source": {k: v for k, v in candidate.items() if k != "code"},
               "probe": probe})


@router.post("/sources")
async def add_source(request: Request):
    guard(request)
    body = await body_json(request)
    api = subscription.unwrap_proxy(str(body.get("api") or "").strip())
    name = str(body.get("name") or "").strip()[:60]
    if not api.startswith(("http://", "https://")):
        return fail("接口地址必须以 http(s) 开头")
    candidates, _ = subscription.normalize(
        {"sources": [{
            "name": name, "api": api,
            "_key": str(body.get("key") or "").strip(),
            "detail": str(body.get("detail") or "").strip(),
        }]}, origin="manual")
    if not candidates:
        return fail("不是可识别的苹果 CMS 采集接口")
    cfg = config.get()
    if any(s.get("id") == candidates[0]["id"] for s in cfg["sources"]):
        return fail("该接口已存在")
    item = candidates[0]
    item["enabled"] = bool(body.get("enabled", False))
    cfg["sources"].append(item)
    config.save(cfg)
    return ok({"source": item})


@router.get("/sources/{sid}/content")
async def source_content(sid: str, request: Request):
    """取单个源的正文：drpy 的规则或 py 的源码（列表接口不返回它们）。"""
    guard(request)
    src = next((s for s in config.all_sources() if s.get("id") == sid), None)
    if not src:
        return fail("源不存在", 404)
    kind = str(src.get("kind") or "maccms")
    text = ""
    if kind == drpy.KIND:
        text = str(src.get("rule") or "")
    elif kind == pysrc.KIND:
        text = str(src.get("code") or "")
    return ok({"kind": kind, "text": text})


@router.patch("/sources/{sid}")
async def update_source(sid: str, request: Request):
    guard(request)
    body = await body_json(request)
    cfg = config.get()
    for item in cfg["sources"]:
        if item.get("id") != sid:
            continue
        kind = str(item.get("kind") or "")
        for key in ("name", "key"):
            if key in body:
                item[key] = str(body[key]).strip()[:200]
        # drpy / py 源的 api 是从规则或源码里推出来的（展示 + 相对图片补全用），
        # 不接受手工覆盖，否则卡片上会显示一个和真实站点无关的地址。
        if kind not in (drpy.KIND, pysrc.KIND):
            if "api" in body:
                item["api"] = subscription.unwrap_proxy(str(body["api"]).strip())
            if "detail" in body:
                item["detail"] = str(body["detail"]).strip()[:200]
        if kind == drpy.KIND and "rule" in body:
            rule_text = str(body.get("rule") or "").strip()
            if not rule_text:
                return fail("规则内容不能为空")
            if len(rule_text) > 400_000:
                return fail("规则超过 400 KB")
            try:
                rule = drpy.parse_rule(rule_text)
            except drpy.JsRuleError as exc:
                return fail(f"规则解析失败：{exc}")
            item["rule"] = rule_text
            host = drpy._host(rule, {})
            if host:
                item["api"] = host
            if not str(item.get("name") or "").strip():
                item["name"] = str(rule.get("title") or "")[:60]
        elif kind == pysrc.KIND and "code" in body:
            code = str(body.get("code") or "")
            try:
                pysrc.validate_code(code)
            except ValueError as exc:
                return fail(str(exc))
            item["code"] = code
            host = pysrc.extract_host(code)
            if host:
                item["api"] = host
            # 旧源码解析出来的详情线路不能再复用
            pysrc.drop_cache(sid)
        if "enabled" in body:
            item["enabled"] = bool(body["enabled"])
        config.save(cfg)
        # 规则 / 源码正文不回传（几百 KB），前端保存后走 refresh 拿列表。
        return ok({"source": {k: v for k, v in item.items() if k not in ("rule", "code")}})
    return fail("源不存在", 404)


@router.delete("/sources/{sid}")
async def delete_source(sid: str, request: Request):
    guard(request)
    cfg = config.get()
    left = [s for s in cfg["sources"] if s.get("id") != sid]
    if len(left) == len(cfg["sources"]):
        return fail("源不存在", 404)
    cfg["sources"] = left
    config.save(cfg)
    # 源被删除后配置里已没有这个 id，播放链无法再判断它失效，只能在这里清。
    try:
        vlib.purge_provider(request.app.state.store, sid)
    except Exception as exc:  # noqa: BLE001 - 清理失败不影响删除本身
        runtime.log(f"purge provider failed: {type(exc).__name__}")
    return ok({"deleted": sid})


@router.post("/sources/batch")
async def batch_sources(request: Request):
    guard(request)
    body = await body_json(request)
    action = body.get("action")
    ids = set(body.get("ids") or [])
    if action not in ("enable", "disable", "delete"):
        return fail("未知批量操作")
    if not ids:
        return fail("请先选择视频源")
    cfg = config.get()
    before = len(cfg["sources"])
    if action == "delete":
        cfg["sources"] = [s for s in cfg["sources"] if s.get("id") not in ids]
        changed = before - len(cfg["sources"])
    else:
        changed = 0
        wanted = action == "enable"
        for item in cfg["sources"]:
            if item.get("id") in ids and bool(item.get("enabled")) != wanted:
                item["enabled"] = wanted
                changed += 1
    config.save(cfg)
    return ok({"changed": changed, "action": action,
               "total": len(cfg["sources"])})


PROBE_BUDGET = 12.0
PROBE_CONCURRENCY = 4
PROBE_SOURCE_TIMEOUT = 3.0


@router.post("/sources/probe")
async def probe_sources(request: Request):
    guard(request)
    body = await body_json(request)
    ids = set(body.get("ids") or [])
    keyword = str(body.get("keyword") or "").strip()[:40]
    if not keyword:
        return fail("请输入检测关键词")
    pool = config.all_sources()
    sources = [s for s in pool if s.get("id") in ids] if ids else pool
    if not sources:
        return ok({"results": [], "total": 0, "done": 0, "timed_out": 0,
                   "budget_ms": int(PROBE_BUDGET * 1000), "elapsed_ms": 0})
    sem = asyncio.Semaphore(PROBE_CONCURRENCY)
    started = time.monotonic()
    deadline = started + PROBE_BUDGET

    async def one(source):
        t0 = time.monotonic()
        async with sem:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {"id": source["id"], "ok": False, "count": 0,
                        "timed_out": True}
            try:
                found = await cms.search_source(
                    request.app.state.src, source, keyword,
                    timeout=min(PROBE_SOURCE_TIMEOUT, remaining))
                return {"id": source["id"], "ok": bool(found),
                        "count": len(found),
                        "elapsed_ms": int((time.monotonic() - t0) * 1000)}
            except Exception as exc:  
                return {"id": source["id"], "ok": False, "count": 0,
                        "error": type(exc).__name__}

    tasks = [asyncio.create_task(one(s)) for s in sources]
    done, pending = await asyncio.wait(tasks, timeout=PROBE_BUDGET)
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    results = [task.result() for task in done
               if not task.cancelled() and task.exception() is None]
    return ok({"results": results, "total": len(sources),
               "done": len(results), "timed_out": len(pending),
               "budget_ms": int(PROBE_BUDGET * 1000),
               "elapsed_ms": int((time.monotonic() - started) * 1000)})


@router.post("/sources/{sid}/test")
async def test_source(sid: str, request: Request):
    guard(request)
    source = next((s for s in config.all_sources() if s.get("id") == sid), None)
    if not source:
        return fail("源不存在", 404)
    started = time.monotonic()
    if hongguo.enabled(source):
        # 红果源用 /health 判活；拿关键词去搜反而会把「服务正常但没这片」误判成不可用。
        probe = await hongguo.probe(request.app.state.src, source)
        return ok({"ok": bool(probe.get("ok")), "count": 0,
                   "elapsed_ms": int((time.monotonic() - started) * 1000),
                   "error": None if probe.get("ok") else probe.get("message")})
    try:
        found = await cms.search_source(request.app.state.src, source, "测试", timeout=3.0)
        return ok({"ok": bool(found), "count": len(found),
                   "elapsed_ms": int((time.monotonic() - started) * 1000)})
    except Exception as exc:  
        return ok({"ok": False, "count": 0, "error": type(exc).__name__})


@router.post("/subscriptions/fetch")
async def fetch_subscription(request: Request):
    guard(request)
    body = await body_json(request)
    try:
        result = await fetch_and_apply(url=body.get("url"), text=body.get("text"))
    except Exception as exc:  
        return fail(f"订阅拉取失败：{exc}", 502)
    runtime.log(f"subscription fetched: {result['enabled']} sources from {result['url'] or 'text'}")
    return ok(result)


@router.patch("/subscriptions/settings")
async def subscription_settings(request: Request):
    guard(request)
    body = await body_json(request)
    cfg = config.get()
    for key in ("subscription_url", "auto_update", "update_interval_hours"):
        if key in body:
            cfg[key] = body[key]
    config.save(cfg)
    return ok({k: cfg[k] for k in ("subscription_url", "auto_update",
                                   "update_interval_hours", "last_update")})


@router.post("/subscriptions/content")
async def save_subscription_content(request: Request):
    guard(request)
    body = await body_json(request)
    text = str(body.get("text") or "").strip()
    if not text:
        return fail("配置内容为空")
    try:
        result = await fetch_and_apply(text=text)
    except Exception as exc:  
        return fail(f"配置解析失败：{exc}", 400)
    runtime.log(f"subscription content applied: {result['enabled']} sources")
    return ok(result)


@router.post("/subscriptions/preview")
async def preview_subscription(request: Request):
    guard(request)
    body = await body_json(request)
    text = str(body.get("text") or "").strip()
    url = str(body.get("url") or "").strip()
    try:
        if not text and url:
            text = await subscription.fetch(url)
        obj = subscription.decode_payload(text)
        items, report = subscription.normalize(obj)
    except Exception as exc:  
        return fail(f"订阅解析失败：{exc}", 502)
    return ok({"candidates": items, "report": report, "url": url})


@router.post("/subscriptions/apply")
async def apply_subscription(request: Request):
    guard(request)
    body = await body_json(request)
    candidates = body.get("candidates") or []
    enabled_ids = set(body.get("enabled_ids") or [])
    url = str(body.get("url") or "").strip()
    if not isinstance(candidates, list):
        return fail("候选列表无效")
    clean, _ = subscription.normalize({"sources": candidates}, origin="subscription")
    cfg = config.get()
    merged, stats = subscription.merge(clean, cfg["sources"])
    limit = int(cfg.get("enabled_limit", 12))
    picked = 0
    for item in merged:
        if item.get("id") in enabled_ids and picked < limit:
            item["enabled"] = True
            picked += 1
    cfg["sources"] = merged
    if url:
        subs = [s for s in cfg["subscriptions"] if s.get("url") != url]
        subs.append({"url": url, "enabled": True, "last_sync": int(time.time())})
        cfg["subscriptions"] = subs
    config.save(cfg)
    return ok({**stats, "enabled": picked, "total": len(merged)})


@router.delete("/cache")
async def clear_cache(request: Request):
    guard(request)
    return ok({"cleared": cms.clear_cache()})


# --------------------------------------------------------------- 账号权限

def _prune_grant_libs(libs: list, valid_src: set[str] | None,
                      valid_keys: set[str] | None = None) -> list[str]:
    """清掉陈旧授权库键。

    按源映射虚拟库（vlib_sources 非空）时，源被移出映射 / 被停用、或该源的
    分类已变更后，对应的 ``src:<sid>:...`` 库键就失效了；旧版 4+4 模式
    （vlib_sources 为空）保持历史键不动。陈旧键如果一直留着，保存授权时会
    被当成「勾了库就等于勾了源」把用户刚取消的源又自动加回来，表现为
    授权里的源去不掉，库数量也虚高。
    """
    if valid_src is None:
        return sorted({str(x).strip() for x in libs or [] if str(x).strip()})
    valid = valid_keys or set()
    out: list[str] = []
    for raw in libs or []:
        key = str(raw).strip()
        if not key:
            continue
        if key == "*":
            out.append(key)
            continue
        if key.endswith(":*"):
            prefix = key[:-1]
            if prefix.startswith("src:"):
                sid = prefix.split(":")[1] if prefix.count(":") >= 1 else ""
                if sid in valid_src:
                    out.append(key)
            elif any(k.startswith(prefix) for k in valid):
                out.append(key)
            continue
        if key.startswith("src:"):
            sid = key.split(":")[1] if key.count(":") >= 1 else ""
            if sid in valid_src and key in valid:
                out.append(key)
            continue
        if key in valid:
            out.append(key)
    return sorted(set(out))


def _grant_lib_scope() -> tuple[set[str] | None, set[str]]:
    """当前虚拟库按源映射时允许保留的源 id 集合；None = 不裁剪（旧模式）。

    第二个值是当前有效的库键集合，用于剔除源分类改版后遗留的旧分类键。
    """
    cfg = config.get()
    picked = [str(x).strip() for x in (cfg.get("vlib_sources") or [])
              if str(x).strip()]
    valid_keys = {str(l.get("key") or "") for l in vlib.library_keys()}
    if not picked:
        return None, valid_keys
    return {str(s.get("id") or "") for s in vlib.mapped_sources()}, valid_keys


def _clean_grant_sources(sources: list) -> list[str]:
    """只保留当前启用的片源；已停用 / 已删除的源不再出现在授权里。"""
    known = {str(s.get("id") or "") for s in config.all_sources()
             if s.get("enabled")}
    out: list[str] = []
    for raw in sources or []:
        sid = str(raw).strip()
        if sid == "*" or (sid and sid in known):
            out.append(sid)
    return sorted(set(out))


async def _acl_payload(request: Request) -> dict:
    """管理页需要的完整视图：状态 + 可选库 + 可选源。

    ``library_keys()`` 读的是源站分类缓存，而缓存是按需拉的：没拉过分类的
    源整组不会出现在授权列表里，用户点「全选」也勾不到它们，保存后等分类
    补上就变成「勾了却没勾上」。渲染前先把缺失的分类补拉一遍（并发、失败
    忽略），保证列表完整。
    """
    try:
        mapped = vlib.mapped_sources()
        if mapped:
            await catalog.catalog.load_classes(request.app.state.src, mapped)
    except Exception:  # noqa: BLE001 - 分类拉取失败不影响授权页
        pass
    status = acl.status()
    status["libs"] = vlib.library_keys()
    # 禁用的源不出现在授权列表里（它既不能搜索也不能播，授权没有意义）；
    # 重新启用后才会回到列表。历史授权里的停用源也在视图里清掉。
    status["sources"] = [
        {"id": str(s.get("id") or ""), "name": str(s.get("name") or ""),
         "enabled": True}
        for s in config.all_sources() if s.get("enabled")
    ]
    # 视图里就把陈旧库键 / 已不存在的源清掉：否则管理页会按旧授权算「N 个库」，
    # 并且把旧键原样提交回来，用户取消的源又被自动补回。
    valid_src, valid_keys = _grant_lib_scope()
    grants_view: dict = {}
    for uid, value in (status.get("grants") or {}).items():
        if not isinstance(value, dict):
            continue
        item = dict(value)
        if isinstance(item.get("libs"), list):
            item["libs"] = _prune_grant_libs(item["libs"], valid_src, valid_keys)
        if isinstance(item.get("sources"), list):
            item["sources"] = _clean_grant_sources(item["sources"])
        grants_view[uid] = item
    status["grants"] = grants_view
    return status


@router.get("/acl/status")
async def acl_status(request: Request):
    guard(request)
    return ok(await _acl_payload(request))


@router.get("/acl/probe")
async def acl_probe(request: Request):
    """自检：当前请求带了什么凭证、被识别成谁、官方库发现了哪些表。"""
    guard(request)
    return ok(acl.probe(request))


@router.patch("/acl/config")
async def acl_config(request: Request):
    guard(request)
    body = await body_json(request)
    cfg = config.get()
    # 兼容两种字段名：管理页发 enabled，配置键叫 acl_enabled。只认其中一种
    # 会导致「勾了总开关又弹回未勾选」，而且因为返回 200 连报错都没有。
    if "enabled" in body:
        wanted = bool(body.get("enabled"))
    elif "acl_enabled" in body:
        wanted = bool(body.get("acl_enabled"))
    else:
        wanted = None
    turning_on = bool(wanted) and not cfg.get("acl_enabled")
    if turning_on:
        # 只有「默认全禁 + 一条授权都没有」才会出现瞬间全员无内容、
        # 连管理员也救不回来的死锁；默认放行时开启是安全的，不拦。
        grants = cfg.get("acl_grants") or {}
        defaults_deny = (not cfg.get("acl_default_visible", True)
                         and not cfg.get("acl_default_online", True))
        if defaults_deny and not any(
                (g or {}).get("libs") or (g or {}).get("sources")
                for g in grants.values()):
            return fail("默认策略是全禁，请先给至少一个账号勾选媒体库或片源，"
                        "或把默认策略改成放行，再开启账号权限")
    if wanted is not None:
        cfg["acl_enabled"] = wanted
    for key in ("acl_subjects", "acl_grants",
                "acl_default_visible", "acl_default_online"):
        if key in body:
            cfg[key] = body[key]
    config.save(cfg)
    acl.invalidate()
    runtime.log(f"acl: enabled={cfg.get('acl_enabled')} "
                f"subjects={len(cfg.get('acl_subjects') or [])} "
                f"grants={len(cfg.get('acl_grants') or [])}")
    return ok(await _acl_payload(request))


@router.post("/acl/grant")
async def acl_grant(request: Request):
    guard(request)
    body = await body_json(request)
    uid = str(body.get("uid") or "").strip()[:64]
    if not uid:
        return fail("请先选择账号")
    cfg = config.get()
    grants = dict(cfg.get("acl_grants") or {})
    entry: dict = {}
    if "libs" in body:
        entry["libs"] = body.get("libs") or []
    if "sources" in body:
        entry["sources"] = body.get("sources") or []
    if "online" in body:
        entry["online"] = bool(body.get("online"))
    # 陈旧库键先清掉：源被移出虚拟库映射/停用后，旧 ``src:<sid>:...`` 键不能
    # 再参与「勾库自动补源」，否则用户取消的源保存后又会被拉回来。
    valid_src, valid_keys = _grant_lib_scope()
    if isinstance(entry.get("libs"), list):
        entry["libs"] = _prune_grant_libs(entry["libs"], valid_src, valid_keys)
    if isinstance(entry.get("sources"), list):
        entry["sources"] = _clean_grant_sources(entry["sources"])
    # 勾了某个源的分类库，就等于允许用这个源。管理页把「库」和「片源」
    # 分成两个维度，只勾库不勾源时 ``libraries()`` 的 provider_allowed 会
    # 判假，表现就是「明明授权了这个库，客户端却看不到」。
    libs = entry.get("libs")
    sources = entry.get("sources")
    if isinstance(libs, list) and isinstance(sources, list) and "*" not in sources:
        live_ids = ({str(s.get("id") or "") for s in config.enabled_sources()}
                    if valid_src is None else valid_src)
        extra: list[str] = []
        for key in libs:
            text = str(key)
            if text.startswith("src:") and text.count(":") >= 2:
                sid = text.split(":")[1]
                if sid and sid in live_ids and sid not in sources and sid not in extra:
                    extra.append(sid)
        if extra:
            entry["sources"] = sources + extra
    grants[uid] = entry
    cfg["acl_grants"] = grants
    if body.get("name"):
        subjects = [dict(s) for s in (cfg.get("acl_subjects") or [])]
        if not any(str(s.get("id")) == uid for s in subjects):
            subjects.append({"id": uid, "name": str(body["name"])[:60],
                             "source": "manual"})
            cfg["acl_subjects"] = subjects
    config.save(cfg)
    acl.invalidate(uid)
    return ok(await _acl_payload(request))


@router.delete("/acl/grant/{uid}")
async def acl_revoke(uid: str, request: Request):
    guard(request)
    cfg = config.get()
    grants = dict(cfg.get("acl_grants") or {})
    grants.pop(uid, None)
    cfg["acl_grants"] = grants
    config.save(cfg)
    acl.invalidate(uid)
    return ok(await _acl_payload(request))


@router.post("/acl/subjects")
async def acl_add_subject(request: Request):
    guard(request)
    body = await body_json(request)
    uid = str(body.get("id") or "").strip()[:64]
    name = str(body.get("name") or uid).strip()[:60] or uid
    if not uid:
        return fail("账号标识不能为空（建议填 fnOS 的 user_id）")
    cfg = config.get()
    subjects = [dict(s) for s in (cfg.get("acl_subjects") or [])]
    if not any(str(s.get("id")) == uid for s in subjects):
        subjects.append({"id": uid, "name": name, "source": "manual"})
    cfg["acl_subjects"] = subjects
    config.save(cfg)
    return ok(await _acl_payload(request))


@router.delete("/acl/subjects/{uid}")
async def acl_del_subject(uid: str, request: Request):
    """从清单移除账号，并连带清掉它的授权。

    只删 ``acl_subjects`` 是不够的：``acl.subjects()`` 会把「仍有授权」的
    uid 重新补回清单，表现就是「删了还在」。显式删除视为彻底移除；授权需要
    保留时请用「恢复默认策略」而不是删账号。
    """
    guard(request)
    cfg = config.get()
    cfg["acl_subjects"] = [s for s in (cfg.get("acl_subjects") or [])
                           if str(s.get("id")) != uid]
    grants = dict(cfg.get("acl_grants") or {})
    dropped = grants.pop(uid, None) is not None
    cfg["acl_grants"] = grants
    config.save(cfg)
    acl.invalidate(uid)
    runtime.log(f"acl: del subject {uid} grants={'yes' if dropped else 'no'}")
    return ok(await _acl_payload(request))


@router.patch("/ui/theme")
async def set_ui_theme(request: Request):
    """记住管理页主题。

    浏览器 localStorage 在飞牛 App 内嵌页/隐私模式下可能不可用，导致
    「切了主题、下次打开又变回去」。主题存服务端后与设备无关。
    """
    guard(request)
    body = await body_json(request)
    theme = str(body.get("theme") or "").strip()
    if theme not in ("light", "dark", "system"):
        return fail("主题只能是 light / dark / system")
    cfg = config.get()
    cfg["ui_theme"] = theme
    config.save(cfg)
    return ok({"theme": theme})


@router.post("/acl/discover")
async def acl_discover(request: Request):
    guard(request)
    report = acl.discover(force=True)
    return ok(report)


def vlib_status() -> dict:
    cfg = config.get()
    return {
        "enabled": vlib.enabled(),
        "charts_enabled": vlib.charts_enabled(),
        "catalog_enabled": vlib.catalog_enabled(),
        "charts": charts.chart_cache.status(),
        "catalog": catalog.catalog.status(),
        "bindings": vlib.bind_count(),
        "mapping": {
            "configured_sources": list(cfg.get("vlib_sources") or []),
            "sources": [{"id": str(s.get("id") or ""),
                         "name": str(s.get("name") or "")}
                        for s in vlib.mapped_sources()],
            "categories": [row[0] for row in vlib.mapped_categories()],
            "class_ids": dict(cfg.get("vlib_class_ids") or {}),
            "classes_loaded": {sid: len(rows) for sid, rows in
                               catalog.catalog.all_classes().items()},
            "split": "source_category" if vlib.split_by_source() else "category",
            "configured_split": str(cfg.get("vlib_split") or "category"),
        },
    }


@router.get("/vlib/status")
async def vlib_status_route(request: Request):
    guard(request)
    return ok(vlib_status())


@router.get("/tmdb/status")
async def tmdb_status_route(request: Request):
    guard(request)
    return ok(tmdb.status())


@router.post("/tmdb/test")
async def tmdb_test_route(request: Request):
    """用当前配置的 Key 与出口通道实际请求一次 TMDB，返回耗时与通道。"""
    guard(request)
    return ok(await tmdb.probe())


@router.get("/vlib/classes")
async def vlib_classes(request: Request):
    """列出片源 ac=list 返回的全部分类（含脏类标记），结果带缓存。

    sids 由管理页传入当前勾选的源（即使还没保存配置也能读）；未传时
    用已保存的映射源。force=1 强制重新拉一次源站分类表。
    """
    guard(request)
    sids = [x.strip() for x in str(
        request.query_params.get("sids") or "").split(",") if x.strip()]
    force = request.query_params.get("force") == "1"
    pool = config.all_sources()
    sources = ([s for s in pool if str(s.get("id") or "") in sids]
               if sids else vlib.mapped_sources())
    if sources:
        await catalog.catalog.load_classes(request.app.state.src, sources,
                                           force=force)
    return ok({"classes": catalog.catalog.all_classes(),
               "loaded": [str(s.get("id") or "") for s in sources]})


@router.post("/vlib/refresh")
async def vlib_refresh(request: Request):
    """立即刷新榜单与分类路由；失败保留旧缓存，结果如实返回。

    真正干活的是后台任务：全量重建要逐个分类探测源站，动辄几十秒，
    同步等会把管理页请求拖到反向代理超时、客户端断开还会把协程取消，
    结果一条路由都没写进去——这就是「点了刷新/重建但一直不生效」的来源。
    """
    guard(request)
    body = await body_json(request)
    what = str(body.get("what") or "all")
    client = request.app.state.src
    if what in ("all", "charts"):
        asyncio.create_task(charts.chart_cache.refresh(client))
    if what in ("all", "catalog"):
        asyncio.create_task(catalog.catalog.refresh_routes(
            client, vlib.mapped_sources() or config.enabled_sources(),
            split=vlib.split_by_source(), force=what == "all"))
    return ok(vlib_status())


@router.delete("/vlib/cache")
async def vlib_clear(request: Request):
    guard(request)
    charts.chart_cache.reset()
    # reset 只清路由/分页，保留源站分类表（虚拟库 guid 靠它反查）
    catalog.catalog.reset()
    # 清完立刻后台重建，否则路由空着的这段时间所有「源 × 分类」库都进不去，
    # 只能等用户再点一次刷新。
    if vlib.catalog_enabled():
        asyncio.create_task(catalog.catalog.refresh_routes(
            request.app.state.src,
            vlib.mapped_sources() or config.enabled_sources(),
            split=vlib.split_by_source()))
    return ok(vlib_status())


@router.get("/logs")
async def logs(request: Request):
    return ok({"logs": runtime.recent(int(request.query_params.get("limit", 100)))})


def _deep_size(obj, seen: set[int] | None = None) -> int:
    """估算对象及容器内容占用的字节数（同一对象只算一次）。"""
    seen = seen if seen is not None else set()
    oid = id(obj)
    if oid in seen:
        return 0
    seen.add(oid)
    total = sys.getsizeof(obj)
    if isinstance(obj, dict):
        for key, value in obj.items():
            total += _deep_size(key, seen) + _deep_size(value, seen)
    elif isinstance(obj, (list, tuple, set, frozenset)):
        for value in obj:
            total += _deep_size(value, seen)
    elif hasattr(obj, "__dict__") and not isinstance(obj, type):
        total += _deep_size(vars(obj), seen)
    return total


@router.get("/memory")
async def memory_profile(request: Request):
    """按缓存拆开内存占用，定位「插件吃内存」到底是哪些结构。"""
    guard(request)
    store = getattr(request.app.state, "store", None)
    parts = {
        "store_items": _deep_size(getattr(store, "_items", {})),
        "store_media": _deep_size(getattr(store, "_media", {})),
        "store_episode": _deep_size(getattr(store, "_episode", {})),
        "store_season": _deep_size(getattr(store, "_season", {})),
        "catalog_pages": _deep_size(catalog.catalog._pages),
        "catalog_page_json": _deep_size(catalog.catalog._page_json),
        "catalog_routes": _deep_size(catalog.catalog._routes),
        "catalog_classes": _deep_size(catalog.catalog._classes),
        "search_cache": _deep_size(cms._SRC_CACHE),
        "browse_titles": _deep_size(briefcache._items),
        "play_titles": _deep_size(playcache._items),
        "charts": _deep_size(charts.chart_cache._charts) +
                  _deep_size(charts.chart_cache._index),
    }
    counts = {
        "store_items": len(getattr(store, "_items", {})),
        "store_media": len(getattr(store, "_media", {})),
        "store_episode": len(getattr(store, "_episode", {})),
        "search_keys": len(cms._SRC_CACHE),
        "browse": len(briefcache._items),
        "play": len(playcache._items),
    }
    rss = 0
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                rss = int(line.split()[1]) * 1024
                break
    except OSError:
        pass
    return ok({"rss_mb": round(rss / 1048576, 1),
               "parts_mb": {k: round(v / 1048576, 2)
                            for k, v in sorted(parts.items(),
                                               key=lambda kv: -kv[1])},
               "counts": counts})


@router.get("/adfilter/preview")
async def adfilter_preview(request: Request):
    guard(request)
    return ok({"previews": hls.recent_ad_previews(5)})


@router.get("/export")
async def export_config():
    return ok({"config": _public_config()})


@router.post("/import")
async def import_config(request: Request):
    guard(request)
    body = await body_json(request)
    incoming = body.get("config")
    if not isinstance(incoming, dict):
        return fail("配置格式无效")
    allowed = {k: incoming[k] for k in config.DEFAULTS
               if k in incoming and k != "admin_token"}
    cfg = config.get()
    cfg.update(allowed)
    config.save(cfg)
    return ok({"config": {k: v for k, v in cfg.items() if k != "admin_token"}})
