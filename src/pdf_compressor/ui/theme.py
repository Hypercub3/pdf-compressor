"""Light and Dark Qt 6 themes and color tokens for PDF Compressor."""

from __future__ import annotations

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

CATEGORY_COLORS: dict[str, str] = {
    "Images": "#3B82F6",
    "Fonts": "#8B5CF6",
    "Page Content Streams": "#10B981",
    "Metadata/XMP": "#F59E0B",
    "Private App Data (/PieceInfo)": "#EF4444",
    "Embedded Files": "#EC4899",
    "Annotations/Forms": "#06B6D4",
    "Structure/Other": "#64748B",
}

DARK_QSS = """
QMainWindow, QDialog, QWidget {
    background-color: #161920;
    color: #E5E7EB;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 9.5pt;
}
QToolBar {
    background-color: #1E222B;
    border-bottom: 1px solid #2D3340;
    spacing: 6px;
    padding: 6px 10px;
}
QGroupBox {
    background-color: #1D212A;
    border: 1px solid #2C3240;
    border-radius: 8px;
    margin-top: 12px;
    padding: 12px 10px 10px 10px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 5px;
    color: #93C5FD;
}
QGroupBox:disabled {
    background-color: #181B22;
    border-color: #242936;
}
QGroupBox::title:disabled {
    color: #5B6B82;
}
QLabel:disabled, QCheckBox:disabled, QRadioButton:disabled {
    color: #6B7280;
}
QPushButton {
    background-color: #272D3A;
    color: #F3F4F6;
    border: 1px solid #384152;
    border-radius: 6px;
    padding: 5px 12px;
    min-height: 22px;
}
QPushButton:hover {
    background-color: #323A4B;
    border-color: #4B5568;
}
QPushButton:pressed {
    background-color: #1F2430;
}
QPushButton:disabled {
    background-color: #1C2029;
    color: #6B7280;
    border-color: #262B36;
}
QPushButton#PrimaryButton {
    background-color: #2563EB;
    color: #FFFFFF;
    border: 1px solid #3B82F6;
    font-weight: 600;
}
QPushButton#PrimaryButton:hover {
    background-color: #1D4ED8;
}
QPushButton#PrimaryButton:disabled {
    background-color: #1E3A6E;
    color: #93A8CE;
    border-color: #1E3A6E;
}
QPushButton#DangerButton {
    background-color: #991B1B;
    color: #FFFFFF;
    border: 1px solid #DC2626;
}
QPushButton#DangerButton:hover {
    background-color: #B91C1C;
}
QPushButton#ActionBtn {
    padding: 2px 8px;
    min-height: 0px;
    font-size: 8.5pt;
    border-radius: 5px;
}
QPushButton#PrimaryActionBtn {
    background-color: #2563EB;
    color: #FFFFFF;
    border: 1px solid #3B82F6;
    font-weight: 600;
    padding: 2px 10px;
    min-height: 0px;
    font-size: 8.5pt;
    border-radius: 5px;
}
QPushButton#PrimaryActionBtn:hover {
    background-color: #1D4ED8;
}
QPushButton#PrimaryActionBtn:disabled {
    background-color: #1E3A6E;
    color: #93A8CE;
    border-color: #1E3A6E;
}
QPushButton#DangerActionBtn {
    background-color: #991B1B;
    color: #FFFFFF;
    border: 1px solid #DC2626;
    font-weight: 600;
    padding: 2px 10px;
    min-height: 0px;
    font-size: 8.5pt;
    border-radius: 5px;
}
QPushButton#DangerActionBtn:hover {
    background-color: #B91C1C;
}
QWidget#TransparentContainer, QStackedWidget#TransparentContainer, QWidget#TransparentContainer QLabel {
    background-color: transparent;
}
QPushButton#IconBtn {
    padding: 0px;
    min-height: 0px;
    font-size: 10pt;
    font-weight: 700;
    border-radius: 5px;
}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {
    background-color: #12151B;
    color: #F3F4F6;
    border: 1px solid #323949;
    border-radius: 5px;
    padding: 4px 8px;
    selection-background-color: #2563EB;
}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled, QPlainTextEdit:disabled, QTextEdit:disabled {
    background-color: #161920;
    color: #6B7280;
    border-color: #262B36;
}
QComboBox::drop-down {
    border: none;
    width: 22px;
}
QComboBox QAbstractItemView {
    background-color: #1B1F28;
    color: #F3F4F6;
    border: 1px solid #384152;
    selection-background-color: #2563EB;
}
QTabWidget::pane {
    border: 1px solid #2C3240;
    border-radius: 6px;
    background-color: #1A1E26;
    top: -1px;
}
QTabBar::tab {
    background-color: #222732;
    color: #9CA3AF;
    border: 1px solid #2C3240;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 6px 9px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background-color: #1A1E26;
    color: #FFFFFF;
    font-weight: 600;
}
QTableWidget {
    background-color: #13161C;
    alternate-background-color: #181C24;
    gridline-color: #252B37;
    border: 1px solid #2C3240;
    border-radius: 6px;
    selection-background-color: #1E3A5F;
    selection-color: #FFFFFF;
}
QHeaderView::section {
    background-color: #1E232E;
    color: #CBD5E1;
    border: none;
    border-right: 1px solid #2C3240;
    border-bottom: 1px solid #2C3240;
    padding: 6px 8px;
    font-weight: 600;
}
QProgressBar {
    background-color: #12151B;
    border: 1px solid #2E3545;
    border-radius: 5px;
    text-align: center;
    color: #E5E7EB;
    min-height: 16px;
}
QProgressBar::chunk {
    background-color: #2563EB;
    border-radius: 4px;
}
QSlider::groove:horizontal {
    height: 6px;
    background: #2C3342;
    border-radius: 3px;
}
QSlider::handle:horizontal {
    background: #3B82F6;
    width: 14px;
    height: 14px;
    margin: -4px 0;
    border-radius: 7px;
}
QSlider::groove:horizontal:disabled {
    background: #222733;
}
QSlider::handle:horizontal:disabled {
    background: #475569;
}
QFrame#NoticeBanner {
    background-color: #2A2417;
    border: 1px solid #6B531F;
    border-radius: 6px;
    padding: 6px 10px;
}
QFrame#EstimateBar {
    background-color: #172033;
    border: 1px solid #2B426B;
    border-radius: 6px;
    padding: 6px 10px;
}
QFrame#ScopeToggleBar {
    background-color: #12151B;
    border: 1px solid #2C3240;
    border-radius: 7px;
}
QPushButton#ScopeBtnGlobal, QPushButton#ScopeBtnFile {
    background-color: transparent;
    color: #9CA3AF;
    border: 1px solid transparent;
    border-radius: 5px;
    padding: 3px 8px;
    font-weight: 500;
}
QPushButton#ScopeBtnGlobal:hover, QPushButton#ScopeBtnFile:hover {
    background-color: #1E2430;
    color: #E5E7EB;
}
QPushButton#ScopeBtnGlobal:checked {
    background-color: #2563EB;
    color: #FFFFFF;
    border: 1px solid #3B82F6;
    font-weight: 600;
}
QPushButton#ScopeBtnFile:checked {
    background-color: #164E63;
    color: #E0F2FE;
    border: 1px solid #0EA5E9;
    font-weight: 600;
}
QPushButton#ScopeBtnFile:disabled {
    color: #525B6E;
    background-color: transparent;
    border-color: transparent;
}
QFrame#OverrideBanner {
    background-color: #142430;
    border: 1px solid #1E4E68;
    border-radius: 7px;
}
QFrame#OverrideAccentLine {
    background-color: #0284C7;
    border: none;
    border-radius: 1px;
}
QLabel#BadgeLabel {
    background-color: #1E3A5F;
    color: #BFDBFE;
    border: 1px solid #3B82F6;
    border-radius: 10px;
    padding: 3px 10px;
    font-weight: 600;
}
QLabel#MutedLabel {
    color: #94A3B8;
    font-size: 8.5pt;
}
QSplitter::handle {
    background-color: #252B37;
}
QScrollBar:vertical {
    background: #14171E;
    width: 10px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: #32394A;
    border-radius: 5px;
    min-height: 24px;
}
QMenu {
    background-color: #1B1F28;
    color: #E5E7EB;
    border: 1px solid #323949;
    border-radius: 6px;
    padding: 4px;
}
QMenu::item {
    padding: 5px 22px 5px 12px;
    border-radius: 4px;
    background-color: transparent;
}
QMenu::item:selected {
    background-color: #2563EB;
    color: #FFFFFF;
}
QMenu::item:disabled {
    color: #5A6475;
    background-color: transparent;
}
QMenu::item:disabled:selected {
    color: #5A6475;
    background-color: transparent;
}
QMenu::separator {
    height: 1px;
    background-color: #2C3240;
    margin: 4px 8px;
}
QToolTip {
    background-color: #1F2532;
    color: #F1F5F9;
    border: 1px solid #3B475E;
    padding: 7px 10px;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 9pt;
}
"""

LIGHT_QSS = """
QMainWindow, QDialog, QWidget {
    background-color: #F4F6FA;
    color: #1E293B;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 9.5pt;
}
QToolBar {
    background-color: #FFFFFF;
    border-bottom: 1px solid #E2E8F0;
    spacing: 6px;
    padding: 6px 10px;
}
QGroupBox {
    background-color: #FFFFFF;
    border: 1px solid #DCE3EE;
    border-radius: 8px;
    margin-top: 12px;
    padding: 12px 10px 10px 10px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 5px;
    color: #1D4ED8;
}
QGroupBox:disabled {
    background-color: #F8FAFC;
    border-color: #E2E8F0;
}
QGroupBox::title:disabled {
    color: #94A3B8;
}
QLabel:disabled, QCheckBox:disabled, QRadioButton:disabled {
    color: #94A3B8;
}
QPushButton {
    background-color: #FFFFFF;
    color: #1E293B;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    padding: 5px 12px;
    min-height: 22px;
}
QPushButton:hover {
    background-color: #F1F5F9;
    border-color: #94A3B8;
}
QPushButton:pressed {
    background-color: #E2E8F0;
}
QPushButton:disabled {
    background-color: #F1F5F9;
    color: #94A3B8;
    border-color: #E2E8F0;
}
QPushButton#PrimaryButton {
    background-color: #2563EB;
    color: #FFFFFF;
    border: 1px solid #1D4ED8;
    font-weight: 600;
}
QPushButton#PrimaryButton:hover {
    background-color: #1D4ED8;
}
QPushButton#PrimaryButton:disabled {
    background-color: #93C5FD;
    color: #FFFFFF;
    border-color: #93C5FD;
}
QPushButton#DangerButton {
    background-color: #DC2626;
    color: #FFFFFF;
    border: 1px solid #B91C1C;
}
QPushButton#DangerButton:hover {
    background-color: #B91C1C;
}
QPushButton#ActionBtn {
    padding: 2px 8px;
    min-height: 0px;
    font-size: 8.5pt;
    border-radius: 5px;
}
QPushButton#PrimaryActionBtn {
    background-color: #2563EB;
    color: #FFFFFF;
    border: 1px solid #1D4ED8;
    font-weight: 600;
    padding: 2px 10px;
    min-height: 0px;
    font-size: 8.5pt;
    border-radius: 5px;
}
QPushButton#PrimaryActionBtn:hover {
    background-color: #1D4ED8;
}
QPushButton#PrimaryActionBtn:disabled {
    background-color: #93C5FD;
    color: #FFFFFF;
    border-color: #93C5FD;
}
QPushButton#DangerActionBtn {
    background-color: #DC2626;
    color: #FFFFFF;
    border: 1px solid #B91C1C;
    font-weight: 600;
    padding: 2px 10px;
    min-height: 0px;
    font-size: 8.5pt;
    border-radius: 5px;
}
QPushButton#DangerActionBtn:hover {
    background-color: #B91C1C;
}
QWidget#TransparentContainer, QStackedWidget#TransparentContainer, QWidget#TransparentContainer QLabel {
    background-color: transparent;
}
QPushButton#IconBtn {
    padding: 0px;
    min-height: 0px;
    font-size: 10pt;
    font-weight: 700;
    border-radius: 5px;
}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {
    background-color: #FFFFFF;
    color: #0F172A;
    border: 1px solid #CBD5E1;
    border-radius: 5px;
    padding: 4px 8px;
    selection-background-color: #2563EB;
}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled, QPlainTextEdit:disabled, QTextEdit:disabled {
    background-color: #F1F5F9;
    color: #94A3B8;
    border-color: #E2E8F0;
}
QTabWidget::pane {
    border: 1px solid #DCE3EE;
    border-radius: 6px;
    background-color: #FFFFFF;
    top: -1px;
}
QTabBar::tab {
    background-color: #E9EEF5;
    color: #475569;
    border: 1px solid #DCE3EE;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 6px 9px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background-color: #FFFFFF;
    color: #0F172A;
    font-weight: 600;
}
QTableWidget {
    background-color: #FFFFFF;
    alternate-background-color: #F8FAFC;
    gridline-color: #E2E8F0;
    border: 1px solid #DCE3EE;
    border-radius: 6px;
    selection-background-color: #DBEAFE;
    selection-color: #0F172A;
}
QHeaderView::section {
    background-color: #F1F5F9;
    color: #334155;
    border: none;
    border-right: 1px solid #E2E8F0;
    border-bottom: 1px solid #CBD5E1;
    padding: 6px 8px;
    font-weight: 600;
}
QProgressBar {
    background-color: #E2E8F0;
    border: 1px solid #CBD5E1;
    border-radius: 5px;
    text-align: center;
    color: #0F172A;
    min-height: 16px;
}
QProgressBar::chunk {
    background-color: #2563EB;
    border-radius: 4px;
}
QSlider::groove:horizontal {
    height: 6px;
    background: #CBD5E1;
    border-radius: 3px;
}
QSlider::handle:horizontal {
    background: #2563EB;
    width: 14px;
    height: 14px;
    margin: -4px 0;
    border-radius: 7px;
}
QSlider::groove:horizontal:disabled {
    background: #E2E8F0;
}
QSlider::handle:horizontal:disabled {
    background: #94A3B8;
}
QFrame#NoticeBanner {
    background-color: #FEF3C7;
    border: 1px solid #F59E0B;
    border-radius: 6px;
    padding: 6px 10px;
}
QFrame#EstimateBar {
    background-color: #EFF6FF;
    border: 1px solid #BFDBFE;
    border-radius: 6px;
    padding: 6px 10px;
}
QFrame#ScopeToggleBar {
    background-color: #E9EEF5;
    border: 1px solid #CBD5E1;
    border-radius: 7px;
}
QPushButton#ScopeBtnGlobal, QPushButton#ScopeBtnFile {
    background-color: transparent;
    color: #475569;
    border: 1px solid transparent;
    border-radius: 5px;
    padding: 3px 8px;
    font-weight: 500;
}
QPushButton#ScopeBtnGlobal:hover, QPushButton#ScopeBtnFile:hover {
    background-color: #DCE3EE;
    color: #0F172A;
}
QPushButton#ScopeBtnGlobal:checked {
    background-color: #2563EB;
    color: #FFFFFF;
    border: 1px solid #1D4ED8;
    font-weight: 600;
}
QPushButton#ScopeBtnFile:checked {
    background-color: #0284C7;
    color: #FFFFFF;
    border: 1px solid #0369A1;
    font-weight: 600;
}
QPushButton#ScopeBtnFile:disabled {
    color: #94A3B8;
    background-color: transparent;
    border-color: transparent;
}
QFrame#OverrideBanner {
    background-color: #F0F9FF;
    border: 1px solid #7DD3FC;
    border-radius: 7px;
}
QFrame#OverrideAccentLine {
    background-color: #0284C7;
    border: none;
    border-radius: 1px;
}
QLabel#BadgeLabel {
    background-color: #DBEAFE;
    color: #1E40AF;
    border: 1px solid #93C5FD;
    border-radius: 10px;
    padding: 3px 10px;
    font-weight: 600;
}
QLabel#MutedLabel {
    color: #64748B;
    font-size: 8.5pt;
}
QSplitter::handle {
    background-color: #DCE3EE;
}
QMenu {
    background-color: #FFFFFF;
    color: #1E293B;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    padding: 4px;
}
QMenu::item {
    padding: 5px 22px 5px 12px;
    border-radius: 4px;
    background-color: transparent;
}
QMenu::item:selected {
    background-color: #DBEAFE;
    color: #0F172A;
}
QMenu::item:disabled {
    color: #94A3B8;
    background-color: transparent;
}
QMenu::item:disabled:selected {
    color: #94A3B8;
    background-color: transparent;
}
QMenu::separator {
    height: 1px;
    background-color: #E2E8F0;
    margin: 4px 8px;
}
QToolTip {
    background-color: #FFFFFF;
    color: #0F172A;
    border: 1px solid #94A3B8;
    padding: 7px 10px;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 9pt;
}
"""


def apply_theme(app: QApplication, dark: bool = True) -> None:
    """Apply Fusion style + Dark or Light palette and stylesheet."""
    app.setStyle("Fusion")
    pal = QPalette()
    if dark:
        pal.setColor(QPalette.ColorRole.Window, QColor("#161920"))
        pal.setColor(QPalette.ColorRole.WindowText, QColor("#E5E7EB"))
        pal.setColor(QPalette.ColorRole.Base, QColor("#12151B"))
        pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#181C24"))
        pal.setColor(QPalette.ColorRole.Text, QColor("#E5E7EB"))
        pal.setColor(QPalette.ColorRole.Button, QColor("#272D3A"))
        pal.setColor(QPalette.ColorRole.ButtonText, QColor("#F3F4F6"))
        pal.setColor(QPalette.ColorRole.Highlight, QColor("#2563EB"))
        pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
        pal.setColor(QPalette.ColorRole.ToolTipBase, QColor("#1F2532"))
        pal.setColor(QPalette.ColorRole.ToolTipText, QColor("#F1F5F9"))
        app.setPalette(pal)
        app.setStyleSheet(DARK_QSS)
    else:
        pal.setColor(QPalette.ColorRole.Window, QColor("#F4F6FA"))
        pal.setColor(QPalette.ColorRole.WindowText, QColor("#1E293B"))
        pal.setColor(QPalette.ColorRole.Base, QColor("#FFFFFF"))
        pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#F8FAFC"))
        pal.setColor(QPalette.ColorRole.Text, QColor("#0F172A"))
        pal.setColor(QPalette.ColorRole.Button, QColor("#FFFFFF"))
        pal.setColor(QPalette.ColorRole.ButtonText, QColor("#1E293B"))
        pal.setColor(QPalette.ColorRole.Highlight, QColor("#2563EB"))
        pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
        pal.setColor(QPalette.ColorRole.ToolTipBase, QColor("#FFFFFF"))
        pal.setColor(QPalette.ColorRole.ToolTipText, QColor("#0F172A"))
        app.setPalette(pal)
        app.setStyleSheet(LIGHT_QSS)
