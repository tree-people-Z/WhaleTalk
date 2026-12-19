"""鲸语桌面主题。"""
from pathlib import Path

MODERN_STYLE = """
QMainWindow, QWidget {
    background-color: #f2f6f5;
    color: #142d32;
    font-family: "Segoe UI", "Microsoft YaHei UI", sans-serif;
    font-size: 13px;
}

QMainWindow { background-color: #f2f6f5; }
QLabel { background: transparent; }
QWidget#contentShell { background-color: #f2f6f5; }
QWidget#qt_scrollarea_viewport, QScrollArea { background: transparent; border: none; }

/* ---------- 顶部导航 ---------- */
QWidget#sidebar {
    background-color: #ffffff;
    border-bottom: 1px solid #d9e6e2;
}
QLabel#brandTitle {
    font-size: 18px;
    font-weight: 700;
    color: #006458;
}
QLabel#brandSubtitle {
    font-size: 11px;
    color: #557072;
    letter-spacing: 0.4px;
}
QPushButton#navButton {
    text-align: center;
    background: transparent;
    border: none;
    border-radius: 17px;
    padding: 6px 12px;
    color: #34565b;
    font-weight: 500;
}
QPushButton#navButton:hover { background: #eff6f5; }
QPushButton#navButton:checked {
    background: #d5f3ed;
    color: #005b51;
    font-weight: 600;
}
QLabel#sideAccount {
    color: #34565b;
    font-size: 12px;
    padding: 9px 10px;
    background: #eff6f5;
    border: 1px solid #dfebe9;
    border-radius: 9px;
}
QLabel#sideVersion { color: #94a3b8; font-size: 11px; padding-left: 4px; }

/* ---------- 顶部页头 ---------- */
QWidget#pageHeader { background: transparent; }
QLabel#pageTitle { font-size: 24px; font-weight: 700; color: #142d32; }
QLabel#pageSubtitle { font-size: 12px; color: #6b7a90; }
QLabel#headerMeta {
    color: #5b6b82;
    font-size: 12px;
    padding: 6px 11px;
    background: #ffffff;
    border: 1px solid #dfe9e6;
    border-radius: 12px;
}
QLabel#statusPill {
    font-size: 12px;
    font-weight: 600;
    padding: 6px 11px;
    border-radius: 12px;
    background: #fdecec;
    color: #b42318;
}
QLabel#brandLogo { background: #e4f0ff; border-radius: 12px; padding: 3px; }
QLabel#statusPill[state="ok"] { background: #e7f7ee; color: #067647; }

/* ---------- 卡片 ---------- */
QGroupBox {
    background-color: #ffffff;
    border: 1px solid #dfe9e6;
    border-radius: 14px;
    margin-top: 0px;
    padding: 40px 16px 14px 16px;
    font-size: 15px;
    font-weight: 600;
    color: #26344b;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    top: 13px;
    left: 16px;
    padding: 0;
    background-color: #ffffff;
    color: #34445e;
}

/* ---------- KPI / 侧栏卡片 ---------- */
QFrame#kpiCard {
    background: #ffffff;
    border: 1px solid #dfe9e6;
    border-radius: 14px;
}
QLabel#kpiLabel { color: #5b6b82; font-size: 12px; font-weight: 600; }
QLabel#kpiValue { color: #142d32; font-size: 28px; font-weight: 700; }
QLabel#kpiHint { color: #647893; font-size: 12px; }
QFrame#sidePanel {
    background: #ffffff;
    border: 1px solid #dfe9e6;
    border-radius: 14px;
}
QLabel#panelTitle { color: #142d32; font-size: 15px; font-weight: 700; }
QLabel#cardSubtitle { color: #6b7a90; font-size: 12px; }
QFrame#divider { background: #edf1f6; border: none; }

QProgressBar {
    background: #eef2f7;
    border: none;
    border-radius: 5px;
}
QProgressBar::chunk {
    background: #00776b;
    border-radius: 5px;
}
QProgressBar#quotaBar::chunk { background: #00776b; }

/* ---------- 按钮 ---------- */
QPushButton {
    background-color: #ffffff;
    color: #34445e;
    border: 1px solid #d8e1ec;
    border-radius: 17px;
    padding: 8px 16px;
    min-height: 18px;
    font-weight: 600;
}
QPushButton:hover { background-color: #f2f6fb; border-color: #b8c8dc; }
QPushButton:pressed { background-color: #e8eef6; }
QPushButton:disabled { background-color: #eef1f5; color: #9aa6b6; border-color: #e4e8ee; }
QPushButton#primaryButton {
    background-color: #00776b;
    color: #ffffff;
    border: 1px solid #00776b;
}
QPushButton#primaryButton:hover { background-color: #006258; border-color: #006258; }
QPushButton#primaryButton:pressed { background-color: #004d45; }
QPushButton#primaryButton:disabled { background-color: #94b8b4; border-color: #94b8b4; color: #f4fbfa; }
QPushButton#ghostButton {
    background-color: #ffffff;
    border: 1px solid #dfe6ef;
    color: #3f5068;
}
QPushButton#ghostButton:hover { background-color: #f1f5f9; border-color: #c8d4e2; }

/* ---------- 标签页（原生 tab bar 已隐藏） ---------- */
QTabWidget#contentTabs::pane {
    background: transparent;
    border: none;
}
QTabBar::tab {
    background: transparent;
    color: #75839a;
    border: none;
    padding: 10px 18px;
    margin-right: 6px;
    font-weight: 600;
}
QTabBar::tab:selected { color: #00776b; }

/* ---------- 表单控件 ---------- */
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox {
    background-color: #fbfcfe;
    color: #1d293b;
    border: 1px solid #d9e2ed;
    border-radius: 9px;
    padding: 8px 11px;
    min-height: 18px;
    selection-background-color: #cfe7e4;
    selection-color: #173b39;
}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus,
QComboBox:focus, QSpinBox:focus { background-color: #ffffff; border: 1px solid #009885; }
QTextEdit, QPlainTextEdit { padding: 10px; }
QTextEdit#logText {
    background-color: #f8fafc;
    border: 1px solid #e7edf4;
    font-family: "Cascadia Code", Consolas, monospace;
    font-size: 12px;
}
QComboBox::drop-down, QSpinBox::up-button, QSpinBox::down-button { border: none; width: 20px; }
QComboBox QAbstractItemView {
    background-color: #ffffff;
    border: 1px solid #d9e2ed;
    selection-background-color: #dcf4ef;
    selection-color: #006257;
    outline: none;
}

QCheckBox { background: transparent; spacing: 10px; color: #253d5d; padding: 4px 0; }
QCheckBox:disabled { color: #91a0b3; }
QCheckBox::indicator { width: 16px; height: 16px; background: #fff; border: 1px solid #94a8c1; border-radius: 5px; }
QCheckBox::indicator:hover { border: 1px solid #00776b; }
QCheckBox::indicator:checked { image: url("__ICONS__/checked.svg"); border: none; width: 18px; height: 18px; }
QLabel#supportSummary { color: #006458; background: #e5f6f0; border-radius: 8px; padding: 9px; font-weight: 600; }
QPushButton:focus { border: 1px solid #00a790; }

QListWidget#flatList::item:hover { background: #e5f5f0; }

QListWidget#flatList {
    background: #fbfcfe;
    border: 1px solid #edf1f6;
    border-radius: 10px;
    outline: none;
}
QListWidget#flatList::item {
    padding: 8px 11px;
    border-bottom: 1px solid #f1f4f8;
    color: #3f5068;
}
QListWidget#flatList::item:last { border-bottom: none; }
QListWidget#flatList::item:selected {
    background: #dcf4ef;
    color: #174c9e;
}

QTabBar#settingsNav, QTabBar#choice { background: #e2ebe9; border-radius: 12px; }
QTabBar#settingsNav::tab, QTabBar#choice::tab {
    color: #415b60; margin: 4px; padding: 8px 14px; border-radius: 9px;
}
QTabBar#settingsNav::tab:hover, QTabBar#choice::tab:hover { background: #f2f9f7; }
QTabBar#settingsNav::tab:selected { background: white; color: #00685c; }
QTabBar#choice::tab:selected { background: #00776b; color: white; }
QTabBar::tab:focus { border: 1px solid #009785; }
QCheckBox#optionSwitch { border: 1px solid transparent; border-radius: 9px; padding: 4px 8px; }
QCheckBox#optionSwitch:hover { background: #f0f6f4; }
QCheckBox#optionSwitch:focus { border-color: #009785; }
QCheckBox#optionSwitch::indicator {
    width: 38px; height: 22px; border: none; background: transparent;
    image: url("__ICONS__/toggle-off.svg");
}
QCheckBox#optionSwitch::indicator:checked { image: url("__ICONS__/toggle-on.svg"); }
QCheckBox#optionSwitch::indicator:disabled { image: url("__ICONS__/toggle-off-muted.svg"); }
QCheckBox#optionSwitch::indicator:checked:disabled { image: url("__ICONS__/toggle-on-muted.svg"); }
QComboBox { padding-right: 32px; }
QComboBox::drop-down { width: 30px; }
QComboBox::down-arrow { image: url("__ICONS__/field-down.svg"); width: 16px; height: 16px; }
QSpinBox { padding: 8px 32px; max-width: 155px; }
QSpinBox::up-button, QSpinBox::down-button {
    background: #e4f2ef; width: 27px; subcontrol-origin: border; border-radius: 8px;
}
QSpinBox::up-button { subcontrol-position: center right; }
QSpinBox::down-button { subcontrol-position: center left; }
QSpinBox::up-button:hover, QSpinBox::down-button:hover { background: #c2e7e0; }
QSpinBox::up-arrow { image: url("__ICONS__/field-plus.svg"); width: 16px; height: 16px; }
QSpinBox::down-arrow { image: url("__ICONS__/field-minus.svg"); width: 16px; height: 16px; }
QFrame#kpiCard[metric="sent"] { background: #d8f3ec; border-color: #c9ebe2; }
QFrame#kpiCard[metric="runs"] { background: #efedfc; border-color: #e6e3fa; }
QFrame#kpiCard[metric="coins"] { background: #fff2da; border-color: #f8e9ce; }
QFrame#kpiCard[metric="follows"] { background: #e2f1fd; border-color: #d9eaf9; }

/* ---------- 表格 ---------- */
QTableWidget {
    background-color: #ffffff;
    alternate-background-color: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 12px;
    gridline-color: #edf1f5;
    selection-background-color: #d7f1eb;
    selection-color: #1f514f;
    outline: none;
}
QTableWidget::item { padding: 9px; border: none; }
QHeaderView::section {
    background-color: #f7f9fc;
    color: #62718a;
    padding: 9px 8px;
    border: none;
    border-bottom: 1px solid #e2e8f0;
    font-weight: 600;
}

/* ---------- 滚动条 ---------- */
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #cbd5e1; min-height: 28px; border-radius: 5px; }
QScrollBar::handle:vertical:hover { background: #9eacbd; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; height: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: #cbd5e1; min-width: 28px; border-radius: 5px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; width: 0; }

QStatusBar { background: #ffffff; color: #718096; border-top: 1px solid #e4eaf2; padding: 4px 12px; }
QStatusBar::item { border: none; }
QLabel { color: #34445e; }
""".replace('__ICONS__', (Path(__file__).resolve().parent.parent / 'assets/icons').as_posix())
