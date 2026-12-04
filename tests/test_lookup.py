"""LookupService 在线查词聚合与降级逻辑单元测试。"""

import unittest
import urllib.error

from backend.lookup import LookupService


class LookupServiceTestCase(unittest.TestCase):
    def test_single_english_word_merges_sources(self) -> None:
        def fake_fetch(url: str, _timeout: float):
            if "dict.youdao.com" in url:
                return {
                    "data": {
                        "entries": [
                            {"entry": "ephemeral", "explain": "adj. 短暂的；瞬息的"}
                        ]
                    }
                }
            if "api.dictionaryapi.dev" in url:
                return [
                    {
                        "word": "ephemeral",
                        "phonetic": "/əˈfɛməɹəl/",
                        "phonetics": [
                            {"audio": "https://cdn.example/ephemeral-us.mp3"},
                            {"audio": "https://cdn.example/ephemeral-uk.mp3"},
                        ],
                        "meanings": [
                            {
                                "partOfSpeech": "adjective",
                                "definitions": [
                                    {
                                        "definition": "Lasting for a short time.",
                                        "example": "Fame in the internet age is ephemeral.",
                                    }
                                ],
                            }
                        ],
                    }
                ]
            raise AssertionError(f"未预期的请求: {url}")

        svc = LookupService(fetch_json=fake_fetch)
        res = svc.lookup("  ephemeral ")
        self.assertEqual(res["word"], "ephemeral")
        self.assertEqual(res["translation"], "adj. 短暂的；瞬息的")
        self.assertEqual(res["phonetic"], "/əˈfɛməɹəl/")
        self.assertEqual(res["audio_us"], "https://cdn.example/ephemeral-us.mp3")
        self.assertEqual(res["audio_uk"], "https://cdn.example/ephemeral-uk.mp3")
        self.assertEqual(res["example"], "Fame in the internet age is ephemeral.")
        self.assertEqual(res["warnings"], [])

    def test_phrase_falls_back_to_mymemory_when_youdao_empty(self) -> None:
        seen_urls: list[str] = []

        def fake_fetch(url: str, _timeout: float):
            seen_urls.append(url)
            if "dict.youdao.com" in url:
                return {"data": {"entries": []}}
            if "api.mymemory.translated.net" in url:
                return {"responseData": {"translatedText": "别紧张"}}
            raise AssertionError(f"未预期的请求: {url}")

        svc = LookupService(fetch_json=fake_fetch)
        res = svc.lookup("take it easy")
        self.assertEqual(res["translation"], "别紧张")
        # 短语不应触发单词级 dictionaryapi.dev 请求
        self.assertFalse(any("dictionaryapi.dev" in u for u in seen_urls))

    def test_network_error_degrades_gracefully(self) -> None:
        def failing_fetch(_url: str, _timeout: float):
            raise urllib.error.URLError("offline")

        svc = LookupService(fetch_json=failing_fetch)
        res = svc.lookup("resilient")
        self.assertEqual(res["word"], "resilient")
        self.assertEqual(res["translation"], "")
        self.assertGreaterEqual(len(res["warnings"]), 1)

    def test_empty_query_raises_value_error(self) -> None:
        svc = LookupService(fetch_json=lambda _u, _t: {})
        with self.assertRaises(ValueError):
            svc.lookup("   ")


if __name__ == "__main__":
    unittest.main()
