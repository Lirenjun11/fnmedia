#!/usr/bin/env python3
from __future__ import annotations

import os
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAIN_SOCK = Path(os.environ.get("FNOS_MEDIA_MAIN_SOCK", "/var/run/trim_media.sock"))
UPSTREAM_SOCK = Path(os.environ.get("FNOS_MEDIA_UPSTREAM_SOCK",
                                   "/var/run/trim_media_upstream.sock"))
RUN_DIR = Path(os.environ.get("FNOS_MEDIA_RUN_DIR", "/run/fnmedia-ext"))
STAGING = RUN_DIR / "listen.sock"
GATEWAY = RUN_DIR / "fnmedia-ext.sock"
# 记录我们改名到 MAIN 的那个 socket 的 inode。跨进程判「MAIN 是不是自己」
# 只能靠它：官方服务会代理 /_ext/*，探针接口分不清对面是谁（见 docs）。
MARKER = RUN_DIR / "main.inode"

WATCH_INTERVAL = 2.0        # 巡检周期（秒）
WATCH_GRACE = 3             # 连续多少次探活失败才判定「假死」
BOOT_WAIT = 60.0            # 开机等官方 socket 出现的上限

_children: list[subprocess.Popen] = []
_staging_inode: int | None = None
_swapped = False


def health_ok(path: Path, timeout: float = 45.0, quiet: bool = False) -> bool:
    """探活：必须读到 200 + ``"ok"``。

    注意 ``recv`` 只读一次是不够的：uvicorn 先发响应头、再发 body（小响应也
    会分成两个包），只读一次会永远只拿到 header，于是健康检查一直失败、
    进程 45 秒后自退（unit 是 Restart=no，整个服务就停了）。这里循环读到
    连接关闭或读到 ``"ok"`` 为止。
    """
    deadline = time.monotonic() + timeout
    last = "no attempt"
    while time.monotonic() < deadline:
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(1.0)
            sock.connect(str(path))
            sock.sendall(b"GET /_ext/healthz HTTP/1.1\r\nHost: localhost\r\n"
                         b"Connection: close\r\n\r\n")
            chunks: list[bytes] = []
            while len(chunks) < 64:
                try:
                    data = sock.recv(4096)
                except (socket.timeout, TimeoutError):
                    break
                if not data:
                    break
                chunks.append(data)
                if b'"ok"' in b"".join(chunks):
                    break
            sock.close()
            blob = b"".join(chunks)
            last = blob[:120].decode("latin-1", "replace")
            if b"200" in blob and b'"ok"' in blob:
                return True
        except OSError as exc:
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(0.25)
    if not quiet:
        print(f"[fnmedia-ext] health check failed on {path}: {last}", flush=True)
    return False


def _socket_alive(path: Path) -> bool:
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(1.0)
        sock.connect(str(path))
        sock.sendall(b"GET / HTTP/1.0\r\n\r\n")
        data = sock.recv(64)
        sock.close()
        return bool(data)
    except OSError:
        return False


def _inode(path: Path) -> int | None:
    try:
        return path.stat().st_ino
    except OSError:
        return None


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _marker_read() -> int | None:
    try:
        return int(MARKER.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def _marker_write(inode: int | None) -> None:
    if inode is None:
        return
    try:
        RUN_DIR.mkdir(parents=True, exist_ok=True)
        MARKER.write_text(str(inode), encoding="ascii")
    except OSError:
        pass


def _marker_clear() -> None:
    _unlink(MARKER)


def _plan_prepare(*, has_main: bool, main_ours: bool, main_alive: bool,
                  has_upstream: bool, upstream_ours: bool) -> str:
    """启动前该对两条 socket 做什么（纯函数，便于单测）。

    返回：
    ``keep``               官方就在 MAIN，什么都不用做
    ``drop_upstream``      MAIN 已经是（活着的）官方，UPSTREAM 是残留
    ``restore``            MAIN 不在、UPSTREAM 是官方 → 把官方还回 MAIN
    ``drop_main_restore``  MAIN 是我们/已死的残留，UPSTREAM 是官方 → 删 MAIN 再还原
    ``drop_main_missing``  MAIN 是残留且没有官方可还原 → 只能删掉，等官方回来
    ``missing``            两条都没有，官方没起来
    """
    if not has_main:
        if not has_upstream:
            return "missing"
        if upstream_ours:
            # 上次中断在「官方已挪走、我们没接上」的半路，UPSTREAM 是我们自己的
            # 死 socket；不能把它当官方还回 MAIN（会造出一个没人接的黑洞）。
            return "drop_main_missing"
        return "restore"
    if main_ours or not main_alive:
        return "drop_main_restore" if has_upstream else "drop_main_missing"
    return "drop_upstream" if has_upstream else "keep"


def _prepare() -> None:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    ours = _staging_inode if _staging_inode is not None else _marker_read()
    main_inode = _inode(MAIN_SOCK)
    up_inode = _inode(UPSTREAM_SOCK)
    action = _plan_prepare(
        has_main=main_inode is not None,
        main_ours=ours is not None and main_inode == ours,
        main_alive=main_inode is not None and _socket_alive(MAIN_SOCK),
        has_upstream=up_inode is not None,
        upstream_ours=ours is not None and up_inode == ours,
    )
    if action == "keep":
        pass
    elif action == "drop_upstream":
        _unlink(UPSTREAM_SOCK)
    elif action == "restore":
        os.rename(UPSTREAM_SOCK, MAIN_SOCK)
    elif action == "drop_main_restore":
        _unlink(MAIN_SOCK)
        os.rename(UPSTREAM_SOCK, MAIN_SOCK)
    elif action == "drop_main_missing":
        _unlink(MAIN_SOCK)
        _unlink(UPSTREAM_SOCK)
    else:  # missing
        raise RuntimeError("未检测到官方飞牛影视 socket，放弃接管")
    if not MAIN_SOCK.exists() or not stat.S_ISSOCK(MAIN_SOCK.stat().st_mode):
        raise RuntimeError("未检测到官方飞牛影视 socket，放弃接管")
    _unlink(STAGING)
    _unlink(GATEWAY)


def _spawn() -> None:
    env = dict(os.environ)
    env["FNOS_MEDIA_UPSTREAM_SOCK"] = str(UPSTREAM_SOCK)
    cmd = [sys.executable, "-m", "uvicorn", "app:app", "--app-dir", str(ROOT / "proxy"),
           "--uds", str(STAGING), "--no-access-log", "--log-level", "warning"]
    _children.append(subprocess.Popen(cmd, cwd=str(ROOT / "proxy"), env=env))
    gateway = subprocess.Popen(
        [sys.executable, str(ROOT / "proxy" / "webui_gateway.py"),
         str(ROOT), str(MAIN_SOCK)], cwd=str(ROOT), env=env)
    _children.append(gateway)


def _swap() -> None:
    global _staging_inode, _swapped
    _staging_inode = STAGING.stat().st_ino
    os.chmod(STAGING, 0o666)
    os.rename(MAIN_SOCK, UPSTREAM_SOCK)
    try:
        os.rename(STAGING, MAIN_SOCK)
    except OSError:
        # 半路失败绝不能留「MAIN 没人监听」的黑洞：立刻把官方还回去。
        try:
            os.rename(UPSTREAM_SOCK, MAIN_SOCK)
        except OSError:
            pass
        raise
    _swapped = True
    _marker_write(_staging_inode)


def _restore_official() -> bool:
    """把官方 socket 尽量还回 MAIN（宁可扩展不生效，也不能让影视不可用）。"""
    global _swapped
    ours = _staging_inode if _staging_inode is not None else _marker_read()
    for _ in range(3):
        main_inode = _inode(MAIN_SOCK)
        up_inode = _inode(UPSTREAM_SOCK)
        if main_inode is not None and ours is not None and main_inode == ours:
            _unlink(MAIN_SOCK)          # MAIN 是我们的 → 摘掉，露出真正的官方
            continue
        if up_inode is None:
            break
        if ours is not None and up_inode == ours:
            _unlink(UPSTREAM_SOCK)      # UPSTREAM 是残留的我们，不是官方
            continue
        if main_inode is not None:
            _unlink(UPSTREAM_SOCK)      # MAIN 已是官方，UPSTREAM 多余
            break
        os.rename(UPSTREAM_SOCK, MAIN_SOCK)
        break
    _swapped = False
    _marker_clear()
    return MAIN_SOCK.exists()


def _kill_children() -> None:
    for child in list(_children):
        try:
            child.terminate()
        except OSError:
            pass
    for child in list(_children):
        try:
            child.wait(timeout=6)
        except Exception:  
            try:
                child.kill()
            except OSError:
                pass
    _children.clear()


def _recover(reason: str) -> bool:
    """拓扑错位/子进程退出/假死后的自愈：先保官方可用，再重新接管。"""
    print(f"[fnmedia-ext] watchdog: {reason}; recovering", flush=True)
    # 顺序很关键：先把官方还回 MAIN（客户端立刻可用），再杀我们残留的 listener。
    _restore_official()
    _kill_children()
    for attempt in range(1, 4):
        try:
            _prepare()
            _spawn()
            if health_ok(STAGING, timeout=30.0, quiet=True):
                _swap()
                print("[fnmedia-ext] watchdog: takeover restored", flush=True)
                return True
            print(f"[fnmedia-ext] watchdog: health retry {attempt} failed", flush=True)
        except Exception as exc:  
            print(f"[fnmedia-ext] watchdog: retry {attempt} "
                  f"{type(exc).__name__}: {exc}", flush=True)
        _restore_official()
        _kill_children()
        time.sleep(3.0)
    print("[fnmedia-ext] watchdog: round failed, will retry", flush=True)
    return False


def _shutdown(*_args) -> None:
    _restore_official()
    _kill_children()
    sys.exit(0)


def main() -> int:
    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    deadline = time.monotonic() + BOOT_WAIT
    while True:
        try:
            _prepare()
            break
        except RuntimeError as exc:
            if time.monotonic() >= deadline:
                print(f"[fnmedia-ext] {exc}", flush=True)
                return 1
            # 开机顺序不保证：官方可能还在起，等它把 socket 建出来。
            print(f"[fnmedia-ext] waiting for official socket: {exc}", flush=True)
            time.sleep(2.0)
    _spawn()
    if not health_ok(STAGING):
        _shutdown()
        return 1
    _swap()
    print("[fnmedia-ext] takeover active", flush=True)
    fails = 0
    while True:
        time.sleep(WATCH_INTERVAL)
        if any(child.poll() is not None for child in _children):
            _recover("child exited")
            fails = 0
            continue
        inode = _inode(MAIN_SOCK)
        if inode is None:
            _recover("main socket missing")
            fails = 0
            continue
        if _staging_inode is None or inode != _staging_inode:
            # 官方自己重启会 unlink+rebind MAIN，把我们的路径顶掉；此时客户端
            # 还能用官方，但扩展已被旁路 —— 重新接管一次。
            _recover("main socket replaced")
            fails = 0
            continue
        if health_ok(MAIN_SOCK, timeout=6.0, quiet=True):
            fails = 0
            continue
        fails += 1
        if fails >= WATCH_GRACE:
            _recover("main socket unresponsive")
            fails = 0


if __name__ == "__main__":
    raise SystemExit(main())
