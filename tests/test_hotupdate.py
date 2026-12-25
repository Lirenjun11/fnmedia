import _bootstrap  # noqa: F401
import io
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

import app as appmod
import config
import hotupdate
import upcheck


def make_fpk(version="0.0.2.36", extra_members=None):
    """构造一个最小 FPK：外层 tar.gz 里的 app.tgz，内含 repo/。"""
    inner_buf = io.BytesIO()
    with tarfile.open(fileobj=inner_buf, mode="w:gz") as inner:
        def add(name, data):
            info = tarfile.TarInfo(name)
            raw = data.encode("utf-8")
            info.size = len(raw)
            inner.addfile(info, io.BytesIO(raw))
        add("repo/VERSION", version)
        add("repo/proxy/app.py", "print('new')\n")
        add("repo/deploy/install.sh", "#!/usr/bin/env bash\n")
        for name, data in (extra_members or {}).items():
            add(name, data)
    inner_bytes = inner_buf.getvalue()
    outer_buf = io.BytesIO()
    with tarfile.open(fileobj=outer_buf, mode="w:gz") as outer:
        info = tarfile.TarInfo("app.tgz")
        info.size = len(inner_bytes)
        outer.addfile(info, io.BytesIO(inner_bytes))
    return outer_buf.getvalue()


class HotUpdateTest(unittest.TestCase):
    def setUp(self):
        upcheck._cache.clear()
        hotupdate._STATE.update(status="idle", progress="", version="",
                                previous="", updated_version="",
                                last_error="", finished_at=0.0)

    def test_pick_package_and_sha(self):
        assets = [
            {"name": "fnmedia-ext-0.0.2.36-slim.fpk", "url": "https://github.com/x/y/releases/download/v0.0.2.36/slim.fpk", "size": 1},
            {"name": "fnmedia-ext-0.0.2.36.fpk", "url": "https://github.com/x/y/releases/download/v0.0.2.36/a.fpk", "size": 123},
            {"name": "fnmedia-ext-0.0.2.36.fpk.sha256", "url": "https://github.com/x/y/releases/download/v0.0.2.36/a.sha256", "size": 66},
        ]
        pkg = upcheck._pkg_asset(assets, "0.0.2.36")
        self.assertEqual(pkg["name"], "fnmedia-ext-0.0.2.36.fpk")
        self.assertEqual(pkg["sum_name"], "fnmedia-ext-0.0.2.36.fpk.sha256")
        self.assertEqual(hotupdate.find_package({"latest": "0.0.2.36", "assets": assets})["name"],
                         "fnmedia-ext-0.0.2.36.fpk")

    def test_extract_fpk(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / "a.fpk"
            pkg.write_bytes(make_fpk("0.0.2.36"))
            repo = hotupdate.extract_fpk(pkg, Path(tmp) / "out")
            self.assertEqual((repo / "VERSION").read_text().strip(), "0.0.2.36")
            self.assertTrue((repo / "proxy" / "app.py").is_file())
            self.assertTrue((repo / "deploy" / "install.sh").is_file())

    def test_extract_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / "bad.fpk"
            pkg.write_bytes(make_fpk(extra_members={"repo/../evil.txt": "x"}))
            with self.assertRaises(hotupdate.HotUpdateError):
                hotupdate.extract_fpk(pkg, Path(tmp) / "out")

    def test_apply_script_quotes_and_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            repo = work / "repo"
            repo.mkdir()
            script = hotupdate._write_apply_script(work, repo, "0.0.2.36")
            body = script.read_text(encoding="utf-8")
            self.assertIn("systemctl stop fnmedia-ext.service", body)
            self.assertIn("deploy/install.sh", body)
            self.assertIn("rsync", body)
            with self.assertRaises(hotupdate.HotUpdateError):
                hotupdate._write_apply_script(work, repo, "1.0;rm -rf /")

    def test_start_update_requires_package(self):
        async def run():
            with self.assertRaises(hotupdate.HotUpdateError):
                await hotupdate.start_update({"latest": "0.0.2.36", "assets": []})
        import asyncio
        asyncio.run(run())

    def test_status_does_not_fail_live_download(self):
        """下载任务仍在跑时轮询 status 不能误判为「重启中断」。"""
        class FakeTask:
            def __init__(self, finished):
                self._finished = finished
            def done(self):
                return self._finished

        hotupdate._STATE.update(status="downloading",
                                progress="正在下载安装包 20%…")
        with patch.object(hotupdate, "_TASK", FakeTask(False)):
            st = hotupdate.status()
        self.assertEqual(st["status"], "downloading")
        self.assertEqual(st["progress"], "正在下载安装包 20%…")

        # 任务已消失（重启 / 异常取消）才判定中断。
        with patch.object(hotupdate, "_TASK", None):
            st = hotupdate.status()
        self.assertEqual(st["status"], "error")

    def test_fetch_sha_retries_transient_error(self):
        """下载校验文件遇到连接被断开（RemoteProtocolError）时应重试成功。"""
        token = "a" * 64
        calls = {"n": 0}

        class FakeResp:
            text = f"{token}  fnmedia-ext-0.0.2.41.fpk\n"
            def raise_for_status(self):
                pass

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def get(self, *args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise hotupdate.httpx.RemoteProtocolError("Server disconnected")
                return FakeResp()

        import asyncio
        async def run():
            with patch.object(hotupdate.httpx, "AsyncClient", FakeClient), \
                 patch.object(hotupdate.asyncio, "sleep", AsyncMock()):
                return await hotupdate._fetch_sha(
                    None, "https://github.com/x/y/a.sha256")

        self.assertEqual(asyncio.run(run()), token)
        self.assertEqual(calls["n"], 2)


class UpdateEndpointTest(unittest.TestCase):
    def setUp(self):
        upcheck._cache.clear()

    def test_apply_requires_confirm_and_package(self):
        token = config.token()
        headers = {"x-admin-token": token}
        fake = {"current": "0.0.2.35", "latest": "0.0.2.36", "has_update": True,
                "html_url": "", "notes": "", "assets": [],
                "pkg": {"name": "fnmedia-ext-0.0.2.36.fpk",
                        "url": "https://github.com/Lirenjun11/fnmedia/releases/download/v0.0.2.36/fnmedia-ext-0.0.2.36.fpk",
                        "size": 1, "sum_url": "https://github.com/x/y/a.sha256"},
                "published_at": "", "error": "", "cached": False}
        with TestClient(appmod.app) as client:
            resp = client.post("/v/api/ext/update/apply", headers=headers, json={})
            self.assertEqual(resp.status_code, 403)
            with patch("upcheck.check", AsyncMock(return_value=fake)), \
                 patch("hotupdate.start_update",
                       AsyncMock(return_value={"started": True, **hotupdate._snapshot()})):
                resp = client.post("/v/api/ext/update/apply", headers=headers,
                                   json={"confirm": True})
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.json()["data"]["started"])
            resp = client.get("/v/api/ext/update/status")
            self.assertEqual(resp.status_code, 200)
            self.assertIn("status", resp.json()["data"])


if __name__ == "__main__":
    unittest.main()
