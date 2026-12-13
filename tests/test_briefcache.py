import _bootstrap
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

import app as appmod
import briefcache
import cms
import config
import fake


def make_title(vod_id: str = "browse-1", title: str = "浏览缓存"):
    return cms.OnlineTitle(
        provider="s_1", vod_id=vod_id, title=title, type_name="电影",
        lines={"m3u8": [cms.Episode("正片", "https://a.invalid/p.m3u8")]})


def make_tv(vod_id: str = "tv-1", title: str = "剧集"):
    return cms.OnlineTitle(
        provider="s_1", vod_id=vod_id, title=title, type_name="电视剧",
        lines={"m3u8": [cms.Episode(f"第{i + 1}集", f"https://a.invalid/{i}.m3u8")
                        for i in range(3)]})


class BrowseCacheTest(unittest.TestCase):
    """虚拟库/搜索卡片在重启（升级安装）后仍要能点开详情。"""

    def setUp(self):
        self._sources = list(config.get().get("sources") or [])
        self._drop()
        briefcache.reset()

    def tearDown(self):
        cfg = config.get()
        cfg["sources"] = self._sources
        config.save(cfg)
        self._drop()
        briefcache.reset()

    @staticmethod
    def _drop():
        try:
            briefcache._FILE.unlink()
        except OSError:
            pass

    @staticmethod
    def _set_sources(enabled: bool = True):
        cfg = config.get()
        cfg["sources"] = [{"id": "s_1", "name": "源一",
                           "api": "https://a.invalid/api",
                           "enabled": enabled}]
        config.save(cfg)

    def test_first_write_is_not_throttled_on_fresh_boot(self):
        """刚开机的机器 monotonic 只有几秒，首次写入不能被节流吃掉。

        节流哨兵以前写 0.0，判断 `now - 0.0 < TTL` 在开机头 20 秒内恒成立，
        于是这段时间的浏览缓存一条都没落盘（升级/重启后卡片点不开）。
        """
        self._set_sources()
        briefcache.reset()
        with patch.object(briefcache.time, "monotonic", return_value=5.0):
            briefcache.remember([{"guid": "a" * 32, "provider": "s_1",
                                  "provider_name": "源一", "title": "刚开机",
                                  "episodes": 1, "line_names": ["m3u8"],
                                  "lines": {}}])
        self.assertTrue(briefcache._FILE.exists())
        self.assertIn("刚开机", briefcache._FILE.read_text(encoding="utf-8"))

    def test_browsed_brief_survives_restart(self):
        self._set_sources()
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            brief = appmod.app.state.store.remember([make_title()])[0]
            guid = brief["guid"]
            briefcache._write(force=True)
        # 退出上下文 = 进程停止；下面 store 重新构造，只能靠落盘缓存恢复。
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            restored = appmod.app.state.store.get(guid)
            self.assertIsNotNone(restored)
            self.assertEqual(restored["title"], "浏览缓存")
            # 客户端缓存的卡片再点开，详情不该再透传官方（-6 媒体库不存在）。
            resp = client.get(f"/v/api/v1/item/{guid}")
            self.assertEqual(resp.status_code, 200)
            self.assertIn("浏览缓存", resp.text)

    def test_disabled_source_is_not_restored(self):
        self._set_sources()
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            brief = appmod.app.state.store.remember(
                [make_title("browse-2", "禁用源")])[0]
            guid = brief["guid"]
            briefcache._write(force=True)
        self._set_sources(enabled=False)
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            self.assertIsNone(appmod.app.state.store.get(guid))

    def test_cache_is_capped(self):
        briefcache.reset()
        rows = [{"guid": f"g{i}", "title": f"t{i}", "provider": "s_1"}
                for i in range(briefcache._MAX + 20)]
        briefcache.remember(rows)
        self.assertEqual(len(briefcache._items), briefcache._MAX)
        # 保留的是最新的那批
        self.assertIn(f"g{briefcache._MAX + 19}", briefcache._items)

    def test_persisted_brief_has_no_episode_list(self):
        """浏览缓存只落元数据：分集地址一条能到 173KB，800 条就 135MB。"""
        briefcache.reset()
        rows = [make_title("browse-slim"), make_title("browse-slim-2")]
        briefcache.remember(rows)
        for rec in briefcache._items.values():
            self.assertEqual(rec["brief"]["lines"], {})
            self.assertEqual(rec["brief"]["episodes"], 1)
        briefcache._write(force=True)
        text = briefcache._FILE.read_text(encoding="utf-8")
        self.assertNotIn("https://a.invalid/p.m3u8", text)

    def test_play_ref_accepts_season_guid(self):
        """剧集详情页点播放传的是季 guid，必须能解析成剧级播放引用。"""
        store = cms.TitleStore()
        brief = store.remember([make_tv("44", "季播放")])[0]
        sg = fake.season_guid(brief["guid"])
        ref = appmod._play_ref(store, sg)
        self.assertIsNotNone(ref)
        self.assertEqual(ref["guid"], brief["guid"])
        self.assertEqual(ref["index"], 0)
        self.assertEqual(ref["episode"], "")

    def test_season_guid_play_info_resolves(self):
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            brief = appmod.app.state.store.remember(
                [make_tv("45", "季播放剧")])[0]
            sg = fake.season_guid(brief["guid"])
            resp = client.post("/v/api/v1/play/info",
                               json={"item_guid": sg, "lan": "zh-CN"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data.get("code"), 0)
        self.assertEqual(data["data"]["item"]["episode_number"], 1)

    def test_evicted_season_guid_revives(self):
        """季 guid 对应条目被淘汰后，仍要能从浏览缓存复位并起播。"""
        self._set_sources()
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            brief = appmod.app.state.store.remember(
                [make_tv("46", "季复活")])[0]
            sg = fake.season_guid(brief["guid"])
            appmod.app.state.store._drop(brief["guid"])

            def handler(request):
                return httpx.Response(200, json={"code": 1, "list": [{
                    "vod_id": 46, "vod_name": "季复活",
                    "vod_play_from": "m3u8",
                    "vod_play_url": "#".join(
                        f"第{i + 1}集$https://a.invalid/{i}.m3u8"
                        for i in range(3))}]})

            appmod.app.state.src = httpx.AsyncClient(
                transport=httpx.MockTransport(handler))
            resp = client.post("/v/api/v1/play/info",
                               json={"item_guid": sg, "lan": "zh-CN"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data.get("code"), 0)
        self.assertEqual(data["data"]["item"]["episode_number"], 1)

    def test_pending_tv_first_episode_guid_resolves(self):
        """还没补分集的剧集（红果搜索卡）也要能认出第 1 集 guid。

        App 先按标题起播、拿到第 1 集后再用集 guid 起播；没有集反查表就
        只能透传官方，客户端报「视频文件不存在」。
        """
        store = cms.TitleStore()
        brief = store.remember([cms.OnlineTitle(
            provider="s_1", vod_id="47", title="待补剧",
            type_name="短剧")])[0]
        eg = fake.episode_guid(brief["guid"], 0)
        ref = appmod._play_ref(store, eg)
        self.assertIsNotNone(ref)
        self.assertEqual(ref["guid"], brief["guid"])
        self.assertEqual(ref["index"], 0)

    def test_play_info_without_lines_reports_source_error(self):
        """源站详情取不到时给明确提示，不要伪造第 1 集再报文件不存在。"""
        self._set_sources()
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            brief = appmod.app.state.store.remember([cms.OnlineTitle(
                provider="s_1", vod_id="48", title="无片源",
                type_name="短剧")])[0]
            appmod.app.state.src = httpx.AsyncClient(
                transport=httpx.MockTransport(lambda request: httpx.Response(502)))
            resp = client.post("/v/api/v1/play/info",
                               json={"item_guid": brief["guid"], "lan": "zh-CN"})
        self.assertEqual(resp.status_code, 404)
        self.assertIn("暂不可用", resp.text)

    def test_find_maps_derived_guids(self):
        """客户端可能传任何派生 guid，都要反查回条目 guid。"""
        briefcache.reset()
        store = cms.TitleStore()
        movie = store.remember([make_title("find-1")])[0]
        tv = store.remember([make_tv("find-2")])[0]
        self.assertEqual(briefcache.find(movie["guid"]), movie["guid"])
        for guid in (fake.media_guid(movie["guid"]),
                     fake.video_guid(movie["guid"]),
                     fake.season_guid(movie["guid"])):
            self.assertEqual(briefcache.find(guid), movie["guid"])
        eg = fake.episode_guid(tv["guid"], 2)
        self.assertEqual(briefcache.find(fake.ep_media_guid(eg)), tv["guid"])
        self.assertIsNone(briefcache.find("deadbeef"))

    def test_evicted_search_item_revives_on_play(self):
        """内存 store 淘汰搜索结果后，播放请求要能从浏览缓存复位。"""
        self._set_sources()
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            brief = appmod.app.state.store.remember(
                [make_title("42", "被淘汰的片")])[0]
            guid = brief["guid"]
            # 模拟 LRU 淘汰：整条从 store 删除，客户端手里还缓存着卡片。
            appmod.app.state.store._drop(guid)
            self.assertIsNone(
                appmod.app.state.store.resolve_media(fake.media_guid(guid)))

            def handler(request):
                return httpx.Response(200, json={"code": 1, "list": [{
                    "vod_id": 42, "vod_name": "被淘汰的片",
                    "vod_play_from": "m3u8",
                    "vod_play_url": "正片$https://a.invalid/p.m3u8"}]})

            appmod.app.state.src = httpx.AsyncClient(
                transport=httpx.MockTransport(handler))
            resp = client.post("/v/api/v1/play/info",
                               json={"item_guid": guid, "lan": "zh-CN"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json().get("code"), 0)
        self.assertIn("被淘汰的片", resp.text)
        self.assertTrue(appmod.app.state.store.get(guid)["lines"])

    def test_evicted_episode_guid_revives_with_detail_refetch(self):
        """分集级 guid 被淘汰后，要先补回详情才能反查回剧条目。"""
        self._set_sources()
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            brief = appmod.app.state.store.remember(
                [make_tv("43", "复活剧")])[0]
            guid = brief["guid"]
            eg = fake.episode_guid(guid, 2)
            mg = fake.ep_media_guid(eg)
            appmod.app.state.store._drop(guid)

            def handler(request):
                return httpx.Response(200, json={"code": 1, "list": [{
                    "vod_id": 43, "vod_name": "复活剧",
                    "vod_play_from": "m3u8",
                    "vod_play_url": "#".join(
                        f"第{i + 1}集$https://a.invalid/{i}.m3u8"
                        for i in range(3))}]})

            appmod.app.state.src = httpx.AsyncClient(
                transport=httpx.MockTransport(handler))
            resp = client.post("/v/api/v1/play/info",
                               json={"item_guid": mg, "lan": "zh-CN"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data.get("code"), 0)
        self.assertEqual(data["data"]["item"]["episode_number"], 3)

    def test_store_keeps_only_recent_episode_lists(self):
        """store 只对最近使用的少量条目保留 lines，其余卸成元数据 stub。"""
        store = cms.TitleStore()
        titles = [make_title(f"lru-{i}") for i in range(cms.RICH_MAX + 5)]
        rows = store.remember(titles)
        self.assertEqual(len(store._items), len(titles))
        rich = [g for g, b in store._items.items() if b.get("lines")]
        self.assertEqual(len(rich), cms.RICH_MAX)
        stub_guid = store.guid_of(titles[0])
        self.assertEqual(store.get(stub_guid)["lines"], {})
        # 补一次详情后重新成为「富条目」，不会把老条目挤爆。
        refreshed = dict(rows[0])
        refreshed["lines"] = {"m3u8": [cms.Episode("正片", "https://a.invalid/x.m3u8")]}
        store.put_brief(refreshed)
        self.assertTrue(store.get(stub_guid)["lines"])
        self.assertLessEqual(len(store._rich), cms.RICH_MAX)


class CmsEnsureLinesTest(unittest.IsolatedAsyncioTestCase):
    """轻量化的 CMS 条目重启后仍能按 vod_id 补回线路。"""

    def setUp(self):
        self._sources = list(config.get().get("sources") or [])
        cfg = config.get()
        cfg["sources"] = [{"id": "s_1", "name": "源",
                           "api": "https://a.invalid/api.php/provide/vod",
                           "enabled": True}]
        config.save(cfg)

    def tearDown(self):
        cfg = config.get()
        cfg["sources"] = self._sources
        config.save(cfg)

    async def test_cms_stub_refetches_lines(self):
        store = cms.TitleStore()
        stub = {"guid": "g-cms", "provider": "s_1", "vod_id": "42",
                "title": "测试", "lines": {}, "episodes": 1}

        def handler(request):
            return httpx.Response(200, json={
                "code": 1, "list": [{
                    "vod_id": 42, "vod_name": "测试",
                    "vod_play_from": "m3u8",
                    "vod_play_url": "第1集$https://a.invalid/1.m3u8",
                }]})

        async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)) as client:
            got = await cms.ensure_lines(client, store, stub)
        self.assertTrue(got["lines"]["m3u8"])
        self.assertEqual(store.get("g-cms")["lines"]["m3u8"][0]["url"],
                         "https://a.invalid/1.m3u8")


if __name__ == "__main__":
    unittest.main()
