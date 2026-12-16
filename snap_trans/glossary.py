"""个人专业术语表（支持 CSV / TSV / XLSX 导入与全文极速命中对齐）。"""

from __future__ import annotations

import csv
import json
import os
import re
import threading
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import List, Tuple

from .config import PROJECT_ROOT

GLOSSARY_PATH = PROJECT_ROOT / "glossary.json"

_HEADER_HINTS = {
    "source",
    "src",
    "term",
    "english",
    "en",
    "原文",
    "英文",
    "术语",
    "词汇",
}


@dataclass(frozen=True)
class GlossaryEntry:
    source: str
    target: str
    note: str = ""


def _read_xlsx_rows(xlsx_path: Path) -> List[Tuple[str, str, str]]:
    """纯标准库读取 .xlsx 第一张工作表的前三列（无需安装 openpyxl）。"""
    rows_out: List[Tuple[str, str, str]] = []
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        shared: List[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.iter():
                if si.tag.endswith("}si"):
                    parts = [
                        t.text or ""
                        for t in si.iter()
                        if t.tag.endswith("}t")
                    ]
                    shared.append("".join(parts))

        sheet_candidates = sorted(
            n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
        )
        if not sheet_candidates:
            return rows_out

        sheet_root = ET.fromstring(zf.read(sheet_candidates[0]))
        for row_el in sheet_root.iter():
            if not row_el.tag.endswith("}row"):
                continue
            cols: dict[int, str] = {}
            col_cursor = 0
            for c_el in row_el:
                if not c_el.tag.endswith("}c"):
                    continue
                ref = c_el.attrib.get("r", "")
                idx = _col_ref_to_index(ref) if ref else col_cursor
                col_cursor = idx + 1
                c_type = c_el.attrib.get("t", "")
                val = ""
                if c_type == "inlineStr":
                    val = "".join(
                        t.text or "" for t in c_el.iter() if t.tag.endswith("}t")
                    )
                else:
                    v_el = next((ch for ch in c_el if ch.tag.endswith("}v")), None)
                    if v_el is not None and v_el.text is not None:
                        if c_type == "s":
                            try:
                                val = shared[int(v_el.text)]
                            except (ValueError, IndexError):
                                val = v_el.text
                        else:
                            val = v_el.text
                cols[idx] = val.strip()
            src = cols.get(0, "")
            tgt = cols.get(1, "")
            note = cols.get(2, "")
            if src and tgt:
                rows_out.append((src, tgt, note))
    return rows_out


def _col_ref_to_index(ref: str) -> int:
    letters = "".join(ch for ch in ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _read_delimited_rows(path: Path) -> List[Tuple[str, str, str]]:
    raw_text = path.read_text(encoding="utf-8-sig", errors="replace")
    lines = [ln for ln in raw_text.splitlines() if ln.strip()]
    if not lines:
        return []
    sample = "\n".join(lines[:5])
    delimiter = "\t" if "\t" in sample else ("," if "," in sample else "|")
    rows_out: List[Tuple[str, str, str]] = []
    reader = csv.reader(lines, delimiter=delimiter)
    for row in reader:
        if len(row) < 2:
            continue
        src = row[0].strip()
        tgt = row[1].strip()
        note = row[2].strip() if len(row) > 2 else ""
        if src and tgt:
            rows_out.append((src, tgt, note))
    return rows_out


class GlossaryStore:
    """线程安全的个人术语库存储与快速匹配器。"""

    def __init__(self, path: Path = GLOSSARY_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._entries: List[GlossaryEntry] = self._read_disk()
        self._compiled: List[Tuple[re.Pattern[str], GlossaryEntry]] = []
        self._rebuild_patterns()

    def _read_disk(self) -> List[GlossaryEntry]:
        if not self.path.is_file():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return []
            out: List[GlossaryEntry] = []
            for row in raw:
                if not isinstance(row, dict):
                    continue
                src = str(row.get("source") or "").strip()
                tgt = str(row.get("target") or "").strip()
                note = str(row.get("note") or "").strip()
                if src and tgt:
                    out.append(GlossaryEntry(source=src, target=tgt, note=note))
            return out
        except (OSError, ValueError, TypeError):
            return []

    def _write_disk(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps([asdict(e) for e in self._entries], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, self.path)

    def _rebuild_patterns(self) -> None:
        # 按术语长度降序，优先匹配更长的专业词组
        sorted_entries = sorted(self._entries, key=lambda e: len(e.source), reverse=True)
        compiled: List[Tuple[re.Pattern[str], GlossaryEntry]] = []
        for entry in sorted_entries:
            escaped = re.escape(entry.source)
            if entry.source.isascii():
                pat = re.compile(rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])", re.IGNORECASE)
            else:
                pat = re.compile(escaped)
            compiled.append((pat, entry))
        self._compiled = compiled

    def entries(self) -> List[GlossaryEntry]:
        with self._lock:
            return list(self._entries)

    def add_entry(self, source: str, target: str, note: str = "") -> List[GlossaryEntry]:
        src = (source or "").strip()
        tgt = (target or "").strip()
        nt = (note or "").strip()
        if not src or not tgt:
            return self.entries()
        with self._lock:
            key = src.lower()
            self._entries = [e for e in self._entries if e.source.lower() != key]
            self._entries.insert(0, GlossaryEntry(source=src, target=tgt, note=nt))
            self._rebuild_patterns()
            self._write_disk()
            return list(self._entries)

    def clear(self) -> None:
        with self._lock:
            self._entries = []
            self._compiled = []
            self._write_disk()

    def import_file(self, file_path: Path) -> Tuple[int, int]:
        """导入 CSV/TSV/TXT/XLSX 术语表，返回 (本次导入条数, 当前总条数)。"""
        p = Path(file_path)
        ext = p.suffix.lower()
        if ext == ".xlsx":
            raw_rows = _read_xlsx_rows(p)
        else:
            raw_rows = _read_delimited_rows(p)

        if raw_rows and raw_rows[0][0].lower() in _HEADER_HINTS:
            raw_rows = raw_rows[1:]

        with self._lock:
            merged: dict[str, GlossaryEntry] = {
                e.source.lower(): e for e in self._entries
            }
            added = 0
            for src, tgt, note in raw_rows:
                k = src.lower()
                merged[k] = GlossaryEntry(source=src, target=tgt, note=note)
                added += 1
            self._entries = list(merged.values())
            self._rebuild_patterns()
            self._write_disk()
            return added, len(self._entries)

    def match_terms(self, text: str, max_matches: int = 12) -> List[GlossaryEntry]:
        if not text:
            return []
        with self._lock:
            compiled = list(self._compiled)

        hits: List[GlossaryEntry] = []
        seen: set[str] = set()
        for pat, entry in compiled:
            if pat.search(text):
                k = entry.source.lower()
                if k not in seen:
                    seen.add(k)
                    hits.append(entry)
                    if len(hits) >= max_matches:
                        break
        return hits


def write_glossary_template(dest_path: Path) -> Path:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with dest_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["英文术语", "指定中文译法", "备注（可选）"])
        writer.writerow(["force majeure", "不可抗力", "法律合同常用"])
        writer.writerow(["indemnification", "赔偿责任 / 补偿条款", "法律"])
        writer.writerow(["ablation study", "消融实验", "学术论文"])
        writer.writerow(["zero-shot prompting", "零样本提示", "AI论文"])
    return dest_path
