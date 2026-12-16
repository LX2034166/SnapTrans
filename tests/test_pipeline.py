"""SnapTrans 离线 OCR、词典、NLLB 翻译与原位贴图端到端测试。"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import QEvent, QRect, Qt
from PySide6.QtGui import QColor, QImage, QKeyEvent, QPixmap
from PySide6.QtWidgets import QApplication

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from snap_trans.capture_overlay import CapturePayload, qpixmap_to_rgb_ndarray
from snap_trans.config import AppConfig
from snap_trans.control_window import ControlWindow, format_key_event
from snap_trans.dictionary import OfflineDictionary, is_single_english_word
from snap_trans.floating_ball import FloatingBall
from snap_trans.glossary import GlossaryStore, write_glossary_template
from snap_trans.history import HistoryStore
from snap_trans.hotkey import parse_hotkey
from snap_trans.mdx_dictionary import MdxDictionaryManager
from snap_trans.model_manager import DICT_DB_PATH, NLLB_LOCAL_DIR, is_dictionary_ready, is_nllb_ready
from snap_trans.ocr_engine import OcrBlock, OcrEngine, merge_paragraphs
from snap_trans.onboarding_dialog import OnboardingDialog
from snap_trans.overlay_renderer import render_inplace_overlay
from snap_trans.result_window import ResultWindow
from snap_trans.shortcut_helper import (
    create_desktop_shortcut,
    ensure_app_ico,
    is_autostart_enabled,
    set_autostart_enabled,
)
from snap_trans.translator import (
    DeepSeekTranslator,
    OfflineNllbTranslator,
    classify_complexity,
    detect_lang_pair,
)


@pytest.fixture(scope="session")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
        app = QApplication([])
    return app


def _render_text_image(lines: list[str], width: int = 720, height: int = 200) -> np.ndarray:
    img = Image.new("RGB", (width, height), (250, 250, 252))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 26)
    except OSError:
        font = ImageFont.load_default()
    y = 24
    for line in lines:
        draw.text((24, y), line, fill=(20, 22, 30), font=font)
        y += 42
    return np.array(img, dtype=np.uint8)


def test_qpixmap_to_rgb_odd_width_stride_safety(qapp):
    for w, h in ((201, 73), (333, 95), (17, 19)):
        qimg = QImage(w, h, QImage.Format.Format_RGB888)
        qimg.fill(QColor(34, 88, 177))
        pix = QPixmap.fromImage(qimg)
        pix.setDevicePixelRatio(1.5)
        arr = qpixmap_to_rgb_ndarray(pix)
        assert arr.shape == (h, w, 3)
        assert arr.dtype == np.uint8
        assert tuple(arr[0, 0]) == (34, 88, 177)
        assert tuple(arr[-1, -1]) == (34, 88, 177)


def test_hotkey_parser():
    assert parse_hotkey("Alt+Q") is not None
    assert parse_hotkey("Ctrl+Shift+X") is not None
    assert parse_hotkey("F4") is not None
    assert parse_hotkey("InvalidKeyCombo") is None


def test_paragraph_merge_and_dehyphenation():
    b1 = OcrBlock(box=[(10, 10), (400, 10), (400, 34), (10, 34)], text="Offline translation provides", score=0.98)
    b2 = OcrBlock(box=[(10, 42), (380, 42), (380, 66), (10, 66)], text="instant feedback without", score=0.97)
    b3 = OcrBlock(box=[(10, 74), (240, 74), (240, 98), (10, 98)], text="api-level", score=0.96)
    b4 = OcrBlock(box=[(10, 106), (260, 106), (260, 130), (10, 130)], text="billing.", score=0.99)
    b5 = OcrBlock(box=[(10, 165), (300, 165), (300, 189), (10, 189)], text="Second separate paragraph.", score=0.95)
    paras = merge_paragraphs([b1, b2, b3, b4, b5])
    assert len(paras) == 2
    assert paras[0] == "Offline translation provides instant feedback without api-level" + " billing."


def test_ocr_extract_rendered_english():
    img = _render_text_image(
        [
            "Offline screenshot translation works",
            "smoothly without paid API keys.",
        ],
        width=640,
        height=150,
    )
    ocr = OcrEngine()
    res = ocr.extract(img)
    assert len(res.blocks) >= 2
    joined = res.merged_text.lower()
    assert "offline" in joined
    assert "translation" in joined


@pytest.mark.skipif(not is_dictionary_ready(), reason="需要本地 ECDICT 词典")
def test_offline_dictionary_lookup_and_speed():
    assert is_dictionary_ready(DICT_DB_PATH), "ECDICT SQLite 未就绪"
    assert is_single_english_word('"asynchronous."') == "asynchronous"
    assert is_single_english_word("two words") is None

    dic = OfflineDictionary(DICT_DB_PATH)
    try:
        t0 = time.perf_counter()
        e1 = dic.lookup("asynchronous")
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert e1 is not None
        assert "异步" in e1.translation or "不同步" in e1.translation
        assert elapsed_ms < 50.0  # 首次打开连接也不应超过 50ms

        e2 = dic.lookup("deprecated")
        assert e2 is not None and e2.translation

        e3 = dic.lookup("running")
        assert e3 is not None and e3.translation
    finally:
        dic.close()


@pytest.mark.skipif(not is_nllb_ready(), reason="需要本地 NLLB 模型")
def test_offline_nllb_translation_quality_and_no_artifacts():
    assert is_nllb_ready(NLLB_LOCAL_DIR), "NLLB CT2 INT8 模型未就绪"
    assert detect_lang_pair("Hello world") == ("eng_Latn", "zho_Hans")
    assert detect_lang_pair("これはテストです") == ("jpn_Jpan", "zho_Hans")
    assert detect_lang_pair("这是一个测试") == ("zho_Hans", "eng_Latn")

    tr = OfflineNllbTranslator(model_dir=NLLB_LOCAL_DIR, device="cpu")
    en_out = tr.translate_paragraphs(
        ["This screenshot translation tool runs completely offline without any paid API cost."]
    )
    assert len(en_out) == 1
    assert any("\u4e00" <= ch <= "\u9fff" for ch in en_out[0])
    assert "▁" not in en_out[0]
    assert "zho_Hans" not in en_out[0]

    ja_out = tr.translate_texts(["新しい設定を保存しますか？"])
    assert any("\u4e00" <= ch <= "\u9fff" for ch in ja_out[0])

    zh_out = tr.translate_texts(["按下快捷键立即截屏翻译"])
    assert any("a" <= ch.lower() <= "z" for ch in zh_out[0])

    box_out = tr.translate_texts(["Settings", "Cancel", "Confirm"])
    assert len(box_out) == 3 and all(box_out)


@pytest.mark.skipif(not (is_nllb_ready() and is_dictionary_ready()), reason="需要预先准备本地模型和词典")
def test_inplace_overlay_and_result_window_interactions(qapp, tmp_path):
    img_np = _render_text_image(["System Settings", "Save Changes"], width=360, height=130)
    h, w, _ = img_np.shape
    qimg = QImage(img_np.data, w, h, w * 3, QImage.Format.Format_RGB888).copy()
    pix = QPixmap.fromImage(qimg)

    blocks = [
        OcrBlock(box=[(20, 20), (260, 20), (260, 52), (20, 52)], text="System Settings", score=0.98),
        OcrBlock(box=[(20, 66), (250, 66), (250, 98), (20, 98)], text="Save Changes", score=0.97),
    ]
    out_pix = render_inplace_overlay(pix, blocks, ["系统设置", "保存更改"], dpr=1.0)
    assert not out_pix.isNull()
    assert out_pix.size() == pix.size()

    gl = GlossaryStore(path=tmp_path / "glossary.json")
    gl.add_entry("System Settings", "系统参数设置")

    win = ResultWindow(
        ocr_engine=OcrEngine(),
        offline_tr=OfflineNllbTranslator(model_dir=NLLB_LOCAL_DIR, device="cpu"),
        deepseek_tr=DeepSeekTranslator(),
        dictionary=OfflineDictionary(DICT_DB_PATH),
        mdx_dict=MdxDictionaryManager(dicts_dir=tmp_path / "dicts"),
        glossary=gl,
        config=AppConfig(),
    )
    payload = CapturePayload(image_rgb=img_np, pixmap=pix, global_rect=QRect(100, 100, w, h), dpr=1.0)
    win.translate_capture(payload, AppConfig())
    assert win.display_mode == "card"
    assert not win.is_pinned

    # 等待异步 QThread 翻译任务完成并泵送事件，验证真实卡片结果输出
    deadline = time.perf_counter() + 20.0
    while win._bundle is None and time.perf_counter() < deadline:
        qapp.processEvents()
        time.sleep(0.05)
    if win._active_worker is not None:
        win._active_worker.wait(5000)
    qapp.processEvents()

    assert win._bundle is not None
    assert any("\u4e00" <= ch <= "\u9fff" for ch in win._bundle.display_translation)

    win.toggle_mode()
    assert win.display_mode == "overlay"
    deadline = time.perf_counter() + 15.0
    while win._bundle.overlay_pixmap is None and time.perf_counter() < deadline:
        qapp.processEvents()
        time.sleep(0.05)
    if win._overlay_worker is not None:
        win._overlay_worker.wait(5000)
    qapp.processEvents()
    assert win._bundle.overlay_pixmap is not None

    win.toggle_mode()
    assert win.display_mode == "card"

    win.toggle_pin()
    assert win.is_pinned
    win.hide()
    win._dictionary.close()


def test_history_store_persistence_and_cap(tmp_path):
    hist_path = tmp_path / "history.json"
    store = HistoryStore(path=hist_path, max_items=3)
    store.add("hello", "你好", "纯离线 NLLB")
    store.add("hello", "你好呀", "纯离线 NLLB")  # 相邻同源去重覆盖
    assert len(store.items()) == 1
    assert store.items()[0].translation == "你好呀"

    store.add("two", "二", "纯离线 NLLB")
    store.add("three", "三", "纯离线 NLLB")
    store.add("four", "四", "纯离线 NLLB")
    assert len(store.items()) == 3
    assert [it.source for it in store.items()] == ["four", "three", "two"]

    reloaded = HistoryStore(path=hist_path, max_items=3)
    assert [it.source for it in reloaded.items()] == ["four", "three", "two"]
    reloaded.clear()
    assert reloaded.items() == []


def test_shortcut_and_ico_generation_isolated(qapp, tmp_path):
    ico = ensure_app_ico(tmp_path / "snap_trans.ico")
    assert ico.is_file() and ico.stat().st_size > 100

    desktop_dir = tmp_path / "desktop"
    lnk = create_desktop_shortcut(desktop_dir=desktop_dir, ico_path=ico)
    assert lnk.is_file() and lnk.stat().st_size > 100

    startup_dir = tmp_path / "startup"
    assert not is_autostart_enabled(startup_dir=startup_dir)
    sc = set_autostart_enabled(True, startup_dir=startup_dir, ico_path=ico)
    assert sc.is_file() and is_autostart_enabled(startup_dir=startup_dir)
    set_autostart_enabled(False, startup_dir=startup_dir, ico_path=ico)
    assert not is_autostart_enabled(startup_dir=startup_dir)


@pytest.mark.skipif(not (is_nllb_ready() and is_dictionary_ready()), reason="需要预先准备本地模型和词典")
def test_control_window_and_floating_ball_interactions(qapp, tmp_path):
    cfg = AppConfig()
    dic = OfflineDictionary(DICT_DB_PATH)
    tr = OfflineNllbTranslator(model_dir=NLLB_LOCAL_DIR, device="cpu")
    gl = GlossaryStore(path=tmp_path / "glossary.json")
    mdx = MdxDictionaryManager(dicts_dir=tmp_path / "dicts")
    ctrl = ControlWindow(
        cfg=cfg,
        offline_tr=tr,
        deepseek_tr=DeepSeekTranslator(),
        dictionary=dic,
        mdx_dict=mdx,
        glossary=gl,
        autostart_checker=lambda: False,
        autostart_setter=lambda _v: None,
        desktop_shortcut_creator=lambda: tmp_path / "fake.lnk",
    )

    # 1. 按键录制格式化校验
    ev_valid = QKeyEvent(
        QEvent.Type.KeyPress,
        Qt.Key.Key_X,
        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
    )
    assert format_key_event(ev_valid) == "Ctrl+Shift+X"
    ev_bare = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier)
    assert format_key_event(ev_bare) is None

    # 1.5 空输入框时也可正常切换引擎选中态
    assert ctrl._active_text_mode == "auto"
    assert ctrl._btn_tr_auto.isChecked()
    ctrl._btn_tr_deepseek.click()
    assert ctrl._active_text_mode == "deepseek"
    assert ctrl._btn_tr_deepseek.isChecked()
    assert not ctrl._btn_tr_auto.isChecked()
    ctrl._btn_tr_offline.click()
    assert ctrl._active_text_mode == "offline"
    assert ctrl._btn_tr_offline.isChecked()

    # 2. 主面板直接查词/文本翻译
    recorded: list[tuple[str, str, str]] = []
    ctrl.manual_translated.connect(lambda s, t, e: recorded.append((s, t, e)))
    ctrl._input_edit.setPlainText("asynchronous")
    ctrl.translate_input("offline")

    deadline = time.perf_counter() + 15.0
    while not recorded and time.perf_counter() < deadline:
        qapp.processEvents()
        time.sleep(0.05)
    ctrl.wait_workers()
    qapp.processEvents()
    assert len(recorded) == 1
    assert "异步" in ctrl._output_edit.toPlainText() or "不同步" in ctrl._output_edit.toPlainText()

    # 3. 关闭行为（默认隐藏到后台 vs 彻底退出）
    hidden_count = 0
    quit_count = 0

    def _on_hide():
        nonlocal hidden_count
        hidden_count += 1

    def _on_quit():
        nonlocal quit_count
        quit_count += 1

    ctrl.hidden_to_tray.connect(_on_hide)
    ctrl.quit_requested.connect(_on_quit)
    ctrl.show()
    ctrl.close()
    assert hidden_count == 1 and quit_count == 0

    ctrl._chk_close_quits.setChecked(True)
    assert not cfg.close_to_tray
    ctrl.show()
    ctrl.close()
    assert quit_count == 1

    # 4. 迷你悬浮球创建与位置恢复
    ball = FloatingBall(initial_pos=[12, 120])
    ball.show()
    assert ball.isVisible()
    ball.hide()
    dic.close()


def test_smart_complexity_router():
    simple, _ = classify_complexity("Save Changes")
    assert not simple

    complex_acad, _ = classify_complexity(
        "Although empirical scaling laws have guided pretraining compute allocation, "
        "their predictive validity degrades substantially under severe domain shift."
    )
    assert complex_acad


def test_glossary_csv_and_xlsx_import_and_matching(tmp_path):
    import zipfile

    tpl = write_glossary_template(tmp_path / "tpl.csv")
    store = GlossaryStore(path=tmp_path / "glossary.json")
    added, total = store.import_file(tpl)
    assert added >= 4 and total >= 4

    # 构造一个真实最小 .xlsx 验证纯标准库 Excel 解析
    xlsx_path = tmp_path / "terms.xlsx"
    with zipfile.ZipFile(xlsx_path, "w") as zf:
        zf.writestr(
            "xl/sharedStrings.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<si><t>英文</t></si><si><t>中文</t></si>"
            "<si><t>liquidated damages</t></si><si><t>违约金</t></si>"
            "</sst>",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
            '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" t="s"><v>3</v></c></row>'
            "</sheetData></worksheet>",
        )
    added_x, _ = store.import_file(xlsx_path)
    assert added_x == 1

    hits = store.match_terms(
        "Notwithstanding any liquidated damages clause, force majeure shall excuse delay."
    )
    hit_terms = {h.source.lower() for h in hits}
    assert "liquidated damages" in hit_terms
    assert "force majeure" in hit_terms

    sys_p, _usr_p = DeepSeekTranslator.build_prompts(
        "Sample legal text",
        user_profile="legal",
        review_mode=True,
        glossary_hits=hits,
    )
    assert "法律" in sys_p
    assert "违约金" in sys_p
    assert "【意译润色】" in sys_p


def test_mdx_dictionary_mount_and_lookup(tmp_path):
    from mdict_utils.writer import pack, pack_mdx_txt

    dicts_dir = tmp_path / "dicts"
    dicts_dir.mkdir(parents=True, exist_ok=True)
    src_txt = tmp_path / "law.txt"
    src_txt.write_text(
        "jurisdiction\n"
        "<div><b>n.</b> 司法管辖权；审判权<br/><i>The court has jurisdiction.</i></div>\n"
        "</>\n"
        "jurisdictional\n"
        "@@@LINK=jurisdiction\n"
        "</>\n",
        encoding="utf-8",
    )
    items = pack_mdx_txt(str(src_txt))
    pack(str(dicts_dir / "TestLaw.mdx"), items, title="TestLawDict", description="Test MDX")

    mgr = MdxDictionaryManager(dicts_dir=dicts_dir)
    loaded, errs = mgr.rescan()
    assert not errs
    assert loaded == [("TestLaw", 2)]

    entries = mgr.lookup("jurisdictional")
    assert len(entries) == 1
    assert entries[0].dict_name == "TestLaw"
    assert "司法管辖权" in entries[0].definition
    assert "<b>" not in entries[0].definition


def test_onboarding_dialog_and_usage_estimate(qapp):
    cfg = AppConfig()
    dlg = OnboardingDialog(cfg)
    dlg._role_buttons["academic"].setChecked(True)
    dlg._go_step2()
    dlg._key_edit.setText("synthetic")
    dlg._finish_with_api()

    assert cfg.onboarding_done is True
    assert cfg.user_profile == "academic"
    assert cfg.smart_routing is True
    assert cfg.api_key == "synthetic"
    assert DeepSeekTranslator.estimate_cny(1000, 500) > 0.0


@pytest.mark.skipif(not (is_nllb_ready() and is_dictionary_ready()), reason="需要预先准备本地模型和词典")
def test_rapid_worker_replacement_no_qthread_crash(qapp, tmp_path):
    import gc

    img_np = _render_text_image(["System Settings", "Save Changes"], width=360, height=130)
    h, w, _ = img_np.shape
    qimg = QImage(img_np.data, w, h, w * 3, QImage.Format.Format_RGB888).copy()
    pix = QPixmap.fromImage(qimg)
    payload = CapturePayload(image_rgb=img_np, pixmap=pix, global_rect=QRect(100, 100, w, h), dpr=1.0)

    cfg = AppConfig(default_display_mode="card", default_engine="offline", smart_routing=False)
    dic = OfflineDictionary(DICT_DB_PATH)
    tr = OfflineNllbTranslator(model_dir=NLLB_LOCAL_DIR, device="cpu")
    gl = GlossaryStore(path=tmp_path / "glossary.json")
    mdx = MdxDictionaryManager(dicts_dir=tmp_path / "dicts")

    win = ResultWindow(
        ocr_engine=OcrEngine(),
        offline_tr=tr,
        deepseek_tr=DeepSeekTranslator(),
        dictionary=dic,
        mdx_dict=mdx,
        glossary=gl,
        config=cfg,
    )
    ctrl = ControlWindow(
        cfg=cfg,
        offline_tr=tr,
        deepseek_tr=DeepSeekTranslator(),
        dictionary=dic,
        mdx_dict=mdx,
        glossary=gl,
        autostart_checker=lambda: False,
        autostart_setter=lambda _v: None,
        desktop_shortcut_creator=lambda: tmp_path / "fake.lnk",
    )

    try:
        for _ in range(5):
            win.translate_capture(payload, cfg)
            qapp.processEvents()
            time.sleep(0.03)

        cfg_overlay = AppConfig(default_display_mode="overlay", default_engine="offline", smart_routing=False)
        for _ in range(4):
            win.translate_capture(payload, cfg_overlay)
            qapp.processEvents()
            time.sleep(0.03)

        ctrl._input_edit.setPlainText("Scanning for local backends on default ports.")
        for _ in range(4):
            ctrl.translate_input("offline")
            qapp.processEvents()
            time.sleep(0.03)

        gc.collect()
        qapp.processEvents()
        time.sleep(0.2)
        qapp.processEvents()

        win.wait_workers()
        ctrl.wait_workers()
        qapp.processEvents()
        assert win._bundle is not None
    finally:
        win.hide()
        ctrl.hide()
        dic.close()


def test_logger_redaction_qt_and_exception_hooks(qapp, tmp_path):
    import threading
    from PySide6.QtCore import qWarning
    from snap_trans.logger import (
        FAULT_FILE_NAME,
        current_log_path,
        get_logger,
        init_logging,
        redact_secrets,
        shutdown_logging,
    )

    probe = "sk" + "-" + "x" * 20
    marker = "synthetic" * 2
    assert probe not in redact_secrets(probe)
    assert marker not in redact_secrets("Bearer " + marker)

    log_dir = tmp_path / "logs"
    log_path = init_logging(log_dir=log_dir, enable_fault_handler=True, install_hooks=True)
    try:
        assert current_log_path() == log_path
        assert (log_dir / FAULT_FILE_NAME).is_file()

        log = get_logger("test")
        log.warning("privacy probe %s Bearer %s", probe, marker)
        qWarning("qt_warning_probe_message")

        def _boom():
            raise RuntimeError("probe " + probe)

        t = threading.Thread(target=_boom, name="BoomThread")
        t.start()
        t.join()

        text = log_path.read_text(encoding="utf-8")
        assert probe not in text
        assert marker not in text
        assert "privacy probe" in text
        assert "sk-<REDACTED>" in text
        assert "Bearer <REDACTED>" in text
        assert "qt_warning_probe_message" in text
        assert "BoomThread" in text
    finally:
        shutdown_logging()
        assert current_log_path() is None
