"""
设置页面
"""

import subprocess
import sys
from pathlib import Path

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFormLayout,
    QLineEdit, QPushButton, QSpinBox, QCheckBox, QTabBar,
    QGroupBox, QComboBox, QTextEdit, QLabel,
    QMessageBox, QScrollArea, QStackedWidget, QListWidget, QListWidgetItem
)
from PyQt6.QtCore import Qt
from PyQt6.QtCore import pyqtSignal, QThread, QSize, QTimer
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtCore import QUrl
from loguru import logger

from gui.evolution_worker import EvolutionWorker
from core.self_evolution import KIND_TITLES, last_learned_at
from gui.icons import load_icon

from utils.config_manager import ConfigManager
from utils.reply_scope import apply_reply_scope, resolve_reply_scope
from utils.subprocess_helpers import hidden_window_kwargs
from utils.updater import APP_VERSION, REPOSITORY_URL



class OptionSwitch(QCheckBox):
    """整行可操作，保留 Qt 原生键盘操作及辅助功能。"""

    def __init__(self, label):
        super().__init__(label)
        self.setObjectName('optionSwitch')
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(38)

    def hitButton(self, pos):
        return self.rect().contains(pos)


class TranscriptionSetupWorker(QThread):
    """Prepare local transcription: component download (portable) and model download."""
    setup_complete = pyqtSignal(bool, str)
    status = pyqtSignal(str)

    def __init__(self, model_name: str):
        super().__init__()
        self.model_name = model_name

    def run(self):
        try:
            if getattr(sys, 'frozen', False):
                if not self._ensure_portable_component():
                    return
            else:
                if not self._install_source_dependencies():
                    return
            self._download_model()
            self.setup_complete.emit(
                True, f"本地语音模型加载成功（{self.model_name}），可以开始本地转写。"
            )
        except Exception as exc:  # noqa: BLE001
            self.setup_complete.emit(False, f"本地识别准备失败：{exc}")

    def _ensure_portable_component(self) -> bool:
        from utils.transcription_component import (
            download_component, ensure_importable, is_installed,
        )

        if not is_installed():
            self.status.emit("正在下载本地识别组件（约 100 MB）…")

            def report(done: int, total: int):
                if total:
                    self.status.emit(
                        f"正在下载本地识别组件… {done / 1048576:.1f} / {total / 1048576:.1f} MB"
                    )
                else:
                    self.status.emit("正在下载本地识别组件…")

            try:
                download_component(progress=report)
            except Exception as exc:  # noqa: BLE001
                self.setup_complete.emit(False, f"下载本地识别组件失败：{exc}")
                return False
        if not ensure_importable():
            self.setup_complete.emit(False, "本地识别组件不可用，请重试。")
            return False
        return True

    def _install_source_dependencies(self) -> bool:
        project_root = Path(__file__).resolve().parent.parent
        requirements = project_root / 'requirements-transcription.txt'
        self.status.emit("正在安装 faster-whisper…")
        install = subprocess.run(
            [sys.executable, '-m', 'pip', 'install', '-r', str(requirements)],
            cwd=project_root, capture_output=True, text=True,
            **hidden_window_kwargs(),
        )
        if install.returncode:
            self.setup_complete.emit(False, (install.stderr or install.stdout)[-1800:])
            return False
        return True

    def _download_model(self):
        from utils.transcription_component import configure_hf_endpoint, ensure_importable
        from utils.model_downloader import download_model

        try:
            ensure_importable()
        except Exception:  # noqa: BLE001
            pass
        configure_hf_endpoint()
        from core.audio_transcriber import LocalAudioTranscriber

        model_dir = Path('data/models/faster-whisper')
        manual_path = LocalAudioTranscriber.local_model_path(model_dir, self.model_name)
        if not manual_path:
            self.status.emit(
                f"正在从国内镜像下载 {self.model_name} 模型（支持多线程和断点续传）…"
            )

            def report(done: int, total: int):
                if total:
                    percent = done * 100 // total
                    self.status.emit(
                        f"正在下载 {self.model_name} 模型… {percent}% "
                        f"({done / 1048576:.1f} / {total / 1048576:.1f} MB)"
                    )

            download_model(
                model_dir,
                self.model_name,
                progress=report,
            )
            manual_path = LocalAudioTranscriber.local_model_path(
                model_dir, self.model_name
            )
        if not manual_path:
            raise RuntimeError("模型下载完成但文件校验不完整")

        self.status.emit("模型下载完成，正在加载本地语音模型…")
        from faster_whisper import WhisperModel

        WhisperModel(
            str(manual_path),
            device='cpu',
            compute_type='int8',
            download_root=str(model_dir),
        )
        self.status.emit(f"✅ 本地语音模型加载成功（{self.model_name}）")


class SettingsPage(QWidget):
    """设置页面"""
    schedule_settings_saved = pyqtSignal()
    ai_settings_saved = pyqtSignal()
    analysis_settings_saved = pyqtSignal()
    check_update_requested = pyqtSignal()

    def __init__(self, config: ConfigManager, db=None):
        super().__init__()
        self.config = config
        self.db = db
        self._ai_provider = None
        self._evolution_worker = None
        self._loading = True
        # 输入框/数值框变化后延迟落盘，避免每敲一个字符就写一次 JSON。
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(400)
        self._autosave_timer.timeout.connect(self._flush_auto_save)
        try:
            self.init_ui()
            self.load_settings()
        finally:
            self._loading = False

        # 连接信号，实现实时保存
        self.connect_signals()

    def connect_signals(self):
        """连接信号实现实时保存"""
        for spin in (
            self.max_comments_spin,
            self.max_writes_spin,
            self.max_videos_spin,
            self.ai_timeout_spin,
            self.ai_retries_spin,
            self.ai_max_output_spin,
            self.owner_mention_score_spin,
            self.browse_interval_min_spin,
            self.browse_interval_max_spin,
            self.reply_check_interval_spin,
            self.evolution_interval_spin,
        ):
            spin.valueChanged.connect(self.auto_save)
            self.disable_wheel_event(spin)

        for check in (
            self.persona_enabled_check,
            self.comment_monitor_check,
            self.auto_reply_check,
            self.like_replied_comment_check,
            self.coin_check,
            self.follow_check,
            self.reply_private_messages_check,
            self.deepseek_offpeak_check,
            self.evolution_enabled_check,
            self.anti_repetition_check,
        ):
            check.stateChanged.connect(self.auto_save)

        self.reply_scope_tabs.currentChanged.connect(self.auto_save)
        self.ai_provider_combo.currentIndexChanged.connect(self.auto_save)
        self.video_keywords_input.textChanged.connect(self.auto_save)
        self.transcription_mode_combo.currentIndexChanged.connect(self.auto_save)
        self.local_model_combo.currentIndexChanged.connect(self.auto_save)
        self.deepseek_offpeak_windows_input.editingFinished.connect(self.auto_save)

        self.web_search_check.stateChanged.connect(self.auto_save)
        self.web_search_provider_combo.currentIndexChanged.connect(self.auto_save)
        for field in self.findChildren(QLineEdit):
            if not isinstance(field.parent(), (QSpinBox, QComboBox)):
                field.textEdited.connect(self._mark_dirty)
        self.persona_desc_text.textChanged.connect(self._mark_dirty)
        self.disable_wheel_event(self.ai_provider_combo)
        self.disable_wheel_event(self.reply_scope_tabs)

    def disable_wheel_event(self, widget):
        """禁用控件的鼠标滚轮事件"""
        widget.wheelEvent = lambda event: None
        widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    @staticmethod
    def _section_header(text: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet(
            "font-weight: 600; font-size: 13px; color: #1f6feb; margin-top: 10px;"
        )
        return label

    def _toggle_probability_panel(self, expanded: bool):
        self.prob_panel.setVisible(expanded)
        self.prob_toggle_btn.setText(
            "收起概率" if expanded else "行为概率"
        )

    def _toggle_schedule_panel(self, visible: bool):
        self.schedule_group.setVisible(visible)
        self.schedule_toggle_btn.setText(
            "隐藏自动运行与闲时设置" if visible else "显示自动运行与闲时设置"
        )

    def _mark_dirty(self):
        if not self._loading:
            self.save_status.setText("有未保存的修改")

    def auto_save(self):
        """自动保存设置（防抖：停止输入 400ms 后才写盘）。"""
        if getattr(self, '_loading', False):
            return
        self.save_status.setText('正在保存…')
        self._autosave_timer.start()

    def _flush_auto_save(self):
        if getattr(self, '_loading', False):
            return
        try:
            self.save_settings(silent=True)
        except Exception as e:
            logger.error(f"自动保存设置失败: {e}")

    def flush_pending_save(self):
        """离开页面/退出前把尚未落盘的修改立即写入。"""
        if self._autosave_timer.isActive():
            self._autosave_timer.stop()
            self._flush_auto_save()

    def hideEvent(self, event):
        self.flush_pending_save()
        super().hideEvent(event)

    def _make_settings_page(self, widgets, columns=False) -> QScrollArea:
        """把一组设置分区包成一个可滚动页面"""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setSpacing(12)
        layout.setContentsMargins(0, 0, 8, 0)
        if columns:
            row = QHBoxLayout()
            row.setSpacing(16)
            for widget in widgets:
                row.addWidget(widget, 1)
            layout.addLayout(row)
        else:
            for widget in widgets:
                layout.addWidget(widget)
        layout.addStretch()

        for box in content.findChildren(QGroupBox):
            box_layout = box.layout()
            if box_layout is not None:
                box_layout.setSpacing(10)
        for form in content.findChildren(QFormLayout):
            form.setVerticalSpacing(12)
            form.setHorizontalSpacing(18)
            form.setLabelAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )

        scroll.setWidget(content)
        return scroll

    def _switch_settings_page(self, index: int):
        """顶部选项卡切换设置页"""
        if 0 <= index < self.page_stack.count():
            self.page_stack.setCurrentIndex(index)

    def init_ui(self):
        """初始化UI"""
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(10)

        body = QVBoxLayout()
        body.setSpacing(12)

        # 顶部选项卡
        self.nav_list = QTabBar()
        self.nav_list.setObjectName("settingsNav")
        self.nav_list.setDrawBase(False)
        self.nav_list.setCursor(Qt.CursorShape.PointingHandCursor)
        self.nav_list.setIconSize(QSize(20, 20))
        for label, icon_name in (
            ("账号与人设", "user"),
            ("AI 与运行", "ai"),
            ("刷视频", "video"),
            ("互动与私信", "chat"),
            ("成长与语言", "palette"),
            ("关于与更新", "info"),
        ):
            self.nav_list.addTab(load_icon(icon_name), label)
        self.nav_list.currentChanged.connect(self._switch_settings_page)
        body.addWidget(self.nav_list)

        # 设置内容
        self.page_stack = QStackedWidget()
        body.addWidget(self.page_stack, 1)

        # 第 1 页：账号与人设
        self.page_stack.addWidget(self._make_settings_page([
            self._create_bilibili_section(),
            self._create_persona_section(),
        ]))

        # 第 2 页：AI 与运行
        schedule_group = self._create_schedule_section()
        schedule_group.setVisible(True)
        self.schedule_group = schedule_group
        self.page_stack.addWidget(self._make_settings_page([
            self._create_ai_section(),
            self._create_limits_section(),
            schedule_group,
        ]))

        # 第 3 页：刷视频
        self.page_stack.addWidget(self._make_settings_page([
            self._create_video_preferences_section(),
            self._create_web_search_section(),
        ]))

        # 第 4 页：互动与私信
        self.page_stack.addWidget(self._make_settings_page([
            self._create_advanced_section(),
            self._create_support_section(),
        ], columns=True))

        # 第 5 页：成长与语言
        self.page_stack.addWidget(self._make_settings_page([
            self._create_evolution_section(),
        ]))

        # 第 6 页：关于与更新
        self.page_stack.addWidget(self._make_settings_page([
            self._create_about_section(),
        ]))

        main_layout.addLayout(body, 1)

        # 底部按钮（始终可见）
        btn_layout = QHBoxLayout()
        self.save_status = QLabel('开关自动保存，编辑文本后请点保存')
        self.save_status.setObjectName('cardSubtitle')
        btn_layout.addWidget(self.save_status)
        btn_layout.addStretch()

        save_btn = QPushButton("保存设置")
        save_btn.setObjectName('primaryButton')
        save_btn.clicked.connect(self.save_settings)
        save_btn.setMinimumHeight(40)


        reset_btn = QPushButton("恢复默认")
        reset_btn.setIcon(load_icon('reset'))
        reset_btn.clicked.connect(self.reset_to_default)
        reset_btn.setMinimumHeight(40)
        btn_layout.addWidget(reset_btn)
        btn_layout.addWidget(save_btn)

        main_layout.addLayout(btn_layout)

        self.nav_list.setCurrentIndex(0)
        self.page_stack.setCurrentIndex(0)

    def _create_bilibili_section(self) -> QGroupBox:
        """创建B站设置区域"""
        group = QGroupBox("B站账号设置")
        layout = QFormLayout()

        self.owner_uid_input = QLineEdit()
        self.owner_uid_input.setPlaceholderText("你的B站UID")
        layout.addRow("主人UID:", self.owner_uid_input)

        self.owner_name_input = QLineEdit()
        self.owner_name_input.setPlaceholderText("你的B站昵称")
        layout.addRow("主人昵称:", self.owner_name_input)

        group.setLayout(layout)
        return group

    def _create_ai_section(self) -> QGroupBox:
        """创建AI设置区域"""
        group = QGroupBox("AI模型设置")
        layout = QFormLayout()

        # AI提供商
        self.ai_provider_combo = QComboBox()
        self.ai_provider_combo.addItems(["openai", "claude", "deepseek", "qwen"])
        layout.addRow("AI提供商:", self.ai_provider_combo)

        # API密钥
        self.api_key_input = QLineEdit()
        self.api_key_input.setPlaceholderText("输入API密钥")
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addRow("API密钥:", self.api_key_input)

        # 模型名称
        self.model_input = QLineEdit()
        self.model_input.setPlaceholderText("例如: gpt-4o-mini")
        layout.addRow("模型名称:", self.model_input)

        # Base URL
        self.base_url_input = QLineEdit()
        self.base_url_input.setPlaceholderText("留空使用默认")
        layout.addRow("Base URL:", self.base_url_input)

        self.ai_timeout_spin = QSpinBox()
        self.ai_timeout_spin.setRange(10, 300)
        self.ai_timeout_spin.setSuffix(" 秒")
        layout.addRow("单次请求超时:", self.ai_timeout_spin)

        self.ai_retries_spin = QSpinBox()
        self.ai_retries_spin.setRange(0, 5)
        self.ai_retries_spin.setSuffix(" 次")
        layout.addRow("网络错误重试:", self.ai_retries_spin)

        self.ai_max_output_spin = QSpinBox()
        self.ai_max_output_spin.setRange(1000, 32000)
        self.ai_max_output_spin.setSingleStep(500)
        self.ai_max_output_spin.setSuffix(" tokens")
        layout.addRow("推理模型输出预算:", self.ai_max_output_spin)

        group.setLayout(layout)
        return group

    def _create_search_section(self) -> QGroupBox:
        """创建搜索设置区域"""
        group = QGroupBox("视频搜索设置")
        layout = QFormLayout()

        # 搜索关键词
        self.keywords_input = QTextEdit()
        self.keywords_input.setPlaceholderText("每行一个关键词，例如:\nPython教程\nAI技术\n机器学习")
        self.keywords_input.setMaximumHeight(100)
        layout.addRow("搜索关键词:", self.keywords_input)

        # 每个关键词最大结果数
        self.max_results_spin = QSpinBox()
        self.max_results_spin.setRange(1, 20)
        layout.addRow("每个关键词结果数:", self.max_results_spin)

        # 排序方式
        self.order_combo = QComboBox()
        self.order_combo.addItems([
            "totalrank (综合排序)",
            "pubdate (最新发布)",
            "click (最多播放)",
            "dm (最多弹幕)",
            "stow (最多收藏)"
        ])
        layout.addRow("排序方式:", self.order_combo)

        group.setLayout(layout)
        return group

    def _create_video_preferences_section(self) -> QGroupBox:
        """刷视频偏好：关键词和每轮浏览数量，供 AI 参考。"""
        group = QGroupBox("刷视频偏好")
        layout = QFormLayout()

        self.video_keywords_input = QTextEdit()
        self.video_keywords_input.setPlaceholderText(
            "每行一个关键词，例如：\nAI鲸鱼娘\nDeepSeek\n二次元"
        )
        self.video_keywords_input.setMaximumHeight(96)
        layout.addRow("关键词:", self.video_keywords_input)

        self.max_videos_spin = QSpinBox()
        self.max_videos_spin.setRange(1, 50)
        layout.addRow("每轮看视频数量:", self.max_videos_spin)

        self.transcription_mode_combo = QComboBox()
        self.transcription_mode_combo.addItem("关闭", "off")
        self.transcription_mode_combo.addItem("本地 Whisper", "local")
        self.transcription_mode_combo.addItem("云端 Whisper", "cloud")
        layout.addRow("无字幕时语音转写:", self.transcription_mode_combo)

        self.local_model_combo = QComboBox()
        self.local_model_combo.addItem("tiny（最快、最省内存）", "tiny")
        self.local_model_combo.addItem("base（较快）", "base")
        self.local_model_combo.addItem("small（平衡）", "small")
        self.local_model_combo.addItem("medium（默认，约 1.5GB）", "medium")
        layout.addRow("本地模型大小:", self.local_model_combo)

        hint = QLabel(
            "关键词和每轮数量是偏好，不是固定流程；AI 可以自己决定看多少、看什么。"
            "语音转写用于视频没有 B站字幕时。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #888; font-size: 12px;")
        layout.addRow("", hint)

        group.setLayout(layout)
        return group

    def _create_web_search_section(self) -> QGroupBox:
        """联网搜索：只读查资料，默认走 DuckDuckGo。"""
        group = QGroupBox("网络搜索")
        layout = QFormLayout()

        self.web_search_check = OptionSwitch("允许 AI 联网搜索（只读）")
        layout.addRow("", self.web_search_check)

        self.web_search_provider_combo = QComboBox()
        self.web_search_provider_combo.addItem("Bing（默认，无需密钥）", "bing")
        self.web_search_provider_combo.addItem("DuckDuckGo", "duckduckgo")
        self.web_search_provider_combo.addItem("Tavily API", "tavily")
        self.web_search_provider_combo.addItem("Serper API（Google）", "serper")
        self.web_search_provider_combo.addItem("Brave Search API", "brave")
        self.web_search_provider_combo.addItem("博查 API", "bocha")
        self.web_search_provider_combo.addItem("自定义 JSON API", "custom")
        layout.addRow("搜索引擎:", self.web_search_provider_combo)

        self.web_search_api_key_input = QLineEdit()
        self.web_search_api_key_input.setEchoMode(
            QLineEdit.EchoMode.Password
        )
        self.web_search_api_key_input.setPlaceholderText(
            "API Key（选网页搜索时留空）"
        )
        layout.addRow("搜索 API Key:", self.web_search_api_key_input)

        self.web_search_api_url_input = QLineEdit()
        self.web_search_api_url_input.setPlaceholderText(
            "自定义 API 地址（仅“自定义 JSON API”需要）"
        )
        layout.addRow("自定义 API 地址:", self.web_search_api_url_input)

        self.searxng_url_input = QLineEdit()
        self.searxng_url_input.setPlaceholderText(
            "可选：SearXNG 地址（留空用默认网页搜索）"
        )
        layout.addRow("SearXNG 地址:", self.searxng_url_input)

        self.web_search_timeout_spin = QSpinBox()
        self.web_search_timeout_spin.setRange(3, 60)
        self.web_search_timeout_spin.setSuffix(" 秒")
        layout.addRow("单次超时:", self.web_search_timeout_spin)

        self.link_reader_check = OptionSwitch("允许 AI 读取 B站 / GitHub 链接")
        layout.addRow("", self.link_reader_check)

        self.allow_bilibili_link_check = OptionSwitch("允许读取 B站视频链接")
        layout.addRow("", self.allow_bilibili_link_check)

        self.allow_github_link_check = OptionSwitch("允许读取 GitHub 公开链接")
        layout.addRow("", self.allow_github_link_check)

        hint = QLabel(
            "只读搜索，不会发帖或修改任何东西；结果会作为参考交给模型。"
            "API Key 会用 Windows DPAPI 加密保存；API 失败时自动回退到网页搜索。"
            "SearXNG 需要返回 JSON（format=json）。"
            "链接读取只访问 B站和 GitHub，不会点星、不会发评论。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #888; font-size: 12px;")
        layout.addRow("", hint)

        group.setLayout(layout)
        return group

    def _create_limits_section(self) -> QGroupBox:
        """创建发送上限区域"""
        group = QGroupBox("发送上限")
        layout = QFormLayout()

        self.max_comments_spin = QSpinBox()
        self.max_comments_spin.setRange(0, 9999)
        layout.addRow("每日最大发送数（评论+回复）:", self.max_comments_spin)

        self.max_writes_spin = QSpinBox()
        self.max_writes_spin.setRange(1, 30)
        self.max_writes_spin.setSuffix(" 次")
        layout.addRow("单轮写操作上限:", self.max_writes_spin)

        hint = QLabel("自由 Agent 可以自己决定做什么，但仍受这些上限和 B站冷却保护。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #888; font-size: 12px;")
        layout.addRow("", hint)

        group.setLayout(layout)
        return group

    def _create_evolution_section(self) -> QGroupBox:
        """在线学习：把 B 站上的语言、梗、经验和知识沉淀成成长档案。"""
        group = QGroupBox("在线学习与成长")
        layout = QVBoxLayout()
        layout.setSpacing(10)

        desc = QLabel(
            "她会从 B 站公开评论和网友反馈里，自己提炼语言、梗、兴趣、"
            "互动经验和知识，形成会衰减的成长档案。核心人设文件不会被自动修改。"
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("color: #6b7a90; font-size: 12px;")
        layout.addWidget(desc)

        self.evolution_enabled_check = OptionSwitch("启用在线学习")
        layout.addWidget(self.evolution_enabled_check)
        self.anti_repetition_check = OptionSwitch(
            "发送前检查重复开头和口头禅（必要时自动改写）"
        )
        layout.addWidget(self.anti_repetition_check)

        form = QFormLayout()
        self.evolution_interval_spin = QSpinBox()
        self.evolution_interval_spin.setRange(1, 168)
        self.evolution_interval_spin.setSuffix(" 小时")
        form.addRow("自动学习间隔:", self.evolution_interval_spin)
        layout.addLayout(form)

        self.evolution_status_label = QLabel("还没有学习记录")
        self.evolution_status_label.setWordWrap(True)
        self.evolution_status_label.setStyleSheet("color: #6b7a90; font-size: 12px;")
        layout.addWidget(self.evolution_status_label)

        self.growth_list = QListWidget()
        self.growth_list.setObjectName("flatList")
        self.growth_list.setMinimumHeight(170)
        layout.addWidget(self.growth_list)

        buttons = QHBoxLayout()
        self.evolution_learn_btn = QPushButton("立即学习")
        self.evolution_learn_btn.setObjectName("primaryButton")
        self.evolution_learn_btn.setMinimumHeight(34)
        self.evolution_learn_btn.clicked.connect(self.run_evolution_now)
        buttons.addWidget(self.evolution_learn_btn)

        self.evolution_delete_btn = QPushButton("删除选中")
        self.evolution_delete_btn.setObjectName("ghostButton")
        self.evolution_delete_btn.clicked.connect(self.delete_selected_growth)
        buttons.addWidget(self.evolution_delete_btn)

        self.evolution_clear_btn = QPushButton("清空全部")
        self.evolution_clear_btn.setObjectName("ghostButton")
        self.evolution_clear_btn.clicked.connect(self.clear_growth)
        buttons.addWidget(self.evolution_clear_btn)
        buttons.addStretch()
        layout.addLayout(buttons)

        hint = QLabel(
            "条目会随使用和新鲜度加权、衰减；长期不用的会逐渐停用。"
            "「立即学习」会消耗一次模型调用。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #8a97a8; font-size: 11px;")
        layout.addWidget(hint)

        group.setLayout(layout)
        return group

    def set_ai_provider(self, provider):
        """由主窗口注入当前 AI 客户端（设置变化后会重建）。"""
        self._ai_provider = provider

    def _current_ai(self):
        if callable(self._ai_provider):
            try:
                return self._ai_provider()
            except Exception:  # noqa: BLE001
                return None
        return None

    def refresh_growth_list(self):
        """从数据库刷新成长档案列表与统计。"""
        if not hasattr(self, 'growth_list'):
            return
        self.growth_list.clear()
        if self.db is None:
            self.evolution_status_label.setText("数据库未连接")
            return
        try:
            items = self.db.get_growth_items(limit=50)
            counts = self.db.growth_counts()
        except Exception as exc:  # noqa: BLE001
            logger.debug(f'读取成长档案失败: {exc}')
            self.evolution_status_label.setText("读取成长档案失败")
            return
        for item in items:
            label = KIND_TITLES.get(item['kind'], item['kind'])
            text = f"[{label}] {item['title']}"
            row = QListWidgetItem(text)
            row.setData(Qt.ItemDataRole.UserRole, int(item['id']))
            row.setToolTip(
                f"{item['content']}\n\n权重 {item['weight']} · 使用 {item['use_count']} 次"
            )
            self.growth_list.addItem(row)
        total = sum(counts.values())
        last = last_learned_at()
        short_names = {
            'language': '语言', 'interest': '兴趣', 'interaction': '互动',
            'knowledge': '知识', 'value': '态度',
        }
        parts = [
            f"{short_names.get(kind, kind)} {count}"
            for kind, count in counts.items()
        ]
        summary = f"共 {total} 条" + (f"（{'、'.join(parts)}）" if parts else "")
        if last:
            summary += f" · 上次学习 {last:%m-%d %H:%M}"
        self.evolution_status_label.setText(summary or "还没有学习记录")

    def run_evolution_now(self):
        if self.db is None:
            QMessageBox.warning(self, "在线学习", "数据库未连接")
            return
        if self._evolution_worker is not None and self._evolution_worker.isRunning():
            return
        ai_client = self._current_ai()
        if ai_client is None:
            QMessageBox.warning(self, "在线学习", "请先配置 AI 模型")
            return
        self.evolution_learn_btn.setEnabled(False)
        self.evolution_status_label.setText("正在从最近的素材里学习…")
        worker = EvolutionWorker(ai_client, self.db, self.config, self)
        self._evolution_worker = worker
        worker.done.connect(self._on_evolution_done)
        worker.finished.connect(self._on_evolution_finished)
        worker.start()

    def _on_evolution_finished(self):
        self._evolution_worker = None
        self.evolution_learn_btn.setEnabled(True)
        self.refresh_growth_list()

    def _on_evolution_done(self, ok: bool, message: str, result: dict):
        self.refresh_growth_list()
        if ok:
            logger.info(f"🧬 {message}")
            QMessageBox.information(self, "在线学习", message)
        else:
            QMessageBox.warning(self, "在线学习", message)

    def delete_selected_growth(self):
        if self.db is None:
            return
        row = self.growth_list.currentItem()
        if row is None:
            return
        item_id = row.data(Qt.ItemDataRole.UserRole)
        if item_id is None:
            return
        self.db.delete_growth_item(int(item_id))
        self.refresh_growth_list()

    def clear_growth(self):
        if self.db is None:
            return
        if QMessageBox.question(
            self, "清空成长档案",
            "确定删除全部成长条目吗？核心人设和日记不会受影响。",
        ) != QMessageBox.StandardButton.Yes:
            return
        self.db.clear_growth_items()
        self.refresh_growth_list()

    def _create_about_section(self) -> QGroupBox:
        """创建关于与更新区域"""
        group = QGroupBox("关于与更新")
        layout = QVBoxLayout()
        layout.setSpacing(8)

        version_label = QLabel(f"鲸语 · AI 运营助手  v{APP_VERSION}")
        version_label.setStyleSheet("font-weight: 600;")
        layout.addWidget(version_label)

        hint = QLabel("从 GitHub Releases 检查新版本；便携版下载完成后会自动替换文件并重启。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #888; font-size: 12px;")
        layout.addWidget(hint)

        button_layout = QHBoxLayout()
        self.check_update_btn = QPushButton("检查更新")
        self.check_update_btn.setIcon(load_icon('update'))
        self.check_update_btn.setMinimumHeight(36)
        self.check_update_btn.clicked.connect(self.check_update_requested.emit)
        button_layout.addWidget(self.check_update_btn)

        repo_button = QPushButton("GitHub 仓库")
        repo_button.setIcon(load_icon('info'))
        repo_button.setMinimumHeight(36)
        repo_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(REPOSITORY_URL)))
        button_layout.addWidget(repo_button)
        button_layout.addStretch()
        layout.addLayout(button_layout)

        group.setLayout(layout)
        return group

    def _create_advanced_section(self) -> QGroupBox:
        """创建回复与私信设置区域。"""
        group = QGroupBox("评论与私信")
        layout = QVBoxLayout()
        layout.setSpacing(10)

        scope_layout = QHBoxLayout()
        scope_layout.addWidget(QLabel("评论回复范围"))
        self.reply_scope_tabs = QTabBar()
        self.reply_scope_tabs.setObjectName('choice')
        self.reply_scope_tabs.setAccessibleName('评论回复范围')
        self.reply_scope_tabs.setDrawBase(False)
        self.reply_scope_tabs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reply_scope_tabs.addTab("只回主人")
        self.reply_scope_tabs.addTab("所有人")
        scope_layout.addWidget(self.reply_scope_tabs)
        scope_layout.addStretch()
        layout.addLayout(scope_layout)

        self.comment_monitor_check = OptionSwitch("启用评论监听（检测回复和@）")
        layout.addWidget(self.comment_monitor_check)
        self.auto_reply_check = OptionSwitch("自动回复评论")
        layout.addWidget(self.auto_reply_check)
        self.like_replied_comment_check = OptionSwitch("回复后顺手给网友评论点赞")
        layout.addWidget(self.like_replied_comment_check)
        self.reply_private_messages_check = OptionSwitch("允许回复私信")
        layout.addWidget(self.reply_private_messages_check)

        group.setLayout(layout)
        return group

    def _create_support_section(self):
        group = QGroupBox("自主浏览与分享")
        layout = QVBoxLayout()
        layout.setSpacing(8)
        self.coin_check = OptionSwitch('允许自主投币')
        self.follow_check = OptionSwitch('允许自主关注 UP 主')
        layout.addWidget(self.coin_check)
        hint = QLabel('使用账号硬币，无每日上限。同一视频每轮只决定一次，已投的硬币会抵扣。')
        hint.setWordWrap(True)
        hint.setObjectName('cardSubtitle')
        layout.addWidget(hint)
        layout.addWidget(self.follow_check)
        mention_layout = QHBoxLayout()
        mention_layout.addWidget(QLabel("提及主人的分数阈值"))
        self.owner_mention_score_spin = QSpinBox()
        self.owner_mention_score_spin.setRange(0, 20)
        self.owner_mention_score_spin.setSuffix("分")
        mention_layout.addWidget(self.owner_mention_score_spin)
        mention_layout.addStretch()
        layout.addLayout(mention_layout)
        mention_hint = QLabel(
            "满分 20 分，超过阈值可在评论里 @ 主人。"
            "由模型决定是否提及。"
        )
        mention_hint.setWordWrap(True)
        mention_hint.setStyleSheet("color: #888; font-size: 12px;")
        layout.addWidget(mention_hint)

        group.setLayout(layout)
        return group

    def _create_schedule_section(self) -> QGroupBox:
        """自动运行、回复检查和 DeepSeek 闲时段。"""
        group = QGroupBox("自动运行与 DeepSeek 闲时")
        layout = QFormLayout()

        self.browse_interval_min_spin = QSpinBox()
        self.browse_interval_min_spin.setRange(5, 1440)
        self.browse_interval_max_spin = QSpinBox()
        self.browse_interval_max_spin.setRange(5, 1440)
        browse_layout = QHBoxLayout()
        browse_layout.addWidget(self.browse_interval_min_spin)
        browse_layout.addWidget(QLabel("至"))
        browse_layout.addWidget(self.browse_interval_max_spin)
        browse_layout.addWidget(QLabel("分钟，随机运行一次"))
        layout.addRow("巡视间隔:", browse_layout)

        self.reply_check_interval_spin = QSpinBox()
        self.reply_check_interval_spin.setRange(1, 60)
        self.reply_check_interval_spin.setSuffix(" 分钟")
        layout.addRow("回复检查间隔:", self.reply_check_interval_spin)

        self.deepseek_offpeak_check = OptionSwitch("仅在 DeepSeek API 闲时自动运行")
        layout.addRow("", self.deepseek_offpeak_check)
        self.deepseek_offpeak_windows_input = QLineEdit()
        self.deepseek_offpeak_windows_input.setPlaceholderText(
            "00:00-09:00,12:00-14:00,18:00-24:00"
        )
        preset_button = QPushButton("恢复 DeepSeek 官方闲时")
        preset_button.clicked.connect(self.set_deepseek_offpeak_preset)
        offpeak_layout = QHBoxLayout()
        offpeak_layout.addWidget(self.deepseek_offpeak_windows_input, 1)
        offpeak_layout.addWidget(preset_button)
        layout.addRow("工作日闲时段:", offpeak_layout)
        layout.addRow("", QLabel(
            "回复检查不受闲时限制；默认按北京时间工作日 09-12、14-18 高峰设置，周末全天按闲时处理。法定节假日请按实际情况调整时段。"
        ))
        group.setLayout(layout)
        return group

    def set_deepseek_offpeak_preset(self):
        self.deepseek_offpeak_check.setChecked(True)
        self.deepseek_offpeak_windows_input.setText(
            '00:00-09:00,12:00-14:00,18:00-24:00'
        )

    def load_settings(self):
        """加载设置"""
        self.owner_uid_input.setText(self.config.get('bilibili.owner_uid', ''))
        self.owner_name_input.setText(self.config.get('bilibili.owner_name', ''))

        self.persona_name_input.setText(self.config.get('persona.name', 'AI娘'))
        persona_file = self.config.get('persona.persona_file', 'data/persona.md')
        try:
            from pathlib import Path
            if Path(persona_file).exists():
                self.persona_desc_text.setPlainText(Path(persona_file).read_text(encoding='utf-8'))
        except OSError:
            pass
        self.persona_enabled_check.setChecked(self.config.get('persona.enabled', True))

        provider = self.config.get('ai.provider', 'openai')
        index = self.ai_provider_combo.findText(provider)
        if index >= 0:
            self.ai_provider_combo.setCurrentIndex(index)
        self.api_key_input.setText(self.config.get('ai.api_key', ''))
        self.model_input.setText(self.config.get('ai.model', ''))
        self.base_url_input.setText(self.config.get('ai.base_url', ''))

        self.evolution_enabled_check.setChecked(
            self.config.get('evolution.enabled', True)
        )
        self.anti_repetition_check.setChecked(
            self.config.get('evolution.anti_repetition', True)
        )
        try:
            learn_hours = int(self.config.get('evolution.learn_interval_hours', 12))
        except (TypeError, ValueError):
            learn_hours = 12
        self.evolution_interval_spin.setValue(max(1, min(168, learn_hours)))
        self.refresh_growth_list()

        self.max_comments_spin.setValue(self.config.get('limits.max_comments_per_day', 60))
        try:
            max_writes = int(self.config.get('limits.max_writes_per_round', 8))
        except (TypeError, ValueError):
            max_writes = 8
        self.max_writes_spin.setValue(max(1, min(30, max_writes)))
        try:
            ai_timeout = int(self.config.get('ai.timeout_seconds', 60))
        except (TypeError, ValueError):
            ai_timeout = 60
        self.ai_timeout_spin.setValue(max(10, min(300, ai_timeout)))
        try:
            ai_retries = int(self.config.get('ai.max_retries', 2))
        except (TypeError, ValueError):
            ai_retries = 2
        self.ai_retries_spin.setValue(max(0, min(5, ai_retries)))
        try:
            max_output = int(self.config.get('ai.max_output_tokens', 8000))
        except (TypeError, ValueError):
            max_output = 8000
        self.ai_max_output_spin.setValue(max(1000, min(32000, max_output)))
        keywords = self.config.get('search.keywords', [])
        if isinstance(keywords, str):
            keywords = [line.strip() for line in keywords.splitlines() if line.strip()]
        if not isinstance(keywords, (list, tuple)):
            keywords = []
        self.video_keywords_input.setPlainText(
            '\n'.join(str(item).strip() for item in keywords if str(item).strip())
        )
        try:
            max_videos = int(self.config.get('limits.max_videos_per_run', 20))
        except (TypeError, ValueError):
            max_videos = 20
        self.max_videos_spin.setValue(max(1, min(50, max_videos)))
        mode = self.config.get('analysis.transcription_mode', 'off')
        index = self.transcription_mode_combo.findData(mode)
        if index >= 0:
            self.transcription_mode_combo.setCurrentIndex(index)
        local_model = self.config.get(
            'analysis.local_transcription_model', 'medium'
        )
        local_index = self.local_model_combo.findData(local_model)
        if local_index >= 0:
            self.local_model_combo.setCurrentIndex(local_index)
        self.web_search_check.setChecked(
            self.config.get('web_search.enabled', True)
        )
        self.link_reader_check.setChecked(
            self.config.get('link_reader.enabled', True)
        )
        self.allow_bilibili_link_check.setChecked(
            self.config.get('link_reader.allow_bilibili', True)
        )
        self.allow_github_link_check.setChecked(
            self.config.get('link_reader.allow_github', True)
        )
        provider_index = self.web_search_provider_combo.findData(
            self.config.get('web_search.provider', 'bing')
        )
        if provider_index >= 0:
            self.web_search_provider_combo.setCurrentIndex(provider_index)
        self.web_search_api_key_input.setText(
            self.config.get('web_search.api_key', '') or ''
        )
        self.web_search_api_url_input.setText(
            self.config.get('web_search.api_url', '') or ''
        )
        self.searxng_url_input.setText(
            self.config.get('web_search.searxng_url', '') or ''
        )
        try:
            search_timeout = int(self.config.get('web_search.timeout_seconds', 10))
        except (TypeError, ValueError):
            search_timeout = 10
        self.web_search_timeout_spin.setValue(max(3, min(60, search_timeout)))
        self.comment_monitor_check.setChecked(self.config.get('interaction.comment_monitor', False))
        scope = resolve_reply_scope(self.config)
        scope_index = 0 if scope == 'owner' else 1
        if scope_index >= 0:
            self.reply_scope_tabs.setCurrentIndex(scope_index)
        self.auto_reply_check.setChecked(self.config.get('interaction.auto_reply', True))
        self.coin_check.setChecked(self.config.get('interaction.autonomous_coin', False))
        self.follow_check.setChecked(self.config.get('interaction.autonomous_follow', False))
        self.like_replied_comment_check.setChecked(
            self.config.get('interaction.like_replied_comments', True)
        )
        self.reply_private_messages_check.setChecked(
            self.config.get('interaction.reply_private_messages', True)
        )
        try:
            mention_score = int(
                self.config.get('limits.min_score_to_mention_owner', 13)
            )
        except (TypeError, ValueError):
            mention_score = 13
        self.owner_mention_score_spin.setValue(max(0, min(20, mention_score)))

        self.browse_interval_min_spin.setValue(
            self.config.get('schedule.browse_interval_min_minutes', 60)
        )
        self.browse_interval_max_spin.setValue(
            self.config.get('schedule.browse_interval_max_minutes', 120)
        )
        self.reply_check_interval_spin.setValue(
            self.config.get('schedule.reply_check_interval_minutes', 1)
        )
        self.deepseek_offpeak_check.setChecked(
            self.config.get('schedule.deepseek_offpeak_only', True)
        )
        self.deepseek_offpeak_windows_input.setText(
            self.config.get(
                'schedule.deepseek_offpeak_windows',
                '00:00-09:00,12:00-14:00,18:00-24:00'
            )
        )
        self._apply_tooltips()

    def sync_mention_score(self, value=None):
        """从仪表盘同步 @主人分数阈值，不触发保存。"""
        if not hasattr(self, 'owner_mention_score_spin'):
            return
        if value is None:
            try:
                value = int(self.config.get(
                    'limits.min_score_to_mention_owner', 13
                ))
            except (TypeError, ValueError):
                value = 13
        value = max(0, min(20, int(value)))
        if self.owner_mention_score_spin.value() == value:
            return
        self.owner_mention_score_spin.blockSignals(True)
        self.owner_mention_score_spin.setValue(value)
        self.owner_mention_score_spin.blockSignals(False)

    def _apply_tooltips(self):
        """给关键设置项补充悬浮说明"""
        tips = {
            self.owner_mention_score_spin: (
                "视频评分 0-20。模型会在分数超过阈值时自己写 @ 主人；\n"
                "程序不会自动加 @、也不会删 @。例如设为 13：14 分以上由模型自行判断是否 @。"
            ),
            self.max_comments_spin: (
                "每天允许发送的评论 + 回复总数，达到后当天停止发送。\n"
                "B站自身的 12014 冷却仍会生效。"
            ),
            self.max_videos_spin: (
                "每轮大致浏览的视频数量，只是偏好，AI 可以自己决定多看或少看。"
            ),
            self.browse_interval_min_spin: (
                "自动巡视的最短间隔。间隔太短容易触发 B站风控，建议 30 分钟以上。"
            ),
            self.browse_interval_max_spin: (
                "自动巡视的最长间隔，实际会在最小与最大之间随机。"
            ),
            self.reply_check_interval_spin: (
                "多久检查一次新回复、@ 和私信。"
            ),
            self.reply_scope_tabs: (
                "只回主人：只回复主人；所有人：网友也可以回复。"
            ),
            self.comment_monitor_check: (
                "开启后才会检测别人对作品的回复和 @。"
            ),
            self.auto_reply_check: (
                "检测到新回复后是否自动发送回复；关闭则只提醒不回复。"
            ),
            self.reply_private_messages_check: (
                "是否自动回复私信。B站官方系统会话会自动跳过。"
            ),
            self.video_keywords_input: (
                "每行一个搜索关键词，AI 会参考这些偏好决定看什么。"
            ),
            self.transcription_mode_combo: (
                "视频没有字幕时，是否用语音识别生成文字。本地模式不上传音频。"
            ),
            self.local_model_combo: (
                "本地 Whisper 模型大小。模型越大越准，但内存/CPU 占用越高；\n"
                "medium 约 1.5GB，small 约 460MB，base 约 140MB，tiny 约 75MB。"
            ),
        }
        for widget, text in tips.items():
            try:
                widget.setToolTip(text)
            except (AttributeError, RuntimeError):
                continue

    def save_settings(self, silent=False):
        """保存设置（一次性写盘）。"""
        try:
            self._autosave_timer.stop()
            previous = dict(self.config.get('schedule', {}))
            with self.config.batch():
                self._apply_settings_to_config()
            if previous != self.config.get('schedule', {}):
                self.schedule_settings_saved.emit()
            self.ai_settings_saved.emit()
            self.analysis_settings_saved.emit()

            from datetime import datetime
            self.save_status.setText(f'已保存  {datetime.now():%H:%M:%S}')
            logger.info("设置已保存")
        except Exception as e:
            self.save_status.setText('保存失败，请重试')
            QMessageBox.critical(self, "错误", f"保存设置失败:\n{e}")
            logger.error(f"保存设置失败: {e}")

    def _apply_settings_to_config(self):
        """把界面值写进配置对象；由 save_settings 统一提交。"""
        self.config.set('bilibili.owner_uid', self.owner_uid_input.text())

        self.config.set('bilibili.owner_name', self.owner_name_input.text())

        self.config.set('persona.name', self.persona_name_input.text())
        self.config.set('persona.enabled', self.persona_enabled_check.isChecked())
        persona_file = self.config.get('persona.persona_file', 'data/persona.md')
        from pathlib import Path
        # 无关设置触发自动保存时，不要把编辑器里旧的人设写回磁盘。
        document = self.persona_desc_text.document()
        if document.isModified() or not Path(persona_file).exists():
            Path(persona_file).parent.mkdir(parents=True, exist_ok=True)
            Path(persona_file).write_text(self.persona_desc_text.toPlainText(), encoding='utf-8')
            document.setModified(False)

        self.config.set('ai.provider', self.ai_provider_combo.currentText())
        self.config.set('ai.api_key', self.api_key_input.text().strip())
        self.config.set('ai.model', self.model_input.text())
        self.config.set('ai.base_url', self.base_url_input.text())
        self.config.set('evolution.enabled', self.evolution_enabled_check.isChecked())
        self.config.set(
            'evolution.anti_repetition', self.anti_repetition_check.isChecked()
        )
        self.config.set(
            'evolution.learn_interval_hours', self.evolution_interval_spin.value()
        )
        self.config.set('ai.timeout_seconds', self.ai_timeout_spin.value())
        self.config.set('ai.max_retries', self.ai_retries_spin.value())
        self.config.set('ai.max_output_tokens', self.ai_max_output_spin.value())

        self.config.set('limits.max_comments_per_day', self.max_comments_spin.value())
        self.config.set('limits.max_writes_per_round', self.max_writes_spin.value())
        self.config.set('interaction.autonomous_coin', self.coin_check.isChecked())
        self.config.set('interaction.autonomous_follow', self.follow_check.isChecked())
        self.config.set('limits.max_videos_per_run', self.max_videos_spin.value())
        keywords = [
            line.strip()
            for line in self.video_keywords_input.toPlainText().splitlines()
            if line.strip()
        ]
        self.config.set('search.keywords', keywords)
        self.config.set(
            'analysis.transcription_mode',
            self.transcription_mode_combo.currentData() or 'off',
        )
        self.config.set(
            'analysis.local_transcription_model',
            self.local_model_combo.currentData() or 'medium',
        )
        self.config.set(
            'web_search.enabled', self.web_search_check.isChecked()
        )
        self.config.set(
            'web_search.provider',
            self.web_search_provider_combo.currentData() or 'bing',
        )
        self.config.set(
            'web_search.api_key',
            self.web_search_api_key_input.text().strip(),
        )
        self.config.set(
            'web_search.api_url',
            self.web_search_api_url_input.text().strip(),
        )
        self.config.set(
            'web_search.searxng_url',
            self.searxng_url_input.text().strip(),
        )
        self.config.set(
            'web_search.timeout_seconds',
            self.web_search_timeout_spin.value(),
        )
        link_reader_enabled = self.link_reader_check.isChecked()
        self.config.set('link_reader.enabled', link_reader_enabled)
        self.config.set(
            'link_reader.allow_bilibili',
            link_reader_enabled and self.allow_bilibili_link_check.isChecked(),
        )
        self.config.set(
            'link_reader.allow_github',
            link_reader_enabled and self.allow_github_link_check.isChecked(),
        )
        self.config.set('interaction.comment_monitor', self.comment_monitor_check.isChecked())
        apply_reply_scope(
            self.config, 'owner' if self.reply_scope_tabs.currentIndex() == 0 else 'all'
        )
        self.config.set('interaction.auto_reply', self.auto_reply_check.isChecked())
        self.config.set(
            'interaction.like_replied_comments',
            self.like_replied_comment_check.isChecked(),
        )
        self.config.set(
            'interaction.reply_private_messages',
            self.reply_private_messages_check.isChecked(),
        )
        self.config.set(
            'limits.min_score_to_mention_owner',
            self.owner_mention_score_spin.value(),
        )

        interval_min = self.browse_interval_min_spin.value()
        interval_max = self.browse_interval_max_spin.value()
        self.config.set('schedule.browse_interval_min_minutes', min(interval_min, interval_max))
        self.config.set('schedule.browse_interval_max_minutes', max(interval_min, interval_max))
        self.config.set('schedule.reply_check_interval_minutes', self.reply_check_interval_spin.value())
        self.config.set('schedule.deepseek_offpeak_only', self.deepseek_offpeak_check.isChecked())
        self.config.set(
            'schedule.deepseek_offpeak_windows',
            self.deepseek_offpeak_windows_input.text().strip()
        )

    def on_transcription_mode_changed(self):
        self._update_transcription_controls()
        self.auto_save()

    def _update_transcription_controls(self):
        mode = self.transcription_mode_combo.currentData()
        is_cloud = mode == 'cloud'
        is_local = mode == 'local'
        for widget in (
            self.cloud_stt_base_url_input,
            self.cloud_stt_api_key_input,
            self.cloud_stt_model_input,
        ):
            widget.setEnabled(is_cloud)
        self.transcription_setup_btn.setEnabled(is_local)
        self.local_model_combo.setEnabled(is_local)

    def open_local_model_dir(self):
        """Create and open the folder for manually downloaded model files."""
        target = Path('data/models/faster-whisper') / (
            self.local_model_combo.currentData() or 'medium'
        )
        target.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.resolve())))

    def setup_local_transcription(self):
        """Install faster-whisper and download the chosen model on demand."""
        if getattr(self, '_transcription_worker', None) and self._transcription_worker.isRunning():
            return
        model_name = self.local_model_combo.currentData() or 'medium'
        self.transcription_setup_btn.setEnabled(False)
        self.transcription_status_label.setText(
            f"正在准备 {model_name} 模型，首次下载可能需要一些时间..."
        )
        self._transcription_worker = TranscriptionSetupWorker(model_name)
        self._transcription_worker.status.connect(self.transcription_status_label.setText)
        self._transcription_worker.setup_complete.connect(self.on_transcription_setup_complete)
        self._transcription_worker.start()

    def _refresh_transcription_state(self):
        """Show whether the local model files are complete on disk."""
        model_name = self.local_model_combo.currentData() or 'medium'
        try:
            from core.audio_transcriber import LocalAudioTranscriber
            path = LocalAudioTranscriber.local_model_path(
                Path('data/models/faster-whisper'), model_name
            )
        except Exception:  # noqa: BLE001
            path = None
        if path:
            self.transcription_state_label.setText(
                f"✅ 本地语音模型已就绪（{model_name}），可以开始本地转写"
            )
            self.transcription_state_label.setStyleSheet(
                "color: #1a7f37; font-weight: 600;"
            )
            self.transcription_setup_btn.setText("重新检测本地模型")
        else:
            self.transcription_state_label.setText(
                "本地语音模型未下载或文件不完整"
            )
            self.transcription_state_label.setStyleSheet(
                "color: #9a6700; font-weight: 600;"
            )
            self.transcription_setup_btn.setText("下载本地识别组件和模型")

    def on_transcription_setup_complete(self, success: bool, message: str):
        self.transcription_setup_btn.setEnabled(True)
        self.transcription_status_label.setText(message)
        if success:
            model_name = self.local_model_combo.currentData() or 'medium'
            self.transcription_state_label.setText(
                f"✅ 本地语音模型加载成功（{model_name}）"
            )
            self.transcription_state_label.setStyleSheet(
                "color: #1a7f37; font-weight: 600;"
            )
            self.transcription_setup_btn.setText("重新检测本地模型")
            self.config.set('analysis.transcription_mode', 'local')
            self.config.set('analysis.local_transcription_model', model_name)
            self.config.set('analysis.local_transcription_enabled', True)
            self.config.set('analysis.local_transcription_model', 'medium')
            mode_index = self.transcription_mode_combo.findData('local')
            if mode_index >= 0:
                self.transcription_mode_combo.setCurrentIndex(mode_index)
            self._update_transcription_controls()
            self.analysis_settings_saved.emit()
            QMessageBox.information(self, "本地识别已就绪", message)
        else:
            QMessageBox.warning(self, "本地识别准备失败", message)

    def reset_to_default(self):
        """恢复默认设置"""
        reply = QMessageBox.question(
            self,
            "确认",
            "确定要恢复默认设置吗？\n当前设置将被覆盖。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )

        if reply == QMessageBox.StandardButton.Yes:
            self._autosave_timer.stop()
            self._loading = True
            try:
                self.config.create_default_config()
                self.load_settings()
            finally:
                self._loading = False
            self.save_status.setText('已恢复默认设置')
            self.schedule_settings_saved.emit()
            self.ai_settings_saved.emit()
            self.analysis_settings_saved.emit()
            QMessageBox.information(self, "完成", "已恢复默认设置")
    def _create_persona_section(self) -> QGroupBox:
        """创建人设设置区域"""
        group = QGroupBox("人设设置")
        layout = QVBoxLayout()
        layout.setSpacing(10)

        # 人设名称
        name_layout = QHBoxLayout()
        name_layout.addWidget(QLabel("角色名称:"))
        self.persona_name_input = QLineEdit()
        self.persona_name_input.setPlaceholderText("例如: 鲸鱼娘")
        name_layout.addWidget(self.persona_name_input)
        layout.addLayout(name_layout)

        # 人设描述
        layout.addWidget(QLabel("人设描述:"))
        self.persona_desc_text = QTextEdit()
        self.persona_desc_text.setPlaceholderText(
            "详细描述角色性格、说话风格、特点等...\n\n"
            "例如：\n"
            "- 性格：傲娇、活泼\n"
            "- 口头禅：哼！\n"
            "- 特点：喜欢吃饭\n"
            "- 说话风格：带点任性但很关心主人"
        )
        self.persona_desc_text.setMinimumHeight(150)
        layout.addWidget(self.persona_desc_text)

        # 启用开关
        self.persona_enabled_check = OptionSwitch("启用自定义人设")
        layout.addWidget(self.persona_enabled_check)

        group.setLayout(layout)
        return group
