"""慢源（Python / drpy）的搜索预算：不能被 CMS 源的那套预算掐掉。

实测「电影先生」这类 Python 源搜一个词要 0.8~3.7 秒（要起子进程再连源站），
drpy 也一样。原来所有源共用 ``timeout * 0.8``（默认 2 秒）的单源预算，慢源
时不时整轮缺席——合并卡上就少一个来源，用户看到的是「同名影片只剩 BD」。
"""
import _bootstrap
import asyncio
import time
import unittest
from unittest.mock import patch

import httpx

import cms

CMS_SRC = {"id": "s_1", "name": "bd", "api": "https://a.invalid/api.php/provide/vod"}
PY_SRC = {"id": "py_1", "name": "电影先生", "kind": "py",
          "api": "https://py.invalid"}


def _title(source, title="海棠依旧", lines=True):
    return cms.OnlineTitle(
        provider=source["id"], provider_name=source["name"], vod_id="1",
        title=title, year="2016",
        lines={"bfzym3u8": [cms.Episode("第1集", "https://a.invalid/1.m3u8")]}
        if lines else {})


class SlowSourceBudgetTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        cms._CACHE.clear()
        cms._INFLIGHT.clear()
        cms._SLOW_CACHE.clear()

    def tearDown(self):
        cms._CACHE.clear()
        cms._INFLIGHT.clear()
        cms._SLOW_CACHE.clear()

    async def test_py_source_survives_cms_budget(self):
        """Python 源 2.4 秒才回（超过 CMS 的 2 秒预算）也必须进结果。"""
        async def fake_search(client, source, keyword, timeout):
            if source["id"] == "py_1":
                await asyncio.sleep(2.4)
                return [_title(source, lines=False)]
            return [_title(source)]

        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200)))
        try:
            with patch.object(cms, "search_source", side_effect=fake_search):
                started = time.monotonic()
                result = await cms.search_all(
                    client, [CMS_SRC, PY_SRC], "海棠依旧", timeout=2.5)
                cost = time.monotonic() - started
        finally:
            await client.aclose()

        self.assertEqual(sorted(t.provider for t in result), ["py_1", "s_1"])
        # 放宽预算不等于无限等：仍要收在慢源预算附近
        self.assertLess(cost, cms._SLOW_BUDGET + 1.5)
        # 合并后 Python 源必须挂在 deferred 上，否则换线菜单里看不到它
        merged = cms.merge_titles(result)
        self.assertEqual(len(merged), 1)
        self.assertEqual([d["provider"] for d in merged[0].deferred], ["py_1"])

    async def test_slow_source_result_is_cached(self):
        """同一关键词重搜不该再吃一遍慢源延迟（整次搜索缓存之外的兜底）。"""
        calls = {"py": 0}

        async def fake_search(client, source, keyword, timeout):
            if source["id"] == "py_1":
                calls["py"] += 1
                await asyncio.sleep(0.05)
                return [_title(source, lines=False)]
            return []

        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200)))
        try:
            with patch.object(cms, "search_source", side_effect=fake_search):
                await cms.search_all(client, [PY_SRC], "缓存片", timeout=2.5)
                cms._CACHE.clear()          # 只清整次搜索缓存，保留慢源缓存
                again = await cms.search_all(client, [PY_SRC], "缓存片", timeout=2.5)
        finally:
            await client.aclose()

        self.assertEqual(calls["py"], 1)
        self.assertEqual(len(again), 1)


if __name__ == "__main__":
    unittest.main()
