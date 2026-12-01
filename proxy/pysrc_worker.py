#!/usr/bin/env python3
"""TVBox Python 源（``class Spider``）执行器：一次调用一个子进程。

调用方（``pysrc.py``）通过 stdin 送一份 JSON：

    {"code": "源文件全文", "method": "categoryContent",
     "args": ["20", "1", True, {}], "extend": ""}

子进程 exec 源码、实例化 ``Spider``、调一次方法，把结果按
``@@FNMEDIA@@{"ok":true,"data":...}`` 打到 stdout。之所以打标记而不是直接
print，是因为源自己经常 ``print`` 调试信息，裸 JSON 会被污染。

**为什么用子进程**：源是第三方代码，可能死循环、也可能 ``sys.exit``；
跑在 uvicorn 进程里等于把整个插件交给它。子进程被杀只影响这一次调用。
"""
from __future__ import annotations

import json
import sys
import traceback
import types

MARK = "@@FNMEDIA@@"
MAX_OUT = 32 * 1024 * 1024


def _stub_base() -> None:
    """给 ``from base.spider import Spider as BaseSpider`` 兜个底。

    TVBox 客户端里 ``base.spider`` 是宿主自带的基类，独立跑没有它；
    源普遍写成 ``try/except``，但没写兜底的那部分也能靠这个 stub 跑起来。
    """
    if "base" in sys.modules or "base.spider" in sys.modules:
        return
    base = types.ModuleType("base")
    spider_mod = types.ModuleType("base.spider")

    class Spider:
        def __init__(self, *args, **kwargs):
            pass

        def init(self, extend=""):
            return None

        def getName(self):
            return "pysrc"

        def isVideoFormat(self, url):
            return False

        def manualVideoCheck(self):
            return False

        def localProxy(self, param):
            return None

    spider_mod.Spider = Spider
    base.spider = spider_mod
    sys.modules["base"] = base
    sys.modules["base.spider"] = spider_mod


def _emit(payload: dict) -> None:
    text = json.dumps(payload, ensure_ascii=False, default=str)
    sys.stdout.write("\n" + MARK + text + "\n")
    sys.stdout.flush()


def main() -> int:
    raw = sys.stdin.buffer.read()
    try:
        task = json.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - 协议错误直接回报
        _emit({"ok": False, "error": f"bad payload: {exc}"})
        return 0

    code = str(task.get("code") or "")
    method = str(task.get("method") or "")
    args = task.get("args") or []
    extend = str(task.get("extend") or "")
    if not code or not method:
        _emit({"ok": False, "error": "missing code/method"})
        return 0

    _stub_base()
    module = types.ModuleType("fnmedia_pysrc")
    module.__dict__["__file__"] = "<py-source>"
    try:
        exec(compile(code, "<py-source>", "exec"), module.__dict__)
    except Exception as exc:  # noqa: BLE001 - 源码语法/import 错误
        _emit({"ok": False, "error": f"load failed: {type(exc).__name__}: {exc}",
               "trace": traceback.format_exc()[-2000:]})
        return 0

    cls = module.__dict__.get("Spider")
    if not isinstance(cls, type):
        _emit({"ok": False, "error": "源里没有 class Spider"})
        return 0

    spider = None
    try:
        spider = cls()
        init = getattr(spider, "init", None)
        if callable(init):
            try:
                init(extend)
            except TypeError:
                init()
        fn = getattr(spider, method, None)
        if not callable(fn):
            _emit({"ok": False, "error": f"Spider 没有方法 {method}"})
            return 0
        result = fn(*args)
    except Exception as exc:  # noqa: BLE001 - 源内部异常
        _emit({"ok": False, "error": f"{method}: {type(exc).__name__}: {exc}",
               "trace": traceback.format_exc()[-2000:]})
        return 0
    finally:
        try:
            destroy = getattr(spider, "destroy", None)
            if callable(destroy):
                destroy()
        except Exception:  # noqa: BLE001 - 清理失败不影响结果
            pass

    # TVBox 约定方法返回 JSON 字符串；也允许源直接返 dict/list。
    if isinstance(result, (bytes, bytearray)):
        result = result.decode("utf-8", "replace")
    if isinstance(result, str):
        text = result.strip()
        if text[:1] in ("{", "["):
            try:
                result = json.loads(text)
            except ValueError:
                pass
    try:
        size = len(json.dumps(result, ensure_ascii=False, default=str))
    except Exception:  # noqa: BLE001 - 不可序列化时按字符串回传
        result = str(result)
        size = len(result)
    if size > MAX_OUT:
        _emit({"ok": False, "error": f"result too large: {size}"})
        return 0
    _emit({"ok": True, "data": result})
    return 0


if __name__ == "__main__":
    sys.exit(main())
