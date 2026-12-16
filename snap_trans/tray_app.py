"""系统托盘常驻管理器、主控面板协调器与后台预热入口。"""

from __future__ import annotations

import threading
from typing import Optional

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLabel,
    QMenu,
    QMessageBox,
    QProgressBar,
    QSystemTrayIcon,
    QVBoxLayout,
)

from .capture_overlay import CaptureOverlay
from .config import AppConfig, save_config
from .control_window import ControlWindow
from .dictionary import OfflineDictionary
from .floating_ball import FloatingBall
from .glossary import GlossaryStore
from .history import HistoryStore
from .hotkey import GlobalHotkeyManager
from .logger import get_logger
from .mdx_dictionary import MdxDictionaryManager
from .model_manager import (
    DICT_DB_PATH,
    NLLB_LOCAL_DIR,
    ensure_dictionary_db,
    ensure_nllb_model,
    is_dictionary_ready,
    is_nllb_ready,
)
from .ocr_engine import OcrEngine
from .onboarding_dialog import OnboardingDialog
from .result_window import ResultWindow
from .shortcut_helper import create_app_icon
from .translator import DeepSeekTranslator, OfflineNllbTranslator

_log = get_logger("tray")


class _ModelInitWorker(QThread):
    progress = Signal(str, int)
    done = Signal(bool, str)

    def run(self) -> None:
        try:
            ensure_dictionary_db(lambda m, pct: self.progress.emit(m, int(pct * 0.3)))
            ensure_nllb_model(lambda m, pct: self.progress.emit(m, 30 + int(pct * 0.7)))
            self.done.emit(True, "")
        except Exception as exc:  # noqa: BLE001
            self.done.emit(False, str(exc))


class ModelInitDialog(QDialog):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("SnapTrans 首次离线资源初始化")
        self.setFixedSize(420, 140)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        self._lbl = QLabel("正在准备离线词典与翻译模型（仅首次需要）...")
        self._bar = QProgressBar()
        self._bar.setRange(0, 100)
        layout.addWidget(self._lbl)
        layout.addWidget(self._bar)

        self._ok = False
        self._err = ""
        self._worker = _ModelInitWorker()
        self._worker.progress.connect(self._on_progress)
        self._worker.done.connect(self._on_done)
        self._worker.start()

    def _on_progress(self, msg: str, pct: int) -> None:
        self._lbl.setText(msg)
        self._bar.setValue(max(0, min(100, pct)))

    def _on_done(self, ok: bool, err: str) -> None:
        self._ok = ok
        self._err = err
        if ok:
            self.accept()
        else:
            QMessageBox.critical(self, "初始化失败", err)
            self.reject()

    def reject(self) -> None:  # noqa: N802
        if self._worker.isRunning():
            self._worker.wait(5000)
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._worker.isRunning():
            self._worker.wait(5000)
        super().closeEvent(event)


class TrayApp(QObject):
    """SnapTrans 主控协调器：联动托盘、悬浮球、主控面板、向导、术语与截图管线。"""

    def __init__(
        self,
        app: QApplication,
        cfg: AppConfig,
        start_minimized: bool = False,
    ) -> None:
        super().__init__(app)
        self._app = app
        self._cfg = cfg

        self._ocr_engine = OcrEngine()
        self._offline_tr = OfflineNllbTranslator(
            model_dir=NLLB_LOCAL_DIR,
            device=cfg.compute_device,
        )
        self._deepseek_tr = DeepSeekTranslator()
        self._dictionary = OfflineDictionary(DICT_DB_PATH)
        self._mdx_dict = MdxDictionaryManager()
        self._glossary = GlossaryStore()
        self._history = HistoryStore()

        self._overlay = CaptureOverlay()
        self._overlay.captured.connect(self._on_captured)
        self._overlay.cancelled.connect(self._restore_ball_after_capture)

        self._result_win = ResultWindow(
            ocr_engine=self._ocr_engine,
            offline_tr=self._offline_tr,
            deepseek_tr=self._deepseek_tr,
            dictionary=self._dictionary,
            mdx_dict=self._mdx_dict,
            glossary=self._glossary,
            config=self._cfg,
        )
        self._result_win.translation_completed.connect(self._on_record_history)
        self._result_win.usage_recorded.connect(self._on_usage_recorded)

        self._control_win = ControlWindow(
            cfg=self._cfg,
            offline_tr=self._offline_tr,
            deepseek_tr=self._deepseek_tr,
            dictionary=self._dictionary,
            mdx_dict=self._mdx_dict,
            glossary=self._glossary,
        )
        self._control_win.refresh_history(self._history.items())
        self._control_win.capture_requested.connect(self._capture_from_panel)
        self._control_win.recapture_requested.connect(self.recapture_last)
        self._control_win.config_changed.connect(self._on_control_config_changed)
        self._control_win.hotkeys_updated.connect(self._on_hotkeys_updated)
        self._control_win.history_cleared.connect(self._on_history_cleared)
        self._control_win.manual_translated.connect(self._on_record_history)
        self._control_win.usage_recorded.connect(self._on_usage_recorded)
        self._control_win.reopen_onboarding_requested.connect(self._run_onboarding)
        self._control_win.hidden_to_tray.connect(self._on_hidden_to_tray)
        self._control_win.quit_requested.connect(self._app.quit)

        self._floating_ball = FloatingBall(self._cfg.floating_ball_pos)
        self._floating_ball.capture_requested.connect(self._capture_from_ball)
        self._floating_ball.recapture_requested.connect(self.recapture_last)
        self._floating_ball.open_panel_requested.connect(self.show_control_window)
        self._floating_ball.hide_ball_requested.connect(self._hide_floating_ball)
        self._floating_ball.quit_requested.connect(self._app.quit)
        self._floating_ball.position_changed.connect(self._on_ball_moved)
        if self._cfg.show_floating_ball:
            self._floating_ball.show()

        self._hotkeys = GlobalHotkeyManager(app, self)
        self._hotkeys.triggered.connect(self._on_hotkey)
        self._hotkeys.show_main_requested.connect(self.show_control_window)

        self._tray = QSystemTrayIcon(create_app_icon(), self)
        self._tray.setToolTip("SnapTrans 离线+精翻截图翻译\n单击截图 · 双击打开面板")
        self._tray.activated.connect(self._on_tray_activated)

        self._tray_click_timer = QTimer(self)
        self._tray_click_timer.setSingleShot(True)
        self._tray_click_timer.setInterval(220)
        self._tray_click_timer.timeout.connect(self.start_capture)

        self._act_recapture: Optional[QAction] = None
        self._act_capture: Optional[QAction] = None
        self._mode_actions: dict[str, QAction] = {}
        self._engine_actions: dict[str, QAction] = {}
        self._ocr_actions: dict[str, QAction] = {}
        self._device_actions: dict[str, QAction] = {}
        self._act_copy: Optional[QAction] = None
        self._act_ball: Optional[QAction] = None

        self._build_menu()
        self._register_hotkeys(notify_on_error=True)

        self._app.aboutToQuit.connect(self.cleanup)
        self._tray.show()

        if start_minimized:
            if self._cfg.show_startup_tip:
                self._tray.showMessage(
                    "SnapTrans 已在托盘待命",
                    f"按 {self._cfg.hotkey_capture} 框选松手即翻 · 双击托盘图标可打开主控面板",
                    QSystemTrayIcon.MessageIcon.Information,
                    3200,
                )
        else:
            if not self._cfg.onboarding_done:
                self._run_onboarding()
            self.show_control_window()

        threading.Thread(target=self._warmup, daemon=True).start()

    def _warmup(self) -> None:
        try:
            self._ocr_engine._get_engine(self._cfg.ocr_lang)
            if is_nllb_ready():
                self._offline_tr._ensure_loaded()
            self._mdx_dict.list_loaded()
            _log.info("后台预热完成 (ocr_lang=%s, device=%s)", self._cfg.ocr_lang, self._cfg.compute_device)
        except Exception as exc:  # noqa: BLE001
            _log.warning("后台预热失败: %s", exc, exc_info=True)

    def _run_onboarding(self) -> None:
        dlg = OnboardingDialog(self._cfg, parent=self._control_win if self._control_win.isVisible() else None)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            save_config(self._cfg)
            self._control_win.sync_from_config(self._cfg)
            self._sync_tray_menu()
        elif not self._cfg.onboarding_done:
            self._cfg.onboarding_done = True
            save_config(self._cfg)

    def _build_menu(self) -> None:
        menu = QMenu()

        act_panel = menu.addAction("打开主控面板")
        act_panel.triggered.connect(self.show_control_window)

        act_cap = menu.addAction(f"立即截图翻译 ({self._cfg.hotkey_capture})")
        act_cap.triggered.connect(self.start_capture)
        self._act_capture = act_cap

        self._act_recapture = menu.addAction(f"重翻上次区域 ({self._cfg.hotkey_recapture})")
        self._act_recapture.setEnabled(self._overlay.has_last_region())
        self._act_recapture.triggered.connect(self.recapture_last)

        menu.addSeparator()

        mode_menu = menu.addMenu("默认展示模式")
        mode_grp = QActionGroup(mode_menu)
        for key, label in (("card", "暗色悬浮卡片"), ("overlay", "原位覆盖贴图")):
            act = mode_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(self._cfg.default_display_mode == key)
            act.triggered.connect(lambda _=False, k=key: self._set_display_mode(k))
            mode_grp.addAction(act)
            self._mode_actions[key] = act

        eng_menu = menu.addMenu("默认翻译引擎")
        eng_grp = QActionGroup(eng_menu)
        for key, label in (
            ("offline", "纯离线 NLLB (配智能分流)"),
            ("deepseek", "DeepSeek 专业精翻"),
        ):
            act = eng_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(self._cfg.default_engine == key)
            act.triggered.connect(lambda _=False, k=key: self._set_engine(k))
            eng_grp.addAction(act)
            self._engine_actions[key] = act

        ocr_menu = menu.addMenu("OCR 识别语种")
        ocr_grp = QActionGroup(ocr_menu)
        for key, label in (
            ("auto", "中英混合 / 自动 (内置)"),
            ("ja", "日文加强 (按需离线模型)"),
            ("ko", "韩文加强 (按需离线模型)"),
        ):
            act = ocr_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(self._cfg.ocr_lang == key)
            act.triggered.connect(lambda _=False, k=key: self._set_ocr_lang(k))
            ocr_grp.addAction(act)
            self._ocr_actions[key] = act

        dev_menu = menu.addMenu("离线模型推理设备")
        dev_grp = QActionGroup(dev_menu)
        for key, label in (("cpu", "CPU INT8 (零显存占用)"), ("cuda", "GPU CUDA (极速)")):
            act = dev_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(self._cfg.compute_device == key)
            act.triggered.connect(lambda _=False, k=key: self._set_device(k))
            dev_grp.addAction(act)
            self._device_actions[key] = act

        self._act_copy = menu.addAction("译完自动复制到剪贴板")
        self._act_copy.setCheckable(True)
        self._act_copy.setChecked(self._cfg.auto_copy)
        self._act_copy.triggered.connect(self._toggle_auto_copy)

        self._act_ball = menu.addAction("显示桌面悬浮球")
        self._act_ball.setCheckable(True)
        self._act_ball.setChecked(self._cfg.show_floating_ball)
        self._act_ball.triggered.connect(self._toggle_floating_ball)

        menu.addSeparator()
        act_quit = menu.addAction("彻底退出 SnapTrans")
        act_quit.triggered.connect(self._app.quit)

        self._tray.setContextMenu(menu)

    def _sync_tray_menu(self) -> None:
        if self._cfg.default_display_mode in self._mode_actions:
            self._mode_actions[self._cfg.default_display_mode].setChecked(True)
        if self._cfg.default_engine in self._engine_actions:
            self._engine_actions[self._cfg.default_engine].setChecked(True)
        if self._cfg.ocr_lang in self._ocr_actions:
            self._ocr_actions[self._cfg.ocr_lang].setChecked(True)
        if self._cfg.compute_device in self._device_actions:
            self._device_actions[self._cfg.compute_device].setChecked(True)
        if self._act_copy is not None:
            self._act_copy.setChecked(self._cfg.auto_copy)
        if self._act_ball is not None:
            self._act_ball.setChecked(self._cfg.show_floating_ball)
        if self._act_capture is not None:
            self._act_capture.setText(f"立即截图翻译 ({self._cfg.hotkey_capture})")
        if self._act_recapture is not None:
            self._act_recapture.setText(f"重翻上次区域 ({self._cfg.hotkey_recapture})")

    def _register_hotkeys(self, notify_on_error: bool = False) -> None:
        errs = []
        ok1, msg1 = self._hotkeys.register("capture", self._cfg.hotkey_capture)
        if not ok1:
            errs.append(msg1)
        ok2, msg2 = self._hotkeys.register("recapture", self._cfg.hotkey_recapture)
        if not ok2:
            errs.append(msg2)

        if errs:
            msg = "；".join(errs)
            _log.warning("全局快捷键注册冲突: %s", msg)
            self._control_win.set_hotkey_status(f"冲突提示: {msg}", is_error=True)
            if notify_on_error:
                self._tray.showMessage(
                    "快捷键注册提醒",
                    msg,
                    QSystemTrayIcon.MessageIcon.Warning,
                    4000,
                )
        else:
            self._control_win.set_hotkey_status(
                f"全局监听中: {self._cfg.hotkey_capture} 截图 · {self._cfg.hotkey_recapture} 重翻",
                is_error=False,
            )

    def _on_tray_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._tray_click_timer.stop()
            self.show_control_window()
        elif reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._tray_click_timer.start()

    def _on_hotkey(self, name: str) -> None:
        if name == "capture":
            self.start_capture()
        elif name == "recapture":
            self.recapture_last()

    def show_control_window(self) -> None:
        self._control_win.sync_from_config(self._cfg)
        self._control_win.showNormal()
        self._control_win.raise_()
        self._control_win.activateWindow()

    def _capture_from_panel(self) -> None:
        self._control_win.hide()
        if self._floating_ball.isVisible():
            self._floating_ball.hide()
        QTimer.singleShot(180, self.start_capture)

    def _capture_from_ball(self) -> None:
        if self._floating_ball.isVisible():
            self._floating_ball.hide()
        QTimer.singleShot(60, self.start_capture)

    def _restore_ball_after_capture(self) -> None:
        if self._cfg.show_floating_ball and not self._floating_ball.isVisible():
            self._floating_ball.show()

    def start_capture(self) -> None:
        if self._result_win.isVisible() and not self._result_win.is_pinned:
            self._result_win.hide()
        if self._floating_ball.isVisible():
            self._floating_ball.hide()
        self._overlay.start_capture()

    def recapture_last(self) -> None:
        payload = self._overlay.recapture_last()
        if payload is None:
            self.start_capture()
            return
        self._on_captured(payload)

    def _on_captured(self, payload) -> None:
        self._restore_ball_after_capture()
        has_last = self._overlay.has_last_region()
        if self._act_recapture is not None:
            self._act_recapture.setEnabled(has_last)
        self._control_win.set_recapture_enabled(has_last)
        self._floating_ball.set_has_last_region(has_last)
        self._result_win.translate_capture(payload, self._cfg)

    def _on_record_history(self, source: str, translation: str, engine_label: str) -> None:
        items = self._history.add(source, translation, engine_label)
        self._control_win.refresh_history(items)

    def _on_usage_recorded(self, p_tok: int, c_tok: int, cost_cny: float) -> None:
        self._cfg.total_prompt_tokens += max(0, int(p_tok))
        self._cfg.total_completion_tokens += max(0, int(c_tok))
        self._cfg.total_estimated_cny += max(0.0, float(cost_cny))
        save_config(self._cfg)
        self._control_win._refresh_usage_label()

    def _on_history_cleared(self) -> None:
        self._history.clear()
        self._control_win.refresh_history([])

    def _on_hidden_to_tray(self) -> None:
        if not self._cfg.notified_hide_tip:
            self._cfg.notified_hide_tip = True
            save_config(self._cfg)
            self._tray.showMessage(
                "SnapTrans 已收到后台待命",
                f"按 {self._cfg.hotkey_capture} 随时截图翻译，双击托盘图标可重新打开控制面板",
                QSystemTrayIcon.MessageIcon.Information,
                3500,
            )

    def _on_control_config_changed(self) -> None:
        save_config(self._cfg)
        self._apply_device_if_needed()
        self._sync_ball_visibility()
        self._sync_tray_menu()

    def _on_hotkeys_updated(self, cap_spec: str, recap_spec: str) -> None:
        self._cfg.hotkey_capture = cap_spec
        self._cfg.hotkey_recapture = recap_spec
        save_config(self._cfg)
        self._sync_tray_menu()
        self._register_hotkeys(notify_on_error=True)

    def _apply_device_if_needed(self) -> None:
        if self._offline_tr.device != self._cfg.compute_device:
            self._offline_tr = OfflineNllbTranslator(
                model_dir=NLLB_LOCAL_DIR,
                device=self._cfg.compute_device,
            )
            self._result_win._offline_tr = self._offline_tr
            self._control_win.set_offline_translator(self._offline_tr)

    def _sync_ball_visibility(self) -> None:
        if self._cfg.show_floating_ball:
            self._floating_ball.show()
            self._floating_ball.raise_()
        else:
            self._floating_ball.hide()

    def _hide_floating_ball(self) -> None:
        self._cfg.show_floating_ball = False
        save_config(self._cfg)
        self._sync_ball_visibility()
        self._sync_tray_menu()
        self._control_win.sync_from_config(self._cfg)

    def _toggle_floating_ball(self, checked: bool) -> None:
        self._cfg.show_floating_ball = bool(checked)
        save_config(self._cfg)
        self._sync_ball_visibility()
        self._control_win.sync_from_config(self._cfg)

    def _on_ball_moved(self, x: int, y: int) -> None:
        self._cfg.floating_ball_pos = [int(x), int(y)]
        save_config(self._cfg)

    def _set_display_mode(self, mode: str) -> None:
        self._cfg.default_display_mode = mode  # type: ignore[assignment]
        save_config(self._cfg)
        self._control_win.sync_from_config(self._cfg)

    def _set_engine(self, engine: str) -> None:
        self._cfg.default_engine = engine  # type: ignore[assignment]
        save_config(self._cfg)
        self._control_win.sync_from_config(self._cfg)

    def _set_ocr_lang(self, lang: str) -> None:
        self._cfg.ocr_lang = lang  # type: ignore[assignment]
        save_config(self._cfg)
        self._control_win.sync_from_config(self._cfg)

    def _set_device(self, device: str) -> None:
        self._cfg.compute_device = device  # type: ignore[assignment]
        save_config(self._cfg)
        self._apply_device_if_needed()
        self._control_win.sync_from_config(self._cfg)

    def _toggle_auto_copy(self, checked: bool) -> None:
        self._cfg.auto_copy = bool(checked)
        save_config(self._cfg)
        self._control_win.sync_from_config(self._cfg)

    def cleanup(self) -> None:
        _log.info("开始清理并退出 SnapTrans")
        self._result_win.wait_workers()
        self._control_win.wait_workers()
        self._overlay.hide()
        self._result_win.hide()
        self._control_win.hide()
        self._floating_ball.hide()
        self._hotkeys.unregister_all()
        self._dictionary.close()
        self._tray.hide()
        _log.info("SnapTrans 清理完成")


def ensure_models_interactive() -> bool:
    if is_nllb_ready() and is_dictionary_ready():
        return True
    answer = QMessageBox.question(
        None,
        "下载离线资源",
        "首次使用需要联网下载 NLLB 翻译模型和 ECDICT 词典，约数百 MB。\n"
        "NLLB 模型仅限非商业使用，请先阅读 THIRD_PARTY_NOTICES.md。\n"
        "现在下载缺少的资源吗？",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    if answer != QMessageBox.StandardButton.Yes:
        return False
    dlg = ModelInitDialog()
    return dlg.exec() == QDialog.DialogCode.Accepted
