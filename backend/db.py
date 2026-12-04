"""SQLite 单词本持久化层。

设计要点：
1. 开启 WAL 日志模式和外键约束，兼顾多设备并发读写性能与数据一致性。
2. 每次数据库操作获取独立短连接并加锁写控制，避免多线程复用同一 SQLite 连接触发线程异常。
3. 使用 word_normalized（去首尾空白并转小写）做唯一键，防止大小写或多余空格造成重复词条。
"""

import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any


class DuplicateWordError(ValueError):
    """当插入已存在的单词且未指定覆盖时抛出，供接口层映射为 409 冲突。"""

    def __init__(self, existing: dict[str, Any]):
        super().__init__(f"单词已存在: {existing.get('word', '')}")
        self.existing = existing


def utc_now_iso() -> str:
    """返回统一格式的 UTC ISO-8601 时间戳，便于跨设备排序和比对。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_word(word: str) -> str:
    """规范化单词/短语用于去重：合并连续空白并转小写。"""
    return " ".join(word.strip().split()).lower()


def _clean_tags(raw_tags: Any) -> list[str]:
    """清洗标签列表：支持数组或逗号分隔字符串，去重并保留原始顺序。"""
    if raw_tags is None:
        return []
    if isinstance(raw_tags, str):
        candidates = [item.strip() for item in raw_tags.replace("，", ",").split(",")]
    elif isinstance(raw_tags, list):
        candidates = [str(item).strip() for item in raw_tags]
    else:
        return []

    seen: set[str] = set()
    cleaned: list[str] = []
    for item in candidates:
        if not item or item in seen:
            continue
        seen.add(item)
        cleaned.append(item)
    return cleaned


def _clean_pos_details(raw_details: Any) -> list[dict[str, Any]]:
    """规范化词性释义结构，确保存入数据库的 JSON 结构稳定。"""
    if not isinstance(raw_details, list):
        return []
    result: list[dict[str, Any]] = []
    for entry in raw_details:
        if not isinstance(entry, dict):
            continue
        pos = str(entry.get("pos", "")).strip()
        defs = [str(d).strip() for d in entry.get("definitions", []) if str(d).strip()]
        examples = [str(ex).strip() for ex in entry.get("examples", []) if str(ex).strip()]
        if pos or defs or examples:
            result.append({"pos": pos, "definitions": defs, "examples": examples})
    return result


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """将数据库行转换为前端友好的字典结构，并反序列化 JSON 字段。"""
    try:
        tags = json.loads(row["tags"] or "[]")
    except json.JSONDecodeError:
        tags = []
    try:
        pos_details = json.loads(row["pos_details"] or "[]")
    except json.JSONDecodeError:
        pos_details = []

    return {
        "id": row["id"],
        "word": row["word"],
        "word_normalized": row["word_normalized"],
        "phonetic": row["phonetic"],
        "audio_us": row["audio_us"],
        "audio_uk": row["audio_uk"],
        "translation": row["translation"],
        "pos_details": pos_details,
        "example": row["example"],
        "note": row["note"],
        "tags": tags,
        "mastered": bool(row["mastered"]),
        "review_count": row["review_count"],
        "correct_count": row["correct_count"],
        "last_reviewed_at": row["last_reviewed_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


class VocabStore:
    """个人单词本 SQLite 存储管理器。"""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # 写锁用于串行化变更和导入事务，避免 SQLite 并发写产生 database is locked。
        self._write_lock = threading.Lock()
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def init_schema(self) -> None:
        """初始化表结构与索引（幂等）。"""
        with self._write_lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS words (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    word TEXT NOT NULL,
                    word_normalized TEXT NOT NULL UNIQUE,
                    phonetic TEXT NOT NULL DEFAULT '',
                    audio_us TEXT NOT NULL DEFAULT '',
                    audio_uk TEXT NOT NULL DEFAULT '',
                    translation TEXT NOT NULL DEFAULT '',
                    pos_details TEXT NOT NULL DEFAULT '[]',
                    example TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    tags TEXT NOT NULL DEFAULT '[]',
                    mastered INTEGER NOT NULL DEFAULT 0,
                    review_count INTEGER NOT NULL DEFAULT 0,
                    correct_count INTEGER NOT NULL DEFAULT 0,
                    last_reviewed_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_words_mastered ON words(mastered);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_words_updated_at ON words(updated_at DESC);"
            )

    def get_word(self, word_id: int) -> dict[str, Any] | None:
        """按主键查询单个单词。"""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM words WHERE id = ?", (word_id,)).fetchone()
            return _row_to_dict(row) if row else None

    def find_by_word(self, word: str) -> dict[str, Any] | None:
        """按规范化单词精确查找，用于录入前去重提示。"""
        norm = normalize_word(word)
        if not norm:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM words WHERE word_normalized = ?", (norm,)
            ).fetchone()
            return _row_to_dict(row) if row else None

    def list_words(
        self,
        q: str = "",
        status: str = "all",
        tag: str = "",
        sort: str = "recent",
    ) -> dict[str, Any]:
        """查询单词列表，并返回全局统计计数与全部可用标签。"""
        with self._connect() as conn:
            # 先统计全库总览计数，确保筛选列表时不丢失顶部整体进度。
            stat_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN mastered = 0 THEN 1 ELSE 0 END) AS learning,
                    SUM(CASE WHEN mastered = 1 THEN 1 ELSE 0 END) AS mastered
                FROM words
                """
            ).fetchone()
            stats = {
                "total": int(stat_row["total"] or 0),
                "learning": int(stat_row["learning"] or 0),
                "mastered": int(stat_row["mastered"] or 0),
            }

            # 收集全库标签供筛选下拉框使用。
            tag_rows = conn.execute("SELECT tags FROM words").fetchall()
            all_tags_set: set[str] = set()
            for tr in tag_rows:
                try:
                    for item in json.loads(tr["tags"] or "[]"):
                        if item:
                            all_tags_set.add(item)
                except json.JSONDecodeError:
                    continue

            conditions: list[str] = []
            params: list[Any] = []

            clean_q = q.strip().lower()
            if clean_q:
                like_val = f"%{clean_q}%"
                conditions.append(
                    "(LOWER(word) LIKE ? OR LOWER(translation) LIKE ? OR LOWER(note) LIKE ? OR LOWER(example) LIKE ?)"
                )
                params.extend([like_val, like_val, like_val, like_val])

            if status == "learning":
                conditions.append("mastered = 0")
            elif status == "mastered":
                conditions.append("mastered = 1")

            where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""
            order_sql = (
                "ORDER BY word_normalized ASC, id DESC"
                if sort == "alpha"
                else "ORDER BY updated_at DESC, id DESC"
            )
            rows = conn.execute(
                f"SELECT * FROM words {where_sql} {order_sql}", params
            ).fetchall()

            items = [_row_to_dict(r) for r in rows]
            clean_tag = tag.strip()
            if clean_tag:
                # 在应用层精确匹配标签，避免 LIKE '"work"' 受子串或转义影响。
                items = [item for item in items if clean_tag in item["tags"]]

            return {
                "items": items,
                "stats": stats,
                "all_tags": sorted(all_tags_set),
            }

    def create_word(
        self, payload: dict[str, Any], upsert: bool = False
    ) -> tuple[dict[str, Any], bool]:
        """新增单词；若已存在且 upsert=False 抛出 DuplicateWordError。"""
        raw_word = " ".join(str(payload.get("word", "")).strip().split())
        if not raw_word:
            raise ValueError("单词不能为空")

        norm = normalize_word(raw_word)
        now = utc_now_iso()
        tags = _clean_tags(payload.get("tags"))
        pos_details = _clean_pos_details(payload.get("pos_details"))

        with self._write_lock, self._connect() as conn:
            existing_row = conn.execute(
                "SELECT * FROM words WHERE word_normalized = ?", (norm,)
            ).fetchone()
            if existing_row:
                existing = _row_to_dict(existing_row)
                if not upsert:
                    raise DuplicateWordError(existing)
                updated = self._update_row_in_conn(
                    conn, existing_row["id"], existing_row, payload, now
                )
                return updated, False

            cur = conn.execute(
                """
                INSERT INTO words (
                    word, word_normalized, phonetic, audio_us, audio_uk,
                    translation, pos_details, example, note, tags,
                    mastered, review_count, correct_count, last_reviewed_at,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    raw_word,
                    norm,
                    str(payload.get("phonetic", "")).strip(),
                    str(payload.get("audio_us", "")).strip(),
                    str(payload.get("audio_uk", "")).strip(),
                    str(payload.get("translation", "")).strip(),
                    json.dumps(pos_details, ensure_ascii=False),
                    str(payload.get("example", "")).strip(),
                    str(payload.get("note", "")).strip(),
                    json.dumps(tags, ensure_ascii=False),
                    1 if payload.get("mastered") else 0,
                    int(payload.get("review_count", 0) or 0),
                    int(payload.get("correct_count", 0) or 0),
                    str(payload.get("last_reviewed_at", "")).strip(),
                    str(payload.get("created_at") or now),
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM words WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            return _row_to_dict(row), True

    def _update_row_in_conn(
        self,
        conn: sqlite3.Connection,
        word_id: int,
        current_row: sqlite3.Row,
        payload: dict[str, Any],
        now: str,
    ) -> dict[str, Any]:
        """在已加锁连接内复用更新逻辑，保证 upsert 和 PUT 接口行为一致。"""
        word_val = (
            " ".join(str(payload["word"]).strip().split())
            if "word" in payload
            else current_row["word"]
        )
        if not word_val:
            raise ValueError("单词不能为空")
        norm_val = normalize_word(word_val)

        if norm_val != current_row["word_normalized"]:
            conflict = conn.execute(
                "SELECT * FROM words WHERE word_normalized = ? AND id != ?",
                (norm_val, word_id),
            ).fetchone()
            if conflict:
                raise DuplicateWordError(_row_to_dict(conflict))

        phonetic = (
            str(payload["phonetic"]).strip()
            if "phonetic" in payload
            else current_row["phonetic"]
        )
        audio_us = (
            str(payload["audio_us"]).strip()
            if "audio_us" in payload
            else current_row["audio_us"]
        )
        audio_uk = (
            str(payload["audio_uk"]).strip()
            if "audio_uk" in payload
            else current_row["audio_uk"]
        )
        translation = (
            str(payload["translation"]).strip()
            if "translation" in payload
            else current_row["translation"]
        )
        pos_details_json = (
            json.dumps(_clean_pos_details(payload["pos_details"]), ensure_ascii=False)
            if "pos_details" in payload
            else current_row["pos_details"]
        )
        example = (
            str(payload["example"]).strip()
            if "example" in payload
            else current_row["example"]
        )
        note = str(payload["note"]).strip() if "note" in payload else current_row["note"]
        tags_json = (
            json.dumps(_clean_tags(payload["tags"]), ensure_ascii=False)
            if "tags" in payload
            else current_row["tags"]
        )
        mastered = (
            (1 if payload["mastered"] else 0)
            if "mastered" in payload
            else current_row["mastered"]
        )

        conn.execute(
            """
            UPDATE words
            SET word = ?, word_normalized = ?, phonetic = ?, audio_us = ?, audio_uk = ?,
                translation = ?, pos_details = ?, example = ?, note = ?, tags = ?,
                mastered = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                word_val,
                norm_val,
                phonetic,
                audio_us,
                audio_uk,
                translation,
                pos_details_json,
                example,
                note,
                tags_json,
                mastered,
                now,
                word_id,
            ),
        )
        updated_row = conn.execute(
            "SELECT * FROM words WHERE id = ?", (word_id,)
        ).fetchone()
        return _row_to_dict(updated_row)

    def update_word(self, word_id: int, payload: dict[str, Any]) -> dict[str, Any] | None:
        """按 ID 更新单词字段。"""
        with self._write_lock, self._connect() as conn:
            current = conn.execute(
                "SELECT * FROM words WHERE id = ?", (word_id,)
            ).fetchone()
            if not current:
                return None
            return self._update_row_in_conn(conn, word_id, current, payload, utc_now_iso())

    def record_review(
        self,
        word_id: int,
        remembered: bool,
        mark_mastered: bool | None = None,
    ) -> dict[str, Any] | None:
        """记录一次复习结果；答错时自动取消已掌握标记，避免虚高掌握率。"""
        now = utc_now_iso()
        with self._write_lock, self._connect() as conn:
            current = conn.execute(
                "SELECT * FROM words WHERE id = ?", (word_id,)
            ).fetchone()
            if not current:
                return None

            review_count = int(current["review_count"]) + 1
            correct_count = int(current["correct_count"]) + (1 if remembered else 0)
            if mark_mastered is not None:
                mastered = 1 if mark_mastered else 0
            elif not remembered:
                mastered = 0
            else:
                mastered = int(current["mastered"])

            conn.execute(
                """
                UPDATE words
                SET review_count = ?, correct_count = ?, mastered = ?,
                    last_reviewed_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (review_count, correct_count, mastered, now, now, word_id),
            )
            row = conn.execute("SELECT * FROM words WHERE id = ?", (word_id,)).fetchone()
            return _row_to_dict(row)

    def delete_word(self, word_id: int) -> bool:
        """按 ID 删除单词。"""
        with self._write_lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM words WHERE id = ?", (word_id,))
            return cur.rowcount > 0

    def import_words(
        self, items: list[dict[str, Any]], overwrite: bool = False
    ) -> dict[str, Any]:
        """批量导入单词列表，返回新增/更新/跳过统计，单条异常不影响其他词条。"""
        created = 0
        updated = 0
        skipped = 0
        errors: list[str] = []

        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                errors.append(f"第 {idx + 1} 项不是对象")
                continue
            try:
                _, was_created = self.create_word(item, upsert=overwrite)
                if was_created:
                    created += 1
                else:
                    updated += 1
            except DuplicateWordError:
                skipped += 1
            except ValueError as exc:
                errors.append(f"第 {idx + 1} 项无效: {exc}")

        return {
            "created": created,
            "updated": updated,
            "skipped": skipped,
            "errors": errors,
        }

    def export_words(self, fmt: str = "json") -> tuple[str, str]:
        """导出全部单词为 JSON 或 CSV 文本。"""
        data = self.list_words(sort="recent")["items"]
        if fmt == "csv":
            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow(
                [
                    "word",
                    "phonetic",
                    "translation",
                    "example",
                    "note",
                    "tags",
                    "mastered",
                    "review_count",
                    "correct_count",
                    "created_at",
                ]
            )
            for item in data:
                writer.writerow(
                    [
                        item["word"],
                        item["phonetic"],
                        item["translation"],
                        item["example"],
                        item["note"],
                        ",".join(item["tags"]),
                        "1" if item["mastered"] else "0",
                        item["review_count"],
                        item["correct_count"],
                        item["created_at"],
                    ]
                )
            return "text/csv; charset=utf-8", output.getvalue()

        payload = {
            "exported_at": utc_now_iso(),
            "count": len(data),
            "items": data,
        }
        return (
            "application/json; charset=utf-8",
            json.dumps(payload, ensure_ascii=False, indent=2),
        )
