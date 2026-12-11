#!/usr/bin/env python3
"""Python 源执行器：一次调用一个子进程。

支持两种写法（与参考项目对齐）：

* TVBox 风格：``class Spider`` + ``homeContent/categoryContent/detailContent/
  searchContent/playerContent``，方法返回 JSON 字符串；
* 简写风格：直接定义 ``home(ctx) / category(ctx, tid, pg, quick, extend) /
  detail(ctx, ids) / search(ctx, wd, quick, pg) / play(ctx, flag, id)``，
  联网用传进来的 ``ctx.get/post``，返回 dict。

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

import inspect
import json
import os
import sys
import traceback
import types
import urllib.parse
import urllib.request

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
        """宿主基类替身：除生命周期方法外，补上常见的联网助手。"""

        def __init__(self, *args, **kwargs):
            self.extend = ""

        def init(self, extend=""):
            self.extend = str(extend or "")
            return None

        # TVBox 基类的 fetch 返回的是 Response（源普遍写 .text / .json() / .status_code），
        # 另外它的 timeout 单位是毫秒，这里按数量级兜一下。
        @staticmethod
        def _secs(timeout):
            try:
                value = float(timeout or 15)
            except (TypeError, ValueError):
                return 15.0
            return value / 1000.0 if value > 60 else value

        def fetch(self, url, headers=None, timeout=15, verify=True, **kw):
            import requests
            kw.pop("stream", None)  # 我们始终整体读完，stream 无意义
            return requests.get(url, headers=headers or {}, timeout=self._secs(timeout),
                                verify=verify, **kw)

        def post(self, url, data=None, headers=None, timeout=15, **kw):
            import requests
            return requests.post(url, data=data, headers=headers or {},
                                 timeout=self._secs(timeout), **kw)

        def get(self, url, headers=None, timeout=15, **kw):
            return self.fetch(url, headers=headers, timeout=timeout, **kw)

        # TVBox 基类的 HTML 解析入口：源里普遍写 tree = self.html(text) 再 xpath
        def html(self, text):
            from lxml import etree
            return etree.HTML(text if isinstance(text, str) else str(text or ""))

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


# ---------------------------------------------------------------- 资源上限
def _apply_limits() -> None:
    """进程级资源上限：内存 / CPU / 可写文件大小。

    源是第三方代码，死循环或狂吃内存不能把 NAS 拖死。Windows 没有 resource
    模块，本地开发时自然跳过（NAS 是 Linux，线上一定生效）。
    """
    try:
        import resource
    except ImportError:  # pragma: no cover - 非 POSIX
        return
    limits = (
        (getattr(resource, "RLIMIT_AS", None), 768 * 1024 * 1024),
        (getattr(resource, "RLIMIT_CPU", None), 60),
        (getattr(resource, "RLIMIT_FSIZE", None), 8 * 1024 * 1024),
    )
    for key, value in limits:
        if key is None:
            continue
        try:
            resource.setrlimit(key, (value, value))
        except Exception:
            pass


# ------------------------------------------------------- 简写风格的 ctx 适配
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")


class _Resp:
    """``ctx.get/post`` 的返回：贴近 requests 的最小用法。"""

    def __init__(self, url: str, status: int, headers: dict, content: bytes):
        self.url = url
        self.status = status
        self.status_code = status
        self.headers = headers
        self.content = content or b""

    @property
    def ok(self) -> bool:
        return 200 <= int(self.status or 0) < 400

    @property
    def text(self) -> str:
        charset = "utf-8"
        for key, value in (self.headers or {}).items():
            if str(key).lower() == "content-type" and "charset=" in str(value).lower():
                charset = str(value).lower().split("charset=", 1)[1].split(";")[0].strip()
                break
        for cand in (charset, "utf-8", "gbk", "gb18030", "latin-1"):
            try:
                return self.content.decode(cand)
            except Exception:
                continue
        return self.content.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.text)


class _Ctx:
    """简写风格脚本能用的全部能力：一个带 UA 的 HTTP 客户端。"""

    def __init__(self, extend: str = ""):
        self.extend = extend
        self.ua = _UA
        self.timeout = 12.0

    def get(self, url, params=None, headers=None, timeout=None, **_kw):
        return self._request("GET", url, params=params, headers=headers,
                             timeout=timeout)

    def post(self, url, data=None, json=None, headers=None, timeout=None, **_kw):
        return self._request("POST", url, params=None, headers=headers,
                             timeout=timeout, data=data, json_body=json)

    def _request(self, method, url, params=None, headers=None, timeout=None,
                 data=None, json_body=None):
        url = str(url or "").strip()
        if not url:
            raise ValueError("URL 为空")
        if params:
            sep = "&" if "?" in url else "?"
            url = url + sep + urllib.parse.urlencode(params)
        body = None
        head = {"User-Agent": self.ua}
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            head["Content-Type"] = "application/json"
        elif data is not None:
            if isinstance(data, dict):
                body = urllib.parse.urlencode(data).encode("utf-8")
                head["Content-Type"] = "application/x-www-form-urlencoded"
            elif isinstance(data, str):
                body = data.encode("utf-8")
            else:
                body = data
        for key, value in (headers or {}).items():
            head[str(key)] = str(value)
        req = urllib.request.Request(url, data=body, headers=head, method=method)
        with urllib.request.urlopen(req, timeout=float(timeout or self.timeout)) as resp:
            return _Resp(url, resp.status, dict(resp.headers), resp.read())


_SIMPLE_FNS = ("home", "home_vod", "category", "detail", "search", "play")


def _call_adapted(fn, *args):
    """按函数实际形参个数裁参数：脚本作者常少写一个 quick/filter。"""
    try:
        params = [p for p in inspect.signature(fn).parameters.values()
                  if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        if any(p.kind == p.VAR_POSITIONAL for p in inspect.signature(fn).parameters.values()):
            return fn(*args)
        return fn(*args[:len(params)])
    except (TypeError, ValueError):
        return fn(*args)


def _simple_spider(module, extend: str):
    """把简写风格的五个函数包成 TVBox 的 ``Spider`` 形状。"""
    fns = {name: module.__dict__.get(name) for name in _SIMPLE_FNS}
    fns = {name: fn for name, fn in fns.items() if callable(fn)}
    if not fns:
        return None
    ctx = _Ctx(extend)

    def dump(value):
        return json.dumps(value if value is not None else {}, ensure_ascii=False,
                          default=str)

    class _Simple:
        def init(self, _extend=""):
            return None

        def homeContent(self, _filter=False):
            return dump(_call_adapted(fns["home"], ctx) if "home" in fns else {})

        def homeVideoContent(self):
            fn = fns.get("home_vod") or fns.get("home")
            return dump(_call_adapted(fn, ctx) if fn else {})

        def categoryContent(self, tid, pg, _filter=False, extend_=None):
            if "category" not in fns:
                return dump({})
            return dump(_call_adapted(fns["category"], ctx, str(tid), int(pg or 1),
                                      bool(_filter), extend_ or {}))

        def detailContent(self, ids):
            if "detail" not in fns:
                return dump({})
            return dump(_call_adapted(fns["detail"], ctx, ids))

        def searchContent(self, wd, quick=False, pg=1):
            if "search" not in fns:
                return dump({})
            return dump(_call_adapted(fns["search"], ctx, str(wd), bool(quick),
                                      int(pg or 1)))

        def playerContent(self, flag, vid, _vip=None):
            if "play" not in fns:
                return dump({"parse": 0, "url": ""})
            got = _call_adapted(fns["play"], ctx, str(flag or ""), str(vid or ""))
            if isinstance(got, str):
                got = {"url": got}
            got = dict(got or {})
            got.setdefault("parse", 0)
            return dump(got)

    return _Simple()


# ---------------------------------------------------------------- requests 替身
def _install_requests_shim() -> None:
    """没有装 requests 时，用标准库顶一个够用的替身。

    TVBox 单文件 py 源几乎都写 ``import requests``，而本项目的运行环境只带
    fastapi/uvicorn/httpx/selectolax（离线 wheelhouse），不装 requests。
    与其为一个 import 去加依赖，不如在这里补一个最小实现：get/post/head、
    Session、Response（text/json/iter_content/raise_for_status）、常用异常。
    """
    if "requests" in sys.modules:
        return
    try:  # 环境里真有 requests 就用真的
        __import__("requests")
        return
    except Exception:
        pass

    import gzip as _gzip
    import http.cookiejar as _cookiejar
    import ssl as _ssl
    import urllib.error as _uerr
    import urllib.parse as _uparse
    import urllib.request as _ureq
    import zlib as _zlib

    class RequestException(IOError):
        pass

    class Timeout(RequestException):
        pass

    class ConnectionError(RequestException):  # noqa: A001 - 对齐 requests 命名
        pass

    class SSLError(ConnectionError):
        pass

    class HTTPError(RequestException):
        pass

    class TooManyRedirects(RequestException):
        pass

    class CaseInsensitiveDict(dict):
        def __init__(self, data=None):
            super().__init__()
            for key, value in dict(data or {}).items():
                self[key] = value

        def __setitem__(self, key, value):
            super().__setitem__(str(key).lower(), value)

        def __getitem__(self, key):
            return super().__getitem__(str(key).lower())

        def get(self, key, default=None):
            return super().get(str(key).lower(), default)

        def __contains__(self, key):
            return super().__contains__(str(key).lower())

    class Response:
        def __init__(self, url, status, headers, raw=None, content=None):
            self.url = url
            self.status_code = int(status)
            self.headers = CaseInsensitiveDict(headers or {})
            self._raw = raw
            self._content = content
            self.encoding = None

        # -- 正文 --
        @property
        def content(self) -> bytes:
            if self._content is None:
                data = b""
                if self._raw is not None:
                    try:
                        data = self._raw.read()
                    finally:
                        try:
                            self._raw.close()
                        except Exception:
                            pass
                coding = str(self.headers.get("content-encoding") or "").lower()
                try:
                    if "gzip" in coding:
                        data = _gzip.decompress(data)
                    elif "deflate" in coding:
                        data = _zlib.decompress(data)
                except Exception:
                    pass
                self._content = data
            return self._content

        @property
        def text(self) -> str:
            charset = self.encoding or ""
            if not charset:
                ctype = str(self.headers.get("content-type") or "").lower()
                if "charset=" in ctype:
                    charset = ctype.split("charset=", 1)[1].split(";")[0].strip()
            for cand in (charset, "utf-8", "gbk", "gb18030", "latin-1"):
                if not cand:
                    continue
                try:
                    return self.content.decode(cand)
                except Exception:
                    continue
            return self.content.decode("utf-8", "replace")

        def json(self):
            return json.loads(self.text)

        def iter_content(self, chunk_size=8192, decode_unicode=False):
            size = int(chunk_size or 8192)
            data = self.content
            for start in range(0, len(data), size):
                chunk = data[start:start + size]
                yield chunk.decode("utf-8", "replace") if decode_unicode else chunk

        def raise_for_status(self):
            if self.status_code >= 400:
                raise HTTPError("%s Client Error: %s for url: %s"
                                % (self.status_code, "Server" if self.status_code >= 500
                                   else "Client", self.url))

        @property
        def ok(self) -> bool:
            return self.status_code < 400

        def __bool__(self) -> bool:
            return self.ok

        def close(self):
            self._raw = None

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self.close()

    def _build(url, params=None, data=None, json_body=None, headers=None):
        if params:
            pairs = params.items() if isinstance(params, dict) else params
            sep = "&" if "?" in url else "?"
            url = url + sep + _uparse.urlencode(list(pairs), doseq=True)
        head = {"User-Agent": _UA}
        body = None
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            head["Content-Type"] = "application/json"
        elif data is not None:
            if isinstance(data, dict):
                body = _uparse.urlencode(data, doseq=True).encode("utf-8")
                head["Content-Type"] = "application/x-www-form-urlencoded"
            elif isinstance(data, str):
                body = data.encode("utf-8")
            else:
                body = data
        for key, value in (headers or {}).items():
            head[str(key)] = str(value)
        return url, body, head

    _jar = _cookiejar.CookieJar()
    _opener = _ureq.build_opener(_ureq.HTTPCookieProcessor(_jar))

    def request(method, url, params=None, data=None, json=None, headers=None,
                timeout=None, allow_redirects=True, verify=True, stream=False,
                **_kw):
        method = str(method or "GET").upper()
        url, body, head = _build(str(url), params, data, json, headers)
        req = _ureq.Request(url, data=body, headers=head, method=method)
        ctx = None if verify else _ssl._create_unverified_context()  # noqa: SLF001
        try:
            raw = _opener.open(req, timeout=float(timeout or 20), context=ctx)                 if ctx is not None else _opener.open(req, timeout=float(timeout or 20))
            status, resp_headers = raw.status, dict(raw.headers)
        except _uerr.HTTPError as exc:  # 4xx/5xx 在 requests 里是正常响应
            raw, status, resp_headers = exc, exc.code, dict(exc.headers or {})
        except _uerr.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if "timed out" in str(reason).lower():
                raise Timeout(str(reason))
            if isinstance(reason, _ssl.SSLError):
                raise SSLError(str(reason))
            raise ConnectionError(str(reason))
        except Exception as exc:  # noqa: BLE001
            raise ConnectionError(f"{type(exc).__name__}: {exc}")
        return Response(url, status, resp_headers, raw=None if stream else raw,
                        content=None if not stream else b"")

    class Session:
        def __init__(self):
            self.headers = {"User-Agent": _UA}
            self.cookies = _jar
            self.verify = True

        def request(self, method, url, **kw):
            head = dict(self.headers)
            head.update(kw.pop("headers", None) or {})
            kw.setdefault("verify", self.verify)
            return request(method, url, headers=head, **kw)

        def get(self, url, **kw):
            return self.request("GET", url, **kw)

        def post(self, url, **kw):
            return self.request("POST", url, **kw)

        def head(self, url, **kw):
            return self.request("HEAD", url, **kw)

        def mount(self, *_a, **_kw):  # requests 的适配器挂载，这里无需处理
            return None

        def close(self):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self.close()

    mod = types.ModuleType("requests")
    mod.get = lambda url, **kw: request("GET", url, **kw)
    mod.post = lambda url, **kw: request("POST", url, **kw)
    mod.head = lambda url, **kw: request("HEAD", url, **kw)
    mod.put = lambda url, **kw: request("PUT", url, **kw)
    mod.delete = lambda url, **kw: request("DELETE", url, **kw)
    mod.patch = lambda url, **kw: request("PATCH", url, **kw)
    mod.request = request
    mod.Session = Session
    mod.Response = Response
    mod.RequestException = RequestException
    mod.Timeout = Timeout
    mod.ConnectionError = ConnectionError
    mod.SSLError = SSLError
    mod.HTTPError = HTTPError
    mod.TooManyRedirects = TooManyRedirects

    exc_mod = types.ModuleType("requests.exceptions")
    for name in ("RequestException", "Timeout", "ConnectionError", "SSLError",
                 "HTTPError", "TooManyRedirects"):
        setattr(exc_mod, name, locals()[name])
    mod.exceptions = exc_mod
    mod.packages = types.ModuleType("requests.packages")

    sys.modules["requests"] = mod
    sys.modules["requests.exceptions"] = exc_mod

def _emit(payload: dict) -> None:
    text = json.dumps(payload, ensure_ascii=False, default=str)
    sys.stdout.write("\n" + MARK + text + "\n")
    sys.stdout.flush()


def main() -> int:
    _apply_limits()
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

    # 不少源文件带 BOM（U+FEFF）或零宽空格，compile 会直接抛 SyntaxError
    code = code.replace("\ufeff", "").replace("\u200b", "")

    _stub_base()
    _install_requests_shim()
    module = types.ModuleType("fnmedia_pysrc")
    module.__dict__["__file__"] = "<py-source>"
    try:
        exec(compile(code, "<py-source>", "exec"), module.__dict__)
    except Exception as exc:  # noqa: BLE001 - 源码语法/import 错误
        _emit({"ok": False, "error": f"load failed: {type(exc).__name__}: {exc}",
               "trace": traceback.format_exc()[-2000:]})
        return 0

    cls = module.__dict__.get("Spider")
    if isinstance(cls, type):
        try:
            spider = cls()
        except Exception as exc:  # noqa: BLE001 - 源构造函数抛错
            _emit({"ok": False, "error": f"实例化 Spider 失败: {type(exc).__name__}: {exc}"})
            return 0
    else:
        spider = _simple_spider(module, extend)
        if spider is None:
            _emit({"ok": False,
                   "error": "源里既没有 class Spider，也没有 home/category/detail/search/play"})
            return 0

    try:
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
