"""AI 审校工作台统一设计系统：主题色板、极简标签栏、精致卡片、行内修订视图与布局工具。"""

from __future__ import annotations

import html
import weakref
from contextlib import contextmanager
from math import ceil

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QIcon,
    QIconEngine,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QSplitterHandle,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    CaptionLabel,
    FluentIcon,
    RoundMenu,
    isDarkTheme,
    qconfig,
    setCustomStyleSheet,
    themeColor,
)
from shiboken6 import isValid

from app.ai_studio.model import EditSuggestion, build_inline_runs
from ui import theme
from ui.icons import FluentSystemIcon
from ui.scrolling import configure_reading_scroll

# 三栏顶部统一基准高度，保证从左到右一条贯通水平基线
PANEL_HEADER_HEIGHT = 46

CATEGORY_LABELS = {
    'pronunciation': '读音',
    'term': '术语',
    'expression': '表达',
    'rewrite': '改写',
    'manual': '手动',
}

STATUS_LABELS = {
    'pending': '待确认',
    'accepted': '已采用',
    'rejected': '已忽略',
}


def _rgba(color: QColor, alpha: float) -> str:
    return f'rgba({color.red()}, {color.green()}, {color.blue()}, {alpha:.3f})'


def _parse_css_color(spec: str) -> QColor:
    """将十六进制或 ``rgba(r, g, b, a)`` 色值转为 QColor。"""
    text = (spec or '').strip()
    if text.startswith('rgba(') and text.endswith(')'):
        parts = [p.strip() for p in text[5:-1].split(',')]
        if len(parts) == 4:
            r, g, b = int(float(parts[0])), int(float(parts[1])), int(float(parts[2]))
            a = float(parts[3])
            alpha = int(round(a * 255)) if a <= 1.0 else int(round(a))
            return QColor(r, g, b, max(0, min(255, alpha)))
    return QColor(text)


def studio_palette() -> dict[str, str]:
    """返回与原版应用一致的 Windows 11 Fluent 中性色板及克制审校语义配色。"""
    tc = themeColor()
    accent = tc.name()
    if isDarkTheme():
        accent_text = tc.lighter(138).name()
        return {
            'accent': accent,
            'accent_text': accent_text,
            'accent_soft_bg': _rgba(tc, 0.18),
            'accent_soft_hover': _rgba(tc, 0.26),
            'accent_soft_border': _rgba(tc, 0.34),
            'accent_wash': _rgba(tc, 0.10),
            'text': '#F4F4F5',
            'text_secondary': '#C9CDD4',
            'muted': '#8E94A0',
            'border': 'rgba(255, 255, 255, 0.075)',
            'border_strong': 'rgba(255, 255, 255, 0.125)',
            'divider': 'rgba(255, 255, 255, 0.075)',
            'splitter': 'rgba(255, 255, 255, 0.075)',
            'chrome_bg': '#202020',
            'rail_bg': '#232326',
            'canvas_bg': '#28282B',
            'surface_bg': '#2B2B2E',
            'card_bg': '#2F2F33',
            'subtle_bg': '#262629',
            'inset_bg': '#232326',
            'hover_bg': 'rgba(255, 255, 255, 0.055)',
            'track_bg': '#313136',
            'pill_active_bg': '#3E3E44',
            'pill_active_border': 'rgba(255, 255, 255, 0.11)',
            'pending_del_bg': '#442026',
            'pending_del_fg': '#F6A0AA',
            'pending_add_bg': '#423112',
            'pending_add_fg': '#FCD36A',
            'pending_strip': '#E0A12B',
            'accepted_bg': '#1B3624',
            'accepted_fg': '#7CE09D',
            'accepted_border': 'rgba(124, 224, 157, 0.22)',
            'accepted_hover': '#22452E',
            'accepted_strip': '#3BB56B',
            'rejected_bg': 'rgba(255, 255, 255, 0.068)',
            'rejected_fg': '#9CA2AE',
            'rejected_strip': '#585858',
            'error_bg': '#411D22',
            'error_fg': '#FCA5A5',
            'warn_bg': '#3A2E14',
            'warn_fg': '#FDE68A',
            'warn_border': 'rgba(253, 230, 138, 0.20)',
            'info_bg': '#1C2E42',
            'info_fg': '#8EC5FF',
            'info_border': 'rgba(142, 197, 255, 0.20)',
            'selected_bg': 'rgba(255, 255, 255, 0.075)',
        }
    return {
        'accent': accent,
        'accent_text': tc.darker(108).name(),
        'accent_soft_bg': _rgba(tc, 0.088),
        'accent_soft_hover': _rgba(tc, 0.145),
        'accent_soft_border': _rgba(tc, 0.22),
        'accent_wash': _rgba(tc, 0.048),
        'text': '#18181B',
        'text_secondary': '#4B5563',
        'muted': '#6E7480',
        'border': 'rgba(0, 0, 0, 0.068)',
        'border_strong': 'rgba(0, 0, 0, 0.115)',
        'divider': 'rgba(0, 0, 0, 0.068)',
        'splitter': 'rgba(0, 0, 0, 0.068)',
        'chrome_bg': '#F3F3F3',
        'rail_bg': '#F6F7F9',
        'canvas_bg': '#FCFCFD',
        'surface_bg': '#FFFFFF',
        'card_bg': '#FFFFFF',
        'subtle_bg': '#F5F6F8',
        'inset_bg': '#F6F7F9',
        'hover_bg': 'rgba(0, 0, 0, 0.042)',
        'track_bg': '#ECEEF2',
        'pill_active_bg': '#FFFFFF',
        'pill_active_border': 'rgba(0, 0, 0, 0.085)',
        'pending_del_bg': '#FDECEF',
        'pending_del_fg': '#B4232C',
        'pending_add_bg': '#FFF4D2',
        'pending_add_fg': '#855000',
        'pending_strip': '#DC961C',
        'accepted_bg': '#E8F6EC',
        'accepted_fg': '#156934',
        'accepted_border': 'rgba(21, 105, 52, 0.18)',
        'accepted_hover': '#D9EFE0',
        'accepted_strip': '#2A984B',
        'rejected_bg': 'rgba(0, 0, 0, 0.052)',
        'rejected_fg': '#686F7A',
        'rejected_strip': '#C5C5C5',
        'error_bg': '#FDECEF',
        'error_fg': '#B4232C',
        'warn_bg': '#FEF6DC',
        'warn_fg': '#7D4E00',
        'warn_border': 'rgba(180, 120, 0, 0.18)',
        'info_bg': '#EDF4FC',
        'info_fg': '#17548C',
        'info_border': 'rgba(23, 84, 140, 0.16)',
        'selected_bg': 'rgba(0, 0, 0, 0.055)',
    }


def clear_focus_if_inside(widget: QWidget | None) -> None:
    """若当前焦点落在目标控件或其后代内，先清除焦点以防隐藏时触发滚动区级联滚到底部。"""
    if widget is None or not isValid(widget):
        return
    focus = QApplication.focusWidget()
    if focus is not None and (focus is widget or widget.isAncestorOf(focus)):
        focus.clearFocus()


def hide_without_focus_jump(widget: QWidget | None) -> None:
    """隐藏控件前先释放内部焦点，避免外层 ScrollArea 因焦点转移而跳动。"""
    if widget is None or not isValid(widget):
        return
    clear_focus_if_inside(widget)
    widget.hide()


def clear_layout(layout) -> None:
    """立即隐藏、脱离父控件并释放布局中的所有子项（含弹簧），杜绝重建残影与焦点级联滚动。"""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            clear_focus_if_inside(widget)
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


def _activate_tree_layouts(layout) -> None:
    """自底向上显示隐式新增子控件并激活子布局，确保滚动容器即时拿到真实尺寸。"""
    for i in range(layout.count()):
        item = layout.itemAt(i)
        if item is None:
            continue
        widget = item.widget()
        if widget is not None:
            if not widget.testAttribute(Qt.WidgetAttribute.WA_WState_ExplicitShowHide):
                widget.show()
            child_layout = widget.layout()
            if child_layout is not None and not widget.isHidden():
                _activate_tree_layouts(child_layout)
                child_layout.invalidate()
                child_layout.activate()
        elif item.layout() is not None:
            _activate_tree_layouts(item.layout())
            item.layout().invalidate()
            item.layout().activate()


def _stop_smooth_scroll(scroll: QScrollArea) -> None:
    """停止进行中的平滑滚轮惯性或滚动条动画，避免与显式重置/定位冲突。"""
    delegate = getattr(scroll, 'scrollDelegate', None) or getattr(scroll, 'scrollDelagate', None)
    if delegate is None:
        return
    for attr in ('verticalSmoothScroll', 'horizonSmoothScroll'):
        smooth = getattr(delegate, attr, None)
        if smooth is None:
            continue
        for eng_attr in ('fixedStepScrollEngine', 'adaptiveScrollEngine'):
            engine = getattr(smooth, eng_attr, None)
            if engine is None:
                continue
            timer = getattr(engine, 'smoothMoveTimer', None)
            if timer is not None:
                timer.stop()
            queue = getattr(engine, 'stepsLeftQueue', None)
            if queue is not None:
                queue.clear()
    for bar_attr in ('vScrollBar', 'hScrollBar'):
        bar = getattr(delegate, bar_attr, None)
        ani = getattr(bar, 'ani', None) if bar is not None else None
        if ani is not None:
            ani.stop()


def _ensure_scroll_watcher(scroll: QScrollArea) -> None:
    """监听外部滚动事件，确保用户手动滚动或显式定位不会被延迟恢复覆盖。"""
    if getattr(scroll, '_studio_scroll_watched', False):
        return
    scroll._studio_scroll_watched = True
    scroll._studio_applying_scroll = False
    scroll._studio_scroll_gen = 0

    def _on_external_scroll(_value: int) -> None:
        if not getattr(scroll, '_studio_applying_scroll', False):
            scroll._studio_scroll_gen = getattr(scroll, '_studio_scroll_gen', 0) + 1

    scroll.verticalScrollBar().valueChanged.connect(_on_external_scroll)
    scroll.horizontalScrollBar().valueChanged.connect(_on_external_scroll)


def _bump_scroll_gen(scroll: QScrollArea) -> int:
    _ensure_scroll_watcher(scroll)
    gen = getattr(scroll, '_studio_scroll_gen', 0) + 1
    scroll._studio_scroll_gen = gen
    return gen


def settle_scroll_area(scroll: QScrollArea) -> None:
    """同步完成滚动容器显隐、布局计算与滚动条范围刷新，避免容器高度塌陷或过期坐标。"""
    container = scroll.widget()
    if container is None or not isValid(container):
        return
    lay = container.layout()
    if lay is not None:
        _activate_tree_layouts(lay)
        lay.invalidate()
        lay.activate()
    container.updateGeometry()
    QCoreApplication.sendEvent(scroll, QEvent(QEvent.Type.LayoutRequest))
    if lay is not None:
        lay.activate()


def _apply_scroll_values(scroll: QScrollArea, v: int, h: int) -> None:
    vsb = scroll.verticalScrollBar()
    hsb = scroll.horizontalScrollBar()
    tv = max(vsb.minimum(), min(vsb.maximum(), v))
    th = max(hsb.minimum(), min(hsb.maximum(), h))
    vsb.setValue(tv)
    hsb.setValue(th)
    delegate = getattr(scroll, 'scrollDelegate', None) or getattr(scroll, 'scrollDelagate', None)
    if delegate is not None:
        for bar_attr, target in (('vScrollBar', tv), ('hScrollBar', th)):
            bar = getattr(delegate, bar_attr, None)
            if bar is None:
                continue
            ani = getattr(bar, 'ani', None)
            if ani is not None:
                ani.stop()
            reset = getattr(bar, 'resetValue', None)
            if callable(reset):
                reset(target)


@contextmanager
def preserve_scroll(scroll: QScrollArea, *, reset_to_top: bool = False):
    """在重建 ScrollArea 子内容期间保持滚动位置（或显式归顶），避免跳动与高度塌陷。"""
    vsb = scroll.verticalScrollBar()
    hsb = scroll.horizontalScrollBar()
    saved_v = 0 if reset_to_top else vsb.value()
    saved_h = 0 if reset_to_top else hsb.value()
    gen = _bump_scroll_gen(scroll)
    _stop_smooth_scroll(scroll)

    viewport = scroll.viewport()
    was_updates = viewport.updatesEnabled()
    prev_applying = getattr(scroll, '_studio_applying_scroll', False)
    scroll._studio_applying_scroll = True
    viewport.setUpdatesEnabled(False)
    try:
        yield
    finally:
        try:
            settle_scroll_area(scroll)
            _apply_scroll_values(scroll, saved_v, saved_h)
        finally:
            scroll._studio_applying_scroll = prev_applying
            viewport.setUpdatesEnabled(was_updates)

        def _deferred_restore():
            if not isValid(scroll) or getattr(scroll, '_studio_scroll_gen', None) != gen:
                return
            inner_prev = getattr(scroll, '_studio_applying_scroll', False)
            scroll._studio_applying_scroll = True
            try:
                settle_scroll_area(scroll)
                _apply_scroll_values(scroll, saved_v, saved_h)
            finally:
                scroll._studio_applying_scroll = inner_prev

        QTimer.singleShot(0, scroll, _deferred_restore)


def scroll_widget_into_view(
    scroll: QScrollArea,
    target: QWidget | None,
    *,
    x_margin: int = 20,
    y_margin: int = 36,
) -> None:
    """在布局稳定后将目标子控件滚入可见区，避免重建瞬间按 (0, 0) 错位滚动。"""
    if target is None or not isValid(target) or not isValid(scroll):
        return
    gen = _bump_scroll_gen(scroll)
    _stop_smooth_scroll(scroll)
    prev_applying = getattr(scroll, '_studio_applying_scroll', False)
    scroll._studio_applying_scroll = True
    try:
        settle_scroll_area(scroll)
        if target.isVisible():
            scroll.ensureWidgetVisible(target, x_margin, y_margin)
    finally:
        scroll._studio_applying_scroll = prev_applying

    def _deferred_ensure():
        if not isValid(scroll) or not isValid(target):
            return
        if getattr(scroll, '_studio_scroll_gen', None) != gen:
            return
        inner_prev = getattr(scroll, '_studio_applying_scroll', False)
        scroll._studio_applying_scroll = True
        try:
            settle_scroll_area(scroll)
            if target.isVisible():
                scroll.ensureWidgetVisible(target, x_margin, y_margin)
        finally:
            scroll._studio_applying_scroll = inner_prev

    QTimer.singleShot(0, scroll, _deferred_ensure)


def bind_theme_refresh(widget: QWidget, callback, *, key: str | None = None):
    """安全订阅主题明暗与强调色切换：使用弱引用并在控件销毁后自动解绑，避免悬空回调。"""
    if key is not None:
        slots = getattr(widget, '_studio_theme_disconnects', None)
        if slots is None:
            slots = {}
            widget._studio_theme_disconnects = slots
        prev_disconnect = slots.pop(key, None)
        if callable(prev_disconnect):
            prev_disconnect()

    ref = weakref.ref(widget)
    color_sig = getattr(qconfig, 'themeColorChanged', None)
    disconnected = False

    def _disconnect_theme_signals():
        nonlocal disconnected
        if disconnected:
            return False
        disconnected = True
        for sig in (qconfig.themeChanged, color_sig):
            if sig is not None:
                try:
                    sig.disconnect(_on_theme)
                except (RuntimeError, TypeError):
                    pass
        return True

    def _on_destroyed(*_):
        _disconnect_theme_signals()

    def _disconnect(*_):
        if not _disconnect_theme_signals():
            return
        obj = ref()
        if obj is not None and isValid(obj):
            try:
                obj.destroyed.disconnect(_on_destroyed)
            except (RuntimeError, TypeError):
                pass
            if key is not None:
                obj_slots = getattr(obj, '_studio_theme_disconnects', None)
                if isinstance(obj_slots, dict) and obj_slots.get(key) is _disconnect:
                    obj_slots.pop(key, None)

    def _on_theme(*_):
        obj = ref()
        if obj is None or not isValid(obj):
            _disconnect()
            return
        callback(obj)

    qconfig.themeChanged.connect(_on_theme)
    if color_sig is not None:
        color_sig.connect(_on_theme)
    widget.destroyed.connect(_on_destroyed)
    if key is not None:
        widget._studio_theme_disconnects[key] = _disconnect
    return _disconnect


def make_divider(parent=None, *, vertical: bool = False) -> QFrame:
    """创建跟随明暗主题的 1px 细分隔线。"""
    line = QFrame(parent)
    if vertical:
        line.setFixedWidth(1)
    else:
        line.setFixedHeight(1)
    line.setFrameShape(QFrame.Shape.NoFrame)

    def _apply(target: QFrame):
        p = studio_palette()
        target.setStyleSheet(f'background: {p["divider"]};')

    _apply(line)
    bind_theme_refresh(line, _apply)
    return line


def fit_combo_width(
    combo,
    *,
    min_width: int = 0,
    max_width: int | None = None,
    fixed: bool = True,
) -> int:
    """按全部选项中最宽文本与下拉箭头占位计算 ComboBox 宽度，避免文字截断。"""
    fm = combo.fontMetrics()
    texts = [combo.itemText(i) for i in range(combo.count())]
    if combo.text():
        texts.append(combo.text())
    max_text_w = max((fm.horizontalAdvance(t) for t in texts), default=0)
    # QFluentWidgets ComboBox 左右内边距与右侧下拉箭头占位约 42px，再预留 16px 呼吸余量
    needed = max(min_width, max_text_w + 58, combo.sizeHint().width() + 10)
    if max_width is not None:
        needed = min(needed, max_width)
    if fixed:
        combo.setFixedWidth(needed)
    else:
        combo.setMinimumWidth(needed)
    return needed


def style_accept_button(button: QPushButton) -> None:
    """将“采用/替换”按钮设为与原版 Fluent 按钮圆角一致的克制淡绿语义风格。"""
    def _apply(btn: QPushButton):
        p = studio_palette()
        btn.setStyleSheet(
            f'QPushButton {{'
            f' background: {p["accepted_bg"]}; color: {p["accepted_fg"]};'
            f' border: 1px solid {p["accepted_border"]}; border-radius: 5px;'
            f' padding: 0 10px; font-size: 12px; font-weight: 600;'
            f'}}'
            f'QPushButton:hover {{ background: {p["accepted_hover"]}; }}'
            f'QPushButton:pressed {{ background: {p["accepted_bg"]}; }}'
            f'QPushButton:disabled {{ opacity: 0.45; }}'
        )

    button.setCursor(Qt.CursorShape.PointingHandCursor)
    _apply(button)
    bind_theme_refresh(button, _apply, key='button_style')


def style_accent_soft_button(button: QPushButton) -> None:
    """跟随当前主题强调色的柔和次主按钮（圆角与原版 Fluent 按钮保持 5px 统一）。"""
    def _apply(btn: QPushButton):
        p = studio_palette()
        btn.setStyleSheet(
            f'QPushButton {{'
            f' background: {p["accent_soft_bg"]}; color: {p["accent_text"]};'
            f' border: 1px solid {p["accent_soft_border"]}; border-radius: 5px;'
            f' padding: 0 11px; font-size: 12px; font-weight: 600;'
            f'}}'
            f'QPushButton:hover {{ background: {p["accent_soft_hover"]}; }}'
            f'QPushButton:pressed {{ background: {p["accent_soft_bg"]}; }}'
            f'QPushButton:disabled {{ opacity: 0.45; }}'
        )

    button.setCursor(Qt.CursorShape.PointingHandCursor)
    _apply(button)
    bind_theme_refresh(button, _apply, key='button_style')


def style_ghost_button(button: QPushButton, *, muted: bool = False, compact: bool = False) -> None:
    """轻量无边框文字按钮：安静整洁、悬停显露柔底。"""
    def _apply(btn: QPushButton):
        p = studio_palette()
        fg = p['muted'] if muted else p['text_secondary']
        pad = '0 6px' if compact else '0 8px'
        fs = '11.5px' if compact else '12px'
        btn.setStyleSheet(
            f'QPushButton {{'
            f' background: transparent; color: {fg}; border: none; border-radius: 5px;'
            f' padding: {pad}; font-size: {fs};'
            f'}}'
            f'QPushButton:hover {{ background: {p["hover_bg"]}; color: {p["text"]}; }}'
            f'QPushButton:pressed {{ background: {p["selected_bg"]}; }}'
            f'QPushButton:disabled {{ color: {p["muted"]}; opacity: 0.45; }}'
        )

    button.setCursor(Qt.CursorShape.PointingHandCursor)
    _apply(button)
    bind_theme_refresh(button, _apply, key='button_style')


class _PaddedIconEngine(QIconEngine):
    """在图标右侧附加透明间距，修正 QPushButton 样式表下图标与文字紧贴的问题。"""

    def __init__(self, base: QIcon, *, icon_px: int = 12, gap_px: int = 5):
        super().__init__()
        self._base = base
        self._icon_px = icon_px
        self._gap_px = gap_px

    def clone(self):
        return _PaddedIconEngine(self._base, icon_px=self._icon_px, gap_px=self._gap_px)

    def paint(self, painter: QPainter, rect: QRect, mode: QIcon.Mode, state: QIcon.State):
        size = min(rect.height(), max(1, rect.width() - self._gap_px))
        y = rect.top() + (rect.height() - size) // 2
        self._base.paint(painter, QRect(rect.left(), y, size, size), Qt.AlignmentFlag.AlignCenter, mode, state)

    def pixmap(self, size: QSize, mode: QIcon.Mode, state: QIcon.State) -> QPixmap:
        return self.scaledPixmap(size, mode, state, 1.0)

    def scaledPixmap(self, size: QSize, mode: QIcon.Mode, state: QIcon.State, scale: float) -> QPixmap:
        px_w = max(1, round(size.width() * scale))
        px_h = max(1, round(size.height() * scale))
        pm = QPixmap(px_w, px_h)
        pm.setDevicePixelRatio(scale)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.paint(painter, QRect(0, 0, size.width(), size.height()), mode, state)
        painter.end()
        return pm


def style_micro_action_button(
    button: QPushButton,
    *,
    muted: bool = True,
    icon=None,
    compact: bool = False,
    icon_px: int = 12,
) -> None:
    """卡片顶栏与分区栏使用的低噪声紧凑动作按钮（主题自适应图标 + 舒适间距 + 轻量悬停底）。"""
    has_text = bool(button.text())
    gap_px = 5 if has_text else 0
    button.setIconSize(QSize(icon_px + gap_px, icon_px))
    button.setCursor(Qt.CursorShape.PointingHandCursor)

    def _apply(btn: QPushButton):
        p = studio_palette()
        fg = p['muted'] if muted else p['text_secondary']
        pad = ('0 6px' if compact else '0 8px') if btn.text() else '0px'
        if icon is not None:
            raw_icon = icon.icon(color=QColor(fg))
            if btn.text():
                btn.setIcon(QIcon(_PaddedIconEngine(raw_icon, icon_px=icon_px, gap_px=gap_px)))
            else:
                btn.setIcon(raw_icon)
        btn.setStyleSheet(
            f'QPushButton {{'
            f' background: transparent; color: {fg}; border: none; border-radius: 6px;'
            f' padding: {pad}; font-size: 12px;'
            f'}}'
            f'QPushButton:hover {{ background: {p["hover_bg"]}; color: {p["text"]}; }}'
            f'QPushButton:pressed {{ background: {p["selected_bg"]}; }}'
            f'QPushButton:disabled {{ color: {p["muted"]}; opacity: 0.45; }}'
        )

    _apply(button)
    bind_theme_refresh(button, _apply, key='button_style')


def style_studio_text_edit(
    editor,
    *,
    readonly: bool | None = None,
    monospace: bool = False,
    font_px: float = 13.5,
    borderless: bool = False,
    doc_margin: int = 10,
):
    """统一精修 PlainTextEdit：隐藏生硬的底部粗线，提供柔和圆角与舒适排版间距。"""
    configure_reading_scroll(editor)
    layer = getattr(editor, 'layer', None)
    if layer is not None:
        layer.hide()
    editor.document().setDocumentMargin(doc_margin)

    def _apply(ed):
        p = studio_palette()
        is_ro = ed.isReadOnly() if readonly is None else readonly
        if borderless:
            bg = 'transparent'
            bd = 'none'
            hover_bd = 'none'
            focus_bd = 'none'
            radius = '0px'
            pad = '2px 4px'
        elif is_ro:
            bg = p['inset_bg']
            bd = f'1px solid {p["border"]}'
            hover_bd = bd
            focus_bd = bd
            radius = '8px'
            pad = '2px 4px'
        else:
            bg = p['surface_bg']
            bd = f'1px solid {p["border_strong"]}'
            hover_bd = bd
            focus_bd = f'1px solid {p["accent"]}'
            radius = '8px'
            pad = '2px 4px'
        fg = p['muted'] if (monospace and is_ro) else (p['text_secondary'] if is_ro else p['text'])
        family = ' font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei";' if monospace else ''
        css = (
            f'PlainTextEdit, QPlainTextEdit {{'
            f' background: {bg}; border: {bd}; border-radius: {radius};'
            f' padding: {pad}; color: {fg}; font-size: {font_px}px;{family}'
            f'}}'
            f'PlainTextEdit:hover, QPlainTextEdit:hover {{ background: {bg}; border: {hover_bd}; }}'
            f'PlainTextEdit:focus, QPlainTextEdit:focus {{ background: {bg}; border: {focus_bd}; }}'
        )
        setCustomStyleSheet(ed, css, css)

    _apply(editor)
    bind_theme_refresh(editor, _apply)
    return lambda: _apply(editor)


def style_outline_button(button: QPushButton) -> None:
    """与原版 Fluent PushButton 一致的细边框中性按钮（用于撤回/恢复/仅改此处）。"""
    def _apply(btn: QPushButton):
        p = studio_palette()
        dark = isDarkTheme()
        bg = '#333333' if dark else '#FFFFFF'
        bottom_bd = 'rgba(255, 255, 255, 0.08)' if dark else 'rgba(0, 0, 0, 0.16)'
        btn.setStyleSheet(
            f'QPushButton {{'
            f' background: {bg}; color: {p["text_secondary"]};'
            f' border: 1px solid {p["border_strong"]}; border-bottom-color: {bottom_bd};'
            f' border-radius: 5px; padding: 0 9px; font-size: 12px;'
            f'}}'
            f'QPushButton:hover {{ background: {p["hover_bg"]}; color: {p["text"]}; }}'
            f'QPushButton:pressed {{ background: {p["selected_bg"]}; }}'
            f'QPushButton:disabled {{ opacity: 0.45; }}'
        )

    button.setCursor(Qt.CursorShape.PointingHandCursor)
    _apply(button)
    bind_theme_refresh(button, _apply, key='button_style')


class InlineChipButton(QPushButton):
    """行内紧凑芯片按钮（用于页码跳转等），与同行文字及 StatusPill 共享视觉中线。"""

    _is_optical_inline_item = True
    _V_MARGIN = 2
    _H_PADDING = 6.5

    def __init__(self, text: str = '', parent=None, *, anchor: QWidget | None = None):
        super().__init__(text, parent)
        self._anchor = anchor
        self._hovered = False
        self._pressed = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._configure_font()
        bind_theme_refresh(self, lambda obj: obj.update())

    def _configure_font(self) -> None:
        font = QFont(self.font())
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.Normal)
        font.setHintingPreference(theme.FONT_HINTING)
        font.setFeature(theme.TABULAR_NUMBERS_TAG, 1)
        self.setFont(font)

    def _chip_height(self) -> float:
        fm = QFontMetricsF(self.font())
        return max(18.0, float(ceil(fm.capHeight() + 10.0)))

    def sizeHint(self) -> QSize:
        fm = QFontMetricsF(self.font())
        text = self.text()
        w = int(ceil(fm.horizontalAdvance(text) + self._H_PADDING * 2)) if text else 0
        h = int(self._chip_height()) + self._V_MARGIN * 2
        return QSize(max(22, w), h)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def setText(self, text: str) -> None:
        super().setText(text)
        self.updateGeometry()
        self.update()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.ApplicationFontChange):
            self.updateGeometry()
            self.update()

    def event(self, event):
        if event.type() == QEvent.Type.HoverEnter:
            self._hovered = True
            self.update()
        elif event.type() == QEvent.Type.HoverLeave:
            self._hovered = False
            self.update()
        return super().event(event)

    def mousePressEvent(self, event):
        self._pressed = True
        self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        p = studio_palette()
        if not self.isEnabled():
            painter.setOpacity(0.45)

        full_h = float(self.height())
        chip_h = min(full_h, self._chip_height())
        target_y = theme.row_optical_center_y(self, anchor=self._anchor)
        center_y = target_y if target_y is not None else full_h / 2.0
        top = max(0.0, min(full_h - chip_h, center_y - chip_h / 2.0))
        rect = QRectF(0.5, top + 0.5, max(1.0, float(self.width()) - 1.0), max(1.0, chip_h - 1.0))

        if self._pressed:
            bg = _parse_css_color(p['selected_bg'])
            bd = _parse_css_color(p['border_strong'])
            fg = _parse_css_color(p['text'])
        elif self._hovered:
            bg = _parse_css_color(p['hover_bg'])
            bd = _parse_css_color(p['border_strong'])
            fg = _parse_css_color(p['text'])
        else:
            bg = _parse_css_color(p['inset_bg'])
            bd = _parse_css_color(p['border'])
            fg = _parse_css_color(p['text_secondary'])

        painter.setPen(QPen(bd, 1.0))
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, 4.0, 4.0)

        painter.setFont(self.font())
        painter.setPen(fg)
        theme.draw_centered_text(painter, QRectF(0.0, top, float(self.width()), chip_h), self.text())


def paint_compact_checkbox(
    painter: QPainter,
    rect: QRectF,
    *,
    checked: bool,
    enabled: bool = True,
    hovered: bool = False,
) -> None:
    """在指定 16×16 区域内绘制统一风格的圆角勾选框，供控件与列表 Delegate 共用。"""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    dark = isDarkTheme()

    if not enabled:
        painter.setPen(QPen(QColor(255, 255, 255, 26) if dark else QColor(0, 0, 0, 26), 1.1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 4.0, 4.0)
        painter.restore()
        return

    if checked:
        fill = QColor(themeColor())
        if hovered:
            fill = fill.lighter(108) if dark else fill.darker(106)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, 4.0, 4.0)

        pen = QPen(QColor('#FFFFFF'), 1.7)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        cx, cy = rect.left(), rect.top()
        w, h = rect.width(), rect.height()
        painter.drawPolyline([
            QPointF(cx + w * 0.22, cy + h * 0.52),
            QPointF(cx + w * 0.42, cy + h * 0.72),
            QPointF(cx + w * 0.78, cy + h * 0.30),
        ])
    else:
        border = (
            QColor(255, 255, 255, 95 if hovered else 62)
            if dark
            else QColor(0, 0, 0, 105 if hovered else 66)
        )
        painter.setPen(QPen(border, 1.15))
        if hovered:
            painter.setBrush(QColor(255, 255, 255, 10) if dark else QColor(0, 0, 0, 6))
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 4.0, 4.0)
    painter.restore()


class CompactCheckBox(QCheckBox):
    """克制的 16×16 圆角勾选框，与原生 Fluent 控件协调一致并自动对齐同行文字中线。"""

    _is_optical_inline_item = True

    def __init__(self, parent=None, *, anchor: QWidget | None = None):
        super().__init__(parent)
        self._anchor = anchor
        self.setFixedSize(20, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._hovered = False
        bind_theme_refresh(self, lambda obj: obj.update())

    def set_anchor(self, widget: QWidget | None) -> None:
        self._anchor = widget
        self.update()

    def event(self, event):
        if event.type() == QEvent.Type.HoverEnter:
            self._hovered = True
            self.update()
        elif event.type() == QEvent.Type.HoverLeave:
            self._hovered = False
            self.update()
        return super().event(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        box = 16.0
        full_h = float(self.height())
        target_y = theme.row_optical_center_y(self, anchor=self._anchor)
        center_y = target_y if target_y is not None else full_h / 2.0
        top = max(0.5, min(full_h - box - 0.5, center_y - box / 2.0))
        paint_compact_checkbox(
            painter,
            QRectF(2.0, top, box, box),
            checked=self.isChecked(),
            enabled=self.isEnabled(),
            hovered=self._hovered,
        )


class WorkspaceShell(QFrame):
    """一体化圆角工作区外壳：单一克制 1px 外描边，取代多栏间割裂的厚重框线。"""

    def __init__(self, parent=None, *, radius: int = 10, fill_surface: str = 'surface'):
        super().__init__(parent)
        self._radius = radius
        self._fill_surface = fill_surface
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        bind_theme_refresh(self, lambda obj: obj.update())

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        p = studio_palette()
        dark = isDarkTheme()

        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, self._radius, self._radius)

        bg_key = {
            'rail': 'rail_bg',
            'canvas': 'canvas_bg',
            'surface': 'surface_bg',
        }.get(self._fill_surface, 'surface_bg')
        painter.fillPath(path, QColor(p[bg_key]))

        pen_color = QColor(255, 255, 255, 24) if dark else QColor(0, 0, 0, 22)
        painter.setPen(QPen(pen_color, 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)


class StudioCard(QFrame):
    """与原版 Fluent CardWidget 视觉一致的轻量卡片容器（柔和细描边与温润质感）。"""

    def __init__(
        self,
        parent=None,
        *,
        radius: int = 8,
        strip_tone: str = '',
        selected: bool = False,
        elevated: bool = True,
        interactive: bool = False,
        surface: str = 'card',
    ):
        super().__init__(parent)
        self._radius = radius
        self._strip_tone = strip_tone
        self._selected = selected
        self._elevated = elevated
        self._interactive = interactive
        self._surface = surface
        self._hovered = False
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        if interactive:
            self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        bind_theme_refresh(self, lambda obj: obj.update())

    def set_card_state(
        self,
        *,
        strip_tone: str | None = None,
        selected: bool | None = None,
        surface: str | None = None,
    ) -> None:
        if strip_tone is not None:
            self._strip_tone = strip_tone
        if selected is not None:
            self._selected = selected
        if surface is not None:
            self._surface = surface
        self.update()

    def event(self, event):
        if self._interactive:
            if event.type() == QEvent.Type.HoverEnter:
                self._hovered = True
                self.update()
            elif event.type() == QEvent.Type.HoverLeave:
                self._hovered = False
                self.update()
        return super().event(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        p = studio_palette()
        dark = isDarkTheme()

        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        card_path = QPainterPath()
        card_path.addRoundedRect(rect, self._radius, self._radius)

        if self._surface == 'subtle':
            bg_color = QColor(p['subtle_bg'])
        else:
            bg_color = QColor(p['card_bg'])
        painter.fillPath(card_path, bg_color)

        if self._surface == 'accent_wash':
            wash = QColor(themeColor())
            wash.setAlpha(18 if dark else 9)
            painter.fillPath(card_path, wash)
        elif self._selected:
            wash = QColor(themeColor())
            wash.setAlpha(13 if dark else 5)
            painter.fillPath(card_path, wash)

        if self._selected:
            pen_color = QColor(themeColor())
            pen_color.setAlpha(125 if dark else 100)
            pen = QPen(pen_color, 1.0)
        elif self._surface == 'accent_wash':
            pen_color = QColor(themeColor())
            pen_color.setAlpha(80 if dark else 55)
            pen = QPen(pen_color, 1.0)
        elif self._hovered:
            pen_color = QColor(255, 255, 255, 38) if dark else QColor(0, 0, 0, 34)
            pen = QPen(pen_color, 1.0)
        else:
            pen_color = QColor(255, 255, 255, 18) if dark else QColor(0, 0, 0, 17)
            pen = QPen(pen_color, 1.0)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(card_path)

        if not dark and self._elevated and not self._selected and self._surface != 'subtle':
            painter.setPen(QPen(QColor(0, 0, 0, 11), 1.0))
            painter.drawLine(
                QPointF(rect.left() + self._radius, rect.bottom()),
                QPointF(rect.right() - self._radius, rect.bottom()),
            )


class GroupedListCard(StudioCard):
    """分组列表卡片容器：以单一圆角外框包裹多行条目，消除逐行叠框的杂乱感。"""

    def __init__(self, parent=None, *, radius: int = 8, elevated: bool = True):
        super().__init__(parent, radius=radius, elevated=elevated)
        self.rows_layout = QVBoxLayout(self)
        self.rows_layout.setContentsMargins(1, 1, 1, 1)
        self.rows_layout.setSpacing(0)


class GroupedRow(QWidget):
    """GroupedListCard 内的规整单行条目：支持柔和悬停、内缩顶部分隔线与首尾圆角贴合。"""

    def __init__(
        self,
        parent=None,
        *,
        show_top_divider: bool = False,
        divider_inset: int = 12,
        is_first: bool = False,
        is_last: bool = False,
        dimmed: bool = False,
        interactive: bool = True,
    ):
        super().__init__(parent)
        self._show_top_divider = show_top_divider
        self._divider_inset = divider_inset
        self._is_first = is_first
        self._is_last = is_last
        self._dimmed = dimmed
        self._interactive = interactive
        self._hovered = False
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        if interactive:
            self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        bind_theme_refresh(self, lambda obj: obj.update())

    def event(self, event):
        if self._interactive:
            if event.type() == QEvent.Type.HoverEnter:
                self._hovered = True
                self.update()
            elif event.type() == QEvent.Type.HoverLeave:
                self._hovered = False
                self.update()
        return super().event(event)

    def _row_fill_path(self) -> QPainterPath:
        rect = QRectF(self.rect())
        r_top = 7.0 if self._is_first else 0.0
        r_bot = 7.0 if self._is_last else 0.0
        path = QPainterPath()
        if r_top == 0.0 and r_bot == 0.0:
            path.addRect(rect)
            return path
        if r_top == r_bot:
            path.addRoundedRect(rect, r_top, r_top)
            return path
        x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
        path.moveTo(x + r_top, y)
        path.lineTo(x + w - r_top, y)
        if r_top > 0:
            path.arcTo(x + w - 2 * r_top, y, 2 * r_top, 2 * r_top, 90, -90)
        path.lineTo(x + w, y + h - r_bot)
        if r_bot > 0:
            path.arcTo(x + w - 2 * r_bot, y + h - 2 * r_bot, 2 * r_bot, 2 * r_bot, 0, -90)
        path.lineTo(x + r_bot, y + h)
        if r_bot > 0:
            path.arcTo(x, y + h - 2 * r_bot, 2 * r_bot, 2 * r_bot, 270, -90)
        path.lineTo(x, y + r_top)
        if r_top > 0:
            path.arcTo(x, y, 2 * r_top, 2 * r_top, 180, -90)
        path.closeSubpath()
        return path

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = isDarkTheme()

        if self._dimmed and not self._hovered:
            dim = QColor(255, 255, 255, 4) if dark else QColor(0, 0, 0, 5)
            painter.fillPath(self._row_fill_path(), dim)
        elif self._hovered:
            hover = QColor(255, 255, 255, 9) if dark else QColor(0, 0, 0, 7)
            painter.fillPath(self._row_fill_path(), hover)

        if self._show_top_divider:
            hairline = QColor(255, 255, 255, 19) if dark else QColor(0, 0, 0, 16)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            inset = self._divider_inset
            painter.fillRect(inset, 0, max(0, self.width() - inset * 2), 1, hairline)


class _OpticalChoiceButton(QPushButton):
    """自绘光学居中切换按钮：统一处理字形墨迹垂直居中、等宽数字（tnum）与柔和悬停反馈。"""

    def __init__(
        self,
        text: str = '',
        parent=None,
        *,
        font_px: int = 12,
        pad_h: float = 10.0,
        hover_inset: tuple[float, float] = (0.5, 0.5),
        hover_radius: float = 5.0,
        show_hover_pill: bool = True,
    ):
        super().__init__(text, parent)
        self._active = False
        self._hovered = False
        self._font_px = font_px
        self._pad_h = pad_h
        self._hover_inset = hover_inset
        self._hover_radius = hover_radius
        self._show_hover_pill = show_hover_pill
        self.setFlat(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._sync_font()

    def _sync_font(self) -> None:
        font = QFont(self.font())
        font.setPixelSize(self._font_px)
        font.setWeight(QFont.Weight.DemiBold if self._active else QFont.Weight.Medium)
        font.setHintingPreference(theme.FONT_HINTING)
        font.setFeature(theme.TABULAR_NUMBERS_TAG, 1)
        self.setFont(font)

    def _measure_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(self._font_px)
        font.setWeight(QFont.Weight.DemiBold)
        font.setHintingPreference(theme.FONT_HINTING)
        font.setFeature(theme.TABULAR_NUMBERS_TAG, 1)
        return font

    def set_active(self, active: bool) -> None:
        if self._active == active:
            return
        self._active = active
        self._sync_font()
        self.update()

    def setText(self, text: str) -> None:
        super().setText(text)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        fm = QFontMetricsF(self._measure_font())
        w = int(ceil(fm.horizontalAdvance(self.text()) + self._pad_h * 2.0))
        h = self.maximumHeight() if self.minimumHeight() == self.maximumHeight() > 0 else max(24, self._font_px + 12)
        return QSize(max(24, w), h)

    def minimumSizeHint(self) -> QSize:
        hint = self.sizeHint()
        if self.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Expanding:
            return QSize(0, hint.height())
        return hint

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.ApplicationFontChange):
            self.updateGeometry()
            self.update()

    def event(self, event):
        if event.type() == QEvent.Type.HoverEnter:
            self._hovered = True
            self.update()
        elif event.type() == QEvent.Type.HoverLeave:
            self._hovered = False
            self.update()
        return super().event(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        p = studio_palette()
        if not self.isEnabled():
            painter.setOpacity(0.45)

        if self._show_hover_pill and self._hovered and not self._active and self.isEnabled():
            ix, iy = self._hover_inset
            hover_rect = QRectF(self.rect()).adjusted(ix, iy, -ix, -iy)
            if hover_rect.width() > 2.0 and hover_rect.height() > 2.0:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(_parse_css_color(p['hover_bg']))
                painter.drawRoundedRect(hover_rect, self._hover_radius, self._hover_radius)

        fg = p['text'] if (self._active or self._hovered) else p['muted']
        painter.setFont(self.font())
        painter.setPen(_parse_css_color(fg))
        theme.draw_centered_text(painter, QRectF(self.rect()), self.text())


class UnderlineTabBar(QWidget):
    """极简现代下划线标签栏：默认等宽居中占满，以 2.5px 主题色底线清晰标示当前项。"""

    current_changed = Signal(str)

    def __init__(
        self,
        parent=None,
        *,
        height: int = PANEL_HEADER_HEIGHT,
        font_px: int = 13,
        item_spacing: int = 2,
        expand: bool = True,
    ):
        super().__init__(parent)
        self._current_key = ''
        self._font_px = font_px
        self._expand = expand
        self._buttons: dict[str, _OpticalChoiceButton] = {}
        self._callbacks: dict[str, object] = {}
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(item_spacing)
        if not expand:
            self._layout.addStretch(1)

        bind_theme_refresh(self, lambda obj: obj._refresh_styles())

    def addItem(self, key: str, text: str, callback=None) -> QPushButton:
        btn = _OpticalChoiceButton(
            text,
            self,
            font_px=self._font_px,
            pad_h=10.0,
            hover_inset=(3.0, 8.0),
            hover_radius=6.0,
            show_hover_pill=True,
        )
        if self._expand:
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            btn.setMinimumWidth(0)
        else:
            btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding)
        btn.clicked.connect(lambda _=False, k=key: self._on_clicked(k))
        self._buttons[key] = btn
        if callback is not None:
            self._callbacks[key] = callback
        if self._expand:
            self._layout.addWidget(btn, 1)
        else:
            self._layout.insertWidget(self._layout.count() - 1, btn)
        self._refresh_styles()
        return btn

    def setItemText(self, key: str, text: str) -> None:
        btn = self._buttons.get(key)
        if btn is not None and btn.text() != text:
            btn.setText(text)
            self.update()

    def setCurrentItem(self, key: str) -> None:
        if key not in self._buttons:
            return
        self._current_key = key
        self._refresh_styles()
        self.update()

    def currentRouteKey(self) -> str:
        return self._current_key

    def _on_clicked(self, key: str) -> None:
        if key == self._current_key:
            return
        self._current_key = key
        self._refresh_styles()
        self.update()
        cb = self._callbacks.get(key)
        if callable(cb):
            cb()
        self.current_changed.emit(key)

    def _refresh_styles(self) -> None:
        for key, btn in self._buttons.items():
            btn.set_active(key == self._current_key)
            btn.update()
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        btn = self._buttons.get(self._current_key)
        if btn is None or not btn.isVisible():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(themeColor())
        g = btn.geometry()
        if self._expand:
            text_w = QFontMetricsF(btn.font()).horizontalAdvance(btn.text())
            bar_w = min(max(24.0, float(g.width()) - 18.0), max(36.0, text_w + 22.0))
            bar = QRectF(float(g.center().x()) - bar_w / 2.0, float(self.height()) - 2.5, bar_w, 2.5)
        else:
            inset = min(8.0, max(4.0, float(g.width()) / 7.0))
            bar = QRectF(float(g.left()) + inset, float(self.height()) - 2.5, max(16.0, float(g.width()) - inset * 2.0), 2.5)
        painter.drawRoundedRect(bar, 1.25, 1.25)


class SubtleChoiceGroup(QWidget):
    """统一紧凑分段切换控件：柔和半透明圆角底轨、光学居中文字与悬停柔光反馈。"""

    def __init__(
        self,
        parent=None,
        *,
        pill_track: bool = True,
        compact: bool = False,
        expand: bool = False,
        equal_width: bool = False,
    ):
        super().__init__(parent)
        self._current_key = ''
        self._pill_track = pill_track
        self._compact = compact
        self._expand = expand
        self._equal_width = equal_width
        self._buttons: dict[str, _OpticalChoiceButton] = {}
        self._callbacks: dict[str, object] = {}
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(3, 3, 3, 3)
        self._layout.setSpacing(2)
        self.setFixedHeight(30 if compact else 32)
        if expand:
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        else:
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        bind_theme_refresh(self, lambda obj: obj._refresh_styles())

    def addItem(self, key: str, text: str, callback=None) -> QPushButton:
        pad_h = 6.0 if (self._expand and self._compact) else (10.0 if self._compact else 12.0)
        btn = _OpticalChoiceButton(
            text,
            self,
            font_px=12,
            pad_h=pad_h,
            hover_inset=(0.5, 0.5),
            hover_radius=5.0,
            show_hover_pill=True,
        )
        btn.setFixedHeight(24 if self._compact else 26)
        btn.clicked.connect(lambda _=False, k=key: self._on_clicked(k))
        self._buttons[key] = btn
        if callback is not None:
            self._callbacks[key] = callback
        if self._expand:
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setMinimumWidth(0)
            self._layout.addWidget(btn, 1 if self._equal_width else 0)
        else:
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self._layout.addWidget(btn)
        self._sync_equal_widths()
        self._refresh_styles()
        return btn

    def _sync_equal_widths(self) -> None:
        if not self._equal_width or self._expand or not self._buttons:
            return
        max_w = max(btn.sizeHint().width() for btn in self._buttons.values())
        for btn in self._buttons.values():
            btn.setMinimumWidth(max_w)

    def setItemText(self, key: str, text: str) -> None:
        btn = self._buttons.get(key)
        if btn is not None and btn.text() != text:
            btn.setText(text)
            self._sync_equal_widths()
            self._layout.invalidate()
            self.update()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.ApplicationFontChange):
            self._sync_equal_widths()
            self._layout.invalidate()
            self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update()

    def setCurrentItem(self, key: str) -> None:
        if key not in self._buttons:
            return
        self._current_key = key
        self._refresh_styles()
        self.update()

    def _on_clicked(self, key: str) -> None:
        if key == self._current_key:
            return
        self._current_key = key
        self._refresh_styles()
        self.update()
        cb = self._callbacks.get(key)
        if callable(cb):
            cb()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        p = studio_palette()
        dark = isDarkTheme()
        painter.setPen(Qt.PenStyle.NoPen)
        track_fill = QColor(255, 255, 255, 16) if dark else QColor(0, 0, 0, 12)
        painter.setBrush(track_fill)
        painter.drawRoundedRect(QRectF(self.rect()), 7.0, 7.0)
        btn = self._buttons.get(self._current_key)
        if btn is not None and btn.isVisible():
            r = QRectF(btn.geometry()).adjusted(0.5, 0.5, -0.5, -0.5)
            painter.setPen(QColor(255, 255, 255, 24) if dark else QColor(0, 0, 0, 19))
            painter.setBrush(QColor(p['pill_active_bg']))
            painter.drawRoundedRect(r, 5.0, 5.0)
            if not dark:
                painter.setPen(QPen(QColor(0, 0, 0, 12), 1.0))
                painter.drawLine(QPointF(r.left() + 5.0, r.bottom()), QPointF(r.right() - 5.0, r.bottom()))

    def _refresh_styles(self) -> None:
        for key, btn in self._buttons.items():
            btn.set_active(key == self._current_key)
            btn.update()
        self.update()


class _ThemedSplitterHandle(QSplitterHandle):
    """宽 5px 便于拖拽，但左右两侧分别无缝融合相邻面板底色，中央仅呈一条克制 1px 细线。"""

    _SURFACE_KEYS = {
        'rail': 'rail_bg',
        'canvas': 'canvas_bg',
        'surface': 'surface_bg',
        'chrome': 'chrome_bg',
    }

    def __init__(
        self,
        orientation: Qt.Orientation,
        parent: ThemedSplitter,
        *,
        left_surface: str | None = None,
        right_surface: str | None = None,
        header_line_y: int | None = None,
    ):
        super().__init__(orientation, parent)
        self._hovered = False
        self._left_surface = left_surface
        self._right_surface = right_surface
        self._header_line_y = header_line_y
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMouseTracking(True)
        # 避免在 paintEvent 中调用 self.splitter()（PySide6/shiboken6 在父级无 Python 引用时可能误释放 C++ 分隔器）
        bind_theme_refresh(self, lambda obj: obj.update())

    def event(self, event):
        if event.type() == QEvent.Type.HoverEnter:
            self._hovered = True
            self.update()
        elif event.type() == QEvent.Type.HoverLeave:
            self._hovered = False
            self.update()
        return super().event(event)

    def _adjacent_colors(self, p: dict[str, str]) -> tuple[QColor | None, QColor | None]:
        def _color_for(name: str | None) -> QColor | None:
            key = self._SURFACE_KEYS.get(name or '')
            return QColor(p[key]) if key else None

        return _color_for(self._left_surface), _color_for(self._right_surface)

    def paintEvent(self, event):
        painter = QPainter(self)
        p = studio_palette()
        dark = isDarkTheme()
        hairline = QColor(255, 255, 255, 19) if dark else QColor(0, 0, 0, 17)
        left_color, right_color = self._adjacent_colors(p)

        if self.orientation() == Qt.Orientation.Horizontal:
            mid = self.width() // 2
            if left_color is not None:
                painter.fillRect(0, 0, mid, self.height(), left_color)
            if right_color is not None:
                painter.fillRect(mid, 0, self.width() - mid, self.height(), right_color)
            elif left_color is not None:
                painter.fillRect(mid, 0, self.width() - mid, self.height(), left_color)

            # 贯通多栏顶栏细线，在交点处避开垂线避免半透明叠加发黑
            header_y = self._header_line_y
            if isinstance(header_y, int) and 0 <= header_y < self.height():
                if mid > 0:
                    painter.fillRect(0, header_y, mid, 1, hairline)
                right_x = mid + (2 if self._hovered else 1)
                if right_x < self.width():
                    painter.fillRect(right_x, header_y, self.width() - right_x, 1, hairline)

            if self._hovered:
                accent = QColor(themeColor())
                accent.setAlpha(155)
                painter.fillRect(mid, 0, 2, self.height(), accent)
            else:
                painter.fillRect(mid, 0, 1, self.height(), hairline)
        else:
            mid = self.height() // 2
            if left_color is not None:
                painter.fillRect(0, 0, self.width(), mid, left_color)
            if right_color is not None:
                painter.fillRect(0, mid, self.width(), self.height() - mid, right_color)
            if self._hovered:
                accent = QColor(themeColor())
                accent.setAlpha(155)
                painter.fillRect(0, mid, self.width(), 2, accent)
            else:
                painter.fillRect(0, mid, self.width(), 1, hairline)


class ThemedSplitter(QSplitter):
    """跟随明暗主题且与相邻面板无缝融合的细线分隔容器。"""

    def __init__(
        self,
        orientation: Qt.Orientation = Qt.Orientation.Horizontal,
        parent=None,
        *,
        pane_surfaces: tuple[str, ...] = (),
        header_line_y: int | None = None,
    ):
        super().__init__(orientation, parent)
        self._pane_surfaces = tuple(pane_surfaces)
        self._header_line_y = header_line_y
        self.setHandleWidth(5)
        self.setChildrenCollapsible(False)
        self.setStyleSheet('QSplitter { background: transparent; }')
        bind_theme_refresh(self, lambda obj: obj.update())

    def createHandle(self) -> QSplitterHandle:
        idx = self.count()
        surfaces = self._pane_surfaces
        left_surface = surfaces[idx - 1] if 0 < idx <= len(surfaces) else None
        right_surface = surfaces[idx] if 0 < idx < len(surfaces) else None
        return _ThemedSplitterHandle(
            self.orientation(),
            self,
            left_surface=left_surface,
            right_surface=right_surface,
            header_line_y=self._header_line_y,
        )


class ElidedCaptionLabel(CaptionLabel):
    """按实际可用宽度自动省略的单行说明标签，避免字符在边缘被硬裁切。"""

    def __init__(self, text: str = '', parent=None):
        super().__init__(parent)
        self._full_text = text
        self.setWordWrap(False)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)
        self._apply_elide()

    def set_full_text(self, text: str) -> None:
        self._full_text = text
        self._apply_elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_elide()

    def _apply_elide(self) -> None:
        avail = max(24, self.contentsRect().width())
        elided = self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideRight, avail)
        super().setText(elided)


class StatusPill(QLabel):
    """与原版状态徽章一致的紧凑语义微标签，自动跟随明暗主题并对准同行文字中线。"""

    _is_optical_inline_item = True
    _V_MARGIN = 2
    _H_PADDING = 7.5

    def __init__(
        self,
        text: str = '',
        tone: str = 'neutral',
        parent=None,
        *,
        anchor: QWidget | None = None,
    ):
        super().__init__(text, parent)
        self._tone = tone
        self._anchor = anchor
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._configure_font()
        bind_theme_refresh(self, lambda obj: obj.update())

    def _configure_font(self) -> None:
        font = QFont(self.font())
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        font.setHintingPreference(theme.FONT_HINTING)
        font.setFeature(theme.TABULAR_NUMBERS_TAG, 1)
        self.setFont(font)

    def set_anchor(self, widget: QWidget | None) -> None:
        self._anchor = widget
        self.update()

    def setText(self, text: str) -> None:
        super().setText(text)
        self.updateGeometry()
        self.update()

    def set_pill(self, text: str, tone: str = 'neutral') -> None:
        self._tone = tone
        self.setText(text)

    def _pill_height(self) -> float:
        fm = QFontMetricsF(self.font())
        return max(18.0, float(ceil(fm.capHeight() + 10.0)))

    def sizeHint(self) -> QSize:
        text = self.text()
        fm = QFontMetricsF(self.font())
        w = int(ceil(fm.horizontalAdvance(text) + self._H_PADDING * 2)) if text else 0
        h = int(self._pill_height()) + self._V_MARGIN * 2
        return QSize(w, h)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.ApplicationFontChange):
            self.updateGeometry()
            self.update()

    def _tone_colors(self) -> tuple[QColor, QColor]:
        p = studio_palette()
        tones = {
            'neutral': (p['rejected_bg'], p['muted']),
            'pending': (p['pending_add_bg'], p['pending_add_fg']),
            'accepted': (p['accepted_bg'], p['accepted_fg']),
            'error': (p['error_bg'], p['error_fg']),
            'warn': (p['warn_bg'], p['warn_fg']),
            'info': (p['info_bg'], p['info_fg']),
            'accent': (p['accent_soft_bg'], p['accent_text']),
        }
        bg_spec, fg_spec = tones.get(self._tone, tones['neutral'])
        return _parse_css_color(bg_spec), _parse_css_color(fg_spec)

    def paintEvent(self, event):
        text = self.text()
        if not text:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg, fg = self._tone_colors()

        full_h = float(self.height())
        pill_h = min(full_h, self._pill_height())
        target_y = theme.row_optical_center_y(self, anchor=self._anchor)
        center_y = target_y if target_y is not None else full_h / 2.0
        top = max(0.0, min(full_h - pill_h, center_y - pill_h / 2.0))
        pill_rect = QRectF(0.0, top, float(self.width()), pill_h)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        painter.drawRoundedRect(pill_rect, 5.0, 5.0)

        painter.setFont(self.font())
        painter.setPen(fg)
        theme.draw_centered_text(painter, pill_rect, text)


class ResponsivePairLayout(QLayout):
    """宽屏单行排布、窄屏在两项边界自动折为两行的轻量自适应布局。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        h_spacing: int = 8,
        v_spacing: int = 4,
        align_right_when_single: bool = False,
    ):
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self._align_right = align_right_when_single
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, max(1, width), 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        left, top, right, bottom = self.getContentsMargins()
        items = [it for it in self._items if not it.isEmpty()]
        if not items:
            return QSize(left + right, top + bottom)
        if len(items) == 1:
            s = items[0].sizeHint()
            return QSize(left + s.width() + right, top + s.height() + bottom)
        s1 = items[0].sizeHint()
        s2 = items[1].sizeHint()
        return QSize(
            left + s1.width() + self._h_spacing + s2.width() + right,
            top + max(s1.height(), s2.height()) + bottom,
        )

    def minimumSize(self) -> QSize:
        left, top, right, bottom = self.getContentsMargins()
        items = [it for it in self._items if not it.isEmpty()]
        if not items:
            return QSize(left + right, top + bottom)
        min_w = max(it.minimumSize().width() for it in items)
        min_h = max(it.minimumSize().height() for it in items)
        return QSize(left + min_w + right, top + min_h + bottom)

    @staticmethod
    def _item_height(item: QLayoutItem, width: int) -> int:
        if item.hasHeightForWidth():
            return item.heightForWidth(max(1, width))
        return item.sizeHint().height()

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        left, top, right, bottom = self.getContentsMargins()
        eff = rect.adjusted(left, top, -right, -bottom)
        avail_w = max(1, eff.width())
        items = [it for it in self._items if not it.isEmpty()]
        if not items:
            return top + bottom
        if len(items) == 1:
            it = items[0]
            w = min(avail_w, it.sizeHint().width()) if self._align_right else avail_w
            h = self._item_height(it, w)
            if not test_only:
                it.setGeometry(QRect(eff.x(), eff.y(), w, h))
            return top + h + bottom

        first, second = items[0], items[1]
        s1 = first.sizeHint()
        s2 = second.sizeHint()
        if s1.width() + self._h_spacing + s2.width() <= avail_w:
            h1 = s1.height()
            h2 = s2.height()
            row_h = max(h1, h2)
            if not test_only:
                y1 = eff.y() + (row_h - h1) // 2
                y2 = eff.y() + (row_h - h2) // 2
                first.setGeometry(QRect(eff.x(), y1, s1.width(), h1))
                x2 = (
                    eff.x() + avail_w - s2.width()
                    if self._align_right
                    else eff.x() + s1.width() + self._h_spacing
                )
                second.setGeometry(QRect(x2, y2, s2.width(), h2))
            return top + row_h + bottom

        w1 = min(avail_w, s1.width()) if self._align_right else avail_w
        h1 = self._item_height(first, w1)
        w2 = min(avail_w, s2.width()) if self._align_right else avail_w
        h2 = self._item_height(second, w2)
        if not test_only:
            first.setGeometry(QRect(eff.x(), eff.y(), w1, h1))
            second.setGeometry(QRect(eff.x(), eff.y() + h1 + self._v_spacing, w2, h2))
        return top + h1 + self._v_spacing + h2 + bottom


def _label_single_line_size(label: QLabel) -> QSize:
    """按实际样式字体计算 QLabel 单行不折行时的真实尺寸，规避 wordWrap sizeHint 过早折行。"""
    label.ensurePolished()
    fm = label.fontMetrics()
    text = label.text()
    margins = label.contentsMargins()
    w = max(fm.horizontalAdvance(text), fm.boundingRect(text).width()) + 2 + margins.left() + margins.right()
    h = max(fm.height(), fm.boundingRect(text).height()) + margins.top() + margins.bottom()
    # 防止粗体字形 overhang 或高 DPI 舍入导致恰好边界处多出一行
    if label.wordWrap() and '\n' not in text and w > 0:
        extra = 0
        while label.heightForWidth(w) > h and extra < 24:
            w += 4
            extra += 4
    return QSize(max(1, w), max(1, h))


class _RuleMappingLayout(QLayout):
    """原词 → 替换目标专用响应式布局：宽时单行，窄时在箭头前整洁分两行且顶部对齐。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        gap_before_arrow: int = 5,
        gap_after_arrow: int = 5,
        v_spacing: int = 2,
    ):
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._gap_before = gap_before_arrow
        self._gap_after = gap_after_arrow
        self._v_spacing = v_spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, max(1, width), 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def _measure(self, item: QLayoutItem) -> QSize:
        widget = item.widget()
        if isinstance(widget, QLabel):
            return _label_single_line_size(widget)
        return item.sizeHint()

    @staticmethod
    def _height_for_w(item: QLayoutItem, width: int, min_h: int) -> int:
        if item.hasHeightForWidth():
            return max(min_h, item.heightForWidth(max(1, width)))
        return max(min_h, item.sizeHint().height())

    def sizeHint(self) -> QSize:
        left, top, right, bottom = self.getContentsMargins()
        items = [it for it in self._items if not it.isEmpty()]
        if not items:
            return QSize(left + right, top + bottom)
        if len(items) == 1:
            s = self._measure(items[0])
            return QSize(left + s.width() + right, top + s.height() + bottom)
        s_src = self._measure(items[0])
        s_arr = self._measure(items[1])
        s_tgt = self._measure(items[2])
        total_w = s_src.width() + self._gap_before + s_arr.width() + self._gap_after + s_tgt.width()
        row_h = max(s_src.height(), s_arr.height(), s_tgt.height())
        return QSize(left + total_w + right, top + row_h + bottom)

    def minimumSize(self) -> QSize:
        left, top, right, bottom = self.getContentsMargins()
        items = [it for it in self._items if not it.isEmpty()]
        if not items:
            return QSize(left + right, top + bottom)
        min_h = max(self._measure(it).height() for it in items)
        return QSize(left + right, top + min_h + bottom)

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        left, top, right, bottom = self.getContentsMargins()
        eff = rect.adjusted(left, top, -right, -bottom)
        avail_w = max(1, eff.width())
        items = [it for it in self._items if not it.isEmpty()]
        if not items:
            return top + bottom

        if len(items) == 1:
            it = items[0]
            s = self._measure(it)
            h = self._height_for_w(it, avail_w, s.height())
            if not test_only:
                it.setGeometry(QRect(eff.x(), eff.y(), avail_w, h))
            return top + h + bottom

        src_it, arr_it, tgt_it = items[0], items[1], items[2]
        s_src = self._measure(src_it)
        s_arr = self._measure(arr_it)
        s_tgt = self._measure(tgt_it)
        src_w_widget = src_it.widget()
        tgt_w_widget = tgt_it.widget()
        has_nl = (
            (isinstance(src_w_widget, QLabel) and '\n' in src_w_widget.text())
            or (isinstance(tgt_w_widget, QLabel) and '\n' in tgt_w_widget.text())
        )
        single_w = s_src.width() + self._gap_before + s_arr.width() + self._gap_after + s_tgt.width()

        if not has_nl and single_w <= avail_w:
            row_h = max(s_src.height(), s_arr.height(), s_tgt.height())
            if not test_only:
                x_arr = eff.x() + s_src.width() + self._gap_before
                x_tgt = x_arr + s_arr.width() + self._gap_after
                w_tgt = max(s_tgt.width(), eff.x() + avail_w - x_tgt)
                src_it.setGeometry(QRect(eff.x(), eff.y() + (row_h - s_src.height()) // 2, s_src.width(), s_src.height()))
                arr_it.setGeometry(QRect(x_arr, eff.y() + (row_h - s_arr.height()) // 2, s_arr.width(), s_arr.height()))
                tgt_it.setGeometry(QRect(x_tgt, eff.y() + (row_h - s_tgt.height()) // 2, w_tgt, s_tgt.height()))
            return top + row_h + bottom

        # 窄宽度：在箭头前折行，原词占第一行全宽，第二行箭头顶对齐 + 目标词占余宽
        h1 = self._height_for_w(src_it, avail_w, s_src.height())
        y2 = eff.y() + h1 + self._v_spacing
        x_tgt = eff.x() + s_arr.width() + self._gap_after
        w_tgt = max(1, avail_w - s_arr.width() - self._gap_after)
        h_tgt = self._height_for_w(tgt_it, w_tgt, s_tgt.height())
        h2 = max(s_arr.height(), h_tgt)
        if not test_only:
            src_it.setGeometry(QRect(eff.x(), eff.y(), avail_w, h1))
            arr_it.setGeometry(QRect(eff.x(), y2, s_arr.width(), s_arr.height()))
            tgt_it.setGeometry(QRect(x_tgt, y2, w_tgt, h_tgt))
        return top + h1 + self._v_spacing + h2 + bottom


class RuleMappingView(QWidget):
    """词典规则的 原词 → 替换目标 展示块：宽时同行，窄时在箭头前整洁折行，绝不词中折断。"""

    def __init__(
        self,
        source: str,
        target: str = '',
        *,
        action: str = 'replace',
        enabled: bool = True,
        font_size: float = 13.0,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._enabled = enabled
        self._font_size = font_size
        self._is_replace = (action == 'replace')
        sp = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)
        self.setMinimumWidth(0)

        self._mapping_layout = _RuleMappingLayout(self)

        self.source_label = QLabel(source, self)
        self.source_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.source_label.setWordWrap(True)
        self.source_label.setMinimumWidth(0)
        self._mapping_layout.addWidget(self.source_label)

        self.arrow_label: QLabel | None = None
        self.target_label: QLabel | None = None
        if self._is_replace:
            self.arrow_label = QLabel('→', self)
            self.arrow_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            self.arrow_label.setWordWrap(False)
            self._mapping_layout.addWidget(self.arrow_label)

            self.target_label = QLabel(target, self)
            self.target_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            self.target_label.setWordWrap(True)
            self.target_label.setMinimumWidth(0)
            self._mapping_layout.addWidget(self.target_label)

        self._apply_style()
        bind_theme_refresh(self, lambda obj: obj._apply_style())

    def _apply_style(self, *_):
        p = studio_palette()
        src_fg = p['text'] if self._enabled else p['muted']
        tgt_fg = p['text'] if self._enabled else p['muted']
        self.source_label.setStyleSheet(
            f'QLabel {{ color: {src_fg}; background: transparent;'
            f' font-size: {self._font_size}px; font-weight: 600; }}'
        )
        if self.arrow_label is not None and self.target_label is not None:
            self.arrow_label.setStyleSheet(
                f'QLabel {{ color: {p["muted"]}; background: transparent;'
                f' font-size: {self._font_size}px; font-weight: 400; }}'
            )
            self.target_label.setStyleSheet(
                f'QLabel {{ color: {tgt_fg}; background: transparent;'
                f' font-size: {self._font_size}px; font-weight: 500; }}'
            )
        self._mapping_layout.invalidate()
        self.updateGeometry()


def extract_clean_word(raw_text: str) -> str:
    """规范化用户划选文本；仅接受单行、长度适中的词语或短语。"""
    text = (
        str(raw_text or '')
        .replace(' ', '\n')
        .replace('​', '')
        .replace(' ', '')
        .strip()
    )
    if not text or '\n' in text or len(text) > 40:
        return ''
    return text


def locate_selection_span(
    seg_text: str,
    word: str,
    left_ctx: str = '',
    right_ctx: str = '',
) -> tuple[int, int] | None:
    """结合划选前后上下文，在片段原文中精确定位该词语出现的字符区间。"""
    if not seg_text or not word:
        return None
    matches: list[tuple[int, int]] = []
    pos = 0
    while True:
        idx = seg_text.find(word, pos)
        if idx < 0:
            break
        matches.append((idx, idx + len(word)))
        pos = idx + max(len(word), 1)
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]

    def _score(span: tuple[int, int]) -> int:
        s, e = span
        score = 0
        if left_ctx:
            seg_l = seg_text[max(0, s - len(left_ctx)):s]
            for a, b in zip(reversed(seg_l), reversed(left_ctx)):
                if a == b:
                    score += 1
                else:
                    break
        if right_ctx:
            seg_r = seg_text[e:e + len(right_ctx)]
            for a, b in zip(seg_r, right_ctx):
                if a == b:
                    score += 1
                else:
                    break
        return score

    scored = [(_score(span), span) for span in matches]
    best_score = max(score for score, _ in scored)
    best = [span for score, span in scored if score == best_score]
    return best[0] if len(best) == 1 else None


def _selection_offsets(cursor: QTextCursor, text: str) -> tuple[int, int]:
    # QTextCursor 用 UTF-16 位置，Python 切片用 Unicode 字符位置。
    if cursor.document().characterCount() - 1 == len(text):
        return cursor.selectionStart(), cursor.selectionEnd()
    encoded = text.encode('utf-16-le')
    return (
        len(encoded[:cursor.selectionStart() * 2].decode('utf-16-le', errors='ignore')),
        len(encoded[:cursor.selectionEnd() * 2].decode('utf-16-le', errors='ignore')),
    )


def cursor_selection_with_context(cursor: QTextCursor, plain_text: str) -> tuple[str, str, str]:
    raw = cursor.selectedText()
    word = extract_clean_word(raw)
    if not word:
        return '', '', ''
    s, e = _selection_offsets(cursor, plain_text)
    # 同步剥离首尾空白对偏移的影响
    raw_norm = raw.replace(' ', '\n')
    lead = len(raw_norm) - len(raw_norm.lstrip())
    trail = len(raw_norm) - len(raw_norm.rstrip())
    s = min(len(plain_text), s + lead)
    e = max(s, e - trail)
    left_ctx = plain_text[max(0, s - 16):s].replace(' ', '')
    right_ctx = plain_text[e:min(len(plain_text), e + 16)].replace(' ', '')
    return word, left_ctx, right_ctx


class AutoHeightBrowser(QTextBrowser):
    """无边框、精确按内容撑开高度的富文本视图：松开鼠标后再提交选词，拖拽划选零干扰。"""

    suggestion_clicked = Signal(str)
    word_selection_changed = Signal(str, str, str)
    lookup_word_requested = Signal(str, str, str)
    audition_selection_requested = Signal(str)

    _COMPOUND_TOKEN_CHARS = frozenset('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_./+')

    def __init__(
        self,
        parent=None,
        *,
        min_height: int = 24,
        enable_word_menu: bool = False,
        can_audition: bool = False,
    ):
        super().__init__(parent)
        self._min_h = min_height
        self._cached_height = min_height
        self._enable_word_menu = enable_word_menu
        self._can_audition = can_audition
        self._mouse_selecting = False
        self._last_emitted_sel: tuple[str, str, str] | None = None
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.document().setDocumentMargin(0)
        self.viewport().setAutoFillBackground(False)
        self._apply_selection_style()
        bind_theme_refresh(self, lambda obj: obj._apply_selection_style())
        self.anchorClicked.connect(self._on_anchor)

        if enable_word_menu:
            self.selectionChanged.connect(self._on_selection_changed)
            self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self.customContextMenuRequested.connect(self._show_context_menu)

    def _apply_selection_style(self) -> None:
        p = studio_palette()
        self.setStyleSheet(
            f'QTextBrowser {{ background: transparent; border: none; padding: 0;'
            f' selection-background-color: {p["accent"]}; selection-color: #FFFFFF; }}'
        )

    def clear_selection(self) -> None:
        """静默清空当前富文本选区，不向外触发信号（用于跨片段切换选词）。"""
        self._last_emitted_sel = None
        cur = self.textCursor()
        if cur.hasSelection():
            with QSignalBlocker(self):
                cur.clearSelection()
                self.setTextCursor(cur)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._mouse_selecting = True
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self._mouse_selecting = False
            if self._enable_word_menu:
                self._emit_current_selection()

    def mouseDoubleClickEvent(self, event):
        super().mouseDoubleClickEvent(event)
        if self._enable_word_menu and event.button() == Qt.MouseButton.LeftButton:
            self._mouse_selecting = False
            cur = self.textCursor()
            plain = self.toPlainText()
            if cur.hasSelection() and self._expand_compound_token(cur, plain):
                with QSignalBlocker(self):
                    self.setTextCursor(cur)
            self._emit_current_selection()

    def _expand_compound_token(self, cursor: QTextCursor, plain: str) -> bool:
        """扩展含连字符/点号的英文或数字复合词（如 Wi-Fi、MAC-PHY、2.4GHz、10ms）。"""
        s, e = _selection_offsets(cursor, plain)
        if not 0 <= s < e <= len(plain):
            return False
        chars = self._COMPOUND_TOKEN_CHARS
        if plain[s] not in chars and plain[e - 1] not in chars:
            return False
        ns, ne = s, e
        while ns > 0 and plain[ns - 1] in chars:
            ns -= 1
        while ne < len(plain) and plain[ne] in chars:
            ne += 1
        if ns == s and ne == e:
            return False
        cursor.setPosition(len(plain[:ns].encode('utf-16-le')) // 2)
        cursor.setPosition(len(plain[:ne].encode('utf-16-le')) // 2, QTextCursor.MoveMode.KeepAnchor)
        return True

    def _on_anchor(self, url):
        # 拖拽划选文字经过高亮修订时，不应触发链接定位导致选区被打断
        if self.textCursor().hasSelection():
            return
        value = url.toString()
        if value.startswith('sug:'):
            self.suggestion_clicked.emit(value[4:])

    def _emit_current_selection(self) -> None:
        result = cursor_selection_with_context(self.textCursor(), self.toPlainText())
        if result == self._last_emitted_sel:
            return
        self._last_emitted_sel = result
        self.word_selection_changed.emit(*result)

    def _on_selection_changed(self):
        # 鼠标左键拖拽过程中暂不触发选词条更新，等松开鼠标后一次性稳定提交
        if self._mouse_selecting or bool(QApplication.mouseButtons() & Qt.MouseButton.LeftButton):
            return
        self._emit_current_selection()

    def _word_at_pos(self, pos: QPoint) -> tuple[str, str, str]:
        plain = self.toPlainText()
        cur = self.textCursor()
        if cur.hasSelection():
            return cursor_selection_with_context(cur, plain)
        probe = self.cursorForPosition(pos)
        probe.select(QTextCursor.SelectionType.WordUnderCursor)
        self._expand_compound_token(probe, plain)
        word, left_ctx, right_ctx = cursor_selection_with_context(probe, plain)
        if word:
            with QSignalBlocker(self):
                self.setTextCursor(probe)
        return word, left_ctx, right_ctx

    def _show_context_menu(self, pos: QPoint):
        word, left_ctx, right_ctx = self._word_at_pos(pos)
        menu = RoundMenu(parent=self)
        if word:
            short = word if len(word) <= 16 else word[:14] + '…'
            menu.addAction(Action(
                FluentSystemIcon.VOICE,
                f'AI 推荐“{short}”的读法',
                triggered=lambda _=False, w=word, lc=left_ctx, rc=right_ctx: self.lookup_word_requested.emit(w, lc, rc),
            ))
            if self._can_audition:
                menu.addAction(Action(
                    FluentIcon.PLAY,
                    f'试听“{short}”',
                    triggered=lambda _=False, w=word: self.audition_selection_requested.emit(w),
                ))
            menu.addSeparator()
        copy_act = Action(FluentIcon.COPY, '复制', triggered=self.copy)
        copy_act.setEnabled(self.textCursor().hasSelection())
        menu.addAction(copy_act)
        menu.exec(self.mapToGlobal(pos))

    def set_html_content(self, body_html: str) -> None:
        self._last_emitted_sel = None
        self.setHtml(body_html)
        self._sync_height()
        QTimer.singleShot(0, self, self._sync_height)

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_height()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_height()

    def sizeHint(self) -> QSize:
        return QSize(max(120, self.width()), self._cached_height)

    def minimumSizeHint(self) -> QSize:
        return QSize(60, self._cached_height)

    def _sync_height(self):
        vp_w = self.viewport().width()
        width = vp_w if vp_w > 60 else max(240, self.width())
        self.document().setTextWidth(width)
        doc_h = ceil(self.document().size().height())
        height = max(self._min_h, doc_h)
        if height != self._cached_height or height != self.minimumHeight() or height != self.maximumHeight():
            self._cached_height = height
            self.setFixedHeight(height)
            self.updateGeometry()


def make_muted_section_title(text: str, parent=None) -> QLabel:
    """低调克制的分区小标题，减少满屏粗黑大字带来的拥挤感。"""
    lbl = QLabel(text, parent)
    font = QFont(lbl.font())
    font.setPointSize(9)
    font.setWeight(QFont.Weight.DemiBold)
    lbl.setFont(font)

    def _apply(target: QLabel):
        p = studio_palette()
        target.setStyleSheet(f'QLabel {{ color: {p["muted"]}; background: transparent; }}')

    _apply(lbl)
    bind_theme_refresh(lbl, _apply)
    return lbl


def _escape_lines(text: str) -> str:
    return html.escape(text).replace('\n', '<br>')


def render_inline_diff_html(
    seg_text: str,
    suggestions: list[EditSuggestion],
    *,
    selected_id: str = '',
    manual_override: str | None = None,
) -> str:
    """将单段讲稿渲染为舒适易读的可点击行内修订 HTML。"""
    p = studio_palette()
    base_style = f'color:{p["text"]}; font-size:15px; line-height:188%; margin:0; padding:0;'

    if manual_override is not None:
        return f'<p style="{base_style}">{_escape_lines(manual_override)}</p>'

    if not suggestions:
        return f'<p style="{base_style}">{_escape_lines(seg_text)}</p>'

    runs = build_inline_runs(seg_text, suggestions)
    parts: list[str] = []
    # 使用极窄发丝空白 &#8202; 在 Qt 富文本高亮色块首尾留出视觉呼吸感
    pad = '&#8202;'
    for run in runs:
        if run.kind == 'plain':
            parts.append(_escape_lines(run.original))
            continue

        is_sel = bool(selected_id and run.suggestion_id == selected_id)
        outline = f'border-bottom: 2px solid {p["accent"]};' if is_sel else ''
        href = f'sug:{html.escape(run.suggestion_id)}'
        orig_html = _escape_lines(run.original)
        rep_html = _escape_lines(run.replacement)

        if run.kind == 'pending':
            del_part = (
                f'<span style="background:{p["pending_del_bg"]}; color:{p["pending_del_fg"]};'
                f' text-decoration:line-through;">{pad}{orig_html}{pad}</span>'
            ) if run.original else ''
            add_part = (
                f'<span style="background:{p["pending_add_bg"]}; color:{p["pending_add_fg"]};'
                f' font-weight:600; {outline}">{pad}{rep_html}{pad}</span>'
            ) if run.replacement else ''
            sep = f'<span style="color:{p["muted"]}; font-size:12px;">&#8201;</span>' if del_part and add_part else ''
            parts.append(f'<a href="{href}" style="text-decoration:none;">{del_part}{sep}{add_part}</a>')
        elif run.kind == 'accepted':
            display = rep_html or '<span style="opacity:0.6;">[已删]</span>'
            parts.append(
                f'<a href="{href}" style="text-decoration:none; background:{p["accepted_bg"]};'
                f' color:{p["accepted_fg"]}; font-weight:600; {outline}">'
                f'{pad}{display}{pad}</a>'
            )
        else:  # rejected
            parts.append(
                f'<a href="{href}" style="text-decoration:none; color:{p["text"]};'
                f' border-bottom:1px dashed {p["muted"]}; {outline}">{orig_html}</a>'
            )

    return f'<p style="{base_style}">{"".join(parts)}</p>'


def render_side_by_side_html(
    seg_text: str,
    suggestions: list[EditSuggestion],
    *,
    side: str,
    selected_id: str = '',
    manual_override: str | None = None,
) -> str:
    """渲染双栏对照的左（原文）或右（改后预览）富文本。"""
    p = studio_palette()
    base_style = f'color:{p["text"]}; font-size:14.5px; line-height:185%; margin:0; padding:0;'

    if manual_override is not None:
        if side == 'original':
            return f'<p style="{base_style}">{_escape_lines(seg_text)}</p>'
        return (
            f'<p style="{base_style}">{_escape_lines(manual_override)}</p>'
        )

    runs = build_inline_runs(seg_text, suggestions)
    parts: list[str] = []
    pad = '&#8202;'
    for run in runs:
        if run.kind == 'plain':
            parts.append(_escape_lines(run.original))
            continue
        is_sel = bool(selected_id and run.suggestion_id == selected_id)
        outline = f'border-bottom: 2px solid {p["accent"]};' if is_sel else ''
        href = f'sug:{html.escape(run.suggestion_id)}'

        if side == 'original':
            orig_html = _escape_lines(run.original)
            if run.kind in ('pending', 'accepted'):
                parts.append(
                    f'<a href="{href}" style="text-decoration:none; background:{p["pending_del_bg"]};'
                    f' color:{p["pending_del_fg"]}; {outline}">'
                    f'{pad}{orig_html}{pad}</a>'
                )
            else:
                parts.append(_escape_lines(run.original))
        else:
            if run.kind == 'rejected':
                parts.append(_escape_lines(run.original))
            else:
                bg = p['accepted_bg'] if run.kind == 'accepted' else p['pending_add_bg']
                fg = p['accepted_fg'] if run.kind == 'accepted' else p['pending_add_fg']
                display = _escape_lines(run.replacement) or '<span style="opacity:0.6;">[删除]</span>'
                parts.append(
                    f'<a href="{href}" style="text-decoration:none; background:{bg}; color:{fg};'
                    f' font-weight:600; {outline}">{pad}{display}{pad}</a>'
                )
    return f'<p style="{base_style}">{"".join(parts)}</p>'


def render_suggestion_diff_html(sug: EditSuggestion) -> str:
    """渲染建议卡片中的 原文 → 替换 对比富文本。"""
    p = studio_palette()
    pad = '&#8202;'
    orig_disp = html.escape(sug.original) if sug.original else '<span style="opacity:0.55;">[插入]</span>'
    rep_disp = html.escape(sug.replacement) if sug.replacement else '<span style="opacity:0.55;">[删除]</span>'
    if sug.status == 'accepted':
        rep_bg = p['accepted_bg']
        rep_fg = p['accepted_fg']
    elif sug.status == 'rejected':
        rep_bg = 'transparent'
        rep_fg = p['muted']
    else:
        rep_bg = p['pending_add_bg']
        rep_fg = p['pending_add_fg']
    return (
        f'<p style="margin:0; padding:0; font-size:13.5px; line-height:135%;">'
        f'<span style="background:{p["pending_del_bg"]}; color:{p["pending_del_fg"]};'
        f' text-decoration:line-through;">{pad}{orig_disp}{pad}</span>'
        f'<span style="color:{p["muted"]};"> &nbsp;→&nbsp; </span>'
        f'<span style="background:{rep_bg}; color:{rep_fg}; font-weight:600;">{pad}{rep_disp}{pad}</span>'
        f'</p>'
    )
