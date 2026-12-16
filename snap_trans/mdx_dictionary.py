"""MDX 专业离线词典扩展槽（自动扫描 dicts/ 目录下用户自行放入的 .mdx 词典文件）。"""

from __future__ import annotations

import html
import re
import threading
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from mdict_utils.reader import MDX, get_record

from .config import DICTS_DIR

_BLOCK_TAGS = {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "dt", "dd"}
_SKIP_TAGS = {"script", "style"}
_LINK_RE = re.compile(r"^@@@LINK=(.+)$", re.IGNORECASE)


class _HtmlToTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._parts: List[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ARG002
        t = tag.lower()
        if t in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth == 0 and t in _BLOCK_TAGS:
            self._parts.append("\n")
            if t == "li":
                self._parts.append("• ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and t in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(html.unescape(f"&{name};"))

    def handle_charref(self, name: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(html.unescape(f"&#{name};"))

    def text(self) -> str:
        raw = "".join(self._parts)
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
        cleaned: List[str] = []
        for ln in lines:
            if not ln:
                if cleaned and cleaned[-1] != "":
                    cleaned.append("")
            else:
                cleaned.append(ln)
        return "\n".join(cleaned).strip()


def html_to_clean_text(raw_html: str, max_chars: int = 1600) -> str:
    if not raw_html:
        return ""
    raw_html = raw_html.replace("\x00", "")
    parser = _HtmlToTextParser()
    try:
        parser.feed(raw_html)
        parser.close()
        txt = parser.text()
    except Exception:  # noqa: BLE001
        txt = re.sub(r"<[^>]+>", " ", raw_html)
        txt = html.unescape(re.sub(r"\s+", " ", txt)).strip()
    if len(txt) > max_chars:
        txt = txt[:max_chars].rstrip() + " ..."
    return txt


@dataclass(frozen=True)
class MdxEntry:
    dict_name: str
    word: str
    definition: str


class _LoadedMdx:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.name = path.stem
        self._md = MDX(str(path), encoding="", substyle=False, passcode=None)
        self._index: Dict[str, List[Tuple[bytes, int, int]]] = {}
        key_list = self._md._key_list
        total = len(key_list)
        for i, (offset, key_bytes) in enumerate(key_list):
            length = (key_list[i + 1][0] - offset) if (i + 1 < total) else -1
            k_str = key_bytes.decode("utf-8", errors="replace").strip().lower()
            if not k_str:
                continue
            self._index.setdefault(k_str, []).append((key_bytes, offset, length))

    @property
    def entry_count(self) -> int:
        return len(self._index)

    def lookup(self, word: str, _depth: int = 0) -> Optional[str]:
        if _depth > 3:
            return None
        hits = self._index.get(word.strip().lower())
        if not hits:
            return None

        parts: List[str] = []
        for key_bytes, offset, length in hits[:2]:
            rec = get_record(self._md, key_bytes, offset, length)
            if not rec:
                continue
            rec_str = rec.replace("\x00", "").strip()
            link_m = _LINK_RE.match(rec_str)
            if link_m:
                target = link_m.group(1).strip()
                linked = self.lookup(target, _depth + 1)
                if linked:
                    parts.append(linked)
            else:
                cleaned = html_to_clean_text(rec_str)
                if cleaned:
                    parts.append(cleaned)
        return "\n\n".join(parts).strip() if parts else None


class MdxDictionaryManager:
    """线程安全的多 MDX 专业词典扩展管理器（不内置大文件，按需扫描 dicts/）。"""

    def __init__(self, dicts_dir: Path = DICTS_DIR) -> None:
        self.dicts_dir = Path(dicts_dir)
        self._lock = threading.Lock()
        self._dicts: List[_LoadedMdx] = []
        self._errors: List[str] = []
        self._scanned = False
        self.ensure_dicts_readme()

    def ensure_dicts_readme(self) -> None:
        try:
            self.dicts_dir.mkdir(parents=True, exist_ok=True)
            guide = self.dicts_dir / "放入MDX词典说明.txt"
            if not guide.exists():
                guide.write_text(
                    "【SnapTrans 专业离线词典扩展槽】\n\n"
                    "支持格式：标准 MDict 词典文件（.mdx，UTF-8/v2/v3 通用，如牛津高阶、朗文、柯林斯、专业法律/医学/金融词典）。\n"
                    "使用方法：\n"
                    "1. 将 .mdx 文件直接复制到当前 dicts 文件夹内；\n"
                    "2. 在控制中心「术语表 & MDX 词库」页签点击「重新扫描词典」即可生效；\n"
                    "3. 框选或输入单个英文单词时，会在本地 ECDICT 释义下方同步展示你挂载的专业词典释义与例句。\n",
                    encoding="utf-8",
                )
        except OSError:
            pass

    def rescan(self) -> Tuple[List[Tuple[str, int]], List[str]]:
        self.ensure_dicts_readme()
        loaded: List[_LoadedMdx] = []
        errors: List[str] = []
        for mdx_file in sorted(self.dicts_dir.glob("*.mdx")):
            try:
                loaded.append(_LoadedMdx(mdx_file))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{mdx_file.name}: {exc}")

        with self._lock:
            self._dicts = loaded
            self._errors = errors
            self._scanned = True
        return [(d.name, d.entry_count) for d in loaded], list(errors)

    def list_loaded(self) -> Tuple[List[Tuple[str, int]], List[str]]:
        with self._lock:
            if not self._scanned:
                pass
            else:
                return [(d.name, d.entry_count) for d in self._dicts], list(self._errors)
        return self.rescan()

    def lookup(self, word: str) -> List[MdxEntry]:
        if not word:
            return []
        with self._lock:
            scanned = self._scanned
        if not scanned:
            self.rescan()
        with self._lock:
            dicts = list(self._dicts)

        results: List[MdxEntry] = []
        for md in dicts:
            try:
                defn = md.lookup(word)
                if defn:
                    results.append(MdxEntry(dict_name=md.name, word=word, definition=defn))
            except Exception:  # noqa: BLE001
                continue
        return results
