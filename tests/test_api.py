"""HTTP REST API 与静态资源服务集成测试。"""

import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from backend.config import load_config
from backend.db import VocabStore
from backend.lookup import LookupService
from backend.server import VocabAppContext, create_server


PROJECT_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


class VocabApiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store = VocabStore(Path(self.tmpdir.name) / "api_test.db")

        def fake_fetch(url: str, _timeout: float):
            if "dict.youdao.com" in url:
                return {
                    "data": {"entries": [{"entry": "lucid", "explain": "adj. 清晰的"}]}
                }
            if "api.dictionaryapi.dev" in url:
                return [
                    {
                        "word": "lucid",
                        "phonetic": "/ˈluːsɪd/",
                        "phonetics": [],
                        "meanings": [],
                    }
                ]
            return {}

        ctx = VocabAppContext(
            store=self.store,
            lookup_service=LookupService(fetch_json=fake_fetch),
            static_dir=PROJECT_STATIC_DIR,
            tts_fetcher=lambda text, accent, _t: f"MP3:{accent}:{text}".encode("utf-8"),
        )
        self.server = create_server("127.0.0.1", 0, ctx)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmpdir.cleanup()

    def _request(
        self,
        path: str,
        method: str = "GET",
        body: dict | list | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        url = f"http://127.0.0.1:{self.port}{path}"
        data = None
        headers = dict(extra_headers or {})
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def test_head_requests(self) -> None:
        status_root, headers_root, body_root = self._request("/", method="HEAD")
        self.assertEqual(status_root, 200)
        self.assertEqual(body_root, b"")
        self.assertGreater(int(headers_root.get("Content-Length", "0")), 0)

        status_health, _, body_health = self._request("/api/health", method="HEAD")
        self.assertEqual(status_health, 200)
        self.assertEqual(body_health, b"")

    def test_static_and_path_traversal_guard(self) -> None:
        status, _, body = self._request("/")
        self.assertEqual(status, 200)
        self.assertIn("个人单词本", body.decode("utf-8"))

        status_trav, _, _ = self._request("/static/../config.json")
        self.assertEqual(status_trav, 404)

    def test_lookup_tts_and_crud_lifecycle(self) -> None:
        # 1. 在线查词
        status, _, raw = self._request("/api/lookup?q=lucid")
        self.assertEqual(status, 200)
        lookup_data = json.loads(raw)["data"]
        self.assertEqual(lookup_data["translation"], "adj. 清晰的")
        self.assertIsNone(lookup_data["existing"])

        # 2. TTS 音频流接口
        tts_status, tts_headers, tts_body = self._request("/api/tts?text=lucid&accent=uk")
        self.assertEqual(tts_status, 200)
        self.assertEqual(tts_headers.get("Content-Type"), "audio/mpeg")
        self.assertEqual(tts_body, b"MP3:uk:lucid")

        tts_bad, _, _ = self._request("/api/tts?text=")
        self.assertEqual(tts_bad, 400)

        # 3. 新增词条与重复拦截
        create_status, _, create_raw = self._request(
            "/api/words",
            method="POST",
            body={
                "word": "lucid",
                "phonetic": "/ˈluːsɪd/",
                "translation": "adj. 清晰的",
                "tags": ["阅读"],
            },
        )
        self.assertEqual(create_status, 201)
        word_id = json.loads(create_raw)["data"]["word"]["id"]

        dup_status, _, _ = self._request(
            "/api/words",
            method="POST",
            body={"word": "LUCID", "translation": "重复"},
        )
        self.assertEqual(dup_status, 409)

        # 4. 再次查词应标明已存在
        status2, _, raw2 = self._request("/api/lookup?q=lucid")
        self.assertEqual(status2, 200)
        self.assertEqual(json.loads(raw2)["data"]["existing"]["id"], word_id)

        # 5. 更新与复习
        put_status, _, put_raw = self._request(
            f"/api/words/{word_id}",
            method="PUT",
            body={"note": "例句很常见"},
        )
        self.assertEqual(put_status, 200)
        self.assertEqual(json.loads(put_raw)["data"]["note"], "例句很常见")

        rev_status, _, rev_raw = self._request(
            f"/api/words/{word_id}/review",
            method="POST",
            body={"remembered": True, "mark_mastered": True},
        )
        self.assertEqual(rev_status, 200)
        self.assertTrue(json.loads(rev_raw)["data"]["mastered"])

        # 6. 导出 CSV 与导入
        exp_status, exp_headers, exp_body = self._request("/api/export?format=csv")
        self.assertEqual(exp_status, 200)
        self.assertIn("attachment", exp_headers.get("Content-Disposition", ""))
        self.assertIn("lucid", exp_body.decode("utf-8"))

        imp_status, _, imp_raw = self._request(
            "/api/import",
            method="POST",
            body={"items": [{"word": "candid", "translation": "坦率的"}]},
        )
        self.assertEqual(imp_status, 200)
        self.assertEqual(json.loads(imp_raw)["data"]["created"], 1)

        # 7. 删除
        del_status, _, _ = self._request(f"/api/words/{word_id}", method="DELETE")
        self.assertEqual(del_status, 200)
        get_deleted, _, _ = self._request(f"/api/words/{word_id}")
        self.assertEqual(get_deleted, 404)


class VocabAuthApiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store = VocabStore(Path(self.tmpdir.name) / "auth_test.db")
        ctx = VocabAppContext(
            store=self.store,
            lookup_service=LookupService(fetch_json=lambda _u, _t: {}),
            static_dir=PROJECT_STATIC_DIR,
            tts_fetcher=lambda _t, _a, _to: b"MP3",
            access_token="secret-pass-123",
        )
        self.server = create_server("127.0.0.1", 0, ctx)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmpdir.cleanup()

    def _request(
        self,
        path: str,
        method: str = "GET",
        body: dict | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        url = f"http://127.0.0.1:{self.port}{path}"
        data = None
        headers = dict(extra_headers or {})
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def test_access_token_protection_and_config_loading(self) -> None:
        cfg_file = Path(self.tmpdir.name) / "custom_config.json"
        cfg_file.write_text(
            json.dumps({"port": 9000, "access_token": " my-pass "}),
            encoding="utf-8",
        )
        cfg = load_config(cfg_file)
        self.assertEqual(cfg.port, 9000)
        self.assertEqual(cfg.access_token, "my-pass")

        # 未鉴权时健康检查不暴露 db_path，业务接口返回 401
        h_status, _, h_raw = self._request("/api/health")
        self.assertEqual(h_status, 200)
        h_data = json.loads(h_raw)["data"]
        self.assertTrue(h_data["auth_required"])
        self.assertNotIn("db_path", h_data)

        s_status, _, s_raw = self._request("/api/auth/status")
        self.assertEqual(s_status, 200)
        self.assertFalse(json.loads(s_raw)["data"]["authenticated"])

        w_status, _, _ = self._request("/api/words")
        self.assertEqual(w_status, 401)

        p_status, _, _ = self._request(
            "/api/words", method="POST", body={"word": "test", "translation": "测试"}
        )
        self.assertEqual(p_status, 401)

        # 错误口令登录返回 401
        bad_login, _, _ = self._request(
            "/api/auth/login", method="POST", body={"token": "wrong"}
        )
        self.assertEqual(bad_login, 401)

        # 正确口令登录签发 HttpOnly 会话 Cookie
        ok_login, ok_headers, _ = self._request(
            "/api/auth/login", method="POST", body={"token": "secret-pass-123"}
        )
        self.assertEqual(ok_login, 200)
        set_cookie = ok_headers.get("Set-Cookie", "")
        self.assertIn("lexinote_session=", set_cookie)
        cookie_pair = set_cookie.split(";", 1)[0]

        # 携带 Cookie 访问业务接口与健康检查均放行
        authed_w, _, _ = self._request(
            "/api/words", extra_headers={"Cookie": cookie_pair}
        )
        self.assertEqual(authed_w, 200)

        authed_h, _, authed_h_raw = self._request(
            "/api/health", extra_headers={"Cookie": cookie_pair}
        )
        self.assertEqual(authed_h, 200)
        self.assertIn("db_path", json.loads(authed_h_raw)["data"])

        # Bearer Header 同样有效
        bearer_w, _, _ = self._request(
            "/api/words",
            extra_headers={"Authorization": "Bearer secret-pass-123"},
        )
        self.assertEqual(bearer_w, 200)

        # 退出登录清除 Cookie
        out_status, out_headers, _ = self._request("/api/auth/logout", method="POST")
        self.assertEqual(out_status, 200)
        self.assertIn("Max-Age=0", out_headers.get("Set-Cookie", ""))


if __name__ == "__main__":
    unittest.main()
