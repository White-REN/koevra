# -*- coding: utf-8 -*-
"""配色与字体规范（沿用原配色：深蓝黑底 + 蓝色强调），版式语言对齐 Onkoku。"""
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

# 颜色（与原 valo-translator 一致）
BG = "#11131a"
SIDEBAR = "#0c0e14"
LAYER = "#191c24"
LAYER_ALT = "#1f232d"
STROKE = "#2a2f3b"
STROKE_SOFT = "#232733"
TEXT = "#e8ebf2"
TEXT_2 = "#9aa3b5"
TEXT_3 = "#6b7385"
ACCENT = "#4c8dff"
ACCENT_HOVER = "#6aa1ff"
ACCENT_PRESSED = "#3b78e0"
ACCENT_DISABLED = "#26304a"
DANGER = "#ff6b6b"
OK = "#3ddc97"
WARN = "#f0b429"
TRACK = "#262b38"

# 字体与尺寸
FONT_UI = "Microsoft YaHei UI"
FONT_MONO = "Consolas"
RADIUS = 10
RADIUS_CTRL = 6
SIDEBAR_W = 200
PAGE_PAD = 32


def font_ui(size: int, bold: bool = False) -> QFont:
    f = QFont(FONT_UI, size)
    f.setBold(bold)
    f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    return f


def font_mono(size: int, bold: bool = False, letter_spacing: float = 0.0) -> QFont:
    f = QFont(FONT_MONO, size)
    f.setBold(bold)
    if letter_spacing > 0:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, letter_spacing)
    f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    return f


def apply_theme(app: QApplication) -> None:
    app.setFont(font_ui(9))

    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(BG))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.Base, QColor(LAYER_ALT))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(LAYER))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(LAYER_ALT))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.Button, QColor(LAYER_ALT))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.BrightText, QColor(ACCENT))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(ACCENT))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(TEXT_3))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(TEXT_3))
    app.setPalette(pal)

    app.setStyleSheet(f"""
        QMainWindow, QWidget#root, QWidget#content {{
            background-color: {BG};
            color: {TEXT};
            font-family: "{FONT_UI}";
        }}
        QWidget#sidebar {{
            background-color: {SIDEBAR};
            border-right: 1px solid {STROKE_SOFT};
        }}
        QStackedWidget {{ background: transparent; }}
        QLabel {{ background: transparent; color: {TEXT}; }}
        QToolTip {{
            background-color: {LAYER_ALT};
            color: {TEXT};
            border: 1px solid {STROKE};
            border-radius: {RADIUS_CTRL}px;
            padding: 5px 8px;
            font-family: "{FONT_UI}";
            font-size: 9pt;
        }}
        QLineEdit, QPlainTextEdit {{
            background-color: {LAYER_ALT};
            color: {TEXT};
            border: 1px solid {STROKE};
            border-radius: {RADIUS_CTRL}px;
            padding: 6px 9px;
            selection-background-color: {ACCENT};
            selection-color: #ffffff;
            font-family: "{FONT_UI}";
            font-size: 13px;
        }}
        QLineEdit:focus, QPlainTextEdit:focus {{ border: 1px solid {ACCENT}; }}
        QLineEdit:disabled, QPlainTextEdit:disabled {{
            color: {TEXT_3};
            background-color: {LAYER};
        }}
        QComboBox {{
            background-color: {LAYER_ALT};
            color: {TEXT};
            border: 1px solid {STROKE};
            border-radius: {RADIUS_CTRL}px;
            padding: 6px 10px;
            min-height: 18px;
            font-family: "{FONT_UI}";
            font-size: 13px;
        }}
        QComboBox:focus, QComboBox:hover {{ border: 1px solid #3a4356; }}
        QComboBox:focus {{ border: 1px solid {ACCENT}; }}
        QComboBox:disabled {{ color: {TEXT_3}; background-color: {LAYER}; }}
        QComboBox::drop-down {{ border: none; width: 0px; }}
        QComboBox QLineEdit {{
            background: transparent; border: none; padding: 0px;
            color: {TEXT}; font-size: 13px;
        }}
        QComboBox QAbstractItemView {{
            background-color: {LAYER_ALT};
            color: {TEXT};
            border: 1px solid {STROKE};
            border-radius: {RADIUS_CTRL}px;
            padding: 4px;
            outline: none;
            selection-background-color: #263a5e;
            selection-color: {TEXT};
        }}
        QComboBox QAbstractItemView::item {{
            padding: 7px 8px; border-radius: 4px; min-height: 20px;
        }}
        QCheckBox {{
            color: {TEXT_2};
            font-family: "{FONT_UI}";
            font-size: 13px;
            spacing: 7px;
        }}
        QCheckBox:hover {{ color: {TEXT}; }}
        QSlider::groove:horizontal {{
            height: 4px; background: {TRACK}; border-radius: 2px;
        }}
        QSlider::sub-page:horizontal {{
            background: {ACCENT}; border-radius: 2px;
        }}
        QSlider::handle:horizontal {{
            width: 12px; height: 12px; margin: -5px 0;
            border-radius: 6px; background: {TEXT};
        }}
        QSlider::handle:horizontal:hover {{ background: #ffffff; }}
        QSlider::handle:horizontal:disabled {{ background: {TEXT_3}; }}
        QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px 2px 2px 0px; }}
        QScrollBar::handle:vertical {{ background: {STROKE}; min-height: 28px; border-radius: 3px; }}
        QScrollBar::handle:vertical:hover {{ background: {TEXT_3}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; height: 0px; }}
        QMenu {{
            background-color: {LAYER_ALT}; color: {TEXT};
            border: 1px solid {STROKE}; border-radius: {RADIUS_CTRL}px; padding: 5px;
        }}
        QMenu::item {{ padding: 6px 18px 6px 12px; border-radius: 4px; }}
        QMenu::item:selected {{ background-color: #263a5e; }}
        QMenu::separator {{ height: 1px; background: {STROKE_SOFT}; margin: 5px 6px; }}
        QMessageBox {{ background-color: {LAYER}; }}
        QMessageBox QLabel {{ color: {TEXT}; font-size: 13px; }}
        QMessageBox QPushButton {{
            background-color: {LAYER_ALT}; color: {TEXT};
            border: 1px solid {STROKE}; border-radius: {RADIUS_CTRL}px;
            padding: 6px 18px; min-width: 64px;
        }}
        QMessageBox QPushButton:hover {{ background-color: #262b38; border-color: {ACCENT}; }}
    """)
