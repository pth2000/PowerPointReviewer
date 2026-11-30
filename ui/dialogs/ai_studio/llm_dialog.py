"""AI 讲稿审校多协议接口配置对话框。

支持管理多套大模型接口档案、按服务商预设快速新建、切换四种主流协议
（OpenAI Chat Completions / OpenAI Responses / Anthropic Messages / Google Gemini）、
调节推理思考强度、配置高级参数以及在后台拉取模型列表与执行流式连通性测试。
"""

from __future__ import annotations

import copy

from PySide6.QtCore import QSignalBlocker, QSize, QStringListModel, Qt, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QCompleter,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    DoubleSpinBox,
    EditableComboBox,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    ListWidget,
    PasswordLineEdit,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    ScrollArea,
    SpinBox,
    StrongBodyLabel,
    setCustomStyleSheet,
)

from app.ai_studio.profiles import (
    PROTOCOLS,
    PROVIDER_PRESETS,
    REASONING_EFFORTS,
    LLMProfile,
    ProviderPreset,
    format_extra_headers,
    load_profiles_from_settings,
    parse_extra_headers,
    protocol_spec,
    resolve_endpoint_url,
    save_profiles_to_settings,
)
from app.logging_setup import log_error
from tasks.ai_studio_task import StudioLLMModelsTask, StudioLLMTestTask
from ui.dialogs.ai_studio.widgets import (
    PANEL_HEADER_HEIGHT,
    StatusPill,
    StudioCard,
    ThemedSplitter,
    WorkspaceShell,
    bind_theme_refresh,
    clear_focus_if_inside,
    fit_combo_width,
    hide_without_focus_jump,
    make_divider,
    make_muted_section_title,
    preserve_scroll,
    scroll_widget_into_view,
    studio_palette,
    style_micro_action_button,
    style_studio_text_edit,
)
from ui.dialogs.base import ThemedDialog, show_error_details
from ui.scrolling import configure_reading_scroll


class _ProfileRowWidget(QWidget):
    """左侧接口列表单行：首行显示名称与协议徽标，次行显示当前模型名。"""

    def __init__(self, profile: LLMProfile, parent=None):
        super().__init__(parent)
        self.profile_id = profile.id
        self._full_name = ''
        self._full_model = ''

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 5, 10, 5)
        root.setSpacing(2)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)

        self.name_label = QLabel('', self)
        self.name_label.setMinimumWidth(0)
        top.addWidget(self.name_label, 1)

        self.proto_pill = StatusPill('', 'neutral', self)
        top.addWidget(self.proto_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(top)

        self.model_label = QLabel('', self)
        self.model_label.setMinimumWidth(0)
        root.addWidget(self.model_label)

        self.sync(profile)

    def sync(self, profile: LLMProfile) -> None:
        p = studio_palette()
        self.profile_id = profile.id
        self._full_name = profile.name
        self._full_model = profile.model or '未填写模型'
        self.name_label.setStyleSheet(
            f'QLabel {{ color: {p["text"]}; background: transparent;'
            ' font-size: 13px; font-weight: 500; }'
        )
        self.model_label.setStyleSheet(
            f'QLabel {{ color: {p["muted"]};'
            ' background: transparent; font-size: 11.5px; }'
        )
        self.proto_pill.set_pill(profile.spec.short_label, 'neutral')
        tip = f'{profile.name}（{profile.spec.label}）'
        if profile.model:
            tip += f'\n模型：{profile.model}'
        self.setToolTip(tip)
        self._apply_elide()

    def _apply_elide(self) -> None:
        width = max(48, self.width() - 20)
        pill_w = self.proto_pill.sizeHint().width() + 8
        name_avail = max(40, width - pill_w)
        nm = QFontMetrics(self.name_label.font())
        self.name_label.setText(nm.elidedText(self._full_name, Qt.TextElideMode.ElideRight, name_avail))
        mm = QFontMetrics(self.model_label.font())
        self.model_label.setText(mm.elidedText(self._full_model, Qt.TextElideMode.ElideRight, width))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_elide()


class StudioLLMConfigDialog(ThemedDialog):
    """管理多套大模型接口档案与协议参数，并在后台执行模型拉取与连通性测试。"""

    profile_applied = Signal()

    def __init__(self, app_settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle('接口配置')
        self.configure_workspace_size(920, 640, minimum=(760, 520))

        self.app_settings = app_settings
        profiles, active_id = load_profiles_from_settings(app_settings)
        self._profiles: list[LLMProfile] = copy.deepcopy(profiles)
        self._active_id: str = active_id
        self._profile_rows: dict[str, tuple[QListWidgetItem, _ProfileRowWidget]] = {}
        self._cached_models: dict[str, list[str]] = {}
        self._loading_form = False
        self._last_protocol: str = ''
        self._advanced_expanded = False

        self.test_thread: StudioLLMTestTask | None = None
        self.models_thread: StudioLLMModelsTask | None = None
        self._pending_result: int | None = None
        self._test_reasoning = ''
        self._test_content = ''

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # 顶栏标题与功能说明（静态功能说明，不写入运行状态）
        header = QVBoxLayout()
        header.setSpacing(2)
        header.addWidget(StrongBodyLabel('接口配置', self))
        self.subtitle_label = CaptionLabel(
            '支持保存多套大模型接口并在工作台快速切换，兼容 OpenAI Chat / Responses、Anthropic 与 Gemini。',
            self,
        )
        self.subtitle_label.setWordWrap(True)
        header.addWidget(self.subtitle_label)
        root.addLayout(header)

        # 一体化双栏外壳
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

        # ---- 左侧：接口档案列表 ----
        self.left_panel = QWidget(self.splitter)
        self.left_panel.setObjectName('llmLeftPanel')
        self.left_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.left_panel.setMinimumWidth(226)
        self.left_panel.setMaximumWidth(286)
        ll = QVBoxLayout(self.left_panel)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(0)

        left_header = QWidget(self.left_panel)
        left_header.setFixedHeight(PANEL_HEADER_HEIGHT)
        lh = QHBoxLayout(left_header)
        lh.setContentsMargins(14, 0, 8, 0)
        lh.setSpacing(6)
        lh.addWidget(make_muted_section_title('接口列表', left_header))
        lh.addStretch()

        self.new_btn = QPushButton('新建', left_header)
        self.new_btn.setFixedHeight(26)
        style_micro_action_button(self.new_btn, muted=False, icon=FluentIcon.ADD)
        self.new_btn.clicked.connect(self._open_preset_menu)
        lh.addWidget(self.new_btn)
        ll.addWidget(left_header)
        ll.addWidget(make_divider(self.left_panel))

        self._build_preset_menu()

        list_wrap = QWidget(self.left_panel)
        lw_lay = QVBoxLayout(list_wrap)
        lw_lay.setContentsMargins(6, 8, 2, 8)
        lw_lay.setSpacing(0)
        self.profile_list = ListWidget(list_wrap)
        configure_reading_scroll(self.profile_list)
        self.profile_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.profile_list.setResizeMode(ListWidget.ResizeMode.Adjust)
        list_style = (
            'ListWidget { background: transparent; border: none; padding: 0; }'
            'ListWidget::item { padding: 0; margin: 0; }'
        )
        setCustomStyleSheet(self.profile_list, list_style, list_style)
        self.profile_list.currentItemChanged.connect(self._on_profile_selected)
        lw_lay.addWidget(self.profile_list, 1)
        ll.addWidget(list_wrap, 1)

        # ---- 右侧：接口详情与测试 ----
        self.right_panel = QWidget(self.splitter)
        self.right_panel.setObjectName('llmRightPanel')
        self.right_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        rl = QVBoxLayout(self.right_panel)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)

        right_header = QWidget(self.right_panel)
        right_header.setFixedHeight(PANEL_HEADER_HEIGHT)
        rh = QHBoxLayout(right_header)
        rh.setContentsMargins(18, 0, 14, 0)
        rh.setSpacing(8)

        self.detail_title = StrongBodyLabel('', right_header)
        rh.addWidget(self.detail_title)
        self.detail_proto_pill = StatusPill('', 'info', right_header)
        rh.addWidget(self.detail_proto_pill)
        rh.addStretch()

        self.test_button = PushButton('测试连接', right_header)
        self.test_button.setFixedHeight(30)
        self.test_button.setMinimumWidth(96)
        self.test_button.clicked.connect(self.test_connection)
        rh.addWidget(self.test_button)

        self.clone_btn = QPushButton('', right_header)
        self.clone_btn.setFixedSize(28, 28)
        self.clone_btn.setToolTip('复制当前接口配置')
        style_micro_action_button(self.clone_btn, muted=True, icon=FluentIcon.COPY)
        self.clone_btn.clicked.connect(self._clone_current)
        rh.addWidget(self.clone_btn)

        self.delete_btn = QPushButton('', right_header)
        self.delete_btn.setFixedSize(28, 28)
        self.delete_btn.setToolTip('删除当前接口配置')
        style_micro_action_button(self.delete_btn, muted=True, icon=FluentIcon.DELETE)
        self.delete_btn.clicked.connect(self._delete_current)
        rh.addWidget(self.delete_btn)
        rl.addWidget(right_header)
        rl.addWidget(make_divider(self.right_panel))

        # 右侧可滚动表单区
        self.form_scroll = ScrollArea(self.right_panel)
        self.form_scroll.setWidgetResizable(True)
        self.form_scroll.setStyleSheet('QScrollArea { background: transparent; border: none; }')
        configure_reading_scroll(self.form_scroll)

        self.form_host = QWidget(self.form_scroll)
        self.form_host.setStyleSheet('background: transparent;')
        fb = QVBoxLayout(self.form_host)
        fb.setContentsMargins(18, 14, 18, 14)
        fb.setSpacing(12)

        grid_host = QWidget(self.form_host)
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        grid.setColumnMinimumWidth(0, 82)
        grid.setColumnStretch(1, 1)

        # Row 0: 配置名称
        self.name_edit = LineEdit(grid_host)
        self.name_edit.setFixedHeight(32)
        self.name_edit.setPlaceholderText('输入便于区分的配置名称')
        self.name_edit.textChanged.connect(self._on_form_edited)
        grid.addWidget(BodyLabel('配置名称', grid_host), 0, 0)
        grid.addWidget(self.name_edit, 0, 1, 1, 2)

        # Row 1-2: 接口协议 + 协议功能说明
        self.protocol_combo = ComboBox(grid_host)
        self.protocol_combo.setFixedHeight(32)
        for spec in PROTOCOLS:
            self.protocol_combo.addItem(spec.label, userData=spec.id)
        self.protocol_combo.currentIndexChanged.connect(self._on_protocol_changed)
        grid.addWidget(BodyLabel('接口协议', grid_host), 1, 0)
        grid.addWidget(self.protocol_combo, 1, 1, 1, 2)

        self.protocol_desc = CaptionLabel('', grid_host)
        self.protocol_desc.setWordWrap(True)
        self.protocol_desc.setMinimumWidth(0)
        grid.addWidget(self.protocol_desc, 2, 1, 1, 2)

        # Row 3-4: 服务地址 + 请求地址预览
        self.base_url_edit = LineEdit(grid_host)
        self.base_url_edit.setFixedHeight(32)
        self.base_url_edit.textChanged.connect(self._on_connection_field_changed)
        grid.addWidget(BodyLabel('服务地址', grid_host), 3, 0)
        grid.addWidget(self.base_url_edit, 3, 1, 1, 2)

        self.endpoint_preview = CaptionLabel('', grid_host)
        self.endpoint_preview.setMinimumWidth(0)
        grid.addWidget(self.endpoint_preview, 4, 1, 1, 2)

        # Row 5: API Key
        self.api_key_edit = PasswordLineEdit(grid_host)
        self.api_key_edit.setFixedHeight(32)
        self.api_key_edit.textChanged.connect(self._on_connection_field_changed)
        grid.addWidget(BodyLabel('API Key', grid_host), 5, 0)
        grid.addWidget(self.api_key_edit, 5, 1, 1, 2)

        # Row 6: 模型名称 + 获取模型
        self.model_edit = EditableComboBox(grid_host)
        self.model_edit.setFixedHeight(32)
        self.model_names = QStringListModel(self)
        completer = QCompleter(self.model_names, self.model_edit)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.model_edit.setCompleter(completer)
        self.model_edit.textChanged.connect(self._on_form_edited)

        self.models_button = PushButton('获取模型', grid_host)
        self.models_button.setFixedHeight(32)
        self.models_button.setMinimumWidth(98)
        self.models_button.clicked.connect(self.fetch_models)

        grid.addWidget(BodyLabel('模型名称', grid_host), 6, 0)
        grid.addWidget(self.model_edit, 6, 1)
        grid.addWidget(self.models_button, 6, 2)

        # Row 7: 思考强度 + 请求超时
        params_row = QWidget(grid_host)
        pr = QHBoxLayout(params_row)
        pr.setContentsMargins(0, 2, 0, 0)
        pr.setSpacing(10)

        self.reasoning_combo = ComboBox(params_row)
        self.reasoning_combo.setFixedHeight(32)
        for key, label in REASONING_EFFORTS:
            self.reasoning_combo.addItem(label, userData=key)
        fit_combo_width(self.reasoning_combo, min_width=152, max_width=200, fixed=False)
        self.reasoning_combo.setToolTip('默认不附加额外推理参数，兼容所有服务；需要控制推理耗时时可手动指定档位。')
        self.reasoning_combo.currentIndexChanged.connect(self._on_form_edited)
        pr.addWidget(self.reasoning_combo, 1)

        pr.addSpacing(8)
        pr.addWidget(BodyLabel('请求超时（秒）', params_row))

        self.timeout_spin = SpinBox(params_row)
        self.timeout_spin.setFixedHeight(32)
        self.timeout_spin.setMinimumWidth(124)
        self.timeout_spin.setRange(30, 600)
        self.timeout_spin.valueChanged.connect(self._on_form_edited)
        pr.addWidget(self.timeout_spin)

        grid.addWidget(BodyLabel('思考强度', grid_host), 7, 0)
        grid.addWidget(params_row, 7, 1, 1, 2)

        fb.addWidget(grid_host)

        # 连接测试过程区（独立状态标签 + 可选推理内容；置于高级选项上方，点击测试即可见）
        self.test_card = StudioCard(self.form_host, radius=8, elevated=True)
        tc = QVBoxLayout(self.test_card)
        tc.setContentsMargins(12, 10, 12, 10)
        tc.setSpacing(6)

        test_head = QHBoxLayout()
        test_head.setContentsMargins(0, 0, 0, 0)
        test_head.setSpacing(8)
        test_head.addWidget(make_muted_section_title('连接测试', self.test_card))
        self.test_status_label = CaptionLabel('', self.test_card)
        test_head.addWidget(self.test_status_label, 1)
        self.test_close_btn = QPushButton('', self.test_card)
        self.test_close_btn.setFixedSize(22, 22)
        self.test_close_btn.setToolTip('收起测试记录')
        style_micro_action_button(self.test_close_btn, muted=True, icon=FluentIcon.CLOSE)
        self.test_close_btn.clicked.connect(lambda: hide_without_focus_jump(self.test_card))
        test_head.addWidget(self.test_close_btn)
        tc.addLayout(test_head)

        self.test_trace_edit = PlainTextEdit(self.test_card)
        self.test_trace_edit.setReadOnly(True)
        self.test_trace_edit.setFixedHeight(88)
        self._refresh_trace_style = style_studio_text_edit(
            self.test_trace_edit, readonly=True, font_px=12.0, doc_margin=6,
        )
        self.test_trace_edit.hide()
        tc.addWidget(self.test_trace_edit)

        self.test_card.hide()
        fb.addWidget(self.test_card)

        # 折叠式高级选项
        adv_bar = QHBoxLayout()
        adv_bar.setContentsMargins(0, 2, 0, 0)
        adv_bar.setSpacing(8)
        self.advanced_toggle = QPushButton('高级选项', self.form_host)
        self.advanced_toggle.setFixedHeight(26)
        self.advanced_toggle.clicked.connect(self._toggle_advanced)
        adv_bar.addWidget(self.advanced_toggle)
        self.advanced_badge = StatusPill('已自定义', 'info', self.form_host)
        self.advanced_badge.hide()
        adv_bar.addWidget(self.advanced_badge)
        adv_bar.addStretch()
        fb.addLayout(adv_bar)

        self.advanced_card = StudioCard(self.form_host, radius=8, elevated=True)
        adv_lay = QVBoxLayout(self.advanced_card)
        adv_lay.setContentsMargins(14, 12, 14, 12)
        adv_lay.setSpacing(10)

        adv_top = QHBoxLayout()
        adv_top.setContentsMargins(0, 0, 0, 0)
        adv_top.setSpacing(10)

        self.temp_cb = CheckBox('自定义温度', self.advanced_card)
        self.temp_cb.stateChanged.connect(self._on_advanced_toggle_changed)
        adv_top.addWidget(self.temp_cb)

        self.temp_spin = DoubleSpinBox(self.advanced_card)
        self.temp_spin.setFixedHeight(30)
        self.temp_spin.setMinimumWidth(116)
        self.temp_spin.setRange(0.0, 2.0)
        self.temp_spin.setSingleStep(0.1)
        self.temp_spin.setDecimals(2)
        self.temp_spin.setValue(0.70)
        self.temp_spin.valueChanged.connect(self._on_form_edited)
        adv_top.addWidget(self.temp_spin)

        adv_top.addSpacing(12)

        self.max_tokens_cb = CheckBox('限制最大输出', self.advanced_card)
        self.max_tokens_cb.stateChanged.connect(self._on_advanced_toggle_changed)
        adv_top.addWidget(self.max_tokens_cb)

        self.max_tokens_spin = SpinBox(self.advanced_card)
        self.max_tokens_spin.setFixedHeight(30)
        self.max_tokens_spin.setMinimumWidth(132)
        self.max_tokens_spin.setRange(256, 128000)
        self.max_tokens_spin.setSingleStep(512)
        self.max_tokens_spin.setValue(8192)
        self.max_tokens_spin.valueChanged.connect(self._on_form_edited)
        adv_top.addWidget(self.max_tokens_spin)
        adv_top.addStretch()
        adv_lay.addLayout(adv_top)

        self.headers_hint = CaptionLabel('自定义请求头（可选）', self.advanced_card)
        adv_lay.addWidget(self.headers_hint)

        self.headers_edit = PlainTextEdit(self.advanced_card)
        self.headers_edit.setFixedHeight(74)
        self.headers_edit.setPlaceholderText('每行一条，格式为 Header-Name: Value')
        self._refresh_headers_style = style_studio_text_edit(
            self.headers_edit, readonly=False, font_px=12.5, doc_margin=6,
        )
        self.headers_edit.textChanged.connect(self._on_form_edited)
        adv_lay.addWidget(self.headers_edit)

        self.advanced_card.hide()
        fb.addWidget(self.advanced_card)

        fb.addStretch(1)
        self.form_scroll.setWidget(self.form_host)
        rl.addWidget(self.form_scroll, 1)

        self.splitter.addWidget(self.left_panel)
        self.splitter.addWidget(self.right_panel)
        self.splitter.setSizes([248, 638])
        ws_lay.addWidget(self.splitter)
        root.addWidget(workspace_shell, 1)

        # 底部操作栏
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.footer_summary = CaptionLabel('', self)
        self.footer_summary.setMinimumWidth(0)
        footer.addWidget(self.footer_summary, 1)

        self.cancelButton = PushButton('取消', self)
        self.cancelButton.clicked.connect(self.reject)
        footer.addWidget(self.cancelButton)

        self.yesButton = PrimaryPushButton('确定', self)
        self.yesButton.clicked.connect(self._on_confirm)
        footer.addWidget(self.yesButton)
        root.addLayout(footer)

        self._apply_theme_tones()
        bind_theme_refresh(self, lambda obj: obj._apply_theme_tones())
        self._rebuild_profile_list(ensure_selected_visible=True)
        self._load_active_profile()

    # ---- 预设菜单与档案增删 ----

    def _build_preset_menu(self) -> None:
        self.preset_menu = RoundMenu(parent=self)
        groups = ('custom', 'global', 'china', 'gateway', 'local')
        first_group = True
        for cat in groups:
            items = [p for p in PROVIDER_PRESETS if p.category == cat]
            if not items:
                continue
            if not first_group:
                self.preset_menu.addSeparator()
            first_group = False
            for preset in items:
                self.preset_menu.addAction(
                    Action(preset.name, triggered=lambda _checked=False, pr=preset: self._add_from_preset(pr))
                )

    def _open_preset_menu(self) -> None:
        if self._busy():
            return
        self.preset_menu.exec(self.new_btn.mapToGlobal(self.new_btn.rect().bottomLeft()))

    def add_profile_from_preset(self, preset_id: str) -> LLMProfile:
        """按预设 ID 新增一套接口档案并选中。"""
        preset = next((p for p in PROVIDER_PRESETS if p.id == preset_id), PROVIDER_PRESETS[0])
        return self._add_from_preset(preset)

    def _add_from_preset(self, preset: ProviderPreset) -> LLMProfile:
        self._flush_form_to_current()
        existing_names = {p.name for p in self._profiles}
        profile = LLMProfile.from_preset(preset, existing_names=existing_names)
        self._profiles.append(profile)
        self._active_id = profile.id
        self._rebuild_profile_list(ensure_selected_visible=True)
        self._load_active_profile()
        if preset.id == 'custom':
            self.name_edit.setFocus()
            self.name_edit.selectAll()
        elif preset.requires_key:
            self.api_key_edit.setFocus()
        else:
            self.model_edit.setFocus()
        return profile

    def _clone_current(self) -> None:
        if self._busy():
            return
        self._flush_form_to_current()
        cur = self._current_profile()
        if cur is None:
            return
        existing = {p.name for p in self._profiles}
        base = f'{cur.name}（副本）'
        name = base
        idx = 2
        while name in existing:
            name = f'{cur.name}（副本 {idx}）'
            idx += 1
        cloned = cur.clone(new_name=name)
        pos = self._profiles.index(cur) + 1
        self._profiles.insert(pos, cloned)
        self._active_id = cloned.id
        self._rebuild_profile_list(ensure_selected_visible=True)
        self._load_active_profile()
        self.name_edit.setFocus()
        self.name_edit.selectAll()

    def _delete_current(self) -> None:
        if self._busy() or len(self._profiles) <= 1:
            return
        cur = self._current_profile()
        if cur is None:
            return
        idx = self._profiles.index(cur)
        self._profiles.pop(idx)
        self._cached_models.pop(cur.id, None)
        next_idx = min(idx, len(self._profiles) - 1)
        self._active_id = self._profiles[next_idx].id
        self._rebuild_profile_list(ensure_selected_visible=True)
        self._load_active_profile()

    # ---- 主题与列表渲染 ----

    def _apply_theme_tones(self) -> None:
        p = studio_palette()
        muted_css = f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 12px; }}'
        subtle_css = f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 11.5px; }}'
        self.subtitle_label.setStyleSheet(muted_css)
        self.protocol_desc.setStyleSheet(muted_css)
        self.endpoint_preview.setStyleSheet(subtle_css)
        self.headers_hint.setStyleSheet(muted_css)
        self.test_status_label.setStyleSheet(muted_css)
        self.footer_summary.setStyleSheet(muted_css)
        self.left_panel.setStyleSheet(
            f'QWidget#llmLeftPanel {{ background: {p["rail_bg"]};'
            ' border-top-left-radius: 9px; border-bottom-left-radius: 9px; }}'
        )
        self.right_panel.setStyleSheet(
            f'QWidget#llmRightPanel {{ background: {p["canvas_bg"]};'
            ' border-top-right-radius: 9px; border-bottom-right-radius: 9px; }}'
        )
        self._sync_advanced_toggle_button()
        self._refresh_headers_style()
        self._refresh_trace_style()
        for prof in self._profiles:
            pair = self._profile_rows.get(prof.id)
            if pair is not None:
                pair[1].sync(prof)

    def _sync_advanced_toggle_button(self) -> None:
        icon = FluentIcon.CHEVRON_DOWN_MED if self._advanced_expanded else FluentIcon.CHEVRON_RIGHT_MED
        style_micro_action_button(self.advanced_toggle, muted=True, icon=icon)

    def _current_profile(self) -> LLMProfile | None:
        for prof in self._profiles:
            if prof.id == self._active_id:
                return prof
        return self._profiles[0] if self._profiles else None

    def _rebuild_profile_list(self, *, ensure_selected_visible: bool = False) -> None:
        self._profile_rows.clear()
        vsb = self.profile_list.verticalScrollBar()
        saved_scroll = vsb.value()
        clear_focus_if_inside(self.profile_list)
        with QSignalBlocker(self.profile_list):
            self.profile_list.clear()
            selected_item = None
            for prof in self._profiles:
                item = QListWidgetItem(self.profile_list)
                item.setData(Qt.ItemDataRole.UserRole, prof.id)
                item.setSizeHint(QSize(0, 50))
                row = _ProfileRowWidget(prof, self.profile_list)
                self.profile_list.addItem(item)
                self.profile_list.setItemWidget(item, row)
                self._profile_rows[prof.id] = (item, row)
                if prof.id == self._active_id:
                    selected_item = item
            if selected_item is None and self._profiles:
                self._active_id = self._profiles[0].id
                selected_item = self._profile_rows[self._active_id][0]
            if selected_item is not None:
                self.profile_list.setCurrentItem(selected_item)
                if ensure_selected_visible:
                    self.profile_list.scrollToItem(selected_item)
                else:
                    vsb.setValue(max(vsb.minimum(), min(vsb.maximum(), saved_scroll)))
        self.delete_btn.setEnabled(len(self._profiles) > 1 and not self._busy())

    def _on_profile_selected(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        if current is None or self._busy():
            return
        new_id = str(current.data(Qt.ItemDataRole.UserRole) or '')
        if not new_id or new_id == self._active_id:
            return
        self._flush_form_to_current()
        self._active_id = new_id
        self._load_active_profile()

    # ---- 表单读写 ----

    def _load_active_profile(self) -> None:
        prof = self._current_profile()
        if prof is None:
            return
        self._loading_form = True
        try:
            self._last_protocol = prof.protocol
            with QSignalBlocker(self.name_edit):
                self.name_edit.setText(prof.name)

            with QSignalBlocker(self.protocol_combo):
                proto_idx = max(
                    0,
                    next((i for i, s in enumerate(PROTOCOLS) if s.id == prof.protocol), 0),
                )
                self.protocol_combo.setCurrentIndex(proto_idx)

            with QSignalBlocker(self.base_url_edit):
                self.base_url_edit.setText(prof.base_url)

            with QSignalBlocker(self.api_key_edit):
                self.api_key_edit.setText(prof.api_key)

            cached_models = self._cached_models.get(prof.id, [])
            with QSignalBlocker(self.model_edit):
                self.model_edit.clear()
                if cached_models:
                    self.model_edit.addItems(cached_models)
                self.model_edit.setText(prof.model)
            self.model_names.setStringList(cached_models)

            with QSignalBlocker(self.reasoning_combo):
                eff_idx = max(
                    0,
                    next((i for i, (k, _) in enumerate(REASONING_EFFORTS) if k == prof.reasoning_effort), 0),
                )
                self.reasoning_combo.setCurrentIndex(eff_idx)

            with QSignalBlocker(self.timeout_spin):
                self.timeout_spin.setValue(prof.timeout)

            with QSignalBlocker(self.temp_cb), QSignalBlocker(self.temp_spin):
                has_temp = prof.temperature is not None
                self.temp_cb.setChecked(has_temp)
                self.temp_spin.setValue(prof.temperature if has_temp else 0.70)
                self.temp_spin.setEnabled(has_temp)

            with QSignalBlocker(self.max_tokens_cb), QSignalBlocker(self.max_tokens_spin):
                has_max = prof.max_tokens is not None
                self.max_tokens_cb.setChecked(has_max)
                self.max_tokens_spin.setValue(prof.max_tokens if has_max else 8192)
                self.max_tokens_spin.setEnabled(has_max)

            with QSignalBlocker(self.headers_edit):
                self.headers_edit.setPlainText(format_extra_headers(prof.extra_headers))

            self._set_advanced_expanded(prof.has_advanced_options())
            self._apply_protocol_metadata(prof.protocol)
            self._sync_header_and_summary(prof)
            self.delete_btn.setEnabled(len(self._profiles) > 1 and not self._busy())
            hide_without_focus_jump(self.test_card)
        finally:
            self._loading_form = False
        with preserve_scroll(self.form_scroll, reset_to_top=True):
            pass

    def _apply_protocol_metadata(self, protocol: str) -> None:
        spec = protocol_spec(protocol)
        self.protocol_desc.setText(spec.description)
        self.base_url_edit.setPlaceholderText(spec.url_placeholder)
        self.api_key_edit.setPlaceholderText(spec.key_placeholder)
        self.model_edit.setPlaceholderText(spec.model_placeholder)
        self._update_endpoint_preview()

    def _update_endpoint_preview(self) -> None:
        protocol = str(self.protocol_combo.currentData() or PROTOCOLS[0].id)
        base_url = self.base_url_edit.text().strip()
        model = self.model_edit.text().strip()
        resolved = resolve_endpoint_url(protocol, base_url, model=model)
        if resolved:
            self.endpoint_preview.setText(f'请求地址：{resolved}')
            self.endpoint_preview.setToolTip(resolved)
            self.endpoint_preview.show()
        else:
            self.endpoint_preview.setText('')
            self.endpoint_preview.hide()

    def _sync_header_and_summary(self, prof: LLMProfile) -> None:
        self.detail_title.setText(prof.name)
        self.detail_proto_pill.set_pill(prof.spec.short_label, 'info')
        self.advanced_badge.setVisible(prof.has_advanced_options())
        pair = self._profile_rows.get(prof.id)
        if pair is not None:
            pair[1].sync(prof)
        parts = [prof.name, prof.spec.short_label]
        if prof.model:
            parts.append(prof.model)
        self.footer_summary.setText('当前选用：' + ' · '.join(parts))

    def _flush_form_to_current(self) -> list[str]:
        """将右侧表单当前值写回内存中的当前档案，返回格式有误的请求头行。"""
        prof = self._current_profile()
        if prof is None:
            return []
        headers, invalid = parse_extra_headers(self.headers_edit.toPlainText())
        prof.name = self.name_edit.text().strip() or '未命名接口'
        prof.protocol = str(self.protocol_combo.currentData() or PROTOCOLS[0].id)
        prof.base_url = self.base_url_edit.text().strip()
        prof.api_key = self.api_key_edit.text()
        prof.model = self.model_edit.text().strip()
        prof.reasoning_effort = str(self.reasoning_combo.currentData() or 'auto')
        prof.timeout = int(self.timeout_spin.value())
        prof.temperature = round(float(self.temp_spin.value()), 2) if self.temp_cb.isChecked() else None
        prof.max_tokens = int(self.max_tokens_spin.value()) if self.max_tokens_cb.isChecked() else None
        prof.extra_headers = headers
        return invalid

    def _on_protocol_changed(self, _index: int) -> None:
        if self._loading_form:
            return
        new_proto = str(self.protocol_combo.currentData() or PROTOCOLS[0].id)
        old_default = protocol_spec(self._last_protocol).default_base_url if self._last_protocol else ''
        new_default = protocol_spec(new_proto).default_base_url
        cur_url = self.base_url_edit.text().strip()
        if not cur_url or cur_url == old_default:
            with QSignalBlocker(self.base_url_edit):
                self.base_url_edit.setText(new_default)
        self._last_protocol = new_proto
        self._clear_models()
        self._apply_protocol_metadata(new_proto)
        self._on_form_edited()

    def _on_connection_field_changed(self, *_args) -> None:
        if self._loading_form:
            return
        self._clear_models()
        self._on_form_edited()

    def _on_advanced_toggle_changed(self, *_args) -> None:
        if self._loading_form:
            return
        self.temp_spin.setEnabled(self.temp_cb.isChecked())
        self.max_tokens_spin.setEnabled(self.max_tokens_cb.isChecked())
        self._on_form_edited()

    def _on_form_edited(self, *_args) -> None:
        if self._loading_form:
            return
        self._flush_form_to_current()
        self._update_endpoint_preview()
        prof = self._current_profile()
        if prof is not None:
            self._sync_header_and_summary(prof)

    def _set_advanced_expanded(self, expanded: bool, *, reveal: bool = False) -> None:
        self._advanced_expanded = bool(expanded)
        if self._advanced_expanded:
            self.advanced_card.show()
            if reveal:
                scroll_widget_into_view(self.form_scroll, self.advanced_card)
        else:
            hide_without_focus_jump(self.advanced_card)
        self._sync_advanced_toggle_button()

    def _toggle_advanced(self) -> None:
        self._set_advanced_expanded(not self._advanced_expanded, reveal=True)

    def _clear_models(self) -> None:
        prof = self._current_profile()
        if prof is not None:
            self._cached_models.pop(prof.id, None)
        text = self.model_edit.text()
        with QSignalBlocker(self.model_edit):
            self.model_edit.clear()
            self.model_edit.setText(text)
        self.model_names.setStringList([])

    # ---- 公开读写与持久化 ----

    def current_config(self) -> dict:
        """返回当前选中档案组成的请求配置字典。"""
        self._flush_form_to_current()
        prof = self._current_profile()
        return prof.to_request_config() if prof is not None else {}

    def result_profiles(self) -> tuple[list[LLMProfile], str]:
        """返回编辑后的全部接口档案与当前启用 ID。"""
        self._flush_form_to_current()
        return copy.deepcopy(self._profiles), self._active_id

    def apply_to_settings(self) -> None:
        """将多协议档案与当前启用项写入应用偏好。"""
        profiles, active_id = self.result_profiles()
        save_profiles_to_settings(self.app_settings, profiles, active_id)

    def _on_confirm(self) -> None:
        if self._busy():
            return
        invalid = self._flush_form_to_current()
        if invalid:
            self._set_advanced_expanded(True)
            self.headers_edit.setFocus()
            self._info(
                'warning',
                '自定义请求头格式有误',
                f'请按 “Header-Name: Value” 格式填写（问题行：{invalid[0]}）。',
            )
            return
        self.accept()

    # ---- 后台模型拉取与连接测试 ----

    def _busy(self) -> bool:
        return self.test_thread is not None or self.models_thread is not None

    def _set_busy_controls(self, busy: bool) -> None:
        self.test_button.setEnabled(not busy)
        self.models_button.setEnabled(not busy)
        self.yesButton.setEnabled(not busy)
        self.new_btn.setEnabled(not busy)
        self.clone_btn.setEnabled(not busy)
        self.delete_btn.setEnabled(not busy and len(self._profiles) > 1)
        self.profile_list.setEnabled(not busy)
        self.test_close_btn.setEnabled(not busy)

    def fetch_models(self) -> None:
        if self._busy() or self._pending_result is not None:
            return
        invalid = self._flush_form_to_current()
        if invalid:
            self._set_advanced_expanded(True)
            self._info('warning', '自定义请求头格式有误', f'请修正后再获取模型：{invalid[0]}')
            return
        config = self.current_config()
        if not config.get('base_url'):
            self._info('warning', '请填写服务地址', '填写服务地址后可查询模型列表。')
            self.base_url_edit.setFocus()
            return

        self.models_thread = StudioLLMModelsTask(config, self)
        self.models_button.setText('获取中…')
        self._set_busy_controls(True)
        self.models_thread.completed.connect(self.on_models_finish)
        self.models_thread.finished.connect(lambda task=self.models_thread: self._worker_finished(task))
        self.models_thread.finished.connect(self.models_thread.deleteLater)
        self.models_thread.start()

    def on_models_finish(self, ok: bool, result) -> None:
        if self._pending_result is not None:
            return
        task = self.models_thread
        cur = self.current_config()
        if task is not None and any(
            cur.get(key) != task.llm_config.get(key)
            for key in ('protocol', 'base_url', 'api_key')
        ):
            return
        if not ok:
            self._show_failure('获取模型失败', str(result))
            return

        models = list(result or [])
        prof = self._current_profile()
        if prof is not None:
            self._cached_models[prof.id] = models

        text = self.model_edit.text()
        with QSignalBlocker(self.model_edit):
            self.model_edit.clear()
            if models:
                self.model_edit.addItems(models)
            self.model_edit.setText(text)
        self.model_names.setStringList(models)
        if models:
            self._info('success', '模型列表已更新', f'共 {len(models)} 个模型，可下拉选择或输入关键字筛选。')
        else:
            self._info('warning', '模型列表为空', '可手动填写模型名称，或检查账号的模型权限。')

    def test_connection(self) -> None:
        if self._busy() or self._pending_result is not None:
            return
        invalid = self._flush_form_to_current()
        if invalid:
            self._set_advanced_expanded(True)
            self._info('warning', '自定义请求头格式有误', f'请修正后再测试连接：{invalid[0]}')
            return
        config = self.current_config()
        if not config.get('base_url'):
            self._info('warning', '请填写服务地址', '填写服务地址后再测试连接。')
            self.base_url_edit.setFocus()
            return
        if not config.get('model'):
            self._info('warning', '请填写模型名称', '选择或输入模型名称后再测试连接。')
            self.model_edit.setFocus()
            return

        self._test_reasoning = ''
        self._test_content = ''
        self.test_trace_edit.clear()
        hide_without_focus_jump(self.test_trace_edit)
        self.test_status_label.setText('正在连接接口…')
        self.test_card.show()
        scroll_widget_into_view(self.form_scroll, self.test_card)

        self.test_thread = StudioLLMTestTask(config, self)
        self.test_button.setText('测试中…')
        self._set_busy_controls(True)
        self.test_thread.connected.connect(self._on_test_connected)
        self.test_thread.stream_delta.connect(self.on_test_update)
        self.test_thread.completed.connect(self.on_test_finish)
        self.test_thread.finished.connect(lambda task=self.test_thread: self._worker_finished(task))
        self.test_thread.finished.connect(self.test_thread.deleteLater)
        self.test_thread.start()

    def _on_test_connected(self) -> None:
        if self._pending_result is None and self.test_thread is not None:
            self.test_status_label.setText('已连接接口，等待模型回复…')

    def on_test_update(self, kind: str, text: str) -> None:
        if self._pending_result is not None:
            return
        if kind == 'reasoning':
            self._test_reasoning += text
            self.test_status_label.setText('模型正在思考…')
            if self.test_trace_edit.isHidden():
                self.test_trace_edit.show()
                scroll_widget_into_view(self.form_scroll, self.test_card)
            self.test_trace_edit.setPlainText(self._test_reasoning)
            sb = self.test_trace_edit.verticalScrollBar()
            sb.setValue(sb.maximum())
        else:
            self._test_content += text
            self.test_status_label.setText('正在接收模型回复…')

    def on_test_finish(self, ok: bool, message: str) -> None:
        self.test_status_label.setText('连接正常' if ok else '测试失败')
        if self._pending_result is not None:
            return
        if ok:
            preview = message.strip().replace('\n', ' ')
            if len(preview) > 80:
                preview = preview[:78] + '…'
            self._info('success', '连接正常', f'模型回复：{preview}')
        else:
            self._show_failure('连接失败', message)

    def _worker_finished(self, task) -> None:
        if task is self.test_thread:
            self.test_thread = None
        if task is self.models_thread:
            self.models_thread = None
        if self._pending_result is not None and not self._busy():
            super().done(self._pending_result)
            return
        self.test_button.setText('测试连接')
        self.models_button.setText('获取模型')
        self._set_busy_controls(False)

    def done(self, code: int) -> None:
        if self._busy():
            self._pending_result = code
            self.test_status_label.setText('正在结束请求，请稍候…')
            self.cancelButton.setEnabled(False)
            for task in (self.test_thread, self.models_thread):
                if task is not None:
                    task.requestInterruption()
            return
        super().done(code)

    # ---- 通知与错误详情 ----

    def _show_failure(self, title: str, message: str) -> None:
        bar = self._info('error', title, message.split('\n\n', 1)[0])
        if '\n\n' in message:
            button = PushButton('查看详情', bar)
            button.clicked.connect(lambda: show_error_details(self, message))
            bar.addWidget(button)

    def _info(self, level: str, title: str, text: str):
        if level == 'error':
            log_error(title, text)
        factory = {'success': InfoBar.success, 'warning': InfoBar.warning, 'error': InfoBar.error}[level]
        return factory(
            title=title,
            content=text,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=-1 if level == 'error' else 4000,
            parent=self,
        )
