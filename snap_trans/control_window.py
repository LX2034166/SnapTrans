"""SnapTrans 可视化主控面板：日常控制、专业精翻/API 配置、术语表与 MDX 词典管理。"""

from __future__ import annotations

import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from pathlib import Path
from typing import Callable, List, Optional

from PySide6.QtCore import QSignalBlocker, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeyEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .config import AppConfig, valid_service_url
from .dictionary import OfflineDictionary, is_single_english_word
from .glossary import GlossaryStore, write_glossary_template
from .history import HistoryItem
from .hotkey import parse_hotkey
from .logger import get_logger
from .mdx_dictionary import MdxDictionaryManager
from .model_manager import is_dictionary_ready, is_nllb_ready
from .shortcut_helper import (
    create_app_icon,
    create_desktop_shortcut,
    is_autostart_enabled,
    render_brand_pixmap,
    set_autostart_enabled,
)
from .translator import (
    PROFILE_LABELS,
    PROVIDER_PRESETS,
    DeepSeekTranslator,
    OfflineNllbTranslator,
    classify_complexity,
)
from .worker_utils import WorkerTracker

_log = get_logger("control")

_DASHBOARD_QSS = """
QWidget#ControlWindow {
    background-color: #13131F;
    color: #EAEAF5;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
}
QFrame#TopBar, QFrame#SectionCard {
    background-color: #1B1B2C;
    border: 1px solid #2B2B45;
    border-radius: 12px;
}
QTabWidget::pane {
    background-color: #1B1B2C;
    border: 1px solid #2B2B45;
    border-radius: 10px;
    padding: 6px;
}
QTabBar::tab {
    background-color: #161624;
    color: #9A9AB8;
    border: 1px solid #2A2A42;
    border-bottom: none;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    padding: 6px 12px;
    margin-right: 4px;
    font-size: 12px;
}
QTabBar::tab:selected {
    background-color: #2A264A;
    color: #FFFFFF;
    border-color: #6B5EE0;
    font-weight: 600;
}
QLabel {
    color: #E2E2F3;
}
QLabel#AppTitle {
    color: #F4F3FF;
    font-size: 16px;
    font-weight: 700;
}
QLabel#StatusPill {
    background-color: #20322A;
    color: #7EE0A8;
    border: 1px solid #2D5240;
    border-radius: 8px;
    padding: 3px 9px;
    font-size: 11px;
    font-weight: 600;
}
QLabel#SectionTitle {
    color: #C4BCFF;
    font-size: 13px;
    font-weight: 700;
}
QLabel#SubHint {
    color: #8E8EAD;
    font-size: 11px;
}
QPushButton {
    background-color: #25253B;
    color: #E6E6F4;
    border: 1px solid #383858;
    border-radius: 8px;
    padding: 5px 11px;
    font-size: 12px;
}
QPushButton:hover {
    background-color: #302E4F;
    border-color: #7466E8;
}
QPushButton#PrimaryBtn {
    background-color: #6B5CE7;
    border-color: #8B7CF8;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton#PrimaryBtn:hover {
    background-color: #7D6FF2;
}
QPushButton#QuitBtn {
    background-color: #351D27;
    border-color: #6E3245;
    color: #FF9BA8;
    font-weight: 600;
}
QPushButton#QuitBtn:hover {
    background-color: #4D2432;
    border-color: #D45068;
}
QPushButton#HotkeyBtn {
    background-color: #161626;
    border: 1px solid #44426C;
    color: #D9D3FF;
    font-weight: 600;
    text-align: center;
    min-width: 140px;
}
QPushButton#HotkeyBtn:checked {
    background-color: #3A2F7A;
    border-color: #9D90FF;
    color: #FFFFFF;
}
QPushButton#EngineTabBtn:checked {
    background-color: #6B5CE7;
    border-color: #8B7CF8;
    color: #FFFFFF;
    font-weight: 600;
}
QSplitter::handle {
    background-color: #232338;
    border-radius: 3px;
}
QSplitter::handle:hover {
    background-color: #6B5EE0;
}
QPlainTextEdit, QListWidget, QComboBox, QLineEdit {
    background-color: #141421;
    color: #ECECF8;
    border: 1px solid #2F2F4C;
    border-radius: 8px;
    padding: 5px 7px;
    font-size: 12px;
}
QListWidget::item {
    padding: 5px 8px;
    border-bottom: 1px solid #222238;
    border-radius: 4px;
}
QListWidget::item:selected {
    background-color: #2E2958;
    color: #FFFFFF;
}
QComboBox::drop-down {
    border: none;
    width: 20px;
}
QCheckBox {
    color: #DFDFEF;
    spacing: 7px;
    font-size: 12px;
}
"""

_QT_SPECIAL_KEYS = {
    Qt.Key.Key_Space: "Space",
    Qt.Key.Key_Tab: "Tab",
    Qt.Key.Key_Return: "Enter",
    Qt.Key.Key_Enter: "Enter",
    Qt.Key.Key_Insert: "Insert",
    Qt.Key.Key_Delete: "Delete",
    Qt.Key.Key_Home: "Home",
    Qt.Key.Key_End: "End",
    Qt.Key.Key_PageUp: "PageUp",
    Qt.Key.Key_PageDown: "PageDown",
    Qt.Key.Key_Up: "Up",
    Qt.Key.Key_Down: "Down",
    Qt.Key.Key_Left: "Left",
    Qt.Key.Key_Right: "Right",
    Qt.Key.Key_QuoteLeft: "`",
    Qt.Key.Key_Minus: "-",
    Qt.Key.Key_Equal: "=",
    Qt.Key.Key_BracketLeft: "[",
    Qt.Key.Key_BracketRight: "]",
    Qt.Key.Key_Semicolon: ";",
    Qt.Key.Key_Apostrophe: "'",
    Qt.Key.Key_Comma: ",",
    Qt.Key.Key_Period: ".",
    Qt.Key.Key_Slash: "/",
    Qt.Key.Key_Backslash: "\\",
}

_MODIFIER_KEYS = {
    Qt.Key.Key_Control,
    Qt.Key.Key_Shift,
    Qt.Key.Key_Alt,
    Qt.Key.Key_AltGr,
    Qt.Key.Key_Meta,
}


def format_key_event(event: QKeyEvent) -> Optional[str]:
    key = event.key()
    if key in _MODIFIER_KEYS or key == Qt.Key.Key_unknown:
        return None

    mods = event.modifiers()
    parts: List[str] = []
    if mods & Qt.KeyboardModifier.ControlModifier:
        parts.append("Ctrl")
    if mods & Qt.KeyboardModifier.AltModifier:
        parts.append("Alt")
    if mods & Qt.KeyboardModifier.ShiftModifier:
        parts.append("Shift")
    if mods & Qt.KeyboardModifier.MetaModifier:
        parts.append("Win")

    key_name: Optional[str] = None
    if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
        key_name = chr(ord("A") + (key - Qt.Key.Key_A))
    elif Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
        key_name = chr(ord("0") + (key - Qt.Key.Key_0))
    elif Qt.Key.Key_F1 <= key <= Qt.Key.Key_F12:
        key_name = f"F{1 + (key - Qt.Key.Key_F1)}"
    elif key in _QT_SPECIAL_KEYS:
        key_name = _QT_SPECIAL_KEYS[key]

    if not key_name:
        return None
    if not parts and not key_name.startswith("F"):
        return None

    spec = "+".join([*parts, key_name])
    return spec if parse_hotkey(spec) is not None else None


class HotkeyRecorderButton(QPushButton):
    hotkey_changed = Signal(str)

    def __init__(self, initial_spec: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(initial_spec, parent)
        self.setObjectName("HotkeyBtn")
        self.setCheckable(True)
        self._spec = initial_spec
        self.clicked.connect(self._on_clicked)

    def spec(self) -> str:
        return self._spec

    def set_spec(self, spec: str) -> None:
        self._spec = spec
        self.setChecked(False)
        self.setText(spec)

    def _on_clicked(self, checked: bool) -> None:
        if checked:
            self.setText("请按下组合键... (Esc 取消)")
            self.setFocus(Qt.FocusReason.MouseFocusReason)
        else:
            self.setText(self._spec)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if not self.isChecked():
            super().keyPressEvent(event)
            return

        if event.key() == Qt.Key.Key_Escape:
            self.set_spec(self._spec)
            event.accept()
            return

        spec = format_key_event(event)
        if spec:
            self.set_spec(spec)
            self.hotkey_changed.emit(spec)
        event.accept()

    def focusOutEvent(self, event) -> None:  # noqa: N802
        if self.isChecked():
            self.set_spec(self._spec)
        super().focusOutEvent(event)


class _ApiTestWorker(QThread):
    done = Signal(bool, str)

    def __init__(self, key: str, base_url: str, model: str) -> None:
        super().__init__()
        self.key = key
        self.base_url = base_url
        self.model = model

    def run(self) -> None:
        ok, msg = DeepSeekTranslator().test_connection(
            self.key, self.base_url, self.model
        )
        self.done.emit(ok, msg)


class _TextTranslateWorker(QThread):
    partial_text = Signal(int, str)
    finished_text = Signal(int, str, str, str, int, str, int, int, float)

    def __init__(
        self,
        job_id: int,
        text: str,
        engine_mode: str,
        offline_tr: OfflineNllbTranslator,
        deepseek_tr: DeepSeekTranslator,
        dictionary: OfflineDictionary,
        mdx_dict: MdxDictionaryManager,
        glossary: GlossaryStore,
        cfg: AppConfig,
        timeout_sec: float = 40.0,
    ) -> None:
        super().__init__()
        self.job_id = job_id
        self.text = text
        self.engine_mode = engine_mode
        self.offline_tr = offline_tr
        self.deepseek_tr = deepseek_tr
        self.dictionary = dictionary
        self.mdx_dict = mdx_dict
        self.glossary = glossary
        self.cfg = cfg
        self.timeout_sec = timeout_sec

    def _execute(self) -> tuple[str, str, int, str, int, int, float]:
        t0 = time.perf_counter()
        raw = self.text.strip()
        if not raw:
            return "", "就绪", 0, "", 0, 0, 0.0

        hits = self.glossary.match_terms(raw)
        hits_footer = (
            ("\n\n📌 术语对齐参考：" + "；".join(f"{g.source} → {g.target}" for g in hits))
            if hits
            else ""
        )

        # 单词查询（ECDICT + MDX）
        word = is_single_english_word(raw)
        if word and self.engine_mode in ("auto", "offline"):
            entry = self.dictionary.lookup(word)
            mdx_entries = self.mdx_dict.lookup(word)
            if entry is not None or mdx_entries:
                sections: List[str] = []
                if entry is not None:
                    head = []
                    if entry.phonetic:
                        head.append(f"/{entry.phonetic}/")
                    if entry.lemma:
                        head.append(f"原型: {entry.lemma}")
                    if entry.formatted_tags:
                        head.append(" · ".join(entry.formatted_tags[:4]))
                    ec_body = (
                        f"{'   '.join(head)}\n{entry.translation}"
                        if head
                        else entry.translation
                    )
                    sections.append(ec_body.strip())
                for me in mdx_entries:
                    sections.append(f"【{me.dict_name}】\n{me.definition}")
                body = "\n\n".join(sections).strip() + hits_footer
                lbl = "本地词典 + MDX" if mdx_entries else "本地离线词典"
                return body, lbl, int((time.perf_counter() - t0) * 1000), "", 0, 0, 0.0

        effective_mode = self.engine_mode
        route_note = ""
        if effective_mode == "auto":
            if self.cfg.smart_routing and self.cfg.api_key.strip():
                is_complex, reason = classify_complexity(raw)
                effective_mode = "deepseek" if is_complex else "offline"
                route_note = f"智能分流({reason})"
            elif self.cfg.default_engine == "deepseek" and self.cfg.api_key.strip():
                effective_mode = "deepseek"
            else:
                effective_mode = "offline"

        if effective_mode == "deepseek":
            try:
                res_txt, p_tok, c_tok = self.deepseek_tr.translate_stream(
                    text=raw,
                    api_key=self.cfg.api_key,
                    base_url=self.cfg.api_base_url,
                    model=self.cfg.api_model,
                    user_profile=self.cfg.user_profile,
                    review_mode=self.cfg.review_mode,
                    glossary_hits=hits,
                    on_delta=lambda partial: self.partial_text.emit(self.job_id, partial),
                )
                cost = DeepSeekTranslator.estimate_cny(p_tok, c_tok)
                lbl = f"DeepSeek 精翻 · {route_note}" if route_note else "DeepSeek 精翻"
                return (
                    res_txt + hits_footer,
                    lbl,
                    int((time.perf_counter() - t0) * 1000),
                    "",
                    p_tok,
                    c_tok,
                    cost,
                )
            except Exception:  # 在线异常中可能包含敏感请求信息
                _log.warning("面板在线精翻异常，回退离线 NLLB")
                paras = [p.strip() for p in raw.splitlines() if p.strip()]
                out = self.offline_tr.translate_paragraphs(paras)
                return (
                    "\n\n".join(out).strip() + hits_footer,
                    "纯离线 NLLB (兜底)",
                    int((time.perf_counter() - t0) * 1000),
                    "精翻不可用，已自动切回离线",
                    0,
                    0,
                    0.0,
                )

        paras = [p.strip() for p in raw.splitlines() if p.strip()]
        out = self.offline_tr.translate_paragraphs(paras)
        lbl = f"纯离线 NLLB · {route_note}" if route_note else "纯离线 NLLB"
        return (
            "\n\n".join(out).strip() + hits_footer,
            lbl,
            int((time.perf_counter() - t0) * 1000),
            "",
            0,
            0,
            0.0,
        )

    def run(self) -> None:
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            fut = pool.submit(self._execute)
            trans, label, ms, err, pt, ct, cost = fut.result(timeout=self.timeout_sec)
        except FuturesTimeout:
            _log.warning("面板文本翻译超时 (job_id=%s, timeout=%.1fs)", self.job_id, self.timeout_sec)
            trans, label, ms, err, pt, ct, cost = (
                "翻译超时，请缩短文本后重试。",
                "超时熔断",
                int(self.timeout_sec * 1000),
                "timeout",
                0,
                0,
                0.0,
            )
        except Exception as exc:  # noqa: BLE001
            _log.exception("面板文本翻译异常 (job_id=%s)", self.job_id)
            trans, label, ms, err, pt, ct, cost = (
                f"翻译失败: {exc}",
                "异常",
                0,
                str(exc),
                0,
                0,
                0.0,
            )
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        self.finished_text.emit(self.job_id, self.text, trans, label, ms, err, pt, ct, cost)


class ControlWindow(QWidget):
    """SnapTrans 主控面板：截图入口、查词/文本精翻、历史回看、专业配置、术语与 MDX 管理。"""

    capture_requested = Signal()
    recapture_requested = Signal()
    config_changed = Signal()
    hotkeys_updated = Signal(str, str)
    history_cleared = Signal()
    manual_translated = Signal(str, str, str)
    usage_recorded = Signal(int, int, float)
    reopen_onboarding_requested = Signal()
    hidden_to_tray = Signal()
    quit_requested = Signal()

    def __init__(
        self,
        cfg: AppConfig,
        offline_tr: OfflineNllbTranslator,
        deepseek_tr: DeepSeekTranslator,
        dictionary: OfflineDictionary,
        mdx_dict: MdxDictionaryManager,
        glossary: GlossaryStore,
        autostart_checker: Callable[[], bool] = is_autostart_enabled,
        autostart_setter: Callable[[bool], object] = set_autostart_enabled,
        desktop_shortcut_creator: Callable[[], object] = create_desktop_shortcut,
    ) -> None:
        super().__init__(None)
        self._cfg = cfg
        self._offline_tr = offline_tr
        self._deepseek_tr = deepseek_tr
        self._dictionary = dictionary
        self._mdx_dict = mdx_dict
        self._glossary = glossary
        self._autostart_checker = autostart_checker
        self._autostart_setter = autostart_setter
        self._desktop_shortcut_creator = desktop_shortcut_creator

        self._force_quit = False
        self._active_text_mode = "auto"
        self._text_job_seq = 0
        self._worker_tracker = WorkerTracker(self)
        self._text_worker: Optional[_TextTranslateWorker] = None
        self._api_test_worker: Optional[_ApiTestWorker] = None
        self._history_items: List[HistoryItem] = []

        self.setObjectName("ControlWindow")
        self.setWindowTitle("SnapTrans 专业离线+精翻控制中心")
        self.setWindowIcon(create_app_icon())
        self.resize(940, 640)
        self.setMinimumSize(780, 540)
        self.setStyleSheet(_DASHBOARD_QSS)

        self._init_ui()
        self.sync_from_config(self._cfg)
        self.refresh_glossary_list()
        self.refresh_mdx_list()

    def set_offline_translator(self, tr: OfflineNllbTranslator) -> None:
        self._offline_tr = tr

    def _init_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(12)

        # ---- 顶部栏 ----
        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(14, 10, 14, 10)
        top_layout.setSpacing(10)

        icon_lbl = QLabel()
        icon_lbl.setPixmap(render_brand_pixmap(36))
        top_layout.addWidget(icon_lbl)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_lbl = QLabel("SnapTrans 控制中心")
        title_lbl.setObjectName("AppTitle")
        self._model_status_lbl = QLabel()
        self._model_status_lbl.setObjectName("StatusPill")
        self._refresh_model_status()
        title_col.addWidget(title_lbl)
        title_col.addWidget(self._model_status_lbl, alignment=Qt.AlignmentFlag.AlignLeft)
        top_layout.addLayout(title_col)
        top_layout.addStretch(1)

        self._btn_capture = QPushButton("✂ 立即截图翻译")
        self._btn_capture.setObjectName("PrimaryBtn")
        self._btn_capture.clicked.connect(self.capture_requested.emit)

        self._btn_recapture = QPushButton("重翻上次")
        self._btn_recapture.setEnabled(False)
        self._btn_recapture.clicked.connect(self.recapture_requested.emit)

        self._btn_hide = QPushButton("— 隐藏到后台")
        self._btn_hide.clicked.connect(self.hide_to_background)

        self._btn_quit = QPushButton("⏻ 彻底退出")
        self._btn_quit.setObjectName("QuitBtn")
        self._btn_quit.clicked.connect(self.force_quit)

        for b in (self._btn_capture, self._btn_recapture, self._btn_hide, self._btn_quit):
            top_layout.addWidget(b)
        root.addWidget(top_bar)

        # ---- 双栏工作区 ----
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(8)

        # 左栏：快捷查词 / 精翻 + 最近历史
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(10)

        trans_card = QFrame()
        trans_card.setObjectName("SectionCard")
        tc_layout = QVBoxLayout(trans_card)
        tc_layout.setContentsMargins(12, 10, 12, 12)
        tc_layout.setSpacing(8)

        tc_head = QHBoxLayout()
        tc_title = QLabel("快捷查词 / 文本精翻")
        tc_title.setObjectName("SectionTitle")
        self._text_meta_lbl = QLabel("支持单词词典/MDX、术语对齐与智能分流 (Ctrl+Enter)")
        self._text_meta_lbl.setObjectName("SubHint")
        tc_head.addWidget(tc_title)
        tc_head.addStretch(1)
        tc_head.addWidget(self._text_meta_lbl)
        tc_layout.addLayout(tc_head)

        self._input_edit = QPlainTextEdit()
        self._input_edit.setPlaceholderText("输入或粘贴英文单词 / 长难句，按 Ctrl+Enter 自动分流翻译...")
        self._input_edit.setMaximumHeight(92)
        tc_layout.addWidget(self._input_edit)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self._mode_btn_group = QButtonGroup(self)
        self._mode_btn_group.setExclusive(True)

        self._btn_tr_auto = QPushButton("智能翻译")
        self._btn_tr_offline = QPushButton("纯离线")
        self._btn_tr_deepseek = QPushButton("DeepSeek 精翻")

        self._mode_buttons: dict[str, QPushButton] = {
            "auto": self._btn_tr_auto,
            "offline": self._btn_tr_offline,
            "deepseek": self._btn_tr_deepseek,
        }
        for mode_key, btn in self._mode_buttons.items():
            btn.setObjectName("EngineTabBtn")
            btn.setCheckable(True)
            self._mode_btn_group.addButton(btn)
            btn.clicked.connect(lambda _=False, m=mode_key: self._select_text_mode(m))
        self._btn_tr_auto.setChecked(True)

        self._btn_copy_out = QPushButton("复制")
        self._btn_copy_out.clicked.connect(self._copy_output)

        self._btn_clear_in = QPushButton("清空")
        self._btn_clear_in.clicked.connect(self._clear_text_boxes)

        for b in (
            self._btn_tr_auto,
            self._btn_tr_offline,
            self._btn_tr_deepseek,
            self._btn_copy_out,
            self._btn_clear_in,
        ):
            btn_row.addWidget(b)
        btn_row.addStretch(1)
        tc_layout.addLayout(btn_row)

        self._output_edit = QPlainTextEdit()
        self._output_edit.setReadOnly(True)
        self._output_edit.setPlaceholderText("译文、词典/MDX 释义或审校拆解将显示在这里...")
        self._output_edit.setMaximumHeight(135)
        tc_layout.addWidget(self._output_edit)

        QShortcut(
            QKeySequence("Ctrl+Return"),
            self._input_edit,
            activated=lambda: self.translate_input(self._active_text_mode),
        )
        QShortcut(
            QKeySequence("Ctrl+Enter"),
            self._input_edit,
            activated=lambda: self.translate_input(self._active_text_mode),
        )
        left_layout.addWidget(trans_card)

        hist_card = QFrame()
        hist_card.setObjectName("SectionCard")
        hc_layout = QVBoxLayout(hist_card)
        hc_layout.setContentsMargins(12, 10, 12, 12)
        hc_layout.setSpacing(6)

        hc_head = QHBoxLayout()
        hc_title = QLabel("最近翻译历史（点击回填并查看）")
        hc_title.setObjectName("SectionTitle")
        self._btn_clear_hist = QPushButton("清空历史")
        self._btn_clear_hist.clicked.connect(self.history_cleared.emit)
        hc_head.addWidget(hc_title)
        hc_head.addStretch(1)
        hc_head.addWidget(self._btn_clear_hist)
        hc_layout.addLayout(hc_head)

        self._history_list = QListWidget()
        self._history_list.itemClicked.connect(self._on_history_clicked)
        hc_layout.addWidget(self._history_list)
        left_layout.addWidget(hist_card, stretch=1)

        # 右栏：三页签（日常与热键 / 专业精翻与 API / 术语表与 MDX 词库）
        right_tabs = QTabWidget()

        # ---- Tab 1: 日常与热键 ----
        tab_basic = QWidget()
        tb_layout = QVBoxLayout(tab_basic)
        tb_layout.setContentsMargins(8, 8, 8, 8)
        tb_layout.setSpacing(10)

        hk_title = QLabel("全局快捷键（点击按钮直接按下组合键）")
        hk_title.setObjectName("SectionTitle")
        tb_layout.addWidget(hk_title)

        hk_form = QFormLayout()
        hk_form.setSpacing(8)
        self._rec_capture = HotkeyRecorderButton(self._cfg.hotkey_capture)
        self._rec_recapture = HotkeyRecorderButton(self._cfg.hotkey_recapture)
        self._rec_capture.hotkey_changed.connect(self._on_hotkey_recorded)
        self._rec_recapture.hotkey_changed.connect(self._on_hotkey_recorded)
        hk_form.addRow("框选截图翻译:", self._rec_capture)
        hk_form.addRow("免画框重翻上次:", self._rec_recapture)
        tb_layout.addLayout(hk_form)

        self._hk_status_lbl = QLabel("快捷键全局监听中")
        self._hk_status_lbl.setObjectName("SubHint")
        tb_layout.addWidget(self._hk_status_lbl)

        cfg_title = QLabel("常规交互与显示")
        cfg_title.setObjectName("SectionTitle")
        tb_layout.addWidget(cfg_title)

        cfg_form = QFormLayout()
        cfg_form.setSpacing(8)
        self._cmb_mode = QComboBox()
        self._cmb_mode.addItem("暗色悬浮卡片 (推荐读文章)", "card")
        self._cmb_mode.addItem("原位覆盖贴图 (适合软件菜单)", "overlay")

        self._cmb_engine = QComboBox()
        self._cmb_engine.addItem("纯离线优先 (配智能分流)", "offline")
        self._cmb_engine.addItem("DeepSeek 精翻优先", "deepseek")

        self._cmb_ocr = QComboBox()
        self._cmb_ocr.addItem("中英混合 / 自动 (内置)", "auto")
        self._cmb_ocr.addItem("日文加强 (按需离线模型)", "ja")
        self._cmb_ocr.addItem("韩文加强 (按需离线模型)", "ko")

        self._cmb_device = QComboBox()
        self._cmb_device.addItem("CPU INT8 (零显存占用)", "cpu")
        self._cmb_device.addItem("GPU CUDA (极速)", "cuda")

        cfg_form.addRow("默认展示:", self._cmb_mode)
        cfg_form.addRow("默认引擎:", self._cmb_engine)
        cfg_form.addRow("OCR 语种:", self._cmb_ocr)
        cfg_form.addRow("推理设备:", self._cmb_device)
        tb_layout.addLayout(cfg_form)

        self._chk_auto_copy = QCheckBox("译完自动复制到剪贴板")
        self._chk_floating_ball = QCheckBox("开启桌面边缘迷你悬浮球（左键点击截图）")
        self._chk_close_quits = QCheckBox("点击右上角 × 直接彻底退出程序")
        tb_layout.addWidget(self._chk_auto_copy)
        tb_layout.addWidget(self._chk_floating_ball)
        tb_layout.addWidget(self._chk_close_quits)

        sys_row = QHBoxLayout()
        self._btn_desktop_lnk = QPushButton("生成桌面快捷方式")
        self._btn_desktop_lnk.clicked.connect(self._on_create_desktop_shortcut)
        sys_row.addWidget(self._btn_desktop_lnk)
        tb_layout.addLayout(sys_row)

        self._chk_autostart = QCheckBox("开机自动静默启动到托盘")
        self._chk_autostart.clicked.connect(self._on_autostart_clicked)
        tb_layout.addWidget(self._chk_autostart)
        tb_layout.addStretch(1)
        right_tabs.addTab(tab_basic, "日常与热键")

        # ---- Tab 2: 专业精翻 / API ----
        tab_pro = QWidget()
        tp_layout = QVBoxLayout(tab_pro)
        tp_layout.setContentsMargins(8, 8, 8, 8)
        tp_layout.setSpacing(10)

        pro_title = QLabel("翻译专业工作流")
        pro_title.setObjectName("SectionTitle")
        tp_layout.addWidget(pro_title)

        pro_form = QFormLayout()
        pro_form.setSpacing(8)
        self._cmb_profile = QComboBox()
        for pk, plbl in PROFILE_LABELS.items():
            self._cmb_profile.addItem(plbl, pk)
        pro_form.addRow("默认身份/文体:", self._cmb_profile)
        tp_layout.addLayout(pro_form)

        self._chk_smart_route = QCheckBox("智能分流（将长难句及命中术语发送给所选服务商，可能产生费用）")
        self._chk_review_mode = QCheckBox("审校模式（同时输出意译润色 + 直译对照 + 一句话译点拆解）")
        tp_layout.addWidget(self._chk_smart_route)
        tp_layout.addWidget(self._chk_review_mode)

        api_title = QLabel("精翻大模型接口 (BYOK)")
        api_title.setObjectName("SectionTitle")
        tp_layout.addWidget(api_title)

        api_form = QFormLayout()
        api_form.setSpacing(8)
        self._cmb_provider = QComboBox()
        for pk, (plbl, _u, _m) in PROVIDER_PRESETS.items():
            self._cmb_provider.addItem(plbl, pk)

        key_row = QHBoxLayout()
        self._api_key_edit = QLineEdit()
        self._api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._api_key_edit.setPlaceholderText("仅保存在本机 settings.json，留空可离线使用")
        self._btn_api_eye = QPushButton("显示")
        self._btn_api_eye.setCheckable(True)
        self._btn_api_eye.toggled.connect(
            lambda show: (
                self._api_key_edit.setEchoMode(
                    QLineEdit.EchoMode.Normal if show else QLineEdit.EchoMode.Password
                ),
                self._btn_api_eye.setText("隐藏" if show else "显示"),
            )
        )
        key_row.addWidget(self._api_key_edit, stretch=1)
        key_row.addWidget(self._btn_api_eye)

        self._api_url_edit = QLineEdit()
        self._api_url_edit.textEdited.connect(lambda _: self._api_key_edit.clear())
        self._api_model_edit = QLineEdit()

        api_form.addRow("服务商预设:", self._cmb_provider)
        api_form.addRow("API Key:", key_row)
        api_form.addRow("Base URL:", self._api_url_edit)
        api_form.addRow("模型名:", self._api_model_edit)
        tp_layout.addLayout(api_form)

        api_btns = QHBoxLayout()
        self._btn_save_api = QPushButton("保存配置")
        self._btn_save_api.setObjectName("PrimaryBtn")
        self._btn_save_api.clicked.connect(self._on_save_api_settings)

        self._btn_test_api = QPushButton("测试连接")
        self._btn_test_api.clicked.connect(self._on_test_api)

        self._btn_portal = QPushButton("申请 Key")
        self._btn_portal.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl("https://platform.deepseek.com"))
        )

        api_btns.addWidget(self._btn_save_api)
        api_btns.addWidget(self._btn_test_api)
        api_btns.addWidget(self._btn_portal)
        api_btns.addStretch(1)
        tp_layout.addLayout(api_btns)

        self._api_status_lbl = QLabel("")
        self._api_status_lbl.setObjectName("SubHint")
        tp_layout.addWidget(self._api_status_lbl)

        cost_row = QHBoxLayout()
        self._cost_lbl = QLabel("累计估算花费: ¥0.0000")
        self._cost_lbl.setObjectName("SubHint")
        btn_reset_cost = QPushButton("清零统计")
        btn_reset_cost.clicked.connect(self._on_reset_usage)
        btn_wizard = QPushButton("重开新手向导")
        btn_wizard.clicked.connect(self.reopen_onboarding_requested.emit)
        cost_row.addWidget(self._cost_lbl)
        cost_row.addStretch(1)
        cost_row.addWidget(btn_reset_cost)
        cost_row.addWidget(btn_wizard)
        tp_layout.addLayout(cost_row)
        tp_layout.addStretch(1)
        right_tabs.addTab(tab_pro, "专业精翻 / API")

        # ---- Tab 3: 术语表 & MDX 词库 ----
        tab_lex = QWidget()
        tl_layout = QVBoxLayout(tab_lex)
        tl_layout.setContentsMargins(8, 8, 8, 8)
        tl_layout.setSpacing(8)

        gl_head = QHBoxLayout()
        self._glossary_title_lbl = QLabel("个人术语表 (0 条)")
        self._glossary_title_lbl.setObjectName("SectionTitle")
        btn_imp_gl = QPushButton("导入 CSV / Excel")
        btn_imp_gl.clicked.connect(self._on_import_glossary)
        btn_tpl_gl = QPushButton("导出模板")
        btn_tpl_gl.clicked.connect(self._on_export_glossary_template)
        btn_clr_gl = QPushButton("清空")
        btn_clr_gl.clicked.connect(self._on_clear_glossary)
        gl_head.addWidget(self._glossary_title_lbl)
        gl_head.addStretch(1)
        gl_head.addWidget(btn_imp_gl)
        gl_head.addWidget(btn_tpl_gl)
        gl_head.addWidget(btn_clr_gl)
        tl_layout.addLayout(gl_head)

        add_row = QHBoxLayout()
        self._gl_src_edit = QLineEdit()
        self._gl_src_edit.setPlaceholderText("英文术语 (如 ablation study)")
        self._gl_tgt_edit = QLineEdit()
        self._gl_tgt_edit.setPlaceholderText("指定中文译法 (如 消融实验)")
        btn_add_gl = QPushButton("添加")
        btn_add_gl.clicked.connect(self._on_add_glossary_term)
        add_row.addWidget(self._gl_src_edit, stretch=1)
        add_row.addWidget(self._gl_tgt_edit, stretch=1)
        add_row.addWidget(btn_add_gl)
        tl_layout.addLayout(add_row)

        self._glossary_list = QListWidget()
        self._glossary_list.setMaximumHeight(165)
        tl_layout.addWidget(self._glossary_list)

        mdx_head = QHBoxLayout()
        mdx_title = QLabel("MDX 权威专业词典扩展槽")
        mdx_title.setObjectName("SectionTitle")
        btn_open_dicts = QPushButton("打开 dicts 文件夹")
        btn_open_dicts.clicked.connect(self._on_open_dicts_dir)
        btn_rescan_mdx = QPushButton("重新扫描词典")
        btn_rescan_mdx.clicked.connect(self._on_rescan_mdx)
        mdx_head.addWidget(mdx_title)
        mdx_head.addStretch(1)
        mdx_head.addWidget(btn_open_dicts)
        mdx_head.addWidget(btn_rescan_mdx)
        tl_layout.addLayout(mdx_head)

        mdx_hint = QLabel(
            "支持格式：标准 MDict (.mdx) 词典（如牛津高阶、朗文、柯林斯、专业词库）。"
            "把 .mdx 文件放进 dicts/ 目录点「重新扫描」即可离线查英英释义与例句。"
        )
        mdx_hint.setWordWrap(True)
        mdx_hint.setObjectName("SubHint")
        tl_layout.addWidget(mdx_hint)

        self._mdx_list = QListWidget()
        tl_layout.addWidget(self._mdx_list, stretch=1)
        right_tabs.addTab(tab_lex, "术语表 && MDX 词库")

        # 绑定信号
        for w in (
            self._cmb_mode,
            self._cmb_engine,
            self._cmb_ocr,
            self._cmb_device,
            self._cmb_profile,
        ):
            w.currentIndexChanged.connect(self._on_setting_edited)
        for chk in (
            self._chk_auto_copy,
            self._chk_floating_ball,
            self._chk_close_quits,
            self._chk_smart_route,
            self._chk_review_mode,
        ):
            chk.toggled.connect(self._on_setting_edited)
        self._cmb_provider.currentIndexChanged.connect(self._on_provider_changed)

        splitter.addWidget(left_widget)
        splitter.addWidget(right_tabs)
        splitter.setSizes([470, 440])
        root.addWidget(splitter, stretch=1)

    def _refresh_model_status(self) -> None:
        if is_nllb_ready() and is_dictionary_ready():
            self._model_status_lbl.setText("● 离线 NLLB + ECDICT 就绪 · 支持 DeepSeek 分流精翻")
        else:
            self._model_status_lbl.setText("○ 离线资源未就绪")

    def set_recapture_enabled(self, enabled: bool) -> None:
        self._btn_recapture.setEnabled(bool(enabled))

    def set_hotkey_status(self, message: str, is_error: bool = False) -> None:
        self._hk_status_lbl.setText(message)
        color = "#FF8B98" if is_error else "#8E8EAD"
        self._hk_status_lbl.setStyleSheet(f"color: {color}; font-size: 11px;")

    def sync_from_config(self, cfg: AppConfig, autostart: Optional[bool] = None) -> None:
        self._cfg = cfg
        widgets = (
            self._cmb_mode,
            self._cmb_engine,
            self._cmb_ocr,
            self._cmb_device,
            self._cmb_profile,
            self._cmb_provider,
            self._chk_auto_copy,
            self._chk_floating_ball,
            self._chk_close_quits,
            self._chk_smart_route,
            self._chk_review_mode,
            self._chk_autostart,
        )
        blockers = [QSignalBlocker(w) for w in widgets]
        try:
            self._rec_capture.set_spec(cfg.hotkey_capture)
            self._rec_recapture.set_spec(cfg.hotkey_recapture)
            self._select_combo_data(self._cmb_mode, cfg.default_display_mode)
            self._select_combo_data(self._cmb_engine, cfg.default_engine)
            self._select_combo_data(self._cmb_ocr, cfg.ocr_lang)
            self._select_combo_data(self._cmb_device, cfg.compute_device)
            self._select_combo_data(self._cmb_profile, cfg.user_profile)
            self._select_combo_data(self._cmb_provider, cfg.api_provider)
            self._chk_auto_copy.setChecked(cfg.auto_copy)
            self._chk_floating_ball.setChecked(cfg.show_floating_ball)
            self._chk_close_quits.setChecked(not cfg.close_to_tray)
            self._chk_smart_route.setChecked(cfg.smart_routing)
            self._chk_review_mode.setChecked(cfg.review_mode)

            self._api_key_edit.setText(cfg.api_key)
            self._api_url_edit.setText(cfg.api_base_url)
            self._api_model_edit.setText(cfg.api_model)
            self._refresh_usage_label()

            try:
                auto_flag = self._autostart_checker() if autostart is None else autostart
            except Exception:  # noqa: BLE001
                auto_flag = False
            self._chk_autostart.setChecked(bool(auto_flag))
        finally:
            del blockers

    def _refresh_usage_label(self) -> None:
        self._cost_lbl.setText(
            f"累计估算: ¥{self._cfg.total_estimated_cny:.4f} "
            f"(输入 {self._cfg.total_prompt_tokens} / 输出 {self._cfg.total_completion_tokens} tok)"
        )

    @staticmethod
    def _select_combo_data(combo: QComboBox, value: str) -> None:
        idx = combo.findData(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _on_setting_edited(self) -> None:
        self._cfg.default_display_mode = self._cmb_mode.currentData()
        self._cfg.default_engine = self._cmb_engine.currentData()
        self._cfg.ocr_lang = self._cmb_ocr.currentData()
        self._cfg.compute_device = self._cmb_device.currentData()
        self._cfg.user_profile = self._cmb_profile.currentData()
        self._cfg.auto_copy = self._chk_auto_copy.isChecked()
        self._cfg.show_floating_ball = self._chk_floating_ball.isChecked()
        self._cfg.close_to_tray = not self._chk_close_quits.isChecked()
        self._cfg.smart_routing = self._chk_smart_route.isChecked()
        self._cfg.review_mode = self._chk_review_mode.isChecked()
        self.config_changed.emit()

    def _on_provider_changed(self) -> None:
        pk = self._cmb_provider.currentData()
        self._api_key_edit.clear()
        if pk in PROVIDER_PRESETS and pk != "custom":
            _lbl, url, mod = PROVIDER_PRESETS[pk]
            self._api_url_edit.setText(url)
            self._api_model_edit.setText(mod)

    def _on_save_api_settings(self) -> None:
        if not valid_service_url(self._api_url_edit.text().strip()):
            self._api_status_lbl.setText("请填写 HTTPS 或本机回环地址，不要包含凭据和查询参数")
            return
        self._cfg.api_provider = self._cmb_provider.currentData()
        self._cfg.api_key = self._api_key_edit.text().strip()
        self._cfg.api_base_url = self._api_url_edit.text().strip() or "https://api.deepseek.com"
        self._cfg.api_model = self._api_model_edit.text().strip() or "deepseek-chat"
        self.config_changed.emit()
        self._api_status_lbl.setStyleSheet("color: #7EE0A8; font-size: 11px;")
        self._api_status_lbl.setText("✅ API 配置已保存")

    def _on_test_api(self) -> None:
        key = self._api_key_edit.text().strip()
        url = self._api_url_edit.text().strip() or "https://api.deepseek.com"
        mod = self._api_model_edit.text().strip() or "deepseek-chat"
        if not key:
            self._api_status_lbl.setStyleSheet("color: #FF8B98; font-size: 11px;")
            self._api_status_lbl.setText("⚠ 请先填写 API Key")
            return
        self._btn_test_api.setEnabled(False)
        self._api_status_lbl.setStyleSheet("color: #9A9AB8; font-size: 11px;")
        self._api_status_lbl.setText("正在测试连通性...")
        w = _ApiTestWorker(key, url, mod)
        w.done.connect(self._on_api_test_done)
        self._worker_tracker.track(w)
        self._api_test_worker = w
        w.start()

    def _on_api_test_done(self, ok: bool, msg: str) -> None:
        if not ok:
            _log.warning("API 连通性测试失败: %s", msg)
        self._btn_test_api.setEnabled(True)
        color = "#7EE0A8" if ok else "#FF8B98"
        self._api_status_lbl.setStyleSheet(f"color: {color}; font-size: 11px;")
        self._api_status_lbl.setText(f"{'✅' if ok else '❌'} {msg}")
        if ok:
            self._on_save_api_settings()

    def _on_reset_usage(self) -> None:
        self._cfg.total_prompt_tokens = 0
        self._cfg.total_completion_tokens = 0
        self._cfg.total_estimated_cny = 0.0
        self._refresh_usage_label()
        self.config_changed.emit()

    def _on_import_glossary(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "选择个人术语表",
            str(Path.home()),
            "术语表文件 (*.csv *.tsv *.txt *.xlsx)",
        )
        if not path_str:
            return
        try:
            added, total = self._glossary.import_file(Path(path_str))
            self.refresh_glossary_list()
            QMessageBox.information(
                self,
                "术语表导入成功",
                f"本次解析导入 {added} 条，当前术语库共 {total} 条。\n"
                "走 DeepSeek 精翻时将自动强制对齐；纯离线模式会在底部显示对齐提示。",
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导入失败", f"读取术语表出错：{exc}")

    def _on_export_glossary_template(self) -> None:
        dest, _ = QFileDialog.getSaveFileName(
            self,
            "保存术语表模板",
            str(Path.home() / "snap_trans_glossary_template.csv"),
            "CSV 表格 (*.csv)",
        )
        if not dest:
            return
        try:
            out = write_glossary_template(Path(dest))
            QMessageBox.information(self, "模板已生成", f"示例模板已保存到：\n{out}")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", f"{exc}")

    def _on_add_glossary_term(self) -> None:
        src = self._gl_src_edit.text().strip()
        tgt = self._gl_tgt_edit.text().strip()
        if not src or not tgt:
            return
        self._glossary.add_entry(src, tgt)
        self._gl_src_edit.clear()
        self._gl_tgt_edit.clear()
        self.refresh_glossary_list()

    def _on_clear_glossary(self) -> None:
        if not self._glossary.entries():
            return
        reply = QMessageBox.question(
            self,
            "确认清空",
            "确定要清空个人术语表吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._glossary.clear()
            self.refresh_glossary_list()

    def refresh_glossary_list(self) -> None:
        entries = self._glossary.entries()
        self._glossary_title_lbl.setText(f"个人术语表 ({len(entries)} 条)")
        self._glossary_list.clear()
        for e in entries[:150]:
            note = f"  ({e.note})" if e.note else ""
            self._glossary_list.addItem(f"{e.source}  →  {e.target}{note}")

    def _on_open_dicts_dir(self) -> None:
        self._mdx_dict.ensure_dicts_readme()
        try:
            subprocess.Popen(["explorer", str(self._mdx_dict.dicts_dir)])
        except Exception:  # noqa: BLE001
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._mdx_dict.dicts_dir)))

    def _on_rescan_mdx(self) -> None:
        loaded, errs = self._mdx_dict.rescan()
        self.refresh_mdx_list()
        if errs:
            QMessageBox.warning(
                self,
                "部分 MDX 词典加载失败",
                "\n".join(errs),
            )
        elif loaded:
            QMessageBox.information(
                self,
                "MDX 词典已挂载",
                f"成功加载 {len(loaded)} 本专业离线词典。",
            )

    def refresh_mdx_list(self) -> None:
        loaded, errs = self._mdx_dict.list_loaded()
        self._mdx_list.clear()
        if not loaded and not errs:
            self._mdx_list.addItem("暂未检测到 .mdx 文件（可点击上方「打开 dicts 文件夹」放入）")
            return
        for name, cnt in loaded:
            self._mdx_list.addItem(f"✅ {name}.mdx  （{cnt:,} 词条）")
        for err in errs:
            self._mdx_list.addItem(f"❌ 加载失败: {err}")

    def _on_hotkey_recorded(self, _spec: str) -> None:
        c1 = self._rec_capture.spec()
        c2 = self._rec_recapture.spec()
        if c1.upper() == c2.upper():
            QMessageBox.warning(self, "快捷键冲突", "两个快捷键不能相同，请换一个组合键。")
            self._rec_capture.set_spec(self._cfg.hotkey_capture)
            self._rec_recapture.set_spec(self._cfg.hotkey_recapture)
            return
        self.hotkeys_updated.emit(c1, c2)

    def _on_create_desktop_shortcut(self) -> None:
        try:
            lnk = self._desktop_shortcut_creator()
            QMessageBox.information(
                self,
                "快捷方式已生成",
                f"已为你把 SnapTrans 快捷方式放到桌面：\n{lnk}\n以后直接双击桌面图标就能打开控制中心。",
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "生成失败", f"创建桌面快捷方式失败：{exc}")

    def _on_autostart_clicked(self, checked: bool) -> None:
        action_txt = (
            "开启开机自动静默启动（写入 Windows 启动文件夹）"
            if checked
            else "关闭开机自动启动（移除启动文件夹快捷方式）"
        )
        reply = QMessageBox.question(
            self,
            "确认修改启动项",
            f"确定要{action_txt}吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            with QSignalBlocker(self._chk_autostart):
                self._chk_autostart.setChecked(not checked)
            return

        try:
            self._autostart_setter(checked)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "设置失败", f"更新开机启动项失败：{exc}")
            with QSignalBlocker(self._chk_autostart):
                self._chk_autostart.setChecked(not checked)

    def _select_text_mode(self, engine_mode: str) -> None:
        self._active_text_mode = engine_mode
        btn = self._mode_buttons.get(engine_mode)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        raw = self._input_edit.toPlainText().strip()
        if raw:
            self.translate_input(engine_mode)
        else:
            mode_names = {
                "auto": "智能翻译",
                "offline": "纯离线",
                "deepseek": "DeepSeek 精翻",
            }
            self._text_meta_lbl.setText(
                f"已切换为「{mode_names.get(engine_mode, engine_mode)}」· 输入文本后按 Ctrl+Enter 翻译"
            )

    def translate_input(self, engine_mode: str = "auto") -> None:
        self._active_text_mode = engine_mode
        btn = self._mode_buttons.get(engine_mode)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        raw = self._input_edit.toPlainText().strip()
        if not raw:
            return
        self._text_job_seq += 1
        job_id = self._text_job_seq
        self._text_meta_lbl.setText("正在处理...")
        worker = _TextTranslateWorker(
            job_id=job_id,
            text=raw,
            engine_mode=engine_mode,
            offline_tr=self._offline_tr,
            deepseek_tr=self._deepseek_tr,
            dictionary=self._dictionary,
            mdx_dict=self._mdx_dict,
            glossary=self._glossary,
            cfg=self._cfg,
        )
        worker.partial_text.connect(self._on_text_partial)
        worker.finished_text.connect(self._on_text_done)
        self._worker_tracker.track(worker)
        self._text_worker = worker
        worker.start()

    def _on_text_partial(self, job_id: int, partial: str) -> None:
        if job_id != self._text_job_seq:
            return
        self._text_meta_lbl.setText("DeepSeek 流式精翻中...")
        self._output_edit.setPlainText(partial)

    def _on_text_done(
        self,
        job_id: int,
        src: str,
        trans: str,
        label: str,
        ms: int,
        err: str,
        p_tok: int,
        c_tok: int,
        cost_cny: float,
    ) -> None:
        if job_id != self._text_job_seq:
            return
        self._text_meta_lbl.setText(f"{label} · {ms}ms")
        body = f"{trans}\n\n[提示] {err}" if (err and err != "timeout") else trans
        self._output_edit.setPlainText(body)
        if p_tok > 0 or c_tok > 0:
            self.usage_recorded.emit(p_tok, c_tok, cost_cny)
        if trans and not err:
            self.manual_translated.emit(src, trans, label)

    def _copy_output(self) -> None:
        txt = self._output_edit.toPlainText().strip()
        if txt:
            QApplication.clipboard().setText(txt)
            self._text_meta_lbl.setText("已复制到剪贴板 ✓")

    def _clear_text_boxes(self) -> None:
        self._input_edit.clear()
        self._output_edit.clear()
        self._text_meta_lbl.setText("支持单词词典/MDX、术语对齐与智能分流 (Ctrl+Enter)")

    def refresh_history(self, items: List[HistoryItem]) -> None:
        self._history_items = list(items)
        self._history_list.clear()
        for it in self._history_items:
            s_prev = it.source.replace("\n", " ")
            t_prev = it.translation.replace("\n", " ")
            if len(s_prev) > 36:
                s_prev = s_prev[:35] + "…"
            if len(t_prev) > 42:
                t_prev = t_prev[:41] + "…"
            row_text = f"[{it.timestamp}] {s_prev}  →  {t_prev}"
            list_item = QListWidgetItem(row_text)
            list_item.setToolTip(f"引擎: {it.engine}\n原文: {it.source}\n译文: {it.translation}")
            self._history_list.addItem(list_item)

    def _on_history_clicked(self, list_item: QListWidgetItem) -> None:
        row = self._history_list.row(list_item)
        if 0 <= row < len(self._history_items):
            it = self._history_items[row]
            self._input_edit.setPlainText(it.source)
            self._output_edit.setPlainText(it.translation)
            self._text_meta_lbl.setText(f"历史回看 · {it.engine} · {it.timestamp}")

    def hide_to_background(self) -> None:
        self.hide()
        self.hidden_to_tray.emit()

    def force_quit(self) -> None:
        self._force_quit = True
        self.quit_requested.emit()

    def wait_workers(self, timeout_ms: int = 5000) -> None:
        self._worker_tracker.wait_all(timeout_ms)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._force_quit or not self._cfg.close_to_tray:
            self.wait_workers()
            event.accept()
            self.quit_requested.emit()
            return
        event.ignore()
        self.hide_to_background()
