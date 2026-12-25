#!/usr/bin/env python3
"""应用自更新：下载 GitHub Release 的 FPK、校验 sha256 后热替换升级。

参考 fnmedia-ext 的更新逻辑（安全 / 可逆优先）：
- 只读 GitHub 官方 Release 资产：本仓库的 ``*.fpk`` 与同名 ``.sha256``；
- 下载后强制 sha256 校验，不符则拒绝安装；
- 通过 ``systemd-run`` 瞬态单元执行自包含热替换（独立于本服务 cgroup，
  停 fnmedia-ext 不会杀掉它）：停服 → 解包 FPK → rsync 覆盖代码（保留
  .venv / state / 用户数据）→ deploy/install.sh 重新渲染单元并重启；
- 进度落盘，服务重启后管理页仍能读到「下载中 / 安装中 / 完成 / 失败」。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
MAX_DOWNLOAD = 200 * 1024 * 1024
DOWNLOAD_TIMEOUT = 180.0
_ALLOWED_HOSTS = ("github.com", "objects.githubusercontent.com",
                  "raw.githubusercontent.com")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
_DONE_TTL = 300.0
_INSTALL_WATCHDOG = 600.0
_LOCK = threading.Lock()
_TASK: asyncio.Task | None = None

_STATE: dict = {
    "status": "idle",          # idle | downloading | installing | done | error
    "progress": "",
    "version": "",             # 目标版本
    "previous": "",
    "updated_version": "",
    "last_error": "",
    "finished_at": 0.0,
    "work_dir": "",
    "apply_result_path": "",
    "install_started": 0.0,
    "update_unit": "",
}


class HotUpdateError(RuntimeError):
    """热更新失败（网络 / 校验 / 包内容不合法），消息可直接展示给用户。"""


def _state_dir() -> Path:
    base = Path(os.environ.get("FNOS_MEDIA_STATE") or (ROOT / "state")) / "update"
    if base.is_symlink():
        raise HotUpdateError(f"{base} 是符号链接，拒绝使用")
    base.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(base, 0o700)
    except OSError:
        pass
    return base


def _state_file() -> Path:
    return _state_dir() / "state.json"


def _persist() -> None:
    try:
        path = _state_file()
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".state.",
                                   suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(dict(_STATE), fh, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, str(path))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except Exception:  # noqa: BLE001 - 进度落盘失败不影响主流程
        pass


def _apply_result_text() -> str:
    path = str(_STATE.get("apply_result_path") or "")
    if not path:
        return ""
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _unit_active(unit: str) -> bool:
    if not unit or not shutil.which("systemctl"):
        return False
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", unit],
                              timeout=5).returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _reconcile_state() -> bool:
    """核对独立升级脚本的真实结果；不提前报成功。"""
    changed = False
    status = _STATE.get("status")
    result = _apply_result_text()
    if status == "downloading":
        # 下载任务还在跑时，运行期轮询不能把它误判成「重启中断」；
        # 只有服务重启恢复（此时 _TASK 不存在）或任务异常消失才判定失败。
        if _TASK is not None and not _TASK.done():
            return changed
        _STATE.update(status="error",
                      progress="下载阶段被重启中断，请重新发起更新",
                      last_error="更新在下载阶段被重启中断",
                      finished_at=time.time())
        changed = True
    elif status in ("installing", "done"):
        if result.startswith("OK "):
            ver = result[3:].strip()
            if status != "done" or (ver and _STATE.get("updated_version") != ver):
                _STATE.update(status="done", progress="更新完成，服务已重启",
                              updated_version=ver or _STATE.get("updated_version", ""),
                              finished_at=time.time(), last_error="")
                changed = True
        elif result.startswith("FAIL"):
            err = result[4:].strip() or "独立升级脚本执行失败"
            if status != "error" or _STATE.get("last_error") != err:
                _STATE.update(status="error", progress=f"更新失败：{err}",
                              last_error=err, finished_at=time.time())
                changed = True
        else:
            started = float(_STATE.get("install_started") or 0.0)
            elapsed = time.time() - started if started else 0.0
            if started and elapsed > _INSTALL_WATCHDOG \
                    and not _unit_active(str(_STATE.get("update_unit") or "")):
                _STATE.update(status="error",
                              progress="更新脚本无结果且已超时，判定失败",
                              last_error="安装看门狗超时（脚本未产出结果）",
                              finished_at=time.time())
                changed = True
            elif status == "installing":
                _STATE["progress"] = "正在应用更新，等待脚本结果确认…"
    if _STATE.get("status") == "done":
        finished = float(_STATE.get("finished_at") or 0.0)
        if not finished or time.time() - finished > _DONE_TTL:
            _STATE.update(status="idle", progress="", last_error="")
            changed = True
    return changed


def _restore() -> None:
    """启动时从落盘进度恢复（升级会重启服务）。"""
    try:
        path = _state_file()
        if path.exists():
            snap = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(snap, dict):
                for key in list(_STATE):
                    if key in snap:
                        _STATE[key] = snap[key]
        if _reconcile_state():
            _persist()
    except Exception:  # noqa: BLE001
        pass


def _snapshot() -> dict:
    return {key: _STATE.get(key) for key in (
        "status", "progress", "version", "previous", "updated_version",
        "last_error", "finished_at")}


def status() -> dict:
    with _LOCK:
        if _reconcile_state():
            _persist()
        return _snapshot()


def _validate_url(url: str) -> str:
    url = str(url or "").strip()
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in _ALLOWED_HOSTS:
        raise HotUpdateError("安装包地址不在允许的 GitHub 域名内")
    return url


def find_package(update: dict | None) -> dict | None:
    """从 release 信息里挑出统一安装包（.fpk）及同名 .sha256 附件。"""
    update = update or {}
    pkg = update.get("pkg")
    if isinstance(pkg, dict) and pkg.get("url"):
        return pkg
    assets = [a for a in (update.get("assets") or []) if isinstance(a, dict)]
    picked = None
    for asset in assets:
        name = str(asset.get("name") or "")
        if not name.endswith(".fpk") or "-slim.fpk" in name:
            continue
        picked = {"name": name, "url": str(asset.get("url") or ""),
                  "size": int(asset.get("size") or 0)}
        if name == f"fnmedia-ext-{str(update.get('latest') or '').strip()}.fpk":
            break
    if not picked or not picked["url"]:
        return None
    for asset in assets:
        if str(asset.get("name") or "") == picked["name"] + ".sha256":
            picked["sum_name"] = str(asset.get("name") or "")
            picked["sum_url"] = str(asset.get("url") or "")
            break
    return picked


async def _download(client: httpx.AsyncClient, url: str, dest: Path,
                    total_hint: int = 0) -> None:
    _validate_url(url)
    part = dest.with_suffix(dest.suffix + ".part")
    got = 0
    try:
        async with client.stream("GET", url, follow_redirects=True,
                                 headers={"User-Agent": "fnmedia-ext-updater"}) as resp:
            if resp.status_code != 200:
                raise HotUpdateError(f"下载安装包失败：HTTP {resp.status_code}")
            total = int(resp.headers.get("content-length") or total_hint or 0)
            if total > MAX_DOWNLOAD:
                raise HotUpdateError("安装包超过大小上限")
            if total:
                with _LOCK:
                    _STATE["progress"] = (
                        f"正在下载安装包 0%（0.0 / {total / 1048576:.1f} MB）…")
                _persist()
            last_pct = -1
            last_persist = 0.0
            with part.open("wb") as fh:
                async for chunk in resp.aiter_bytes(1 << 18):
                    if not chunk:
                        continue
                    got += len(chunk)
                    if got > MAX_DOWNLOAD:
                        raise HotUpdateError("安装包超过大小上限")
                    fh.write(chunk)
                    now = time.monotonic()
                    if total:
                        pct = got * 100 // total
                        if pct != last_pct:
                            last_pct = pct
                            with _LOCK:
                                _STATE["progress"] = (
                                    f"正在下载安装包 {pct}%"
                                    f"（{got / 1048576:.1f} / {total / 1048576:.1f} MB）…")
                            # 1% 更新一次内存进度，落盘最多 2 次/秒，避免频繁 fsync。
                            if now - last_persist >= 0.5 or pct == 100:
                                last_persist = now
                                _persist()
                    elif now - last_persist >= 0.5:
                        last_persist = now
                        with _LOCK:
                            _STATE["progress"] = (
                                f"正在下载安装包（{got / 1048576:.1f} MB）…")
                        _persist()
            if total and got != total:
                raise HotUpdateError(f"下载不完整（{got}/{total}）")
        part.replace(dest)
    except HotUpdateError:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    except Exception as exc:  # noqa: BLE001
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        raise HotUpdateError(f"下载安装包失败：{type(exc).__name__}") from exc


async def _fetch_sha(client: httpx.AsyncClient, url: str) -> str:
    """读取 .sha256 校验文件。

    刚下载完 24MB 安装包后，原连接池里的空闲连接可能已被 GitHub CDN 关闭，
    复用会抛 RemoteProtocolError；校验文件很小，这里改用独立连接并重试。
    """
    _validate_url(url)
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(
                    timeout=httpx.Timeout(60.0, connect=15.0),
                    follow_redirects=True, trust_env=False) as solo:
                resp = await solo.get(
                    url, headers={"User-Agent": "fnmedia-ext-updater",
                                  "Connection": "close"})
                resp.raise_for_status()
            token = (resp.text.strip().split() or [""])[0].lower()
            if not re.fullmatch(r"[0-9a-f]{64}", token):
                raise HotUpdateError("校验文件格式不正确")
            return token
        except HotUpdateError:
            raise
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < 2:
                await asyncio.sleep(0.8 * (attempt + 1))
    raise HotUpdateError(f"下载校验文件失败：{type(last_exc).__name__}") from last_exc


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_member(name: str) -> str:
    text = str(name or "").replace("\\", "/")
    parts = [p for p in text.split("/") if p]
    if not parts or text.startswith("/") or ".." in parts:
        raise HotUpdateError("安装包路径不合法")
    return "/".join(parts)


def extract_fpk(pkg: Path, dest: Path) -> Path:
    """解开 FPK：外层 app.tgz，内层 repo/；只取 repo/ 下的普通文件。"""
    dest.mkdir(parents=True, exist_ok=True)
    app_tgz = dest / "app.tgz"
    try:
        with tarfile.open(pkg, "r:gz") as outer:
            member = None
            for item in outer.getmembers():
                if _safe_member(item.name) == "app.tgz":
                    member = item
                    break
            if member is None or not member.isfile():
                raise HotUpdateError("安装包结构异常：缺少 app.tgz")
            src = outer.extractfile(member)
            if src is None:
                raise HotUpdateError("安装包结构异常：无法读取 app.tgz")
            with app_tgz.open("wb") as fh:
                shutil.copyfileobj(src, fh)
    except HotUpdateError:
        raise
    except (tarfile.TarError, OSError) as exc:
        raise HotUpdateError(f"安装包不是有效的 FPK：{type(exc).__name__}") from exc

    repo = dest / "repo"
    try:
        with tarfile.open(app_tgz, "r:gz") as inner:
            for item in inner.getmembers():
                name = _safe_member(item.name)
                if not name.startswith("repo/"):
                    continue
                if item.isdir():
                    continue
                if not item.isfile():
                    raise HotUpdateError("安装包包含符号链接或特殊文件，已拒绝")
                target = dest.joinpath(*name.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                src = inner.extractfile(item)
                if src is None:
                    continue
                with target.open("wb") as fh:
                    shutil.copyfileobj(src, fh)
    except HotUpdateError:
        raise
    except (tarfile.TarError, OSError) as exc:
        raise HotUpdateError(f"解包 app.tgz 失败：{type(exc).__name__}") from exc
    if not (repo / "VERSION").is_file() or not (repo / "proxy" / "app.py").is_file():
        raise HotUpdateError("安装包内容不完整（缺少 VERSION 或 proxy/app.py）")
    if not (repo / "deploy" / "install.sh").is_file():
        raise HotUpdateError("安装包内容不完整（缺少 deploy/install.sh）")
    return repo


def _write_apply_script(work: Path, repo: Path, target: str) -> Path:
    if not _SAFE_NAME.fullmatch(target):
        raise HotUpdateError("目标版本号不合法")
    script = work / "apply-update.sh"
    marker = work / "apply-result"
    body = f"""#!/usr/bin/env bash
# fnmedia-ext 自更新热替换（systemd-run 瞬态单元执行，独立于服务 cgroup）。
set -uo pipefail
WORK={shlex.quote(str(work))}
SRC={shlex.quote(str(repo))}
ROOT={shlex.quote(str(ROOT))}
MARK={shlex.quote(str(marker))}
TARGET={shlex.quote(target)}
exec >"$WORK/apply.log" 2>&1
echo "[upd] start $(date -Is) target=$TARGET"
fail(){{ echo "[upd] FAIL: $*"; echo "FAIL $*" > "$MARK"; exit 1; }}
[ -f "$SRC/VERSION" ] || fail "缺少 VERSION"
NEWVER="$(tr -d '[:space:]' < "$SRC/VERSION")"
[ "$NEWVER" = "$TARGET" ] || fail "版本不一致：$NEWVER != $TARGET"
systemctl stop fnmedia-ext.service || true
sleep 2
if command -v rsync >/dev/null 2>&1; then
  rsync -a --exclude='.venv/' --exclude='state/' --exclude='__pycache__/' \\
    --exclude='*.pyc' --exclude='.git/' --exclude='.workbuddy*' --exclude='dist/' \\
    "$SRC/" "$ROOT/" || fail "rsync 覆盖代码失败"
else
  ( cd "$SRC" && tar --exclude='.venv' --exclude='state' --exclude='__pycache__' \\
      --exclude='*.pyc' --exclude='.git' --exclude='dist' -cf - . ) \\
    | ( cd "$ROOT" && tar -xf - ) || fail "tar 覆盖代码失败"
fi
find "$ROOT/proxy" -name '__pycache__' -type d -prune -exec rm -rf {{}} + 2>/dev/null || true
bash "$ROOT/deploy/install.sh" || fail "install.sh 启动失败"
sleep 2
if systemctl is-active --quiet fnmedia-ext.service; then
  echo "OK $NEWVER" > "$MARK"
  echo "[upd] OK $NEWVER"
else
  fail "服务未正常启动"
fi
"""
    script.write_text(body, encoding="utf-8")
    script.chmod(0o755)
    return script


def _launch_updater(work: Path, repo: Path, target: str) -> dict:
    script = _write_apply_script(work, repo, target)
    marker = work / "apply-result"
    try:
        marker.unlink(missing_ok=True)
    except OSError:
        pass
    unit = f"fnmedia-ext-auto-update-{int(time.time())}.service"
    if shutil.which("systemd-run"):
        cmd = ["systemd-run", "--unit", unit, "--collect",
               "--description", "fnmedia-ext self update",
               "/bin/bash", str(script)]
        stored_unit = unit
    else:
        cmd = ["setsid", "/bin/bash", str(script)]
        stored_unit = ""
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except Exception as exc:  # noqa: BLE001
        raise HotUpdateError(f"无法启动升级脚本：{type(exc).__name__}") from exc
    time.sleep(1.2)
    return {
        "work_dir": str(work),
        "apply_result_path": str(marker),
        "install_started": time.time(),
        "update_unit": stored_unit,
    }


async def _run_update(pkg: dict, target: str) -> None:
    work: Path | None = None
    client = httpx.AsyncClient(
        timeout=httpx.Timeout(DOWNLOAD_TIMEOUT, connect=15.0),
        follow_redirects=True, trust_env=False)
    try:
        base = _state_dir()
        work = Path(tempfile.mkdtemp(prefix="run-", dir=str(base)))
        os.chmod(work, 0o700)
        with _LOCK:
            _STATE.update(work_dir=str(work), progress="正在下载安装包…")
        _persist()
        pkg_path = work / (pkg.get("name") or "fnmedia-ext.fpk")
        await _download(client, pkg["url"], pkg_path, int(pkg.get("size") or 0))
        with _LOCK:
            _STATE.update(progress="正在下载校验文件…")
        _persist()
        sum_url = str(pkg.get("sum_url") or "")
        if not sum_url:
            raise HotUpdateError("Release 缺少 .sha256 校验附件，已中止")
        want = await _fetch_sha(client, sum_url)
        if _sha256_file(pkg_path) != want:
            raise HotUpdateError("sha256 校验不一致，已中止安装")
        with _LOCK:
            _STATE.update(progress="正在解包校验…")
        _persist()
        repo = extract_fpk(pkg_path, work / "extract")
        got = (repo / "VERSION").read_text(encoding="utf-8").strip()
        if got != target:
            raise HotUpdateError(f"安装包版本不匹配：包内 {got}，发布版本 {target}")
        with _LOCK:
            _STATE.update(status="installing",
                          progress="正在应用更新（服务将短暂重启）…")
        _persist()
        launch = _launch_updater(work, repo, target)
        with _LOCK:
            _STATE.update(launch)
            _STATE["progress"] = "升级脚本已启动，等待执行结果确认…"
        _persist()
    except HotUpdateError as exc:
        with _LOCK:
            _STATE.update(status="error", progress=f"更新失败：{exc}",
                          last_error=str(exc), finished_at=time.time())
        _persist()
    except Exception as exc:  # noqa: BLE001
        with _LOCK:
            _STATE.update(status="error", progress=f"更新失败：{type(exc).__name__}",
                          last_error=f"{type(exc).__name__}: {exc}",
                          finished_at=time.time())
        _persist()
    finally:
        await client.aclose()


async def start_update(update_info: dict | None) -> dict:
    """启动一次下载校验 + 热替换；立即返回，前端轮询 status 看进度。"""
    global _TASK
    pkg = find_package(update_info)
    if not pkg or not pkg.get("url"):
        raise HotUpdateError("该版本未提供安装包，请前往发布页下载")
    target = str((update_info or {}).get("latest") or "").strip().lstrip("v")
    if not target:
        raise HotUpdateError("缺少目标版本号")
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        raise HotUpdateError("自更新需要以 root 运行")
    with _LOCK:
        if _STATE.get("status") in ("downloading", "installing"):
            raise HotUpdateError("已有更新任务在进行中")
        previous = ""
        try:
            previous = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        except OSError:
            pass
        _STATE.update(status="downloading", progress="正在下载安装包…",
                      version=target, previous=previous, updated_version="",
                      last_error="", finished_at=0.0, work_dir="",
                      apply_result_path="", install_started=0.0, update_unit="")
    _persist()
    _TASK = asyncio.create_task(_run_update(pkg, target))
    result = _snapshot()
    result["started"] = True
    return result


def cleanup_leftovers() -> None:
    """启动时恢复进度状态；清理过旧的更新工作目录。"""
    _restore()
    try:
        base = _state_dir()
        runs = sorted((p for p in base.iterdir() if p.is_dir()
                       and p.name.startswith("run-")),
                      key=lambda p: p.stat().st_mtime, reverse=True)
        for old in runs[5:]:
            shutil.rmtree(old, ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass
