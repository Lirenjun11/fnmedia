import _bootstrap
import asyncio
import tempfile
import unittest
from pathlib import Path

import httpx

import douban
import hls

SUGGEST = [{"title": "不能说的秘密", "year": "2026",
            "url": "https://movie.douban.com/subject/368/",
            "id": "368", "type": "movie",
            "img": "https://img1.doubanio.com/view/photo/"
                   "s_ratio_poster/public/p1.jpg"}]

ROW = {
    "title": "不能说的秘密",
    "intro": "叶湘伦转学第一天被一段神秘的钢琴曲吸引，" * 8,
    "genres": ["爱情", "奇幻"],
    "countries": ["中国台湾"],
    "year": 2026,
    "durations": ["101分钟"],
    "directors": [{"name": "周杰伦"}],
    "actors": [{"name": "周杰伦"}, {"name": "桂纶镁"}],
    "pic": {"large": "https://img1.doubanio.com/view/photo/"
                     "l_ratio_poster/public/p1.jpg"},
    "rating": {"value": 7.9},
    "original_title": "Secret",
}

PHOTOS = {"total": 2, "photos": [
    {"image": {"large": {"url": "https://img3.doubanio.com/x/p9.jpg"}}},
    {"image": {"large": {"url": "https://img3.doubanio.com/x/p8.jpg"}}},
]}


def make_client(suggest=None, row=None, photos=None, suggest_status=200):
    def handler(request):
        path = request.url.path
        if path.startswith("/j/subject_suggest"):
            return httpx.Response(suggest_status,
                                  json=SUGGEST if suggest is None else suggest)
        if path.endswith("/photos"):
            return httpx.Response(200, json=PHOTOS if photos is None else photos)
        return httpx.Response(200, json=ROW if row is None else row)
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class DoubanMetaTest(unittest.TestCase):
    def setUp(self):
        douban._CACHE.clear()
        douban._INFLIGHT.clear()

    def test_meta_fills_every_field(self):
        data = asyncio.run(douban.meta(make_client(), "不能说的秘密", "2026"))
        self.assertTrue(data["overview"].startswith("叶湘伦"))
        self.assertEqual(data["genres"], ["爱情", "奇幻"])
        self.assertEqual([c["name"] for c in data["cast"]],
                         ["周杰伦", "桂纶镁"])
        self.assertEqual(data["director"], "周杰伦")
        self.assertEqual(data["runtime"], 101)
        self.assertEqual(data["vote_average"], 7.9)
        self.assertEqual(data["original_title"], "Secret")
        self.assertTrue(data["poster"].startswith("https://img1.doubanio.com"))
        # 第一张剧照做横版背景，不能拿竖版海报顶替。
        self.assertEqual(data["backdrop"], "https://img3.doubanio.com/x/p9.jpg")
        self.assertEqual(len(data["stills"]), 2)

    def test_year_gap_misses(self):
        bad = [{"title": "不能说的秘密", "year": "2010",
                "url": "https://movie.douban.com/subject/1/"}]
        data = asyncio.run(douban.meta(make_client(suggest=bad),
                                      "不能说的秘密", "2026"))
        self.assertEqual(data, {})

    def test_rexxar_failure_is_silent(self):
        def handler(request):
            if request.url.path.startswith("/j/subject_suggest"):
                return httpx.Response(200, json=SUGGEST)
            return httpx.Response(500)
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.assertEqual(asyncio.run(
            douban.meta(client, "不能说的秘密", "2026")), {})

    def test_suggest_failure_is_silent(self):
        data = asyncio.run(douban.meta(make_client(suggest_status=403),
                                      "不能说的秘密", "2026"))
        self.assertEqual(data, {})

    def test_cache_avoids_second_fetch(self):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            if request.url.path.startswith("/j/subject_suggest"):
                return httpx.Response(200, json=SUGGEST)
            if request.url.path.endswith("/photos"):
                return httpx.Response(200, json=PHOTOS)
            return httpx.Response(200, json=ROW)

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        asyncio.run(douban.meta(client, "不能说的秘密", "2026"))
        first = calls["n"]
        asyncio.run(douban.meta(client, "不能说的秘密", "2026"))
        self.assertEqual(calls["n"], first)


class DoubanMergeTest(unittest.TestCase):
    def test_keeps_tmdb_values(self):
        base = {"overview": "这是一段已经足够长的 TMDB 简介" * 4,
                "poster": "https://image.tmdb.org/p500.jpg",
                "backdrop": "https://image.tmdb.org/b1280.jpg",
                "cast": [{"name": "TMDB 演员"}]}
        extra = {"overview": "短", "poster": "https://douban/p.jpg",
                 "backdrop": "https://douban/still.jpg",
                 "cast": [{"name": "豆瓣演员"}]}
        out = douban.merge(base, extra)
        self.assertEqual(out["poster"], "https://image.tmdb.org/p500.jpg")
        self.assertEqual(out["backdrop"], "https://image.tmdb.org/b1280.jpg")
        self.assertEqual(out["cast"][0]["name"], "TMDB 演员")
        self.assertFalse(out.get("overview_force"))

    def test_fills_empty_tmdb_slots(self):
        out = douban.merge({"poster": ""}, {"poster": "https://douban/p.jpg",
                                          "genres": ["剧情"]})
        self.assertEqual(out["poster"], "https://douban/p.jpg")
        self.assertEqual(out["genres"], ["剧情"])

    def test_longer_douban_intro_wins(self):
        out = douban.merge({"overview": "很短的源站简介"},
                           {"overview": "豆瓣的完整剧情简介" * 6})
        self.assertTrue(out["overview"].startswith("豆瓣"))
        self.assertTrue(out["overview_force"])

    def test_short_douban_intro_does_not_force(self):
        out = douban.merge({"overview": "很长很长的 TMDB 简介" * 6},
                           {"overview": "短"})
        self.assertFalse(out.get("overview_force"))


class PosterCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.origin = hls._IMG_DIR
        hls._IMG_DIR = Path(self.tmp.name)
        hls._IMG_NEG.clear()

    def tearDown(self):
        hls._IMG_DIR = self.origin

    def test_second_hit_served_from_disk(self):
        calls = {"n": 0}
        jpeg = b"\xff\xd8\xff" + b"0" * 2048

        def handler(request):
            calls["n"] += 1
            return httpx.Response(200, content=jpeg,
                                  headers={"content-type": "image/jpeg"})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        url = "https://img1.doubanio.com/view/photo/p1.jpg"
        first = asyncio.run(hls.proxy_poster(url, client))
        second = asyncio.run(hls.proxy_poster(url, client))
        self.assertEqual(calls["n"], 1)
        self.assertEqual(first.media_type, "image/jpeg")
        self.assertEqual(len(second.body), len(jpeg))

    def test_failure_falls_back_and_negative_caches(self):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            return httpx.Response(418)

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        url = "https://img3.doubanio.com/view/photo/p2.jpg"
        first = asyncio.run(hls.proxy_poster(url, client))
        second = asyncio.run(hls.proxy_poster(url, client))
        self.assertEqual(first.media_type, "image/svg+xml")
        self.assertEqual(second.media_type, "image/svg+xml")
        self.assertEqual(calls["n"], 1)


class DoubanInflightTest(unittest.TestCase):
    """同一关键词并发查豆瓣只发一次请求：连点卡片不叠请求，也不互相拖慢。"""

    def setUp(self):
        douban._CACHE.clear()
        douban._INFLIGHT.clear()

    def test_concurrent_meta_shares_one_fetch(self):
        calls = {"suggest": 0, "detail": 0}

        def handler(request):
            path = request.url.path
            if path.startswith("/j/subject_suggest"):
                calls["suggest"] += 1
                return httpx.Response(200, json=SUGGEST)
            if path.endswith("/photos"):
                return httpx.Response(200, json=PHOTOS)
            calls["detail"] += 1
            return httpx.Response(200, json=ROW)

        async def scenario(client):
            first, second = await asyncio.gather(
                douban.meta(client, "不能说的秘密", "2026"),
                douban.meta(client, "不能说的秘密", "2026"))
            return first, second

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        first, second = asyncio.run(scenario(client))
        self.assertEqual(calls["suggest"], 1)
        self.assertEqual(calls["detail"], 1)
        self.assertEqual(first["overview"], second["overview"])

    def test_fetch_survives_caller_cancel(self):
        """详情页 1.2 秒放弃后，取数任务不能被取消：它要跑完落缓存。"""
        started = {"n": 0}

        async def scenario():
            def handler(request):
                if request.url.path.startswith("/j/subject_suggest"):
                    started["n"] += 1
                    return httpx.Response(200, json=SUGGEST)
                return httpx.Response(200, json=ROW)
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            task = asyncio.ensure_future(douban.meta(client, "不能说的秘密", "2026"))
            try:
                await asyncio.wait_for(asyncio.shield(task), 0.001)
            except asyncio.TimeoutError:
                pass
            await asyncio.sleep(0.05)      # 让后台任务跑完
            return douban._CACHE

        cache = asyncio.run(scenario())
        self.assertEqual(started["n"], 1)
        self.assertTrue(any(v[1] for v in cache.values()),
                        "后台完成后必须落缓存，否则下次还得重新等")


if __name__ == "__main__":
    unittest.main()
