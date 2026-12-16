"""应用明暗模式、主题色与界面字体，并修正第三方控件的主题适配差异。

外观不影响语音生成，因此由设置页即时应用和持久化，不参与语音参数的显式保存流程。
"""

import ctypes
import hashlib
import importlib
import json
import math
import sys
import weakref
from functools import cmp_to_key

from PySide6.QtCore import QCollator, QEvent, QLocale, QObject, QPoint, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QIcon,
    QImage,
    QPainter,
    QPalette,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLayout,
    QListWidgetItem,
    QStyle,
    QStyleFactory,
    QToolButton,
    QWidget,
)
from qfluentwidgets import (
    ColorDialog,
    FluentIcon,
    FluentIconBase,
    IconWidget,
    InfoBadge,
    PrimaryDropDownPushButton,
    PrimaryDropDownToolButton,
    PrimaryPushButton,
    PrimarySplitPushButton,
    PrimarySplitToolButton,
    PrimaryToolButton,
    PushButton,
    RoundMenu,
    StrongBodyLabel,
    Theme,
    ToolTipFilter,
    ToolTipPosition,
    isDarkTheme,
    setFontFamilies,
    setTheme,
)
from qfluentwidgets.common.config import qconfig
from qfluentwidgets.common.icon import Icon, drawIcon
from qfluentwidgets.common.style_sheet import ThemeColor, updateStyleSheet
from qfluentwidgets.components.widgets.button import (
    PrimaryDropDownButtonBase,
    PrimarySplitDropButton,
)
from shiboken6 import isValid

from app import paths
from ui import icons

DEFAULT_COLOR = '#B7472A'

# 预设色取自 Office 组件品牌色，并保留 PowerPoint 红作为默认值。
PRESET_COLORS = (
    (DEFAULT_COLOR, '红'),
    ('#217346', '绿'),
    ('#2B579A', '蓝'),
)

# 每项同时保存稳定配置值和本地化显示文本。
THEME_MODES = (
    ('auto', '跟随系统'),
    ('light', '浅色'),
    ('dark', '深色'),
)

_MODE_MAP = {'auto': Theme.AUTO, 'light': Theme.LIGHT, 'dark': Theme.DARK}

# 所选字体缺字时按此顺序回退；该列表同时是 qfluentwidgets 的默认字体。
FALLBACK_FONTS = ('Segoe UI', 'Microsoft YaHei', 'PingFang SC')

# 关闭字体网格微调，避免不同屏幕缩放比例跨越 TrueType gasp 阈值时出现单字粗细跳变。
FONT_HINTING = QFont.HintingPreference.PreferNoHinting

# 启用等宽数字（tnum）：Windows 的 Segoe UI Semibold（600 / DemiBold）默认使用比例数字，
# 其中数字“1”会从 7.0px 骤窄到 5.22px，而 Regular / Bold 均为等宽数字；开启 tnum 后
# 选中加粗或切换字重时页码与计数宽度稳定，且不影响中文字形与英文字母。
TABULAR_NUMBERS_TAG = QFont.Tag('tnum')

DEFAULT_FONT_LABEL = '系统默认'

# 界面是中文的，只提供能显示中文的字体，否则所选字体对界面几乎没有影响。
CJK_WRITING_SYSTEMS = (
    QFontDatabase.WritingSystem.SimplifiedChinese,
    QFontDatabase.WritingSystem.TraditionalChinese,
)

# 用来生成字体指纹的取样文字，兼顾中文、西文和数字。
FONT_PROBE_TEXT = '永字Ag1'

_available_fonts = None


def mode_labels() -> list:
    """返回主题模式的本地化显示文本。"""
    return [label for _value, label in THEME_MODES]


def label_for_mode(value: str) -> str:
    """将持久化模式值转换为显示文本，未知值回退为自动模式。"""
    for mode, label in THEME_MODES:
        if mode == value:
            return label
    return THEME_MODES[0][1]


def mode_for_label(label: str) -> str:
    """将显示文本转换为持久化模式值，未知文本回退为自动模式。"""
    for mode, text in THEME_MODES:
        if text == label:
            return mode
    return THEME_MODES[0][0]


def available_fonts() -> tuple:
    """返回可供选择的字体，每项为 ``(字体名, 显示名)``。

    字体全部来自系统枚举，没有内置清单。判断字体能否显示中文需要逐个加载字体文件，
    耗时随系统安装的字体数量增长，因此结果写入缓存，只在系统字体增减后重新枚举。
    """
    global _available_fonts
    if _available_fonts is None:
        families = QFontDatabase.families()
        signature = _font_cache_signature(families)
        fonts = _cached_fonts(signature)
        if fonts is None:
            fonts = _collect_fonts(families)
            _store_fonts(signature, fonts)
        _available_fonts = (('', DEFAULT_FONT_LABEL),) + fonts
    return _available_fonts


def _font_cache_signature(families: list) -> str:
    """计算缓存标识；系统字体或枚举规则变化后不再匹配。"""
    rules = (FONT_PROBE_TEXT, *(system.name for system in CJK_WRITING_SYSTEMS))
    payload = '\n'.join((*rules, *families))
    return hashlib.md5(payload.encode('utf-8')).hexdigest()


def _cached_fonts(signature: str):
    """读取上次的枚举结果；缓存缺失或已失效时返回 ``None``。"""
    path = paths.FONT_CACHE
    if not path.is_file():
        return None
    try:
        with path.open('r', encoding='utf-8') as f:
            data = json.load(f)
        if data.get('signature') != signature:
            return None
        return tuple((str(value), str(label)) for value, label in data['fonts'])
    except Exception as e:
        print(f'[字体] 缓存读取失败，将重新枚举：{e}')
        return None


def _store_fonts(signature: str, fonts: tuple):
    """写入枚举结果；写入失败不影响本次使用。"""
    try:
        paths.FONT_CACHE.parent.mkdir(parents=True, exist_ok=True)
        with paths.FONT_CACHE.open('w', encoding='utf-8') as f:
            json.dump({'signature': signature, 'fonts': [list(item) for item in fonts]},
                      f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f'[字体] 缓存写入失败：{e}')


def _collect_fonts(families: list) -> tuple:
    """枚举能显示界面文字的系统字体，合并别名后按中文习惯排序。"""
    groups = {}
    for family in families:
        # 点阵字体无法缩放，放大后会严重锯齿。
        if not QFontDatabase.isScalable(family):
            continue
        if not set(QFontDatabase.writingSystems(family)) & set(CJK_WRITING_SYSTEMS):
            continue
        groups.setdefault(_font_signature(family), []).append(family)

    collator = QCollator(QLocale(QLocale.Language.Chinese, QLocale.Country.China))
    fonts = [_font_names(aliases) for aliases in groups.values()]
    fonts.sort(key=cmp_to_key(lambda a, b: collator.compare(a[1], b[1])))
    return tuple(fonts)


def _font_signature(family: str) -> bytes:
    """渲染取样文字作为字体指纹。

    系统会把同一字体的中英文名各登记一次，例如「宋体」和「SimSun」；
    二者指向同一字体文件，渲染结果完全相同，据此可以合并为一项。
    """
    font = QFont(family)
    font.setPixelSize(16)
    image = QImage(72, 22, QImage.Format.Format_Grayscale8)
    image.fill(Qt.GlobalColor.white)
    painter = QPainter(image)
    painter.setFont(font)
    painter.drawText(image.rect(), Qt.AlignmentFlag.AlignLeft, FONT_PROBE_TEXT)
    painter.end()
    return image.constBits().tobytes()


def _font_names(aliases: list) -> tuple:
    """在同一字体的多个名称中选出持久化用名和显示用名。

    英文名在任何语言的系统上都能解析，用于持久化；中文名更易辨认，用于显示。
    """
    ordered = sorted(aliases, key=lambda name: (len(name), name))
    latin = [name for name in ordered if name.isascii()]
    localized = [name for name in ordered if not name.isascii()]
    value = latin[0] if latin else ordered[0]
    return value, (localized[0] if localized else value)


def label_for_font(value: str) -> str:
    """将持久化字体名转换为显示文本，列表外的字体直接显示其字体名。"""
    for family, label in available_fonts():
        if family == value:
            return label
    return str(value) or DEFAULT_FONT_LABEL


def font_for_label(label: str) -> str:
    """将显示文本转换为持久化字体名，列表外的文本按字体名处理。"""
    for family, text in available_fonts():
        if text == label:
            return family
    return label


def normalize_font(value: str) -> str:
    """规范化字体名，未安装的字体回退为系统默认。"""
    text = str(value or '').strip()
    if text and text in QFontDatabase.families():
        return text
    return ''


def font_families(value: str) -> tuple:
    """返回所选字体及其回退字体的完整顺序。"""
    family = normalize_font(value)
    return (family, *FALLBACK_FONTS) if family else FALLBACK_FONTS


def normalize_color(value: str) -> str:
    """规范化 ``#RRGGBB`` 颜色值，非法输入回退到默认色。"""
    text = str(value or '').strip()
    if len(text) == 7 and text.startswith('#'):
        try:
            int(text[1:], 16)
            return text.upper()
        except ValueError:
            pass
    return DEFAULT_COLOR


def apply_theme(mode: str, color: str):
    """应用主题，并刷新原生标签、强调色按钮和资源图标。

    传入 ``save=False`` 可阻止 qfluentwidgets 另写一份配置，确保本应用配置是唯一数据源。
    """
    disable_dark_color_boost()
    align_fluent_shadows()
    patch_fluent_styles()
    patch_fluent_menus()
    patch_fluent_badges()
    patch_accent_button_icons()
    target_mode = _MODE_MAP.get(str(mode), Theme.AUTO)
    target_color = QColor(normalize_color(color))
    color_changed = qconfig.get(qconfig.themeColor) != target_color
    # 先更新颜色，再一次性刷新样式，隐藏的控件在下次绘制时应用新主题。
    qconfig.set(qconfig.themeColor, target_color, save=False)
    if qconfig.get(qconfig.themeMode) != target_mode:
        setTheme(target_mode, save=False, lazy=True)
    elif color_changed:
        updateStyleSheet(lazy=True)
    _apply_native_widget_style()
    _patch_widgets()
    icons.refresh_all()


def apply_font(value: str):
    """应用界面字体，使其同时作用于样式表、新建控件和已创建控件。"""
    families = list(font_families(value))
    setFontFamilies(families, save=False)
    updateStyleSheet()
    _apply_widget_fonts(families)


def _apply_widget_fonts(families: list):
    """把字体族和微调偏好写入应用默认字体和已创建的控件，各控件的字号与字重保持不变。

    qfluentwidgets 组件在构造时就固定了自己的字体，仅改配置只能影响此后新建的控件。
    """
    app = QApplication.instance()
    if app is None:
        return

    font = app.font()
    font.setFamilies(families)
    font.setHintingPreference(FONT_HINTING)
    font.setFeature(TABULAR_NUMBERS_TAG, 1)
    app.setFont(font)

    # 应用默认字体只覆盖未显式设置字体的控件，其余逐个改写字体族、微调偏好与等宽数字特性。
    for widget in app.allWidgets():
        widget_font = widget.font()
        if (widget_font.families() == families
                and widget_font.hintingPreference() == FONT_HINTING
                and widget_font.featureValue(TABULAR_NUMBERS_TAG) == 1):
            continue
        widget_font.setFamilies(families)
        widget_font.setHintingPreference(FONT_HINTING)
        widget_font.setFeature(TABULAR_NUMBERS_TAG, 1)
        widget.setFont(widget_font)


def _apply_native_widget_style():
    """让 qfluentwidgets 未覆盖的原生控件跟随主题。

    原生标签单独更新文字颜色，保留应用调色板，避免干扰 Windows 窗口的明暗外观。
    QSplitter 分隔条保持透明，控件自身指定的颜色不受影响。
    """
    app = QApplication.instance()
    if app is None:
        return
    style = 'QSplitter::handle { background: transparent; }'
    if app.styleSheet() != style:
        app.setStyleSheet(style)
    for widget in app.allWidgets():
        if type(widget) is QLabel:
            _patch_native_label(widget)


def create_color_dialog(color, parent, title: str = '选择主题色'):
    """创建取色对话框，并本地化 qfluentwidgets 的内置英文文案。"""
    dialog = ColorDialog(color, title, parent)
    dialog.editLabel.setText('编辑颜色')
    dialog.redLabel.setText('红')
    dialog.greenLabel.setText('绿')
    dialog.blueLabel.setText('蓝')
    dialog.opacityLabel.setText('不透明度')
    dialog.yesButton.setText('确定')
    dialog.cancelButton.setText('取消')
    return dialog


CARD_TITLE_POINT_SIZE = 10
COMPACT_CARD_TITLE_POINT_SIZE = 9
PAGE_CARD_SPACING = 5
PAGE_SECTION_SPACING = 20
PAGE_TITLE_SPACING = 10
PAGE_TITLE_HEIGHT = 30
PAGE_TITLE_PIXEL_SIZE = 20


def space_page_section(layout, title, *, separated=False):
    """统一导航页的分区标题、标题下方留白和同一布局内的分区间隔。"""
    font = title.font()
    font.setPixelSize(PAGE_TITLE_PIXEL_SIZE)
    font.setWeight(QFont.Weight.DemiBold)
    title.setFont(font)
    title.setFixedHeight(PAGE_TITLE_HEIGHT)
    index = layout.indexOf(title)
    spacing = max(0, layout.spacing())
    if separated:
        layout.insertSpacing(index, max(0, PAGE_SECTION_SPACING - spacing))
        index += 1
    layout.insertSpacing(index + 1, max(0, PAGE_TITLE_SPACING - spacing))


def make_card_title(text: str, parent=None, *, point_size=CARD_TITLE_POINT_SIZE) -> StrongBodyLabel:
    """沿用 Designer 页面的标题风格，同一区域共用字号和粗体。"""
    label = StrongBodyLabel(text, parent)
    font = label.font()
    font.setPointSize(point_size)
    font.setWeight(QFont.Weight.Bold)
    label.setFont(font)
    return label


# DWMWA_USE_IMMERSIVE_DARK_MODE 在 Windows 10 20H1 起为 20，更早的版本为 19
_DARK_TITLE_BAR_ATTRIBUTES = (20, 19)


def window_background() -> QColor:
    """返回与当前主题匹配的窗口背景色。"""
    return QColor(32, 32, 32) if isDarkTheme() else QColor(243, 243, 243)


def apply_title_bar_theme(widget):
    """设置系统标题栏的明暗；不支持的系统上保持默认外观。"""
    if sys.platform != 'win32':
        return
    value = ctypes.c_int(1 if isDarkTheme() else 0)
    hwnd = int(widget.winId())
    for attribute in _DARK_TITLE_BAR_ATTRIBUTES:
        result = ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value))
        if result == 0:
            break


HELP_ICON_SIZE = 14
HELP_ICON_MARGIN = 4


def draw_centered_text(painter: QPainter, rect: QRectF, text: str) -> None:
    """按字形实际墨迹边界将单行文字水平与视觉垂直居中绘制到 ``rect`` 内。"""
    if not text:
        return
    metrics = QFontMetricsF(painter.font())
    tbr = metrics.tightBoundingRect(text)
    x = rect.center().x() - metrics.horizontalAdvance(text) / 2.0
    if tbr.isEmpty():
        baseline = rect.top() + (rect.height() - metrics.height()) / 2.0 + metrics.ascent()
    else:
        baseline = rect.center().y() - tbr.center().y()
    painter.drawText(QPointF(x, baseline), text)


def widget_text_ink_center_y(widget: QWidget, *, first_line: bool = False) -> float | None:
    """返回标签或按钮文字墨迹在其自身坐标系中的视觉垂直中心。"""
    if widget is None or not isValid(widget):
        return None
    if isinstance(widget, QLabel):
        raw = widget.text()
        text = raw.strip()
        if not text:
            return None
        sample = next((line for line in raw.splitlines() if line.strip()), text)
        metrics = QFontMetricsF(widget.font())
        tbr = metrics.tightBoundingRect(sample)
        if tbr.isEmpty():
            return None
        contents = QRectF(widget.contentsRect())
        valign = widget.alignment() & Qt.AlignmentFlag.AlignVertical_Mask
        if widget.wordWrap():
            wrapped = metrics.boundingRect(
                QRectF(0.0, 0.0, max(1.0, contents.width()), 1e6),
                int(widget.alignment()) | int(Qt.TextFlag.TextWordWrap),
                raw,
            )
            text_h = min(contents.height(), max(metrics.height(), wrapped.height()))
            if valign == Qt.AlignmentFlag.AlignTop:
                top_y = contents.top()
            elif valign == Qt.AlignmentFlag.AlignBottom:
                top_y = contents.bottom() - text_h
            else:
                top_y = contents.top() + (contents.height() - text_h) / 2.0
            if first_line or wrapped.height() <= metrics.height() * 1.4:
                return top_y + metrics.ascent() + tbr.center().y()
            first_top = top_y + metrics.ascent() + tbr.top()
            last_bot = top_y + text_h - metrics.height() + metrics.ascent() + tbr.bottom()
            return (first_top + last_bot) / 2.0

        if valign == Qt.AlignmentFlag.AlignTop:
            line_top = contents.top()
        elif valign == Qt.AlignmentFlag.AlignBottom:
            line_top = contents.bottom() - metrics.height()
        else:
            line_top = contents.top() + (contents.height() - metrics.height()) / 2.0
        return line_top + metrics.ascent() + tbr.center().y()

    if isinstance(widget, QAbstractButton):
        text = widget.text().strip()
        if not text:
            return None
        metrics = QFontMetricsF(widget.font())
        tbr = metrics.tightBoundingRect(text)
        if tbr.isEmpty():
            return None
        rect = QRectF(widget.rect())
        baseline = rect.top() + (rect.height() - metrics.height()) / 2.0 + metrics.ascent()
        return baseline + tbr.center().y()

    return None


def _find_layout_chain(layout: QLayout, target: QWidget):
    for i in range(layout.count()):
        item = layout.itemAt(i)
        if item is None:
            continue
        if item.widget() is target:
            return [(layout, item)]
        sub = item.layout()
        if sub is not None:
            found = _find_layout_chain(sub, target)
            if found is not None:
                return [(layout, item), *found]
    return None


def find_row_text_anchor(widget: QWidget) -> tuple[QWidget | None, bool]:
    """在同行横向布局中查找用于视觉对齐的文字参考控件，并返回是否顶对齐首行。"""
    parent = widget.parentWidget()
    if parent is None or not isValid(parent):
        return None, False
    root_layout = parent.layout()
    if root_layout is None:
        return None, False
    chain = _find_layout_chain(root_layout, widget)
    if not chain:
        return None, False

    top_aligned = False
    for lay, item in reversed(chain):
        if not isinstance(lay, QHBoxLayout):
            break
        if item.alignment() & Qt.AlignmentFlag.AlignTop:
            top_aligned = True
        label_candidate = None
        button_candidate = None
        for i in range(lay.count()):
            sib_item = lay.itemAt(i)
            sib = sib_item.widget() if sib_item is not None else None
            if (
                sib is None
                or sib is widget
                or not isValid(sib)
                or not sib.isVisibleTo(parent)
                or isinstance(sib, InfoBadge)
                or getattr(sib, '_is_optical_inline_item', False)
            ):
                continue
            if isinstance(sib, QLabel) and sib.text().strip():
                label_candidate = sib
                break
            if button_candidate is None and isinstance(sib, QAbstractButton) and sib.text().strip():
                button_candidate = sib
        chosen = label_candidate or button_candidate
        if chosen is not None:
            return chosen, top_aligned
    return None, top_aligned


def row_optical_center_y(widget: QWidget, *, anchor: QWidget | None = None) -> float | None:
    """计算同行文字参考控件在 ``widget`` 自身坐标系下的视觉中心 Y。"""
    first_line = False
    if anchor is not None:
        if not isValid(anchor) or not anchor.isVisible():
            return None
        if isinstance(anchor, QLabel) and anchor.wordWrap():
            first_line = True
    else:
        anchor, first_line = find_row_text_anchor(widget)
        if anchor is None:
            return None

    anchor_y = widget_text_ink_center_y(anchor, first_line=first_line)
    if anchor_y is None:
        return None

    if anchor.parentWidget() is widget.parentWidget():
        return anchor_y + float(anchor.y() - widget.y())
    common = widget.window()
    if common is None or anchor.window() is not common:
        return None
    offset = anchor.mapTo(common, QPoint()).y() - widget.mapTo(common, QPoint()).y()
    return anchor_y + float(offset)


class _HelpIcon(IconWidget):
    """在控件内部留出绘制边距，容纳分数缩放下的抗锯齿边缘。"""

    _is_optical_inline_item = True
    title = None

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing |
                               QPainter.RenderHint.SmoothPixmapTransform)
        margin = HELP_ICON_MARGIN
        rect = QRectF(self.rect()).adjusted(margin, margin, -margin, -margin)
        if self.title is not None and self.title.text():
            center = row_optical_center_y(self, anchor=self.title)
            if center is not None:
                rect.moveCenter(QPointF(rect.center().x(), center))
        drawIcon(self._icon, painter, rect)


def make_help_icon(text: str = '', parent=None) -> QWidget:
    """创建悬停时显示说明的信息图标；没有说明时隐藏。"""
    holder = _HelpIcon(icons.SystemIcon.HELP, parent)
    extent = HELP_ICON_SIZE + HELP_ICON_MARGIN * 2
    holder.setFixedSize(extent, extent)
    holder.installEventFilter(ToolTipFilter(holder, 300, ToolTipPosition.TOP))
    set_help_text(holder, text)
    return holder


def set_help_text(icon: QWidget, text: str):
    """更新说明图标的内容；没有说明时隐藏图标。"""
    icon.setToolTip(text or '')
    icon.setVisible(bool(text))


def make_title_row(title: QWidget, help_text: str = ''):
    """把标题与说明图标排成一行，返回行布局与说明图标。"""
    row = QHBoxLayout()
    row.setSpacing(8)
    row.addWidget(title, alignment=Qt.AlignmentFlag.AlignVCenter)
    icon = make_help_icon(help_text, title.parentWidget())
    icon.title = title
    row.addWidget(icon, alignment=Qt.AlignmentFlag.AlignVCenter)
    row.addStretch(1)
    return row, icon


def wrap_title_with_help(layout, title: QWidget, help_text: str = ''):
    """把布局中已有的标题替换为带说明图标的标题行。"""
    index = layout.indexOf(title)
    layout.removeWidget(title)
    row, icon = make_title_row(title, help_text)
    layout.insertLayout(index, row)
    return row, icon


# 深色模式会把强调色按钮的文字和图标改黑；应用保留饱和强调色，统一使用白色文字与白色图标。
ACCENT_BUTTON_TYPES = (
    PrimaryPushButton, PrimarySplitPushButton, PrimaryToolButton,
    PrimaryDropDownPushButton, PrimaryDropDownToolButton, PrimarySplitToolButton,
)

_ACCENT_RULE_MARKER = '/* app-accent-text */'


def _accent_text_rule() -> str:
    divider = ThemeColor.LIGHT_3.color().name()
    return '\n'.join((
        '',
        _ACCENT_RULE_MARKER,
        'PrimaryPushButton, PrimarySplitPushButton, PrimaryToolButton,',
        'PrimaryDropDownPushButton, PrimaryDropDownToolButton, PrimarySplitToolButton {',
        '    color: white;',
        '}',
        'PrimaryPushButton:pressed, PrimarySplitPushButton:pressed, PrimaryToolButton:pressed,',
        'PrimaryDropDownPushButton:pressed, PrimaryDropDownToolButton:pressed, PrimarySplitToolButton:pressed {',
        '    color: rgba(255, 255, 255, 0.78);',
        '}',
        '#primarySplitPushButton:enabled, #primarySplitToolButton:enabled {',
        f'    border-right: 1px solid {divider};',
        '}',
        '',
    ))

_accent_icons_patched = False


def patch_accent_button_icons():
    """幂等修正强调色按钮在深色模式下把图标和下拉箭头反色为黑色的问题。"""
    global _accent_icons_patched
    if _accent_icons_patched:
        return

    def _resolve_white(icon):
        if isinstance(icon, FluentIconBase):
            return icon.icon(Theme.DARK)
        if isinstance(icon, Icon):
            return icon.fluentIcon.icon(Theme.DARK)
        return icon

    def _primary_push_draw_icon(self, icon, painter, rect, state=QIcon.State.Off):
        if not self.isEnabled():
            painter.setOpacity(0.786 if isDarkTheme() else 0.9)
        PushButton._drawIcon(self, _resolve_white(icon), painter, rect, state)

    def _primary_tool_draw_icon(self, icon, painter, rect, state=QIcon.State.Off):
        if not self.isEnabled():
            painter.setOpacity(0.786 if isDarkTheme() else 0.9)
        return drawIcon(_resolve_white(icon), painter, rect, state)

    def _primary_split_drop_draw_icon(self, icon, painter, rect):
        rect.translate(0, self.arrowAni.y if self.isEnabled() else 0)
        if self.isPressed:
            painter.setOpacity(0.7)
        elif self.isHover:
            painter.setOpacity(0.9)
        else:
            painter.setOpacity(1)
        PrimaryToolButton._drawIcon(self, _resolve_white(icon), painter, rect)

    def _primary_dropdown_draw_icon(self, painter, rect):
        FluentIcon.ARROW_DOWN.render(painter, rect, Theme.DARK)

    PrimaryPushButton._drawIcon = _primary_push_draw_icon
    PrimaryToolButton._drawIcon = _primary_tool_draw_icon
    PrimarySplitDropButton._drawIcon = _primary_split_drop_draw_icon
    PrimaryDropDownButtonBase._drawDropDownIcon = _primary_dropdown_draw_icon
    _accent_icons_patched = True

_widget_patcher = None


def _patch_native_label(widget):
    # Qt 会在父控件应用样式时保留子标签的调色板，需要单独更新原生标签。
    palette = widget.palette()
    color = QColor('#FFFFFF' if isDarkTheme() else '#000000')
    if palette.color(QPalette.ColorRole.WindowText) != color:
        palette.setColor(QPalette.ColorRole.WindowText, color)
        widget.setPalette(palette)


def _patch_accent_button(widget):
    """将白字与分割线规则追加到强调色按钮自身的样式表，并在主题色变化时同步刷新。

    应用级样式表优先级不足以覆盖组件的 ``color: black``，必须修改控件级样式。
    """
    rule = _accent_text_rule()
    style = widget.styleSheet()
    if style.endswith(rule):
        return
    marker_idx = style.find(_ACCENT_RULE_MARKER)
    base = style[:marker_idx].rstrip('\n') if marker_idx >= 0 else style
    widget.setStyleSheet(base + rule)


def _use_point_font(widget):
    """把控件的像素字号换算为等效的点数字号。

    Qt 样式表引擎处理工具按钮的悬停状态时会读取字体的点数，像素字体读到的是 -1，
    在缩放比例与主屏不同的屏幕上会因此输出 QFont::setPointSize 警告。
    """
    font = widget.font()
    if font.pixelSize() <= 0:
        return
    font.setPointSizeF(font.pixelSize() * 72 / widget.logicalDpiY())
    widget.setFont(font)


# 分数缩放下的投影物理像素对齐

_FLUENT_SHADOW_MODULES = (
    'qfluentwidgets.common.animation',
    'qfluentwidgets.components.date_time.calendar_view',
    'qfluentwidgets.components.date_time.picker_base',
    'qfluentwidgets.components.dialog_box.mask_dialog_base',
    'qfluentwidgets.components.widgets.flyout',
    'qfluentwidgets.components.widgets.menu',
    'qfluentwidgets.components.widgets.tab_view',
    'qfluentwidgets.components.widgets.teaching_tip',
    'qfluentwidgets.components.widgets.tool_tip',
    'qfluentwidgets.window.splash_screen',
)

_INDIRECT_SHADOW_ATTRS = ('container', 'iconWidget')

_shadows_aligned = False


def _align_shadow_origin(coord: float, dpr: float) -> int:
    """向下寻找不超过 ``coord`` 且乘以 ``dpr`` 落到整数物理像素的逻辑坐标。"""
    start = math.floor(coord)
    best = start
    best_err = 1.0
    # 常见 Windows / Qt 分数缩放分母为 2/4/8/16（如 1.25、1.5、1.75），最多回退 64px 即可找到精确解或最优近似。
    for candidate in range(start, start - 64, -1):
        scaled = candidate * dpr
        err = abs(scaled - round(scaled))
        if err < 1e-6:
            return candidate
        if err < best_err:
            best_err = err
            best = candidate
    return best


class AlignedDropShadowEffect(QGraphicsDropShadowEffect):
    """在分数缩放下把投影离屏缓冲的左上角对齐到整数物理像素。

    Qt 绘制 ``QGraphicsDropShadowEffect`` 时会把目标控件先渲染到离屏像素图再贴回窗口；
    当投影扩展后的窗口逻辑起点乘以 ``devicePixelRatioF()`` 不是整数时，贴回会产生亚像素重采样，
    导致下拉菜单、弹窗、气泡提示等浮层内文字发虚、笔画粗细不均。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._target_ref = None
        self._bound = False

    def _bind_target(self, widget: QWidget):
        if isinstance(widget, QWidget) and isValid(widget):
            self._target_ref = weakref.ref(widget)
            self._bound = True

    def _target_widget(self):
        if self._bound:
            cached = self._target_ref() if self._target_ref is not None else None
            if cached is not None and isValid(cached) and cached.graphicsEffect() is self:
                return cached
            self._target_ref = None
            return None

        parent = self.parent()
        if isinstance(parent, QWidget) and isValid(parent):
            if parent.graphicsEffect() is self:
                self._bind_target(parent)
                return parent
            # ToolTip / SplashScreen 把外层窗口作为 parent，实际效果挂载在子控件上。
            # 不调用 findChildren()，避免父控件析构期间遍历半销毁的子控件列表触发 Qt 断言中止。
            for attr in _INDIRECT_SHADOW_ATTRS:
                child = getattr(parent, attr, None)
                if isinstance(child, QWidget) and isValid(child) and child.graphicsEffect() is self:
                    self._bind_target(child)
                    return child
            return None

        # DropShadowAnimation 把动画对象作为 parent，实际效果挂载在动画所属控件上。
        if parent is not None and isValid(parent):
            grand = parent.parent()
            if isinstance(grand, QWidget) and isValid(grand) and grand.graphicsEffect() is self:
                self._bind_target(grand)
                return grand
        return None

    def boundingRectFor(self, rect: QRectF) -> QRectF:
        bounds = super().boundingRectFor(rect)
        if not self.isEnabled() or rect.isEmpty() or bounds.isEmpty() or QApplication.closingDown():
            return bounds
        target = self._target_widget()
        if target is None:
            return bounds
        dpr = target.devicePixelRatioF()
        if dpr <= 0 or float(dpr).is_integer():
            return bounds

        window = target.window()
        origin = target.mapTo(window, QPoint()) if window is not None else QPoint()
        eff_x = float(origin.x()) - (rect.left() - bounds.left())
        eff_y = float(origin.y()) - (rect.top() - bounds.top())
        extra_left = eff_x - _align_shadow_origin(eff_x, dpr)
        extra_top = eff_y - _align_shadow_origin(eff_y, dpr)
        return bounds.adjusted(-extra_left, -extra_top, 0.0, 0.0)


def align_fluent_shadows():
    """幂等替换 qfluentwidgets 的投影效果类，覆盖菜单、弹窗、提示等所有浮层组件。"""
    global _shadows_aligned
    if _shadows_aligned:
        return
    for name in _FLUENT_SHADOW_MODULES:
        try:
            module = importlib.import_module(name)
        except Exception:
            continue
        if getattr(module, 'QGraphicsDropShadowEffect', None) is QGraphicsDropShadowEffect:
            module.QGraphicsDropShadowEffect = AlignedDropShadowEffect
    for name, module in list(sys.modules.items()):
        if not name.startswith('qfluentwidgets.') or module is None:
            continue
        if getattr(module, 'QGraphicsDropShadowEffect', None) is QGraphicsDropShadowEffect:
            module.QGraphicsDropShadowEffect = AlignedDropShadowEffect
    _shadows_aligned = True


_styles_patched = False
_SHARED_FACTORY_STYLES: dict[str, QStyle] = {}
_FLUENT_DYNAMIC_STYLE_MODULES = (
    'qfluentwidgets.common.style_sheet',
    'qfluentwidgets.components.widgets.command_bar',
    'qfluentwidgets.components.widgets.line_edit',
    'qfluentwidgets.components.widgets.table_view',
    'qfluentwidgets.components.widgets.tree_view',
)


def _shared_factory_style(name: str, *, adopt: QStyle | None = None):
    """缓存按名称创建的共享 QStyle 并挂到 QApplication，避免 setStyle 后被立即回收成悬空指针。"""
    key = str(name).lower()
    cached = _SHARED_FACTORY_STYLES.get(key)
    if cached is not None and isValid(cached):
        return cached
    style = adopt if (adopt is not None and isValid(adopt)) else QStyleFactory.create(name)
    if style is not None:
        app = QApplication.instance()
        if app is not None and style.parent() is None:
            style.setParent(app)
        _SHARED_FACTORY_STYLES[key] = style
    return style


def patch_fluent_styles():
    """幂等修正 qfluentwidgets 向 setStyle 传入临时无主 QStyle 导致 PySide6 立即释放的崩溃缺陷。"""
    global _styles_patched
    if _styles_patched:
        return

    from qfluentwidgets.common import style_sheet as fluent_style_sheet
    from qfluentwidgets.components.widgets import menu as fluent_menu

    orig_update_dynamic_style = getattr(fluent_style_sheet, 'updateDynamicStyle', None)
    qt_version = getattr(fluent_style_sheet, 'QT_VERSION', (0, 0, 0))

    def _safe_update_dynamic_style(widget: QWidget):
        if sys.platform != 'win32' or qt_version < (6, 8, 0):
            widget.setStyle(QApplication.style())
            return
        style = _shared_factory_style('windowsvista')
        widget.setStyle(style if style is not None else QApplication.style())

    if callable(orig_update_dynamic_style):
        fluent_style_sheet.updateDynamicStyle = _safe_update_dynamic_style
        for mod_name in _FLUENT_DYNAMIC_STYLE_MODULES:
            try:
                module = importlib.import_module(mod_name)
            except Exception:
                continue
            if getattr(module, 'updateDynamicStyle', None) is orig_update_dynamic_style:
                module.updateDynamicStyle = _safe_update_dynamic_style
        for mod_name, module in list(sys.modules.items()):
            if not mod_name.startswith('qfluentwidgets.') or module is None:
                continue
            if getattr(module, 'updateDynamicStyle', None) is orig_update_dynamic_style:
                module.updateDynamicStyle = _safe_update_dynamic_style

    def _wrap_menu_set_style(cls):
        orig_set_style = cls.setStyle

        def _safe_set_style(self, style):
            if (
                style is not None
                and isValid(style)
                and style is not QApplication.style()
                and style.parent() is None
            ):
                style_name = style.objectName().lower()
                if style_name in ('fusion', 'windowsvista'):
                    shared = _shared_factory_style(style_name, adopt=style)
                    if shared is not None:
                        style = shared
                else:
                    style.setParent(self)
            return orig_set_style(self, style)

        cls.setStyle = _safe_set_style

    _wrap_menu_set_style(fluent_menu.RoundMenu)
    if hasattr(fluent_menu, 'DWMMenu'):
        _wrap_menu_set_style(fluent_menu.DWMMenu)

    _styles_patched = True


_menus_patched = False


def _sync_round_menu_icon_slots(menu, *, skip_action=None, skip_submenu=None):
    """菜单首次出现图标条目时，为先前加入的无图标条目补齐占位图标和文本缩进。"""
    for existing in menu._actions:
        if existing is skip_action:
            continue
        item = existing.property('item')
        if item is None or menu.view.itemWidget(item) is not None:
            continue
        item.setIcon(menu._createItemIcon(existing))
        menu._adjustItemText(item, existing)
    for submenu in menu._subMenus:
        if submenu is skip_submenu:
            continue
        item = submenu.menuItem
        if item is None:
            continue
        item.setIcon(menu._createItemIcon(submenu))
        title = ' ' + submenu.title()
        item.setText(title)
        width = 72 + menu.view.fontMetrics().boundingRect(title).width()
        item.setSizeHint(QSize(width, menu.itemHeight))
        widget = menu.view.itemWidget(item)
        if widget is not None:
            widget.resize(item.sizeHint())
    menu.view.adjustSize()


def patch_fluent_menus():
    """幂等修正 qfluentwidgets ``RoundMenu`` 的清空残留与图标列对齐缺陷。"""
    global _menus_patched
    if _menus_patched:
        return

    orig_clear = RoundMenu.clear
    orig_create_action_item = RoundMenu._createActionItem
    orig_create_submenu_item = RoundMenu._createSubMenuItem

    def _clear(self):
        for action in list(self._actions):
            try:
                action.changed.disconnect(self._onActionChanged)
            except (RuntimeError, TypeError):
                pass
        orig_clear(self)
        # RoundMenu.addSeparator() 直接向 view 追加项而不记入 _actions，原 clear() 会残留分隔线。
        if self.view.count():
            self.view.clear()
        if self.timer.isActive():
            self.timer.stop()
        self.lastHoverItem = None
        self.lastHoverSubMenuItem = None
        # MenuActionListWidget.adjustSize() 通过 setFixedSize 锁定了 minimumWidth，清空时须归零以便重建后回缩。
        self.view.setMinimumWidth(0)
        self.view.adjustSize()
        self.adjustSize()

    def _add_separator(self):
        # 分隔线按视口全宽绘制，无需用当前 view 宽度撑大 sizeHint，避免反复重建时宽度逐次 +2px 膨胀。
        item = QListWidgetItem()
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        item.setSizeHint(QSize(1, 9))
        self.view.addItem(item)
        item.setData(Qt.ItemDataRole.DecorationRole, 'seperator')
        self.adjustSize()

    def _create_action_item(self, action, before=None):
        had_icon = self._hasItemIcon()
        item = orig_create_action_item(self, action, before)
        if not had_icon and self._hasItemIcon():
            _sync_round_menu_icon_slots(self, skip_action=action)
        return item

    def _create_submenu_item(self, menu):
        had_icon = self._hasItemIcon()
        item, widget = orig_create_submenu_item(self, menu)
        if not had_icon and self._hasItemIcon():
            _sync_round_menu_icon_slots(self, skip_submenu=menu)
        return item, widget

    RoundMenu.clear = _clear
    RoundMenu.addSeparator = _add_separator
    RoundMenu._createActionItem = _create_action_item
    RoundMenu._createSubMenuItem = _create_submenu_item
    _menus_patched = True


_badges_patched = False
_BADGE_OPTICAL_MARGIN = 2


def patch_fluent_badges():
    """幂等修正 qfluentwidgets ``InfoBadge`` 的文字视觉居中与同行文字对齐。"""
    global _badges_patched
    if _badges_patched:
        return

    orig_paint = InfoBadge.paintEvent
    orig_size_hint = InfoBadge.sizeHint
    orig_min_size_hint = InfoBadge.minimumSizeHint

    def _inline_size(self, base: QSize) -> QSize:
        if type(self) is not InfoBadge or self.manager is not None:
            return base
        pill_h = max(18, base.height())
        return QSize(base.width(), pill_h + _BADGE_OPTICAL_MARGIN * 2)

    def _size_hint(self) -> QSize:
        return _inline_size(self, orig_size_hint(self))

    def _min_size_hint(self) -> QSize:
        return _inline_size(self, orig_min_size_hint(self))

    def _paint_event(self, event):
        if type(self) is not InfoBadge:
            orig_paint(self, event)
            return
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._backgroundColor())

        full_h = float(self.height())
        if self.manager is not None:
            pill_h = full_h
            top = 0.0
        else:
            pill_h = min(full_h, float(max(18, orig_size_hint(self).height())))
            target_y = row_optical_center_y(self)
            center_y = target_y if target_y is not None else full_h / 2.0
            top = max(0.0, min(full_h - pill_h, center_y - pill_h / 2.0))

        pill_rect = QRectF(0.0, top, float(self.width()), pill_h)
        radius = pill_rect.height() / 2.0
        painter.drawRoundedRect(pill_rect, radius, radius)

        painter.setFont(self.font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        draw_centered_text(painter, pill_rect, self.text())

    InfoBadge.sizeHint = _size_hint
    InfoBadge.minimumSizeHint = _min_size_hint
    InfoBadge.paintEvent = _paint_event
    _badges_patched = True


def _patch_shadow_effect(widget):
    """把控件上已挂载的原生投影替换为物理像素对齐版本，并绑定对齐投影的目标控件。"""
    if not isinstance(widget, QWidget):
        return
    effect = widget.graphicsEffect()
    if isinstance(effect, AlignedDropShadowEffect):
        effect._bind_target(widget)
        return
    if type(effect) is not QGraphicsDropShadowEffect:
        return
    aligned = AlignedDropShadowEffect(widget)
    aligned.setBlurRadius(effect.blurRadius())
    aligned.setOffset(effect.offset())
    aligned.setColor(effect.color())
    aligned.setEnabled(effect.isEnabled())
    aligned._bind_target(widget)
    for owner in (widget, widget.parentWidget()):
        if owner is not None and getattr(owner, 'shadowEffect', None) is effect:
            owner.shadowEffect = aligned
    widget.setGraphicsEffect(aligned)


def _patch_widget(widget):
    """对单个控件应用全部修正。"""
    if type(widget) is QLabel:
        _patch_native_label(widget)
    if isinstance(widget, ACCENT_BUTTON_TYPES):
        _patch_accent_button(widget)
    if isinstance(widget, QToolButton):
        _use_point_font(widget)
    _patch_shadow_effect(widget)


class _WidgetPatcher(QObject):
    """在控件完成样式装配或字体变化时，为新建控件补充应用级修正。"""

    WATCHED = (QEvent.Type.Polish, QEvent.Type.StyleChange)

    def eventFilter(self, obj, event):
        event_type = event.type()
        if event_type in self.WATCHED:
            _patch_widget(obj)
        elif event_type == QEvent.Type.FontChange and isinstance(obj, QToolButton):
            _use_point_font(obj)
        return False


def _patch_widgets():
    """修正现有控件，并安装过滤器覆盖后续创建的控件。"""
    global _widget_patcher

    app = QApplication.instance()
    if app is None:
        return
    if _widget_patcher is None:
        for widget in app.allWidgets():
            _patch_widget(widget)
        _widget_patcher = _WidgetPatcher()
        app.installEventFilter(_widget_patcher)
    else:
        for widget in app.allWidgets():
            if isinstance(widget, ACCENT_BUTTON_TYPES):
                _patch_accent_button(widget)

# 强调色派生规则

_boost_disabled = False


def _plain_theme_color(self):
    """直接从用户所选颜色派生各级强调色，不受明暗模式影响。

    默认实现会在深色模式下显著提亮并降低饱和度，导致实际颜色偏离选择值。
    此实现保留 PRIMARY 原色，只为悬停和按下状态计算固定比例的深浅变体。
    """
    base = qconfig.get(qconfig._cfg.themeColor)
    hue, saturation, value, _ = base.getHsvF()

    if self == ThemeColor.DARK_1:
        value *= 0.75
    elif self == ThemeColor.DARK_2:
        saturation *= 1.05
        value *= 0.5
    elif self == ThemeColor.DARK_3:
        saturation *= 1.1
        value *= 0.4
    elif self == ThemeColor.LIGHT_1:
        value *= 1.05
    elif self == ThemeColor.LIGHT_2:
        saturation *= 0.75
        value *= 1.05
    elif self == ThemeColor.LIGHT_3:
        saturation *= 0.65
        value *= 1.05

    return QColor.fromHsvF(hue, min(saturation, 1), min(value, 1))


def disable_dark_color_boost():
    """幂等替换 qfluentwidgets 的强调色派生实现。

    第三方库结构变化时只记录错误并保留默认行为，不阻断应用启动。
    """
    global _boost_disabled
    if _boost_disabled:
        return

    try:
        ThemeColor.color = _plain_theme_color
        _boost_disabled = True
    except Exception as e:
        print(f'[主题] 未能取消深色模式提亮，将沿用默认行为：{e}')


# 模块导入即启用样式所有权补丁，覆盖未调用 apply_theme() 前构造的菜单与输入控件。
patch_fluent_styles()
