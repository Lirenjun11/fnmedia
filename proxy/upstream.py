#!/usr/bin/env python3
from __future__ import annotations

import time

import httpx
from fastapi import Request
from fastapi.responses import Response, StreamingResponse

import runtime

_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "host",
    "content-length", "content-encoding", "access-control-allow-origin",
    "access-control-allow-credentials",
}
_SAFE = {"content-type", "content-range", "content-disposition", "accept-ranges",
         "cache-control", "etag", "last-modified", "location", "expires",
         "set-cookie", "pragma", "x-content-type-options"}


def make_client(uds: str = "/var/run/trim_media_upstream.sock",
                base_url: str = "") -> httpx.AsyncClient:
    if base_url:
        return httpx.AsyncClient(base_url=base_url,
                                 timeout=httpx.Timeout(30.0, connect=3.0),
                                 trust_env=False, follow_redirects=False)
    return httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(uds=uds), base_url="http://localhost",
        timeout=httpx.Timeout(30.0, connect=3.0),
        trust_env=False, follow_redirects=False,
    )


def _target(request: Request) -> str:
    path = request.url.path
    if request.url.query:
        path += "?" + request.url.query
    return path


def _headers(request: Request) -> dict:
    return {k: v for k, v in request.headers.items() if k.lower() not in _HOP}


def _out_headers(resp: httpx.Response, keep_length: bool = False) -> dict:
    out = {}
    encoded = "content-encoding" in resp.headers
    for k, v in resp.headers.items():
        low = k.lower()
        if low in _SAFE:
            out[k] = v
        elif keep_length and low == "content-length" and not encoded:
            # 流式转发时长度必须透传：206 没有它播放器算不出总长、拖不动进度；
            # 有 content-encoding 时 httpx 会解压，原长度对应压缩体，不能带。
            out[k] = v
    return out


async def forward(request: Request, client: httpx.AsyncClient) -> Response:
    body = await request.body()
    req = client.build_request(request.method, _target(request),
                               headers=_headers(request), content=body or None)
    resp = await client.send(req)
    return Response(content=resp.content, status_code=resp.status_code,
                    headers=_out_headers(resp),
                    media_type=resp.headers.get("content-type"))


async def stream(request: Request, client: httpx.AsyncClient) -> StreamingResponse:
    req = client.build_request(request.method, _target(request),
                               headers=_headers(request),
                               content=(await request.body()) or None)
    resp = await client.send(req, stream=True)
    headers = _out_headers(resp, keep_length=True)
    started = time.monotonic()
    path = request.url.path
    media = "/media" in path

    async def body_iter():
        sent = 0
        read_s = 0.0     # 等上游吐数据的时间
        write_s = 0.0    # 交给客户端后到它再来要下一块的时间
        it = resp.aiter_bytes(262144).__aiter__()
        try:
            while True:
                tick = time.monotonic()
                try:
                    chunk = await it.__anext__()
                except StopAsyncIteration:
                    break
                now = time.monotonic()
                read_s += now - tick
                sent += len(chunk)
                yield chunk
                write_s += time.monotonic() - now
        finally:
            spent = time.monotonic() - started
            # 只在真的慢时留证据：read 大 = 上游/磁盘慢，write 大 = 客户端
            # 收得慢（网络或播放器缓冲）。两者症状一样、修法相反，所以拆开记。
            if media and spent > 8 and sent >= 4 << 20:
                rate = sent / spent / 1048576
                runtime.log(f"media/slow {path.rsplit('/', 1)[-1][:8]} "
                            f"{sent / 1048576:.0f}MB {spent:.1f}s "
                            f"({rate:.2f}MB/s) read={read_s:.1f}s "
                            f"write={write_s:.1f}s")
            await resp.aclose()

    return StreamingResponse(body_iter(), status_code=resp.status_code,
                             headers=headers,
                             media_type=headers.get("content-type"))
