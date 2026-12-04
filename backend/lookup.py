"""在线查词与翻译聚合服务。

数据来源组合策略：
1. dict.youdao.com/suggest：中英双语释义稳定、简明，同时支持英文单词、短语和中文词条。
2. api.dictionaryapi.dev：针对英文单词补充国际音标（IPA）、英式/美式真人音频 URL、英文词性与例句。
3. api.mymemory.translated.net：当有道联想无结果时，针对长短语或句子提供机器翻译兜底。

所有外部请求设置独立超时并捕获异常，确保外网波动时仅部分字段降级，不阻塞手动录入。
"""

from concurrent.futures import ThreadPoolExecutor
import json
import re
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request


USER_AGENT = "PersonalVocabBook/1.0"
HANZI_RE = re.compile(r"[\u4e00-\u9fff]")
SINGLE_EN_WORD_RE = re.compile(r"^[A-Za-z][A-Za-z\-']*$")

FetchJsonFn = Callable[[str, float], Any]


def default_fetch_json(url: str, timeout: float) -> Any:
    """默认 JSON HTTP GET 实现，供单元测试注入 mock 替换。"""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw)


def _contains_chinese(text: str) -> bool:
    return bool(HANZI_RE.search(text))


def _is_single_english_word(text: str) -> bool:
    return bool(SINGLE_EN_WORD_RE.match(text.strip()))


def _parse_youdao(data: Any, query: str) -> str:
    """提取有道建议接口中最匹配的释义文本。"""
    if not isinstance(data, dict):
        return ""
    entries = data.get("data", {}).get("entries", [])
    if not isinstance(entries, list) or not entries:
        return ""

    q_lower = query.strip().lower()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("entry", "")).strip().lower() == q_lower:
            return str(entry.get("explain", "")).strip()
    first = entries[0]
    if isinstance(first, dict):
        return str(first.get("explain", "")).strip()
    return ""


def _parse_dictionary_api(data: Any) -> dict[str, Any]:
    """提取 Free Dictionary API 返回的音标、音频与词性例句。"""
    result: dict[str, Any] = {
        "phonetic": "",
        "audio_us": "",
        "audio_uk": "",
        "pos_details": [],
        "example": "",
    }
    if not isinstance(data, list) or not data:
        return result

    entry = data[0]
    if not isinstance(entry, dict):
        return result

    result["phonetic"] = str(entry.get("phonetic") or "").strip()
    phonetics = entry.get("phonetics") or []
    if isinstance(phonetics, list):
        for p in phonetics:
            if not isinstance(p, dict):
                continue
            text = str(p.get("text") or "").strip()
            audio = str(p.get("audio") or "").strip()
            if text and not result["phonetic"]:
                result["phonetic"] = text
            if audio:
                lower_audio = audio.lower()
                if "-uk" in lower_audio or "_uk" in lower_audio:
                    result["audio_uk"] = result["audio_uk"] or audio
                elif "-us" in lower_audio or "_us" in lower_audio:
                    result["audio_us"] = result["audio_us"] or audio
                elif not result["audio_us"]:
                    result["audio_us"] = audio

    meanings = entry.get("meanings") or []
    pos_details: list[dict[str, Any]] = []
    first_example = ""
    if isinstance(meanings, list):
        for m in meanings[:4]:
            if not isinstance(m, dict):
                continue
            pos = str(m.get("partOfSpeech") or "").strip()
            defs: list[str] = []
            examples: list[str] = []
            for d in (m.get("definitions") or [])[:3]:
                if not isinstance(d, dict):
                    continue
                def_text = str(d.get("definition") or "").strip()
                ex_text = str(d.get("example") or "").strip()
                if def_text:
                    defs.append(def_text)
                if ex_text:
                    examples.append(ex_text)
                    if not first_example:
                        first_example = ex_text
            if pos or defs or examples:
                pos_details.append(
                    {"pos": pos, "definitions": defs, "examples": examples}
                )

    result["pos_details"] = pos_details
    result["example"] = first_example
    return result


class LookupService:
    """聚合查词服务。"""

    def __init__(
        self,
        timeout_sec: float = 5.0,
        fetch_json: FetchJsonFn | None = None,
    ):
        self.timeout_sec = timeout_sec
        self.fetch_json = fetch_json or default_fetch_json

    def _safe_fetch(self, url: str) -> tuple[Any, str | None]:
        try:
            return self.fetch_json(url, self.timeout_sec), None
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
            return None, str(exc)

    def lookup(self, query: str) -> dict[str, Any]:
        """并发查询多源词典并返回统一结构，失败来源记录在 warnings 中。"""
        clean_q = " ".join(query.strip().split())
        if not clean_q:
            raise ValueError("查询词不能为空")

        encoded_q = urllib.parse.quote(clean_q)
        youdao_url = f"https://dict.youdao.com/suggest?num=5&doctype=json&q={encoded_q}"
        is_single_en = _is_single_english_word(clean_q)
        dict_url = (
            f"https://api.dictionaryapi.dev/api/v2/entries/en/{encoded_q}"
            if is_single_en
            else ""
        )

        warnings: list[str] = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            youdao_future = pool.submit(self._safe_fetch, youdao_url)
            dict_future = pool.submit(self._safe_fetch, dict_url) if dict_url else None

            youdao_data, youdao_err = youdao_future.result()
            dict_data, dict_err = dict_future.result() if dict_future else (None, None)

        if youdao_err:
            warnings.append(f"中文释义源暂不可用: {youdao_err}")
        if dict_err and "404" not in dict_err:
            warnings.append(f"英文词典源暂不可用: {dict_err}")

        translation = _parse_youdao(youdao_data, clean_q)
        dict_info = _parse_dictionary_api(dict_data)

        # 有道联想未命中（常见于较长短语或整句）时，自动请求 MyMemory 机器翻译兜底。
        if not translation:
            langpair = "zh-CN|en" if _contains_chinese(clean_q) else "en|zh-CN"
            mm_url = (
                f"https://api.mymemory.translated.net/get?q={encoded_q}"
                f"&langpair={urllib.parse.quote(langpair)}"
            )
            mm_data, mm_err = self._safe_fetch(mm_url)
            if mm_err:
                warnings.append(f"备用翻译源暂不可用: {mm_err}")
            elif isinstance(mm_data, dict):
                translation = str(
                    mm_data.get("responseData", {}).get("translatedText") or ""
                ).strip()

        return {
            "word": clean_q,
            "is_chinese": _contains_chinese(clean_q),
            "phonetic": dict_info["phonetic"],
            "audio_us": dict_info["audio_us"],
            "audio_uk": dict_info["audio_uk"],
            "translation": translation,
            "pos_details": dict_info["pos_details"],
            "example": dict_info["example"],
            "warnings": warnings,
        }


def fetch_tts_audio(text: str, accent: str = "us", timeout: float = 5.0) -> bytes:
    """从有道语音接口拉取 MP3 音频流；仅用于英文/短语跨设备兜底朗读。"""
    clean_text = " ".join(text.strip().split())
    if not clean_text:
        raise ValueError("朗读内容不能为空")
    if len(clean_text) > 200:
        raise ValueError("单次朗读内容不能超过 200 个字符")

    voice_type = "1" if accent == "uk" else "2"
    url = (
        f"https://dict.youdao.com/dictvoice?audio={urllib.parse.quote(clean_text)}"
        f"&type={voice_type}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()
