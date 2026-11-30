"""右栏上下文检查器：修改建议、AI 处理过程与选词读法/词典规则。"""

from __future__ import annotations

import time

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QFont, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    ComboBox,
    FluentIcon,
    IndeterminateProgressBar,
    LineEdit,
    PlainTextEdit,
    ProgressBar,
    ScrollArea,
    StrongBodyLabel,
)

from app.ai_studio.lexicon import (
    EffectiveRule,
    LexiconRule,
    ResolvedLexicon,
    term_occurrence_summary,
)
from app.ai_studio.model import (
    EditSuggestion,
    ReadingOption,
    StudioSession,
    WordReadingResult,
    build_audition_snippet,
)
from ui import theme
from ui.dialogs.ai_studio.canvas import WordSelectionContext
from ui.dialogs.ai_studio.widgets import (
    CATEGORY_LABELS,
    PANEL_HEADER_HEIGHT,
    STATUS_LABELS,
    AutoHeightBrowser,
    CompactCheckBox,
    GroupedListCard,
    GroupedRow,
    InlineChipButton,
    RuleMappingView,
    StatusPill,
    StudioCard,
    SubtleChoiceGroup,
    UnderlineTabBar,
    bind_theme_refresh,
    clear_layout,
    fit_combo_width,
    hide_without_focus_jump,
    make_divider,
    make_muted_section_title,
    preserve_scroll,
    render_suggestion_diff_html,
    scroll_widget_into_view,
    studio_palette,
    style_accent_soft_button,
    style_accept_button,
    style_ghost_button,
    style_micro_action_button,
    style_outline_button,
    style_studio_text_edit,
)
from ui.scrolling import configure_reading_scroll


class _SuggestionCard(StudioCard):
    """单条修改建议卡：清晰对比、温和语义动作与干净层次。"""

    selected = Signal(str)
    status_changed = Signal(str, str)
    replacement_edited = Signal(str, str)
    similar_requested = Signal(str, str)
    save_to_lexicon_requested = Signal(str)
    audition_requested = Signal(str, str)

    def __init__(
        self,
        sug: EditSuggestion,
        *,
        show_page_prefix: bool,
        similar_count: int,
        is_selected: bool,
        can_audition: bool,
        audition_sentence: str,
        parent=None,
    ):
        super().__init__(
            parent,
            radius=8,
            strip_tone=sug.status,
            selected=is_selected,
            elevated=True,
            interactive=True,
        )
        self.sug = sug

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(7)

        # 行 1：克制的元数据（类别 · 位置）+ 仅非待审时展示状态标签
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        cat_label = CATEGORY_LABELS.get(sug.category, '建议')
        loc_text = f'第 {sug.page} 页 · 片段 {sug.seg_index + 1}' if show_page_prefix else f'片段 {sug.seg_index + 1}'
        meta = make_muted_section_title(f'{cat_label} · {loc_text}', self)
        top.addWidget(meta)
        top.addStretch()
        if sug.status != 'pending':
            tone = 'accepted' if sug.status == 'accepted' else 'neutral'
            top.addWidget(StatusPill(STATUS_LABELS[sug.status], tone, self))
        layout.addLayout(top)

        # 行 2：绝对主角——无边框轻凹槽包裹的 原文 → 替换 对比视图（微调上下留白抵消 QTextDocument 行尾余量）
        p = studio_palette()
        diff_well = QFrame(self)
        diff_well.setObjectName('sugDiffWell')
        diff_well.setStyleSheet(
            f'QFrame#sugDiffWell {{ background: {p["inset_bg"]};'
            ' border: none; border-radius: 6px; }'
        )
        dw_lay = QVBoxLayout(diff_well)
        dw_lay.setContentsMargins(10, 7, 10, 5)
        dw_lay.setSpacing(0)
        self.diff_view = AutoHeightBrowser(diff_well, min_height=18)
        self.diff_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.diff_view.set_html_content(render_suggestion_diff_html(sug))
        self.diff_view.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        dw_lay.addWidget(self.diff_view)
        layout.addWidget(diff_well)

        # 行 3：理由说明
        if sug.reason:
            reason_label = CaptionLabel(sug.reason, self)
            reason_label.setWordWrap(True)
            reason_label.setStyleSheet(
                f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 12px; }}'
            )
            layout.addWidget(reason_label)

        # 内联改写输入框（按需展开）
        self.edit_box = QWidget(self)
        edit_row = QHBoxLayout(self.edit_box)
        edit_row.setContentsMargins(0, 2, 0, 2)
        edit_row.setSpacing(6)
        self.edit_input = LineEdit(self.edit_box)
        self.edit_input.setMinimumWidth(0)
        self.edit_input.setFixedHeight(30)
        self.edit_input.setText(sug.replacement)
        self.edit_input.setPlaceholderText('输入新的替换文字')
        self.edit_input.returnPressed.connect(self._commit_edit)
        edit_row.addWidget(self.edit_input, 1)
        ok_btn = QPushButton('确定', self.edit_box)
        ok_btn.setFixedHeight(30)
        style_accept_button(ok_btn)
        ok_btn.clicked.connect(self._commit_edit)
        edit_row.addWidget(ok_btn)
        cancel_btn = QPushButton('取消', self.edit_box)
        cancel_btn.setFixedHeight(30)
        style_ghost_button(cancel_btn, muted=True, compact=True)
        cancel_btn.clicked.connect(self._close_edit)
        edit_row.addWidget(cancel_btn)
        self.edit_box.hide()
        layout.addWidget(self.edit_box)

        # 行 4：基线统一、清爽克制的一行操作区
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 2, 0, 0)
        actions.setSpacing(4)
        if sug.status != 'accepted':
            accept_btn = QPushButton('采用', self)
            accept_btn.setFixedHeight(26)
            style_accept_button(accept_btn)
            accept_btn.clicked.connect(lambda: self.status_changed.emit(sug.id, 'accepted'))
            actions.addWidget(accept_btn)
        else:
            undo_accept_btn = QPushButton('撤回', self)
            undo_accept_btn.setFixedHeight(26)
            style_outline_button(undo_accept_btn)
            undo_accept_btn.clicked.connect(lambda: self.status_changed.emit(sug.id, 'pending'))
            actions.addWidget(undo_accept_btn)

        if sug.status != 'rejected':
            reject_btn = QPushButton('忽略', self)
            reject_btn.setFixedHeight(26)
            style_ghost_button(reject_btn)
            reject_btn.clicked.connect(lambda: self.status_changed.emit(sug.id, 'rejected'))
            actions.addWidget(reject_btn)
        else:
            restore_btn = QPushButton('恢复', self)
            restore_btn.setFixedHeight(26)
            style_outline_button(restore_btn)
            restore_btn.clicked.connect(lambda: self.status_changed.emit(sug.id, 'pending'))
            actions.addWidget(restore_btn)

        edit_btn = QPushButton('改写', self)
        edit_btn.setFixedHeight(26)
        style_ghost_button(edit_btn, muted=True)
        edit_btn.clicked.connect(self._open_edit)
        actions.addWidget(edit_btn)

        actions.addStretch()

        if can_audition and audition_sentence:
            play_btn = QPushButton('', self)
            play_btn.setFixedSize(24, 24)
            play_btn.setToolTip('试听应用此建议后的句子')
            style_micro_action_button(play_btn, muted=True, icon=FluentIcon.PLAY)
            play_btn.clicked.connect(
                lambda: self.audition_requested.emit(audition_sentence, f'试听建议：{sug.replacement[:12]}')
            )
            actions.addWidget(play_btn)

        # 无全稿同类项时，直接把“存入词典”放同行末尾，保持 3 行利落卡片
        if sug.term_key and similar_count <= 1:
            save_lex = QPushButton('存入词典', self)
            save_lex.setFixedHeight(24)
            style_ghost_button(save_lex, muted=True, compact=True)
            save_lex.setToolTip('将此替换规则存入个人词典以便后续复用')
            save_lex.clicked.connect(lambda: self.save_to_lexicon_requested.emit(sug.id))
            actions.addWidget(save_lex)

        layout.addLayout(actions)

        # 行 5：仅全稿存在多处同类项时，用胶囊计数 + 细线区隔出整洁的批量联动条
        if sug.term_key and similar_count > 1:
            layout.addWidget(make_divider(self))
            secondary = QHBoxLayout()
            secondary.setContentsMargins(0, 1, 0, 0)
            secondary.setSpacing(4)
            secondary.addWidget(StatusPill(f'全稿 {similar_count} 处', 'neutral', self))

            all_accept = QPushButton('全部采用', self)
            all_accept.setFixedHeight(24)
            style_ghost_button(all_accept, compact=True)
            all_accept.clicked.connect(lambda: self.similar_requested.emit(sug.id, 'accepted'))
            secondary.addWidget(all_accept)

            all_reject = QPushButton('全部忽略', self)
            all_reject.setFixedHeight(24)
            style_ghost_button(all_reject, muted=True, compact=True)
            all_reject.clicked.connect(lambda: self.similar_requested.emit(sug.id, 'rejected'))
            secondary.addWidget(all_reject)

            secondary.addStretch()

            save_lex = QPushButton('存入词典', self)
            save_lex.setFixedHeight(24)
            style_ghost_button(save_lex, muted=True, compact=True)
            save_lex.clicked.connect(lambda: self.save_to_lexicon_requested.emit(sug.id))
            secondary.addWidget(save_lex)
            layout.addLayout(secondary)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        self.selected.emit(self.sug.id)

    def _open_edit(self):
        self.edit_input.setText(self.sug.replacement)
        self.edit_box.show()
        self.edit_input.setFocus()
        self.edit_input.selectAll()

    def _close_edit(self):
        hide_without_focus_jump(self.edit_box)

    def _commit_edit(self):
        text = self.edit_input.text()
        hide_without_focus_jump(self.edit_box)
        self.replacement_edited.emit(self.sug.id, text)


def _is_option_active(option: ReadingOption, existing: EffectiveRule | None) -> bool:
    if existing is None:
        return False
    if option.keep_original:
        return existing.rule.action == 'keep'
    return existing.rule.action == 'replace' and existing.rule.target == option.text


class _ReadingOptionCard(StudioCard):
    """单条 AI 推荐读法卡片：内容优先、风格与状态居右、主次操作分明。"""

    audition_requested = Signal(str, str)
    apply_single_requested = Signal(object)
    apply_deck_requested = Signal(object)
    save_personal_requested = Signal(object)

    def __init__(
        self,
        word: str,
        option: ReadingOption,
        *,
        is_active: bool,
        can_apply_single: bool,
        can_audition: bool,
        audition_text: str,
        busy: bool = False,
        parent=None,
    ):
        tone = 'accepted' if is_active else ('neutral' if option.keep_original else 'info')
        super().__init__(parent, radius=8, strip_tone=tone, selected=is_active, elevated=True)
        self.word = word
        self.option = option

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(5)
        p = studio_palette()

        # 行 1：读法主文本居左突出，风格与生效标签顶对齐居右
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        title = StrongBodyLabel(option.text, self)
        title.setWordWrap(True)
        title.setMinimumWidth(0)
        title.setStyleSheet(
            f'QLabel {{ color: {p["text"]}; font-size: 14.5px; font-weight: 600; background: transparent; }}'
        )
        top.addWidget(title, 1)

        pills = QHBoxLayout()
        pills.setContentsMargins(0, 0, 0, 0)
        pills.setSpacing(4)
        if option.style:
            pills.addWidget(StatusPill(
                option.style,
                'neutral' if option.keep_original else 'info',
                self,
            ))
        if is_active:
            pills.addWidget(StatusPill('已生效', 'accepted', self))
        top.addLayout(pills)
        top.setAlignment(pills, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top)

        # 行 2：读法说明
        if option.note:
            note_lbl = CaptionLabel(option.note, self)
            note_lbl.setWordWrap(True)
            note_lbl.setMinimumWidth(0)
            note_lbl.setStyleSheet(
                f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 12px; }}'
            )
            layout.addWidget(note_lbl)

        # 行 3：左侧主应用动作 + 右侧试听/存入词典（与建议卡/规则行空间位置保持一致）
        row = QHBoxLayout()
        row.setContentsMargins(0, 3, 0, 0)
        row.setSpacing(5)

        if option.keep_original:
            deck_btn = QPushButton('全稿保留', self)
            deck_btn.setToolTip('写入本文稿保留规则，并忽略全稿针对该词的已有改写建议')
        else:
            deck_btn = QPushButton('全稿套用', self)
            deck_btn.setToolTip('同步替换全稿所有命中位置，并记入本文稿规则')
        deck_btn.setFixedHeight(26)
        deck_btn.setEnabled(not busy)
        style_accept_button(deck_btn)
        deck_btn.clicked.connect(lambda: self.apply_deck_requested.emit(self.option))
        row.addWidget(deck_btn)

        if can_apply_single and not option.keep_original:
            single_btn = QPushButton('仅改此处', self)
            single_btn.setFixedHeight(26)
            single_btn.setEnabled(not busy)
            single_btn.setToolTip('仅替换刚才选中的这一处，不影响其他页')
            style_outline_button(single_btn)
            single_btn.clicked.connect(lambda: self.apply_single_requested.emit(self.option))
            row.addWidget(single_btn)

        row.addStretch()

        if can_audition and audition_text.strip():
            play_btn = QPushButton('', self)
            play_btn.setFixedSize(24, 24)
            play_btn.setToolTip(f'语境试听：{audition_text}')
            style_micro_action_button(play_btn, muted=False, icon=FluentIcon.PLAY)
            play_btn.clicked.connect(
                lambda: self.audition_requested.emit(audition_text, f'读法：{option.text}')
            )
            row.addWidget(play_btn)

        save_btn = QPushButton('存入词典', self)
        save_btn.setFixedHeight(24)
        save_btn.setEnabled(not busy)
        save_btn.setToolTip('保存到个人词典，后续其他讲稿也可复用')
        style_ghost_button(save_btn, muted=True, compact=True)
        save_btn.clicked.connect(lambda: self.save_personal_requested.emit(self.option))
        row.addWidget(save_btn)
        layout.addLayout(row)


class _DeckRuleRow(GroupedRow):
    """本文稿规则分组列表单行：左侧勾选导轨 + 右侧内容优先排布与规整底部元信息条。"""

    toggled = Signal(str, bool)
    save_personal_requested = Signal(object)
    removed = Signal(str)

    def __init__(
        self,
        rule: LexiconRule,
        *,
        is_first: bool,
        is_last: bool,
        parent=None,
    ):
        super().__init__(
            parent,
            show_top_divider=not is_first,
            divider_inset=12,
            is_first=is_first,
            is_last=is_last,
            dimmed=not rule.enabled,
            interactive=True,
        )
        self.rule = rule
        p = studio_palette()

        outer = QHBoxLayout(self)
        outer.setContentsMargins(12, 10, 10, 9)
        outer.setSpacing(8)

        # 左轨：16×16 勾选框（位于 20×20 盒内，顶部对齐首行读法正文）
        self.cb = CompactCheckBox(self)
        self.cb.setChecked(rule.enabled)
        self.cb.stateChanged.connect(
            lambda s, rid=rule.id: self.toggled.emit(rid, s == Qt.CheckState.Checked.value)
        )
        outer.addWidget(self.cb, 0, Qt.AlignmentFlag.AlignTop)

        # 右栏：严格左对齐的内容列（正文 → 可选备注 → 类型标签与次级操作）
        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(3)

        self.mapping = RuleMappingView(
            rule.source,
            rule.target,
            action=rule.action,
            enabled=rule.enabled,
            font_size=13.5,
            parent=self,
        )
        self.cb.set_anchor(self.mapping.source_label)
        content.addWidget(self.mapping)

        if rule.note:
            note_lbl = CaptionLabel(rule.note, self)
            note_lbl.setWordWrap(True)
            note_lbl.setMinimumWidth(0)
            note_lbl.setStyleSheet(
                f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 11.5px; }}'
            )
            content.addWidget(note_lbl)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 3, 0, 0)
        footer.setSpacing(5)
        pill_text = '替换' if rule.action == 'replace' else '保留'
        pill_tone = ('info' if rule.action == 'replace' else 'accepted') if rule.enabled else 'neutral'
        footer.addWidget(StatusPill(pill_text, pill_tone, self))
        if not rule.enabled:
            off_lbl = CaptionLabel('已停用', self)
            off_lbl.setStyleSheet(
                f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 11px; }}'
            )
            footer.addWidget(off_lbl)
        footer.addStretch()

        save_btn = QPushButton('存入词典', self)
        save_btn.setFixedHeight(22)
        save_btn.setToolTip('保存到个人词典，后续其他讲稿也可复用')
        style_ghost_button(save_btn, muted=True, compact=True)
        save_btn.clicked.connect(lambda _=False, r=rule: self.save_personal_requested.emit(r))
        footer.addWidget(save_btn)

        del_btn = QPushButton('', self)
        del_btn.setFixedSize(22, 22)
        del_btn.setToolTip('删除规则')
        style_micro_action_button(del_btn, muted=True, icon=FluentIcon.DELETE, icon_px=12)
        del_btn.clicked.connect(lambda _=False, rid=rule.id: self.removed.emit(rid))
        footer.addWidget(del_btn)
        content.addLayout(footer)

        outer.addLayout(content, 1)


class StudioInspector(QWidget):
    """右侧三页检查器：统一 46px 极简下划线页签（建议 / 过程 / 读法）。"""

    suggestion_selected = Signal(str)
    suggestion_status_changed = Signal(str, str)
    suggestion_edited = Signal(str, str)
    similar_status_requested = Signal(str, str)
    save_suggestion_to_lexicon = Signal(str)
    bulk_status_requested = Signal(str, str)  # (scope: 'page'|'all', status: 'accepted'|'rejected')
    audition_requested = Signal(str, str)

    word_lookup_requested = Signal(str, bool)  # (word, bypass_cache)
    reading_apply_single = Signal(object, object)  # (WordSelectionContext, ReadingOption)
    reading_apply_deck = Signal(str, object, str)  # (word, ReadingOption, meaning)
    reading_save_personal = Signal(str, object, str)  # (word, ReadingOption, meaning)

    apply_lexicon_requested = Signal()
    open_lexicon_dialog_requested = Signal()
    deck_rule_added = Signal(object)
    deck_rule_toggled = Signal(str, bool)
    deck_rule_removed = Signal(str)
    deck_rule_save_personal = Signal(object)
    jump_to_page = Signal(int)
    view_last_error_requested = Signal()

    def __init__(self, *, can_audition: bool = True, parent=None):
        super().__init__(parent)
        self.setObjectName('aiStudioInspector')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumWidth(280)
        self._can_audition = can_audition
        self._session: StudioSession | None = None
        self._resolved: ResolvedLexicon | None = None
        self._sug_scope = 'page'
        self._selected_id = ''
        self._sug_cards: dict[str, _SuggestionCard] = {}
        self._rendered_sug_page: int | None = None
        self._rendered_sug_scope = 'page'
        self._busy = False

        # 选词推荐读法状态
        self._lookup_ctx: WordSelectionContext | None = None
        self._lookup_loading = False
        self._lookup_error = ''
        self._reading_result: WordReadingResult | None = None

        # 实时过程与思考状态
        self._model_name = ''
        self._elapsed = 0
        self._phase = 'idle'  # idle | connecting | connected | reasoning | generating | done
        self._reasoning_chars = 0
        self._content_chars = 0
        self._current_trace_title = ''
        self._trace_header_written = False
        self._user_toggled_thinking = False
        self._thinking_expanded = False
        self._last_error_detail = ''

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 统一 46px 顶栏：等宽居中占满的下划线标签页，底线与三栏基准线完全贯通
        header_host = QWidget(self)
        header_host.setFixedHeight(PANEL_HEADER_HEIGHT)
        hh = QHBoxLayout(header_host)
        hh.setContentsMargins(8, 0, 8, 0)
        hh.setSpacing(0)
        self.tabs = UnderlineTabBar(header_host, height=PANEL_HEADER_HEIGHT, font_px=13, item_spacing=2, expand=True)
        self.tabs.addItem('suggestions', '建议', lambda: self.show_tab('suggestions'))
        self.tabs.addItem('process', '过程', lambda: self.show_tab('process'))
        self.tabs.addItem('readings', '读法', lambda: self.show_tab('readings'))
        self.tabs.setCurrentItem('suggestions')
        hh.addWidget(self.tabs, 1)
        root.addWidget(header_host)
        root.addWidget(make_divider(self))

        body_host = QWidget(self)
        body_lay = QVBoxLayout(body_host)
        body_lay.setContentsMargins(12, 10, 0, 8)
        body_lay.setSpacing(8)
        self.stack = QStackedWidget(body_host)
        body_lay.addWidget(self.stack, 1)
        root.addWidget(body_host, 1)

        self._build_suggestions_tab()
        self._build_process_tab()
        self._build_readings_tab()

        self._apply_surface()
        bind_theme_refresh(self, lambda obj: obj._on_theme_changed())

    def _on_theme_changed(self):
        self._apply_surface()
        self._rebuild_suggestions()
        self._rebuild_readings()

    def _apply_surface(self):
        p = studio_palette()
        self.setStyleSheet(
            f'QWidget#aiStudioInspector {{ background: {p["rail_bg"]};'
            ' border-top-right-radius: 9px; border-bottom-right-radius: 9px; }}'
        )
        muted_css = f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 12px; }}'
        self.sug_pending_label.setStyleSheet(muted_css)
        self.proc_meta.setStyleSheet(muted_css)
        self.think_hint.setStyleSheet(muted_css)
        self.lookup_desc.setStyleSheet(muted_css)

    # ---- Tab 1: 建议 ----

    def _build_suggestions_tab(self):
        page = QWidget(self.stack)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        scope_bar = QHBoxLayout()
        scope_bar.setContentsMargins(0, 0, 14, 0)
        scope_bar.setSpacing(0)
        self.sug_scope_switch = SubtleChoiceGroup(page, compact=True, expand=True, equal_width=True)
        self.sug_scope_switch.addItem('page', '当前页', lambda: self._set_sug_scope('page'))
        self.sug_scope_switch.addItem('all', '全稿待确认', lambda: self._set_sug_scope('all'))
        self.sug_scope_switch.setCurrentItem('page')
        scope_bar.addWidget(self.sug_scope_switch)
        layout.addLayout(scope_bar)

        self.sug_bulk_bar = QWidget(page)
        self.sug_bulk_bar.setObjectName('aiStudioSugBulkBar')
        self.sug_bulk_bar.setStyleSheet('QWidget#aiStudioSugBulkBar { background: transparent; }')
        bulk_lay = QHBoxLayout(self.sug_bulk_bar)
        bulk_lay.setContentsMargins(2, 0, 14, 0)
        bulk_lay.setSpacing(4)

        self.sug_pending_label = CaptionLabel('', self.sug_bulk_bar)
        pending_font = QFont(self.sug_pending_label.font())
        pending_font.setHintingPreference(theme.FONT_HINTING)
        pending_font.setFeature(theme.TABULAR_NUMBERS_TAG, 1)
        self.sug_pending_label.setFont(pending_font)
        bulk_lay.addWidget(self.sug_pending_label)
        bulk_lay.addStretch()

        self.accept_all_btn = QPushButton('全部采用', self.sug_bulk_bar)
        self.accept_all_btn.setFixedHeight(24)
        style_ghost_button(self.accept_all_btn, compact=True)
        self.accept_all_btn.clicked.connect(lambda: self.bulk_status_requested.emit(self._sug_scope, 'accepted'))
        bulk_lay.addWidget(self.accept_all_btn)

        self.reject_all_btn = QPushButton('全部忽略', self.sug_bulk_bar)
        self.reject_all_btn.setFixedHeight(24)
        style_ghost_button(self.reject_all_btn, muted=True, compact=True)
        self.reject_all_btn.clicked.connect(lambda: self.bulk_status_requested.emit(self._sug_scope, 'rejected'))
        bulk_lay.addWidget(self.reject_all_btn)
        self.sug_bulk_bar.hide()
        layout.addWidget(self.sug_bulk_bar)

        self.sug_scroll = ScrollArea(page)
        configure_reading_scroll(self.sug_scroll)
        self.sug_scroll.setWidgetResizable(True)
        self.sug_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sug_scroll.setStyleSheet('QScrollArea { background: transparent; border: none; }')
        self.sug_scroll.viewport().setAutoFillBackground(False)

        self.sug_container = QWidget()
        self.sug_container.setObjectName('aiStudioSugContainer')
        self.sug_container.setStyleSheet('QWidget#aiStudioSugContainer { background: transparent; }')
        self.sug_list_layout = QVBoxLayout(self.sug_container)
        self.sug_list_layout.setContentsMargins(0, 2, 14, 12)
        self.sug_list_layout.setSpacing(8)
        self.sug_scroll.setWidget(self.sug_container)
        layout.addWidget(self.sug_scroll, 1)

        self.stack.addWidget(page)

    # ---- Tab 2: 过程 ----

    def _build_process_tab(self):
        page = QWidget(self.stack)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 12, 0)
        layout.setSpacing(10)

        self.proc_status_card = StudioCard(page, radius=8, elevated=True)
        sc = QVBoxLayout(self.proc_status_card)
        sc.setContentsMargins(12, 10, 12, 10)
        sc.setSpacing(7)

        stage_row = QHBoxLayout()
        stage_row.setContentsMargins(0, 0, 0, 0)
        stage_row.setSpacing(8)
        self.proc_stage = StrongBodyLabel('当前无运行任务', self.proc_status_card)
        self.proc_stage.setWordWrap(True)
        self.proc_stage.setMinimumWidth(0)
        stage_row.addWidget(self.proc_stage, 1)
        self.proc_phase_pill = StatusPill('空闲', 'neutral', self.proc_status_card)
        stage_row.addWidget(self.proc_phase_pill, 0, Qt.AlignmentFlag.AlignTop)
        sc.addLayout(stage_row)

        self.proc_meta = CaptionLabel('运行优化或推荐读法后在此查看进度。', self.proc_status_card)
        self.proc_meta.setWordWrap(True)
        self.proc_meta.setMinimumWidth(0)
        sc.addWidget(self.proc_meta)

        self.proc_bar = ProgressBar(self.proc_status_card)
        self.proc_bar.setRange(0, 100)
        self.proc_bar.setValue(0)
        self.proc_bar.hide()
        sc.addWidget(self.proc_bar)

        self.proc_indeterminate = IndeterminateProgressBar(self.proc_status_card)
        self.proc_indeterminate.hide()
        sc.addWidget(self.proc_indeterminate)
        layout.addWidget(self.proc_status_card)

        # 一体化现代思考容器
        self.think_card = StudioCard(page, radius=8, elevated=True)
        tc = QVBoxLayout(self.think_card)
        tc.setContentsMargins(12, 10, 12, 10)
        tc.setSpacing(8)

        think_head = QHBoxLayout()
        think_head.setContentsMargins(0, 0, 0, 0)
        think_head.setSpacing(6)
        think_head.addWidget(StrongBodyLabel('思考过程', self.think_card))
        self.think_badge = StatusPill('', 'neutral', self.think_card)
        self.think_badge.hide()
        think_head.addWidget(self.think_badge)
        think_head.addStretch()

        self.think_copy_btn = QPushButton('', self.think_card)
        self.think_copy_btn.setFixedSize(24, 24)
        self.think_copy_btn.setToolTip('复制思考过程')
        style_micro_action_button(self.think_copy_btn, muted=True, icon=FluentIcon.COPY)
        self.think_copy_btn.clicked.connect(self._copy_thinking)
        self.think_copy_btn.hide()
        think_head.addWidget(self.think_copy_btn)

        self.think_toggle = QPushButton('展开', self.think_card)
        self.think_toggle.setFixedHeight(24)
        style_ghost_button(self.think_toggle, muted=True, compact=True)
        self.think_toggle.clicked.connect(self._toggle_thinking)
        self.think_toggle.hide()
        think_head.addWidget(self.think_toggle)
        tc.addLayout(think_head)

        self.think_hint = CaptionLabel('暂无思考内容', self.think_card)
        self.think_hint.setWordWrap(True)
        self.think_hint.setMinimumWidth(0)
        tc.addWidget(self.think_hint)

        self.think_divider = make_divider(self.think_card)
        self.think_divider.hide()
        tc.addWidget(self.think_divider)

        self.think_text = PlainTextEdit(self.think_card)
        self.think_text.setReadOnly(True)
        style_studio_text_edit(self.think_text, readonly=True, borderless=True, font_px=12.5, doc_margin=2)
        self.think_text.setMinimumHeight(140)
        self.think_text.setMaximumHeight(320)
        self.think_text.setPlaceholderText('等待模型返回思考内容…')
        self.think_text.hide()
        tc.addWidget(self.think_text)
        layout.addWidget(self.think_card)

        # 低调执行记录区
        log_head = QHBoxLayout()
        log_head.setContentsMargins(2, 2, 0, 0)
        log_head.setSpacing(4)
        log_head.addWidget(make_muted_section_title('执行记录', page))
        log_head.addStretch()
        self.proc_error_btn = QPushButton('错误详情', page)
        self.proc_error_btn.setFixedHeight(24)
        style_micro_action_button(self.proc_error_btn, muted=False, icon=FluentIcon.INFO)
        self.proc_error_btn.clicked.connect(self.view_last_error_requested)
        self.proc_error_btn.hide()
        log_head.addWidget(self.proc_error_btn)
        self.clear_log_btn = QPushButton('清空', page)
        self.clear_log_btn.setFixedHeight(24)
        style_ghost_button(self.clear_log_btn, muted=True, compact=True)
        self.clear_log_btn.clicked.connect(self.clear_log)
        self.clear_log_btn.hide()
        log_head.addWidget(self.clear_log_btn)
        layout.addLayout(log_head)

        self.proc_log = PlainTextEdit(page)
        self.proc_log.setReadOnly(True)
        style_studio_text_edit(self.proc_log, readonly=True, monospace=True, font_px=11.5, doc_margin=8)
        self.proc_log.setMinimumHeight(90)
        self.proc_log.setPlaceholderText('暂无执行记录')
        layout.addWidget(self.proc_log, 1)

        self.stack.addWidget(page)

    # ---- Tab 3: 读法与规则 ----

    def _build_readings_tab(self):
        page = QWidget(self.stack)
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)

        self.readings_scroll = ScrollArea(page)
        configure_reading_scroll(self.readings_scroll)
        self.readings_scroll.setWidgetResizable(True)
        self.readings_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.readings_scroll.setStyleSheet('QScrollArea { background: transparent; border: none; }')
        self.readings_scroll.viewport().setAutoFillBackground(False)

        inner = QWidget()
        self.readings_container = inner
        inner.setObjectName('aiStudioReadingsContainer')
        inner.setStyleSheet('QWidget#aiStudioReadingsContainer { background: transparent; }')
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(0, 2, 14, 12)
        layout.setSpacing(10)

        # 选词 AI 推荐读法卡（核心功能）
        lookup_card = StudioCard(inner, radius=8, elevated=True)
        lc = QVBoxLayout(lookup_card)
        lc.setContentsMargins(12, 10, 12, 10)
        lc.setSpacing(7)
        lc.addWidget(StrongBodyLabel('选词推荐读法', lookup_card))

        self.lookup_desc = CaptionLabel(
            '划选讲稿词语或直接输入，获取多种朗读方案。',
            lookup_card,
        )
        self.lookup_desc.setWordWrap(True)
        self.lookup_desc.setMinimumWidth(0)
        lc.addWidget(self.lookup_desc)

        input_row = QHBoxLayout()
        input_row.setContentsMargins(0, 1, 0, 0)
        input_row.setSpacing(6)
        self.word_input = LineEdit(lookup_card)
        self.word_input.setMinimumWidth(0)
        self.word_input.setFixedHeight(32)
        self.word_input.setPlaceholderText('输入词语或缩写')
        self.word_input.setClearButtonEnabled(True)
        self.word_input.returnPressed.connect(lambda: self._request_word_lookup(False))
        input_row.addWidget(self.word_input, 1)

        self.word_lookup_btn = QPushButton('推荐', lookup_card)
        self.word_lookup_btn.setFixedHeight(32)
        self.word_lookup_btn.setMinimumWidth(64)
        self.word_lookup_btn.setToolTip('请 AI 结合当前讲稿上下文推荐多种读法')
        style_accent_soft_button(self.word_lookup_btn)
        self.word_lookup_btn.clicked.connect(lambda: self._request_word_lookup(False))
        input_row.addWidget(self.word_lookup_btn)
        lc.addLayout(input_row)

        # 查询进行中的内联状态提示
        self.lookup_loading_box = QWidget(lookup_card)
        lb = QVBoxLayout(self.lookup_loading_box)
        lb.setContentsMargins(0, 2, 0, 0)
        lb.setSpacing(5)
        lb_top = QHBoxLayout()
        lb_top.setContentsMargins(0, 0, 0, 0)
        lb_top.setSpacing(6)
        self.lookup_loading_label = CaptionLabel('', self.lookup_loading_box)
        self.lookup_loading_label.setWordWrap(True)
        self.lookup_loading_label.setMinimumWidth(0)
        lb_top.addWidget(self.lookup_loading_label, 1)
        self.lookup_view_proc_btn = QPushButton('查看过程', self.lookup_loading_box)
        self.lookup_view_proc_btn.setFixedHeight(22)
        style_ghost_button(self.lookup_view_proc_btn, compact=True)
        self.lookup_view_proc_btn.clicked.connect(lambda: self.show_tab('process'))
        lb_top.addWidget(self.lookup_view_proc_btn)
        lb.addLayout(lb_top)
        self.lookup_progress = IndeterminateProgressBar(self.lookup_loading_box)
        lb.addWidget(self.lookup_progress)
        self.lookup_loading_box.hide()
        lc.addWidget(self.lookup_loading_box)

        # 查询失败的内联提示
        self.lookup_error_label = CaptionLabel('', lookup_card)
        self.lookup_error_label.setWordWrap(True)
        self.lookup_error_label.setMinimumWidth(0)
        self.lookup_error_label.hide()
        lc.addWidget(self.lookup_error_label)

        layout.addWidget(lookup_card)

        # AI 推荐方案列表容器
        self.reading_result_host = QVBoxLayout()
        self.reading_result_host.setSpacing(8)
        layout.addLayout(self.reading_result_host)

        # 个人词典冲突提醒条
        self.conflict_banner = QWidget(inner)
        self.conflict_banner.setObjectName('aiStudioConflictBanner')
        self.conflict_banner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        cf_row = QHBoxLayout(self.conflict_banner)
        cf_row.setContentsMargins(12, 8, 10, 8)
        cf_row.setSpacing(6)
        self.conflict_label = CaptionLabel('', self.conflict_banner)
        self.conflict_label.setWordWrap(True)
        self.conflict_label.setMinimumWidth(0)
        cf_row.addWidget(self.conflict_label, 1)
        fix_btn = QPushButton('去解决', self.conflict_banner)
        fix_btn.setFixedHeight(24)
        style_ghost_button(fix_btn, compact=True)
        fix_btn.clicked.connect(self.open_lexicon_dialog_requested)
        cf_row.addWidget(fix_btn)
        self.conflict_banner.hide()
        layout.addWidget(self.conflict_banner)

        # 本文稿规则区
        rules_head = QHBoxLayout()
        rules_head.setContentsMargins(2, 4, 0, 0)
        rules_head.setSpacing(2)
        rules_head.addWidget(make_muted_section_title('本文稿规则', inner))
        rules_head.addStretch()
        self.add_rule_toggle_btn = QPushButton('添加', inner)
        self.add_rule_toggle_btn.setFixedHeight(24)
        self.add_rule_toggle_btn.setToolTip('手动添加一条仅作用于本文稿的读法规则')
        style_micro_action_button(self.add_rule_toggle_btn, muted=False, icon=FluentIcon.ADD)
        self.add_rule_toggle_btn.clicked.connect(self._toggle_add_rule_form)
        rules_head.addWidget(self.add_rule_toggle_btn)
        self.apply_lex_btn = QPushButton('套用词典', inner)
        self.apply_lex_btn.setFixedHeight(24)
        self.apply_lex_btn.setToolTip('不调用 AI，按已启用的替换规则离线扫描讲稿并生成建议')
        style_micro_action_button(self.apply_lex_btn, muted=False, icon=FluentIcon.SYNC)
        self.apply_lex_btn.clicked.connect(self.apply_lexicon_requested)
        rules_head.addWidget(self.apply_lex_btn)
        layout.addLayout(rules_head)

        self.add_rule_card = StudioCard(inner, radius=8, elevated=True)
        ac = QVBoxLayout(self.add_rule_card)
        ac.setContentsMargins(12, 10, 12, 10)
        ac.setSpacing(6)
        row1 = QHBoxLayout()
        row1.setSpacing(6)
        self.new_rule_source = LineEdit(self.add_rule_card)
        self.new_rule_source.setMinimumWidth(0)
        self.new_rule_source.setFixedHeight(32)
        self.new_rule_source.setPlaceholderText('原词')
        row1.addWidget(self.new_rule_source, 1)
        self.new_rule_action = ComboBox(self.add_rule_card)
        self.new_rule_action.setFixedHeight(32)
        self.new_rule_action.addItems(['替换', '保留'])
        fit_combo_width(self.new_rule_action, min_width=88)
        action_col_w = self.new_rule_action.minimumWidth()
        self.new_rule_action.setFixedWidth(action_col_w)
        self.new_rule_action.currentIndexChanged.connect(self._sync_new_rule_target)
        row1.addWidget(self.new_rule_action)
        ac.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(6)
        self.new_rule_target = LineEdit(self.add_rule_card)
        self.new_rule_target.setMinimumWidth(0)
        self.new_rule_target.setFixedHeight(32)
        self.new_rule_target.setPlaceholderText('替换为（朗读文字）')
        self.new_rule_target.returnPressed.connect(self._add_deck_rule)
        row2.addWidget(self.new_rule_target, 1)
        self.add_rule_btn = QPushButton('添加', self.add_rule_card)
        self.add_rule_btn.setFixedSize(action_col_w, 32)
        style_accent_soft_button(self.add_rule_btn)
        self.add_rule_btn.clicked.connect(self._add_deck_rule)
        row2.addWidget(self.add_rule_btn)
        ac.addLayout(row2)
        self.add_rule_card.hide()
        layout.addWidget(self.add_rule_card)

        self.deck_rules_host = QVBoxLayout()
        self.deck_rules_host.setSpacing(6)
        layout.addLayout(self.deck_rules_host)
        layout.addStretch(1)

        self.readings_scroll.setWidget(inner)
        outer.addWidget(self.readings_scroll, 1)
        self.stack.addWidget(page)

    # ---- 公共控制 ----

    def show_tab(self, key: str) -> None:
        target = key if key in ('suggestions', 'process', 'readings') else 'suggestions'
        index = {'suggestions': 0, 'process': 1, 'readings': 2}[target]
        with QSignalBlocker(self.tabs):
            self.tabs.setCurrentItem(target)
        self.stack.setCurrentIndex(index)

    def bind(self, session: StudioSession, resolved: ResolvedLexicon) -> None:
        self._session = session
        self._resolved = resolved
        self._rendered_sug_page = None
        self.refresh()

    def set_selected_suggestion(self, sug_id: str, *, ensure_visible: bool = True) -> None:
        changed = self._selected_id != sug_id
        self._selected_id = sug_id
        session = self._session
        page_matches = (
            session is not None
            and (self._sug_scope == 'all' or self._rendered_sug_page == session.current_page)
        )
        if page_matches and (not sug_id or sug_id in self._sug_cards):
            if changed:
                for cid, card in self._sug_cards.items():
                    card.set_card_state(selected=(cid == sug_id))
        elif changed or (sug_id and sug_id not in self._sug_cards):
            self._rebuild_suggestions()

        if ensure_visible and sug_id:
            card = self._sug_cards.get(sug_id)
            if card is not None:
                scroll_widget_into_view(self.sug_scroll, card)

    def set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        self.word_lookup_btn.setEnabled(not self._busy)
        self.word_input.setEnabled(not self._busy)
        self.apply_lex_btn.setEnabled(not self._busy)
        self._rebuild_readings()

    def start_word_lookup(self, ctx: WordSelectionContext) -> None:
        """进入选词读法查询态，立即在读法面板内展示进度与上下文。"""
        self._lookup_ctx = ctx
        self._lookup_loading = True
        self._lookup_error = ''
        if self._reading_result is not None and self._reading_result.word.casefold() != ctx.word.casefold():
            self._reading_result = None
        with QSignalBlocker(self.word_input):
            self.word_input.setText(ctx.word)
        self._rebuild_readings(reset_to_top=True)

    def set_word_reading_result(
        self,
        result: WordReadingResult,
        ctx: WordSelectionContext | None = None,
    ) -> None:
        """展示 AI 返回的多套读法方案。"""
        self._lookup_loading = False
        self._lookup_error = ''
        self._reading_result = result
        if ctx is not None:
            self._lookup_ctx = ctx
        with QSignalBlocker(self.word_input):
            self.word_input.setText(result.word)
        self._rebuild_readings(reset_to_top=True)

    def update_lookup_context(self, ctx: WordSelectionContext) -> None:
        """在不重置方案的前提下更新当前选中词的位置上下文。"""
        self._lookup_ctx = ctx
        self._rebuild_readings()

    def set_word_reading_error(self, message: str) -> None:
        self._lookup_loading = False
        self._lookup_error = message
        self._rebuild_readings()

    def cancel_word_lookup(self) -> None:
        self._lookup_loading = False
        self._rebuild_readings()

    def clear_word_reading(self) -> None:
        self._lookup_ctx = None
        self._lookup_loading = False
        self._lookup_error = ''
        self._reading_result = None
        self._rebuild_readings()

    def refresh(self, resolved: ResolvedLexicon | None = None) -> None:
        if resolved is not None:
            self._resolved = resolved
        session = self._session
        if session is None:
            return
        pending = session.total_pending()
        self.tabs.setItemText('suggestions', f'建议 {pending}' if pending else '建议')
        rule_count = sum(1 for r in session.deck_rules if r.enabled)
        self.tabs.setItemText('readings', f'读法 {rule_count}' if rule_count else '读法')
        self._rebuild_suggestions()
        self._rebuild_readings()

    # ---- 建议列表刷新 ----

    def _set_sug_scope(self, scope: str):
        self._sug_scope = scope
        with QSignalBlocker(self.sug_scope_switch):
            self.sug_scope_switch.setCurrentItem(scope)
        self._rebuild_suggestions()

    def _rebuild_suggestions(self, *, reset_to_top: bool | None = None):
        session = self._session
        if session is None:
            return
        page_or_scope_changed = (
            self._sug_scope != self._rendered_sug_scope
            or (self._sug_scope == 'page' and session.current_page != self._rendered_sug_page)
        )
        should_reset = page_or_scope_changed if reset_to_top is None else reset_to_top
        with preserve_scroll(self.sug_scroll, reset_to_top=should_reset):
            self._populate_suggestions(session)
        self._rendered_sug_page = session.current_page
        self._rendered_sug_scope = self._sug_scope

    def _populate_suggestions(self, session: StudioSession):
        self._sug_cards.clear()
        clear_layout(self.sug_list_layout)

        if self._sug_scope == 'page':
            state = session.pages.get(session.current_page)
            items = [
                s for s in (state.suggestions if state else [])
                if s.seg_index not in (state.manual_segments if state else {})
            ]
        else:
            items = [
                s
                for p in session.document.pages
                for s in session.pages[p].suggestions
                if s.status == 'pending' and s.seg_index not in session.pages[p].manual_segments
            ]

        pending_count = sum(1 for s in items if s.status == 'pending')
        if pending_count > 0:
            scope_prefix = '当前页' if self._sug_scope == 'page' else '全稿'
            self.sug_pending_label.setText(f'{scope_prefix} {pending_count} 条待确认')
            self.sug_bulk_bar.show()
        else:
            hide_without_focus_jump(self.sug_bulk_bar)

        if not items:
            p = studio_palette()
            if self._sug_scope == 'page':
                all_pending = session.total_pending()
                msg = (
                    f'当前页暂无修改建议。\n全稿仍有 {all_pending} 条待确认，可切至“全稿待确认”集中处理。'
                    if all_pending > 0
                    else '当前页暂无修改建议。\n点击顶部“开始优化”生成建议，或在讲稿中划选任意词语获取 AI 读法推荐。'
                )
            else:
                msg = '全稿暂无待确认建议。'
            hint = CaptionLabel(msg, self.sug_container)
            hint.setWordWrap(True)
            hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hint.setMinimumHeight(140)
            hint.setStyleSheet(f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 12.5px; }}')
            self.sug_list_layout.addWidget(hint)
            self.sug_list_layout.addStretch(1)
            return

        show_page_prefix = (self._sug_scope == 'all')
        for sug in items:
            similar_count = len(session.similar_suggestions(sug.id)) if sug.term_key else 0
            slide = session.document.slide(sug.page)
            seg_text = slide.segments[sug.seg_index].text
            audition_sentence = seg_text[:sug.start] + sug.replacement + seg_text[sug.end:]
            card = _SuggestionCard(
                sug,
                show_page_prefix=show_page_prefix,
                similar_count=similar_count,
                is_selected=(sug.id == self._selected_id),
                can_audition=self._can_audition,
                audition_sentence=audition_sentence,
                parent=self.sug_container,
            )
            card.selected.connect(self.suggestion_selected)
            card.status_changed.connect(self.suggestion_status_changed)
            card.replacement_edited.connect(self.suggestion_edited)
            card.similar_requested.connect(self.similar_status_requested)
            card.save_to_lexicon_requested.connect(self.save_suggestion_to_lexicon)
            card.audition_requested.connect(self.audition_requested)
            self.sug_list_layout.addWidget(card)
            self._sug_cards[sug.id] = card

        self.sug_list_layout.addStretch(1)

    # ---- 过程与模型思考更新 ----

    def start_process(self, stage: str, *, model: str, total_steps: int = 0) -> None:
        self._model_name = model or '未填写'
        self._elapsed = 0
        self._phase = 'connecting'
        self._reasoning_chars = 0
        self._content_chars = 0
        self._current_trace_title = ''
        self._trace_header_written = False
        self._user_toggled_thinking = False
        self._thinking_expanded = False

        self.think_text.clear()
        self.think_text.hide()
        self.think_divider.hide()
        self.think_copy_btn.hide()
        self.think_toggle.setText('展开')
        self.think_toggle.hide()
        self.think_badge.set_pill('等待响应', 'info')
        self.think_badge.show()
        self.think_card.set_card_state(strip_tone='info')
        self.think_hint.setText('正在请求模型接口，等待返回思考或正文…')
        self.think_hint.show()

        self.proc_stage.setText(stage)
        self.proc_phase_pill.set_pill('连接中', 'info')
        self._refresh_proc_meta()

        if total_steps > 0:
            self.proc_indeterminate.stop()
            self.proc_indeterminate.hide()
            self.proc_bar.setRange(0, total_steps)
            self.proc_bar.setValue(0)
            self.proc_bar.show()
        else:
            self.proc_bar.hide()
            self.proc_indeterminate.show()
            self.proc_indeterminate.start()

    def start_trace(self, title: str) -> None:
        """新的在线推理批次或选词查询开始时，记录分节标题（在收到该批思考首字时写入）。"""
        self._current_trace_title = title.strip()
        self._trace_header_written = False
        if self._reasoning_chars == 0 and self._content_chars == 0:
            self.think_hint.setText(f'正在请求：{self._current_trace_title}…')

    def mark_stream_connected(self) -> None:
        """HTTP 响应头已返回，流式连接建立。"""
        if self._phase == 'connecting':
            self._phase = 'connected'
            self.proc_phase_pill.set_pill('等待首字', 'info')
            if self._reasoning_chars == 0 and self._content_chars == 0:
                self.think_badge.set_pill('已连接', 'info')
                self.think_hint.setText('已连接模型接口，正在等待模型输出首字…')
            self._refresh_proc_meta()

    def update_process(
        self,
        stage: str,
        *,
        completed: int | None = None,
        total: int | None = None,
        elapsed: int = 0,
    ) -> None:
        self.proc_stage.setText(stage)
        if completed is not None and total is not None and total > 0:
            self.proc_indeterminate.stop()
            self.proc_indeterminate.hide()
            self.proc_bar.setRange(0, total)
            self.proc_bar.setValue(min(completed, total))
            self.proc_bar.show()
        if elapsed > 0:
            self._elapsed = elapsed
        self._refresh_proc_meta()

    def _refresh_proc_meta(self) -> None:
        parts = [f'模型：{self._model_name}']
        if self._elapsed > 0:
            parts.append(f'已耗时 {self._elapsed} 秒')
        if self._reasoning_chars > 0:
            parts.append(f'思考 {self._reasoning_chars} 字')
        if self._content_chars > 0:
            parts.append(f'输出 {self._content_chars} 字')
        elif self._phase == 'connected' and self._reasoning_chars == 0:
            parts.append('已连接，等待首字')
        self.proc_meta.setText(' · '.join(parts))

    def _append_think_text(self, chunk: str) -> None:
        """增量追加思考文本，避免全量重置引发卡顿，并尊重用户手动回看滚动位置。"""
        bar = self.think_text.verticalScrollBar()
        stick_bottom = (bar.maximum() - bar.value()) <= 24
        cursor = self.think_text.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(chunk)
        if stick_bottom:
            bar.setValue(bar.maximum())

    def append_stream(self, kind: str, delta: str) -> None:
        if not delta:
            return
        if kind == 'reasoning':
            if self._current_trace_title and not self._trace_header_written:
                prefix = '\n\n' if self._reasoning_chars > 0 else ''
                self._append_think_text(f'{prefix}── {self._current_trace_title} ──\n')
                self._trace_header_written = True
            self._reasoning_chars += len(delta)
            self._append_think_text(delta)
            self._phase = 'reasoning'
            self.proc_phase_pill.set_pill('思考中', 'pending')
            self.think_badge.set_pill(f'思考中 · {self._reasoning_chars} 字', 'pending')
            self.think_badge.show()
            self.think_card.set_card_state(strip_tone='pending')
            self.think_copy_btn.show()
            self.think_toggle.show()
            self.think_hint.hide()
            if not self._user_toggled_thinking and not self._thinking_expanded:
                self._thinking_expanded = True
                self.think_divider.show()
                self.think_text.show()
                self.think_toggle.setText('收起')
            self._refresh_proc_meta()
        elif kind == 'content':
            self._content_chars += len(delta)
            self._phase = 'generating'
            self.proc_phase_pill.set_pill('生成中', 'info')
            if self._reasoning_chars > 0:
                self.think_badge.set_pill(f'思考完成 · {self._reasoning_chars} 字', 'accepted')
                self.think_card.set_card_state(strip_tone='accepted')
            else:
                self.think_badge.set_pill('直接输出', 'neutral')
                self.think_card.set_card_state(strip_tone='')
                self.think_hint.setText(
                    f'模型正在直接输出审校结果（已接收 {self._content_chars} 字），当前接口未返回思考内容。'
                )
                self.think_hint.show()
            self._refresh_proc_meta()

    def finish_process(self, stage: str, meta: str = '', *, status: str | None = None) -> None:
        self._phase = 'done'
        self.proc_indeterminate.stop()
        self.proc_indeterminate.hide()
        if self.proc_bar.maximum() > 0:
            self.proc_bar.setValue(self.proc_bar.maximum())
        self.proc_stage.setText(stage)

        if status is None:
            if '失败' in stage:
                status = 'error'
            elif '停止' in stage or '取消' in stage:
                status = 'cancelled'
            else:
                status = 'done'
        pill_map = {
            'done': ('已完成', 'accepted'),
            'cancelled': ('已停止', 'warn'),
            'error': ('失败', 'error'),
        }
        p_text, p_tone = pill_map.get(status, ('已完成', 'accepted'))
        self.proc_phase_pill.set_pill(p_text, p_tone)

        if meta:
            extra = f' · 思考 {self._reasoning_chars} 字' if self._reasoning_chars > 0 and '思考' not in meta else ''
            self.proc_meta.setText(meta + extra)

        if self._reasoning_chars > 0:
            self.think_badge.set_pill(f'共 {self._reasoning_chars} 字', 'accepted')
            self.think_badge.show()
            self.think_card.set_card_state(strip_tone='accepted')
            self.think_copy_btn.show()
            self.think_hint.hide()
        elif self._content_chars > 0:
            self.think_badge.set_pill('未返回', 'neutral')
            self.think_badge.show()
            self.think_card.set_card_state(strip_tone='')
            self.think_hint.setText('模型直接输出结果，未返回思考内容。')
            self.think_hint.show()
        else:
            self.think_badge.set_pill('无思考内容', 'neutral')
            self.think_badge.show()
            self.think_card.set_card_state(strip_tone='')
            self.think_hint.setText('本次未产生思考内容。')
            self.think_hint.show()

    def append_log(self, message: str, *, error_detail: str = '') -> None:
        stamp = time.strftime('%H:%M:%S')
        self.proc_log.appendPlainText(f'[{stamp}] {message}')
        self.clear_log_btn.show()
        if error_detail:
            self._last_error_detail = error_detail
            self.proc_error_btn.show()

    @property
    def last_error_detail(self) -> str:
        return self._last_error_detail

    def clear_log(self):
        self.proc_log.clear()
        self._last_error_detail = ''
        self.proc_error_btn.hide()
        self.clear_log_btn.hide()

    def _copy_thinking(self):
        text = self.think_text.toPlainText().strip()
        if text:
            QApplication.clipboard().setText(text)
            self.think_badge.set_pill('已复制', 'info')

    def _toggle_thinking(self):
        self._user_toggled_thinking = True
        self._thinking_expanded = not self._thinking_expanded
        self.think_divider.setVisible(self._thinking_expanded)
        self.think_text.setVisible(self._thinking_expanded)
        self.think_toggle.setText('收起' if self._thinking_expanded else '展开')
        if self._thinking_expanded and self._reasoning_chars == 0:
            self.think_hint.show()
        elif self._reasoning_chars > 0:
            self.think_hint.hide()

    # ---- 读法与规则面板刷新 ----

    def _request_word_lookup(self, bypass_cache: bool) -> None:
        if self._busy:
            return
        word = self.word_input.text().strip()
        if not word:
            self.word_input.setFocus()
            return
        self.word_lookup_requested.emit(word, bypass_cache)

    def _rebuild_readings(self, *, reset_to_top: bool = False):
        session = self._session
        if session is None:
            return
        with preserve_scroll(self.readings_scroll, reset_to_top=reset_to_top):
            self._populate_readings(session)

    def _populate_readings(self, session: StudioSession):
        p = studio_palette()
        self.lookup_desc.setStyleSheet(f'QLabel {{ color: {p["muted"]}; background: transparent; }}')

        # 1. 查询中 / 错误状态
        if self._lookup_loading and self._lookup_ctx is not None:
            self.lookup_loading_label.setText(f'正在为「{self._lookup_ctx.word}」推荐读法…')
            self.lookup_loading_label.setStyleSheet(f'QLabel {{ color: {p["info_fg"]}; background: transparent; }}')
            self.lookup_loading_box.show()
            self.lookup_progress.start()
        else:
            self.lookup_progress.stop()
            hide_without_focus_jump(self.lookup_loading_box)

        if self._lookup_error and not self._lookup_loading:
            self.lookup_error_label.setText(self._lookup_error)
            self.lookup_error_label.setStyleSheet(f'QLabel {{ color: {p["error_fg"]}; background: transparent; }}')
            self.lookup_error_label.show()
        else:
            self.lookup_error_label.hide()

        # 2. 选词推荐结果列表
        clear_layout(self.reading_result_host)
        result = self._reading_result
        if result is not None and result.word:
            ctx = self._lookup_ctx
            ctx_matches = ctx is not None and ctx.word.casefold() == result.word.casefold()
            total_hits, hit_pages, examples = term_occurrence_summary(
                session.document, result.word, max_examples=1,
            )
            existing_rule = self._resolved.find_rule(result.word) if self._resolved else None

            head_card = StudioCard(self.readings_container, radius=8, elevated=True)
            hc = QVBoxLayout(head_card)
            hc.setContentsMargins(12, 10, 10, 10)
            hc.setSpacing(6)

            top = QHBoxLayout()
            top.setContentsMargins(0, 0, 0, 0)
            top.setSpacing(6)
            word_lbl = StrongBodyLabel(result.word, head_card)
            word_lbl.setWordWrap(True)
            word_lbl.setMinimumWidth(0)
            word_lbl.setStyleSheet(
                f'QLabel {{ color: {p["text"]}; font-size: 15px; font-weight: 700; background: transparent; }}'
            )
            top.addWidget(word_lbl, 1)
            close_btn = QPushButton('', head_card)
            close_btn.setFixedSize(24, 24)
            close_btn.setToolTip('收起本次推荐')
            style_micro_action_button(close_btn, muted=True, icon=FluentIcon.CLOSE)
            close_btn.clicked.connect(self.clear_word_reading)
            top.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignTop)
            hc.addLayout(top)

            if result.meaning:
                meaning_lbl = CaptionLabel(result.meaning, head_card)
                meaning_lbl.setWordWrap(True)
                meaning_lbl.setMinimumWidth(0)
                meaning_lbl.setStyleSheet(
                    f'QLabel {{ color: {p["text_secondary"]}; background: transparent; font-size: 12px; }}'
                )
                hc.addWidget(meaning_lbl)

            meta_row = QHBoxLayout()
            meta_row.setContentsMargins(0, 1, 0, 0)
            meta_row.setSpacing(4)
            if total_hits > 0:
                occ_lbl = CaptionLabel(f'全稿 {total_hits} 处', head_card)
                occ_lbl.setStyleSheet(f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 11.5px; }}')
                meta_row.addWidget(occ_lbl)
                for page in hit_pages[:3]:
                    chip = InlineChipButton(f'P{page}', head_card)
                    chip.setToolTip(f'跳转到第 {page} 页查看原文')
                    chip.clicked.connect(lambda _=False, pg=page: self.jump_to_page.emit(pg))
                    meta_row.addWidget(chip)
                if len(hit_pages) > 3:
                    more_lbl = CaptionLabel(f'+{len(hit_pages) - 3}', head_card)
                    more_lbl.setStyleSheet(
                        f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 11.5px; }}'
                    )
                    meta_row.addWidget(more_lbl)
            if result.from_cache:
                meta_row.addWidget(StatusPill('缓存', 'neutral', head_card))
            meta_row.addStretch()
            regen_btn = QPushButton('换一批', head_card)
            regen_btn.setFixedHeight(24)
            regen_btn.setEnabled(not self._busy)
            regen_btn.setToolTip('跳过缓存重新向 AI 获取读法建议')
            style_micro_action_button(regen_btn, muted=False, icon=FluentIcon.SYNC, compact=True)
            regen_btn.clicked.connect(lambda _=False, w=result.word: self.word_lookup_requested.emit(w, True))
            meta_row.addWidget(regen_btn)
            hc.addLayout(meta_row)

            if existing_rule is not None:
                hc.addWidget(make_divider(head_card))
                active_row = QHBoxLayout()
                active_row.setContentsMargins(0, 1, 0, 0)
                active_row.setSpacing(6)
                active_row.addWidget(StatusPill('当前生效', 'info', head_card), 0, Qt.AlignmentFlag.AlignTop)
                rule_desc = (
                    f'替换为「{existing_rule.rule.target}」'
                    if existing_rule.rule.action == 'replace'
                    else '保持原文'
                )
                rule_lbl = CaptionLabel(f'{rule_desc} · {existing_rule.origin_name}', head_card)
                rule_lbl.setWordWrap(True)
                rule_lbl.setMinimumWidth(0)
                rule_lbl.setStyleSheet(
                    f'QLabel {{ color: {p["text_secondary"]}; background: transparent; font-size: 12px; }}'
                )
                active_row.addWidget(rule_lbl, 1)
                hc.addLayout(active_row)

            self.reading_result_host.addWidget(head_card)

            can_apply_single = (
                ctx_matches
                and ctx is not None
                and ctx.page is not None
                and ctx.seg_index is not None
                and ctx.start is not None
                and ctx.end is not None
            )
            audition_seg = (ctx.seg_text if ctx_matches and ctx is not None and ctx.seg_text else '') or (
                examples[0] if examples else ''
            )
            audition_start = ctx.start if ctx_matches and ctx is not None else None
            audition_end = ctx.end if ctx_matches and ctx is not None else None

            for opt in result.options:
                audition_text = build_audition_snippet(
                    audition_seg,
                    result.word,
                    opt.text,
                    start=audition_start,
                    end=audition_end,
                )
                card = _ReadingOptionCard(
                    result.word,
                    opt,
                    is_active=_is_option_active(opt, existing_rule),
                    can_apply_single=can_apply_single,
                    can_audition=self._can_audition,
                    audition_text=audition_text,
                    busy=self._busy,
                    parent=self.readings_container,
                )
                card.audition_requested.connect(self.audition_requested)
                if can_apply_single and ctx is not None:
                    card.apply_single_requested.connect(
                        lambda option, c=ctx: self.reading_apply_single.emit(c, option)
                    )
                card.apply_deck_requested.connect(
                    lambda option, w=result.word, m=result.meaning: self.reading_apply_deck.emit(w, option, m)
                )
                card.save_personal_requested.connect(
                    lambda option, w=result.word, m=result.meaning: self.reading_save_personal.emit(w, option, m)
                )
                self.reading_result_host.addWidget(card)

        # 3. 个人词典冲突提醒
        conflicts = self._resolved.conflicts if self._resolved else []
        if conflicts:
            names = '、'.join(c.source for c in conflicts[:4])
            more = f' 等 {len(conflicts)} 项' if len(conflicts) > 4 else ''
            self.conflict_label.setText(f'已启用的个人词典存在规则冲突：{names}{more}。')
            self.conflict_banner.setStyleSheet(
                f'QWidget#aiStudioConflictBanner {{ background: {p["warn_bg"]}; border-radius: 8px; }}'
                f'QLabel {{ color: {p["warn_fg"]}; background: transparent; }}'
            )
            self.conflict_banner.show()
        else:
            hide_without_focus_jump(self.conflict_banner)

        # 4. 本文稿规则：以单一分组列表容器呈现，消除逐行叠框的杂乱感
        clear_layout(self.deck_rules_host)
        if not session.deck_rules:
            empty_card = StudioCard(self.readings_container, radius=8, elevated=False, surface='subtle')
            ec = QVBoxLayout(empty_card)
            ec.setContentsMargins(12, 12, 12, 12)
            empty = CaptionLabel('暂无本文稿规则，选词套用读法后会自动记入此处，也可手动添加。', empty_card)
            empty.setWordWrap(True)
            empty.setStyleSheet(f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 12px; }}')
            ec.addWidget(empty)
            self.deck_rules_host.addWidget(empty_card)
            return

        group_card = GroupedListCard(self.readings_container, radius=8, elevated=True)
        total = len(session.deck_rules)
        for idx, rule in enumerate(session.deck_rules):
            row = _DeckRuleRow(
                rule,
                is_first=(idx == 0),
                is_last=(idx == total - 1),
                parent=group_card,
            )
            row.toggled.connect(self.deck_rule_toggled)
            row.save_personal_requested.connect(self.deck_rule_save_personal)
            row.removed.connect(self.deck_rule_removed)
            group_card.rows_layout.addWidget(row)
        self.deck_rules_host.addWidget(group_card)

    def _toggle_add_rule_form(self) -> None:
        opening = self.add_rule_card.isHidden()
        if opening:
            self.add_rule_card.show()
            scroll_widget_into_view(self.readings_scroll, self.add_rule_card)
            self.new_rule_source.setFocus()
        else:
            hide_without_focus_jump(self.add_rule_card)

    def _sync_new_rule_target(self, index: int):
        is_replace = (index == 0)
        self.new_rule_target.setEnabled(is_replace)
        self.new_rule_target.setPlaceholderText('替换为（朗读文字）' if is_replace else '保持原文无需填写')
        if not is_replace:
            self.new_rule_target.clear()

    def _add_deck_rule(self):
        source = self.new_rule_source.text().strip()
        is_keep = (self.new_rule_action.currentIndex() == 1)
        target = '' if is_keep else self.new_rule_target.text().strip()
        if not source or (not is_keep and not target):
            return
        rule = LexiconRule(source=source, action='keep' if is_keep else 'replace', target=target)
        self.new_rule_source.clear()
        self.new_rule_target.clear()
        hide_without_focus_jump(self.add_rule_card)
        self.deck_rule_added.emit(rule)
