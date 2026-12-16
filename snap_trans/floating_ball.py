"""桌面边缘可开关迷你悬浮球：单手纯鼠标快速截图入口。"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QMenu, QWidget


class FloatingBall(QWidget):
    """42×42 半透明星夜悬浮球：左键点击截图、双击开主面板、拖动贴边吸附。"""

    capture_requested = Signal()
    recapture_requested = Signal()
    open_panel_requested = Signal()
    hide_ball_requested = Signal()
    quit_requested = Signal()
    position_changed = Signal(int, int)

    def __init__(self, initial_pos: Optional[list[int]] = None) -> None:
        super().__init__(None)
        self.setFixedSize(44, 44)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("左键：立即截图翻译\n双击：打开 SnapTrans 主控面板\n右键：更多选项")

        self._hovered = False
        self._dragging = False
        self._press_global: Optional[QPoint] = None
        self._press_win_pos: Optional[QPoint] = None
        self._has_last_region = False

        self.restore_position(initial_pos)

    def set_has_last_region(self, has_region: bool) -> None:
        self._has_last_region = bool(has_region)

    def restore_position(self, pos: Optional[list[int]]) -> None:
        if pos and len(pos) == 2:
            pt = QPoint(int(pos[0]), int(pos[1]))
            screen = QGuiApplication.screenAt(pt + QPoint(22, 22))
            if screen is not None:
                avail = screen.availableGeometry()
                x = max(avail.left() + 4, min(pt.x(), avail.right() - self.width() - 4))
                y = max(avail.top() + 4, min(pt.y(), avail.bottom() - self.height() - 4))
                self.move(x, y)
                return

        primary = QGuiApplication.primaryScreen()
        avail = primary.availableGeometry() if primary else QRect(0, 0, 1920, 1080)
        self.move(
            avail.right() - self.width() - 10,
            avail.top() + int(avail.height() * 0.38),
        )

    def _snap_to_edge(self) -> None:
        center = self.frameGeometry().center()
        screen = QGuiApplication.screenAt(center) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        snap_left = (center.x() - avail.left()) < (avail.right() - center.x())
        target_x = avail.left() + 8 if snap_left else avail.right() - self.width() - 8
        target_y = max(avail.top() + 8, min(self.y(), avail.bottom() - self.height() - 8))
        self.move(target_x, target_y)
        self.position_changed.emit(target_x, target_y)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setOpacity(1.0 if (self._hovered or self._dragging) else 0.78)

        # 外圈微光 + 深紫球体
        p.setPen(QPen(QColor("#9688FF"), 2.0))
        p.setBrush(QColor(22, 20, 38, 238))
        p.drawEllipse(3, 3, 38, 38)

        # 中心四角星徽记
        cx, cy, r_out, r_in = 22.0, 22.0, 9.5, 3.2
        star = QPainterPath()
        star.moveTo(cx, cy - r_out)
        star.quadTo(cx + r_in * 0.4, cy - r_in * 0.4, cx + r_out, cy)
        star.quadTo(cx + r_in * 0.4, cy + r_in * 0.4, cx, cy + r_out)
        star.quadTo(cx - r_in * 0.4, cy + r_in * 0.4, cx - r_out, cy)
        star.quadTo(cx - r_in * 0.4, cy - r_in * 0.4, cx, cy - r_out)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ECE6FF"))
        p.drawPath(star)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_global = event.globalPosition().toPoint()
            self._press_win_pos = self.frameGeometry().topLeft()
            self._dragging = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._press_global is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            delta = event.globalPosition().toPoint() - self._press_global
            if not self._dragging and delta.manhattanLength() >= 6:
                self._dragging = True
            if self._dragging and self._press_win_pos is not None:
                self.move(self._press_win_pos + delta)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            was_dragging = self._dragging
            self._press_global = None
            self._press_win_pos = None
            self._dragging = False
            if was_dragging:
                self._snap_to_edge()
            else:
                self.capture_requested.emit()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_global = None
            self._dragging = False
            self.open_panel_requested.emit()
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        menu = QMenu(self)
        act_cap = menu.addAction("立即截图翻译")
        act_cap.triggered.connect(self.capture_requested.emit)

        act_recap = menu.addAction("重翻上次区域")
        act_recap.setEnabled(self._has_last_region)
        act_recap.triggered.connect(self.recapture_requested.emit)

        act_panel = menu.addAction("打开主控面板")
        act_panel.triggered.connect(self.open_panel_requested.emit)

        menu.addSeparator()
        act_hide = menu.addAction("隐藏悬浮球")
        act_hide.triggered.connect(self.hide_ball_requested.emit)

        act_quit = menu.addAction("彻底退出 SnapTrans")
        act_quit.triggered.connect(self.quit_requested.emit)
        menu.exec(event.globalPos())
