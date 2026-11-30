"""审校场景管理对话框：查看内置场景，创建与编辑自定义审校场景。"""

from __future__ import annotations

from uuid import uuid4

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    ComboBox,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    ListWidget,
    MessageBox,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    setCustomStyleSheet,
)

from app.ai_studio.prompts import BUILTIN_SCENARIOS, StudioScenario
from ui.dialogs.ai_studio.widgets import (
    PANEL_HEADER_HEIGHT,
    StatusPill,
    ThemedSplitter,
    WorkspaceShell,
    bind_theme_refresh,
    clear_focus_if_inside,
    fit_combo_width,
    make_divider,
    make_muted_section_title,
    studio_palette,
    style_micro_action_button,
    style_studio_text_edit,
)
from ui.dialogs.base import ThemedDialog
from ui.scrolling import configure_reading_scroll

_MODE_LABELS = {
    'patch': '局部替换',
    'rewrite': '整段改写',
}


class ScenarioManagerDialog(ThemedDialog):
    """查看内置场景，并创建、编辑或删除自定义审校场景。"""

    def __init__(self, custom_scenarios: list[StudioScenario], *, selected_id: str = '', parent=None):
        super().__init__(parent)
        self.setWindowTitle('审校场景')
        self.configure_workspace_size(820, 540, minimum=(680, 440))

        self._customs: list[StudioScenario] = [
            StudioScenario(
                id=s.id, name=s.name, mode=s.mode,
                instruction=s.instruction, description=s.description, builtin=False,
            )
            for s in custom_scenarios
        ]
        self._selected_id = selected_id or BUILTIN_SCENARIOS[0].id
        self._loading = False

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        header = QVBoxLayout()
        header.setSpacing(2)
        header.addWidget(StrongBodyLabel('审校场景', self))
        self.subtitle_label = CaptionLabel('查看内置场景，或创建自定义审校要求。', self)
        self.subtitle_label.setWordWrap(True)
        header.addWidget(self.subtitle_label)
        root.addLayout(header)

        # 一体化双栏外壳，消除硬割裂框线
        workspace_shell = WorkspaceShell(self, radius=10, fill_surface='canvas')
        ws_lay = QVBoxLayout(workspace_shell)
        ws_lay.setContentsMargins(1, 1, 1, 1)
        ws_lay.setSpacing(0)

        self.splitter = ThemedSplitter(
            Qt.Orientation.Horizontal,
            workspace_shell,
            pane_surfaces=('rail', 'canvas'),
            header_line_y=PANEL_HEADER_HEIGHT,
        )

        # 左侧场景列表
        self.left_panel = QWidget(self.splitter)
        self.left_panel.setObjectName('scenarioLeftPanel')
        self.left_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.left_panel.setMinimumWidth(200)
        self.left_panel.setMaximumWidth(256)
        ll = QVBoxLayout(self.left_panel)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(0)

        left_header = QWidget(self.left_panel)
        left_header.setFixedHeight(PANEL_HEADER_HEIGHT)
        list_bar = QHBoxLayout(left_header)
        list_bar.setContentsMargins(14, 0, 8, 0)
        list_bar.setSpacing(6)
        list_bar.addWidget(make_muted_section_title('场景列表', left_header))
        list_bar.addStretch()
        self.new_btn = QPushButton('新建', left_header)
        self.new_btn.setFixedHeight(26)
        style_micro_action_button(self.new_btn, muted=False, icon=FluentIcon.ADD)
        self.new_btn.clicked.connect(self._new_blank)
        list_bar.addWidget(self.new_btn)
        ll.addWidget(left_header)
        ll.addWidget(make_divider(self.left_panel))

        list_wrap = QWidget(self.left_panel)
        lw_lay = QVBoxLayout(list_wrap)
        lw_lay.setContentsMargins(6, 8, 2, 8)
        lw_lay.setSpacing(0)
        self.list_widget = ListWidget(list_wrap)
        configure_reading_scroll(self.list_widget)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        list_style = 'ListWidget { background: transparent; border: none; padding: 0; }'
        setCustomStyleSheet(self.list_widget, list_style, list_style)
        self.list_widget.currentItemChanged.connect(self._on_selected)
        lw_lay.addWidget(self.list_widget, 1)
        ll.addWidget(list_wrap, 1)

        # 右侧详情/编辑区
        self.right_panel = QWidget(self.splitter)
        self.right_panel.setObjectName('scenarioRightPanel')
        self.right_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        rl = QVBoxLayout(self.right_panel)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)

        # 与左栏齐平的 46px 顶栏（按内置/自定义切换只读头或编辑头）
        right_header = QWidget(self.right_panel)
        right_header.setFixedHeight(PANEL_HEADER_HEIGHT)
        rhh = QHBoxLayout(right_header)
        rhh.setContentsMargins(16, 0, 12, 0)
        rhh.setSpacing(0)

        self.readonly_header = QWidget(right_header)
        rh_top = QHBoxLayout(self.readonly_header)
        rh_top.setContentsMargins(0, 0, 0, 0)
        rh_top.setSpacing(6)
        self.readonly_title = StrongBodyLabel('', self.readonly_header)
        rh_top.addWidget(self.readonly_title)
        self.builtin_pill = StatusPill('内置', 'neutral', self.readonly_header)
        rh_top.addWidget(self.builtin_pill)
        self.readonly_mode_pill = StatusPill('', 'info', self.readonly_header)
        rh_top.addWidget(self.readonly_mode_pill)
        rh_top.addStretch()
        self.clone_btn = QPushButton('复制为自定义', self.readonly_header)
        self.clone_btn.setFixedHeight(26)
        style_micro_action_button(self.clone_btn, muted=False, icon=FluentIcon.COPY)
        self.clone_btn.clicked.connect(self._clone_current)
        rh_top.addWidget(self.clone_btn)
        rhh.addWidget(self.readonly_header, 1)

        self.edit_header = QWidget(right_header)
        eh = QHBoxLayout(self.edit_header)
        eh.setContentsMargins(0, 0, 0, 0)
        eh.setSpacing(8)
        self.name_edit = LineEdit(self.edit_header)
        self.name_edit.setMinimumWidth(0)
        self.name_edit.setFixedHeight(32)
        self.name_edit.setPlaceholderText('场景名称')
        self.name_edit.textChanged.connect(self._on_form_edited)
        eh.addWidget(self.name_edit, 1)

        self.mode_combo = ComboBox(self.edit_header)
        self.mode_combo.setFixedHeight(32)
        self.mode_combo.addItems([_MODE_LABELS['patch'], _MODE_LABELS['rewrite']])
        self.mode_combo.setToolTip('局部替换：仅替换易误读片段；整段改写：按段润色或精简')
        fit_combo_width(self.mode_combo, min_width=114)
        self.mode_combo.currentIndexChanged.connect(self._on_form_edited)
        eh.addWidget(self.mode_combo)

        self.clone_custom_btn = QPushButton('', self.edit_header)
        self.clone_custom_btn.setFixedSize(28, 28)
        self.clone_custom_btn.setToolTip('复制当前场景')
        style_micro_action_button(self.clone_custom_btn, muted=True, icon=FluentIcon.COPY)
        self.clone_custom_btn.clicked.connect(self._clone_current)
        eh.addWidget(self.clone_custom_btn)

        self.delete_btn = QPushButton('', self.edit_header)
        self.delete_btn.setFixedSize(28, 28)
        self.delete_btn.setToolTip('删除当前场景')
        style_micro_action_button(self.delete_btn, muted=True, icon=FluentIcon.DELETE)
        self.delete_btn.clicked.connect(self._delete_current)
        eh.addWidget(self.delete_btn)
        rhh.addWidget(self.edit_header, 1)

        rl.addWidget(right_header)
        rl.addWidget(make_divider(self.right_panel))

        right_body = QWidget(self.right_panel)
        rb = QVBoxLayout(right_body)
        rb.setContentsMargins(16, 12, 16, 14)
        rb.setSpacing(8)

        self.readonly_desc = CaptionLabel('', right_body)
        self.readonly_desc.setWordWrap(True)
        self.readonly_desc.setMinimumWidth(0)
        rb.addWidget(self.readonly_desc)

        rb.addWidget(make_muted_section_title('审校指令', right_body))
        self.instr_edit = PlainTextEdit(right_body)
        self._refresh_instr_style = style_studio_text_edit(
            self.instr_edit, readonly=None, font_px=13.5, doc_margin=10,
        )
        self.instr_edit.setPlaceholderText('描述希望 AI 如何审校或改写讲稿…')
        self.instr_edit.textChanged.connect(self._on_form_edited)
        rb.addWidget(self.instr_edit, 1)
        rl.addWidget(right_body, 1)

        self.splitter.addWidget(self.left_panel)
        self.splitter.addWidget(self.right_panel)
        self.splitter.setSizes([216, 572])
        ws_lay.addWidget(self.splitter)
        root.addWidget(workspace_shell, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addStretch()
        cancel_btn = PushButton('取消', self)
        cancel_btn.clicked.connect(self.reject)
        footer.addWidget(cancel_btn)
        ok_btn = PrimaryPushButton('保存', self)
        ok_btn.clicked.connect(self._save_and_close)
        footer.addWidget(ok_btn)
        root.addLayout(footer)

        self._apply_theme_tones()
        bind_theme_refresh(self, lambda obj: obj._apply_theme_tones())
        self._rebuild_list(ensure_selected_visible=True)
        self._load_form()

    def _apply_theme_tones(self):
        p = studio_palette()
        muted_css = f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 12px; }}'
        self.subtitle_label.setStyleSheet(muted_css)
        self.readonly_desc.setStyleSheet(muted_css)
        self.readonly_title.setStyleSheet(
            f'QLabel {{ color: {p["text"]}; background: transparent; font-size: 15px; font-weight: 600; }}'
        )
        self.left_panel.setStyleSheet(
            f'QWidget#scenarioLeftPanel {{ background: {p["rail_bg"]};'
            ' border-top-left-radius: 9px; border-bottom-left-radius: 9px; }}'
        )
        self.right_panel.setStyleSheet(
            f'QWidget#scenarioRightPanel {{ background: {p["canvas_bg"]};'
            ' border-top-right-radius: 9px; border-bottom-right-radius: 9px; }}'
        )

    def result_custom_scenarios(self) -> list[StudioScenario]:
        return list(self._customs)

    @property
    def selected_scenario_id(self) -> str:
        return self._selected_id

    def _all_items(self) -> list[StudioScenario]:
        return list(BUILTIN_SCENARIOS) + self._customs

    def _find(self, sid: str) -> StudioScenario | None:
        for s in self._all_items():
            if s.id == sid:
                return s
        return None

    def _rebuild_list(self, *, ensure_selected_visible: bool = False):
        vsb = self.list_widget.verticalScrollBar()
        saved_scroll = vsb.value()
        clear_focus_if_inside(self.list_widget)
        with QSignalBlocker(self.list_widget):
            self.list_widget.clear()
            target_item = None
            for sc in self._all_items():
                item = QListWidgetItem(sc.name or '未命名场景', self.list_widget)
                item.setData(Qt.ItemDataRole.UserRole, sc.id)
                self.list_widget.addItem(item)
                if sc.id == self._selected_id:
                    target_item = item
            if target_item is not None:
                self.list_widget.setCurrentItem(target_item)
                if ensure_selected_visible:
                    self.list_widget.scrollToItem(target_item)
                else:
                    vsb.setValue(max(vsb.minimum(), min(vsb.maximum(), saved_scroll)))

    def _load_form(self):
        sc = self._find(self._selected_id) or BUILTIN_SCENARIOS[0]
        self._selected_id = sc.id
        editable = not sc.builtin

        self._loading = True
        try:
            self.readonly_header.setVisible(not editable)
            self.edit_header.setVisible(editable)

            if editable:
                with QSignalBlocker(self.name_edit), QSignalBlocker(self.mode_combo):
                    self.name_edit.setText(sc.name)
                    self.name_edit.setCursorPosition(0)
                    self.mode_combo.setCurrentIndex(0 if sc.mode == 'patch' else 1)
                self.readonly_desc.hide()
            else:
                self.readonly_title.setText(sc.name)
                self.readonly_mode_pill.set_pill(_MODE_LABELS.get(sc.mode, '整段改写'), 'info')
                self.readonly_desc.setText(sc.description)
                self.readonly_desc.setVisible(bool(sc.description))

            self.instr_edit.setReadOnly(not editable)
            self._refresh_instr_style()
            with QSignalBlocker(self.instr_edit):
                self.instr_edit.setPlainText(sc.instruction)
        finally:
            self._loading = False

    def _on_selected(self, current: QListWidgetItem | None, _prev):
        if current is None:
            return
        sid = current.data(Qt.ItemDataRole.UserRole)
        if isinstance(sid, str) and sid != self._selected_id:
            self._selected_id = sid
            self._load_form()

    def _on_form_edited(self, *_):
        if self._loading:
            return
        self._sync_current_to_model()

    def _sync_current_to_model(self) -> StudioScenario | None:
        for idx, item in enumerate(self._customs):
            if item.id == self._selected_id:
                raw_name = self.name_edit.text().strip()
                updated = StudioScenario(
                    id=item.id,
                    name=raw_name,
                    mode='patch' if self.mode_combo.currentIndex() == 0 else 'rewrite',
                    description=item.description,
                    instruction=self.instr_edit.toPlainText().strip(),
                    builtin=False,
                )
                self._customs[idx] = updated
                cur_item = self.list_widget.currentItem()
                if cur_item is not None and cur_item.data(Qt.ItemDataRole.UserRole) == item.id:
                    cur_item.setText(raw_name or '未命名场景')
                return updated
        return None

    def _new_blank(self):
        created = StudioScenario(
            id=f'custom-{uuid4().hex[:8]}',
            name='新建场景',
            mode='rewrite',
            instruction='任务目标：\n处理原则：\n1. ',
            builtin=False,
        )
        self._customs.append(created)
        self._selected_id = created.id
        self._rebuild_list(ensure_selected_visible=True)
        self._load_form()
        self.name_edit.setFocus()
        self.name_edit.selectAll()

    def _clone_current(self):
        src = self._find(self._selected_id) or BUILTIN_SCENARIOS[0]
        cloned = StudioScenario(
            id=f'custom-{uuid4().hex[:8]}',
            name=f'{src.name}（副本）',
            mode=src.mode,
            description=src.description,
            instruction=src.instruction,
            builtin=False,
        )
        self._customs.append(cloned)
        self._selected_id = cloned.id
        self._rebuild_list(ensure_selected_visible=True)
        self._load_form()
        self.name_edit.setFocus()
        self.name_edit.selectAll()

    def _delete_current(self):
        sc = self._find(self._selected_id)
        if sc is None or sc.builtin:
            return
        confirm = MessageBox('删除场景', f'确定删除自定义场景“{sc.name or "未命名场景"}”吗？', self)
        confirm.yesButton.setText('删除')
        confirm.cancelButton.setText('取消')
        if confirm.exec():
            self._customs = [item for item in self._customs if item.id != sc.id]
            self._selected_id = BUILTIN_SCENARIOS[0].id
            self._rebuild_list(ensure_selected_visible=True)
            self._load_form()

    def _save_and_close(self):
        self._sync_current_to_model()
        for sc in self._customs:
            if not sc.name or not sc.instruction:
                self._selected_id = sc.id
                self._rebuild_list(ensure_selected_visible=True)
                self._load_form()
                InfoBar.warning(
                    title='信息不完整', content='请填写场景名称与审校指令。',
                    orient=Qt.Orientation.Horizontal, isClosable=True,
                    position=InfoBarPosition.TOP, duration=3000, parent=self,
                )
                if not sc.name:
                    self.name_edit.setFocus()
                else:
                    self.instr_edit.setFocus()
                return
        self.accept()
