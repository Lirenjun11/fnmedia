import _bootstrap
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import supervise


class PlanTest(unittest.TestCase):
    """启动前对两条 socket 的处置决策。"""

    def _plan(self, **kw):
        base = dict(has_main=True, main_ours=False, main_alive=True,
                    has_upstream=False, upstream_ours=False)
        base.update(kw)
        return supervise._plan_prepare(**base)

    def test_official_on_main_nothing_to_do(self):
        self.assertEqual(self._plan(), "keep")
        self.assertEqual(self._plan(has_upstream=True, upstream_ours=True),
                         "drop_upstream")

    def test_main_missing_restores_official(self):
        self.assertEqual(self._plan(has_main=False, main_alive=False,
                                    has_upstream=True), "restore")

    def test_main_missing_and_upstream_is_us(self):
        # 实测踩过的黑洞：官方被挪走、我们没接上，UPSTREAM 是我们的死 socket。
        self.assertEqual(self._plan(has_main=False, main_alive=False,
                                    has_upstream=True, upstream_ours=True),
                         "drop_main_missing")

    def test_our_main_gets_dropped_before_restore(self):
        self.assertEqual(self._plan(main_ours=True, has_upstream=True),
                         "drop_main_restore")
        self.assertEqual(self._plan(main_ours=True), "drop_main_missing")

    def test_dead_main_is_stale(self):
        self.assertEqual(self._plan(main_alive=False, has_upstream=True),
                         "drop_main_restore")
        self.assertEqual(self._plan(main_alive=False), "drop_main_missing")

    def test_nothing_there(self):
        self.assertEqual(self._plan(has_main=False, main_alive=False), "missing")


class RestoreTest(unittest.TestCase):
    """还原顺序：优先让官方回到 MAIN，绝不留没人监听的 MAIN。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.main = root / "trim_media.sock"
        self.up = root / "trim_media_upstream.sock"
        self.marker = root / "main.inode"
        self._patches = [
            patch.object(supervise, "MAIN_SOCK", self.main),
            patch.object(supervise, "UPSTREAM_SOCK", self.up),
            patch.object(supervise, "MARKER", self.marker),
            patch.object(supervise, "RUN_DIR", root),
            patch.object(supervise, "_staging_inode", None),
        ]
        for item in self._patches:
            item.start()

    def tearDown(self):
        for item in reversed(self._patches):
            item.stop()
        self._tmp.cleanup()

    def test_swaps_official_back(self):
        self.up.write_text("official", encoding="utf-8")
        self.main.write_text("ours", encoding="utf-8")
        self.marker.write_text(str(self.main.stat().st_ino), encoding="ascii")
        self.assertTrue(supervise._restore_official())
        self.assertEqual(self.main.read_text(encoding="utf-8"), "official")
        self.assertFalse(self.up.exists())
        self.assertFalse(self.marker.exists())

    def test_drops_our_stale_upstream(self):
        self.up.write_text("ours", encoding="utf-8")
        self.marker.write_text(str(self.up.stat().st_ino), encoding="ascii")
        self.assertFalse(supervise._restore_official())
        self.assertFalse(self.up.exists())
        self.assertFalse(self.main.exists())

    def test_keeps_official_main_and_drops_our_upstream(self):
        self.main.write_text("official", encoding="utf-8")
        self.up.write_text("ours", encoding="utf-8")
        self.marker.write_text(str(self.up.stat().st_ino), encoding="ascii")
        self.assertTrue(supervise._restore_official())
        self.assertEqual(self.main.read_text(encoding="utf-8"), "official")
        self.assertFalse(self.up.exists())


if __name__ == "__main__":
    unittest.main()
