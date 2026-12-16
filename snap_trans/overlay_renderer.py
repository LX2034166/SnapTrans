"""原位覆盖贴图 (In-Place AR Overlay) 高清绘制引擎。"""

from __future__ import annotations

from typing import List, Tuple

import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPixmap

from .ocr_engine import OcrBlock


def _sample_box_bg_rgb(img_arr: np.ndarray, x1: int, y1: int, x2: int, y2: int) -> Tuple[int, int, int]:
    """在文本框边缘外围 2px 采样中位数背景色，避免文字笔画干扰。"""
    h, w, _ = img_arr.shape
    if h <= 0 or w <= 0 or x2 < x1 or y2 < y1:
        return 24, 24, 34
    x1 = max(0, min(w - 1, x1))
    x2 = max(x1, min(w - 1, x2))
    y1 = max(0, min(h - 1, y1))
    y2 = max(y1, min(h - 1, y2))
    sx1 = max(0, x1 - 3)
    sy1 = max(0, y1 - 3)
    sx2 = min(w - 1, x2 + 3)
    sy2 = min(h - 1, y2 + 3)

    samples = []
    if sy1 < h:
        samples.append(img_arr[sy1, sx1 : sx2 + 1])
    if sy2 >= 0:
        samples.append(img_arr[sy2, sx1 : sx2 + 1])
    if sx1 < w:
        samples.append(img_arr[sy1 : sy2 + 1, sx1])
    if sx2 >= 0:
        samples.append(img_arr[sy1 : sy2 + 1, sx2])

    if not samples:
        return 24, 24, 34
    ring = np.concatenate(samples, axis=0)
    if ring.size == 0:
        return 24, 24, 34
    med = np.median(ring, axis=0)
    return int(med[0]), int(med[1]), int(med[2])


def _fit_font_size(
    text: str,
    box_w: float,
    box_h: float,
    base_px: int,
    min_px: int = 10,
) -> QFont:
    font = QFont("Microsoft YaHei UI")
    font.setWeight(QFont.Weight.Medium)
    flags = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap)

    for px in range(max(min_px, base_px), min_px - 1, -1):
        font.setPixelSize(px)
        fm = QFontMetricsF(font)
        rect = fm.boundingRect(QRectF(0, 0, max(24.0, box_w), 2000.0), flags, text)
        if rect.height() <= box_h * 1.18 and rect.width() <= box_w * 1.04:
            return font

    font.setPixelSize(min_px)
    return font


def render_inplace_overlay(
    base_pixmap: QPixmap,
    blocks: List[OcrBlock],
    translations: List[str],
    dpr: float = 1.0,
) -> QPixmap:
    """在截图原位抹除原文并按匹配背景色/字号回填中文译文。"""
    if base_pixmap.isNull():
        return base_pixmap

    qimg = base_pixmap.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = qimg.width(), qimg.height()
    if w <= 0 or h <= 0:
        return base_pixmap
    stride_px = qimg.bytesPerLine() // 4
    arr = np.frombuffer(qimg.constBits(), dtype=np.uint8).reshape((h, stride_px, 4))[:, :w, :3]

    canvas = QImage(qimg)
    canvas.setDevicePixelRatio(1.0)

    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

    flags = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap)

    for blk, trans in zip(blocks, translations):
        trans = (trans or "").strip()
        if not trans:
            continue

        x1 = max(0, int(round(blk.x1)) - 2)
        y1 = max(0, int(round(blk.y1)) - 2)
        x2 = min(w, int(round(blk.x2)) + 2)
        y2 = min(h, int(round(blk.y2)) + 2)
        bw = max(12, x2 - x1)
        bh = max(12, y2 - y1)

        r, g, b = _sample_box_bg_rgb(arr, x1, y1, x2 - 1, y2 - 1)
        bg_color = QColor(r, g, b, 245)
        luma = 0.299 * r + 0.587 * g + 0.114 * b
        fg_color = QColor("#12121A") if luma > 135 else QColor("#F5F6FA")

        box_rect = QRectF(x1, y1, bw, bh)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg_color)
        painter.drawRoundedRect(box_rect, 4.0, 4.0)

        draw_rect = box_rect.adjusted(3.0, 1.0, -3.0, -1.0)
        font = _fit_font_size(trans, draw_rect.width(), draw_rect.height(), int(bh * 0.72))
        painter.setFont(font)
        painter.setPen(fg_color)
        painter.drawText(draw_rect, flags, trans)

    painter.end()

    out = QPixmap.fromImage(canvas)
    out.setDevicePixelRatio(dpr or 1.0)
    return out
