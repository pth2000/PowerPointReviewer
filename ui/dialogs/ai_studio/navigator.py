"""左栏页面导航与优化范围勾选器（Fluent 原生列表风格，滚动条与行卡片零冲突）。"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QRectF, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter
from PySide6.QtWidgets import (
    QHBoxLayout,
    QListWidgetItem,
    QStyle,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    CaptionLabel,
    ListItemDelegate,
    ListWidget,
    RoundMenu,
    StrongBodyLabel,
    TransparentDropDownPushButton,
    isDarkTheme,
    setCustomStyleSheet,
    themeColor,
)
from qfluentwidgets.common.font import getFont

from app.ai_studio.model import PageState, StudioSession
from ui import theme
from ui.dialogs.ai_studio.widgets import (
    PANEL_HEADER_HEIGHT,
    StatusPill,
    SubtleChoiceGroup,
    bind_theme_refresh,
    make_divider,
    paint_compact_checkbox,
    studio_palette,
)
from ui.scrolling import configure_reading_scroll

_ROLE_CHECKED = int(Qt.ItemDataRole.UserRole) + 1
_ROLE_EMPTY = int(Qt.ItemDataRole.UserRole) + 2
_ROLE_SNIPPET = int(Qt.ItemDataRole.UserRole) + 3
_ROLE_BADGE_TEXT = int(Qt.ItemDataRole.UserRole) + 4
_ROLE_BADGE_TONE = int(Qt.ItemDataRole.UserRole) + 5


def _tabular_font(size: int | float, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    """构造启用等宽数字（tnum）与统一微调偏好的导航字体，避免 Segoe UI Semibold 下数字“1”选中变窄。"""
    font = getFont(size, weight)
    font.setHintingPreference(theme.FONT_HINTING)
    font.setFeature(theme.TABULAR_NUMBERS_TAG, 1)
    return font


class _PageNavDelegate(ListItemDelegate):
    """与原版 Fluent 列表一致的页面导航绘制器：柔和选中底色 + 居中短竖条，右侧预留滚动条通道。"""

    toggled = Signal(int, bool)

    # 右侧预留 13px，恰好避开 QFluentWidgets 浮层滚动条（宽 12px，贴右沿 1px）
    _RIGHT_GUTTER = 13.0

    def __init__(self, parent: ListWidget):
        super().__init__(parent)
        self._hover_cb_row = -1

    def sizeHint(self, option, index):
        return QSize(0, 56)

    @classmethod
    def _row_rect(cls, rect) -> QRectF:
        return QRectF(rect).adjusted(4.0, 2.0, -cls._RIGHT_GUTTER, -2.0)

    @classmethod
    def _checkbox_rect(cls, row_rect: QRectF) -> QRectF:
        return QRectF(row_rect.left() + 12.0, row_rect.center().y() - 8.0, 16.0, 16.0)

    @classmethod
    def _checkbox_hit_rect(cls, row_rect: QRectF) -> QRectF:
        return QRectF(row_rect.left() + 4.0, row_rect.top() + 4.0, 30.0, row_rect.height() - 8.0)

    def paint(self, painter: QPainter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipRect(option.rect)

        p = studio_palette()
        dark = isDarkTheme()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = (index.row() == self.hoverRow)
        rect = self._row_rect(option.rect)
        accent = themeColor()

        # 行背景：沿用原版应用的柔和主题选中底色 + 内缩 2px 的左侧居中短竖条
        painter.setPen(Qt.PenStyle.NoPen)
        if selected:
            fill = QColor(accent)
            fill.setAlpha(28 if dark else 15)
            painter.setBrush(fill)
            painter.drawRoundedRect(rect, 6.0, 6.0)
            painter.setBrush(accent)
            painter.drawRoundedRect(
                QRectF(rect.left() + 2.0, rect.center().y() - 8.0, 3.0, 16.0),
                1.5,
                1.5,
            )
        elif hovered:
            painter.setBrush(QColor(255, 255, 255, 11) if dark else QColor(0, 0, 0, 9))
            painter.drawRoundedRect(rect, 6.0, 6.0)

        # 左侧 16×16 范围勾选框
        empty = bool(index.data(_ROLE_EMPTY))
        checked = bool(index.data(_ROLE_CHECKED)) and not empty
        cb_rect = self._checkbox_rect(rect)
        paint_compact_checkbox(
            painter,
            cb_rect,
            checked=checked,
            enabled=not empty,
            hovered=(index.row() == self._hover_cb_row),
        )

        # 文字主区域
        text_left = cb_rect.right() + 9.0
        text_right = rect.right() - 10.0
        top_row = QRectF(text_left, rect.top() + 7.0, max(10.0, text_right - text_left), 20.0)

        page = index.data(Qt.ItemDataRole.UserRole)
        title = f'第 {page} 页'
        weight = QFont.Weight.Normal if empty else (QFont.Weight.DemiBold if selected else QFont.Weight.Medium)
        title_font = _tabular_font(13, weight)
        title_fm = QFontMetricsF(title_font)

        # 右侧紧凑状态徽章（与页码标题墨迹中线视觉对齐）
        badge_text = str(index.data(_ROLE_BADGE_TEXT) or '')
        badge_tone = str(index.data(_ROLE_BADGE_TONE) or 'neutral')
        if badge_text:
            badge_font = _tabular_font(11, QFont.Weight.DemiBold)
            painter.setFont(badge_font)
            bw = QFontMetricsF(badge_font).horizontalAdvance(badge_text) + 12.0
            bh = 18.0
            title_tbr = title_fm.tightBoundingRect(title)
            title_base = top_row.top() + (top_row.height() - title_fm.height()) / 2.0 + title_fm.ascent()
            title_ink_mid = (
                title_base + title_tbr.center().y() if not title_tbr.isEmpty() else top_row.center().y()
            )
            badge_rect = QRectF(text_right - bw, title_ink_mid - bh / 2.0, bw, bh)
            bg_color, fg_color = self._badge_colors(badge_tone, p, dark)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg_color)
            painter.drawRoundedRect(badge_rect, 4.0, 4.0)
            painter.setPen(fg_color)
            theme.draw_centered_text(painter, badge_rect, badge_text)
            top_row.setRight(badge_rect.left() - 6.0)

        # 页码标题
        painter.setFont(title_font)
        painter.setPen(QColor(p['muted'] if empty else p['text']))
        elided_title = title_fm.elidedText(
            title, Qt.TextElideMode.ElideRight, max(1.0, top_row.width()),
        )
        painter.drawText(top_row, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_title)

        # 单行摘要
        snippet = str(index.data(_ROLE_SNIPPET) or '无讲稿内容')
        snip_rect = QRectF(text_left, rect.top() + 29.0, max(10.0, text_right - text_left), 18.0)
        painter.setFont(_tabular_font(11.5))
        painter.setPen(QColor(p['muted']))
        elided_snip = painter.fontMetrics().elidedText(
            snippet, Qt.TextElideMode.ElideRight, max(1, int(snip_rect.width())),
        )
        painter.drawText(snip_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_snip)

        painter.restore()

    @staticmethod
    def _badge_colors(tone: str, p: dict[str, str], dark: bool) -> tuple[QColor, QColor]:
        mapping = {
            'pending': (p['pending_add_bg'], p['pending_add_fg']),
            'accepted': (p['accepted_bg'], p['accepted_fg']),
            'error': (p['error_bg'], p['error_fg']),
            'warn': (p['warn_bg'], p['warn_fg']),
            'info': (p['info_bg'], p['info_fg']),
        }
        if tone in mapping:
            bg_hex, fg_hex = mapping[tone]
            return QColor(bg_hex), QColor(fg_hex)
        neutral_bg = QColor(255, 255, 255, 18) if dark else QColor(0, 0, 0, 14)
        return neutral_bg, QColor(p['muted'])

    def editorEvent(self, event, model, option, index):
        row_rect = self._row_rect(option.rect)
        hit = self._checkbox_hit_rect(row_rect)

        if event.type() == QEvent.Type.MouseMove:
            over = hit.contains(event.position()) and not bool(index.data(_ROLE_EMPTY))
            new_row = index.row() if over else -1
            if new_row != self._hover_cb_row:
                self._hover_cb_row = new_row
                self.parent().viewport().update()
            return super().editorEvent(event, model, option, index)

        if (
            event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick)
            and event.button() == Qt.MouseButton.LeftButton
            and not bool(index.data(_ROLE_EMPTY))
            and hit.contains(event.position())
        ):
            if event.type() == QEvent.Type.MouseButtonRelease:
                page = index.data(Qt.ItemDataRole.UserRole)
                cur_checked = bool(index.data(_ROLE_CHECKED))
                if isinstance(page, int):
                    self.toggled.emit(page, not cur_checked)
            return True

        return super().editorEvent(event, model, option, index)


class PageNavigator(QWidget):
    """左侧页面列表：统一 46px 顶栏、Fluent 分段筛选与原生风格页面导航。"""

    page_selected = Signal(int)
    scope_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('aiStudioNavigator')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._filter = 'all'
        self._session: StudioSession | None = None
        self._items: dict[int, QListWidgetItem] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 统一 46px 顶栏（与中栏、右栏齐平）
        header_host = QWidget(self)
        header_host.setFixedHeight(PANEL_HEADER_HEIGHT)
        header = QHBoxLayout(header_host)
        header.setContentsMargins(14, 0, 8, 0)
        header.setSpacing(6)
        self.heading = StrongBodyLabel('讲稿页面', header_host)
        header.addWidget(self.heading)
        self.scope_label = StatusPill('', 'neutral', header_host)
        header.addWidget(self.scope_label)
        header.addStretch()

        self.scope_button = TransparentDropDownPushButton('范围', header_host)
        self.scope_button.setFixedHeight(26)
        self.scope_menu = RoundMenu(parent=self)
        self.scope_menu.addAction(Action('全选有内容页面', triggered=self._select_all))
        self.scope_menu.addAction(Action('仅勾选当前页', triggered=self._select_current_only))
        self.scope_menu.addAction(Action('勾选未优化页面', triggered=self._select_unprocessed))
        self.scope_menu.addAction(Action('勾选失败页面', triggered=self._select_failed))
        self.scope_menu.addSeparator()
        self.scope_menu.addAction(Action('清空勾选', triggered=self._clear_scope))
        self.scope_button.setMenu(self.scope_menu)
        header.addWidget(self.scope_button)
        root.addWidget(header_host)
        root.addWidget(make_divider(self))

        # 筛选栏与列表主体（列表贴齐右侧以便滚动条拥有独立通道）
        body = QWidget(self)
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(6, 10, 0, 8)
        body_lay.setSpacing(8)

        filter_wrap = QWidget(body)
        fw_lay = QHBoxLayout(filter_wrap)
        fw_lay.setContentsMargins(4, 0, 13, 0)
        fw_lay.setSpacing(0)
        self.filter_switch = SubtleChoiceGroup(filter_wrap, compact=True, expand=True)
        self.filter_switch.addItem('all', '全部', lambda: self._set_filter('all'))
        self.filter_switch.addItem('pending', '待确认', lambda: self._set_filter('pending'))
        self.filter_switch.addItem('changed', '有改动', lambda: self._set_filter('changed'))
        self.filter_switch.setCurrentItem('all')
        fw_lay.addWidget(self.filter_switch)
        body_lay.addWidget(filter_wrap)

        self.list_widget = ListWidget(body)
        configure_reading_scroll(self.list_widget)
        self._delegate = _PageNavDelegate(self.list_widget)
        self._delegate.toggled.connect(self._on_row_toggled)
        self.list_widget.setItemDelegate(self._delegate)
        self.list_widget.setMouseTracking(True)
        list_style = (
            'ListWidget { background: transparent; border: none; outline: none; padding: 0; }'
            'ListWidget::item { background: transparent; border: none; padding: 0; margin: 0; }'
            'ListWidget::item:selected { background: transparent; }'
            'ListWidget::item:hover { background: transparent; }'
        )
        setCustomStyleSheet(self.list_widget, list_style, list_style)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setSpacing(1)
        self.list_widget.currentItemChanged.connect(self._on_current_changed)
        body_lay.addWidget(self.list_widget, 1)

        self.empty_hint = CaptionLabel('暂无匹配页面', body)
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setContentsMargins(12, 0, 18, 0)
        self.empty_hint.hide()
        body_lay.addWidget(self.empty_hint, 1)
        root.addWidget(body, 1)

        self._apply_surface()
        bind_theme_refresh(self, lambda obj: obj._apply_surface())

    def _apply_surface(self, *_):
        p = studio_palette()
        self.setStyleSheet(
            f'QWidget#aiStudioNavigator {{ background: {p["rail_bg"]};'
            ' border-top-left-radius: 9px; border-bottom-left-radius: 9px; }}'
        )
        scope_css = (
            f'TransparentDropDownPushButton {{ font-size: 12px; color: {p["text_secondary"]}; }}'
            f'TransparentDropDownPushButton:hover {{ color: {p["text"]}; }}'
        )
        setCustomStyleSheet(self.scope_button, scope_css, scope_css)
        self.empty_hint.setStyleSheet(f'QLabel {{ color: {p["muted"]}; background: transparent; }}')
        self.list_widget.viewport().update()

    def bind(self, session: StudioSession) -> None:
        self._session = session
        self._items.clear()
        with QSignalBlocker(self.list_widget):
            self.list_widget.clear()
        for page in session.document.pages:
            item = QListWidgetItem(self.list_widget)
            item.setData(Qt.ItemDataRole.UserRole, page)
            self.list_widget.addItem(item)
            self._items[page] = item
        self.refresh()
        self._sync_list_selection(ensure_visible=True)

    @staticmethod
    def _badge_for_state(empty: bool, state: PageState, changed: bool) -> tuple[str, str]:
        if empty:
            return '', 'neutral'
        if state.run_status == 'running':
            return '处理中', 'info'
        if state.run_status == 'queued':
            return '等待中', 'neutral'
        if state.run_status == 'error':
            return '失败', 'error'
        if state.pending_count > 0:
            return f'待确认 {state.pending_count}', 'pending'
        if state.stale:
            return '需更新', 'warn'
        if changed:
            return '已修改', 'accepted'
        if state.run_status == 'ready':
            return '无改动', 'neutral'
        return '', 'neutral'

    def refresh(self) -> None:
        session = self._session
        if session is None:
            return
        total_non_empty = len(session.document.non_empty_pages)
        checked = len(session.checked_pages & set(session.document.non_empty_pages))
        self.scope_label.set_pill(f'{checked}/{total_non_empty}', 'neutral')

        pending_pages = 0
        changed_pages = 0
        visible_count = 0
        for page in session.document.pages:
            item = self._items[page]
            slide = session.document.slide(page)
            state = session.pages[page]
            changed = session.page_has_changes(page, include_pending=False)
            if state.pending_count > 0 or state.run_status == 'error':
                pending_pages += 1
            if changed or state.pending_count > 0:
                changed_pages += 1

            badge_text, badge_tone = self._badge_for_state(slide.is_empty, state, changed)
            item.setData(_ROLE_CHECKED, page in session.checked_pages and not slide.is_empty)
            item.setData(_ROLE_EMPTY, slide.is_empty)
            item.setData(_ROLE_SNIPPET, slide.preview_line if not slide.is_empty else '无讲稿内容')
            item.setData(_ROLE_BADGE_TEXT, badge_text)
            item.setData(_ROLE_BADGE_TONE, badge_tone)

            show = self._matches_filter(state, changed)
            item.setHidden(not show)
            if show:
                visible_count += 1

        self.filter_switch.setItemText('pending', f'待确认 {pending_pages}' if pending_pages else '待确认')
        self.filter_switch.setItemText('changed', f'有改动 {changed_pages}' if changed_pages else '有改动')
        empty_texts = {
            'pending': '暂无待确认页面',
            'changed': '暂无有改动的页面',
            'all': '暂无页面',
        }
        self.empty_hint.setText(empty_texts.get(self._filter, '暂无匹配页面'))
        self.list_widget.setVisible(visible_count > 0)
        self.empty_hint.setVisible(visible_count == 0)
        self.list_widget.viewport().update()
        self._sync_list_selection(ensure_visible=False)

    def _sync_list_selection(self, *, ensure_visible: bool = False) -> None:
        session = self._session
        if session is None:
            return
        item = self._items.get(session.current_page)
        vsb = self.list_widget.verticalScrollBar()
        saved_scroll = vsb.value()
        with QSignalBlocker(self.list_widget):
            if item is not None and not item.isHidden():
                if self.list_widget.currentItem() is not item:
                    self.list_widget.setCurrentItem(item)
                if ensure_visible:
                    self.list_widget.scrollToItem(item)
                else:
                    vsb.setValue(max(vsb.minimum(), min(vsb.maximum(), saved_scroll)))
            else:
                if self.list_widget.currentRow() != -1:
                    self.list_widget.setCurrentRow(-1)
                if not ensure_visible:
                    vsb.setValue(max(vsb.minimum(), min(vsb.maximum(), saved_scroll)))

    def _matches_filter(self, state: PageState, changed: bool) -> bool:
        if self._filter == 'pending':
            return state.pending_count > 0 or state.run_status == 'error'
        if self._filter == 'changed':
            return changed or state.pending_count > 0
        return True

    def select_page(self, page: int, *, emit: bool = False) -> None:
        item = self._items.get(page)
        if item is None:
            return
        if item.isHidden():
            self._set_filter('all')
        with QSignalBlocker(self.list_widget):
            self.list_widget.setCurrentItem(item)
            self.list_widget.scrollToItem(item)
        if emit:
            self.page_selected.emit(page)

    def _set_filter(self, key: str) -> None:
        self._filter = key
        with QSignalBlocker(self.filter_switch):
            self.filter_switch.setCurrentItem(key)
        self.refresh()

    def _on_current_changed(self, current: QListWidgetItem | None, _previous):
        if current is None or self._session is None:
            return
        page = current.data(Qt.ItemDataRole.UserRole)
        if isinstance(page, int) and page != self._session.current_page:
            self._session.current_page = page
            self.page_selected.emit(page)

    def _on_row_toggled(self, page: int, checked: bool):
        if self._session is None:
            return
        if checked:
            self._session.checked_pages.add(page)
        else:
            self._session.checked_pages.discard(page)
        self.refresh()
        self.scope_changed.emit()

    def _select_all(self):
        if self._session is None:
            return
        self._session.checked_pages = set(self._session.document.non_empty_pages)
        self.refresh()
        self.scope_changed.emit()

    def _select_current_only(self):
        if self._session is None:
            return
        cur = self._session.current_page
        self._session.checked_pages = {cur} if cur in self._session.document.non_empty_pages else set()
        self.refresh()
        self.scope_changed.emit()

    def _select_unprocessed(self):
        if self._session is None:
            return
        self._session.checked_pages = {
            p for p in self._session.document.non_empty_pages
            if self._session.pages[p].run_status != 'ready' or self._session.pages[p].stale
        }
        self.refresh()
        self.scope_changed.emit()

    def _select_failed(self):
        if self._session is None:
            return
        self._session.checked_pages = {
            p for p in self._session.document.non_empty_pages
            if self._session.pages[p].run_status == 'error'
        }
        self.refresh()
        self.scope_changed.emit()

    def _clear_scope(self):
        if self._session is None:
            return
        self._session.checked_pages.clear()
        self.refresh()
        self.scope_changed.emit()
