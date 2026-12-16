"""2 步极简初次开箱向导：选择默认文体定位 + 可选配置 DeepSeek API Key。"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .config import AppConfig, valid_service_url
from .shortcut_helper import create_app_icon, render_brand_pixmap
from .translator import PROVIDER_PRESETS, DeepSeekTranslator
from .worker_utils import WorkerTracker

_WIZARD_QSS = """
QDialog {
    background-color: #13131F;
    color: #ECECF8;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
}
QLabel#WizardTitle {
    color: #F6F5FF;
    font-size: 16px;
    font-weight: 700;
}
QLabel#WizardSub {
    color: #9A9AB8;
    font-size: 12px;
}
QFrame#PanelCard {
    background-color: #1B1B2C;
    border: 1px solid #2D2D48;
    border-radius: 12px;
}
QPushButton#RoleCard {
    background-color: #1B1B2C;
    border: 1px solid #2F2F4C;
    border-radius: 10px;
    padding: 10px 12px;
    text-align: left;
    color: #E6E6F4;
    font-size: 12px;
}
QPushButton#RoleCard:hover {
    border-color: #6B5EE0;
    background-color: #23233A;
}
QPushButton#RoleCard:checked {
    background-color: #312966;
    border: 1.5px solid #8B7CF8;
    color: #FFFFFF;
}
QPushButton {
    background-color: #25253B;
    color: #E6E6F4;
    border: 1px solid #383858;
    border-radius: 8px;
    padding: 6px 14px;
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
QLineEdit, QComboBox {
    background-color: #141421;
    color: #ECECF8;
    border: 1px solid #2F2F4C;
    border-radius: 8px;
    padding: 6px 8px;
    font-size: 12px;
}
"""

_ROLE_CHOICES = [
    ("general_pro", "通用专业翻译（推荐）", "学术/职场通吃，兼顾准确率与自然度"),
    ("academic", "学术论文 / 科研", "严谨客观书面语体，适配文献与论文翻译"),
    ("legal", "法律 / 合同严谨", "严守条款限定与指代，不漏条件"),
    ("business", "商务 / 公文", "简洁专业，适合邮件、报告与方案"),
    ("literary", "文学 / 地道润色", "重语境与修辞，尽量消除翻译腔"),
    ("casual_offline", "日常翻译（仅离线）", "首次需下载模型和词典，之后本地翻译"),
]


class _TestKeyWorker(QThread):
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


class OnboardingDialog(QDialog):
    """首次启动 2 步极简向导：选定默认定位 + 可选填入 DeepSeek API Key。"""

    def __init__(self, cfg: AppConfig, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._worker_tracker = WorkerTracker(self)
        self._test_worker: Optional[_TestKeyWorker] = None

        self.setWindowTitle("欢迎使用 SnapTrans 专业增强版")
        self.setWindowIcon(create_app_icon())
        self.setFixedSize(600, 440)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)
        self.setStyleSheet(_WIZARD_QSS)

        self._init_ui()

    def _init_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        # 顶栏
        head = QHBoxLayout()
        icon_lbl = QLabel()
        icon_lbl.setPixmap(render_brand_pixmap(38))
        head.addWidget(icon_lbl)

        head_txt = QVBoxLayout()
        head_txt.setSpacing(2)
        title = QLabel("花 10 秒选好默认定位，以后全程自动适配")
        title.setObjectName("WizardTitle")
        self._step_sub = QLabel("第 1/2 步：平时主要用来翻什么内容？（随时可在控制中心修改）")
        self._step_sub.setObjectName("WizardSub")
        head_txt.addWidget(title)
        head_txt.addWidget(self._step_sub)
        head.addLayout(head_txt)
        head.addStretch(1)
        root.addLayout(head)

        self._stack = QStackedWidget()
        root.addWidget(self._stack, stretch=1)

        # ---- Step 1: 角色/文体预设 ----
        page1 = QWidget()
        p1_layout = QVBoxLayout(page1)
        p1_layout.setContentsMargins(0, 4, 0, 0)
        p1_layout.setSpacing(10)

        grid = QGridLayout()
        grid.setSpacing(10)
        self._role_group = QButtonGroup(self)
        self._role_group.setExclusive(True)
        self._role_buttons: dict[str, QPushButton] = {}

        for idx, (key, label, desc) in enumerate(_ROLE_CHOICES):
            btn = QPushButton(f"{label}\n{desc}")
            btn.setObjectName("RoleCard")
            btn.setCheckable(True)
            btn.setMinimumHeight(68)
            btn.setChecked(self._cfg.user_profile == key)
            self._role_group.addButton(btn)
            self._role_buttons[key] = btn
            grid.addWidget(btn, idx // 2, idx % 2)
        p1_layout.addLayout(grid)
        p1_layout.addStretch(1)

        p1_btns = QHBoxLayout()
        skip1 = QPushButton("跳过，直接用默认设置")
        skip1.clicked.connect(self._finish_offline)
        next_btn = QPushButton("下一步：配置精翻接口 →")
        next_btn.setObjectName("PrimaryBtn")
        next_btn.clicked.connect(self._go_step2)
        p1_btns.addWidget(skip1)
        p1_btns.addStretch(1)
        p1_btns.addWidget(next_btn)
        p1_layout.addLayout(p1_btns)
        self._stack.addWidget(page1)

        # ---- Step 2: 可选 DeepSeek API Key ----
        page2 = QWidget()
        p2_layout = QVBoxLayout(page2)
        p2_layout.setContentsMargins(0, 4, 0, 0)
        p2_layout.setSpacing(10)

        card = QFrame()
        card.setObjectName("PanelCard")
        c_layout = QVBoxLayout(card)
        c_layout.setContentsMargins(16, 14, 16, 14)
        c_layout.setSpacing(10)

        tip = QLabel(
            "填写密钥并完成设置后，智能分流会将长难句和命中术语发送到所选服务商，可能收费。\n"
            "点击跳过即可在本机翻译。密钥只保存在本机 settings.json 中。"
        )
        tip.setWordWrap(True)
        tip.setObjectName("WizardSub")
        c_layout.addWidget(tip)

        form = QFormLayout()
        form.setSpacing(8)
        self._cmb_provider = QComboBox()
        for pk, (plabel, _url, _mod) in PROVIDER_PRESETS.items():
            self._cmb_provider.addItem(plabel, pk)
        idx_p = self._cmb_provider.findData(self._cfg.api_provider)
        if idx_p >= 0:
            self._cmb_provider.setCurrentIndex(idx_p)
        self._cmb_provider.currentIndexChanged.connect(self._on_provider_changed)

        key_row = QHBoxLayout()
        self._key_edit = QLineEdit(self._cfg.api_key)
        self._key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._key_edit.setPlaceholderText("可选，留空使用离线翻译")
        self._btn_eye = QPushButton("显示")
        self._btn_eye.setCheckable(True)
        self._btn_eye.toggled.connect(self._toggle_key_visibility)
        key_row.addWidget(self._key_edit, stretch=1)
        key_row.addWidget(self._btn_eye)

        self._url_edit = QLineEdit(self._cfg.api_base_url)
        self._url_edit.textEdited.connect(lambda _: self._key_edit.clear())
        self._model_edit = QLineEdit(self._cfg.api_model)

        form.addRow("接口服务商:", self._cmb_provider)
        form.addRow("API Key:", key_row)
        form.addRow("Base URL:", self._url_edit)
        form.addRow("模型名称:", self._model_edit)
        c_layout.addLayout(form)

        aux_row = QHBoxLayout()
        self._btn_test = QPushButton("测试连通性")
        self._btn_test.clicked.connect(self._on_test_key)
        self._btn_portal = QPushButton("去 DeepSeek 官网申请 Key")
        self._btn_portal.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl("https://platform.deepseek.com"))
        )
        aux_row.addWidget(self._btn_test)
        aux_row.addWidget(self._btn_portal)
        aux_row.addStretch(1)
        c_layout.addLayout(aux_row)

        self._test_status = QLabel("")
        self._test_status.setObjectName("WizardSub")
        c_layout.addWidget(self._test_status)

        p2_layout.addWidget(card)
        p2_layout.addStretch(1)

        p2_btns = QHBoxLayout()
        back_btn = QPushButton("← 上一步")
        back_btn.clicked.connect(self._go_step1)
        skip2_btn = QPushButton("跳过，先纯离线使用")
        skip2_btn.clicked.connect(self._finish_offline)
        done_btn = QPushButton("完成设置并启动 ✓")
        done_btn.setObjectName("PrimaryBtn")
        done_btn.clicked.connect(self._finish_with_api)
        p2_btns.addWidget(back_btn)
        p2_btns.addStretch(1)
        p2_btns.addWidget(skip2_btn)
        p2_btns.addWidget(done_btn)
        p2_layout.addLayout(p2_btns)
        self._stack.addWidget(page2)

    def _selected_profile(self) -> str:
        for key, btn in self._role_buttons.items():
            if btn.isChecked():
                return key
        return "general_pro"

    def _go_step1(self) -> None:
        self._stack.setCurrentIndex(0)
        self._step_sub.setText("第 1/2 步：平时主要用来翻什么内容？（随时可在控制中心修改）")

    def _go_step2(self) -> None:
        prof = self._selected_profile()
        if prof == "casual_offline":
            self._finish_offline()
            return
        self._stack.setCurrentIndex(1)
        self._step_sub.setText("第 2/2 步：可选配置 DeepSeek 精翻接口（长难句自动增强，可跳过）")

    def _on_provider_changed(self) -> None:
        self._key_edit.clear()
        pk = self._cmb_provider.currentData()
        if pk in PROVIDER_PRESETS:
            _lbl, url, mod = PROVIDER_PRESETS[pk]
            if pk != "custom":
                self._url_edit.setText(url)
                self._model_edit.setText(mod)

    def _toggle_key_visibility(self, show: bool) -> None:
        self._key_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if show else QLineEdit.EchoMode.Password
        )
        self._btn_eye.setText("隐藏" if show else "显示")

    def _on_test_key(self) -> None:
        key = self._key_edit.text().strip()
        if not key:
            self._test_status.setText("⚠ 请先输入 API Key")
            return
        self._btn_test.setEnabled(False)
        self._test_status.setText("正在测试连接...")
        w = _TestKeyWorker(key, self._url_edit.text().strip(), self._model_edit.text().strip())
        w.done.connect(self._on_test_done)
        self._worker_tracker.track(w)
        self._test_worker = w
        w.start()

    def _on_test_done(self, ok: bool, msg: str) -> None:
        self._btn_test.setEnabled(True)
        color = "#7EE0A8" if ok else "#FF8B98"
        self._test_status.setStyleSheet(f"color: {color}; font-size: 12px;")
        self._test_status.setText(f"{'✅' if ok else '❌'} {msg}")

    def _apply_common(self) -> None:
        prof = self._selected_profile()
        self._cfg.user_profile = prof
        self._cfg.onboarding_done = True
        self._cfg.smart_routing = False

    def _finish_offline(self) -> None:
        self._apply_common()
        self._cfg.default_engine = "offline"
        self._worker_tracker.wait_all(1500)
        self.accept()

    def _finish_with_api(self) -> None:
        if not self._key_edit.text().strip():
            self._finish_offline()
            return
        if not valid_service_url(self._url_edit.text().strip()):
            self._test_status.setText("请填写 HTTPS 或本机回环地址，不要包含凭据和查询参数")
            return
        self._apply_common()
        self._cfg.smart_routing = True
        self._cfg.api_provider = self._cmb_provider.currentData()
        self._cfg.api_key = self._key_edit.text().strip()
        self._cfg.api_base_url = self._url_edit.text().strip() or "https://api.deepseek.com"
        self._cfg.api_model = self._model_edit.text().strip() or "deepseek-chat"
        self._worker_tracker.wait_all(1500)
        self.accept()

    def reject(self) -> None:  # noqa: N802
        self._worker_tracker.wait_all(1500)
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._worker_tracker.wait_all(1500)
        super().closeEvent(event)
