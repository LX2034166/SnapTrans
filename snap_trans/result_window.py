"""双模译文结果窗：悬浮卡片 (含流式精翻/词典/MDX/术语提示) + 原位覆盖贴图。"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from dataclasses import dataclass
from typing import List, Optional, Tuple

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QThread, Signal
from PySide6.QtGui import QGuiApplication, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .capture_overlay import CapturePayload
from .config import AppConfig
from .dictionary import DictEntry, OfflineDictionary, is_single_english_word
from .glossary import GlossaryEntry, GlossaryStore
from .logger import get_logger
from .mdx_dictionary import MdxDictionaryManager, MdxEntry
from .ocr_engine import OcrBlock, OcrEngine, OcrResult
from .overlay_renderer import render_inplace_overlay
from .translator import (
    DeepSeekTranslator,
    OfflineNllbTranslator,
    classify_complexity,
)
from .worker_utils import WorkerTracker

_log = get_logger("result")


@dataclass
class TranslationBundle:
    ocr: OcrResult
    dict_entry: Optional[DictEntry]
    mdx_entries: List[MdxEntry]
    glossary_hits: List[GlossaryEntry]
    translated_paragraphs: List[str]
    box_translations: List[str]
    display_translation: str
    overlay_pixmap: Optional[QPixmap]
    engine_label: str
    elapsed_ms: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cny: float = 0.0
    error: str = ""


class _TranslateWorker(QThread):
    partial_text = Signal(int, str)
    finished_bundle = Signal(int, object)

    def __init__(
        self,
        job_id: int,
        payload: CapturePayload,
        ocr_engine: OcrEngine,
        offline_tr: OfflineNllbTranslator,
        deepseek_tr: DeepSeekTranslator,
        dictionary: OfflineDictionary,
        mdx_dict: MdxDictionaryManager,
        glossary: GlossaryStore,
        config: AppConfig,
        engine_override: Optional[str],
        review_mode: bool,
        need_overlay: bool,
        timeout_sec: float = 45.0,
    ) -> None:
        super().__init__()
        self.job_id = job_id
        self.payload = payload
        self.ocr_engine = ocr_engine
        self.offline_tr = offline_tr
        self.deepseek_tr = deepseek_tr
        self.dictionary = dictionary
        self.mdx_dict = mdx_dict
        self.glossary = glossary
        self.config = config
        self.engine_override = engine_override
        self.review_mode = review_mode
        self.need_overlay = need_overlay
        self.timeout_sec = timeout_sec

    def _choose_engine(self, text: str) -> Tuple[str, str]:
        if self.engine_override is not None:
            return self.engine_override, ""
        if self.config.default_engine == "deepseek":
            if self.config.api_key.strip():
                return "deepseek", "默认精翻"
            return "offline", "未配Key切离线"
        # 默认 offline 时：若开启智能分级路由且有 Key，则按难度自动分流
        if self.config.smart_routing and self.config.api_key.strip():
            is_complex, reason = classify_complexity(text)
            if is_complex:
                return "deepseek", f"智能分流({reason})"
            return "offline", f"智能分流({reason})"
        return "offline", ""

    def _execute(self) -> TranslationBundle:
        t0 = time.perf_counter()
        ocr_res = self.ocr_engine.extract(self.payload.image_rgb, lang=self.config.ocr_lang)
        if not ocr_res.blocks:
            return TranslationBundle(
                ocr=ocr_res,
                dict_entry=None,
                mdx_entries=[],
                glossary_hits=[],
                translated_paragraphs=[],
                box_translations=[],
                display_translation="未在选区内识别到清晰文字，可尝试放大框选或切换 OCR 语种。",
                overlay_pixmap=None,
                engine_label="离线 OCR",
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
            )

        glossary_hits = self.glossary.match_terms(ocr_res.merged_text)

        # 单词词典模式（ECDICT + 用户挂载的 MDX 专业词典）
        word = is_single_english_word(ocr_res.merged_text)
        if word and self.engine_override in (None, "offline"):
            dict_entry = self.dictionary.lookup(word)
            mdx_entries = self.mdx_dict.lookup(word)
            if dict_entry is not None or mdx_entries:
                sections: List[str] = []
                if dict_entry is not None and dict_entry.translation:
                    sections.append(dict_entry.translation)
                for me in mdx_entries:
                    sections.append(f"【{me.dict_name}】\n{me.definition}")
                display_text = "\n\n".join(sections).strip()
                label = "本地词典 + MDX" if mdx_entries else "本地离线词典"

                box_trans: List[str] = []
                if self.need_overlay:
                    first_meaning = display_text.splitlines()[0] if display_text else word
                    box_trans = [first_meaning] * len(ocr_res.blocks)
                return TranslationBundle(
                    ocr=ocr_res,
                    dict_entry=dict_entry,
                    mdx_entries=mdx_entries,
                    glossary_hits=glossary_hits,
                    translated_paragraphs=[display_text],
                    box_translations=box_trans,
                    display_translation=display_text,
                    overlay_pixmap=None,
                    engine_label=label,
                    elapsed_ms=int((time.perf_counter() - t0) * 1000),
                )

        chosen_engine, route_note = self._choose_engine(ocr_res.merged_text)
        para_trans: List[str] = []
        box_trans: List[str] = []
        engine_label = "纯离线 NLLB"
        error_msg = ""
        p_tok = 0
        c_tok = 0
        cost_cny = 0.0

        if chosen_engine == "deepseek":
            engine_label = f"DeepSeek 精翻 · {route_note}" if route_note else "DeepSeek 精翻"
            try:
                streamed_text, p_tok, c_tok = self.deepseek_tr.translate_stream(
                    text=ocr_res.merged_text,
                    api_key=self.config.api_key,
                    base_url=self.config.api_base_url,
                    model=self.config.api_model,
                    user_profile=self.config.user_profile,
                    review_mode=self.review_mode,
                    glossary_hits=glossary_hits,
                    on_delta=lambda partial: self.partial_text.emit(self.job_id, partial),
                )
                cost_cny = DeepSeekTranslator.estimate_cny(p_tok, c_tok)
                para_trans = [streamed_text] if streamed_text else []
                if self.need_overlay:
                    box_trans = self.offline_tr.translate_texts([b.text for b in ocr_res.blocks])
            except Exception:  # 不记录远端返回的错误正文
                _log.warning("截图在线精翻异常，回退离线 NLLB")
                error_msg = "精翻不可用，已自动切回纯离线"
                engine_label = "纯离线 NLLB (兜底)"
                para_trans = self.offline_tr.translate_paragraphs(ocr_res.paragraphs)
                if self.need_overlay:
                    box_trans = self.offline_tr.translate_texts([b.text for b in ocr_res.blocks])
        else:
            engine_label = f"纯离线 NLLB · {route_note}" if route_note else "纯离线 NLLB"
            para_trans = self.offline_tr.translate_paragraphs(ocr_res.paragraphs)
            if self.need_overlay:
                box_trans = self.offline_tr.translate_texts([b.text for b in ocr_res.blocks])

        display_text = "\n\n".join(p for p in para_trans if p).strip()
        if not display_text:
            display_text = "（未能生成有效译文）"

        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return TranslationBundle(
            ocr=ocr_res,
            dict_entry=None,
            mdx_entries=[],
            glossary_hits=glossary_hits,
            translated_paragraphs=para_trans,
            box_translations=box_trans,
            display_translation=display_text,
            overlay_pixmap=None,
            engine_label=engine_label,
            elapsed_ms=elapsed_ms,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            estimated_cny=cost_cny,
            error=error_msg,
        )

    def run(self) -> None:
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            fut = pool.submit(self._execute)
            bundle = fut.result(timeout=self.timeout_sec)
        except FuturesTimeout:
            _log.warning("截图翻译任务超时 (job_id=%s, timeout=%.1fs)", self.job_id, self.timeout_sec)
            bundle = TranslationBundle(
                ocr=OcrResult(blocks=[], paragraphs=[], raw_text="", merged_text=""),
                dict_entry=None,
                mdx_entries=[],
                glossary_hits=[],
                translated_paragraphs=[],
                box_translations=[],
                display_translation="翻译处理超时，请重试或缩小框选范围。",
                overlay_pixmap=None,
                engine_label="超时熔断",
                elapsed_ms=int(self.timeout_sec * 1000),
                error="timeout",
            )
        except Exception as exc:  # noqa: BLE001
            _log.exception("截图翻译任务执行异常 (job_id=%s)", self.job_id)
            bundle = TranslationBundle(
                ocr=OcrResult(blocks=[], paragraphs=[], raw_text="", merged_text=""),
                dict_entry=None,
                mdx_entries=[],
                glossary_hits=[],
                translated_paragraphs=[],
                box_translations=[],
                display_translation=f"翻译出错: {exc}",
                overlay_pixmap=None,
                engine_label="异常",
                elapsed_ms=0,
                error=str(exc),
            )
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        self.finished_bundle.emit(self.job_id, bundle)


class _OverlayRenderWorker(QThread):
    finished_overlay = Signal(int, list)

    def __init__(
        self,
        job_id: int,
        blocks: List[OcrBlock],
        offline_tr: OfflineNllbTranslator,
    ) -> None:
        super().__init__()
        self.job_id = job_id
        self.blocks = blocks
        self.offline_tr = offline_tr

    def run(self) -> None:
        texts = [b.text for b in self.blocks]
        box_trans = self.offline_tr.translate_texts(texts)
        self.finished_overlay.emit(self.job_id, box_trans)


_CARD_QSS = """
QFrame#CardFrame {
    background-color: #161622;
    border: 1px solid #323250;
    border-radius: 12px;
}
QFrame#OverlayFrame {
    background-color: #12121B;
    border: 1px solid #8B7CF8;
    border-radius: 6px;
}
QFrame#MiniToolbar {
    background-color: rgba(20, 20, 32, 232);
    border: 1px solid #3A3A5C;
    border-radius: 14px;
}
QLabel#HeaderTitle {
    color: #9D96C8;
    font-size: 12px;
    font-weight: 600;
}
QLabel#MetaBadge {
    color: #B4A9FF;
    background-color: #252240;
    border-radius: 6px;
    padding: 2px 7px;
    font-size: 11px;
}
QLabel#PhoneticLabel {
    color: #9F9AC0;
    font-size: 13px;
}
QLabel#GlossaryStrip {
    color: #9CE4BE;
    background-color: #1A2B24;
    border: 1px solid #2A4B3D;
    border-radius: 6px;
    padding: 4px 8px;
    font-size: 11px;
}
QLabel#TransBody {
    color: #F0F0F8;
    font-size: 15px;
    line-height: 1.5;
}
QLabel#SourceBody {
    color: #9898B8;
    font-size: 12px;
}
QPushButton {
    background-color: #232336;
    color: #DEDEF0;
    border: 1px solid #343452;
    border-radius: 7px;
    padding: 4px 8px;
    font-size: 11px;
}
QPushButton:hover {
    background-color: #2F2D4A;
    border-color: #6B5EE0;
}
QPushButton:checked {
    background-color: #4B3FA8;
    border-color: #8B7CF8;
    color: #FFFFFF;
}
QPushButton#CloseBtn {
    background-color: transparent;
    border: none;
    color: #9090B0;
    font-size: 14px;
    padding: 2px 6px;
}
QPushButton#CloseBtn:hover {
    color: #FF788A;
    background-color: #2A1D28;
}
QScrollArea {
    background: transparent;
    border: none;
}
"""


class ResultWindow(QWidget):
    """翻译结果浮窗，支持离线词典/MDX、DeepSeek 流式精翻与审校、原位贴图和钉屏。"""

    translation_completed = Signal(str, str, str)
    usage_recorded = Signal(int, int, float)

    def __init__(
        self,
        ocr_engine: OcrEngine,
        offline_tr: OfflineNllbTranslator,
        deepseek_tr: DeepSeekTranslator,
        dictionary: OfflineDictionary,
        mdx_dict: MdxDictionaryManager,
        glossary: GlossaryStore,
        config: AppConfig,
    ) -> None:
        super().__init__(None)
        self._ocr_engine = ocr_engine
        self._offline_tr = offline_tr
        self._deepseek_tr = deepseek_tr
        self._dictionary = dictionary
        self._mdx_dict = mdx_dict
        self._glossary = glossary
        self._config = config

        self._job_seq = 0
        self._worker_tracker = WorkerTracker(self)
        self._active_worker: Optional[_TranslateWorker] = None
        self._overlay_worker: Optional[_OverlayRenderWorker] = None
        self._payload: Optional[CapturePayload] = None
        self._bundle: Optional[TranslationBundle] = None

        self._mode: str = config.default_display_mode
        self._engine_override: Optional[str] = None
        self._review_mode: bool = config.review_mode
        self._pinned: bool = False
        self._source_expanded: bool = False
        self._drag_offset: Optional[QPoint] = None

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet(_CARD_QSS)

        self._init_ui()
        self._init_shortcuts()

    def _init_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        self._stack = QStackedWidget(self)
        root.addWidget(self._stack)

        # ---- Page 0: 暗色悬浮卡片 ----
        self._card_frame = QFrame()
        self._card_frame.setObjectName("CardFrame")
        card_layout = QVBoxLayout(self._card_frame)
        card_layout.setContentsMargins(14, 10, 14, 12)
        card_layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(5)
        self._title_lbl = QLabel("SnapTrans")
        self._title_lbl.setObjectName("HeaderTitle")
        self._meta_lbl = QLabel("准备就绪")
        self._meta_lbl.setObjectName("MetaBadge")
        header.addWidget(self._title_lbl)
        header.addWidget(self._meta_lbl)
        header.addStretch(1)

        self._btn_overlay = QPushButton("原位贴图")
        self._btn_overlay.setToolTip("快捷键 Tab")
        self._btn_overlay.clicked.connect(self.toggle_mode)

        self._btn_offline = QPushButton("离线")
        self._btn_offline.setCheckable(True)
        self._btn_offline.clicked.connect(lambda: self.switch_engine("offline"))

        self._btn_deepseek = QPushButton("DeepSeek")
        self._btn_deepseek.setCheckable(True)
        self._btn_deepseek.clicked.connect(lambda: self.switch_engine("deepseek"))


        self._btn_review = QPushButton("审校")
        self._btn_review.setCheckable(True)
        self._btn_review.setToolTip("直译对照 + 意译润色 + 译点拆解")
        self._btn_review.clicked.connect(self.toggle_review_mode)

        self._btn_copy = QPushButton("复制")
        self._btn_copy.clicked.connect(self.copy_translation)

        self._btn_pin = QPushButton("钉住")
        self._btn_pin.setCheckable(True)
        self._btn_pin.setToolTip("快捷键 P")
        self._btn_pin.clicked.connect(self.toggle_pin)

        self._btn_close = QPushButton("✕")
        self._btn_close.setObjectName("CloseBtn")
        self._btn_close.clicked.connect(self.hide)

        for b in (
            self._btn_overlay,
            self._btn_offline,
            self._btn_deepseek,
            self._btn_review,
            self._btn_copy,
            self._btn_pin,
            self._btn_close,
        ):
            header.addWidget(b)
        card_layout.addLayout(header)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll_body = QWidget()
        scroll_body.setStyleSheet("background: transparent;")
        body_layout = QVBoxLayout(scroll_body)
        body_layout.setContentsMargins(0, 2, 4, 2)
        body_layout.setSpacing(6)

        self._phonetic_lbl = QLabel("")
        self._phonetic_lbl.setObjectName("PhoneticLabel")
        self._phonetic_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._phonetic_lbl.hide()

        self._trans_lbl = QLabel("正在识别与翻译...")
        self._trans_lbl.setObjectName("TransBody")
        self._trans_lbl.setWordWrap(True)
        self._trans_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self._glossary_lbl = QLabel("")
        self._glossary_lbl.setObjectName("GlossaryStrip")
        self._glossary_lbl.setWordWrap(True)
        self._glossary_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._glossary_lbl.hide()

        self._src_toggle_btn = QPushButton("▸ 原文")
        self._src_toggle_btn.setStyleSheet(
            "text-align: left; border: none; background: transparent; color: #8B7CF8; padding: 2px 0;"
        )
        self._src_toggle_btn.clicked.connect(self._toggle_source)

        self._src_lbl = QLabel("")
        self._src_lbl.setObjectName("SourceBody")
        self._src_lbl.setWordWrap(True)
        self._src_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._src_lbl.hide()

        body_layout.addWidget(self._phonetic_lbl)
        body_layout.addWidget(self._trans_lbl)
        body_layout.addWidget(self._glossary_lbl)
        body_layout.addWidget(self._src_toggle_btn)
        body_layout.addWidget(self._src_lbl)
        body_layout.addStretch(1)

        scroll.setWidget(scroll_body)
        card_layout.addWidget(scroll)
        self._stack.addWidget(self._card_frame)

        # ---- Page 1: 原位覆盖贴图 ----
        self._overlay_frame = QFrame()
        self._overlay_frame.setObjectName("OverlayFrame")
        ov_layout = QVBoxLayout(self._overlay_frame)
        ov_layout.setContentsMargins(2, 2, 2, 2)
        ov_layout.setSpacing(4)

        self._mini_bar = QFrame()
        self._mini_bar.setObjectName("MiniToolbar")
        mb_layout = QHBoxLayout(self._mini_bar)
        mb_layout.setContentsMargins(8, 4, 8, 4)
        mb_layout.setSpacing(6)
        self._ov_btn_card = QPushButton("切回卡片 (Tab)")
        self._ov_btn_card.clicked.connect(self.toggle_mode)
        self._ov_btn_copy = QPushButton("复制")
        self._ov_btn_copy.clicked.connect(self.copy_translation)
        self._ov_btn_pin = QPushButton("钉住 (P)")
        self._ov_btn_pin.setCheckable(True)
        self._ov_btn_pin.clicked.connect(self.toggle_pin)
        self._ov_btn_close = QPushButton("✕")
        self._ov_btn_close.setObjectName("CloseBtn")
        self._ov_btn_close.clicked.connect(self.hide)
        for b in (self._ov_btn_card, self._ov_btn_copy, self._ov_btn_pin, self._ov_btn_close):
            mb_layout.addWidget(b)

        self._overlay_img_lbl = QLabel()
        self._overlay_img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._overlay_img_lbl.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )

        ov_layout.addWidget(self._mini_bar, alignment=Qt.AlignmentFlag.AlignRight)
        ov_layout.addWidget(self._overlay_img_lbl)
        self._stack.addWidget(self._overlay_frame)

    def _init_shortcuts(self) -> None:
        QShortcut(QKeySequence(Qt.Key.Key_Tab), self, activated=self.toggle_mode)
        QShortcut(QKeySequence("P"), self, activated=self.toggle_pin)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self.hide)
        QShortcut(QKeySequence(QKeySequence.StandardKey.Copy), self, activated=self._smart_copy)

    @property
    def is_pinned(self) -> bool:
        return self._pinned

    @property
    def display_mode(self) -> str:
        return self._mode

    def translate_capture(self, payload: CapturePayload, config: AppConfig) -> None:
        self._config = config
        self._payload = payload
        self._bundle = None
        self._mode = config.default_display_mode
        self._engine_override = None
        self._review_mode = config.review_mode
        self._pinned = False
        self._source_expanded = False
        self._sync_toggle_buttons()

        self._phonetic_lbl.hide()
        self._glossary_lbl.hide()
        self._src_lbl.hide()
        self._src_toggle_btn.setText("▸ 原文")
        self._btn_copy.setText("复制")
        self._ov_btn_copy.setText("复制")
        self._meta_lbl.setText("识别中...")
        self._trans_lbl.setText("正在识别文字并分流翻译...")

        self._apply_mode_geometry(initial=True)
        self.show()
        self.raise_()
        self.activateWindow()

        self._start_worker()

    def _start_worker(self) -> None:
        if self._payload is None:
            return
        self._job_seq += 1
        job_id = self._job_seq
        worker = _TranslateWorker(
            job_id=job_id,
            payload=self._payload,
            ocr_engine=self._ocr_engine,
            offline_tr=self._offline_tr,
            deepseek_tr=self._deepseek_tr,
            dictionary=self._dictionary,
            mdx_dict=self._mdx_dict,
            glossary=self._glossary,
            config=self._config,
            engine_override=self._engine_override,
            review_mode=self._review_mode,
            need_overlay=(self._mode == "overlay"),
        )
        worker.partial_text.connect(self._on_partial_text)
        worker.finished_bundle.connect(self._on_bundle_ready)
        self._worker_tracker.track(worker)
        self._active_worker = worker
        worker.start()

    def wait_workers(self, timeout_ms: int = 5000) -> None:
        self._worker_tracker.wait_all(timeout_ms)

    def _on_partial_text(self, job_id: int, partial: str) -> None:
        if job_id != self._job_seq:
            return
        self._meta_lbl.setText("DeepSeek 流式精翻中...")
        self._trans_lbl.setText(partial)
        self._apply_mode_geometry(initial=False)

    def _on_bundle_ready(self, job_id: int, bundle: TranslationBundle) -> None:
        if job_id != self._job_seq:
            return
        if bundle.overlay_pixmap is None and self._payload is not None:
            if bundle.box_translations and bundle.ocr.blocks:
                bundle.overlay_pixmap = render_inplace_overlay(
                    self._payload.pixmap,
                    bundle.ocr.blocks,
                    bundle.box_translations,
                    dpr=self._payload.dpr,
                )
            elif not bundle.ocr.blocks:
                bundle.overlay_pixmap = self._payload.pixmap
        self._bundle = bundle
        self._render_bundle()
        if bundle.prompt_tokens > 0 or bundle.completion_tokens > 0:
            self.usage_recorded.emit(
                bundle.prompt_tokens, bundle.completion_tokens, bundle.estimated_cny
            )
        if bundle.ocr.merged_text and bundle.display_translation and not bundle.error:
            self.translation_completed.emit(
                bundle.ocr.merged_text,
                bundle.display_translation,
                bundle.engine_label,
            )
            if self._config.auto_copy:
                QApplication.clipboard().setText(bundle.display_translation)

    def _render_bundle(self) -> None:
        if self._bundle is None:
            return
        b = self._bundle
        self._meta_lbl.setText(f"{b.engine_label} · {b.elapsed_ms}ms")

        if "DeepSeek" in b.engine_label:
            self._btn_deepseek.setChecked(True)
            self._btn_offline.setChecked(False)
        else:
            self._btn_offline.setChecked(True)
            self._btn_deepseek.setChecked(False)

        if b.dict_entry is not None:
            parts = []
            if b.dict_entry.phonetic:
                parts.append(f"/{b.dict_entry.phonetic}/")
            if b.dict_entry.lemma:
                parts.append(f"原型: {b.dict_entry.lemma}")
            if b.dict_entry.formatted_tags:
                parts.append(" · ".join(b.dict_entry.formatted_tags[:4]))
            self._title_lbl.setText(b.dict_entry.word)
            if parts:
                self._phonetic_lbl.setText("   ".join(parts))
                self._phonetic_lbl.show()
            else:
                self._phonetic_lbl.hide()
        else:
            self._title_lbl.setText("SnapTrans")
            self._phonetic_lbl.hide()

        body = b.display_translation
        if b.error and b.error != "timeout":
            body = f"{body}\n\n[提示] {b.error}"
        self._trans_lbl.setText(body)

        if b.glossary_hits:
            terms_str = "；".join(f"{g.source} → {g.target}" for g in b.glossary_hits)
            self._glossary_lbl.setText(f"📌 术语对齐参考：{terms_str}")
            self._glossary_lbl.show()
        else:
            self._glossary_lbl.hide()

        self._src_lbl.setText(b.ocr.merged_text or "")

        if b.overlay_pixmap is not None:
            self._overlay_img_lbl.setPixmap(b.overlay_pixmap)

        self._apply_mode_geometry(initial=False)

    def _apply_mode_geometry(self, initial: bool = False) -> None:
        if self._payload is None:
            return
        g_rect = self._payload.global_rect
        screen = QGuiApplication.screenAt(g_rect.center()) or QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)

        if self._mode == "overlay":
            self._stack.setCurrentIndex(1)
            bar_h = 36
            target_w = max(260, g_rect.width() + 4)
            target_h = max(80, g_rect.height() + bar_h + 8)
            x = max(avail.left() + 4, min(g_rect.left() - 2, avail.right() - target_w - 4))
            y = max(avail.top() + 4, min(g_rect.top() - bar_h - 4, avail.bottom() - target_h - 4))
            self.setGeometry(x, y, target_w, target_h)
            return

        self._stack.setCurrentIndex(0)
        card_w = max(480, min(640, g_rect.width() + 160))
        if initial:
            card_h = 210
        else:
            self._card_frame.adjustSize()
            extra_h = 100
            if self._phonetic_lbl.isVisible():
                extra_h += 26
            if self._glossary_lbl.isVisible():
                extra_h += self._glossary_lbl.sizeHint().height() + 8
            if self._source_expanded:
                extra_h += min(140, self._src_lbl.sizeHint().height() + 12)
            hint_h = self._trans_lbl.sizeHint().height() + extra_h
            card_h = max(180, min(520, hint_h))

        x = max(avail.left() + 10, min(g_rect.left(), avail.right() - card_w - 10))
        y = g_rect.bottom() + 10
        if y + card_h > avail.bottom() - 10:
            above = g_rect.top() - card_h - 10
            y = (
                above
                if above >= avail.top() + 10
                else max(avail.top() + 10, avail.bottom() - card_h - 10)
            )
        self.setGeometry(x, y, card_w, card_h)

    def _sync_toggle_buttons(self) -> None:
        self._btn_pin.setChecked(self._pinned)
        self._ov_btn_pin.setChecked(self._pinned)
        self._btn_pin.setText("已钉住" if self._pinned else "钉住")
        self._ov_btn_pin.setText("已钉住 (P)" if self._pinned else "钉住 (P)")
        self._btn_review.setChecked(self._review_mode)

        eff = self._engine_override or self._config.default_engine
        self._btn_offline.setChecked(eff == "offline")
        self._btn_deepseek.setChecked(eff == "deepseek")

    def toggle_mode(self) -> None:
        self._mode = "overlay" if self._mode == "card" else "card"
        if (
            self._mode == "overlay"
            and self._bundle is not None
            and self._bundle.overlay_pixmap is None
        ):
            if self._payload is not None:
                self._overlay_img_lbl.setPixmap(self._payload.pixmap)
                if self._bundle.ocr.blocks:
                    self._meta_lbl.setText("正在生成原位贴图...")
                    worker = _OverlayRenderWorker(
                        job_id=self._job_seq,
                        blocks=self._bundle.ocr.blocks,
                        offline_tr=self._offline_tr,
                    )
                    worker.finished_overlay.connect(self._on_overlay_ready)
                    self._worker_tracker.track(worker)
                    self._overlay_worker = worker
                    worker.start()
        self._apply_mode_geometry(initial=False)

    def _on_overlay_ready(self, job_id: int, box_trans: list) -> None:
        if job_id != self._job_seq or self._bundle is None or self._payload is None:
            return
        pix = render_inplace_overlay(
            self._payload.pixmap,
            self._bundle.ocr.blocks,
            box_trans,
            dpr=self._payload.dpr,
        )
        self._bundle.box_translations = box_trans
        self._bundle.overlay_pixmap = pix
        self._overlay_img_lbl.setPixmap(pix)
        self._meta_lbl.setText(f"{self._bundle.engine_label} · {self._bundle.elapsed_ms}ms")

    def toggle_pin(self) -> None:
        self._pinned = not self._pinned
        self._sync_toggle_buttons()

    def switch_engine(self, engine_name: str) -> None:
        self._engine_override = engine_name
        self._sync_toggle_buttons()
        self._meta_lbl.setText("切换引擎重翻中...")
        self._start_worker()

    def toggle_review_mode(self) -> None:
        self._review_mode = not self._review_mode
        if self._review_mode:
            self._engine_override = "deepseek"
        self._sync_toggle_buttons()
        self._meta_lbl.setText("切换审校模式重翻中...")
        self._start_worker()

    def copy_translation(self) -> None:
        if self._bundle and self._bundle.display_translation:
            QApplication.clipboard().setText(self._bundle.display_translation)
            self._btn_copy.setText("已复制 ✓")
            self._ov_btn_copy.setText("已复制 ✓")

    def _smart_copy(self) -> None:
        for lbl in (self._trans_lbl, self._src_lbl, self._phonetic_lbl):
            selected = lbl.selectedText()
            if selected:
                QApplication.clipboard().setText(selected)
                self._btn_copy.setText("已复制 ✓")
                return
        self.copy_translation()

    def _toggle_source(self) -> None:
        self._source_expanded = not self._source_expanded
        self._src_toggle_btn.setText("▾ 原文" if self._source_expanded else "▸ 原文")
        self._src_lbl.setVisible(self._source_expanded)
        self._apply_mode_geometry(initial=False)

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.Type.ActivationChange and not self.isActiveWindow():
            if not self._pinned and self.isVisible():
                self.hide()
        super().changeEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_offset = None
        super().mouseReleaseEvent(event)
