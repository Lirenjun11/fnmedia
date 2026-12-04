"""瘦身条目（lines 被卸掉、line_names 还在）不能被判成「无片源」。

store 只给最近 96 条留完整分集（RICH_MAX），其余卸成 meta；浏览缓存
（browse_titles.json）也只落元数据。这两类条目都保留 line_names 但没有
lines，``acl.filter_brief`` 以前会掉进逐条线路校验、一条都取不到值 →
整条判 None → 详情/起播落回官方透传，客户端显示「该影片已被移除或不存在」。
"""
import _bootstrap
import itertools
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import acl
import app as appmod
import briefcache
import cms
import config
import fake
import playstate


def _ep(url="https://a.invalid/1.m3u8"):
    return cms.Episode("第1集", url)


def _title(vod_id="stub-1", title="瘦身剧", provider="s_1"):
    return cms.OnlineTitle(provider=provider, vod_id=vod_id, title=title,
                           type_name="电视剧",
                           lines={"m3u8": [_ep()]})


class _ConfigMixin:
    def _setup(self, acl_on=True):
        cfg = config.get()
        self._orig = {
            "sources": list(cfg.get("sources") or []),
            "acl_enabled": cfg.get("acl_enabled"),
            "acl_grants": dict(cfg.get("acl_grants") or {}),
            "acl_subjects": list(cfg.get("acl_subjects") or []),
            "acl_default_online": cfg.get("acl_default_online"),
            "acl_default_visible": cfg.get("acl_default_visible"),
        }
        cfg.update({
            "sources": [{"id": "s_1", "name": "源一",
                         "api": "https://a.invalid/api", "enabled": True},
                        {"id": "s_9", "name": "源九",
                         "api": "https://z.invalid/api", "enabled": False}],
            "acl_enabled": acl_on,
            "acl_grants": {},
            "acl_default_online": True,
            "acl_default_visible": True,
        })
        config.save(cfg)
        acl.invalidate()

    def _restore(self):
        cfg = config.get()
        cfg.update(self._orig)
        config.save(cfg)
        acl.invalidate()


class StubFilterTest(_ConfigMixin, unittest.TestCase):
    def setUp(self):
        self._setup(acl_on=True)

    def tearDown(self):
        self._restore()

    def test_stub_with_line_names_is_not_dropped(self):
        """有 line_names、没有 lines：是「待补」不是「没有片源」。"""
        brief = {
            "guid": "g" * 32, "provider": "s_1", "provider_name": "源一",
            "vod_id": "1", "title": "瘦身剧", "lines": {},
            "line_names": ["m3u8", "lzm3u8"], "episodes": 12,
            "line_sources": {"m3u8": "s_1", "lzm3u8": "s_1"},
        }
        kept = acl.filter_brief(brief)
        self.assertIs(kept, brief)

    def test_stub_on_disabled_source_is_still_dropped(self):
        brief = {
            "guid": "g" * 32, "provider": "s_9", "vod_id": "1",
            "title": "禁用源", "lines": {}, "line_names": ["m3u8"],
            "episodes": 1,
        }
        self.assertIsNone(acl.filter_brief(brief))

    def test_empty_line_lists_are_treated_as_stub(self):
        brief = {
            "guid": "g" * 32, "provider": "s_1", "vod_id": "1",
            "title": "空线路", "lines": {"m3u8": []},
            "line_names": ["m3u8"], "episodes": 1,
            "line_sources": {"m3u8": "s_1"},
        }
        self.assertIs(acl.filter_brief(brief), brief)


class UnrichTest(_ConfigMixin, unittest.TestCase):
    def setUp(self):
        self._setup(acl_on=True)

    def tearDown(self):
        self._restore()

    def _slim(self):
        store = cms.TitleStore()
        guid = store.remember([_title()])[0]["guid"]
        # 把这条挤出 RICH_MAX 的最近使用窗口 → 卸成 stub
        for i in range(cms.RICH_MAX + 2):
            store.remember([_title(f"fill-{i}", f"填充{i}")])
        return store, guid

    def test_stub_keeps_title_level_mappings(self):
        """剧/片级 media/video/season 反查要留着：继续观看只带 media_guid。"""
        store, guid = self._slim()
        brief = store.get(guid)
        self.assertEqual(brief["lines"], {})
        self.assertEqual(brief["line_names"], ["m3u8"])
        self.assertEqual(store.resolve_media(fake.media_guid(guid)), (guid, 0))
        self.assertEqual(store.resolve_media(fake.video_guid(guid)), (guid, 0))
        self.assertEqual(store.resolve_season(fake.season_guid(guid)), guid)
        # 逐集映射才是内存大头，仍然要卸掉
        self.assertIsNone(
            store.resolve_episode(fake.episode_guid(guid, 0)))

    def test_revive_ref_rebuilds_episode_ref(self):
        """逐集映射被卸后，按播放历史重算一次，别透传官方。"""
        store, guid = self._slim()
        playstate.set_watched(guid, fake.episode_guid(guid, 0))
        mg = fake.ep_media_guid(fake.episode_guid(guid, 0))
        ref = appmod._revive_ref(store, [mg])
        self.assertIsNotNone(ref)
        self.assertEqual(ref["guid"], guid)
        self.assertEqual(ref["index"], 0)
        self.assertEqual(ref["media"], mg)
        # 完全不认识的标识要缓存住，避免官方条目的请求反复重扫
        self.assertIsNone(appmod._revive_ref(store, ["f" * 32]))
        self.assertIn("f" * 32, appmod._REF_MISS)
        self.assertIsNone(appmod._revive_ref(store, ["f" * 32]))
        appmod._REF_MISS.clear()

    def test_revive_ref_works_right_after_boot(self):
        """刚开机（monotonic 只有十几秒）时反查也要能用。

        负结果缓存以前用 `float(_REF_MISS.get(v) or 0)` 和 300 秒比：
        monotonic 是开机时长，刚开机 now 远小于 300 → 候选全被跳过 →
        续播直接返回 None（CI 新 runner 上必现，本机 uptime 长才正常）。
        """
        store, guid = self._slim()
        playstate.set_watched(guid, fake.episode_guid(guid, 0))
        mg = fake.ep_media_guid(fake.episode_guid(guid, 0))
        appmod._REF_MISS.clear()
        with patch.object(appmod.time, "monotonic", return_value=12.0):
            self.assertIsNotNone(appmod._revive_ref(store, [mg]))
        appmod._REF_MISS.clear()

    def test_revive_ref_finds_newest_entry_among_many(self):
        """观看记录很多时也要按“最近看的”优先，不能随机切掉正在播的那条。

        兜底反查只能遍历候选条目，以前是 ``list(referenced_guids())[:64]``
        —— set 的顺序随哈希随机，记录一多就可能把目标条目排除在外，表现为
        续播偶发解析不出来（CI 上还因此偶发失败）。
        """
        store, guid = self._slim()
        clock = itertools.count(1_000_000)
        with patch.object(playstate.time, "time", side_effect=lambda: next(clock)):
            for i in range(70):
                playstate.set_watched(f"old-{i:03d}", "")
            playstate.set_watched(guid, fake.episode_guid(guid, 0))
        self.assertEqual(playstate.recent_guids(3)[0], guid)
        mg = fake.ep_media_guid(fake.episode_guid(guid, 0))
        self.assertIsNotNone(appmod._revive_ref(store, [mg]))
        appmod._REF_MISS.clear()


class StubDetailTest(_ConfigMixin, unittest.TestCase):
    """端到端：重启后从落盘缓存恢复的卡，点开不能报「已被移除」。"""

    def setUp(self):
        self._setup(acl_on=True)
        briefcache.reset()
        try:
            briefcache._FILE.unlink()
        except OSError:
            pass

    def tearDown(self):
        briefcache.reset()
        try:
            briefcache._FILE.unlink()
        except OSError:
            pass
        self._restore()

    def test_restored_stub_opens_detail(self):
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            brief = appmod.app.state.store.remember([_title("restore-1")])[0]
            guid = brief["guid"]
            briefcache._write(force=True)
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            restored = appmod.app.state.store.get(guid)
            self.assertEqual(restored["lines"], {})
            self.assertEqual(restored["line_names"], ["m3u8"])
            # 补线失败（源站不可达）时也要返回条目本身，而不是透传官方
            with patch.object(appmod, "_online_brief",
                              new=_async_none):
                resp = client.get(f"/v/api/v1/item/{guid}")
            self.assertEqual(resp.status_code, 200)
            self.assertIn("瘦身剧", resp.text)


async def _async_none(request, brief, **_kw):
    return None


class EvictedBriefTest(_ConfigMixin, unittest.TestCase):
    """store 容量淘汰/重启后，落盘缓存里的条目要能按 guid 补回来。"""

    def setUp(self):
        self._setup(acl_on=True)
        briefcache.reset()
        try:
            briefcache._FILE.unlink()
        except OSError:
            pass

    def tearDown(self):
        briefcache.reset()
        try:
            briefcache._FILE.unlink()
        except OSError:
            pass
        self._restore()

    def test_evicted_entry_is_restored(self):
        store = cms.TitleStore()
        brief = store.remember([_title("evict-1", "被淘汰的剧")])[0]
        guid = brief["guid"]
        briefcache.remember([brief])
        # 新 store 模拟「内存条目已被容量淘汰 / 服务刚重启」
        fresh = cms.TitleStore()
        self.assertIsNone(fresh.get(guid))
        self.assertIsNotNone(appmod._brief(fresh, guid))
        self.assertEqual(fresh.get(guid)["title"], "被淘汰的剧")

    def test_disabled_source_is_not_revived(self):
        brief = {"guid": "d" * 32, "provider": "s_9", "vod_id": "1",
                 "title": "禁用源", "lines": {}, "line_names": ["m3u8"],
                 "episodes": 1}
        briefcache.remember([brief])
        fresh = cms.TitleStore()
        self.assertIsNone(appmod._brief(fresh, brief["guid"]))
        self.assertIsNone(fresh.get(brief["guid"]))


if __name__ == "__main__":
    unittest.main()
