"""高分屏对齐的全屏截图遮罩与松手即翻捕获模块。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QWidget


@dataclass
class CapturePayload:
    image_rgb: np.ndarray
    pixmap: QPixmap
    global_rect: QRect
    dpr: float


def qpixmap_to_rgb_ndarray(pixmap: QPixmap) -> np.ndarray:
    """Stride 安全地将 QPixmap 转换为 RGB uint8 numpy 数组（兼容奇数宽度选区）。"""
    qimg = pixmap.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = qimg.width(), qimg.height()
    if w <= 0 or h <= 0:
        return np.zeros((0, 0, 3), dtype=np.uint8)
    stride_pixels = qimg.bytesPerLine() // 4
    buf = qimg.constBits()
    arr = np.frombuffer(buf, dtype=np.uint8).reshape((h, stride_pixels, 4))
    return arr[:, :w, :3].copy()


def _crop_screen_region(full_pixmap: QPixmap, local_rect: QRect, screen_geom: QRect) -> CapturePayload:
    dpr = full_pixmap.devicePixelRatio() or 1.0
    phys_rect = QRect(
        int(round(local_rect.x() * dpr)),
        int(round(local_rect.y() * dpr)),
        int(round(local_rect.width() * dpr)),
        int(round(local_rect.height() * dpr)),
    ).intersected(QRect(0, 0, full_pixmap.width(), full_pixmap.height()))

    cropped = full_pixmap.copy(phys_rect)
    cropped.setDevicePixelRatio(dpr)
    rgb = qpixmap_to_rgb_ndarray(cropped)
    global_rect = QRect(screen_geom.topLeft() + local_rect.topLeft(), local_rect.size())
    return CapturePayload(image_rgb=rgb, pixmap=cropped, global_rect=global_rect, dpr=dpr)


class CaptureOverlay(QWidget):
    """无确认按钮的全屏框选遮罩：左键松开即刻触发翻译。"""

    captured = Signal(object)  # emits CapturePayload
    cancelled = Signal()

    def __init__(self) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)

        self._full_pixmap: Optional[QPixmap] = None
        self._screen_geom = QRect()
        self._origin: Optional[QPoint] = None
        self._current: Optional[QPoint] = None
        self._selecting = False
        self._last_global_rect: Optional[QRect] = None

    def has_last_region(self) -> bool:
        return self._last_global_rect is not None and not self._last_global_rect.isEmpty()

    def start_capture(self) -> None:
        if self.isVisible():
            self.hide()
            QGuiApplication.processEvents()
        cursor_pos = QCursor.pos()
        screen = QGuiApplication.screenAt(cursor_pos) or QGuiApplication.primaryScreen()
        if screen is None:
            return

        # 务必在 show 之前抓屏，避免把自己遮罩截进去
        self._full_pixmap = screen.grabWindow(0)
        self._screen_geom = screen.geometry()
        self._origin = None
        self._current = None
        self._selecting = False

        self.setGeometry(self._screen_geom)
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        self.update()

    def recapture_last(self) -> Optional[CapturePayload]:
        if not self.has_last_region():
            return None
        assert self._last_global_rect is not None
        g_rect = QRect(self._last_global_rect)
        screen = QGuiApplication.screenAt(g_rect.center()) or QGuiApplication.primaryScreen()
        if screen is None:
            return None

        screen_geom = screen.geometry()
        local_rect = QRect(g_rect.topLeft() - screen_geom.topLeft(), g_rect.size()).intersected(
            QRect(0, 0, screen_geom.width(), screen_geom.height())
        )
        if local_rect.width() < 8 or local_rect.height() < 8:
            return None

        full_pixmap = screen.grabWindow(0)
        return _crop_screen_region(full_pixmap, local_rect, screen_geom)

    def _selection_rect(self) -> QRect:
        if self._origin is None or self._current is None:
            return QRect()
        return QRect(self._origin, self._current).normalized().intersected(self.rect())

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._full_pixmap is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.drawPixmap(self.rect(), self._full_pixmap)

        sel = self._selection_rect()
        backdrop = QPainterPath()
        backdrop.addRect(self.rect())
        if not sel.isEmpty():
            cutout = QPainterPath()
            cutout.addRect(sel)
            backdrop = backdrop.subtracted(cutout)
        painter.fillPath(backdrop, QColor(10, 10, 18, 125))

        if sel.width() >= 2 and sel.height() >= 2:
            pen = QPen(QColor("#8B7CF8"), 2)
            painter.setPen(pen)
            painter.drawRect(sel)

            # 四角小锚点
            painter.setBrush(QColor("#D7D0FF"))
            painter.setPen(Qt.PenStyle.NoPen)
            for pt in (sel.topLeft(), sel.topRight(), sel.bottomLeft(), sel.bottomRight()):
                painter.drawEllipse(pt, 3.5, 3.5)

            # 尺寸徽标
            dim_text = f"{sel.width()} × {sel.height()}"
            font = QFont("Microsoft YaHei UI", 9)
            painter.setFont(font)
            fm = painter.fontMetrics()
            badge_w = fm.horizontalAdvance(dim_text) + 16
            badge_h = 22
            bx = max(8, min(sel.left(), self.width() - badge_w - 8))
            by = sel.top() - badge_h - 6
            if by < 8:
                by = min(sel.bottom() + 6, self.height() - badge_h - 8)
            badge_rect = QRect(bx, by, badge_w, badge_h)
            painter.setBrush(QColor(20, 20, 32, 220))
            painter.drawRoundedRect(badge_rect, 6, 6)
            painter.setPen(QColor("#EDEDF5"))
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, dim_text)
        else:
            # 顶部悬浮提示胶囊
            hint = "拖拽框选区域 · 松开左键立即离线翻译 · Esc / 右键取消"
            font = QFont("Microsoft YaHei UI", 10)
            painter.setFont(font)
            fm = painter.fontMetrics()
            hw = fm.horizontalAdvance(hint) + 32
            hh = 34
            hx = (self.width() - hw) // 2
            hy = 28
            hint_rect = QRect(hx, hy, hw, hh)
            painter.setBrush(QColor(20, 20, 32, 225))
            painter.setPen(QPen(QColor("#4A4478"), 1))
            painter.drawRoundedRect(hint_rect, 17, 17)
            painter.setPen(QColor("#EDEDF5"))
            painter.drawText(hint_rect, Qt.AlignmentFlag.AlignCenter, hint)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.RightButton:
            self._cancel()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            self._origin = pos
            self._current = pos
            self._selecting = True
            self.update()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._selecting:
            self._current = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or not self._selecting:
            return
        self._selecting = False
        self._current = event.position().toPoint()
        sel = self._selection_rect()
        full = self._full_pixmap
        screen_geom = self._screen_geom

        self.hide()
        self._full_pixmap = None

        if full is None or sel.width() < 8 or sel.height() < 8:
            self.cancelled.emit()
            return

        payload = _crop_screen_region(full, sel, screen_geom)
        self._last_global_rect = QRect(payload.global_rect)
        self.captured.emit(payload)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()

    def _cancel(self) -> None:
        self._selecting = False
        self._full_pixmap = None
        self.hide()
        self.cancelled.emit()
