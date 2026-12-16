"""本地离线 SQLite 英汉词典（基于 ECDICT）。"""

from __future__ import annotations

import re
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

_STRIP_CHARS = " \t\r\n.,!?;:()[]{}\"'“”‘’<>`~"
_WORD_RE = re.compile(r"^[A-Za-z][A-Za-z\-']{0,40}$")

_TAG_LABELS = {
    "zk": "中考",
    "gk": "高考",
    "cet4": "四级",
    "cet6": "六级",
    "ky": "考研",
    "toefl": "托福",
    "ielts": "雅思",
    "gre": "GRE",
}


@dataclass(frozen=True)
class DictEntry:
    word: str
    phonetic: str
    translation: str
    pos: str = ""
    tag: str = ""
    exchange: str = ""
    lemma: Optional[str] = None

    @property
    def formatted_tags(self) -> list[str]:
        if not self.tag:
            return []
        return [_TAG_LABELS.get(t.lower(), t.upper()) for t in self.tag.split() if t]


def is_single_english_word(text: str) -> Optional[str]:
    if not text:
        return None
    cleaned = text.strip(_STRIP_CHARS)
    if not cleaned or " " in cleaned or "\n" in cleaned:
        return None
    if _WORD_RE.match(cleaned):
        return cleaned
    return None


def _candidate_lemmas(word: str) -> list[str]:
    w = word.lower()
    candidates: list[str] = []

    def add(c: str) -> None:
        if len(c) >= 2 and c != w and c not in candidates:
            candidates.append(c)

    if w.endswith("ies") and len(w) > 4:
        add(w[:-3] + "y")
    if w.endswith("es") and len(w) > 3:
        add(w[:-2])
        add(w[:-1])
    if w.endswith("s") and len(w) > 2:
        add(w[:-1])
    if w.endswith("ied") and len(w) > 4:
        add(w[:-3] + "y")
    if w.endswith("ed") and len(w) > 3:
        add(w[:-2])
        add(w[:-1])
        if len(w) > 4 and w[-3] == w[-4]:
            add(w[:-3])
    if w.endswith("ing") and len(w) > 4:
        stem = w[:-3]
        add(stem)
        add(stem + "e")
        if len(stem) > 2 and stem[-1] == stem[-2]:
            add(stem[:-1])
    if w.endswith("er") and len(w) > 3:
        add(w[:-2])
        add(w[:-1])
    if w.endswith("est") and len(w) > 4:
        add(w[:-3])
        add(w[:-2])
    if w.endswith("ly") and len(w) > 3:
        add(w[:-2])
        if w.endswith("ily"):
            add(w[:-3] + "y")
    return candidates


def _extract_exchange_lemma(exchange: str) -> Optional[str]:
    if not exchange:
        return None
    for part in exchange.split("/"):
        if part.startswith("0:") and len(part) > 2:
            return part[2:].strip()
    return None


class OfflineDictionary:
    """线程安全的本地 ECDICT SQLite 查询器。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None

    def available(self) -> bool:
        return self.db_path.is_file() and self.db_path.stat().st_size > 0

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(
                f"file:{self.db_path}?mode=ro",
                uri=True,
                check_same_thread=False,
            )
            self._conn.row_factory = sqlite3.Row
        return self._conn

    def _query_exact(self, word: str) -> Optional[DictEntry]:
        if not self.available():
            return None
        with self._lock:
            conn = self._get_conn()
            row = conn.execute(
                "SELECT word, phonetic, translation, pos, tag, exchange "
                "FROM words WHERE word = ? COLLATE NOCASE LIMIT 1",
                (word,),
            ).fetchone()
        if row is None:
            return None
        return DictEntry(
            word=row["word"] or word,
            phonetic=row["phonetic"] or "",
            translation=(row["translation"] or "").replace("\\n", "\n"),
            pos=row["pos"] or "",
            tag=row["tag"] or "",
            exchange=row["exchange"] or "",
        )

    def lookup(self, word: str) -> Optional[DictEntry]:
        cleaned = is_single_english_word(word) or word.strip()
        if not cleaned or not self.available():
            return None

        exact = self._query_exact(cleaned)
        if exact is not None:
            base = _extract_exchange_lemma(exact.exchange)
            if base and base.lower() != exact.word.lower():
                base_entry = self._query_exact(base)
                if base_entry and base_entry.translation:
                    merged_trans = (
                        f"{exact.translation}\n\n[原型 {base_entry.word}]\n{base_entry.translation}"
                        if exact.translation
                        else base_entry.translation
                    )
                    return DictEntry(
                        word=exact.word,
                        phonetic=exact.phonetic or base_entry.phonetic,
                        translation=merged_trans.strip(),
                        pos=exact.pos or base_entry.pos,
                        tag=exact.tag or base_entry.tag,
                        exchange=exact.exchange,
                        lemma=base_entry.word,
                    )
            return exact

        for candidate in _candidate_lemmas(cleaned):
            entry = self._query_exact(candidate)
            if entry is not None:
                return DictEntry(
                    word=cleaned,
                    phonetic=entry.phonetic,
                    translation=entry.translation,
                    pos=entry.pos,
                    tag=entry.tag,
                    exchange=entry.exchange,
                    lemma=entry.word,
                )
        return None

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
