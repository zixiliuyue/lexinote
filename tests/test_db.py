"""VocabStore SQLite 持久化层单元测试。"""

import json
from pathlib import Path
import tempfile
import unittest

from backend.db import DuplicateWordError, VocabStore, normalize_word


class VocabStoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test_vocab.db"
        self.store = VocabStore(self.db_path)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_normalize_and_deduplication(self) -> None:
        self.assertEqual(normalize_word("  Take   It  Easy "), "take it easy")

        created_item, created = self.store.create_word(
            {
                "word": "Ephemeral",
                "translation": "adj. 短暂的",
                "tags": "阅读, 高频, 阅读",
            }
        )
        self.assertTrue(created)
        self.assertEqual(created_item["word"], "Ephemeral")
        self.assertEqual(created_item["tags"], ["阅读", "高频"])

        # 同词不同大小写与空白必须触发 DuplicateWordError
        with self.assertRaises(DuplicateWordError) as ctx:
            self.store.create_word({"word": "  ephemeral  ", "translation": "重复"})
        self.assertEqual(ctx.exception.existing["id"], created_item["id"])

        # 指定 upsert=True 时应覆盖更新而不报错
        updated_item, created2 = self.store.create_word(
            {"word": "ephemeral", "translation": "adj. 转瞬即逝的", "note": "GRE"},
            upsert=True,
        )
        self.assertFalse(created2)
        self.assertEqual(updated_item["id"], created_item["id"])
        self.assertEqual(updated_item["translation"], "adj. 转瞬即逝的")
        self.assertEqual(updated_item["note"], "GRE")

    def test_search_filter_and_exact_tag_match(self) -> None:
        w1, _ = self.store.create_word(
            {"word": "alpha", "translation": "第一", "tags": ["work"], "mastered": True}
        )
        w2, _ = self.store.create_word(
            {"word": "beta", "translation": "第二", "tags": ["homework"], "mastered": False}
        )

        # 标签精确筛选：选 work 时不应误命中 homework
        work_res = self.store.list_words(tag="work")
        self.assertEqual([item["id"] for item in work_res["items"]], [w1["id"]])
        self.assertEqual(work_res["stats"], {"total": 2, "learning": 1, "mastered": 1})

        # 状态筛选与字母排序
        learning_res = self.store.list_words(status="learning")
        self.assertEqual([item["id"] for item in learning_res["items"]], [w2["id"]])

        alpha_res = self.store.list_words(sort="alpha")
        self.assertEqual([item["word"] for item in alpha_res["items"]], ["alpha", "beta"])

        # 关键词搜索覆盖中文释义
        search_res = self.store.list_words(q="第二")
        self.assertEqual([item["id"] for item in search_res["items"]], [w2["id"]])

    def test_review_and_update_conflict(self) -> None:
        w1, _ = self.store.create_word({"word": "resilient", "translation": "有弹性的"})
        self.store.create_word({"word": "robust", "translation": "强健的"})

        # 复习答对并标为已掌握
        r1 = self.store.record_review(w1["id"], remembered=True, mark_mastered=True)
        self.assertIsNotNone(r1)
        self.assertTrue(r1["mastered"])
        self.assertEqual(r1["review_count"], 1)
        self.assertEqual(r1["correct_count"], 1)

        # 复习答错时自动撤回已掌握状态
        r2 = self.store.record_review(w1["id"], remembered=False)
        self.assertFalse(r2["mastered"])
        self.assertEqual(r2["review_count"], 2)
        self.assertEqual(r2["correct_count"], 1)

        # 修改单词文本与其他词冲突时报错
        with self.assertRaises(DuplicateWordError):
            self.store.update_word(w1["id"], {"word": "ROBUST"})

        self.assertTrue(self.store.delete_word(w1["id"]))
        self.assertFalse(self.store.delete_word(w1["id"]))

    def test_import_and_export(self) -> None:
        summary = self.store.import_words(
            [
                {"word": "serendipity", "translation": "意外发现珍奇事物的运气"},
                {"word": "SERENDIPITY", "translation": "重复项"},
                {"word": ""},
            ],
            overwrite=False,
        )
        self.assertEqual(summary["created"], 1)
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(len(summary["errors"]), 1)

        ctype_json, json_text = self.store.export_words("json")
        self.assertIn("application/json", ctype_json)
        parsed = json.loads(json_text)
        self.assertEqual(parsed["count"], 1)
        self.assertEqual(parsed["items"][0]["word"], "serendipity")

        ctype_csv, csv_text = self.store.export_words("csv")
        self.assertIn("text/csv", ctype_csv)
        self.assertIn("serendipity", csv_text)


if __name__ == "__main__":
    unittest.main()
