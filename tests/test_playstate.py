import _bootstrap
import unittest
from unittest.mock import patch

from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

import acl as playstate_acl
import app as appmod
import cms
import config
import fake
import playstate
import playstate_api


def make_title():
    return cms.OnlineTitle(
        provider="s_1", vod_id="state-1", title="播放状态测试", type_name="电影",
        lines={"m3u8": [cms.Episode("正片", "https://a.invalid/p.m3u8")]})


def make_tv():
    return cms.OnlineTitle(
        provider="s_1", vod_id="state-tv", title="续播测试剧", type_name="国产剧",
        lines={"m3u8": [cms.Episode(f"第{i + 1}集", f"https://a.invalid/e{i}.m3u8")
                        for i in range(3)]})


def make_direct_tv():
    """全直链（红果 MP4）：没有清单可裁剪，续播只能靠客户端 seek。"""
    return cms.OnlineTitle(
        provider="s_1", vod_id="state-direct", title="直链续播测试",
        type_name="短剧",
        lines={"红果": [cms.Episode(f"第{i + 1}集",
                                    f"https://hg.invalid/api/stream/e{i}?q=auto")
                        for i in range(3)]})


async def empty_json(*_args, **_kwargs):
    return JSONResponse({"code": 0, "msg": "", "data": {"list": [], "total": 0}})


async def empty_list(*_args, **_kwargs):
    return JSONResponse({"code": 0, "msg": "", "data": []})


async def official_error(*_args, **_kwargs):
    return JSONResponse({"msg": "Not Found", "code": -6, "data": None})


class PlayStateTest(unittest.TestCase):
    def setUp(self):
        cfg = config.get()
        cfg["playstate"] = {}
        config.save(cfg)
        playstate.reset()
        playstate.load()

    def open_item(self, client):
        client.get("/v/online-admin")
        brief = appmod.app.state.store.remember([make_title()])[0]
        return brief["guid"], fake.media_guid(brief["guid"])

    def test_favorite_watched_and_item_fields(self):
        with TestClient(appmod.app) as client:
            guid, _ = self.open_item(client)
            resp = client.put("/v/api/v1/item/favorite", json={"guid": guid})
            self.assertEqual(resp.json()["code"], 0)
            client.post("/v/api/v1/item/watched", json={"guid": guid})
            detail = client.get(f"/v/api/v1/item/{guid}").json()["data"]
            self.assertEqual(detail["is_favorite"], 1)
            self.assertEqual(detail["is_watched"], 1)
            # watched_ts 是播放位置（秒），不是已看时间戳；没有进度时保持 0，
            # 否则客户端会把 unix 时间当成位置直接跳到片尾。
            self.assertGreater(detail["watched_at"], 0)
            self.assertEqual(detail["watched_ts"], 0)
            self.assertIn(guid, playstate.favorite_guids())
            self.assertTrue(playstate.is_favorite(guid))
            client.request("DELETE", "/v/api/v1/item/favorite", json={"guid": guid})
            detail2 = client.get(f"/v/api/v1/item/{guid}").json()["data"]
            self.assertEqual(detail2["is_favorite"], 0)
            client.request("DELETE", "/v/api/v1/item/watched", json={"guid": guid})
            self.assertEqual(
                client.get(f"/v/api/v1/item/{guid}").json()["data"]["is_watched"], 0)

    def test_favorite_list_merges_online_cards(self):
        with TestClient(appmod.app) as client:
            guid, _ = self.open_item(client)
            playstate.add_favorite(guid, {"title": "播放状态测试"})
            with patch.object(playstate_api, "_passthrough", new=empty_json):
                resp = client.post("/v/api/v1/favorite/list", json={"page": 1, "page_size": 20})
            data = resp.json()["data"]
            self.assertEqual(data["total"], 1)
            self.assertEqual(data["list"][0]["guid"], guid)
            self.assertEqual(data["list"][0]["is_favorite"], 1)

    def test_record_history_and_resume(self):
        with TestClient(appmod.app) as client:
            guid, mg = self.open_item(client)
            resp = client.post("/v/api/v1/play/record", json={
                "item_guid": guid, "ts": 120, "duration": 600,
                "media_guid": mg, "video_guid": "vg"})
            self.assertEqual(resp.json()["data"], True)
            with patch.object(playstate_api, "_passthrough", new=empty_list):
                history = client.get("/v/api/v1/play/list").json()["data"]
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0]["guid"], guid)
            self.assertEqual(history[0]["ts"], 120)
            self.assertEqual(history[0]["duration"], 600)
            info = client.post("/v/api/v1/play/info", json={"item_guid": guid}).json()["data"]
            self.assertEqual(info["ts"], 120)
            self.assertEqual(info["item"]["watched_ts"], 120)
            client.request("DELETE", "/v/api/v1/play/record", json={"item_guid": guid})
            with patch.object(playstate_api, "_passthrough", new=empty_list):
                self.assertEqual(client.get("/v/api/v1/play/list").json()["data"], [])

    def test_resume_position_reaches_client_fields(self):
        """官方客户端从 play/info 的 item.watched_ts 取续播点。"""
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            brief = appmod.app.state.store.remember([make_tv()])[0]
            tv = brief["guid"]
            eg1 = fake.episode_guid(tv, 0)
            eg2 = fake.episode_guid(tv, 1)
            # 官方 Web 端上报形态：guid=剧、item_guid=集
            client.post("/v/api/v1/play/record", json={
                "guid": tv, "item_guid": eg2,
                "media_guid": fake.ep_media_guid(eg2),
                "ts": 120, "duration": 600})

            info = client.post("/v/api/v1/play/info",
                               json={"item_guid": eg2}).json()["data"]
            self.assertEqual(info["item"]["watched_ts"], 120)
            self.assertEqual(info["ts"], 120)

            # 剧级起播要落到最后观看的那一集，并带上该集进度
            tv_info = client.post("/v/api/v1/play/info",
                                  json={"item_guid": tv}).json()["data"]
            self.assertEqual(tv_info["item"]["guid"], eg2)
            self.assertEqual(tv_info["item"]["watched_ts"], 120)

            episodes = client.get(f"/v/api/v1/episode/list/{tv}").json()["data"]
            row = next(r for r in episodes if r["guid"] == eg2)
            self.assertEqual(row["watched_ts"], 120)
            self.assertEqual(row["ts"], 120)
            detail = client.get(f"/v/api/v1/item/{tv}").json()["data"]
            self.assertEqual(detail["watched_ts"], 120)

            with patch.object(playstate_api, "_passthrough", new=empty_list):
                card = client.get("/v/api/v1/play/list").json()["data"][0]
            self.assertEqual(card["watched_ts"], 120)
            self.assertEqual(card["ts"], 120)

            # 换到第 1 集后不能用第 2 集的位置取 max，否则续播点串集
            client.post("/v/api/v1/play/record", json={
                "guid": tv, "item_guid": eg1,
                "media_guid": fake.ep_media_guid(eg1),
                "ts": 30, "duration": 600})
            info1 = client.post("/v/api/v1/play/info",
                                json={"item_guid": eg1}).json()["data"]
            self.assertEqual(info1["item"]["watched_ts"], 30)
            self.assertEqual(playstate.episode_ts(tv, eg2), 0)

    def test_switching_episode_does_not_inherit_previous_position(self):
        """当前集没播完就切下一集，新一集必须从 0 开始，不能带上一集的 ts。

        进度记录每部剧只存最后观看那一集的 ts；play/info 若按剧级 key 取，
        上一集的秒数会被当成新一集的续播点，客户端直接 seek 过去。
        """
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            brief = appmod.app.state.store.remember([make_tv()])[0]
            tv = brief["guid"]
            eg1 = fake.episode_guid(tv, 0)
            eg2 = fake.episode_guid(tv, 1)
            client.post("/v/api/v1/play/record", json={
                "guid": tv, "item_guid": eg2,
                "media_guid": fake.ep_media_guid(eg2),
                "ts": 120, "duration": 600})

            # 第 2 集本身仍是 120 秒续播
            info2 = client.post("/v/api/v1/play/info",
                                json={"item_guid": eg2}).json()["data"]
            self.assertEqual(info2["item"]["watched_ts"], 120)

            # 切到第 1 集：不能继承第 2 集的 120 秒
            for payload in ({"item_guid": eg1},
                            {"media_guid": fake.ep_media_guid(eg1)},
                            {"video_guid": fake.ep_video_guid(eg1)}):
                info1 = client.post("/v/api/v1/play/info",
                                    json=payload).json()["data"]
                self.assertEqual(info1["item"]["guid"], eg1, payload)
                self.assertEqual(info1["item"]["watched_ts"], 0, payload)
                self.assertEqual(info1["ts"], 0, payload)

    def test_play_link_carries_resume_position(self):
        """play/play 的 startTimestamp 要带进播放地址，原生播放器才会接着播。"""
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            brief = appmod.app.state.store.remember([make_tv()])[0]
            tv = brief["guid"]
            mg = fake.ep_media_guid(fake.episode_guid(tv, 0))
            data = client.post("/v/api/v1/play/play", json={
                "media_guid": mg, "startTimestamp": 90}).json()["data"]
            self.assertIn("start=90", data["play_link"])

    def test_detail_page_play_resumes_without_start_timestamp(self):
        """详情页起播不带 startTimestamp，服务端必须按播放记录补起点。

        客户端只在「继续观看」入口把进度回传（startTimestamp），从详情页
        点播放时什么都不带。只认前者就会出现「继续观看能接着播、从详情页
        进去从头播」。剧集还要只认最后观看的那一集，别串集。
        """
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            brief = appmod.app.state.store.remember([make_tv()])[0]
            tv = brief["guid"]
            eg1 = fake.episode_guid(tv, 0)
            eg2 = fake.episode_guid(tv, 1)
            client.post("/v/api/v1/play/record", json={
                "guid": tv, "item_guid": eg2,
                "media_guid": fake.ep_media_guid(eg2),
                "ts": 150, "duration": 600})

            same = client.post("/v/api/v1/play/play", json={
                "media_guid": fake.ep_media_guid(eg2)}).json()["data"]
            self.assertIn("start=150", same["play_link"])

            other = client.post("/v/api/v1/play/play", json={
                "media_guid": fake.ep_media_guid(eg1)}).json()["data"]
            self.assertNotIn("start=", other["play_link"])

    def test_movie_play_resumes_without_start_timestamp(self):
        with TestClient(appmod.app) as client:
            guid, mg = self.open_item(client)
            client.post("/v/api/v1/play/record", json={
                "item_guid": guid, "ts": 90, "duration": 600})
            data = client.post("/v/api/v1/play/play", json={
                "media_guid": mg}).json()["data"]
            self.assertIn("start=90", data["play_link"])

    def test_finished_item_leaves_history(self):
        with TestClient(appmod.app) as client:
            guid, _ = self.open_item(client)
            client.post("/v/api/v1/play/record", json={
                "item_guid": guid, "ts": 590, "duration": 600})
            with patch.object(playstate_api, "_passthrough", new=empty_list):
                self.assertEqual(client.get("/v/api/v1/play/list").json()["data"], [])
            self.assertEqual(
                client.get(f"/v/api/v1/item/{guid}").json()["data"]["is_watched"], 1)

    def test_more_menu_noop_and_official_passthrough(self):
        with TestClient(appmod.app) as client:
            guid, _ = self.open_item(client)
            self.assertEqual(
                client.get(f"/v/api/v1/media/itemfile/{guid}").json()["code"], 0)
            self.assertEqual(
                client.post("/v/api/v1/item/refresh", json={"guid": guid}).json()["code"], 0)
            with patch.object(playstate_api, "_passthrough", new=official_error):
                self.assertEqual(
                    client.put("/v/api/v1/item/favorite",
                               json={"guid": "0" * 32}).json()["code"], -6)


class IosResumeTest(unittest.TestCase):
    """iOS 起播：HLS 清零靠清单裁剪，直链 MP4 必须把真实进度交给客户端。"""

    IOS_UA = "Runner/1.13.1 (com.trim.media.ios; build:1131010) Flutter"

    def setUp(self):
        cfg = config.get()
        cfg["playstate"] = {}
        config.save(cfg)
        playstate.reset()
        playstate.load()

    def _ios_info(self, client, guid, eg, ts):
        client.post("/v/api/v1/play/record", json={
            "guid": guid, "item_guid": eg,
            "media_guid": fake.ep_media_guid(eg), "ts": ts, "duration": 600})
        resp = client.post("/v/api/v1/play/info", json={"item_guid": eg},
                           headers={"User-Agent": self.IOS_UA})
        return resp.json()["data"]

    def test_direct_media_keeps_progress_for_ios(self):
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            brief = appmod.app.state.store.remember([make_direct_tv()])[0]
            guid = brief["guid"]
            eg = fake.episode_guid(guid, 1)
            info = self._ios_info(client, guid, eg, 120)
            self.assertEqual(info["item"]["guid"], eg)
            # 直链没有清单可裁剪：抹掉进度就等于永远从头播。
            self.assertEqual(info["item"]["watched_ts"], 120)
            self.assertEqual(info["ts"], 120)

    def test_hls_media_still_zeroed_for_ios(self):
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            brief = appmod.app.state.store.remember([make_tv()])[0]
            guid = brief["guid"]
            eg = fake.episode_guid(guid, 1)
            info = self._ios_info(client, guid, eg, 120)
            # HLS 走服务端裁剪，进度清零避免 App 复用旧 fncache 会话转圈。
            self.assertEqual(info["item"]["watched_ts"], 0)
            self.assertEqual(info["ts"], 0)


class PlayStateIsolationTest(unittest.TestCase):
    """播放状态按飞牛账号隔离（参考项目 v0.2.48 的做法）。"""

    def setUp(self):
        cfg = config.get()
        self._orig_playstate = cfg.get("playstate")
        self._orig_enabled = cfg.get("acl_enabled")
        cfg["playstate"] = {}
        cfg["acl_enabled"] = True
        config.save(cfg)
        playstate.reset()
        playstate.load()

    def tearDown(self):
        cfg = config.get()
        cfg["playstate"] = self._orig_playstate or {}
        cfg["acl_enabled"] = self._orig_enabled
        config.save(cfg)
        playstate.reset()

    def as_user(self, uid):
        return playstate_acl.push(
            playstate_acl.Identity(uid=uid, name=uid, via="session"))

    def test_history_isolated_between_accounts(self):
        token = self.as_user("u-a")
        try:
            playstate.record({"item_guid": "g1", "ts": 120, "duration": 600},
                             {"title": "甲看的片"})
        finally:
            playstate_acl.reset(token)
        token = self.as_user("u-a")
        try:
            self.assertEqual(playstate.ts_for("g1"), 120)
        finally:
            playstate_acl.reset(token)

        token = self.as_user("u-b")
        try:
            self.assertEqual(playstate.ts_for("g1"), 0)
            self.assertEqual(playstate.history_records(), [])
            row = playstate.apply({"guid": "g1"}, "g1")
            self.assertEqual((row["watched_ts"], row["ts"]), (0, 0))
        finally:
            playstate_acl.reset(token)

    def test_favorites_and_watched_isolated(self):
        token = self.as_user("u-a")
        try:
            playstate.add_favorite("g1", {"title": "甲收藏"})
            playstate.set_watched("g1")
            self.assertTrue(playstate.is_favorite("g1"))
        finally:
            playstate_acl.reset(token)
        token = self.as_user("u-b")
        try:
            self.assertFalse(playstate.is_favorite("g1"))
            self.assertEqual(playstate.watched_ts("g1"), 0)
            self.assertEqual(playstate.favorite_guids(), [])
        finally:
            playstate_acl.reset(token)

    def test_identified_progress_does_not_leak_to_unidentified(self):
        token = self.as_user("u-a")
        try:
            playstate.record({"item_guid": "g1", "ts": 200, "duration": 600}, {})
        finally:
            playstate_acl.reset(token)
        # 未识别身份（ACL 关闭/客户端不带 token）走全局分区，看不到账号进度。
        self.assertEqual(playstate.ts_for("g1"), 0)
        self.assertEqual(playstate.history_records(), [])

    def test_legacy_global_history_adopted_by_admin_once(self):
        cfg = config.get()
        cfg["playstate"] = {"history": {"g1": {
            "item_guid": "g1", "title": "旧记录", "ts": 300,
            "duration": 600, "updated_at": 1}}}
        config.save(cfg)
        playstate.reset()
        playstate.load()
        with patch("acl.is_admin", return_value=True):
            token = self.as_user("u-admin")
            try:
                self.assertEqual(playstate.ts_for("g1"), 300)
            finally:
                playstate_acl.reset(token)
        # 已经继承过，普通账号不会拿到旧记录。
        with patch("acl.is_admin", return_value=False):
            token = self.as_user("u-kid")
            try:
                self.assertEqual(playstate.ts_for("g1"), 0)
            finally:
                playstate_acl.reset(token)

    def test_http_requests_isolated_by_identity_header(self):
        """中间件把请求头解析成身份 → playstate 落到各自分区。

        注意这里 ACL 总开关是关的：身份识别与权限开关解耦，历史隔离不依赖它。
        """
        cfg = config.get()
        cfg["acl_enabled"] = False
        config.save(cfg)
        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            brief = appmod.app.state.store.remember([make_title()])[0]
            guid = brief["guid"]
            client.post("/v/api/v1/play/record",
                        headers={"x-user-id": "u-a"},
                        json={"item_guid": guid, "ts": 120, "duration": 600})
            a = client.post("/v/api/v1/play/info", headers={"x-user-id": "u-a"},
                            json={"item_guid": guid}).json()["data"]
            b = client.post("/v/api/v1/play/info", headers={"x-user-id": "u-b"},
                            json={"item_guid": guid}).json()["data"]
            self.assertEqual(a["item"]["watched_ts"], 120)
            self.assertEqual(b["item"]["watched_ts"], 0)
            with patch.object(playstate_api, "_passthrough", new=empty_list):
                self.assertEqual(
                    client.get("/v/api/v1/play/list",
                               headers={"x-user-id": "u-b"}).json()["data"], [])
                self.assertEqual(
                    len(client.get("/v/api/v1/play/list",
                                   headers={"x-user-id": "u-a"}).json()["data"]), 1)

    def test_non_admin_does_not_inherit_legacy(self):
        cfg = config.get()
        cfg["playstate"] = {"history": {"g1": {
            "item_guid": "g1", "ts": 300, "duration": 600, "updated_at": 1}}}
        config.save(cfg)
        playstate.reset()
        playstate.load()
        with patch("acl.is_admin", return_value=False):
            token = self.as_user("u-kid")
            try:
                self.assertEqual(playstate.ts_for("g1"), 0)
            finally:
                playstate_acl.reset(token)


class HistoryMergeTest(unittest.TestCase):
    """继续观看列表里，官方本地记录不许被虚拟记录挤到看不见的位置。"""

    def setUp(self):
        cfg = config.get()
        cfg["playstate"] = {}
        config.save(cfg)
        playstate.reset()
        playstate.load()

    def test_local_rows_not_pushed_to_tail_without_stamps(self):
        cards = [(1700000000.0 + i, {"guid": f"v{i}"}) for i in range(25)]
        local = [{"guid": "local", "path": "/vol2/a.mkv"}]
        merged = playstate_api._merge_history(cards, local)
        self.assertEqual(merged[0]["guid"], "local")
        self.assertEqual(len(merged), 26)

    def test_sorted_by_watch_time_when_available(self):
        cards = [(1700000000.0, {"guid": "old"}), (1700003000.0, {"guid": "new"})]
        local = [{"guid": "local", "update_time": 1700002000}]
        merged = playstate_api._merge_history(cards, local)
        self.assertEqual([r["guid"] for r in merged], ["new", "local", "old"])

    def test_row_time_accepts_milliseconds_and_rejects_position(self):
        self.assertEqual(playstate_api._row_time({"update_time": 1796366565}), 1796366565.0)
        self.assertEqual(playstate_api._row_time({"updated_at": 1796366565000}), 1796366565.0)
        # ts 是播放进度（秒），不是时间戳，不能当时间用。
        self.assertEqual(playstate_api._row_time({"ts": 2464}), 0.0)

    def test_row_time_uses_watched_ts(self):
        """官方本地行不带 update_time，观看时间只能看 watched_ts。"""
        self.assertEqual(playstate_api._row_time(
            {"guid": "x", "ts": 2012, "watched_ts": 1796367732}), 1796367732.0)

    def test_official_times_interleave_local_rows(self):
        """接口行无时间戳时，用官方库补来的 update_time 参与混排。"""
        cards = [(1700000000.0, {"guid": "v_old"}),
                 (1700009000.0, {"guid": "v_new"})]
        local = [{"guid": "L1", "ts": 100}, {"guid": "L2", "ts": 20}]
        merged = playstate_api._merge_history(
            cards, local, {"L1": 1700005000.0, "L2": 1700008000.0})
        self.assertEqual([r["guid"] for r in merged],
                         ["v_new", "L2", "L1", "v_old"])

    def test_tv_client_keeps_local_row_fields(self):
        """TV 端 normalize 只留白名单字段，官方本地行不能被洗掉。"""
        async def local_list(*_a, **_k):
            return JSONResponse({"code": 0, "msg": "", "data": [
                {"guid": "local1", "path": "/vol2/a.mkv", "ts": 10,
                 "item_guid": "local1"}]})

        with TestClient(appmod.app) as client:
            client.get("/v/online-admin")
            with patch.object(playstate_api, "_passthrough", new=local_list):
                resp = client.get("/v/api/v1/play/list",
                                  headers={"user-agent": "com.trim.tv/1.2.0"})
        row = resp.json()["data"][0]
        self.assertEqual(row["path"], "/vol2/a.mkv")
        self.assertEqual(row["ts"], 10)


if __name__ == "__main__":
    unittest.main()
