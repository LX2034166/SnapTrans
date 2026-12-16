"""翻译历史记录持久化存储（默认保留最近 25 条）。"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import List

from .config import PROJECT_ROOT

HISTORY_PATH = PROJECT_ROOT / "history.json"


@dataclass(frozen=True)
class HistoryItem:
    timestamp: str
    source: str
    translation: str
    engine: str


class HistoryStore:
    """线程安全的最近翻译历史读写器。"""

    def __init__(self, path: Path = HISTORY_PATH, max_items: int = 25) -> None:
        self.path = Path(path)
        self.max_items = max(1, int(max_items))
        self._lock = threading.Lock()
        self._items: List[HistoryItem] = self._read_disk()

    def _read_disk(self) -> List[HistoryItem]:
        if not self.path.is_file():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return []
            items: List[HistoryItem] = []
            for row in raw[: self.max_items]:
                if not isinstance(row, dict):
                    continue
                src = str(row.get("source") or "").strip()
                tr = str(row.get("translation") or "").strip()
                if not src or not tr:
                    continue
                items.append(
                    HistoryItem(
                        timestamp=str(row.get("timestamp") or ""),
                        source=src,
                        translation=tr,
                        engine=str(row.get("engine") or "纯离线 NLLB"),
                    )
                )
            return items
        except (OSError, ValueError, TypeError):
            return []

    def _write_disk(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps([asdict(it) for it in self._items], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, self.path)

    def items(self) -> List[HistoryItem]:
        with self._lock:
            return list(self._items)

    def add(self, source: str, translation: str, engine: str) -> List[HistoryItem]:
        src = (source or "").strip()
        tr = (translation or "").strip()
        eng = (engine or "纯离线 NLLB").strip()
        if not src or not tr:
            return self.items()

        now_str = datetime.now().strftime("%m-%d %H:%M:%S")
        entry = HistoryItem(timestamp=now_str, source=src, translation=tr, engine=eng)
        with self._lock:
            if (
                self._items
                and self._items[0].source == src
                and self._items[0].engine == eng
            ):
                self._items[0] = entry
            else:
                self._items.insert(0, entry)
                self._items = self._items[: self.max_items]
            self._write_disk()
            return list(self._items)

    def clear(self) -> None:
        with self._lock:
            self._items = []
            self._write_disk()
