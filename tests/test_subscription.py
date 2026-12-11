import _bootstrap  
import json
import unittest
from unittest.mock import patch

import config
import subscription

_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58encode(value: str) -> str:
    n = int.from_bytes(value.encode(), "big")
    out = ""
    while n:
        n, rem = divmod(n, 58)
        out = _ALPHABET[rem] + out
    zeros = len(value.encode()) - len(value.encode().lstrip(b"\x00"))
    return "1" * zeros + out


class SubscriptionTest(unittest.TestCase):
    def test_base58_roundtrip(self):
        payload = json.dumps({"cache_time": 7200, "api_site": {}}, ensure_ascii=False)
        encoded = b58encode(payload)
        self.assertEqual(subscription.b58decode(encoded).decode(), payload)

    def test_decode_api_site_config(self):
        payload = {
            "cache_time": 7200,
            "api_site": {
                "example.invalid": {
                    "name": "🎬示例源",
                    "api": "https://example.invalid/api.php/provide/vod/at/json",
                    "detail": "https://example.invalid",
                }
            },
        }
        items, report = subscription.normalize(subscription.decode_payload(b58encode(
            json.dumps(payload, ensure_ascii=False))))
        self.assertEqual(report["added"], 1)
        self.assertFalse(items[0]["enabled"])
        self.assertTrue(items[0]["id"].startswith("s_"))
        self.assertEqual(items[0]["api"], payload["api_site"]["example.invalid"]["api"])
        self.assertEqual(items[0]["key"], "example.invalid")
        self.assertEqual(items[0]["detail"], "https://example.invalid")
        self.assertEqual(items[0]["name"], "🎬示例源")

    def test_decode_libretv_sourcelist(self):
        payload = {"sources": [
            {"name": "A", "url": "https://example.invalid/api.php/provide/vod"},
            {"name": "🔞成人", "url": "https://example.invalid/adult/api.php/provide/vod"},
            {"name": "bad", "url": "ftp://example.invalid/x"},
        ]}
        items, report = subscription.normalize(payload)
        self.assertEqual(len(items), 2)
        self.assertEqual(report["skipped"], 1)
        self.assertEqual(report["adult"], 1)
        self.assertTrue(any(i.get("adult") for i in items))
        self.assertEqual(items[0]["name"], "A")

    def test_decode_tolerates_comments_and_trailing_comma(self):
        raw = '// box.json\n// 说明行\n{"sites": [{"api": "http://a.invalid/x"},],}\n'
        obj = subscription.decode_payload(raw)
        self.assertEqual(obj["sites"][0]["api"], "http://a.invalid/x")

    def test_decode_keeps_url_slashes(self):
        obj = subscription.decode_payload('{"api": "https://a.invalid//p"}')
        self.assertEqual(obj["api"], "https://a.invalid//p")

    def test_tvbox_sites_only_cms(self):
        payload = {"sites": [
            {"key": "a", "name": "CMS", "type": 1,
             "api": "https://example.invalid/api.php/provide/vod"},
            {"key": "b", "name": "XBPQ", "type": 3,
             "api": "https://example.invalid/api.php/provide/vod"},
        ]}
        items, _ = subscription.normalize(payload)
        self.assertEqual(len(items), 1)

    def test_script_sites_picks_py_and_drpy_rules(self):
        payload = {"sites": [
            {"key": "py", "name": "远程 PY", "type": 3,
             "api": "https://example.invalid/spider.py"},
            {"key": "dr", "name": "远程 JS", "type": 3,
             "api": "https://cdn.invalid/lib/drpy2.min.js",
             "ext": "https://cdn.invalid/rule/demo.js"},
            {"key": "csp", "name": "爬虫", "type": 3, "api": "csp_XBPQ"},
            {"key": "cms", "name": "CMS", "type": 1,
             "api": "https://example.invalid/api.php/provide/vod"},
        ]}
        rows = subscription.script_sites(payload)
        self.assertEqual(len(rows), 2)
        kinds = {r["kind"]: r["url"] for r in rows}
        self.assertEqual(kinds["py"], "https://example.invalid/spider.py")
        # drpyS 只取规则（ext），不取引擎
        self.assertEqual(kinds["drpy"], "https://cdn.invalid/rule/demo.js")

    def test_script_sites_resolves_relative_paths(self):
        payload = {"sites": [
            {"key": "py", "name": "豆瓣", "type": 3, "api": "./py/douban.py"},
            {"key": "js", "name": "JS", "type": 3,
             "api": "./lib/drpy2.min.js", "ext": "./js/demo.js"},
        ]}
        base = "https://clun.top/box.json"
        rows = subscription.script_sites(payload, base)
        urls = {r["kind"]: r["url"] for r in rows}
        self.assertEqual(urls["py"], "https://clun.top/py/douban.py")
        self.assertEqual(urls["drpy"], "https://clun.top/js/demo.js")
        # 没有订阅地址时，相对路径不能当成 URL 抛给下载器
        self.assertEqual(subscription.script_sites(payload), [])

    def test_unwrap_cors_proxy_prefix(self):
        inner = "https://example.invalid/api.php/provide/vod"
        wrapped = "https://worker.invalid/?url=https%3A%2F%2Fexample.invalid%2Fapi.php%2Fprovide%2Fvod"
        self.assertEqual(subscription.unwrap_proxy(wrapped), inner)

    def test_intranet_subscription_allowed_by_default(self):
        subscription._public_url("http://192.168.1.10/subscription")

    def test_intranet_subscription_blocked_when_disabled(self):
        blocked = {**config.DEFAULTS, "allow_intranet": False}
        with patch.object(config, "get", return_value=blocked):
            with self.assertRaises(ValueError):
                subscription._public_url("http://192.168.1.10/subscription")

    def test_merge_all_keeps_manual_sources(self):
        def src(sid, api, origin="subscription"):
            return {"id": sid, "name": sid, "api": api,
                    "enabled": True, "from": origin}
        remote = [src("s_new", "https://a.invalid/api.php/provide/vod")]
        manual = src("s_manual", "https://m.invalid/api.php/provide/vod", "manual")
        merged, stats = subscription.merge_all(remote, [manual])
        self.assertEqual(stats["new_sources"], 1)
        self.assertEqual(stats["sources_total"], 2)
        self.assertEqual({s["id"] for s in merged}, {"s_new", "s_manual"})

    def test_merge_keeps_local_enabled_and_manual(self):
        remote = [{"id": "s_1", "name": "新名", "api": "https://example.invalid/api.php/provide/vod",
                   "enabled": False, "from": "subscription"}]
        local = [
            {"id": "s_1", "name": "旧名", "api": "https://example.invalid/old",
             "enabled": True, "from": "manual"},
            {"id": "s_2", "name": "手动", "api": "https://example.invalid/manual",
             "enabled": True, "from": "manual"},
        ]
        merged, stats = subscription.merge(remote, local)
        by_id = {s["id"]: s for s in merged}
        self.assertEqual(stats["added"], 0)
        self.assertEqual(stats["updated"], 1)
        self.assertTrue(by_id["s_1"]["enabled"])
        self.assertEqual(by_id["s_1"]["name"], "新名")
        self.assertIn("s_2", by_id)


if __name__ == "__main__":
    unittest.main()
