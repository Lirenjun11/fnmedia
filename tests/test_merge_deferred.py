"""同名跨源合并：不带分集的源（drpy / Python / 红果）不能各自掉队。

老逻辑只合并「搜索结果自带分集」的源（CMS），其余源被踢出去单独成卡，
用户开了「跨源聚合搜索」仍看到一堆同名卡。现在它们挂进合并卡的
``deferred``，详情/起播时再补线路，名字带「源名称：线路名」。
"""
import _bootstrap
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import app as appmod
import cms


def _ep(url="http://a.invalid/1.m3u8"):
    return cms.Episode("第1集", url)


def _ready(provider, name, line, title="同名剧"):
    return cms.OnlineTitle(provider=provider, provider_name=name, vod_id="1",
                           title=title, type_name="电视剧",
                           lines={line: [_ep(f"http://{provider}.invalid/1.m3u8")]})


def _pending(provider, name, vod_id="2", title="同名剧"):
    return cms.OnlineTitle(provider=provider, provider_name=name,
                           vod_id=vod_id, title=title, type_name="短剧")


class MergeDeferredTest(unittest.TestCase):
    def test_pending_source_joins_merged_card(self):
        """CMS 卡 + Python 源卡同名：合并成一张，Python 源挂在 deferred。"""
        merged = cms.merge_titles([
            _ready("s_a", "本地", "线路A"),
            _pending("py_x", "电影先生", "77"),
        ])
        self.assertEqual(len(merged), 1)
        card = merged[0]
        self.assertEqual(card.provider, "s_a")
        self.assertEqual(list(card.lines), ["线路A"])
        self.assertEqual(card.deferred,
                         [{"provider": "py_x", "vod_id": "77",
                           "provider_name": "电影先生"}])

    def test_all_pending_sources_still_merge(self):
        """两边都没有分集（Python + drpy）也要合并，主卡按 provider 定序。"""
        merged = cms.merge_titles([
            _pending("py_x", "电影先生", "77"),
            _pending("js_y", "6v"),
        ])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].provider, "js_y")
        self.assertEqual([d["provider"] for d in merged[0].deferred], ["py_x"])

    def test_brief_carries_deferred(self):
        import fake
        card = cms.merge_titles([_ready("s_a", "本地", "线路A"),
                                 _pending("py_x", "电影先生", "77")])[0]
        brief = fake.brief_of(card, "g" * 32)
        self.assertEqual(brief["deferred"][0]["provider"], "py_x")
        self.assertEqual(brief["line_sources"], {"线路A": "s_a"})


class ExpandDeferredTest(unittest.TestCase):
    def _request(self, store):
        return SimpleNamespace(app=SimpleNamespace(
            state=SimpleNamespace(store=store, src=None)))

    def _brief(self, **kw):
        brief = {
            "guid": "g" * 32, "provider": "s_a", "provider_name": "本地",
            "vod_id": "1", "title": "同名剧",
            "lines": {"线路A": [{"title": "第1集",
                                 "url": "http://a.invalid/1.m3u8",
                                 "direct": True, "headers": {}}]},
            "line_names": ["线路A"], "line_sources": {"线路A": "s_a"},
            "episodes": 1, "is_tv": False, "primary_ext": "m3u8",
            "deferred": [{"provider": "py_x", "vod_id": "77",
                          "provider_name": "电影先生"}],
        }
        brief.update(kw)
        return brief

    def test_expand_appends_prefixed_lines_and_writes_back(self):
        store = cms.TitleStore()
        brief = self._brief()
        store.put_brief(brief)

        async def fake_lines(request, provider, vod_id):
            self.assertEqual((provider, vod_id), ("py_x", "77"))
            return {"bfzym3u8": [{"title": "第1集",
                                  "url": "https://p.invalid/1.m3u8",
                                  "direct": True, "headers": {}}]}

        with patch.object(appmod, "_source_lines", new=fake_lines), \
                patch.object(appmod.acl, "provider_allowed", return_value=True):
            out = asyncio.run(appmod._expand_deferred(
                self._request(store), dict(brief)))

        self.assertEqual(out["line_names"], ["线路A", "电影先生：bfzym3u8"])
        self.assertEqual(out["line_sources"]["电影先生：bfzym3u8"], "py_x")
        self.assertEqual(out["deferred"], [])
        self.assertEqual(out["episodes"], 1)
        # 写回 store：下次打开不再回源
        self.assertEqual(store.get("g" * 32)["line_names"],
                         ["线路A", "电影先生：bfzym3u8"])

    def test_expand_skips_unauthorized_source(self):
        """无权源不回源，但 deferred 要留着：store 是进程级共享的。

        以前这里顺手把 deferred 清空，只要一次无身份的请求（或授权稍后才
        补上）走过详情页，这个来源就永久从换线菜单里消失了。
        """
        store = cms.TitleStore()
        with patch.object(appmod, "_source_lines", new=None), \
                patch.object(appmod.acl, "provider_allowed", return_value=False):
            out = asyncio.run(appmod._expand_deferred(
                self._request(store), self._brief()))
        self.assertEqual(out["line_names"], ["线路A"])
        self.assertEqual([d["provider"] for d in out["deferred"]], ["py_x"])

    def test_expand_keeps_failed_source_while_adding_others(self):
        """一个来源补到、另一个超时：补到的并进来，超时的留在 deferred。"""
        store = cms.TitleStore()
        brief = self._brief(deferred=[
            {"provider": "py_x", "vod_id": "77", "provider_name": "电影先生"},
            {"provider": "py_y", "vod_id": "88", "provider_name": "另一个源"},
        ])

        async def fake_lines(request, provider, vod_id):
            if provider == "py_y":
                raise TimeoutError("slow")
            return {"bfzym3u8": [{"title": "第1集",
                                  "url": "https://p.invalid/1.m3u8",
                                  "direct": True, "headers": {}}]}

        with patch.object(appmod, "_source_lines", new=fake_lines), \
                patch.object(appmod.acl, "provider_allowed", return_value=True):
            out = asyncio.run(appmod._expand_deferred(
                self._request(store), dict(brief)))
        self.assertEqual(out["line_names"], ["线路A", "电影先生：bfzym3u8"])
        self.assertEqual([d["provider"] for d in out["deferred"]], ["py_y"])

    def test_expand_keeps_deferred_when_source_times_out(self):
        store = cms.TitleStore()

        async def boom(request, provider, vod_id):
            raise TimeoutError("slow")

        with patch.object(appmod, "_source_lines", new=boom), \
                patch.object(appmod.acl, "provider_allowed", return_value=True):
            out = asyncio.run(appmod._expand_deferred(
                self._request(store), self._brief()))
        self.assertEqual(out["line_names"], ["线路A"])
        self.assertEqual([d["provider"] for d in out["deferred"]], ["py_x"])


class KeepRicherTest(unittest.TestCase):
    """store 里已存在的卡遇到「线路没变多但多了 deferred」的新搜索结果。"""

    def test_new_deferred_is_kept(self):
        import fake
        store = cms.TitleStore()
        guid = "g" * 32
        store._register(guid, fake.brief_of(_ready("s_a", "本地", "线路A"), guid),
                        False)
        again = fake.brief_of(_ready("s_a", "本地", "线路A"), guid)
        again["deferred"] = [{"provider": "py_x", "vod_id": "77",
                              "provider_name": "电影先生"}]
        out = store._keep_richer(guid, again, True)
        # 线路名没变，但这一轮 Python 源搜到了：deferred 必须留下来，
        # 否则这张卡永远补不出「电影先生：…」那条线。
        self.assertEqual([d["provider"] for d in out["deferred"]], ["py_x"])

    def test_already_expanded_source_is_not_resurrected(self):
        import fake
        store = cms.TitleStore()
        guid = "g" * 32
        card = _ready("s_a", "本地", "线路A")
        card.lines["电影先生：bfzym3u8"] = [_ep("https://p.invalid/1.m3u8")]
        card.line_sources = {"线路A": "s_a", "电影先生：bfzym3u8": "py_x"}
        store._register(guid, fake.brief_of(card, guid), False)
        again = fake.brief_of(_ready("s_a", "本地", "线路A"), guid)
        again["deferred"] = [{"provider": "py_x", "vod_id": "77",
                              "provider_name": "电影先生"}]
        out = store._keep_richer(guid, again, True)
        # 这条来源的线路已经在卡上：不能再挂回 deferred，否则详情页会重复
        # 补一条「电影先生：bfzym3u8·2」。
        self.assertEqual(out["deferred"], [])


class PlayLineProviderTest(unittest.TestCase):
    def test_play_url_resolves_with_line_provider(self):
        """合并卡的第二条线路来自 Python 源：解析要用那条线路自己的源。"""
        calls = []

        async def fake_play(source, text, flag=""):
            calls.append((source.get("id"), text))
            return "https://cdn.invalid/real.m3u8"

        brief = {
            "guid": "g" * 32, "provider": "s_a", "provider_name": "本地",
            "vod_id": "1", "title": "同名剧",
            "lines": {"线路A": [{"title": "第1集",
                                 "url": "http://a.invalid/1.m3u8"}],
                      "电影先生：bfzym3u8": [{"title": "第1集",
                                              "url": "https://silidm.invalid/play/1-1-1.html"}]},
            "line_names": ["线路A", "电影先生：bfzym3u8"],
            "line_sources": {"线路A": "s_a", "电影先生：bfzym3u8": "py_x"},
            "episodes": 1, "is_tv": False,
        }
        store = cms.TitleStore()
        store.put_brief(brief)
        request = SimpleNamespace(app=SimpleNamespace(
            state=SimpleNamespace(store=store, src=None)))

        def find_source(pid):
            return {"id": pid, "kind": "py"} if pid == "py_x" else None

        with patch.object(appmod.pysrc, "find_source", side_effect=find_source), \
                patch.object(appmod.pysrc, "enabled",
                             side_effect=lambda s: bool(s)), \
                patch.object(appmod.pysrc, "play", new=fake_play):
            got = asyncio.run(appmod._drpy_play_url(
                request, store.get("g" * 32), 1, 0,
                "https://silidm.invalid/play/1-1-1.html"))

        self.assertEqual(got, "https://cdn.invalid/real.m3u8")
        self.assertEqual(calls, [("py_x", "https://silidm.invalid/play/1-1-1.html")])
        # 直链写回 brief，后续 preset/main 直接命中
        self.assertEqual(store.get("g" * 32)["lines"]["电影先生：bfzym3u8"][0]["url"],
                         "https://cdn.invalid/real.m3u8")


class DetailBudgetTest(unittest.TestCase):
    """详情页不能被源站补线路拖住：超时就先出页面，后台补完写回 store。"""

    def _request(self, store):
        return SimpleNamespace(app=SimpleNamespace(
            state=SimpleNamespace(store=store, src=None)))

    def _brief(self, **kw):
        brief = {"guid": "h" * 32, "provider": "py_x", "provider_name": "电影先生",
                 "vod_id": "9", "title": "慢慢来的剧", "lines": {},
                 "line_names": [], "line_sources": {}, "episodes": 0,
                 "is_tv": False, "deferred": []}
        brief.update(kw)
        return brief

    def test_slow_fill_does_not_hold_detail(self):
        store = cms.TitleStore()
        brief = self._brief()
        store.put_brief(brief)

        async def slow_fill(request, b):
            await asyncio.sleep(1.0)
            filled = dict(b)
            filled["lines"] = {"线路A": [{"title": "第1集",
                                          "url": "http://a.invalid/1.m3u8",
                                          "direct": True, "headers": {}}]}
            filled["line_names"] = ["线路A"]
            filled["line_sources"] = {"线路A": "py_x"}
            filled["episodes"] = 1
            store.put_brief(filled)          # 写完回 store，下次秒开
            return filled

        async def scenario():
            with patch.object(appmod, "_fill_primary", new=slow_fill):
                started = asyncio.get_running_loop().time()
                got = await appmod._online_brief(
                    self._request(store), dict(brief), budget=0.2)
                spent = asyncio.get_running_loop().time() - started
                await asyncio.sleep(1.1)     # 后台任务跑完
            return got, spent

        got, spent = asyncio.run(scenario())
        self.assertLess(spent, 0.9, "详情页必须立即返回，不能等满补线路")
        self.assertFalse(got.get("lines"))
        self.assertTrue(store.get("h" * 32)["lines"], "后台补完要写回 store")

    def test_lines_present_never_waits_for_deferred(self):
        store = cms.TitleStore()
        brief = self._brief(
            lines={"线路A": [{"title": "第1集", "url": "http://a.invalid/1.m3u8",
                              "direct": True, "headers": {}}]},
            line_names=["线路A"], line_sources={"线路A": "py_x"}, episodes=1,
            deferred=[{"provider": "py_y", "vod_id": "88",
                       "provider_name": "另一个源"}])

        async def slow_lines(request, provider, vod_id):
            await asyncio.sleep(0.5)
            return {"m3u8": [{"title": "第1集", "url": "https://p.invalid/1.m3u8",
                              "direct": True, "headers": {}}]}

        async def scenario():
            with patch.object(appmod, "_source_lines", new=slow_lines), \
                    patch.object(appmod.acl, "provider_allowed", return_value=True):
                started = asyncio.get_running_loop().time()
                got = await appmod._online_brief(
                    self._request(store), dict(brief), budget=0.2)
                spent = asyncio.get_running_loop().time() - started
                await asyncio.sleep(0.7)
            return got, spent

        got, spent = asyncio.run(scenario())
        self.assertLess(spent, 0.3, "已有线路时 deferred 必须走后台")
        self.assertEqual(got["line_names"], ["线路A"])
        self.assertIn("另一个源：m3u8", store.get("h" * 32)["line_names"])

    def test_await_budget_keeps_coro_running(self):
        done = {"v": False}

        async def work():
            await asyncio.sleep(0.2)
            done["v"] = True
            return "ok"

        async def scenario():
            got = await appmod._await_budget(work(), 0.01, "test")
            self.assertIsNone(got)
            await asyncio.sleep(0.3)
            return done["v"]

        self.assertTrue(asyncio.run(scenario()), "超时只能放弃等待，不能取消任务")


if __name__ == "__main__":
    unittest.main()
