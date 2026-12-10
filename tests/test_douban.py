import _bootstrap
import asyncio
import tempfile
import unittest
from pathlib import Path

import httpx

import douban
import fake
import hls

IMG = "https://img3.doubanio.com/view/celebrity/m/public/p"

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
        douban._NEXT_ALLOWED[0] = 0.0

    def test_meta_matches_title_with_suffix(self):
        """源站标题带「国语/HD」后缀时也要命中：电影详情没评分就是这里失配。"""
        for title in ("不能说的秘密 国语", "不能说的秘密 HD1080p",
                      "不能说的秘密(粤语版)"):
            douban._CACHE.clear()
            douban._NEXT_ALLOWED[0] = 0.0
            data = asyncio.run(douban.meta(make_client(), title, "2026"))
            self.assertEqual(data.get("vote_average"), 7.9, title)

    def test_match_prefers_same_year(self):
        entries = [{"title": "不能说的秘密", "year": "2007", "type": "movie",
                    "id": "1", "url": "https://movie.douban.com/subject/1/"},
                   {"title": "不能说的秘密", "year": "2026", "type": "movie",
                    "id": "368", "url": "https://movie.douban.com/subject/368/"}]
        hit = douban._match(entries, "不能说的秘密", "2026")
        self.assertEqual(douban._kind_of(hit, False)[1], "368")

    def test_loose_match_rejects_long_extra(self):
        """长度差太大不做包含匹配，避免「名侦探柯南」配上剧场版长标题。"""
        entries = [{"title": "名侦探柯南剧场版第27弹一百万美元的五棱星",
                    "type": "movie", "id": "9",
                    "url": "https://movie.douban.com/subject/9/"}]
        self.assertIsNone(douban._match(entries, "名侦探柯南", ""))

    def test_kind_respects_entry_type(self):
        """is_tv 不能强行改写豆瓣的 type：以前会把 movie 条目塞进 tv 路径。"""
        entry = {"title": "流浪地球2", "type": "movie", "id": "35267208"}
        self.assertEqual(douban._kind_of(entry, True)[0], "movie")
        tv = {"title": "狂飙", "type": "tv", "id": "35465232"}
        self.assertEqual(douban._kind_of(tv, False)[0], "tv")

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
        # 请求失败不能落负缓存：否则一次 403 会把这部片锁死 10 分钟没元数据
        self.assertEqual(douban._CACHE, {})

    def test_movie_path_redirect_falls_back_to_tv(self):
        """豆瓣把剧标成 movie 时，movie 路径 301，要自动换 tv 路径再取。"""
        def handler(request):
            if request.url.path.startswith("/j/subject_suggest"):
                return httpx.Response(200, json=SUGGEST)
            if request.url.path.startswith("/rexxar/api/v2/movie/"):
                return httpx.Response(301)
            if request.url.path.endswith("/photos"):
                return httpx.Response(200, json=PHOTOS)
            if request.url.path.endswith("/credits"):
                return httpx.Response(200, json={"items": []})
            return httpx.Response(200, json=ROW)

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        data = asyncio.run(douban.meta(client, "不能说的秘密", "2026"))
        self.assertEqual(data.get("vote_average"), 7.9)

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
        douban._NEXT_ALLOWED[0] = 0.0

    def test_concurrent_meta_shares_one_fetch(self):
        calls = {"suggest": 0, "detail": 0}

        def handler(request):
            path = request.url.path
            if path.startswith("/j/subject_suggest"):
                calls["suggest"] += 1
                return httpx.Response(200, json=SUGGEST)
            if path.endswith("/photos"):
                return httpx.Response(200, json=PHOTOS)
            if path.endswith("/credits"):
                return httpx.Response(200, json={"items": []})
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


class SeasonMetaTest(unittest.TestCase):
    """选集页（季卡）要带海报/评分/简介：详情页算过的元数据直接复用。"""

    def setUp(self):
        fake._ITEM_META.clear()

    def _brief(self):
        return {"guid": "c" * 32, "title": "伟大的长征", "is_tv": True,
                "year": "2026", "episodes": 2,
                "lines": {"L1": [{"title": "第1集", "url": "http://x/1.m3u8",
                                  "direct": True}]},
                "line_names": ["L1"], "poster": ""}

    def test_season_card_uses_meta_images(self):
        rows = fake.season_list(self._brief(), {
            "poster": "https://img1.doubanio.com/p.jpg",
            "backdrop": "https://img1.doubanio.com/b.jpg",
            "overview": "简介正文", "vote_average": 8.3, "runtime": 45})
        row = rows[0]
        self.assertTrue(row["poster"].startswith("/online/"))
        self.assertTrue(row["backdrops"].startswith("/online/"))
        self.assertEqual(row["vote_average"], "8.3")
        self.assertEqual(row["overview"], "简介正文")
        self.assertEqual(row["runtime"], 45)

    def test_detail_meta_is_reused_by_season(self):
        brief = self._brief()
        fake.detail_item(brief, {"poster": "https://img1.doubanio.com/p.jpg",
                                 "vote_average": 9.1, "overview": "长简介"})
        meta = fake.item_meta(brief["guid"])
        self.assertEqual(meta["vote_average"], 9.1)
        row = fake.season_list(brief, meta)[0]
        self.assertEqual(row["vote_average"], "9.1")
        self.assertEqual(row["overview"], "长简介")

    def test_season_card_without_meta_falls_back(self):
        row = fake.season_list(self._brief())[0]
        self.assertEqual(row["poster"], "")
        self.assertEqual(row["vote_average"], "0")

    def test_season_card_play_targets_first_episode(self):
        row = fake.season_list(self._brief())[0]
        self.assertEqual(row["can_play"], 1)
        self.assertTrue(row["play_item_guid"])
        self.assertNotEqual(row["play_item_guid"], row["guid"])

    def test_season_card_without_lines_is_not_playable(self):
        brief = self._brief()
        brief["lines"] = {}
        brief["line_names"] = []
        row = fake.season_list(brief)[0]
        self.assertEqual(row["can_play"], 0)
        self.assertEqual(row["play_item_guid"], "")

    def test_season_card_resume_points_to_watched_episode(self):
        brief = self._brief()
        brief["lines"] = {"L1": [{"title": f"第{i + 1}集",
                                  "url": f"http://x/{i}.m3u8",
                                  "direct": True} for i in range(3)]}
        row = fake.season_list(brief, {}, resume=1)[0]
        self.assertEqual(row["play_item_guid"], fake.episode_guid(brief["guid"], 1))
        # resume 越界时收敛到最后一集，不能抛异常
        row = fake.season_list(brief, {}, resume=99)[0]
        self.assertEqual(row["play_item_guid"], fake.episode_guid(brief["guid"], 2))


class EpisodeIntroTest(unittest.TestCase):
    """分集简介：第一集给整剧简介，其余不再复制同一段；源站有分集标题就用。"""

    def setUp(self):
        fake._ITEM_META.clear()

    def _brief(self, titles=("第01集", "第02集", "第03集")):
        return {"guid": "d" * 32, "title": "伟大的长征", "is_tv": True,
                "year": "2026", "overview": "整部剧的简介正文",
                "lines": {"L1": [{"title": t, "url": f"http://x/{i}.m3u8",
                                  "direct": True} for i, t in enumerate(titles)]},
                "line_names": ["L1"], "poster": ""}

    def test_first_episode_keeps_full_overview(self):
        rows = fake.episode_list(self._brief())
        self.assertEqual(rows[0]["overview"], "整部剧的简介正文")
        self.assertEqual(rows[0]["title"], "第1集")

    def test_other_episodes_do_not_repeat_overview(self):
        rows = fake.episode_list(self._brief())
        self.assertEqual(rows[1]["overview"], "第 2 集 · 共 3 集")
        self.assertNotEqual(rows[1]["overview"], rows[2]["overview"])

    def test_episode_title_becomes_intro_when_present(self):
        brief = self._brief(("第01集", "第02集 血战湘江", "第03集"))
        row = fake.episode_list(brief)[1]
        self.assertEqual(row["title"], "血战湘江")
        self.assertTrue(row["overview"].startswith("血战湘江"))
        self.assertIn("整部剧的简介正文", row["overview"])


class CastAvatarTest(unittest.TestCase):
    """演员表要带头像：详情接口的 actors 只有姓名，头像来自 credits 接口。"""

    def setUp(self):
        douban._CACHE.clear()
        fake._CAST_AVATAR.clear()

    def test_credits_avatar_merged_into_cast(self):
        credits = {"items": [
            {"name": "周杰伦", "avatar": {"large": IMG + "a.jpg"}},
            {"name": "桂纶镁", "avatar": {"large": IMG + "b.jpg"}},
            {"name": "导演甲", "avatar": {"large": IMG + "c.jpg"}},
        ]}
        row = {**ROW, "actors": [{"name": "周杰伦"}, {"name": "桂纶镁"}]}
        meta = douban._to_meta(row, [], credits)
        self.assertEqual([c["name"] for c in meta["cast"]], ["周杰伦", "桂纶镁"])
        self.assertTrue(meta["cast"][0]["avatar"].endswith("a.jpg"))
        self.assertTrue(meta["cast"][1]["avatar"].endswith("b.jpg"))

    def test_missing_avatar_stays_empty(self):
        meta = douban._to_meta({**ROW, "actors": [{"name": "周杰伦"}]}, [],
                               {"items": []})
        self.assertEqual(meta["cast"][0]["avatar"], "")

    def test_person_list_uses_proxied_avatar(self):
        guid = "a" * 32
        fake.detail_item({"guid": guid, "title": "不能说的秘密"},
                         {"cast": [{"name": "周杰伦", "avatar": IMG + "a.jpg"}]})
        rows = fake.person_list({"guid": guid, "actor": "周杰伦"})["list"]
        self.assertTrue(rows[0]["profile_path"].startswith("/online/"))
        self.assertTrue(rows[0]["profile_path"].endswith(".jpg"))

    def test_person_list_without_cast_has_no_avatar(self):
        rows = fake.person_list({"guid": "b" * 32, "actor": "周杰伦"})["list"]
        self.assertEqual(rows[0]["profile_path"], "")


if __name__ == "__main__":
    unittest.main()
