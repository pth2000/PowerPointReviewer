"""中栏讲稿审阅画布：行内修订、双栏对照、直接编辑与分段试听。"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QEvent, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    FluentIcon,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    ScrollArea,
    StrongBodyLabel,
    TransparentToolButton,
)
from shiboken6 import isValid

from app.ai_studio.model import EditSuggestion, StudioSession, render_segment_text
from app.ai_studio.script import Segment
from ui.dialogs.ai_studio.widgets import (
    PANEL_HEADER_HEIGHT,
    AutoHeightBrowser,
    ElidedCaptionLabel,
    ResponsivePairLayout,
    StatusPill,
    StudioCard,
    SubtleChoiceGroup,
    bind_theme_refresh,
    clear_layout,
    cursor_selection_with_context,
    hide_without_focus_jump,
    locate_selection_span,
    make_divider,
    make_muted_section_title,
    preserve_scroll,
    render_inline_diff_html,
    render_side_by_side_html,
    scroll_widget_into_view,
    studio_palette,
    style_accent_soft_button,
    style_ghost_button,
    style_micro_action_button,
    style_studio_text_edit,
)
from ui.icons import FluentSystemIcon
from ui.scrolling import configure_reading_scroll


@dataclass(frozen=True)
class WordSelectionContext:
    """用户在讲稿画布中划选的词语及其所在段落上下文。"""

    word: str
    page: int | None = None
    seg_index: int | None = None
    start: int | None = None
    end: int | None = None
    seg_text: str = ''


class _SegmentCard(StudioCard):
    """单个动画分段的审阅与编辑卡片：温润稿纸质感、低噪顶栏、支持划词与右键查读法。"""

    suggestion_clicked = Signal(str)
    audition_requested = Signal(str, str)
    manual_saved = Signal(int, int, str)
    manual_cleared = Signal(int, int)
    word_selection_changed = Signal(object)
    word_lookup_requested = Signal(object)
    edit_draft_changed = Signal(int, int, object)

    def __init__(
        self,
        segment: Segment,
        suggestions: list[EditSuggestion],
        manual_override: str | None,
        *,
        view_mode: str,
        selected_id: str,
        can_audition: bool,
        edit_draft: str | None = None,
        parent=None,
    ):
        super().__init__(parent, radius=9, elevated=True)
        self.segment = segment
        self.suggestions = suggestions
        self.manual_override = manual_override
        self._can_audition = can_audition
        self._view_mode = view_mode
        self._editing_inline = (view_mode == 'edit')
        self._browsers: list[AutoHeightBrowser] = []
        self._editor_selecting = False
        self.editor: PlainTextEdit | None = None
        self._edit_draft = edit_draft
        if view_mode == 'inline' and edit_draft is not None:
            self._editing_inline = True

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 12, 16, 14)
        root.setSpacing(6)

        # 轻盈低噪的片段元信息头：宽屏同行左右对齐，窄屏自动折行避免裁切正文
        header_host = QWidget(self)
        header_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        header_layout = ResponsivePairLayout(header_host, h_spacing=8, v_spacing=5, align_right_when_single=True)

        left_meta = QWidget(header_host)
        left_row = QHBoxLayout(left_meta)
        left_row.setContentsMargins(0, 0, 0, 0)
        left_row.setSpacing(6)
        seg_title = make_muted_section_title(f'片段 {segment.seg_index + 1}', left_meta)
        left_row.addWidget(seg_title)

        pending = sum(1 for s in suggestions if s.status == 'pending')
        accepted = sum(1 for s in suggestions if s.status == 'accepted')
        if manual_override is not None:
            left_row.addWidget(StatusPill('手动编辑', 'info', left_meta))
        elif pending > 0:
            left_row.addWidget(StatusPill(f'待确认 {pending}', 'pending', left_meta))
        elif accepted > 0:
            left_row.addWidget(StatusPill(f'已采用 {accepted}', 'accepted', left_meta))
        header_layout.addWidget(left_meta)

        preview_text = render_segment_text(
            segment.text, suggestions, manual_override, include_pending=True,
        )
        has_diff = (preview_text != segment.text)

        right_actions = QWidget(header_host)
        act_row = QHBoxLayout(right_actions)
        act_row.setContentsMargins(0, 0, 0, 0)
        act_row.setSpacing(4)
        has_actions = False

        if can_audition and not segment.is_empty:
            has_actions = True
            if has_diff:
                orig_btn = QPushButton('原文', right_actions)
                orig_btn.setFixedHeight(25)
                orig_btn.setToolTip('试听本片段原文')
                style_micro_action_button(orig_btn, muted=True, icon=FluentIcon.PLAY, compact=True)
                orig_btn.clicked.connect(
                    lambda: self.audition_requested.emit(
                        segment.text, f'第 {segment.page} 页片段 {segment.seg_index + 1}（原文）',
                    )
                )
                act_row.addWidget(orig_btn)
                new_btn = QPushButton('改后', right_actions)
                new_btn.setFixedHeight(25)
                new_btn.setToolTip('试听本片段改后效果')
                style_micro_action_button(new_btn, muted=False, icon=FluentIcon.PLAY, compact=True)
                new_btn.clicked.connect(
                    lambda: self.audition_requested.emit(
                        preview_text, f'第 {segment.page} 页片段 {segment.seg_index + 1}（改后）',
                    )
                )
                act_row.addWidget(new_btn)
            else:
                play_btn = QPushButton('试听', right_actions)
                play_btn.setFixedHeight(25)
                style_micro_action_button(play_btn, muted=True, icon=FluentIcon.PLAY, compact=True)
                play_btn.clicked.connect(
                    lambda: self.audition_requested.emit(
                        segment.text, f'第 {segment.page} 页片段 {segment.seg_index + 1}',
                    )
                )
                act_row.addWidget(play_btn)

        if view_mode != 'edit' and not segment.is_empty:
            has_actions = True
            self.edit_btn = QPushButton('编辑', right_actions)
            self.edit_btn.setFixedHeight(25)
            style_micro_action_button(self.edit_btn, muted=True, icon=FluentIcon.EDIT, compact=True)
            self.edit_btn.clicked.connect(self._toggle_inline_edit)
            act_row.addWidget(self.edit_btn)
        if manual_override is not None:
            has_actions = True
            reset_btn = QPushButton('恢复原文', right_actions)
            reset_btn.setFixedHeight(25)
            style_ghost_button(reset_btn, muted=True, compact=True)
            reset_btn.clicked.connect(lambda: self.manual_cleared.emit(segment.page, segment.seg_index))
            act_row.addWidget(reset_btn)

        if has_actions:
            header_layout.addWidget(right_actions)
        else:
            right_actions.hide()

        root.addWidget(header_host)

        # 内容区：严密贴合内容高度
        self.body_host = QWidget(self)
        self.body_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.body_layout = QVBoxLayout(self.body_host)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(8)
        root.addWidget(self.body_host)

        self._build_body(view_mode, selected_id)

    def _build_body(self, view_mode: str, selected_id: str) -> None:
        self._browsers.clear()
        self.editor = None
        self._editor_selecting = False
        clear_layout(self.body_layout)
        if self.segment.is_empty:
            empty = CaptionLabel('空片段', self.body_host)
            self.body_layout.addWidget(empty)
            return

        if view_mode == 'edit' or self._editing_inline:
            current_text = render_segment_text(
                self.segment.text, self.suggestions, self.manual_override, include_pending=False,
            )
            self.editor = PlainTextEdit(self.body_host)
            style_studio_text_edit(self.editor, readonly=False, font_px=14.5, doc_margin=8)
            self.editor.setPlainText(current_text if self._edit_draft is None else self._edit_draft)
            self.editor.textChanged.connect(lambda: self._track_edit_draft(current_text))
            line_count = max(3, min(8, current_text.count('\n') + len(current_text) // 36 + 2))
            self.editor.setFixedHeight(line_count * 24 + 22)
            self.editor.viewport().installEventFilter(self)
            self.editor.selectionChanged.connect(self._on_editor_selection_changed)
            self.editor.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self.editor.customContextMenuRequested.connect(self._show_editor_context_menu)
            self.body_layout.addWidget(self.editor)

            actions = QHBoxLayout()
            actions.setSpacing(6)
            hint = CaptionLabel('直接编辑本段文字，保存后即生效。', self.body_host)
            hint.setWordWrap(True)
            p = studio_palette()
            hint.setStyleSheet(f'QLabel {{ color: {p["muted"]}; background: transparent; }}')
            actions.addWidget(hint, 1)
            if view_mode != 'edit':
                cancel_btn = QPushButton('取消', self.body_host)
                cancel_btn.setFixedHeight(28)
                style_ghost_button(cancel_btn, muted=True)
                cancel_btn.clicked.connect(lambda: self._exit_inline_edit(selected_id))
                actions.addWidget(cancel_btn)
            save_btn = QPushButton('保存修改', self.body_host)
            save_btn.setFixedHeight(28)
            style_accent_soft_button(save_btn)
            save_btn.clicked.connect(self._save_edit)
            actions.addWidget(save_btn)
            self.body_layout.addLayout(actions)
            return

        if view_mode == 'split':
            p = studio_palette()
            frame = QFrame(self.body_host)
            frame.setObjectName('splitCompareFrame')
            frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
            frame.setStyleSheet(
                f'QFrame#splitCompareFrame {{ background: {p["card_bg"]};'
                f' border: 1px solid {p["border"]}; border-radius: 7px; }}'
            )
            row = QHBoxLayout(frame)
            row.setContentsMargins(1, 1, 1, 1)
            row.setSpacing(0)

            # 左栏：原文柔和底色，与右栏等距对齐
            left_well = QFrame(frame)
            left_well.setObjectName('splitOrigWell')
            left_well.setStyleSheet(
                f'QFrame#splitOrigWell {{ background: {p["inset_bg"]}; border: none;'
                ' border-top-left-radius: 6px; border-bottom-left-radius: 6px; }'
            )
            left_box = QVBoxLayout(left_well)
            left_box.setContentsMargins(13, 10, 13, 10)
            left_box.setSpacing(6)
            left_box.addWidget(make_muted_section_title('原文', left_well))
            left_view = AutoHeightBrowser(left_well, enable_word_menu=True, can_audition=self._can_audition)
            self._wire_browser(left_view)
            left_view.set_html_content(render_side_by_side_html(
                self.segment.text, self.suggestions, side='original',
                selected_id=selected_id, manual_override=self.manual_override,
            ))
            left_box.addWidget(left_view)
            left_box.addStretch(1)

            mid_line = QFrame(frame)
            mid_line.setFixedWidth(1)
            mid_line.setStyleSheet(f'QFrame {{ background: {p["divider"]}; border: none; }}')

            # 右栏：改后预览与左栏完全对称的留白与基线
            right_well = QFrame(frame)
            right_well.setObjectName('splitRevWell')
            right_well.setStyleSheet(
                'QFrame#splitRevWell { background: transparent; border: none; }'
            )
            right_box = QVBoxLayout(right_well)
            right_box.setContentsMargins(13, 10, 13, 10)
            right_box.setSpacing(6)
            rev_head = QLabel('改后预览', right_well)
            rev_head.setStyleSheet(
                f'QLabel {{ color: {p["info_fg"]}; font-size: 12px; font-weight: 600; background: transparent; }}'
            )
            right_box.addWidget(rev_head)
            right_view = AutoHeightBrowser(right_well, enable_word_menu=True, can_audition=self._can_audition)
            self._wire_browser(right_view)
            right_view.set_html_content(render_side_by_side_html(
                self.segment.text, self.suggestions, side='revised',
                selected_id=selected_id, manual_override=self.manual_override,
            ))
            right_box.addWidget(right_view)
            right_box.addStretch(1)

            row.addWidget(left_well, 1)
            row.addWidget(mid_line)
            row.addWidget(right_well, 1)
            self.body_layout.addWidget(frame)
            return

        # 默认：行内审阅模式
        browser = AutoHeightBrowser(self.body_host, enable_word_menu=True, can_audition=self._can_audition)
        self._wire_browser(browser)
        browser.set_html_content(render_inline_diff_html(
            self.segment.text, self.suggestions,
            selected_id=selected_id, manual_override=self.manual_override,
        ))
        self.body_layout.addWidget(browser)

    def _wire_browser(self, browser: AutoHeightBrowser) -> None:
        self._browsers.append(browser)
        browser.suggestion_clicked.connect(self.suggestion_clicked)
        browser.word_selection_changed.connect(self._on_browser_selection_changed)
        browser.lookup_word_requested.connect(self._on_browser_lookup)
        browser.audition_selection_requested.connect(
            lambda w: self.audition_requested.emit(w, f'选中词语：{w}')
        )

    def clear_selection(self) -> None:
        """静默清空本卡片内的文本选区，供跨片段选词或关闭划词条时调用。"""
        for browser in self._browsers:
            if isValid(browser):
                browser.clear_selection()
        if self.editor is not None and isValid(self.editor):
            cur = self.editor.textCursor()
            if cur.hasSelection():
                with QSignalBlocker(self.editor):
                    cur.clearSelection()
                    self.editor.setTextCursor(cur)

    def eventFilter(self, obj, event):
        if self.editor is not None and isValid(self.editor) and obj is self.editor.viewport():
            et = event.type()
            if et == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._editor_selecting = True
            elif (
                et in (QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick)
                and event.button() == Qt.MouseButton.LeftButton
            ):
                self._editor_selecting = False
                QTimer.singleShot(0, self, self._emit_editor_selection)
        return super().eventFilter(obj, event)

    def _make_selection_context(self, word: str, left_ctx: str = '', right_ctx: str = '') -> WordSelectionContext:
        base_text = self.manual_override if self.manual_override is not None else self.segment.text
        span = locate_selection_span(base_text, word, left_ctx, right_ctx)
        return WordSelectionContext(
            word=word,
            page=self.segment.page,
            seg_index=self.segment.seg_index,
            start=span[0] if span is not None else None,
            end=span[1] if span is not None else None,
            seg_text=base_text,
        )

    def _on_browser_selection_changed(self, word: str, left_ctx: str, right_ctx: str) -> None:
        if not word:
            self.word_selection_changed.emit(None)
            return
        self.word_selection_changed.emit(self._make_selection_context(word, left_ctx, right_ctx))

    def _on_browser_lookup(self, word: str, left_ctx: str, right_ctx: str) -> None:
        if word:
            self.word_lookup_requested.emit(self._make_selection_context(word, left_ctx, right_ctx))

    def _on_editor_selection_changed(self) -> None:
        if self._editor_selecting or bool(QApplication.mouseButtons() & Qt.MouseButton.LeftButton):
            return
        self._emit_editor_selection()

    def _emit_editor_selection(self) -> None:
        if self.editor is None or not isValid(self.editor):
            return
        word, left_ctx, right_ctx = cursor_selection_with_context(self.editor.textCursor(), self.editor.toPlainText())
        if not word:
            self.word_selection_changed.emit(None)
            return
        self.word_selection_changed.emit(self._make_selection_context(word, left_ctx, right_ctx))

    def _show_editor_context_menu(self, pos) -> None:
        if self.editor is None or not isValid(self.editor):
            return
        cur = self.editor.textCursor()
        word, left_ctx, right_ctx = cursor_selection_with_context(cur, self.editor.toPlainText())
        menu = RoundMenu(parent=self.editor)
        if word:
            short = word if len(word) <= 16 else word[:14] + '…'
            ctx = self._make_selection_context(word, left_ctx, right_ctx)
            menu.addAction(Action(
                FluentSystemIcon.VOICE,
                f'AI 推荐“{short}”的读法',
                triggered=lambda _=False, c=ctx: self.word_lookup_requested.emit(c),
            ))
            if self._can_audition:
                menu.addAction(Action(
                    FluentIcon.PLAY,
                    f'试听“{short}”',
                    triggered=lambda _=False, w=word: self.audition_requested.emit(w, f'选中词语：{w}'),
                ))
            menu.addSeparator()
        copy_act = Action(FluentIcon.COPY, '复制', triggered=self.editor.copy)
        copy_act.setEnabled(cur.hasSelection())
        menu.addAction(copy_act)
        menu.addAction(Action(FluentIcon.EDIT, '粘贴', triggered=self.editor.paste))
        menu.exec(self.editor.mapToGlobal(pos))

    def _toggle_inline_edit(self):
        self._editing_inline = not self._editing_inline
        self._build_body(self._view_mode if not self._editing_inline else 'edit', '')

    def _exit_inline_edit(self, selected_id: str):
        self._set_edit_draft(None)
        self._editing_inline = False
        self._build_body(self._view_mode, selected_id)

    def _save_edit(self):
        text = self.editor.toPlainText()
        self.manual_saved.emit(self.segment.page, self.segment.seg_index, text)

    def _track_edit_draft(self, saved_text: str):
        text = self.editor.toPlainText()
        self._set_edit_draft(text if text != saved_text else None)

    def _set_edit_draft(self, text: str | None):
        self._edit_draft = text
        self.edit_draft_changed.emit(self.segment.page, self.segment.seg_index, text)


class ScriptCanvas(QWidget):
    """中间讲稿审阅画布：统一 46px 顶栏、温润稿纸卡片与划词读法推荐条。"""

    suggestion_selected = Signal(str)
    audition_requested = Signal(str, str)
    manual_edit_saved = Signal(int, int, str)
    manual_edit_cleared = Signal(int, int)
    optimize_page_requested = Signal(int)
    view_error_requested = Signal(int)
    word_lookup_requested = Signal(object)

    def __init__(self, *, can_audition: bool = True, parent=None):
        super().__init__(parent)
        self.setObjectName('aiStudioCanvas')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._can_audition = can_audition
        self._session: StudioSession | None = None
        self._view_mode = 'inline'
        self._selected_suggestion_id = ''
        self._active_word_ctx: WordSelectionContext | None = None
        self._busy = False
        self._segment_cards: dict[int, _SegmentCard] = {}
        self._rendered_page: int | None = None
        self._edit_drafts: dict[tuple[int, int], str] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 统一 46px 顶栏（与左右栏完全齐平，左右边距与正文卡片保持 18px 对齐）
        header_host = QWidget(self)
        header_host.setFixedHeight(PANEL_HEADER_HEIGHT)
        top = QHBoxLayout(header_host)
        top.setContentsMargins(18, 0, 18, 0)
        top.setSpacing(8)

        self.page_title = StrongBodyLabel('第 1 页', header_host)
        self.page_title.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        top.addWidget(self.page_title)
        self.page_subtitle = ElidedCaptionLabel('', header_host)
        top.addWidget(self.page_subtitle, 1)

        self.view_switch = SubtleChoiceGroup(header_host, compact=True, equal_width=True)
        self.view_switch.addItem('inline', '审阅', lambda: self.set_view_mode('inline'))
        self.view_switch.addItem('split', '对照', lambda: self.set_view_mode('split'))
        self.view_switch.addItem('edit', '编辑', lambda: self.set_view_mode('edit'))
        self.view_switch.setCurrentItem('inline')
        top.addWidget(self.view_switch)
        root.addWidget(header_host)
        root.addWidget(make_divider(self))

        # 顶部页面级提示区（仅用于错误/规则过期提示，绝不因划词弹出而顶动正文）
        self.banners_host = QWidget(self)
        banners_lay = QVBoxLayout(self.banners_host)
        banners_lay.setContentsMargins(20, 12, 20, 0)
        banners_lay.setSpacing(8)

        self.error_banner = QWidget(self.banners_host)
        self.error_banner.setObjectName('aiStudioErrorBanner')
        self.error_banner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        err_layout = QHBoxLayout(self.error_banner)
        err_layout.setContentsMargins(14, 9, 12, 9)
        err_layout.setSpacing(8)
        self.error_label = BodyLabel('', self.error_banner)
        self.error_label.setWordWrap(True)
        err_layout.addWidget(self.error_label, 1)
        self.error_detail_btn = PushButton('查看详情', self.error_banner)
        self.error_detail_btn.setFixedHeight(28)
        self.error_detail_btn.clicked.connect(self._emit_view_error)
        err_layout.addWidget(self.error_detail_btn)
        self.error_retry_btn = PrimaryPushButton('重试本页', self.error_banner)
        self.error_retry_btn.setFixedHeight(28)
        self.error_retry_btn.clicked.connect(self._emit_optimize_page)
        err_layout.addWidget(self.error_retry_btn)
        self.error_banner.hide()
        banners_lay.addWidget(self.error_banner)

        self.stale_banner = QWidget(self.banners_host)
        self.stale_banner.setObjectName('aiStudioStaleBanner')
        self.stale_banner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        stale_layout = QHBoxLayout(self.stale_banner)
        stale_layout.setContentsMargins(14, 9, 12, 9)
        stale_layout.setSpacing(8)
        self.stale_label = CaptionLabel('本页相关读法规则已更新，可重新生成建议（手动编辑内容会被保留）。', self.stale_banner)
        self.stale_label.setWordWrap(True)
        stale_layout.addWidget(self.stale_label, 1)
        self.stale_refresh_btn = PushButton('更新本页', self.stale_banner)
        self.stale_refresh_btn.setFixedHeight(28)
        self.stale_refresh_btn.clicked.connect(self._emit_optimize_page)
        stale_layout.addWidget(self.stale_refresh_btn)
        self.stale_banner.hide()
        banners_lay.addWidget(self.stale_banner)

        self.banners_host.hide()
        root.addWidget(self.banners_host)

        # 主滚动区：滚动条紧贴画布右沿，内部留出舒适稿纸留白
        self.scroll = ScrollArea(self)
        configure_reading_scroll(self.scroll)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet('QScrollArea { background: transparent; border: none; }')
        self.scroll.viewport().setAutoFillBackground(False)

        self.container = QWidget()
        self.container.setObjectName('aiStudioCanvasContainer')
        self.container.setStyleSheet('QWidget#aiStudioCanvasContainer { background: transparent; }')
        self.cards_layout = QVBoxLayout(self.container)
        self.cards_layout.setContentsMargins(18, 16, 18, 18)
        self.cards_layout.setSpacing(12)
        self.scroll.setWidget(self.container)
        root.addWidget(self.scroll, 1)

        # 固定高度底部划词操作坞：位于正文下方，选中/取消词语时正文零抖动，不与鼠标划选打架
        root.addWidget(make_divider(self))
        self.selection_dock = QWidget(self)
        self.selection_dock.setObjectName('aiStudioSelectionDock')
        self.selection_dock.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.selection_dock.setFixedHeight(38)
        dock_lay = QVBoxLayout(self.selection_dock)
        dock_lay.setContentsMargins(0, 0, 0, 0)
        dock_lay.setSpacing(0)

        self.selection_hint_bar = QWidget(self.selection_dock)
        hint_row = QHBoxLayout(self.selection_hint_bar)
        hint_row.setContentsMargins(18, 0, 18, 0)
        hint_row.setSpacing(6)
        self.selection_hint_label = ElidedCaptionLabel(
            '划选词语可推荐读法，点击修订可定位右侧建议',
            self.selection_hint_bar,
        )
        hint_row.addWidget(self.selection_hint_label, 1)
        dock_lay.addWidget(self.selection_hint_bar)

        self.selection_bar = QWidget(self.selection_dock)
        self.selection_bar.setObjectName('aiStudioSelectionBar')
        self.selection_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        sel_row = QHBoxLayout(self.selection_bar)
        sel_row.setContentsMargins(18, 0, 12, 0)
        sel_row.setSpacing(8)
        self.selection_dot = QFrame(self.selection_bar)
        self.selection_dot.setFixedSize(6, 6)
        sel_row.addWidget(self.selection_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.selection_label = ElidedCaptionLabel('', self.selection_bar)
        sel_row.addWidget(self.selection_label, 1)
        self.selection_lookup_btn = QPushButton('AI 推荐读法', self.selection_bar)
        self.selection_lookup_btn.setFixedHeight(27)
        style_accent_soft_button(self.selection_lookup_btn)
        self.selection_lookup_btn.clicked.connect(self._emit_active_word_lookup)
        sel_row.addWidget(self.selection_lookup_btn)
        self.selection_audition_btn = QPushButton('试听', self.selection_bar)
        self.selection_audition_btn.setFixedHeight(27)
        style_micro_action_button(self.selection_audition_btn, muted=False, icon=FluentIcon.PLAY)
        self.selection_audition_btn.clicked.connect(self._emit_active_word_audition)
        self.selection_audition_btn.setVisible(self._can_audition)
        sel_row.addWidget(self.selection_audition_btn)
        sel_close = TransparentToolButton(FluentIcon.CLOSE, self.selection_bar)
        sel_close.setFixedSize(24, 24)
        sel_close.setIconSize(QSize(11, 11))
        sel_close.setToolTip('清除选中词语')
        sel_close.clicked.connect(self.clear_word_selection)
        sel_row.addWidget(sel_close)
        self.selection_bar.hide()
        dock_lay.addWidget(self.selection_bar)
        root.addWidget(self.selection_dock)

        self._style_surface_and_banners()
        bind_theme_refresh(self, lambda obj: obj._on_theme_changed())

    def _sync_banners_visibility(self) -> None:
        any_visible = (
            not self.error_banner.isHidden()
            or not self.stale_banner.isHidden()
        )
        if any_visible:
            self.banners_host.show()
        else:
            hide_without_focus_jump(self.banners_host)

    def _style_surface_and_banners(self):
        p = studio_palette()
        self.setStyleSheet(f'QWidget#aiStudioCanvas {{ background: {p["canvas_bg"]}; }}')
        self.page_title.setStyleSheet(
            f'QLabel {{ color: {p["text"]}; font-size: 14.5px; font-weight: 600; background: transparent; }}'
        )
        self.page_subtitle.setStyleSheet(
            f'QLabel {{ color: {p["muted"]}; font-size: 12px; background: transparent; }}'
        )
        self.error_banner.setStyleSheet(
            f'QWidget#aiStudioErrorBanner {{ background: {p["error_bg"]}; border-radius: 8px; }}'
            f'QLabel {{ color: {p["error_fg"]}; background: transparent; }}'
        )
        self.stale_banner.setStyleSheet(
            f'QWidget#aiStudioStaleBanner {{ background: {p["warn_bg"]}; border-radius: 8px; }}'
            f'QLabel {{ color: {p["warn_fg"]}; background: transparent; }}'
        )
        self.selection_dock.setStyleSheet(
            f'QWidget#aiStudioSelectionDock {{ background: {p["canvas_bg"]}; }}'
        )
        self.selection_hint_label.setStyleSheet(
            f'QLabel {{ color: {p["muted"]}; font-size: 12px; background: transparent; }}'
        )
        self.selection_bar.setStyleSheet(
            'QWidget#aiStudioSelectionBar { background: transparent; }'
        )
        self.selection_dot.setStyleSheet(
            f'QFrame {{ background: {p["accent"]}; border: none; border-radius: 3px; }}'
        )
        self.selection_label.setStyleSheet(
            f'QLabel {{ color: {p["text"]}; font-size: 12.5px; font-weight: 600; background: transparent; }}'
        )

    def _on_theme_changed(self, *_):
        self._style_surface_and_banners()
        self.refresh(preserve_selection=True)

    def set_view_mode(self, mode: str) -> None:
        if mode not in ('inline', 'split', 'edit') or mode == self._view_mode:
            return
        self._view_mode = mode
        with QSignalBlocker(self.view_switch):
            self.view_switch.setCurrentItem(mode)
        self.refresh()

    def set_selected_suggestion(
        self,
        sug_id: str,
        *,
        ensure_visible: bool = True,
        refresh: bool = True,
    ) -> None:
        changed = self._selected_suggestion_id != sug_id
        self._selected_suggestion_id = sug_id
        if refresh and (changed or (self._session is not None and self._session.current_page != self._rendered_page)):
            self.refresh()
        if ensure_visible and self._session is not None and sug_id:
            sug = self._session.find_suggestion(sug_id)
            if sug is not None and sug.page == self._session.current_page:
                card = self._segment_cards.get(sug.seg_index)
                if card is not None:
                    scroll_widget_into_view(self.scroll, card)

    def bind(self, session: StudioSession) -> None:
        self._session = session
        self._rendered_page = None
        self.refresh()

    def first_edit_draft(self) -> tuple[int, int] | None:
        return next(iter(self._edit_drafts), None)

    def set_edit_draft(self, page: int, seg_index: int, text: str | None):
        key = (page, seg_index)
        if text is None:
            self._edit_drafts.pop(key, None)
        else:
            self._edit_drafts[key] = text

    def focus_edit_draft(self, seg_index: int):
        self.set_view_mode('edit')
        card = self._segment_cards.get(seg_index)
        if card is not None and card.editor is not None:
            scroll_widget_into_view(self.scroll, card)
            card.editor.setFocus()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.error_retry_btn.setEnabled(not busy)
        self.stale_refresh_btn.setEnabled(not busy)
        self.selection_lookup_btn.setEnabled(not busy)

    def clear_word_selection(self, *, clear_cards: bool = True) -> None:
        self._active_word_ctx = None
        hide_without_focus_jump(self.selection_bar)
        self.selection_hint_bar.show()
        if clear_cards:
            for card in self._segment_cards.values():
                if isValid(card):
                    card.clear_selection()

    def _on_word_selection_changed(self, ctx: WordSelectionContext | None) -> None:
        if ctx is None or not ctx.word:
            self.clear_word_selection(clear_cards=False)
            return
        for seg_idx, card in self._segment_cards.items():
            if seg_idx != ctx.seg_index and isValid(card):
                card.clear_selection()
        self._active_word_ctx = ctx
        short = ctx.word if len(ctx.word) <= 22 else ctx.word[:20] + '…'
        self.selection_label.set_full_text(f'已选中「{short}」')
        self.selection_lookup_btn.setEnabled(not self._busy)
        self.selection_hint_bar.hide()
        self.selection_bar.show()

    def _emit_active_word_lookup(self) -> None:
        if self._active_word_ctx is not None and not self._busy:
            self.word_lookup_requested.emit(self._active_word_ctx)

    def _emit_active_word_audition(self) -> None:
        if self._active_word_ctx is not None and self._can_audition:
            w = self._active_word_ctx.word
            self.audition_requested.emit(w, f'选中词语：{w}')

    def refresh(self, *, preserve_selection: bool = False, reset_to_top: bool | None = None) -> None:
        session = self._session
        if session is None:
            return
        page = session.current_page
        slide = session.document.slides.get(page)
        state = session.pages.get(page)
        if slide is None or state is None:
            return

        page_changed = (page != self._rendered_page)
        should_reset = page_changed if reset_to_top is None else reset_to_top

        self.page_title.setText(f'第 {page} 页')
        if slide.is_empty:
            self.page_subtitle.set_full_text('无讲稿内容')
        else:
            parts = [f'{len(slide.segments)} 段']
            if state.pending_count:
                parts.append(f'待确认 {state.pending_count}')
            elif state.accepted_count:
                parts.append(f'已采用 {state.accepted_count}')
            else:
                parts.append(f'{slide.char_count} 字')
            if state.manual_segments:
                parts.append(f'手动编辑 {len(state.manual_segments)}')
            self.page_subtitle.set_full_text(' · '.join(parts))

        if state.run_status == 'error':
            self.error_label.setText(f'本页处理失败：{state.error_message}')
            self.error_detail_btn.setVisible(bool(state.error_detail))
            self.error_banner.show()
        else:
            hide_without_focus_jump(self.error_banner)

        if state.stale and state.run_status != 'error':
            self.stale_banner.show()
        else:
            hide_without_focus_jump(self.stale_banner)
        self._sync_banners_visibility()

        if not preserve_selection:
            self.clear_word_selection(clear_cards=False)

        with preserve_scroll(self.scroll, reset_to_top=should_reset):
            self._populate_cards(page, slide, state)
        self._rendered_page = page

    def _populate_cards(self, page: int, slide, state) -> None:
        # 彻底清空并重建当前页分段卡片，末尾留白弹簧
        self._segment_cards.clear()
        clear_layout(self.cards_layout)

        p = studio_palette()
        if slide.is_empty:
            empty = CaptionLabel('本页没有可优化的讲稿文字，请在左侧选择其他页面。', self.container)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setMinimumHeight(200)
            empty.setStyleSheet(f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 13px; }}')
            self.cards_layout.addWidget(empty)
            self.cards_layout.addStretch(1)
            return

        for seg in slide.segments:
            card = _SegmentCard(
                seg,
                state.suggestions_for_segment(seg.seg_index),
                state.manual_segments.get(seg.seg_index),
                view_mode=self._view_mode,
                selected_id=self._selected_suggestion_id,
                can_audition=self._can_audition,
                edit_draft=self._edit_drafts.get((page, seg.seg_index)),
                parent=self.container,
            )
            card.suggestion_clicked.connect(self.suggestion_selected)
            card.audition_requested.connect(self.audition_requested)
            card.manual_saved.connect(self.manual_edit_saved)
            card.manual_cleared.connect(self.manual_edit_cleared)
            card.edit_draft_changed.connect(self.set_edit_draft)
            card.word_selection_changed.connect(self._on_word_selection_changed)
            card.word_lookup_requested.connect(self.word_lookup_requested)
            self.cards_layout.addWidget(card)
            self._segment_cards[seg.seg_index] = card

        self.cards_layout.addStretch(1)

    def _emit_optimize_page(self):
        if self._session is not None:
            self.optimize_page_requested.emit(self._session.current_page)

    def _emit_view_error(self):
        if self._session is not None:
            self.view_error_requested.emit(self._session.current_page)
