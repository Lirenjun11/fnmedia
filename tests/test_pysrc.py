"""TVBox Python 源（``class Spider``）适配层：子进程执行 / 各方法映射 / 分发接线。

用例全部离线：假源只在自己的进程里算字符串，不联网。
"""
import _bootstrap  # noqa: F401 - 统一临时 state 目录与 sys.path

import asyncio
import unittest

import cms
import config
import pysrc

FAKE_CODE = r'''
import json
import sys

class Spider(object):
    """测试用 TVBox Py 源：五个方法都按约定返回 JSON 字符串。"""

    def __init__(self):
        self.extend = ""

    def init(self, extend=""):
        self.extend = extend

    def homeContent(self, filter):
        return json.dumps({"class": [
            {"type_id": "20", "type_name": "电影"},
            {"type_id": "21", "type_name": "剧集"},
        ]})

    def homeVideoContent(self):
        return json.dumps({"list": []})

    def categoryContent(self, tid, pg, filter, extend):
        page = int(pg or 1)
        rows = [{"vod_id": "%s-%d" % (tid, page * 10 + i),
                 "vod_name": "片名%d" % i,
                 "vod_pic": "/pic/%d.jpg" % i,
                 "vod_remarks": "更新至%d集" % (i + 1),
                 "type_name": "电影"}
                for i in range(3)]
        return json.dumps({"list": rows, "page": page, "pagecount": 7,
                           "limit": 3, "total": 21})

    def detailContent(self, ids):
        vid = str(ids[0])
        return json.dumps({"list": [{
            "vod_id": vid,
            "vod_name": "详情" + vid,
            "vod_pic": "/cover.jpg",
            "vod_content": "简介正文",
            "vod_play_from": "lzm3u8$$$ffm3u8",
            "vod_play_url": (
                "第1集$https://cdn.example.com/1.m3u8"
                "#第2集$https://cdn.example.com/2.m3u8"
                "$$$第1集$https://silidm.example.com/play/1-1-1.html"),
        }]})

    def searchContent(self, key, quick, pg="1"):
        return json.dumps({"list": [{"vod_id": "s-" + key,
                                     "vod_name": key}]})

    def playerContent(self, flag, id, vipFlags=None):
        return json.dumps({"parse": 0,
                           "url": "https://cdn.example.com/real.m3u8",
                           "header": {"User-Agent": "UA-TEST"}})

    def isVideoFormat(self, url):
        return ".m3u8" in str(url)
'''

SLOW_CODE = r'''
import time

class Spider(object):
    def homeContent(self, filter):
        time.sleep(5)
        return "{}"
'''

NOISY_CODE = r'''
import json
import sys

class Spider(object):
    def homeContent(self, filter):
        print("debug: loading home")
        sys.stderr.write("warn: stderr noise\n")
        return json.dumps({"class": [{"type_id": "1", "type_name": "电影"}]})
'''

PARSE1_CODE = r'''
import json

class Spider(object):
    def playerContent(self, flag, id, vipFlags=None):
        return json.dumps({"parse": 1,
                           "playUrl": "https://vip.example.com/share/abc.html",
                           "url": "https://vip.example.com/share/abc.html"})
'''

ID_CODE = r'''
import json

class Spider(object):
    """分集地址是 TVBox 内部 ID 的源（旧版插件形态）。"""

    def homeContent(self, filter):
        return json.dumps({"class": [{"type_id": "1", "type_name": "剧"}]})

    def detailContent(self, ids):
        return json.dumps({"list": [{
            "vod_id": str(ids[0]),
            "vod_name": "内部ID剧",
            "vod_play_from": "jsm3u8",
            "vod_play_url": "第1集$152491|jsm3u8|1#第2集$152491|jsm3u8|2",
        }]})

    def playerContent(self, flag, id, vipFlags=None):
        return json.dumps({
            "parse": 0,
            "url": "https://cdn.example.com/%s-%s.m3u8" % (
                flag, str(id).split("|")[0])})
'''


def _source(code, sid="py_test", name="测试 Py 源"):
    return {"id": sid, "name": name, "kind": pysrc.KIND, "code": code,
            "api": "https://silidm.example.com", "enabled": True}


class PySrcTest(unittest.TestCase):
    def test_enabled_and_id_are_stable(self):
        self.assertTrue(pysrc.enabled(_source(FAKE_CODE)))
        self.assertFalse(pysrc.enabled({"kind": "drpy"}))
        self.assertFalse(pysrc.enabled(None))
        self.assertEqual(pysrc.new_id(FAKE_CODE), pysrc.new_id(FAKE_CODE))
        self.assertTrue(pysrc.new_id(FAKE_CODE).startswith("py_"))

    def test_extract_host(self):
        self.assertEqual(pysrc.extract_host(FAKE_CODE), "")
        self.assertEqual(pysrc.extract_host('HOST = "https://silidm.com"'),
                         "https://silidm.com")
        self.assertEqual(
            pysrc.extract_host("API = 'https://a.example.com/api.php'"), "")

    def test_home_classes(self):
        rows = asyncio.run(pysrc.classes(_source(FAKE_CODE)))
        self.assertEqual([r["id"] for r in rows], ["20", "21"])
        self.assertEqual(rows[0]["name"], "电影")

    def test_category_page_titles(self):
        titles, pagecount, total = asyncio.run(
            pysrc.page(None, _source(FAKE_CODE), "20", 2))
        self.assertEqual((pagecount, total), (7, 21))
        self.assertEqual(len(titles), 3)
        self.assertEqual(titles[0].vod_id, "20-20")
        self.assertEqual(titles[0].provider, "py_test")
        # 相对海报要按源站根地址补全
        self.assertEqual(titles[0].poster,
                         "https://silidm.example.com/pic/0.jpg")
        self.assertEqual(titles[0].remarks, "更新至1集")

    def test_search(self):
        rows = asyncio.run(pysrc.search_titles(None, _source(FAKE_CODE), "狂飙"))
        self.assertEqual([r.title for r in rows], ["狂飙"])
        self.assertEqual(rows[0].provider_name, "测试 Py 源")

    def test_detail_builds_lines(self):
        data = asyncio.run(pysrc.detail(None, _source(FAKE_CODE), "5595"))
        self.assertIsNotNone(data)
        self.assertEqual(data["title"], "详情5595")
        self.assertEqual(data["cover"], "https://silidm.example.com/cover.jpg")
        self.assertEqual(list(data["lines"]), ["lzm3u8", "ffm3u8"])
        first = data["lines"]["lzm3u8"][0]
        self.assertEqual(first.title, "第1集")
        self.assertTrue(first.direct)
        # 相对地址/直链判定由 parse_play 统一处理，这里确认不是直链的线路
        self.assertFalse(data["lines"]["ffm3u8"][0].direct)

    def test_play_resolves_page_url(self):
        got = asyncio.run(pysrc.play(
            _source(FAKE_CODE), "https://silidm.example.com/play/1-1-1.html"))
        self.assertEqual(got, "https://cdn.example.com/real.m3u8")

    def test_play_skips_direct_media(self):
        """已经是 m3u8 的地址不再起子进程问一遍。"""
        got = asyncio.run(pysrc.play(
            _source(FAKE_CODE), "https://cdn.example.com/1.m3u8"))
        self.assertEqual(got, "")

    def test_play_gives_up_when_parse_required(self):
        """``parse=1`` 且只给分享页：服务端没有 VIP 解析器，宁可返回空让上层报错。"""
        got = asyncio.run(pysrc.play(
            _source(PARSE1_CODE), "https://silidm.example.com/play/1-1-1.html"))
        self.assertEqual(got, "")

    def test_play_accepts_direct_url_even_if_parse_flag(self):
        """``parse=1`` 但 url 本身是 m3u8 时照样能用，别白扔一个直链。"""
        code = PARSE1_CODE.replace(
            '"url": "https://vip.example.com/share/abc.html"',
            '"url": "https://cdn.example.com/x.m3u8"')
        got = asyncio.run(pysrc.play(
            _source(code), "https://silidm.example.com/play/1-1-1.html"))
        self.assertEqual(got, "https://cdn.example.com/x.m3u8")

    def test_parse_play_keeps_internal_ids_only_when_asked(self):
        """CMS 采集站默认丢非 http 分集；py 源传 keep_internal 才保留。"""
        froms, urls = "jsm3u8", "第1集$152491|jsm3u8|1#第2集$152491|jsm3u8|2"
        self.assertEqual(cms.parse_play(froms, urls, "https://a.invalid"), {})
        lines = cms.parse_play(froms, urls, "https://a.invalid",
                               keep_internal=True)
        eps = lines["jsm3u8"]
        self.assertEqual([e.url for e in eps],
                         ["152491|jsm3u8|1", "152491|jsm3u8|2"])
        self.assertFalse(eps[0].direct)
        self.assertEqual(eps[0].title, "第1集")

    def test_detail_keeps_internal_id_lines(self):
        """旧版插件的内部 ID 分集必须成线，不能再丢成 lines=0。"""
        data = asyncio.run(pysrc.detail(None, _source(ID_CODE), "152491"))
        self.assertIsNotNone(data)
        eps = data["lines"]["jsm3u8"]
        self.assertEqual(len(eps), 2)
        self.assertEqual(eps[0].url, "152491|jsm3u8|1")
        self.assertFalse(eps[0].direct)

    def test_play_resolves_internal_id_with_flag(self):
        """内部 ID 原样递给 playerContent，线路名作为 flag 一起传。"""
        got = asyncio.run(pysrc.play(
            _source(ID_CODE), "152491|jsm3u8|1", flag="jsm3u8"))
        self.assertEqual(got, "https://cdn.example.com/jsm3u8-152491.m3u8")

    def test_play_resolves_protocol_relative_url(self):
        """playerContent 回 ``//host/x.m3u8`` 时按源站根地址补协议。"""
        code = ID_CODE.replace(
            '"url": "https://cdn.example.com/%s-%s.m3u8" % (',
            '"url": "//cdn.example.com/%s-%s.m3u8" % (')
        got = asyncio.run(pysrc.play(
            _source(code), "152491|jsm3u8|1", flag="jsm3u8"))
        self.assertEqual(got, "https://cdn.example.com/jsm3u8-152491.m3u8")

    def test_stdout_noise_does_not_break_result(self):
        rows = asyncio.run(pysrc.classes(_source(NOISY_CODE)))
        self.assertEqual([r["id"] for r in rows], ["1"])

    def test_timeout_is_reported(self):
        got = asyncio.run(pysrc.call(_source(SLOW_CODE), "homeContent", True,
                                     timeout=1.0))
        self.assertFalse(got.get("ok"))
        self.assertIn("超时", str(got.get("error")))

    def test_crash_is_reported(self):
        got = asyncio.run(pysrc.call(_source(""), "homeContent", True))
        self.assertFalse(got.get("ok"))

    def test_probe_rejects_non_spider(self):
        probe = asyncio.run(pysrc.probe(None, _source("x = 1\n")))
        self.assertFalse(probe["ok"])
        self.assertIn("class Spider", probe["message"])

    def test_probe_ok(self):
        probe = asyncio.run(pysrc.probe(None, _source(FAKE_CODE)))
        self.assertTrue(probe["ok"])
        self.assertEqual(probe["classes"], 2)

    def test_cms_search_dispatches_py(self):
        found = asyncio.run(cms.search_source(None, _source(FAKE_CODE), "狂飙", 3.0))
        self.assertEqual([t.title for t in found], ["狂飙"])

    def test_catalog_classes_dispatches_py(self):
        import catalog

        got = asyncio.run(catalog.client_get_classes(None, _source(FAKE_CODE)))
        self.assertEqual(got["code"], 1)
        self.assertEqual([c["type_id"] for c in got["class"]], ["20", "21"])

    def test_ensure_lines_fills_brief(self):
        src = _source(FAKE_CODE)
        cfg = config.get()
        original = list(cfg.get("sources") or [])
        cfg["sources"] = original + [src]
        config.save(cfg)
        try:
            store = cms.TitleStore()
            brief = {"guid": "b" * 32, "provider": "py_test", "title": "详情5595",
                     "vod_id": "5595", "lines": {}, "line_names": []}
            store.put_brief(brief)
            out = asyncio.run(pysrc.ensure_lines(None, store, brief))
            self.assertEqual(list(out["lines"]), ["lzm3u8", "ffm3u8"])
            self.assertEqual(out["episodes"], 2)
            self.assertTrue(out["is_tv"])
            self.assertEqual(out["primary_ext"], "m3u8")
            self.assertEqual(out["line_sources"]["lzm3u8"], "py_test")
            # 已补过线路的 brief 直接返回，不再起子进程
            again = asyncio.run(pysrc.ensure_lines(None, store, out))
            self.assertIs(again, out)
        finally:
            cfg = config.get()
            cfg["sources"] = original
            config.save(cfg)


if __name__ == "__main__":
    unittest.main()
