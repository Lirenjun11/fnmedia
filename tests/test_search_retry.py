import _bootstrap  # noqa: F401
import asyncio
import time
import unittest
from unittest.mock import patch

import httpx

import cms

SOURCE = {"id": "s_1", "api": "https://a.invalid/api.php/provide/vod"}
SOURCE2 = {"id": "s_2", "api": "https://b.invalid/api.php/provide/vod"}


def _rows():
    return [{
        "vod_id": 1, "vod_name": "测试片", "vod_play_from": "m3u8",
        "vod_play_url": "正片$https://a.invalid/1.m3u8",
    }]


def _title(provider="s_1"):
    return cms.OnlineTitle(
        provider=provider, vod_id="1", title="测试片",
        lines={"线路一": [cms.Episode("正片", "https://a.invalid/1.m3u8")]})


class SearchRetryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        cms.cancel_background()
        cms._SRC_CACHE.clear()
        cms._INFLIGHT.clear()

    def tearDown(self):
        cms.cancel_background()
        cms._SRC_CACHE.clear()
        cms._INFLIGHT.clear()

    async def test_empty_first_search_is_retried(self):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            rows = [] if calls["n"] == 1 else _rows()
            return httpx.Response(200, json={"code": 1, "list": rows})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            first = await cms.search_all(client, [SOURCE], "重试", timeout=1.0)
            second = await cms.search_all(client, [SOURCE], "重试", timeout=1.0)
        finally:
            await client.aclose()
        self.assertEqual(len(first), 0)
        self.assertEqual(len(second), 1)
        self.assertEqual(calls["n"], 2)

    async def test_nonempty_result_is_cached(self):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            return httpx.Response(200, json={"code": 1, "list": _rows()})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            first = await cms.search_all(client, [SOURCE], "缓存", timeout=1.0)
            second = await cms.search_all(client, [SOURCE], "缓存", timeout=1.0)
        finally:
            await client.aclose()
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertEqual(calls["n"], 1)

    async def test_missing_source_is_retried_while_hit_uses_cache(self):
        """同一关键词重搜：有结果的源走缓存，上一轮缺席的源继续重试。"""
        calls = {"s_1": 0, "s_2": 0}

        async def fake_search(client, source, keyword, timeout):
            calls[source["id"]] += 1
            if source["id"] == "s_2" and calls["s_2"] == 1:
                raise RuntimeError("第一轮超时/失败")
            return [_title(source["id"])]

        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200)))
        try:
            with patch.object(cms, "search_source", side_effect=fake_search):
                first = await cms.search_all(
                    client, [SOURCE, SOURCE2], "同词", timeout=1.0)
                second = await cms.search_all(
                    client, [SOURCE, SOURCE2], "同词", timeout=1.0)
        finally:
            await client.aclose()

        self.assertEqual([t.provider for t in first], ["s_1"])
        self.assertEqual(sorted(t.provider for t in second), ["s_1", "s_2"])
        # 命中的 s_1 只查了一次；缺席的 s_2 每轮都重试
        self.assertEqual(calls, {"s_1": 1, "s_2": 2})

    async def test_slow_source_finishes_in_background_and_is_cached(self):
        """本次响应到点先返回已有结果，慢源不取消；后台返回后进缓存，重搜直接命中。"""
        calls = {"s_1": 0, "s_2": 0}

        async def fake_search(client, source, keyword, timeout):
            calls[source["id"]] += 1
            if source["id"] == "s_2":
                await asyncio.sleep(0.7)
            return [_title(source["id"])]

        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200)))
        try:
            with patch.object(cms, "search_source", side_effect=fake_search):
                first = await cms.search_all(
                    client, [SOURCE, SOURCE2], "后台", timeout=0.5)
                # 首次只拿到快源，响应不被慢源拖住
                self.assertEqual([t.provider for t in first], ["s_1"])
                await asyncio.sleep(0.45)   # 等后台任务完成
                second = await cms.search_all(
                    client, [SOURCE, SOURCE2], "后台", timeout=0.5)
        finally:
            await client.aclose()

        self.assertEqual(sorted(t.provider for t in second), ["s_1", "s_2"])
        # 快源缓存命中不重查，慢源只在后台查了一次
        self.assertEqual(calls, {"s_1": 1, "s_2": 1})

    async def test_cache_ttl_zero_disables_cache(self):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            return httpx.Response(200, json={"code": 1, "list": _rows()})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            with patch.object(cms.config, "get", return_value={"search_cache_ttl": 0}):
                first = await cms.search_all(client, [SOURCE], "不缓存", timeout=1.0)
                second = await cms.search_all(client, [SOURCE], "不缓存", timeout=1.0)
        finally:
            await client.aclose()
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertEqual(calls["n"], 2)

    async def test_background_false_leaves_no_background_task(self):
        async def fake_search(client, source, keyword, timeout):
            if source["id"] == "s_2":
                await asyncio.sleep(2)
            return [_title(source["id"])]

        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200)))
        try:
            with patch.object(cms, "search_source", side_effect=fake_search):
                result = await cms.search_all(
                    client, [SOURCE, SOURCE2], "绑定", timeout=0.5,
                    background=False)
        finally:
            await client.aclose()
        self.assertEqual([t.provider for t in result], ["s_1"])
        self.assertEqual(cms._BG_TASKS, {})

    async def test_repeat_search_waits_for_inflight_task(self):
        """重复搜索遇到上一轮的在途任务要等它，不能直接返回 0 条。"""
        calls = {"s_1": 0, "s_2": 0}

        async def fake_search(client, source, keyword, timeout):
            calls[source["id"]] += 1
            if source["id"] == "s_2":
                await asyncio.sleep(0.5)
            return [_title(source["id"])]

        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200)))
        try:
            with patch.object(cms, "search_source", side_effect=fake_search):
                first = await cms.search_all(
                    client, [SOURCE, SOURCE2], "在途", timeout=0.3)
                second = await cms.search_all(
                    client, [SOURCE, SOURCE2], "在途", timeout=1.5)
        finally:
            await client.aclose()
        self.assertEqual([t.provider for t in first], ["s_1"])
        self.assertEqual(sorted(t.provider for t in second), ["s_1", "s_2"])
        self.assertEqual(calls, {"s_1": 1, "s_2": 1})

    async def test_fuzzy_noise_is_filtered_before_merge(self):
        """采集站模糊搜索返回大量无关条目时，只保留片名相关的，再合并。"""
        def _t(provider, title):
            return cms.OnlineTitle(
                provider=provider, vod_id=title, title=title,
                lines={"m3u8": [cms.Episode("正片", "https://a.invalid/1.m3u8")]})

        async def fake_search(client, source, keyword, timeout):
            if source["id"] == "s_1":
                return [_t("s_1", "碟中谍5：神秘国度"),
                        _t("s_1", "碟中谍5：神秘国度【影视解说】（解说）"),
                        _t("s_1", "正义联盟：神魔之战"),
                        _t("s_1", "碟中谍")]
            return [_t("s_2", "诚实国度的爱丽丝"), _t("s_2", "碟中谍5：神秘国度")]

        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200)))
        try:
            with patch.object(cms, "search_source", side_effect=fake_search):
                rows = await cms.search_all(
                    client, [SOURCE, SOURCE2], "碟中谍5：神秘国度", timeout=1.0)
        finally:
            await client.aclose()
        self.assertEqual(sorted(t.title for t in rows),
                         ["碟中谍5：神秘国度", "碟中谍5：神秘国度"])
        merged = cms.merge_titles(rows)
        self.assertEqual(len(merged), 1)

    async def test_no_relevant_match_falls_back_to_raw_results(self):
        """译名不一致等导致没有一条命中时，退回原始结果避免搜索空白。"""
        async def fake_search(client, source, keyword, timeout):
            return [_title(source["id"])]   # 标题「测试片」，与关键词无关

        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200)))
        try:
            with patch.object(cms, "search_source", side_effect=fake_search):
                rows = await cms.search_all(
                    client, [SOURCE], "完全不同的片名", timeout=1.0)
        finally:
            await client.aclose()
        self.assertEqual(len(rows), 1)

    async def test_single_source_failure_does_not_drop_other_sources(self):
        async def fake_search(client, source, keyword, timeout):
            if source["id"] == "s_1":
                raise RuntimeError("boom")
            await asyncio.sleep(0.01)
            return [_title("s_2")]

        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200)))
        try:
            with patch.object(cms, "search_source", side_effect=fake_search):
                result = await cms.search_all(
                    client, [SOURCE, SOURCE2], "异常", timeout=1.0)
        finally:
            await client.aclose()
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].provider, "s_2")

    async def test_slow_source_is_cut_at_configured_budget(self):
        """总预算以配置的 search_timeout 为准：到点先返回已有结果，慢源不拖住响应。"""
        async def fake_search(client, source, keyword, timeout):
            if source["id"] == "s_1":
                await asyncio.sleep(30)
            return [_title("s_2")]

        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200)))
        started = time.monotonic()
        try:
            with patch.object(cms, "search_source", side_effect=fake_search):
                result = await cms.search_all(
                    client, [SOURCE, SOURCE2], "慢源", timeout=1.5,
                    concurrency=8)
        finally:
            await client.aclose()
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertEqual([t.provider for t in result], ["s_2"])
