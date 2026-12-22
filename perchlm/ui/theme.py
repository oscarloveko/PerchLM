"""PerchLM 设计 token 与全局 QSS。合并时原样复制，禁止改数值（见 INTEGRATION.md）。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Tokens:
    bg: str = "#171918"            # 炭灰底
    panel: str = "#1C1E1D"         # 面板
    raised: str = "#262A28"        # 浮起层
    raised2: str = "#2A2E2C"
    inset: str = "#101211"
    text: str = "#F2F0EA"          # 暖白
    text2: str = "#A9AEA9"         # 次级
    text3: str = "#868C87"         # 辅助
    accent: str = "#46A58A"        # 唯一墨绿强调
    accent_hover: str = "#4CAB8A"
    accent_soft: str = "#22332C"   # 强调的低饱和底（选中态）
    on_accent: str = "#0B1512"
    border: str = "#2E3330"
    border_soft: str = "#262A28"
    warn: str = "#D9A441"
    danger: str = "#D98A7A"
    nav_w: int = 232
    session_w: int = 224
    drawer_w: int = 312
    radius: int = 10
    radius_sm: int = 8
    btn_h: int = 36
    font: str = '"Microsoft YaHei UI","PingFang SC","Noto Sans CJK SC",sans-serif'


T = Tokens()


def qss(t: Tokens = T) -> str:
    return f"""
* {{ font-family:{t.font}; color:{t.text}; font-size:13px; outline:none; }}
QMainWindow, QWidget#Root {{ background:{t.bg}; }}
QWidget {{ background:transparent; }}
QLabel {{ background:transparent; }}
QLabel#PageTitle {{ font-size:20px; font-weight:600; }}
QLabel#CardTitle {{ font-size:15px; font-weight:600; }}
QLabel#SectionTitle {{ font-size:13px; font-weight:600; color:{t.text}; }}
QLabel#Body {{ font-size:13px; color:{t.text}; }}
QLabel#Muted {{ font-size:12px; color:{t.text2}; }}
QLabel#Faint {{ font-size:12px; color:{t.text3}; }}
QLabel#AccentText {{ font-size:12px; color:{t.accent}; }}
QLabel#WarnText {{ font-size:12px; color:{t.warn}; }}
QFrame#Panel {{ background:{t.panel}; border:1px solid {t.border_soft}; border-radius:{t.radius}px; }}
QFrame#Card {{ background:{t.panel}; border:1px solid {t.border_soft}; border-radius:{t.radius}px; }}
QFrame#Card:hover {{ border-color:{t.border}; }}
QFrame#Raised {{ background:{t.raised}; border:1px solid {t.border}; border-radius:{t.radius}px; }}
QFrame#Divider {{ background:{t.border_soft}; max-height:1px; min-height:1px; border:none; }}
QFrame#Nav {{ background:{t.panel}; border-right:1px solid {t.border_soft}; }}
QPushButton {{ background:{t.raised}; color:{t.text}; border:1px solid {t.border};
  border-radius:{t.radius_sm}px; padding:0 14px; min-height:{t.btn_h-2}px; font-size:13px; }}
QPushButton:hover {{ background:{t.raised2}; }}
QPushButton:pressed {{ background:{t.inset}; }}
QPushButton:disabled {{ color:{t.text3}; background:{t.panel}; }}
QPushButton#Primary {{ background:{t.accent}; color:{t.on_accent}; border-color:{t.accent}; font-weight:600; }}
QPushButton#Primary:hover {{ background:{t.accent_hover}; }}
QPushButton#Ghost {{ background:transparent; border-color:transparent; color:{t.text2}; }}
QPushButton#Ghost:hover {{ background:{t.raised}; color:{t.text}; }}
QPushButton#Chip {{ background:{t.raised}; border-radius:15px; min-height:30px; padding:0 12px; color:{t.text2}; }}
QPushButton#Chip:hover {{ color:{t.text}; }}
QPushButton#NavItem {{ background:transparent; border:none; border-radius:{t.radius_sm}px;
  text-align:left; padding:0 10px; min-height:38px; color:{t.text2}; font-size:13px; }}
QPushButton#NavItem:hover {{ background:{t.raised}; color:{t.text}; }}
QPushButton#NavItem[active="true"] {{ background:{t.accent_soft}; color:{t.text}; }}
QPushButton#SegItem {{ background:transparent; border:none; border-radius:6px; min-height:28px;
  padding:0 14px; color:{t.text2}; }}
QPushButton#SegItem:hover {{ color:{t.text}; }}
QPushButton#SegItem[active="true"] {{ background:{t.raised2}; color:{t.text}; }}
QFrame#Segmented {{ background:{t.inset}; border:1px solid {t.border_soft}; border-radius:8px; }}
QFrame#Pill {{ background:{t.accent_soft}; border:1px solid #2E4A3E; border-radius:15px; }}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTextEdit, QPlainTextEdit {{
  background:{t.inset}; border:1px solid {t.border}; border-radius:{t.radius_sm}px;
  padding:6px 10px; min-height:24px; selection-background-color:{t.accent}; selection-color:{t.on_accent}; }}
QLineEdit:focus, QComboBox:focus, QTextEdit:focus {{ border-color:{t.accent}; }}
QComboBox::drop-down {{ border:none; width:22px; }}
QComboBox QAbstractItemView {{ background:{t.raised}; border:1px solid {t.border};
  selection-background-color:{t.accent_soft}; padding:4px; }}
QCheckBox {{ spacing:8px; color:{t.text2}; }}
QCheckBox::indicator {{ width:16px; height:16px; border-radius:4px;
  border:1px solid {t.border}; background:{t.inset}; }}
QCheckBox::indicator:checked {{ background:{t.accent}; border-color:{t.accent}; }}
QProgressBar {{ background:{t.inset}; border:none; border-radius:3px; height:6px; text-align:center; color:transparent; }}
QProgressBar::chunk {{ background:{t.accent}; border-radius:3px; }}
QScrollArea {{ border:none; background:transparent; }}
QScrollBar:vertical {{ background:transparent; width:8px; margin:2px; }}
QScrollBar::handle:vertical {{ background:{t.raised2}; border-radius:4px; min-height:32px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height:0; }}
QScrollBar:horizontal {{ background:transparent; height:8px; }}
QScrollBar::handle:horizontal {{ background:{t.raised2}; border-radius:4px; min-width:32px; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width:0; }}
QMenu {{ background:{t.raised}; border:1px solid {t.border}; border-radius:{t.radius_sm}px; padding:4px; }}
QMenu::item {{ padding:6px 24px 6px 12px; border-radius:6px; color:{t.text2}; }}
QMenu::item:selected {{ background:{t.accent_soft}; color:{t.text}; }}
QToolTip {{ background:{t.raised}; color:{t.text}; border:1px solid {t.border}; padding:6px 8px; }}
QSlider::groove:horizontal {{ height:4px; background:{t.inset}; border-radius:2px; }}
QSlider::handle:horizontal {{ width:14px; height:14px; margin:-5px 0; border-radius:7px; background:{t.accent}; }}
QTableWidget {{ background:{t.panel}; border:1px solid {t.border_soft}; border-radius:{t.radius}px; gridline-color:{t.border_soft}; }}
QHeaderView::section {{ background:{t.raised}; color:{t.text2}; border:none; padding:8px; font-size:12px; }}
"""
