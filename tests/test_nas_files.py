import _bootstrap
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import admin_api
import config


class NasFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "sub").mkdir()
        (self.root / "a.js").write_text("var rule = {};", encoding="utf-8")
        (self.root / "b.py").write_text("class Spider: pass", encoding="utf-8")
        (self.root / "note.md").write_text("x", encoding="utf-8")
        (self.root / "big.js").write_bytes(b"x" * 400_001)
        self.outside = tempfile.TemporaryDirectory()
        self.outside_file = Path(self.outside.name) / "x.js"
        self.outside_file.write_text("secret", encoding="utf-8")
        self.env = patch.dict(os.environ, {"FNOS_FS_ROOTS": str(self.root)})
        self.env.start()
        app = FastAPI()
        app.include_router(admin_api.router)
        self.client = TestClient(app)
        self.headers = {"x-admin-token": config.token()}

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()
        self.outside.cleanup()

    def test_requires_admin(self):
        resp = self.client.get("/v/api/ext/nas/list")
        self.assertEqual(resp.status_code, 401)

    def test_list_roots_and_filter(self):
        data = self.client.get(
            "/v/api/ext/nas/list", headers=self.headers
        ).json()["data"]
        self.assertEqual(data["path"], "")
        self.assertEqual([e["path"] for e in data["entries"]], [str(self.root)])

        data = self.client.get(
            "/v/api/ext/nas/list",
            params={"path": str(self.root), "kind": "js"},
            headers=self.headers,
        ).json()["data"]
        names = [e["name"] for e in data["entries"]]
        self.assertIn("sub", names)
        self.assertIn("a.js", names)
        self.assertNotIn("b.py", names)
        self.assertNotIn("note.md", names)

    def test_read_text_and_limits(self):
        resp = self.client.get(
            "/v/api/ext/nas/read",
            params={"path": str(self.root / "a.js")},
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["data"]["text"], "var rule = {};")

        resp = self.client.get(
            "/v/api/ext/nas/read",
            params={"path": str(self.root / "note.md")},
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 400)
        resp = self.client.get(
            "/v/api/ext/nas/read",
            params={"path": str(self.root / "big.js")},
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 400)

    def test_rejects_path_outside_roots(self):
        resp = self.client.get(
            "/v/api/ext/nas/read",
            params={"path": str(self.outside_file)},
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 403)


if __name__ == "__main__":
    unittest.main()
