"""本地离线 OCR 提字与阅读序/段落合并模块。"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import List, Tuple

import numpy as np
from rapidocr_onnxruntime import RapidOCR

from .model_manager import ensure_ocr_lang_model

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_TERMINAL_PUNCT = (".", "!", "?", "。", "！", "？", ":", "：", ";", "；")


@dataclass(frozen=True)
class OcrBlock:
    box: List[Tuple[float, float]]
    text: str
    score: float

    @property
    def x1(self) -> float:
        return min(pt[0] for pt in self.box)

    @property
    def y1(self) -> float:
        return min(pt[1] for pt in self.box)

    @property
    def x2(self) -> float:
        return max(pt[0] for pt in self.box)

    @property
    def y2(self) -> float:
        return max(pt[1] for pt in self.box)

    @property
    def width(self) -> float:
        return max(1.0, self.x2 - self.x1)

    @property
    def height(self) -> float:
        return max(1.0, self.y2 - self.y1)

    @property
    def cy(self) -> float:
        return (self.y1 + self.y2) * 0.5


@dataclass(frozen=True)
class OcrResult:
    blocks: List[OcrBlock]
    paragraphs: List[str]
    raw_text: str
    merged_text: str


def _is_cjk(ch: str) -> bool:
    return bool(ch and _CJK_CHAR_RE.match(ch))


def _join_pair(left: str, right: str) -> str:
    if not left:
        return right
    if not right:
        return left
    if left.endswith("-") and not left.endswith("--") and right[0].islower():
        return left[:-1] + right
    if _is_cjk(left[-1]) and _is_cjk(right[0]):
        return left + right
    return left + " " + right


def _group_visual_lines(blocks: List[OcrBlock]) -> List[List[OcrBlock]]:
    if not blocks:
        return []
    ordered = sorted(blocks, key=lambda b: (b.cy, b.x1))
    lines: List[List[OcrBlock]] = []

    for blk in ordered:
        placed = False
        for line in reversed(lines):
            avg_cy = sum(b.cy for b in line) / len(line)
            avg_h = sum(b.height for b in line) / len(line)
            if abs(blk.cy - avg_cy) <= max(6.0, avg_h * 0.58):
                line.append(blk)
                placed = True
                break
        if not placed:
            lines.append([blk])

    for line in lines:
        line.sort(key=lambda b: b.x1)
    lines.sort(key=lambda ln: sum(b.y1 for b in ln) / len(ln))
    return lines


def _split_wide_gaps(lines: List[List[OcrBlock]]) -> List[Tuple[OcrBlock, str]]:
    """把同一水平线内紧邻碎片拼接，若水平跨度过大则保留为独立 UI 行。"""
    merged_lines: List[Tuple[OcrBlock, str]] = []
    for line in lines:
        curr_blocks: List[OcrBlock] = [line[0]]
        curr_text = line[0].text
        for blk in line[1:]:
            prev = curr_blocks[-1]
            gap = blk.x1 - prev.x2
            ref_h = max(prev.height, blk.height)
            if gap <= ref_h * 1.8:
                curr_blocks.append(blk)
                curr_text = _join_pair(curr_text, blk.text)
            else:
                merged_lines.append((_combine_boxes(curr_blocks, curr_text), curr_text))
                curr_blocks = [blk]
                curr_text = blk.text
        merged_lines.append((_combine_boxes(curr_blocks, curr_text), curr_text))
    return merged_lines


def _combine_boxes(blocks: List[OcrBlock], text: str) -> OcrBlock:
    x1 = min(b.x1 for b in blocks)
    y1 = min(b.y1 for b in blocks)
    x2 = max(b.x2 for b in blocks)
    y2 = max(b.y2 for b in blocks)
    avg_score = sum(b.score for b in blocks) / len(blocks)
    return OcrBlock(
        box=[(x1, y1), (x2, y1), (x2, y2), (x1, y2)],
        text=text,
        score=avg_score,
    )


def merge_paragraphs(blocks: List[OcrBlock]) -> List[str]:
    if not blocks:
        return []
    lines = _split_wide_gaps(_group_visual_lines(blocks))
    if len(lines) == 1:
        return [lines[0][1]]

    max_width = max(b.width for b, _ in lines)
    paragraphs: List[str] = []
    prev_blk, curr_para = lines[0]

    for blk, text in lines[1:]:
        v_gap = blk.y1 - prev_blk.y2
        avg_h = max(1.0, (prev_blk.height + blk.height) * 0.5)
        aligned_left = abs(blk.x1 - prev_blk.x1) <= avg_h * 3.0
        prev_short_end = (
            prev_blk.text.rstrip().endswith(_TERMINAL_PUNCT)
            and prev_blk.width < max_width * 0.78
        )
        # 如果水平跨度完全不重叠（类似左右分栏或孤立按钮），不强行合并
        horizontal_overlap = min(prev_blk.x2, blk.x2) - max(prev_blk.x1, blk.x1)
        looks_same_column = horizontal_overlap > 0 or aligned_left

        if v_gap <= avg_h * 0.9 and looks_same_column and not prev_short_end:
            curr_para = _join_pair(curr_para, text)
            prev_blk = blk
        else:
            paragraphs.append(curr_para)
            curr_para = text
            prev_blk = blk

    if curr_para:
        paragraphs.append(curr_para)
    return paragraphs


class OcrEngine:
    """线程安全的本地 RapidOCR 封装，支持自动与日/韩识别模型热切换。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._engines: dict[str, RapidOCR] = {}

    def _get_engine(self, lang: str = "auto") -> RapidOCR:
        key = lang if lang in ("ja", "ko") else "auto"
        with self._lock:
            if key in self._engines:
                return self._engines[key]

            if key in ("ja", "ko"):
                try:
                    rec_path = ensure_ocr_lang_model(key)
                    if rec_path is not None:
                        eng = RapidOCR(
                            rec_model_path=str(rec_path),
                            rec_img_shape=[3, 32, 320],
                        )
                        self._engines[key] = eng
                        return eng
                except Exception:  # noqa: BLE001
                    pass

            if "auto" not in self._engines:
                self._engines["auto"] = RapidOCR()
            return self._engines["auto"]

    def extract(self, image_rgb: np.ndarray, lang: str = "auto", min_score: float = 0.45) -> OcrResult:
        if image_rgb is None or image_rgb.size == 0:
            return OcrResult(blocks=[], paragraphs=[], raw_text="", merged_text="")

        engine = self._get_engine(lang)
        raw_res, _elapse = engine(image_rgb)
        if not raw_res:
            return OcrResult(blocks=[], paragraphs=[], raw_text="", merged_text="")

        blocks: List[OcrBlock] = []
        for item in raw_res:
            if len(item) < 3:
                continue
            box_raw, text, score_raw = item[0], str(item[1]).strip(), item[2]
            if not text:
                continue
            try:
                score = float(score_raw)
            except (TypeError, ValueError):
                score = 1.0
            if score < min_score:
                continue
            pts = [(float(pt[0]), float(pt[1])) for pt in box_raw]
            blocks.append(OcrBlock(box=pts, text=text, score=score))

        if not blocks:
            return OcrResult(blocks=[], paragraphs=[], raw_text="", merged_text="")

        lines = _group_visual_lines(blocks)
        sorted_blocks = [b for ln in lines for b in ln]
        raw_lines = []
        for ln in lines:
            line_txt = ln[0].text
            for b in ln[1:]:
                line_txt = _join_pair(line_txt, b.text)
            raw_lines.append(line_txt)

        paragraphs = merge_paragraphs(sorted_blocks)
        return OcrResult(
            blocks=sorted_blocks,
            paragraphs=paragraphs,
            raw_text="\n".join(raw_lines),
            merged_text="\n".join(paragraphs),
        )
