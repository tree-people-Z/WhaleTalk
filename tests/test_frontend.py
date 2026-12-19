from PyQt6.QtWidgets import QApplication

from gui.messages_tab import MessagesTab
from utils.database import Database


def test_dashboard_counts_successful_coins_and_follows(tmp_path):
    db = Database(str(tmp_path / 'history.db'))
    try:
        db.add_agent_session('记录', [
            '投币视频 1（2 枚）：成功', '投币视频 2（1 枚）：失败',
            '关注UP主 12：成功', '关注UP主 22：失败', '取消关注UP主 23：成功',
        ])
        data = db.get_activity_days(3)
        assert data['coins'] == [0, 0, 2]
        assert data['follows'] == [0, 0, 1]
        assert data['runs'] == [0, 0, 1]
    finally:
        db.close()


def test_messages_keep_drafts_separate_and_ignore_late_results(monkeypatch):
    app = QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])
    tab = MessagesTab()
    monkeypatch.setattr(tab, '_load_current', lambda: None)
    tab._on_sessions_loaded([{'talker_id': 11}, {'talker_id': 22}], {'uid': 1})
    first = tab._current_session
    tab._render_messages([], first)
    tab.message_input.setText('给第一位的草稿')
    assert tab.send_btn.isEnabled()
    tab.session_list.setCurrentRow(1)
    tab._render_messages([{'content': '过期的结果'}], first)
    assert not tab.message_view.toPlainText()
    assert not tab.message_input.text()
    assert not tab.message_input.isEnabled()
    tab._render_messages([], tab._current_session)
    tab.message_input.setText('给第二位的草稿')
    tab.session_list.setCurrentRow(0)
    assert tab.message_input.text() == '给第一位的草稿'
    assert not tab.send_btn.isEnabled()
    tab._render_messages([], tab._current_session)
    assert tab.send_btn.isEnabled()
    tab.set_bili_api(None)
    assert not tab.message_input.text()
    assert not tab.send_btn.isEnabled()
    tab.close()
    app.processEvents()


def test_filtered_log_append_after_limit_and_clear():
    from PyQt6.QtWidgets import QMainWindow

    from gui.main_window import MainWindow

    app = QApplication.instance() or QApplication(['test', '-platform', 'offscreen'])
    window = MainWindow.__new__(MainWindow)
    QMainWindow.__init__(window)
    console = window._create_console_tab()
    doc = window.log_text.document()
    doc.setMaximumBlockCount(3)
    window.only_alerts.setChecked(True)
    for level in ['ERROR', 'INFO', 'WARNING', 'INFO']:
        window._append_runtime_log(f'12:00 | {level} | test')
    assert not doc.begin().isVisible()
    assert doc.begin().next().isVisible()
    assert not doc.lastBlock().isVisible()
    window.log_text.clear()
    window._append_runtime_log('12:00 | INFO | test')
    assert not doc.lastBlock().isVisible()
    window.only_alerts.setChecked(False)
    assert doc.lastBlock().isVisible()
    console.close()
    app.processEvents()
