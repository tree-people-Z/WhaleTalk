"""仪表盘：今日数据、最近动作、账号与风控。"""

from datetime import datetime
from time import monotonic

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QDialog, QFrame, QGroupBox, QHBoxLayout, QLabel, QListWidget, QProgressBar,
    QPlainTextEdit,
    QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)
from loguru import logger

from core.self_evolution import last_learned_at
from gui.icons import load_icon


class Sparkline(QWidget):
    """极简趋势线：只表达走向，不画坐标轴。"""

    def __init__(self, color: str = '#287C78', parent=None):
        super().__init__(parent)
        self._values = []
        self._color = QColor(color)
        self.setFixedHeight(29)
        self.setMinimumWidth(80)

    def set_values(self, values, color: str = ''):
        self._values = [float(value or 0) for value in (values or [])]
        if color:
            self._color = QColor(color)
        self.update()

    def paintEvent(self, event):  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        values = self._values
        if len(values) < 2:
            painter.end()
            return
        width = self.width() - 2
        height = self.height() - 6
        top = 3
        maximum = max(values) or 1.0
        minimum = min(values)
        span = max(1.0, maximum - minimum)
        step = width / (len(values) - 1)
        points = [
            (
                1 + index * step,
                top + height - (value - minimum) / span * height,
            )
            for index, value in enumerate(values)
        ]

        area = QPainterPath()
        area.moveTo(points[0][0], top + height)
        for x, y in points:
            area.lineTo(x, y)
        area.lineTo(points[-1][0], top + height)
        area.closeSubpath()
        fill = QColor(self._color)
        fill.setAlpha(28)
        painter.fillPath(area, fill)

        pen = QPen(self._color, 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        path = QPainterPath()
        path.moveTo(*points[0])
        for point in points[1:]:
            path.lineTo(*point)
        painter.drawPath(path)
        painter.end()


class DashboardTab(QWidget):
    """首页概览：KPI、最近动作、账号与风控。"""

    mention_score_changed = pyqtSignal(int)

    def __init__(self, analyzer, bili_api, config, db):
        super().__init__()
        self.analyzer = analyzer
        self.bili_api = bili_api
        self.config = config
        self.db = db
        self._status_provider = None
        self._notification_provider = None
        self._kpis = {}
        self._sparklines = {}
        self.init_ui()

    def set_analyzer(self, analyzer):
        self.analyzer = analyzer
        self.update_dashboard()

    def set_bili_api(self, bili_api):
        self.bili_api = bili_api
        self.update_dashboard()

    def set_status_provider(self, provider):
        self._status_provider = provider

    def set_notification_provider(self, provider):
        self._notification_provider = provider

    # ------------------------------------------------------------------ UI
    def init_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setSpacing(16)
        layout.setContentsMargins(0, 4, 4, 4)

        layout.addLayout(self._create_kpi_row())

        middle = QHBoxLayout()
        middle.setSpacing(16)
        middle.addWidget(self._create_recent_actions_group(), 1)
        middle.addWidget(self._create_account_panel())
        layout.addLayout(middle, 1)

        self.notifications = self._create_notifications_group()
        layout.addWidget(self.notifications)

        scroll.setWidget(content)
        outer.addWidget(scroll)

        self.update_timer = QTimer(self)
        self.update_timer.timeout.connect(self._refresh_visible)
        self.update_timer.start(15000)
        self.update_dashboard()

    def _create_kpi_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(14)
        for key, title, color in (
            ('sent', '今日发言', '#078677'),
            ('runs', '今日巡视', '#775AD2'),
            ('coins', '今日投币', '#CD7D0B'),
            ('follows', '新增关注', '#039882'),
        ):
            card = QFrame()
            card.setObjectName('kpiCard')
            card.setProperty('metric', key)
            card.setMinimumHeight(106)
            box = QVBoxLayout(card)
            box.setContentsMargins(16, 14, 16, 12)
            box.setSpacing(4)

            head = QHBoxLayout()
            head.setSpacing(8)
            label = QLabel(title)
            label.setObjectName('kpiLabel')
            head.addWidget(label)
            head.addSpacing(14)
            hint = QLabel('')
            hint.setObjectName('kpiHint')
            box.addLayout(head)

            value = QLabel('0')
            value.setObjectName('kpiValue')
            box.addWidget(value)
            box.addWidget(hint)

            spark = Sparkline(color)
            head.addWidget(spark, 1)
            spark.setToolTip('近 7 天趋势，最右侧是今天')

            self._kpis[key] = {'value': value, 'hint': hint}
            self._sparklines[key] = spark
            row.addWidget(card, 1)
        return row

    def _create_recent_actions_group(self) -> QGroupBox:
        group = QGroupBox("最近动作")
        layout = QVBoxLayout()
        layout.setSpacing(10)

        head = QHBoxLayout()
        self.recent_subtitle = QLabel("暂无记录")
        self.recent_subtitle.setObjectName('cardSubtitle')
        head.addWidget(self.recent_subtitle)
        head.addStretch()
        self.logs_btn = QPushButton('运行日志')
        self.logs_btn.setIcon(load_icon('console'))
        head.addWidget(self.logs_btn)
        layout.addLayout(head)

        self.recent_list = QListWidget()
        self.recent_list.setObjectName('flatList')
        self.recent_list.setMinimumHeight(224)
        self.recent_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.recent_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.recent_list.setCursor(Qt.CursorShape.PointingHandCursor)
        self.recent_list.itemClicked.connect(self._session_details)
        self.recent_list.itemActivated.connect(self._session_details)
        self.recent_list.setMouseTracking(True)
        layout.addWidget(self.recent_list)

        group.setLayout(layout)
        return group

    def _create_account_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName('sidePanel')
        panel.setFixedWidth(310)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(7)

        title = QLabel("运行状态")
        title.setObjectName('panelTitle')
        layout.addWidget(title)

        self.login_state_label = QLabel("未登录 B 站")
        self.login_state_label.setObjectName('statusPill')
        self.login_state_label.setProperty('state', 'off')
        layout.addWidget(self.login_state_label)

        self.account_label = QLabel("UID：--")
        self.account_label.setObjectName('cardSubtitle')
        layout.addWidget(self.account_label)

        layout.addSpacing(6)
        quota_head = QHBoxLayout()
        quota_head.addWidget(self._muted_label("今日评论配额"))
        quota_head.addStretch()
        self.quota_label = self._muted_label("0 / 60")
        quota_head.addWidget(self.quota_label)
        layout.addLayout(quota_head)

        self.quota_bar = QProgressBar()
        self.quota_bar.setObjectName('quotaBar')
        self.quota_bar.setRange(0, 100)
        self.quota_bar.setTextVisible(False)
        self.quota_bar.setFixedHeight(8)
        layout.addWidget(self.quota_bar)

        self.risk_label = self._muted_label("风控：正常")
        layout.addWidget(self.risk_label)
        self.next_run_label = self._muted_label("自动运营：未启动")
        self.next_run_label.setWordWrap(True)
        layout.addWidget(self.next_run_label)
        self.growth_label = self._muted_label("成长档案：暂无")
        layout.addWidget(self.growth_label)

        layout.addSpacing(8)
        divider = QFrame()
        divider.setObjectName('divider')
        divider.setFixedHeight(1)
        layout.addWidget(divider)
        layout.addSpacing(6)

        self.support_label = QLabel()
        self.support_label.setObjectName('supportSummary')
        self.support_label.setToolTip('自主浏览权限。可在互动设置中单独开关。')
        layout.addWidget(self.support_label)
        self.interaction_btn = QPushButton("互动设置")
        self.interaction_btn.setIcon(load_icon('settings'))
        layout.addWidget(self.interaction_btn)

        mention_row = QHBoxLayout()
        mention_row.addWidget(self._muted_label("@主人阈值"))
        self.mention_spin = QSpinBox()
        self.mention_spin.setRange(0, 20)
        self.mention_spin.setSuffix(" 分")
        try:
            threshold = int(
                self.config.get('limits.min_score_to_mention_owner', 13)
            )
        except (TypeError, ValueError):
            threshold = 13
        self.mention_spin.setValue(max(0, min(20, threshold)))
        self.mention_spin.valueChanged.connect(self._update_mention_score)
        mention_row.addWidget(self.mention_spin)
        layout.addLayout(mention_row)

        layout.addStretch()
        return panel

    def _create_notifications_group(self) -> QGroupBox:
        group = QGroupBox("消息与互动")
        layout = QVBoxLayout()

        self.notification_list = QListWidget()
        self.notification_list.setObjectName('flatList')
        self.notification_list.setMinimumHeight(64)
        self.notification_list.setMaximumHeight(110)
        layout.addWidget(self.notification_list)

        self.no_notification_label = QLabel("暂无待处理通知")
        self.no_notification_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.no_notification_label.setObjectName('cardSubtitle')
        layout.addWidget(self.no_notification_label)

        group.setLayout(layout)
        return group

    @staticmethod
    def _muted_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName('cardSubtitle')
        return label

    # --------------------------------------------------------------- update
    def invalidate(self):
        self._refresh_after = 0
        self._refresh_visible()

    def _refresh_visible(self):
        if self.isVisible() and not self.window().isMinimized():
            self.update_dashboard()

    def update_dashboard(self):
        try:
            fresh = monotonic() >= getattr(self, '_refresh_after', 0)
            if fresh:
                self._update_kpis()
                self._update_recent_actions()
                self._refresh_after = monotonic() + 2
            self._update_account_panel(fresh)
            self._update_notifications()
        except Exception as exc:  # noqa: BLE001
            logger.debug(f'更新仪表盘失败: {exc}')

    def _status_state(self) -> dict:
        if self._status_provider is None:
            return {}
        try:
            return self._status_provider() or {}
        except Exception as exc:  # noqa: BLE001
            logger.debug(f'读取运行状态失败: {exc}')
            return {}

    def _notifications(self) -> list:
        if self._notification_provider is None:
            return []
        try:
            return list(self._notification_provider() or [])
        except Exception as exc:  # noqa: BLE001
            logger.debug(f'读取通知失败: {exc}')
            return []

    def _update_kpis(self):
        stats = self.db.get_statistics() if self.db else {}
        series = (
            self.db.get_activity_days(7)
            if self.db else {'posts': [], 'replies': [], 'sent': [], 'runs': []}
        )
        today_runs = (series.get('runs') or [0])[-1]
        coins = series.get("coins") or [0]
        follows = series.get("follows") or [0]
        self.support_label.setText(
            '投币{}    关注{}'.format(*[
                '已开启' if self.config.get('interaction.autonomous_' + key, False) else '已关闭'
                for key in ('coin', 'follow')
            ])
        )

        cards = {
            'sent': (
                stats.get('today_comments', 0),
                f"评论 {stats.get('today_posts', 0)} · 回复 {stats.get('today_replies', 0)}",
                series.get('sent'),
                '',
            ),
            'runs': (
                today_runs,
                f"累计 {stats.get('total_agent_runs', 0)} 轮",
                series.get('runs'),
                '',
            ),
            'coins': (f'{coins[-1]} 枚', f'近 7 天共 {sum(coins)} 枚', coins, ''),
            'follows': (f'{follows[-1]} 人', f'近 7 天共 {sum(follows)} 人', follows, ''),
        }
        for key, (value, hint, values, color) in cards.items():
            self._kpis[key]['value'].setText(str(value))
            self._kpis[key]['hint'].setText(hint)
            self._sparklines[key].set_values(values or [0, 0], color)

    def _session_details(self, item):
        detail = item.data(Qt.ItemDataRole.UserRole)
        if not detail:
            return
        if getattr(self, '_showing_detail', False):
            return
        self._showing_detail = True
        dialog = QDialog(self)
        dialog.setWindowTitle('本轮记录')
        dialog.resize(680, 470)
        layout = QVBoxLayout(dialog)
        body = QPlainTextEdit()
        body.setReadOnly(True)
        body.setPlainText(detail)
        layout.addWidget(body)
        close = QPushButton('关闭')
        close.clicked.connect(dialog.accept)
        layout.addWidget(close, alignment=Qt.AlignmentFlag.AlignRight)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.finished.connect(lambda _: setattr(self, '_showing_detail', False))
        dialog.open()

    def _update_recent_actions(self):
        if not self.db:
            return
        sessions = self.db.get_recent_agent_sessions(limit=6)
        if getattr(self, '_last_sessions', None) == sessions:
            return
        self._last_sessions = sessions
        self.recent_list.clear()
        for session in sessions:
            created = session.get('created_at')
            if isinstance(created, datetime):
                time_str = created.strftime('%H:%M')
            else:
                time_str = str(created or '')[11:16]
            summary = str(session.get('summary') or '无摘要')
            actions = session.get('actions') or []
            text = ' '.join(summary.split())
            completed = [str(a) for a in actions if str(a).endswith('：成功')]
            labels = [f"{name} {count}" for prefix, name in (
                ('发送评论', '评论'), ('点赞视频', '点赞'), ('投币视频', '投币次数'),
                ('关注UP主', '关注'), ('发送私信', '私信'),
            ) if (count := sum(a.startswith(prefix) for a in completed))]
            brief = '    '.join(labels) or '浏览记录'
            self.recent_list.addItem(f"{time_str}     {brief}\n{text}")
            item = self.recent_list.item(self.recent_list.count() - 1)
            item.setToolTip('点击查看本轮摘要与全部操作')
            details = '\n'.join(str(action) for action in actions)
            item.setData(Qt.ItemDataRole.UserRole, f'{created}\n\n{summary}\n\n实际操作\n{details}')
        if not sessions:
            self.recent_list.addItem("暂无最近动作")
        self.recent_subtitle.setText(
            f"最近 {len(sessions)} 轮   ·   点击查看完整操作" if sessions else '运行后将在这里显示'
        )

    def _update_account_panel(self, fresh):
        credential = getattr(self.bili_api, 'credential', None)
        logged_in = bool(credential and getattr(credential, 'sessdata', ''))
        state = self._status_state()
        self.login_state_label.setText('●  ' + str(state.get('label') or ('已登录' if logged_in else '未登录')))
        self.login_state_label.setProperty(
            'state', 'ok' if logged_in else 'off'
        )
        self.login_state_label.style().unpolish(self.login_state_label)
        self.login_state_label.style().polish(self.login_state_label)

        uid = getattr(credential, 'dedeuserid', '') if credential else ''
        self.account_label.setText(f"UID：{uid or '--'}")

        try:
            maximum = int(self.config.get('limits.max_comments_per_day', 60))
        except (TypeError, ValueError):
            maximum = 60
        used = getattr(self, '_quota_used', 0)
        if self.db and fresh:
            try:
                used = int(self.db.get_today_comment_count(include_replies=True))
            except Exception:  # noqa: BLE001
                used = 0
        self._quota_used = used
        self.quota_label.setText(f"{used} / {maximum}")
        percent = int(used * 100 / maximum) if maximum else 0
        self.quota_bar.setValue(max(0, min(100, percent)))

        risk = '正常'
        try:
            if getattr(self.bili_api, 'is_posting_blocked', lambda: False)():
                until = getattr(self.bili_api, 'posting_blocked_until', None)
                risk = f"发评论冷却至 {until:%m-%d %H:%M}" if until else '发评论冷却中'
            elif getattr(self.bili_api, 'is_blocked', lambda: False)():
                risk = '412 风控冷却中'
        except Exception:  # noqa: BLE001
            pass
        self.risk_label.setText(f"风控：{risk}")

        next_run = str(state.get('next_run') or '')
        self.next_run_label.setText(
            '下次巡视：' + (next_run if next_run and next_run != '未启动' else '未安排')
        )

        if not fresh:
            return
        growth_text = '成长档案：暂无'
        if self.db:
            try:
                total = sum(self.db.growth_counts().values())
                last = last_learned_at()
                growth_text = f"成长档案：{total} 条"
                if last:
                    growth_text += f" · {last:%m-%d %H:%M} 更新"
            except Exception:  # noqa: BLE001
                pass
        self.growth_label.setText(growth_text)

    def _update_notifications(self):
        items = self._notifications()
        self.notifications.setVisible(bool(items))
        self.notification_list.clear()
        for item in items:
            self.notification_list.addItem(str(item))
        self.notification_list.setVisible(bool(items))
        self.no_notification_label.setVisible(not items)

    def sync_mention_score(self):
        """设置页修改阈值后同步到仪表盘。"""
        try:
            value = int(
                self.config.get('limits.min_score_to_mention_owner', 13)
            )
        except (TypeError, ValueError):
            value = 13
        self.mention_spin.blockSignals(True)
        self.mention_spin.setValue(max(0, min(20, value)))
        self.mention_spin.blockSignals(False)

    def _update_mention_score(self, value):
        try:
            self.config.set('limits.min_score_to_mention_owner', value)
            logger.info(f'已更新@主人分数阈值为 {value}/20')
            self.mention_score_changed.emit(int(value))
        except Exception as exc:  # noqa: BLE001
            logger.warning(f'保存@主人分数阈值失败: {exc}')
