"""弹幕服务（可选组件）：本地托管 huangxd-/danmu_api，按需安装，子进程运行。

设计约束（与 AGENTS.md 一致）
- **不进播放关键路径**：所有函数失败即静默返回空结果，调用方不得依赖它出片。
- **不打包进 FPK**：源码与依赖由用户在管理页显式"安装"时下载到 state/danmaku/，
  因此本仓库不随包分发 AGPL 代码；用户也可改填外部实例地址。
- **不改播放策略**：弹幕只提供数据与渲染层素材，不动清单、分片、竞速、选线。

目录布局（都在 state/ 下，热更与升级都保留）
    state/danmaku/src/            danmu_api 源码 + node_modules
    state/danmaku/.installed      json：安装时间 / 来源 / node 版本
    state/danmaku/install.log     安装日志（管理页轮询）
    state/danmaku/server.log      运行日志
    state/danmaku-cache/          匹配结果缓存（12h）
"""
from __future__ import annotations

import asyncio
import hashlib
import base64
import json
import re
import os
import shutil
import socket
import subprocess
import tarfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import config


# 官方仓库（codeload 直链；github.com 的 git 端口在本机不可达，tarball 可用）
TARBALL_URL = "https://codeload.github.com/huangxd-/danmu_api/tar.gz/refs/heads/main"
# 安装后裁剪的可选依赖（只服务 Redis/PGlite/esbuild 构建链，实测不影响接口）
PRUNE = ("@electric-sql", "drizzle-orm", "@redis", "redis", "@esbuild", "esbuild")
MATCH_TTL = 12 * 3600.0
COMMENT_TTL = 1800.0
COMMENT_MEM_MAX = 4

_LOCK = threading.RLock()
_PROGRESS: dict[str, Any] = {"running": False, "phase": "", "error": "", "started": 0.0}
_MEM: dict[str, tuple[float, Any]] = {}
_PROC: subprocess.Popen | None = None


# ---------------------------------------------------------------- 路径与运行时

def root() -> Path:
    return Path(config.STATE_DIR) / "danmaku"


def src_dir() -> Path:
    return root() / "src"


def _marker() -> Path:
    return root() / ".installed"


def _cache_dir() -> Path:
    return Path(config.STATE_DIR) / "danmaku-cache"


def installed() -> bool:
    try:
        return _marker().exists() and (src_dir() / "danmu_api" / "server.js").exists()
    except OSError:
        return False


def _find_bin(names: tuple[str, ...], patterns: tuple[str, ...] = ()) -> str:
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    for pat in patterns:
        for p in sorted(Path("/").glob(pat.lstrip("/")), reverse=True):
            if p.is_file():
                return str(p)
    return ""


def node_bin() -> str:
    return _find_bin(("node",), ("var/apps/nodejs_*/target/bin/node", "usr/local/bin/node"))


def npm_bin() -> str:
    return _find_bin(("npm",), ("var/apps/nodejs_*/target/bin/npm", "usr/local/bin/npm"))


def _autostart_on() -> bool:
    try:
        import config
        return bool((config.get() or {}).get("danmaku_autostart", True))
    except Exception:
        return True


def _port() -> int:
    try:
        import config
        v = int((config.get() or {}).get("danmaku_port") or 19321)
    except Exception:
        v = 19321
    return v if 1024 <= v <= 65535 else 19321


def base_url() -> str:
    """外部实例优先（用户填了地址就完全不装本地服务）。"""
    try:
        import config
        ext = str((config.get() or {}).get("danmaku_api_base") or "").strip()
    except Exception:
        ext = ""
    if ext:
        return ext.rstrip("/")
    return f"http://127.0.0.1:{_port()}"


def enabled() -> bool:
    """播放链路是否要注入弹幕（用户开关，默认关）。"""
    try:
        import config
        return bool((config.get() or {}).get("danmaku_enabled", False))
    except Exception:
        return False


def _external() -> bool:
    try:
        import config
        return bool(str((config.get() or {}).get("danmaku_api_base") or "").strip())
    except Exception:
        return False


# ---------------------------------------------------------------- 安装

def _log(line: str) -> None:
    try:
        with open(root() / "install.log", "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def _fetch_tarball(dest: Path) -> None:
    """下载源码包。本机到 GitHub 的链路会偶发中途断流，用 curl 重试更稳。"""
    tmp = dest.with_suffix(".tar.gz")
    curl = shutil.which("curl")
    last = ""
    for attempt in range(1, 4):
        if tmp.exists():
            tmp.unlink()
        try:
            if curl:
                r = subprocess.run([curl, "-L", "--fail", "--retry", "2",
                                    "--retry-delay", "2", "--connect-timeout", "15",
                                    "--max-time", "300", "-sS", "-o", str(tmp), TARBALL_URL],
                                   capture_output=True, text=True, timeout=360)
                if r.returncode != 0:
                    raise RuntimeError(f"curl exit {r.returncode}: {(r.stderr or '')[:200]}")
            else:
                req = urllib.request.Request(TARBALL_URL, headers={"User-Agent": "fnmedia-ext"})
                with urllib.request.urlopen(req, timeout=180) as r2, open(tmp, "wb") as f:
                    while True:
                        chunk = r2.read(65536)
                        if not chunk:
                            break
                        f.write(chunk)
            if tmp.stat().st_size < 100_000:
                raise RuntimeError(f"下载文件过小：{tmp.stat().st_size} bytes")
            with tarfile.open(tmp) as _tf:  # 校验完整性
                _tf.getmembers()
            _log(f"下载完成 {tmp.stat().st_size // 1024} KB（第 {attempt} 次）")
            return
        except Exception as e:  # noqa: BLE001
            last = f"{type(e).__name__}: {e}"
            _log(f"第 {attempt} 次下载失败：{last}")
            time.sleep(2)
    raise RuntimeError(f"下载源码失败：{last}")


def _download(dest: Path) -> None:
    _log("下载 danmu_api 源码…")
    tmp = dest.with_suffix(".tar.gz")
    _fetch_tarball(dest)
    target = src_dir()
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tmp) as tf:
        for m in tf.getmembers():
            parts = m.name.split("/", 1)
            if len(parts) < 2:
                continue
            m.name = parts[1]
            try:
                tf.extract(m, target, filter="data")
            except TypeError:  # Python < 3.12 没有 filter 参数
                tf.extract(m, target)
    tmp.unlink(missing_ok=True)
    _log("解包完成")


def _npm_install() -> None:
    npm, node = npm_bin(), node_bin()
    if not npm or not node:
        raise RuntimeError("本机没有可用的 node/npm（弹幕服务需要 Node 18+）")
    env = dict(os.environ)
    env["PATH"] = str(Path(node).parent) + os.pathsep + env.get("PATH", "")
    env["npm_config_audit"] = "false"
    env["npm_config_fund"] = "false"
    _log("安装依赖（npm install --omit=dev）…")
    proc = subprocess.run([npm, "install", "--omit=dev", "--no-audit", "--no-fund"],
                          cwd=str(src_dir()), env=env, capture_output=True, text=True,
                          timeout=900)
    tail = (proc.stdout or "")[-1500:] + (proc.stderr or "")[-1500:]
    _log(tail.strip() or "npm 无输出")
    if proc.returncode != 0:
        raise RuntimeError(f"npm install 失败（exit {proc.returncode}）")


def _prune() -> None:
    nm = src_dir() / "node_modules"
    for name in PRUNE:
        p = nm / name
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
    _log("已裁剪可选依赖")


def _do_install() -> None:
    with _LOCK:
        _PROGRESS.update({"running": True, "phase": "下载源码", "error": "", "started": time.time()})
    try:
        root().mkdir(parents=True, exist_ok=True)
        (root() / "install.log").write_text("", encoding="utf-8")
        _download(src_dir())
        with _LOCK:
            _PROGRESS["phase"] = "安装依赖"
        _npm_install()
        with _LOCK:
            _PROGRESS["phase"] = "裁剪依赖"
        _prune()
        _marker().write_text(json.dumps({
            "installed_at": int(time.time()),
            "source": TARBALL_URL,
            "node": node_bin(),
        }, ensure_ascii=False), encoding="utf-8")
        with _LOCK:
            _PROGRESS.update({"running": False, "phase": "完成"})
        _log("安装完成")
    except Exception as e:  # noqa: BLE001 - 安装失败要回显给管理页
        _log(f"安装失败：{type(e).__name__}: {e}")
        with _LOCK:
            _PROGRESS.update({"running": False, "phase": "失败", "error": f"{type(e).__name__}: {e}"})


async def install() -> dict:
    """下载安装；装好后按「随服务自动启动」开关顺带拉起，做到安装即用。

    外部实例模式下不安装（用户已有可用服务，装了也闲置）。
    """
    if _external():
        return {"code": 400, "msg": "当前使用外部实例，无需安装", "data": status()}
    if installed():
        if _autostart_on() and not running():
            await asyncio.to_thread(start)
        return {"code": 0, "msg": "已安装", "data": status()}
    with _LOCK:
        if _PROGRESS.get("running"):
            return {"code": 0, "msg": "正在安装", "data": status()}
    await asyncio.to_thread(_do_install)
    if not installed():
        return {"code": 500, "msg": _PROGRESS.get("error") or "安装失败", "data": status()}
    # 安装完成后直接启动（本地组件默认就在 127.0.0.1:<port>，无需填外部地址）
    if _autostart_on():
        await asyncio.to_thread(start)
    return {"code": 0, "msg": "", "data": status()}


def uninstall() -> dict:
    stop()
    if src_dir().exists():
        shutil.rmtree(src_dir(), ignore_errors=True)
    _marker().unlink(missing_ok=True)
    return {"code": 0, "msg": "", "data": status()}


# ---------------------------------------------------------------- 进程

def _tcp_ok(port: int, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def running() -> bool:
    if _external():
        return True
    with _LOCK:
        return _PROC is not None and _PROC.poll() is None and _tcp_ok(_port())


def start() -> dict:
    global _PROC
    if _external():
        return {"code": 0, "msg": "使用外部实例", "data": status()}
    if not installed():
        return {"code": 400, "msg": "未安装", "data": status()}
    with _LOCK:
        if _PROC is not None and _PROC.poll() is None:
            return {"code": 0, "msg": "已在运行", "data": status()}
        node = node_bin()
        if not node:
            return {"code": 500, "msg": "本机没有 node", "data": status()}
        log = open(root() / "server.log", "ab", buffering=0)
        env = dict(os.environ)
        env["DANMU_API_PORT"] = str(_port())
        # danmu_api 默认 3 次/分钟限流，播放时一次字幕请求就可能打满，
        # 组件只监听 127.0.0.1 / 局域网内网，交给反代做门控即可，这里关掉限流。
        env["RATE_LIMIT_MAX_REQUESTS"] = "0"
        env["PATH"] = str(Path(node).parent) + os.pathsep + env.get("PATH", "")
        _PROC = subprocess.Popen([node, "danmu_api/server.js"], cwd=str(src_dir()),
                                 env=env, stdout=log, stderr=subprocess.STDOUT)
    deadline = time.time() + 25
    while time.time() < deadline:
        if _tcp_ok(_port()):
            return {"code": 0, "msg": "", "data": status()}
        if _PROC.poll() is not None:
            return {"code": 500, "msg": "进程已退出，见 server.log", "data": status()}
        time.sleep(0.4)
    return {"code": 500, "msg": "启动超时", "data": status()}


def stop() -> dict:
    global _PROC
    with _LOCK:
        p, _PROC = _PROC, None
    if p is not None and p.poll() is None:
        try:
            p.terminate()
            p.wait(timeout=6)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
    return {"code": 0, "msg": "", "data": status()}


def status() -> dict:
    with _LOCK:
        prog = dict(_PROGRESS)
    log_tail = ""
    for name in ("install.log", "server.log"):
        try:
            txt = (root() / name).read_text(encoding="utf-8", errors="replace")
            if txt:
                log_tail = "\n".join(txt.splitlines()[-12:])
        except OSError:
            continue
    try:
        _api_base = str((config.get() or {}).get("danmaku_api_base") or "")
    except Exception:
        _api_base = ""
    return {
        "installed": installed(),
        "running": running(),
        "external": _external(),
        "api_base": _api_base,
        "base": base_url(),
        "node": node_bin(),
        "port": _port(),
        "progress": prog,
        "log": log_tail,
        "var": str(root()),
    }


async def ensure_running() -> bool:
    """业务调用前的懒启动；失败一律返回 False，不影响播放。"""
    if _external():
        return True
    if not installed():
        return False
    if running():
        return True
    r = await asyncio.to_thread(start)
    return r.get("code") == 0


# ---------------------------------------------------------------- 接口客户端

async def _get(path: str, params: dict | None = None, timeout: float = 40.0) -> Any:
    import httpx
    url = base_url() + path
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=5.0),
                                    trust_env=False) as c:
        r = await c.get(url, params=params or {})
        r.raise_for_status()
        return r.json()


async def _post(path: str, body: dict, timeout: float = 20.0) -> Any:
    import httpx
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=5.0),
                                    trust_env=False) as c:
        r = await c.post(base_url() + path, json=body)
        r.raise_for_status()
        return r.json()


def _cache_path(title: str, season: int, episode: int) -> Path:
    key = hashlib.sha1(f"{title}|{season}|{episode}".encode("utf-8")).hexdigest()[:16]
    return _cache_dir() / f"{key}.json"


def _cache_read(title: str, season: int, episode: int) -> dict | None:
    p = _cache_path(title, season, episode)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if time.time() - float(d.get("ts") or 0) < MATCH_TTL:
            return d
    except (OSError, ValueError):
        pass
    return None


def _cache_write(title: str, season: int, episode: int, data: dict) -> None:
    try:
        d = dict(data, ts=time.time(), title=title, season=season, episode=episode)
        _cache_path(title, season, episode).write_text(
            json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


ALIAS_TTL = 30 * 86400          # 别名（豆瓣 suggest）缓存 30 天
ALIAS_MAX = 6
_DOUBAN_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def _alias_cache_path(title: str) -> Path:
    key = hashlib.sha1(str(title or "").encode("utf-8")).hexdigest()[:16]
    return _cache_dir() / f"alias-{key}.json"


def _alias_cache_read(title: str) -> list[str] | None:
    try:
        d = json.loads(_alias_cache_path(title).read_text(encoding="utf-8"))
        if time.time() - float(d.get("ts") or 0) < ALIAS_TTL:
            return [str(x) for x in (d.get("aliases") or []) if x]
    except (OSError, ValueError):
        pass
    return None


def _alias_cache_write(title: str, items: list[str]) -> None:
    try:
        _alias_cache_path(title).write_text(
            json.dumps({"ts": time.time(), "aliases": items}, ensure_ascii=False),
            encoding="utf-8")
    except OSError:
        pass


async def aliases(title: str) -> list[str]:
    """豆瓣 suggest 给出的「原名/译名」作为二次搜索候选。

    《碟中谍8：最终清算》→ Mission: Impossible - The Final Reckoning，弹幕库里
    往往只有英文名条目；《侦战》这种冷门片也能拿到繁体名。任何失败都返回 []，
    绝不影响主匹配链路。
    """
    raw = str(title or "").strip()
    if not raw:
        return []
    cached = _alias_cache_read(raw)
    if cached is not None:
        return cached
    out: list[str] = []

    def add(v: object) -> None:
        v = str(v or "").strip()
        if len(v) < 2 or v.lower() == raw.lower() or v in out:
            return
        out.append(v)

    try:
        import httpx
        async with httpx.AsyncClient(timeout=httpx.Timeout(6.0, connect=4.0)) as c:
            r = await c.get("https://movie.douban.com/j/subject_suggest",
                            params={"q": raw},
                            headers={"User-Agent": _DOUBAN_UA})
            r.raise_for_status()
            arr = r.json()
        for it in (arr or [])[:3]:
            if not isinstance(it, dict):
                continue
            add(it.get("sub_title"))
            add(it.get("title"))
    except Exception:  # noqa: BLE001
        out = []
    items = out[:ALIAS_MAX]
    if items:
        _alias_cache_write(raw, items)
    return items


def _file_name(title: str, season: int, episode: int) -> str:
    """标准化文件名，喂给 danmu_api 的匹配器（它认得 SxxExx 与纯标题）。"""
    t = (title or "").strip()
    if season and episode:
        return f"{t} S{int(season):02d}E{int(episode):02d}"
    if episode:
        return f"{t} E{int(episode):02d}"
    return t


def _title_candidates(title: str) -> list[str]:
    """「使徒行者2：谍影行动」这类带副标题的片名，逐个前缀去试。"""
    raw = str(title or "").strip()
    out: list[str] = []

    def add(v: str) -> None:
        v = str(v or "").strip(" ·-—_:：	")
        if v and v not in out:
            out.append(v)

    add(raw)
    # 先只去掉语言尾巴（保留「：副标题」）：粤语版电影常先命中同名剧集
    add(re.sub(r"\s*(粤语|国语|普通话|英文|双语)(版)?$", "", raw))
    for sep in ("：", ":", " - ", "—", "·", "（", "("):
        if sep in raw:
            add(raw.split(sep)[0])
    return out


def _pick_episode(animes: list, title: str, season: int, episode: int,
                  relax: bool = False) -> dict | None:
    """从 search/episodes 的结果里挑「最像」的一集。

    danmu_api 的 /api/v2/match 会给出一个 episodeId，但那个 ID 不一定在它的
    评论缓存里（拉评论需要 URL 记录），表现为 404 / count=0；而 search/episodes
    返回的 episodeId 才是它自己能取到评论的。所以优先走搜索。
    """
    want_season = int(season or 0)
    want_ep = int(episode or 0)
    best, best_score = None, -1
    for a in animes or []:
        if not isinstance(a, dict):
            continue
        atitle = str(a.get("animeTitle") or "")
        base = atitle.split("(")[0].split("【")[0].strip()
        if not relax and title and title not in base and base not in title:
            continue
        score = 0
        m = re.search(r"第([一二三四五六七八九十\d]+)季", atitle)
        if m and want_season:
            num = _cn_num(m.group(1))
            if num == want_season:
                score += 6
            elif num:
                score -= 1
        if "特别版" in atitle and "特别版" not in title:
            score -= 2
        for idx, e in enumerate(a.get("episodes") or []):
            if not isinstance(e, dict):
                continue
            etitle = str(e.get("episodeTitle") or "")
            es = 0
            em = re.search(r"第\s*(\d+)\s*集", etitle)
            if em:
                if not want_ep:
                    es += 1 if idx == 0 else 0
                elif int(em.group(1)) == want_ep:
                    es += 5
                else:
                    es -= 2
            elif want_ep and idx + 1 == want_ep:
                es += 3
            if score + es > best_score:
                best_score, best = score + es, {
                    "episode_id": int(e.get("episodeId") or 0),
                    "anime_title": atitle,
                    "episode_title": etitle,
                }
    return best if best and best.get("episode_id") else None


_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
           "七": 7, "八": 8, "九": 9, "十": 10}


def _cn_num(tok: str) -> int:
    try:
        return int(tok)
    except (TypeError, ValueError):
        pass
    t = str(tok or "").strip()
    if t in _CN_NUM:
        return _CN_NUM[t]
    if t.startswith("十") and len(t) == 2:
        return 10 + _CN_NUM.get(t[1], 0)
    if t.endswith("十") and len(t) == 2:
        return _CN_NUM.get(t[0], 0) * 10
    if "十" in t and len(t) == 3:
        return _CN_NUM.get(t[0], 0) * 10 + _CN_NUM.get(t[2], 0)
    return 0


async def match(title: str, season: int = 1, episode: int = 1,
                refresh: bool = False) -> dict:
    """按片名+季集匹配 danmu_api 的剧集条目，命中结果缓存 12h。"""
    if not refresh:
        hit = _cache_read(title, season, episode)
        if hit:
            return dict(hit, cached=True)
    if not await ensure_running():
        return {"matched": False, "reason": "service_unavailable", "episode_id": 0}
    picked = None
    for cand in _title_candidates(title):
        try:
            d = await _get("/api/v2/search/episodes", {"anime": cand})
            picked = _pick_episode(d.get("animes") or [], cand, season, episode)
        except Exception:  # noqa: BLE001
            picked = None
        if picked:
            break
    if not picked:
        # 搜索不可用时回退到 danmu_api 自带的文件名匹配
        try:
            d = await _post("/api/v2/match",
                            {"fileName": _file_name(title, season, episode)})
        except Exception as e:  # noqa: BLE001
            return {"matched": False, "reason": f"{type(e).__name__}", "episode_id": 0}
        matches = d.get("matches") or []
        if not d.get("isMatched") or not matches:
            return {"matched": False, "reason": "no_match", "episode_id": 0,
                    "file": _file_name(title, season, episode)}
        m = matches[0]
        picked = {"episode_id": int(m.get("episodeId") or 0),
                  "anime_title": m.get("animeTitle") or "",
                  "episode_title": m.get("episodeTitle") or ""}
    out = {
        "matched": True,
        "episode_id": int(picked.get("episode_id") or 0),
        "anime_title": picked.get("anime_title") or "",
        "episode_title": picked.get("episode_title") or "",
        "file": _file_name(title, season, episode),
    }
    _cache_write(title, season, episode, out)
    return out


def _comments_cache_path(episode_id: int) -> Path:
    return _cache_dir() / f"dm-{int(episode_id)}.json"


def _comments_cache_read(episode_id: int) -> dict | None:
    try:
        d = json.loads(_comments_cache_path(episode_id).read_text(encoding="utf-8"))
        if time.time() - float(d.get("ts") or 0) < COMMENT_TTL:
            items = d.get("items")
            if isinstance(items, list):
                return {"count": len(items), "items": items}
    except (OSError, ValueError):
        pass
    return None


def _comments_cache_write(episode_id: int, data: dict) -> None:
    try:
        _comments_cache_path(episode_id).write_text(
            json.dumps({"ts": time.time(), "items": data.get("items") or []},
                       ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


async def comments(episode_id: int) -> dict:
    """取某集弹幕，归一化为 [{time,mode,color,text}]；内存 30 分钟 + 磁盘 12h。"""
    key = str(episode_id)
    hit = _MEM.get(key)
    if hit and time.time() - hit[0] < COMMENT_TTL:
        return hit[1]
    disk = _comments_cache_read(episode_id)
    if disk:
        _MEM[key] = (time.time(), disk)
        return disk
    if not await ensure_running():
        return {"count": 0, "items": [], "reason": "service_unavailable"}
    try:
        d = await _get(f"/api/v2/comment/{int(episode_id)}",
                       {"format": "json", "chConvert": 1}, timeout=60.0)
    except Exception as e:  # noqa: BLE001
        return {"count": 0, "items": [], "reason": f"{type(e).__name__}"}
    items = []
    for c in (d.get("comments") or []):
        p = str(c.get("p") or "").split(",")
        try:
            t = float(p[0])
            mode = int(p[1]) if len(p) > 1 else 1
            color = int(p[2]) if len(p) > 2 else 16777215
        except (ValueError, IndexError):
            continue
        text = str(c.get("m") or "").strip()
        if text:
            items.append({"time": round(t, 2), "mode": mode, "color": color, "text": text})
    out = {"count": len(items), "items": items}
    if items:
        _comments_cache_write(episode_id, out)
    if len(_MEM) >= COMMENT_MEM_MAX:
        _MEM.pop(next(iter(_MEM)), None)
    _MEM[key] = (time.time(), out)
    return out


async def for_title(title: str, season: int = 1, episode: int = 1,
                    refresh: bool = False) -> dict:
    """一步到位：匹配 + 取弹幕。调用方只需片名与季集。

    「使徒行者2：谍影行动 粤语版」这种片名会有多个候选：先搜全名可能命中同名
    剧集（有集数但 0 条评论），所以逐候选试到**真拿到评论**为止，并把命中的
    候选回写到匹配缓存，下次直接从缓存起。
    """
    if not refresh:
        hit = _cache_read(title, season, episode)
        if hit and hit.get("matched") and hit.get("episode_id"):
            c = await comments(int(hit["episode_id"]))
            if c.get("items"):
                return {"matched": True, "episode_id": int(hit["episode_id"]),
                        "anime_title": hit.get("anime_title", ""),
                        "episode_title": hit.get("episode_title", ""),
                        "count": c.get("count", 0), "items": c.get("items", [])}
    if not await ensure_running():
        return {"matched": False, "episode_id": 0, "count": 0, "items": [],
                "reason": "service_unavailable"}
    empties: list[str] = []
    # 限时：冷门/不存在片名要试多个候选+别名+文件名匹配，最坏曾拖到 8s。
    # 超过 6s 就带着已有结果返回，App 侧表现为「稍等即出」或「暂无数据」，
    # 不会把字幕请求挂在那里。
    deadline = time.monotonic() + 6.0
    for cand in _title_candidates(title):
        try:
            d = await _get("/api/v2/search/episodes", {"anime": cand})
            picked = _pick_episode(d.get("animes") or [], cand, season, episode)
        except Exception:  # noqa: BLE001
            picked = None
        if not picked:
            continue
        eid = int(picked.get("episode_id") or 0)
        c = await comments(eid)
        if c.get("items"):
            out = {"matched": True, "episode_id": eid,
                   "anime_title": picked.get("anime_title", ""),
                   "episode_title": picked.get("episode_title", ""),
                   "file": _file_name(title, season, episode)}
            _cache_write(title, season, episode, out)
            return dict(out, count=c.get("count", 0), items=c.get("items", []))
        empties.append(f"{eid}:0")
        if time.monotonic() > deadline:
            break
    # 片名候选都没评论：拿豆瓣别名（原名/译名）再搜一轮，覆盖只有外文条目的片子
    for alias in (await aliases(title) if time.monotonic() < deadline else []):
        try:
            d = await _get("/api/v2/search/episodes", {"anime": alias})
            picked = _pick_episode(d.get("animes") or [], alias, season, episode,
                                   relax=True)
        except Exception:  # noqa: BLE001
            picked = None
        if not picked:
            continue
        eid = int(picked.get("episode_id") or 0)
        c = await comments(eid)
        if c.get("items"):
            out = {"matched": True, "episode_id": eid,
                   "anime_title": picked.get("anime_title", ""),
                   "episode_title": picked.get("episode_title", ""),
                   "alias": alias,
                   "file": _file_name(title, season, episode)}
            _cache_write(title, season, episode, out)
            return dict(out, count=c.get("count", 0), items=c.get("items", []))
        empties.append(f"alias:{alias}:{eid}:0")
    # 搜索候选都没有评论：回退 danmu_api 的文件名匹配
    try:
        d = await _post("/api/v2/match",
                        {"fileName": _file_name(title, season, episode)})
        matches = d.get("matches") or []
        if d.get("isMatched") and matches:
            eid = int(matches[0].get("episodeId") or 0)
            c = await comments(eid)
            if c.get("items"):
                out = {"matched": True, "episode_id": eid,
                       "anime_title": matches[0].get("animeTitle") or "",
                       "episode_title": matches[0].get("episodeTitle") or "",
                       "file": _file_name(title, season, episode)}
                _cache_write(title, season, episode, out)
                return dict(out, count=c.get("count", 0), items=c.get("items", []))
            empties.append(f"match:{eid}:0")
    except Exception:  # noqa: BLE001
        pass
    return {"matched": bool(empties), "episode_id": 0, "count": 0, "items": [],
            "reason": "no_comments" if empties else "no_match",
            "tried": empties}


# ---------------------------------------------------------------- ASS 字幕轨
# fnOS 官方客户端的播放器（ijkplayer + 静态 libass）能渲染 ASS：libijkplayer.so 里
# 有 ass_render_frame / IjkMediaPlayer_libAssRerender。把弹幕写成 ASS 的 \move
# 事件，就能在官方 App 里得到真正滚动的弹幕，而不用改 App。
ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: DM,Noto Sans CJK SC,{fs},&H00FFFFFF,&H00FFFFFF,&H00141414,&H00000000,0,0,0,0,100,100,0,0,1,{ol},0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

ASS_MAX = 3000          # 单集最多写多少条（防超大文件拖慢客户端）
ASS_SCROLL_S = 9.0      # 滚动一条的存活时间
ASS_LANE_H = 58         # 车道高度（1080p）
ASS_TOP_RESERVE = 0.62  # 只占上方 62% 区域，避免挡住字幕

# 字幕轨 guid 前缀：官方 App 靠它识别「这条字幕是我们生成的弹幕」。
_DM_SUB_PREFIX = "danmaku."
# 上层（app.py）判断「客户端选中的是弹幕字幕」时要用，别再摸私有名字。
SUB_PREFIX = _DM_SUB_PREFIX


def _ass_time(sec: float) -> str:
    sec = max(0.0, float(sec or 0))
    h = int(sec // 3600)
    m = int(sec % 3600 // 60)
    s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _ass_text(s: str) -> str:
    return (str(s or "").replace("\\", "／").replace("{", "(").replace("}", ")")
            .replace("\r", " ").replace("\n", " ").strip())


def _ass_color(rgb: int) -> str:
    try:
        c = int(rgb) & 0xFFFFFF
    except (TypeError, ValueError):
        c = 0xFFFFFF
    r, g, b = (c >> 16) & 0xFF, (c >> 8) & 0xFF, c & 0xFF
    return f"&H00{b:02X}{g:02X}{r:02X}&"


def ass_for(items: list[dict], *, width: int = 1920, height: int = 1080,
            font_size: int = 44, title: str = "", offset: float = 0.0) -> str:
    """把归一化弹幕写成 ASS 字幕：滚动用 \\move，顶部/底部用 \\an8/\\an2 固定。"""
    fs = int(font_size)
    ol = max(1, round(fs * 0.055 * 2))
    head = ASS_HEADER.format(w=width, h=height, fs=fs, ol=ol)
    if title:
        head = head.replace("[Events]", f"; {_ass_text(title)}\n[Events]", 1)
    lanes = max(1, int(height * ASS_TOP_RESERVE // ASS_LANE_H))
    step = ASS_SCROLL_S * 1000.0 / lanes          # 车道错峰，避免同刻挤在一起
    lines: list[str] = []
    lane_free: list[float] = [0.0] * lanes         # 每条车道上一条的结束时间
    top_ts = 0.0
    for it in (items or [])[:ASS_MAX]:
        try:
            t = float(it.get("time") or 0) + offset
        except (TypeError, ValueError):
            continue
        if t < 0:
            continue
        text = _ass_text(it.get("text") or "")
        if not text:
            continue
        color = _ass_color(it.get("color") or 0xFFFFFF)
        mode = int(it.get("mode") or 1) if str(it.get("mode") or "1").isdigit() else 1
        # 文本宽度估算：CJK 约 1em，ASCII 约 0.55em
        wpx = sum(0.55 if ord(ch) < 128 else 1.0 for ch in text) * fs
        if mode == 5:                               # 顶部固定
            lines.append(f"Dialogue: 0,{_ass_time(t)},{_ass_time(t + 4.5)},"
                         f"DM,,0,0,0,,{{\\an8\\pos({width // 2},{int(height * 0.06)})\\c{color}}}{text}")
            continue
        if mode == 4:                               # 底部固定
            lines.append(f"Dialogue: 0,{_ass_time(t)},{_ass_time(t + 4.5)},"
                         f"DM,,0,0,0,,{{\\an2\\pos({width // 2},{int(height * 0.94)})\\c{color}}}{text}")
            continue
        # 滚动：挑一条最早空出来的车道
        lane = min(range(lanes), key=lambda i: lane_free[i])
        if t < lane_free[lane]:
            t = lane_free[lane]                     # 同车道排到上一条之后
        y = 18 + lane * ASS_LANE_H
        dur = max(4.0, (width + wpx) / 220.0)
        lane_free[lane] = t + dur * 0.92
        x0, x1 = width + int(wpx * 0.1), -int(wpx) - 10
        lines.append(f"Dialogue: 0,{_ass_time(t)},{_ass_time(t + dur)},"
                     f"DM,,0,0,0,,{{\\move({x0},{y},{x1},{y})\\c{color}}}{text}")
    return head + "\n".join(lines) + ("\n" if lines else "")


# ---------------------------------------------------------------- 对外小工具
# 上层（app.py）只依赖这几个判定，别再直接摸私有名字，方便以后换实现。

def external() -> bool:
    """填了外部实例地址（此时不本地安装、不做进程管理）。"""
    return _external()


def autostart() -> bool:
    return _autostart_on()


def available() -> bool:
    """播放链路是否该挂弹幕：总开关打开，且外部实例或本地服务在跑。

    总开关必须**同时**管住已有进程：否则用户在管理页关掉弹幕后，因为进程
    还在跑、``available()`` 仍为真，浮层和字幕轨会继续出现。
    """
    try:
        return bool(enabled() and (_external() or running()))
    except Exception:
        return False


def sub_guid(title: str, season: int, episode: int, fmt: str = "srt") -> str:
    """字幕轨 guid 里编码「片名+季+集+格式」，App 侧按 guid 回来取内容时自解释。

    格式一并编码，是为了同一个 guid 前缀能同时挂「VTT」「SRT」两条轨：
    各客户端认的格式不一样（iOS 原生只吃 VTT，ffmpeg/ijk 系 SRT 更稳），
    让用户在字幕菜单里挑，比我们猜要可靠。
    """
    raw = json.dumps([str(title), int(season or 0), int(episode or 0),
                      str(fmt or "srt")], ensure_ascii=False).encode("utf-8")
    return _DM_SUB_PREFIX + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def sub_decode(guid: str) -> tuple[str, int, int, str] | None:
    body = guid[len(_DM_SUB_PREFIX):] if guid.startswith(_DM_SUB_PREFIX) else ""
    if not body:
        return None
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        parts = json.loads(raw.decode("utf-8"))
        title, season, episode = parts[0], parts[1], parts[2]
        fmt = str(parts[3]) if len(parts) > 3 else "srt"
        return str(title), int(season), int(episode), fmt
    except Exception:
        return None


def ass_for_episode(data: dict, *, width: int = 1920, height: int = 1080,
                    offset: float = 0.0, title: str = "") -> str:
    """取配置里的字号，把 for_title 的结果写成 ASS。"""
    try:
        fs = int(config.get().get("danmaku_font_size") or 44)
    except Exception:
        fs = 44
    return ass_for(data.get("items") or [], width=width, height=height,
                   font_size=max(16, min(72, fs)), title=title, offset=offset)


def _srt_time(sec: float) -> str:
    ms = max(0, int(round(float(sec or 0) * 1000)))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


# 字幕形态（SRT/VTT）的节奏控制。弹幕本身一秒能来好几条，直接摊成字幕会
# 同屏叠出七八行，根本没法看；这里按「一次只留一行」抽稀：
#   * 两条字幕的起始时间至少隔 _SUB_GAP 秒（密的地方后面的直接丢掉）
#   * 每条最多显示 _SUB_HOLD 秒，剩下的留白给眼睛喘气
_SUB_GAP = 2.0
_SUB_HOLD = 1.7


def _cue_rows(items: list[dict], offset: float,
              min_gap: float = 0.0,
              limit: int | None = ASS_MAX) -> list[tuple[float, str]]:
    """归一化成 (起始秒, 文本)；同刻同文折叠，文本里不许出现 ``-->``。

    ``min_gap`` > 0 时按起始时间抽稀，保证前后两条不会同时出现在屏幕上。
    ``limit=None`` 表示不预截断——字幕形态本来就要抽稀，先砍成 3000 条会把
    后半集的弹幕全丢掉（实测「伟大的长征」3000 条只覆盖到第 3.5 分钟）。
    """
    rows: list[tuple[float, str]] = []
    seen: set[tuple[float, str]] = set()
    src = items or [] if limit is None else (items or [])[:limit]
    for it in src:
        try:
            t = float(it.get("time") or 0) + offset
        except (TypeError, ValueError):
            continue
        text = (_ass_text(it.get("text") or "")
                .replace("<", "＜").replace(">", "＞").replace("-->", "→"))
        if t < 0 or not text:
            continue
        key = (round(t, 3), text)
        if key in seen:
            continue
        seen.add(key)
        rows.append((t, text))
    rows.sort(key=lambda r: r[0])
    if min_gap > 0 and rows:
        picked: list[tuple[float, str]] = []
        last = rows[0][0] - min_gap
        for t, text in rows:
            if t - last < min_gap:
                continue
            picked.append((t, text))
            last = t
        rows = picked
    return rows


def _cue_span(rows: list[tuple[float, str]], i: int,
              max_len: float = 4.0,
              min_len: float = 0.7) -> tuple[float, float]:
    """第 i 条的时间窗：下一条到来之前收尾，超长截断（不推时间轴）。"""
    t = rows[i][0]
    end = t + max_len
    if i + 1 < len(rows):
        end = min(end, rows[i + 1][0])
    if end - t < min_len:
        end = t + min_len
    return t, end


def srt_for(items: list[dict], *, offset: float = 0.0) -> str:
    """把弹幕写成 SRT（SubRip）。

    一条一条往下排，但**不推时间轴**：下一条到来之前就收尾。字幕形态同一
    时刻只允许一行，所以按 ``_SUB_GAP`` 抽稀，密的地方只留一条。
    """
    rows = _cue_rows(items, offset, min_gap=_SUB_GAP, limit=None)
    # 行尾必须是 CRLF：官方外挂字幕（库里真实 .srt）就是 CRLF，而按
    # ``\r\n`` 切行的解析器遇到纯 LF 会把整份文件当成一行 → 「字幕解析失败」。
    nl = "\r\n"
    cues: list[str] = []
    for i, (_, text) in enumerate(rows):
        t, end = _cue_span(rows, i, max_len=_SUB_HOLD)
        cues.append(f"{i + 1}{nl}{_srt_time(t)} --> {_srt_time(end)}{nl}{text}")
    return (nl + nl).join(cues) + nl if cues else ""


def vtt_for(items: list[dict], *, offset: float = 0.0) -> str:
    """把弹幕写成 WebVTT（iOS 的 AVPlayer 原生只吃这个，SRT 要它自己转）。

    与 SRT 同一套时间轴，只是时间用点做小数分隔、文件头必须有 ``WEBVTT``。
    """
    rows = _cue_rows(items, offset, min_gap=_SUB_GAP, limit=None)
    nl = "\r\n"
    cues: list[str] = []
    for i, (_, text) in enumerate(rows):
        t, end = _cue_span(rows, i, max_len=_SUB_HOLD)
        a = _srt_time(t).replace(",", ".")
        b = _srt_time(end).replace(",", ".")
        cues.append(f"{a} --> {b}{nl}{text}")
    head = "WEBVTT" + nl + nl
    return head + ((nl + nl).join(cues) + nl if cues else "")


def srt_for_episode(data: dict, *, offset: float = 0.0) -> str:
    return srt_for(data.get("items") or [], offset=offset)


def vtt_for_episode(data: dict, *, offset: float = 0.0) -> str:
    return vtt_for(data.get("items") or [], offset=offset)
