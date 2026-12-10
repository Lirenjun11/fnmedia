import _bootstrap
import unittest
import unittest.mock
from types import SimpleNamespace

import app as appmod
import danmaku
import fake

UA_BROWSER = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
UA_APP = "okhttp/4.9.0 fnos-tv/1.2.3"


def _req(ua: str, host: str = "nas.local:5666"):
    return SimpleNamespace(url=SimpleNamespace(scheme="http", netloc=host),
                           headers={"host": host, "user-agent": ua})


class SubGuidTest(unittest.TestCase):
    def test_roundtrip(self):
        guid = danmaku.sub_guid("使徒行者2：谍影行动", 1, 5)
        self.assertTrue(guid.startswith("danmaku."))
        self.assertEqual(danmaku.sub_decode(guid),
                         ("使徒行者2：谍影行动", 1, 5, "srt"))

    def test_roundtrip_keeps_format(self):
        # 同一集要能同时挂 VTT / SRT 两条轨，格式必须编进 guid。
        guid = danmaku.sub_guid("使徒行者2：谍影行动", 1, 5, "vtt")
        self.assertEqual(danmaku.sub_decode(guid),
                         ("使徒行者2：谍影行动", 1, 5, "vtt"))
        self.assertNotEqual(guid, danmaku.sub_guid("使徒行者2：谍影行动", 1, 5))

    def test_movie_uses_zero_season(self):
        guid = danmaku.sub_guid("流浪地球2", 0, 0)
        self.assertEqual(danmaku.sub_decode(guid), ("流浪地球2", 0, 0, "srt"))

    def test_bad_guid_rejected(self):
        self.assertIsNone(danmaku.sub_decode("abc"))
        self.assertIsNone(danmaku.sub_decode("danmaku.!!!"))


class AssRenderTest(unittest.TestCase):
    def _items(self):
        return [{"time": 1.0, "mode": 1, "color": 0xFFFFFF, "text": "前方高能"},
                {"time": 2.0, "mode": 5, "color": 0xFF0000, "text": "顶部"},
                {"time": 3.0, "mode": 4, "color": 0x00FF00, "text": "底部"}]

    def test_scroll_uses_move_and_top_bottom_pinned(self):
        ass = danmaku.ass_for(self._items())
        self.assertIn("[Script Info]", ass)
        self.assertIn("Style: DM,", ass)
        lines = [ln for ln in ass.splitlines() if ln.startswith("Dialogue:")]
        self.assertEqual(len(lines), 3)
        self.assertIn("\\move(", lines[0])
        self.assertIn("\\an8", lines[1])
        self.assertIn("\\an2", lines[2])

    def test_text_escaped_and_empty_dropped(self):
        ass = danmaku.ass_for([{"time": 0, "text": "a{b}c"},
                               {"time": 1, "text": "   "}])
        self.assertIn("a(b)c", ass)
        self.assertEqual(len([ln for ln in ass.splitlines()
                              if ln.startswith("Dialogue:")]), 1)

    def test_negative_time_skipped(self):
        ass = danmaku.ass_for([{"time": -5, "text": "x"}])
        self.assertNotIn("Dialogue:", ass)


class MatchHelperTest(unittest.TestCase):
    def test_title_candidates_strip_language_tail(self):
        cands = danmaku._title_candidates("使徒行者2：谍影行动 粤语版")
        self.assertIn("使徒行者2：谍影行动 粤语版", cands)
        self.assertIn("使徒行者2：谍影行动", cands)
        self.assertIn("使徒行者2", cands)

    def test_pick_episode_by_number(self):
        animes = [{"animeTitle": "示例剧", "episodes": [
            {"episodeId": 11, "episodeTitle": "第1集"},
            {"episodeId": 13, "episodeTitle": "第3集"}]}]
        picked = danmaku._pick_episode(animes, "示例剧", 1, 3)
        self.assertEqual(picked["episode_id"], 13)

    def test_pick_episode_skips_unrelated_title(self):
        animes = [{"animeTitle": "完全不同的片", "episodes": [{"episodeId": 9}]}]
        self.assertIsNone(danmaku._pick_episode(animes, "示例剧", 1, 1))


class HtmlInjectTest(unittest.TestCase):
    def _resp(self, body: bytes, ctype: str = "text/html; charset=utf-8"):
        return appmod.Response(content=body, status_code=200,
                               headers={"content-type": ctype})

    def test_injects_before_body_tag(self):
        out = appmod._dm_inject_body(self._resp(b"<html><body>hi</body></html>"))
        self.assertIsNotNone(out)
        self.assertIn(b"/v/danmaku/inject.js", out.body)
        self.assertLess(out.body.index(b"inject.js"), out.body.index(b"</body>"))

    def test_skips_non_html(self):
        self.assertIsNone(appmod._dm_inject_body(self._resp(b"{}", "application/json")))

    def test_skips_already_injected(self):
        body = b'<body><script src="/v/danmaku/inject.js" defer></script></body>'
        self.assertIsNone(appmod._dm_inject_body(self._resp(body)))

    def test_drops_content_encoding(self):
        resp = appmod.Response(content=b"<body></body>", status_code=200,
                               headers={"content-type": "text/html",
                                        "content-encoding": "gzip",
                                        "content-length": "999"})
        out = appmod._dm_inject_body(resp)
        self.assertNotIn("content-encoding", {k.lower() for k in out.headers})
        self.assertEqual(out.headers["content-length"], str(len(out.body)))


class StampPlayTest(unittest.TestCase):
    def _payload(self):
        return {"code": 0, "msg": "", "data": {
            "guid": "g" * 32, "type": "Episode",
            "item": {"title": "示例剧", "episode_number": 3}}}

    def test_app_gets_danmaku_subtitle_track(self):
        payload = self._payload()
        with unittest.mock.patch.object(danmaku, "available", lambda: True):
            appmod._dm_stamp_play(payload, _req(UA_APP), "示例剧", 1, 3)
        data = payload["data"]
        self.assertTrue(data["subtitle_guid"].startswith("danmaku."))
        self.assertEqual(data["is_subtitle_external"], 1)
        self.assertIn("/v/api/v1/subtitle/raw/", data["subtitle_link"])
        titles = [s.get("title") for s in data["subtitle_streams"]]
        self.assertIn("弹幕 VTT", titles)
        self.assertIn("弹幕 SRT", titles)
        self.assertEqual(data["item"]["subtitle_guid"], data["subtitle_guid"])

    def test_browser_not_stamped(self):
        payload = self._payload()
        appmod._dm_stamp_play(payload, _req(UA_BROWSER), "示例剧", 1, 3)
        self.assertFalse(payload["data"].get("subtitle_guid"))

    def test_existing_official_subtitle_kept(self):
        # 官方已有字幕：默认选择仍留给官方，但「弹幕」要列进菜单让用户能切。
        payload = self._payload()
        payload["data"]["subtitle_guid"] = "official-guid"
        with unittest.mock.patch.object(danmaku, "available", lambda: True):
            appmod._dm_stamp_play(payload, _req(UA_APP), "示例剧", 1, 3)
        data = payload["data"]
        self.assertEqual(data["subtitle_guid"], "official-guid")
        titles = [s.get("title") for s in data["subtitle_streams"]]
        self.assertIn("弹幕 VTT", titles)
        # item 里的数组是 App 字幕菜单真正读的那份，同样要有。
        self.assertIn("弹幕 VTT", [s.get("title")
                              for s in data["item"]["subtitle_streams"]])

    def test_item_streams_filled(self):
        # play/info 的 item 自带 subtitle_streams=[]；只写顶层时 App 菜单空。
        payload = self._payload()
        payload["data"]["item"]["subtitle_streams"] = []
        with unittest.mock.patch.object(danmaku, "available", lambda: True):
            appmod._dm_stamp_play(payload, _req(UA_APP), "示例剧", 1, 3)
        item = payload["data"]["item"]
        self.assertEqual(len(item["subtitle_streams"]), 2)
        self.assertTrue(item["subtitle_streams"][0]["link"]
                        .startswith("/v/api/v1/subtitle/raw/"))

    def test_play_response_filled(self):
        # play/play 不填字幕字段时，App 认为本条无字幕，选中「弹幕」也是空的。
        payload = {"code": 0, "data": {"play_link": "/x.m3u8",
                                       "subtitle_guid": "",
                                       "is_subtitle_external": 0}}
        with unittest.mock.patch.object(danmaku, "available", lambda: True):
            appmod._dm_fill_play_subs(payload, _req(UA_APP),
                                      {"title": "示例剧", "is_tv": True}, 2, {})
        data = payload["data"]
        self.assertTrue(data["subtitle_guid"].startswith("danmaku."))
        self.assertEqual(data["is_subtitle_external"], 1)
        self.assertIn("/v/api/v1/subtitle/raw/", data["subtitle_link"])

    def test_play_response_yields_to_official_subtitle(self):
        payload = {"code": 0, "data": {"subtitle_guid": "official-guid"}}
        with unittest.mock.patch.object(danmaku, "available", lambda: True):
            appmod._dm_fill_play_subs(payload, _req(UA_APP),
                                      {"title": "示例剧", "is_tv": True}, 2,
                                      {"subtitle_guid": "official-guid"})
        self.assertEqual(payload["data"]["subtitle_guid"], "official-guid")


class SrtRenderTest(unittest.TestCase):
    def test_cues_stay_in_sync_and_never_move_text(self):
        # iOS 只吃 SRT：时间轴不能因为「每条要显示 3 秒」而被整体推后。
        srt = danmaku.srt_for([{"time": 1.0, "text": "a"},
                               {"time": 2.0, "text": "b"},
                               {"time": 60.0, "text": "c"}])
        # 1.0 和 2.0 相隔不到 _SUB_GAP，只留第一条（否则同屏两行）。
        self.assertIn("00:00:01,000 --> 00:00:02,700", srt)
        self.assertIn("00:01:00,000 --> 00:01:01,700", srt)
        self.assertNotIn("b\r\n", srt)
        self.assertNotIn("\\move", srt)

    def test_single_line_at_a_time(self):
        # 一口气丢 20 条同刻弹幕：字幕形态下一屏只能有一条。
        items = [{"time": 1.0 + i * 0.01, "text": f"t{i}"} for i in range(20)]
        srt = danmaku.srt_for(items)
        self.assertEqual(srt.count(" --> "), 1)

    def test_cues_never_overlap(self):
        # 重叠的 cue 会同时渲染 → 同屏多行，观感崩。
        def sec(txt: str) -> float:
            hms, ms = txt.replace(".", ",").split(",")
            h, m, s = (int(x) for x in hms.split(":"))
            return h * 3600 + m * 60 + s + int(ms) / 1000

        items = [{"time": t, "text": f"t{t}"} for t in
                 (0.0, 0.5, 1.0, 2.0, 3.0, 6.0, 6.4, 20.0)]
        spans = []
        for block in danmaku.srt_for(items).split("\r\n\r\n"):
            lines = block.strip().split("\r\n")
            if len(lines) < 2 or "-->" not in lines[1]:
                continue
            a, b = [x.strip() for x in lines[1].split("-->")]
            spans.append((sec(a), sec(b)))
        for prev, nxt in zip(spans, spans[1:]):
            self.assertLessEqual(prev[1], nxt[0] + 1e-6)

    def test_line_endings_are_crlf(self):
        # 官方外挂字幕（库里真实 .srt）是 CRLF；按 \r\n 切行的解析器遇到纯 LF
        # 会把整份当一行，App 报「该字幕文件解析失败」。
        srt = danmaku.srt_for([{"time": 1.0, "text": "a"},
                               {"time": 2.0, "text": "b"}])
        self.assertIn("\r\n", srt)
        self.assertEqual(srt.count("\r\n"), srt.count("\n"))
        self.assertTrue(srt.endswith("\r\n"))

    def test_duplicate_comments_collapsed(self):
        srt = danmaku.srt_for([{"time": 1.0, "text": "a"},
                               {"time": 1.0, "text": "a"}])
        self.assertEqual(srt.count(" --> "), 1)


class VttRenderTest(unittest.TestCase):
    def test_header_and_dot_times(self):
        vtt = danmaku.vtt_for([{"time": 1.0, "text": "a"},
                               {"time": 60.0, "text": "b"}])
        self.assertTrue(vtt.startswith("WEBVTT"))
        # VTT 的小数点用「.」，SRT 用「,」——写成逗号 AVPlayer 直接不认。
        self.assertIn("00:00:01.000 --> 00:00:02.700", vtt)
        self.assertIn("00:01:00.000 --> 00:01:01.700", vtt)
        self.assertNotIn(",000 -->", vtt)

    def test_empty_still_valid_header(self):
        vtt = danmaku.vtt_for([])
        self.assertTrue(vtt.startswith("WEBVTT"))
        self.assertNotIn(" --> ", vtt)


class StampStreamTest(unittest.TestCase):
    def test_stream_payload_gets_subtitle_stream(self):
        # App 的「字幕列表」读 stream/stream_list 的 subtitle_streams。
        data = {"subtitle_streams": []}
        with unittest.mock.patch.object(danmaku, "available", lambda: True):
            appmod._dm_stamp_streams(
                data, _req(UA_APP), {"title": "示例剧", "is_tv": True}, 1,
                "m" * 32)
        rows = data["subtitle_streams"]
        self.assertEqual(len(rows), 2)
        # 官方按 format 过滤外挂字幕：不给客户端认的格式，这条等于不存在。
        self.assertEqual([r["format"] for r in rows], ["vtt", "srt"])
        self.assertEqual([r["codec_name"] for r in rows], ["webvtt", "subrip"])
        self.assertTrue(all(r["codec_type"] == "subtitle" for r in rows))

    def test_ios_gets_vtt_first(self):
        # iOS 原生播放器只吃 WebVTT，默认那条必须排前面。
        data = {"subtitle_streams": []}
        with unittest.mock.patch.object(danmaku, "available", lambda: True):
            appmod._dm_stamp_streams(
                data, _req("AppleCoreMedia/1.0.0 (iPhone; CPU iPhone OS 17_1)"),
                {"title": "示例剧", "is_tv": False}, 0, "m" * 32)
        self.assertEqual(data["subtitle_streams"][0]["codec_name"], "webvtt")

    def test_dl_returns_raw_file_not_json(self):
        # 官方 /subtitle/dl/:guid 回裸文件（octet-stream + attachment），
        # 回 JSON 会被客户端当成字幕内容 → 解析失败 / 零 cue。
        guid = danmaku.sub_guid("示例剧", 1, 1, "srt")
        resp = appmod._dm_file_response(guid, "1\r\n00:00:00,000 --> 00:00:01,000\r\n嗨\r\n", "srt")
        self.assertEqual(resp.headers["content-type"], "application/octet-stream")
        self.assertIn(f"filename={guid}.srt", resp.headers["content-disposition"])
        self.assertTrue(resp.body.decode("utf-8").startswith("1"))

    def test_dl_vtt_uses_vtt_type(self):
        guid = danmaku.sub_guid("示例剧", 1, 1, "vtt")
        resp = appmod._dm_file_response(guid, "WEBVTT\r\n\r\n", "vtt")
        self.assertIn("text/vtt", resp.headers["content-type"])
        self.assertIn(f"filename={guid}.vtt", resp.headers["content-disposition"])


if __name__ == "__main__":
    unittest.main()
