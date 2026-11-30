"""个人词典管理窗口：多词典分组、两态规则（指定替换 / 保持原文）、冲突提示与导入导出。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    ListWidget,
    MessageBox,
    MessageBoxBase,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    setCustomStyleSheet,
)

from app.ai_studio.lexicon import (
    LexiconLibrary,
    LexiconRule,
    export_libraries_payload,
    import_libraries_payload,
    resolve_lexicon,
)
from ui.dialogs.ai_studio.widgets import (
    PANEL_HEADER_HEIGHT,
    CompactCheckBox,
    GroupedListCard,
    GroupedRow,
    RuleMappingView,
    StatusPill,
    StudioCard,
    SubtleChoiceGroup,
    ThemedSplitter,
    WorkspaceShell,
    bind_theme_refresh,
    clear_focus_if_inside,
    clear_layout,
    fit_combo_width,
    hide_without_focus_jump,
    make_divider,
    make_muted_section_title,
    preserve_scroll,
    studio_palette,
    style_accent_soft_button,
    style_ghost_button,
    style_micro_action_button,
)
from ui.dialogs.base import ThemedDialog
from ui.scrolling import configure_reading_scroll


class _LibraryNameMessageBox(MessageBoxBase):
    """新建或重命名个人词典的轻量弹窗。"""

    def __init__(self, title: str, initial_name: str = '', parent=None):
        super().__init__(parent)
        self.titleLabel = SubtitleLabel(title, self)
        self.name_edit = LineEdit(self)
        self.name_edit.setPlaceholderText('输入词典名称')
        self.name_edit.setText(initial_name)
        self.name_edit.selectAll()
        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.name_edit)
        self.yesButton.setText('确定')
        self.cancelButton.setText('取消')
        self.widget.setMinimumWidth(360)

    def validate(self) -> bool:
        if not self.name_edit.text().strip():
            self.name_edit.setFocus()
            return False
        return True

    @property
    def library_name(self) -> str:
        return self.name_edit.text().strip()


class _LibraryRowWidget(QWidget):
    """左侧词典列表单行：复选框控制启用状态，标签显示词条数。"""

    toggled = Signal(str, bool)

    def __init__(self, library: LexiconLibrary, parent=None):
        super().__init__(parent)
        self.library_id = library.id
        self._full_name = library.name
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 5, 10, 5)
        layout.setSpacing(7)

        self.cb = CompactCheckBox(self)
        self.cb.setChecked(library.enabled)
        self.cb.stateChanged.connect(
            lambda s: self.toggled.emit(self.library_id, s == Qt.CheckState.Checked.value)
        )
        layout.addWidget(self.cb, 0, Qt.AlignmentFlag.AlignVCenter)

        self.name_label = BodyLabel(library.name, self)
        self.name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.name_label.setMinimumWidth(0)
        layout.addWidget(self.name_label, 1)

        self.count_pill = StatusPill(f'{len(library.rules)} 条', 'neutral', self)
        layout.addWidget(self.count_pill)

    def sync(self, library: LexiconLibrary) -> None:
        with QSignalBlocker(self.cb):
            self.cb.setChecked(library.enabled)
        self._full_name = library.name
        self.count_pill.set_pill(f'{len(library.rules)} 条', 'info' if library.enabled else 'neutral')
        self._apply_elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_elide()

    def _apply_elide(self) -> None:
        avail = self.name_label.contentsRect().width()
        if avail <= 4:
            self.name_label.setText(self._full_name)
            self.name_label.setToolTip('')
            return
        elided = self.name_label.fontMetrics().elidedText(
            self._full_name, Qt.TextElideMode.ElideRight, avail,
        )
        self.name_label.setText(elided)
        self.name_label.setToolTip(self._full_name if elided != self._full_name else '')


class _LexiconRuleRow(GroupedRow):
    """分组列表内的单条词典规则行：左轨勾选、中栏内容优先、右侧规整操作与行内编辑表单。"""

    changed = Signal()
    deleted = Signal(str)

    def __init__(
        self,
        rule: LexiconRule,
        *,
        is_conflict: bool = False,
        is_first: bool = False,
        is_last: bool = False,
        parent=None,
    ):
        super().__init__(
            parent,
            show_top_divider=not is_first,
            divider_inset=14,
            is_first=is_first,
            is_last=is_last,
            dimmed=not rule.enabled,
            interactive=True,
        )
        self.rule = rule
        p = studio_palette()

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(14, 11, 12, 10)
        self._root.setSpacing(8)

        # 展示行：左勾选导轨 + 右侧内容优先（首行独占全宽的 原词 → 替换，次行归拢类型/备注与编辑删除）
        self.view_row = QWidget(self)
        vr = QHBoxLayout(self.view_row)
        vr.setContentsMargins(0, 0, 0, 0)
        vr.setSpacing(10)

        self.enabled_cb = CompactCheckBox(self.view_row)
        self.enabled_cb.setChecked(rule.enabled)
        self.enabled_cb.stateChanged.connect(self._on_toggle)
        vr.addWidget(self.enabled_cb, 0, Qt.AlignmentFlag.AlignTop)

        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(5)

        self.mapping_view = RuleMappingView(
            rule.source,
            rule.target,
            action=rule.action,
            enabled=rule.enabled,
            font_size=13.5,
            parent=self.view_row,
        )
        self.enabled_cb.set_anchor(self.mapping_view.source_label)
        content.addWidget(self.mapping_view)

        sub_row = QHBoxLayout()
        sub_row.setContentsMargins(0, 0, 0, 0)
        sub_row.setSpacing(6)
        badge_text = '替换' if rule.action == 'replace' else '保留'
        badge_tone = ('info' if rule.action == 'replace' else 'accepted') if rule.enabled else 'neutral'
        self.action_pill = StatusPill(badge_text, badge_tone, self.view_row)
        sub_row.addWidget(self.action_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        if is_conflict:
            sub_row.addWidget(StatusPill('冲突', 'warn', self.view_row), 0, Qt.AlignmentFlag.AlignVCenter)

        meta_parts = []
        if not rule.enabled:
            meta_parts.append('已停用')
        if rule.note:
            meta_parts.append(rule.note)
        if rule.case_sensitive:
            meta_parts.append('区分大小写')
        if not rule.whole_word:
            meta_parts.append('子串匹配')
        self.meta_label = CaptionLabel(' · '.join(meta_parts), self.view_row)
        self.meta_label.setWordWrap(True)
        self.meta_label.setMinimumWidth(0)
        self.meta_label.setStyleSheet(f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 12px; }}')
        self.meta_label.setVisible(bool(meta_parts))
        sub_row.addWidget(self.meta_label, 1)
        if not meta_parts:
            sub_row.addStretch()

        edit_btn = QPushButton('编辑', self.view_row)
        edit_btn.setFixedHeight(22)
        style_ghost_button(edit_btn, muted=True, compact=True)
        edit_btn.clicked.connect(self._open_edit)
        sub_row.addWidget(edit_btn)

        del_btn = QPushButton('', self.view_row)
        del_btn.setFixedSize(22, 22)
        del_btn.setToolTip('删除规则')
        style_micro_action_button(del_btn, muted=True, icon=FluentIcon.DELETE)
        del_btn.clicked.connect(lambda: self.deleted.emit(self.rule.id))
        sub_row.addWidget(del_btn)
        content.addLayout(sub_row)
        vr.addLayout(content, 1)
        self._root.addWidget(self.view_row)

        # 编辑表单（默认折叠，展开时带细线分隔且输入框高度一致）
        self.edit_box = QWidget(self)
        eb = QVBoxLayout(self.edit_box)
        eb.setContentsMargins(30, 2, 0, 2)
        eb.setSpacing(7)
        eb.addWidget(make_divider(self.edit_box))

        row1 = QHBoxLayout()
        row1.setContentsMargins(0, 2, 0, 0)
        row1.setSpacing(6)
        self.source_edit = LineEdit(self.edit_box)
        self.source_edit.setMinimumWidth(0)
        self.source_edit.setFixedHeight(30)
        self.source_edit.setPlaceholderText('原词')
        row1.addWidget(self.source_edit, 1)
        self.action_combo = ComboBox(self.edit_box)
        self.action_combo.setFixedHeight(30)
        self.action_combo.addItems(['替换', '保留'])
        fit_combo_width(self.action_combo, min_width=88)
        self.action_combo.currentIndexChanged.connect(self._sync_target_state)
        row1.addWidget(self.action_combo)
        self.target_edit = LineEdit(self.edit_box)
        self.target_edit.setMinimumWidth(0)
        self.target_edit.setFixedHeight(30)
        self.target_edit.setPlaceholderText('替换为（朗读文字）')
        row1.addWidget(self.target_edit, 1)
        eb.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.note_edit = LineEdit(self.edit_box)
        self.note_edit.setMinimumWidth(0)
        self.note_edit.setFixedHeight(30)
        self.note_edit.setPlaceholderText('说明或语境备注（可选）')
        row2.addWidget(self.note_edit, 1)
        self.whole_cb = CheckBox('整词匹配', self.edit_box)
        row2.addWidget(self.whole_cb)
        self.case_cb = CheckBox('区分大小写', self.edit_box)
        row2.addWidget(self.case_cb)
        save_btn = QPushButton('保存', self.edit_box)
        save_btn.setFixedHeight(30)
        style_accent_soft_button(save_btn)
        save_btn.clicked.connect(self._commit_edit)
        row2.addWidget(save_btn)
        cancel_btn = QPushButton('取消', self.edit_box)
        cancel_btn.setFixedHeight(30)
        style_ghost_button(cancel_btn, muted=True, compact=True)
        cancel_btn.clicked.connect(self._close_edit)
        row2.addWidget(cancel_btn)
        eb.addLayout(row2)
        self.edit_box.hide()
        self._root.addWidget(self.edit_box)

    def _on_toggle(self, state: int):
        self.rule.enabled = (state == Qt.CheckState.Checked.value)
        self.changed.emit()

    def _sync_target_state(self, index: int):
        is_replace = (index == 0)
        self.target_edit.setEnabled(is_replace)
        if not is_replace:
            self.target_edit.clear()

    def _open_edit(self):
        self.source_edit.setText(self.rule.source)
        self.source_edit.setCursorPosition(0)
        self.action_combo.setCurrentIndex(0 if self.rule.action == 'replace' else 1)
        self.target_edit.setText(self.rule.target)
        self.target_edit.setCursorPosition(0)
        self._sync_target_state(self.action_combo.currentIndex())
        self.note_edit.setText(self.rule.note)
        self.note_edit.setCursorPosition(0)
        self.whole_cb.setChecked(self.rule.whole_word)
        self.case_cb.setChecked(self.rule.case_sensitive)
        self.edit_box.show()
        self.source_edit.setFocus()

    def _close_edit(self):
        hide_without_focus_jump(self.edit_box)

    def _commit_edit(self):
        source = self.source_edit.text().strip()
        is_keep = (self.action_combo.currentIndex() == 1)
        target = '' if is_keep else self.target_edit.text().strip()
        if not source:
            self.source_edit.setFocus()
            return
        if not is_keep and not target:
            self.target_edit.setFocus()
            return
        self.rule.source = source
        self.rule.action = 'keep' if is_keep else 'replace'
        self.rule.target = target
        self.rule.note = self.note_edit.text().strip()
        self.rule.whole_word = self.whole_cb.isChecked()
        self.rule.case_sensitive = self.case_cb.isChecked()
        hide_without_focus_jump(self.edit_box)
        self.changed.emit()


class LexiconManagerDialog(ThemedDialog):
    """个人词典管理器：多词典启停、规则增删改、冲突告警与导入导出。"""

    def __init__(
        self,
        libraries: list[LexiconLibrary],
        *,
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle('个人词典管理')
        self.configure_workspace_size(940, 620, minimum=(760, 500))

        self._libraries: list[LexiconLibrary] = copy.deepcopy(libraries)
        self._current_lib_id = self._libraries[0].id if self._libraries else ''
        self._action_filter = 'all'
        self._rendered_rules_key: tuple[str, str, str] | None = None
        self._lib_rows: dict[str, tuple[QListWidgetItem, _LibraryRowWidget]] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # 顶栏
        header = QHBoxLayout()
        header.setSpacing(8)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_col.addWidget(StrongBodyLabel('个人词典', self))
        self.subtitle_label = CaptionLabel('管理可跨讲稿复用的读法词典。', self)
        self.subtitle_label.setWordWrap(True)
        title_col.addWidget(self.subtitle_label)
        header.addLayout(title_col, 1)

        import_btn = PushButton('导入…', self)
        import_btn.clicked.connect(self._import_json)
        header.addWidget(import_btn)

        export_btn = PushButton('导出…', self)
        export_btn.clicked.connect(self._export_json)
        header.addWidget(export_btn)
        root.addLayout(header)

        # 一体化双栏工作区外壳（与主工作台保持一致的表面层次与细线风格）
        pane_header_h = PANEL_HEADER_HEIGHT
        workspace_shell = WorkspaceShell(self, radius=10, fill_surface='canvas')
        ws_lay = QVBoxLayout(workspace_shell)
        ws_lay.setContentsMargins(1, 1, 1, 1)
        ws_lay.setSpacing(0)

        self.splitter = ThemedSplitter(
            Qt.Orientation.Horizontal,
            workspace_shell,
            pane_surfaces=('rail', 'canvas'),
            header_line_y=pane_header_h,
        )

        # 左栏：词典列表
        self.left_panel = QWidget(self.splitter)
        self.left_panel.setObjectName('lexLeftPanel')
        self.left_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.left_panel.setMinimumWidth(220)
        self.left_panel.setMaximumWidth(290)
        ll = QVBoxLayout(self.left_panel)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(0)

        left_header = QWidget(self.left_panel)
        left_header.setFixedHeight(pane_header_h)
        lib_bar = QHBoxLayout(left_header)
        lib_bar.setContentsMargins(14, 0, 8, 0)
        lib_bar.setSpacing(6)
        lib_bar.addWidget(make_muted_section_title('词典分组', left_header))
        lib_bar.addStretch()
        add_lib_btn = QPushButton('新建', left_header)
        add_lib_btn.setFixedHeight(26)
        style_micro_action_button(add_lib_btn, muted=False, icon=FluentIcon.ADD)
        add_lib_btn.clicked.connect(self._create_library)
        lib_bar.addWidget(add_lib_btn)
        ll.addWidget(left_header)
        ll.addWidget(make_divider(self.left_panel))

        lib_list_wrap = QWidget(self.left_panel)
        lw_lay = QVBoxLayout(lib_list_wrap)
        lw_lay.setContentsMargins(6, 8, 2, 8)
        lw_lay.setSpacing(0)
        self.lib_list = ListWidget(lib_list_wrap)
        configure_reading_scroll(self.lib_list)
        self.lib_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.lib_list.setResizeMode(ListWidget.ResizeMode.Adjust)
        list_style = (
            'ListWidget { background: transparent; border: none; padding: 0; }'
            'ListWidget::item { padding: 0; margin: 0; }'
        )
        setCustomStyleSheet(self.lib_list, list_style, list_style)
        self.lib_list.currentItemChanged.connect(self._on_lib_selected)
        lw_lay.addWidget(self.lib_list, 1)
        ll.addWidget(lib_list_wrap, 1)

        ll.addWidget(make_divider(self.left_panel))
        lib_ops_host = QWidget(self.left_panel)
        lib_ops = QHBoxLayout(lib_ops_host)
        lib_ops.setContentsMargins(10, 8, 10, 8)
        lib_ops.setSpacing(6)
        self.rename_lib_btn = PushButton('重命名', lib_ops_host)
        self.rename_lib_btn.setFixedHeight(28)
        self.rename_lib_btn.clicked.connect(self._rename_library)
        lib_ops.addWidget(self.rename_lib_btn, 1)
        self.delete_lib_btn = PushButton('删除', lib_ops_host)
        self.delete_lib_btn.setFixedHeight(28)
        self.delete_lib_btn.clicked.connect(self._delete_library)
        lib_ops.addWidget(self.delete_lib_btn, 1)
        ll.addWidget(lib_ops_host)

        # 右栏：规则管理
        self.right_panel = QWidget(self.splitter)
        self.right_panel.setObjectName('lexRightPanel')
        self.right_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        rl = QVBoxLayout(self.right_panel)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)

        right_header = QWidget(self.right_panel)
        right_header.setFixedHeight(pane_header_h)
        rh = QHBoxLayout(right_header)
        rh.setContentsMargins(16, 0, 16, 0)
        rh.setSpacing(8)
        self.current_lib_title = StrongBodyLabel('词典规则', right_header)
        rh.addWidget(self.current_lib_title)
        self.current_lib_pill = StatusPill('', 'neutral', right_header)
        self.current_lib_pill.hide()
        rh.addWidget(self.current_lib_pill)
        rh.addStretch()
        self.filter_switch = SubtleChoiceGroup(right_header, compact=True, equal_width=True)
        self.filter_switch.addItem('all', '全部', lambda: self._set_filter('all'))
        self.filter_switch.addItem('replace', '替换', lambda: self._set_filter('replace'))
        self.filter_switch.addItem('keep', '保留', lambda: self._set_filter('keep'))
        self.filter_switch.setCurrentItem('all')
        rh.addWidget(self.filter_switch)
        rl.addWidget(right_header)
        rl.addWidget(make_divider(self.right_panel))

        right_top = QWidget(self.right_panel)
        rt = QVBoxLayout(right_top)
        rt.setContentsMargins(16, 12, 16, 8)
        rt.setSpacing(8)

        # 冲突提示条
        self.conflict_banner = QWidget(right_top)
        self.conflict_banner.setObjectName('lexConflictBanner')
        self.conflict_banner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        cf = QHBoxLayout(self.conflict_banner)
        cf.setContentsMargins(12, 8, 12, 8)
        cf.setSpacing(8)
        self.conflict_label = CaptionLabel('', self.conflict_banner)
        self.conflict_label.setWordWrap(True)
        cf.addWidget(self.conflict_label, 1)
        self.conflict_banner.hide()
        rt.addWidget(self.conflict_banner)

        # 搜索框
        self.search_edit = LineEdit(right_top)
        self.search_edit.setPlaceholderText('搜索原词、替换为或备注…')
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._rebuild_rules)
        rt.addWidget(self.search_edit)

        # 快速新增规则卡片（单行紧凑排布；备注与高级匹配可在规则“编辑”中调整）
        add_card = StudioCard(right_top, radius=8, elevated=True)
        ac = QHBoxLayout(add_card)
        ac.setContentsMargins(10, 9, 10, 9)
        ac.setSpacing(6)
        self.add_source = LineEdit(add_card)
        self.add_source.setMinimumWidth(0)
        self.add_source.setFixedHeight(32)
        self.add_source.setPlaceholderText('原词')
        self.add_source.returnPressed.connect(self._add_rule)
        ac.addWidget(self.add_source, 1)
        self.add_action = ComboBox(add_card)
        self.add_action.setFixedHeight(32)
        self.add_action.addItems(['替换', '保留'])
        fit_combo_width(self.add_action, min_width=88)
        self.add_action.currentIndexChanged.connect(self._sync_add_target)
        ac.addWidget(self.add_action)
        self.add_target = LineEdit(add_card)
        self.add_target.setMinimumWidth(0)
        self.add_target.setFixedHeight(32)
        self.add_target.setPlaceholderText('替换为（朗读文字）')
        self.add_target.returnPressed.connect(self._add_rule)
        ac.addWidget(self.add_target, 1)
        self.add_rule_btn = QPushButton('添加', add_card)
        self.add_rule_btn.setFixedHeight(32)
        self.add_rule_btn.setMinimumWidth(64)
        style_accent_soft_button(self.add_rule_btn)
        self.add_rule_btn.clicked.connect(self._add_rule)
        ac.addWidget(self.add_rule_btn)
        self.add_card = add_card
        rt.addWidget(add_card)
        rl.addWidget(right_top)

        # 规则滚动列表
        self.rules_scroll = ScrollArea(self.right_panel)
        configure_reading_scroll(self.rules_scroll)
        self.rules_scroll.setWidgetResizable(True)
        self.rules_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.rules_scroll.setStyleSheet('QScrollArea { background: transparent; border: none; }')
        self.rules_scroll.viewport().setAutoFillBackground(False)

        self.rules_container = QWidget()
        self.rules_container.setObjectName('lexRulesContainer')
        self.rules_container.setStyleSheet('QWidget#lexRulesContainer { background: transparent; }')
        self.rules_layout = QVBoxLayout(self.rules_container)
        self.rules_layout.setContentsMargins(16, 2, 16, 14)
        self.rules_layout.setSpacing(8)
        self.rules_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.rules_scroll.setWidget(self.rules_container)
        rl.addWidget(self.rules_scroll, 1)

        self.splitter.addWidget(self.left_panel)
        self.splitter.addWidget(self.right_panel)
        self.splitter.setSizes([240, 660])
        ws_lay.addWidget(self.splitter)
        root.addWidget(workspace_shell, 1)

        # 底部栏
        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addStretch()
        cancel_btn = PushButton('取消', self)
        cancel_btn.clicked.connect(self.reject)
        footer.addWidget(cancel_btn)
        save_btn = PrimaryPushButton('保存', self)
        save_btn.clicked.connect(self.accept)
        footer.addWidget(save_btn)
        root.addLayout(footer)

        bind_theme_refresh(self, lambda obj: obj._refresh_all())
        self._refresh_all()

    def result_libraries(self) -> list[LexiconLibrary]:
        return copy.deepcopy(self._libraries)

    def _current_library(self) -> LexiconLibrary | None:
        for lib in self._libraries:
            if lib.id == self._current_lib_id:
                return lib
        return self._libraries[0] if self._libraries else None

    def _refresh_all(self, *_, ensure_lib_visible: bool = False, reset_rules_scroll: bool | None = None):
        p = studio_palette()
        muted_css = f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 12px; }}'
        self.subtitle_label.setStyleSheet(muted_css)
        self.left_panel.setStyleSheet(
            f'QWidget#lexLeftPanel {{ background: {p["rail_bg"]};'
            ' border-top-left-radius: 9px; border-bottom-left-radius: 9px; }}'
        )
        self.right_panel.setStyleSheet(
            f'QWidget#lexRightPanel {{ background: {p["canvas_bg"]};'
            ' border-top-right-radius: 9px; border-bottom-right-radius: 9px; }}'
        )
        self._rebuild_lib_list(ensure_selected_visible=ensure_lib_visible)
        self._refresh_conflicts()
        self._rebuild_rules(reset_to_top=reset_rules_scroll)

    def _rebuild_lib_list(self, *, ensure_selected_visible: bool = False):
        self._lib_rows.clear()
        vsb = self.lib_list.verticalScrollBar()
        saved_scroll = vsb.value()
        clear_focus_if_inside(self.lib_list)
        with QSignalBlocker(self.lib_list):
            self.lib_list.clear()
            selected_item = None
            for lib in self._libraries:
                item = QListWidgetItem(self.lib_list)
                item.setData(Qt.ItemDataRole.UserRole, lib.id)
                item.setSizeHint(QSize(0, 38))
                row = _LibraryRowWidget(lib, self.lib_list)
                row.sync(lib)
                row.toggled.connect(self._on_lib_toggled)
                self.lib_list.addItem(item)
                self.lib_list.setItemWidget(item, row)
                self._lib_rows[lib.id] = (item, row)
                if lib.id == self._current_lib_id:
                    selected_item = item
            if selected_item is None and self._libraries:
                self._current_lib_id = self._libraries[0].id
                selected_item = self._lib_rows[self._current_lib_id][0]
            if selected_item is not None:
                self.lib_list.setCurrentItem(selected_item)
                if ensure_selected_visible:
                    self.lib_list.scrollToItem(selected_item)
                else:
                    vsb.setValue(max(vsb.minimum(), min(vsb.maximum(), saved_scroll)))

        has_lib = self._current_library() is not None
        self.rename_lib_btn.setEnabled(has_lib)
        self.delete_lib_btn.setEnabled(has_lib)
        self.add_card.setEnabled(has_lib)

    def _refresh_conflicts(self):
        resolved = resolve_lexicon(self._libraries, [])
        if not resolved.conflicts:
            hide_without_focus_jump(self.conflict_banner)
            return
        details = []
        for cf in resolved.conflicts[:4]:
            libs = ' / '.join(c.origin_name for c in cf.candidates)
            details.append(f'{cf.source}（{libs}）')
        more = f' 等 {len(resolved.conflicts)} 项' if len(resolved.conflicts) > 4 else ''
        p = studio_palette()
        self.conflict_label.setText(
            f'跨词典规则冲突：{", ".join(details)}{more}。冲突词条在解决前不会自动生效，可停用其中一条或在本文稿规则中指定。'
        )
        self.conflict_banner.setStyleSheet(
            f'QWidget#lexConflictBanner {{ background: {p["warn_bg"]}; border-radius: 8px; }}'
            f'QLabel {{ color: {p["warn_fg"]}; background: transparent; }}'
        )
        self.conflict_banner.show()

    def _rebuild_rules(self, *_args, reset_to_top: bool | None = None):
        lib = self._current_library()
        query = self.search_edit.text().strip().casefold()
        rules_key = (lib.id if lib is not None else '', self._action_filter, query)
        should_reset = (rules_key != self._rendered_rules_key) if reset_to_top is None else reset_to_top
        with preserve_scroll(self.rules_scroll, reset_to_top=should_reset):
            self._populate_rules(lib, query)
        self._rendered_rules_key = rules_key

    def _populate_rules(self, lib: LexiconLibrary | None, query: str):
        clear_layout(self.rules_layout)
        p = studio_palette()

        if lib is None:
            self.current_lib_title.setText('词典规则')
            self.current_lib_pill.hide()
            empty = CaptionLabel('点击左侧“新建”创建第一份词典，或从文件导入。', self.rules_container)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setMinimumHeight(160)
            empty.setStyleSheet(f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 12.5px; }}')
            self.rules_layout.addWidget(empty)
            return

        self.current_lib_title.setText(lib.name)
        self.current_lib_pill.set_pill(f'{len(lib.rules)} 条', 'info' if lib.enabled else 'neutral')
        self.current_lib_pill.show()

        resolved = resolve_lexicon(self._libraries, [])
        conflict_keys = {c.source.casefold() for c in resolved.conflicts}

        matched = []
        for rule in lib.rules:
            if self._action_filter != 'all' and rule.action != self._action_filter:
                continue
            if query:
                haystack = f'{rule.source} {rule.target} {rule.note}'.casefold()
                if query not in haystack:
                    continue
            matched.append(rule)

        if not matched:
            msg = '当前筛选下没有规则。' if (query or self._action_filter != 'all') else '此词典暂无规则，可在上方直接添加。'
            empty = CaptionLabel(msg, self.rules_container)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setMinimumHeight(140)
            empty.setStyleSheet(f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 12.5px; }}')
            self.rules_layout.addWidget(empty)
            return

        group_card = GroupedListCard(self.rules_container, radius=8, elevated=True)
        total = len(matched)
        for idx, rule in enumerate(matched):
            is_cf = lib.enabled and rule.enabled and (rule.source.casefold() in conflict_keys)
            row = _LexiconRuleRow(
                rule,
                is_conflict=is_cf,
                is_first=(idx == 0),
                is_last=(idx == total - 1),
                parent=group_card,
            )
            row.changed.connect(self._on_rule_changed)
            row.deleted.connect(self._delete_rule)
            group_card.rows_layout.addWidget(row)
        self.rules_layout.addWidget(group_card)

    def _on_lib_selected(self, current: QListWidgetItem | None, _prev):
        if current is None:
            return
        lib_id = current.data(Qt.ItemDataRole.UserRole)
        if isinstance(lib_id, str) and lib_id != self._current_lib_id:
            self._current_lib_id = lib_id
            self._rebuild_rules()

    def _on_lib_toggled(self, lib_id: str, enabled: bool):
        for lib in self._libraries:
            if lib.id == lib_id:
                lib.enabled = enabled
                if lib_id in self._lib_rows:
                    self._lib_rows[lib_id][1].sync(lib)
                break
        self._refresh_conflicts()
        self._rebuild_rules()

    def _set_filter(self, key: str):
        self._action_filter = key
        with QSignalBlocker(self.filter_switch):
            self.filter_switch.setCurrentItem(key)
        self._rebuild_rules()

    def _sync_add_target(self, index: int):
        is_replace = (index == 0)
        self.add_target.setEnabled(is_replace)
        self.add_target.setPlaceholderText('替换为（朗读文字）' if is_replace else '保持原文无需填写')
        if not is_replace:
            self.add_target.clear()

    def _create_library(self):
        box = _LibraryNameMessageBox('新建个人词典', '', self)
        if box.exec():
            lib = LexiconLibrary(name=box.library_name)
            self._libraries.append(lib)
            self._current_lib_id = lib.id
            self._refresh_all(ensure_lib_visible=True, reset_rules_scroll=True)

    def _rename_library(self):
        lib = self._current_library()
        if lib is None:
            return
        box = _LibraryNameMessageBox('重命名词典', lib.name, self)
        if box.exec():
            lib.name = box.library_name
            self._refresh_all(ensure_lib_visible=False, reset_rules_scroll=False)

    def _delete_library(self):
        lib = self._current_library()
        if lib is None:
            return
        confirm = MessageBox('删除词典', f'确定删除词典“{lib.name}”（含 {len(lib.rules)} 条规则）吗？', self)
        confirm.yesButton.setText('删除')
        confirm.cancelButton.setText('取消')
        if confirm.exec():
            self._libraries = [item for item in self._libraries if item.id != lib.id]
            self._current_lib_id = self._libraries[0].id if self._libraries else ''
            self._refresh_all(ensure_lib_visible=True, reset_rules_scroll=True)

    def _add_rule(self):
        lib = self._current_library()
        if lib is None:
            return
        source = self.add_source.text().strip()
        is_keep = (self.add_action.currentIndex() == 1)
        target = '' if is_keep else self.add_target.text().strip()
        if not source:
            self.add_source.setFocus()
            return
        if not is_keep and not target:
            self.add_target.setFocus()
            return
        new_rule = LexiconRule(source=source, action='keep' if is_keep else 'replace', target=target)
        key = source.casefold()
        inserted = False
        for idx, existing in enumerate(lib.rules):
            if existing.source.casefold() == key:
                lib.rules[idx] = new_rule
                break
        else:
            lib.rules.insert(0, new_rule)
            inserted = True
        self.add_source.clear()
        self.add_target.clear()
        self.add_source.setFocus()
        self._refresh_all(ensure_lib_visible=False, reset_rules_scroll=inserted)

    def _on_rule_changed(self):
        self._refresh_conflicts()
        self._rebuild_rules(reset_to_top=False)

    def _delete_rule(self, rule_id: str):
        lib = self._current_library()
        if lib is None:
            return
        lib.rules = [r for r in lib.rules if r.id != rule_id]
        self._refresh_all(ensure_lib_visible=False, reset_rules_scroll=False)

    def _import_json(self):
        path, _ = QFileDialog.getOpenFileName(self, '导入个人词典', '', 'JSON 文件 (*.json)')
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8'))
            imported = import_libraries_payload(data)
        except Exception as exc:
            self._notify('error', '导入失败', str(exc))
            return
        self._libraries.extend(imported)
        self._current_lib_id = imported[0].id
        self._refresh_all(ensure_lib_visible=True, reset_rules_scroll=True)
        self._notify('success', '导入成功', f'已导入 {len(imported)} 组词典。')

    def _export_json(self):
        if not self._libraries:
            self._notify('warning', '暂无可导出词典', '请先新建或导入至少一组个人词典。')
            return
        path, _ = QFileDialog.getSaveFileName(self, '导出个人词典', 'ai_lexicon.json', 'JSON 文件 (*.json)')
        if not path:
            return
        try:
            payload = export_libraries_payload(self._libraries)
            Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError as exc:
            self._notify('error', '导出失败', str(exc))
            return
        self._notify('success', '导出成功', f'已保存 {len(self._libraries)} 组词典至：{path}')

    def _notify(self, kind: str, title: str, content: str):
        fn = {'success': InfoBar.success, 'warning': InfoBar.warning, 'error': InfoBar.error}[kind]
        fn(title=title, content=content, orient=Qt.Orientation.Horizontal,
           isClosable=True, position=InfoBarPosition.TOP, duration=4000, parent=self)
