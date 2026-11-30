"""独立的 AI 讲稿审校工作台主窗口（三栏文档中心架构）。"""

from __future__ import annotations

import copy
import time

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QLayout, QPushButton, QVBoxLayout, QWidget
from qfluentwidgets import (
    Action,
    CaptionLabel,
    ComboBox,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    MessageBox,
    MessageBoxBase,
    PrimaryPushButton,
    PrimarySplitPushButton,
    PushButton,
    RoundMenu,
    SplitPushButton,
    SubtitleLabel,
    TransparentPushButton,
    TransparentToolButton,
    VerticalSeparator,
)

from app.ai_studio.cache import StudioCache
from app.ai_studio.lexicon import (
    LexiconLibrary,
    LexiconRule,
    ResolvedLexicon,
    _default_whole_word,
    find_matches,
    parse_libraries,
    term_occurrence_summary,
)
from app.ai_studio.model import (
    EditSuggestion,
    ReadingOption,
    StudioSession,
    WordReadingResult,
    scan_lexicon_suggestions,
)
from app.ai_studio.profiles import (
    active_profile_from_settings,
    load_profiles_from_settings,
    save_profiles_to_settings,
)
from app.ai_studio.prompts import (
    StudioScenario,
    all_scenarios,
    find_scenario,
)
from app.ai_studio.script import ScriptDocument, parse_slide
from tasks.ai_studio_task import StudioOptimizeTask, StudioWordReadingTask
from ui import theme
from ui.dialogs.ai_studio.canvas import ScriptCanvas, WordSelectionContext
from ui.dialogs.ai_studio.exchange_dialog import ExternalExchangeDialog
from ui.dialogs.ai_studio.inspector import StudioInspector
from ui.dialogs.ai_studio.lexicon_dialog import LexiconManagerDialog
from ui.dialogs.ai_studio.llm_dialog import StudioLLMConfigDialog
from ui.dialogs.ai_studio.navigator import PageNavigator
from ui.dialogs.ai_studio.preview import StudioAudioPreview
from ui.dialogs.ai_studio.scenario_dialog import ScenarioManagerDialog
from ui.dialogs.ai_studio.widgets import (
    PANEL_HEADER_HEIGHT,
    ElidedCaptionLabel,
    StudioCard,
    ThemedSplitter,
    WorkspaceShell,
    bind_theme_refresh,
    fit_combo_width,
    hide_without_focus_jump,
    studio_palette,
    style_micro_action_button,
)
from ui.dialogs.base import ThemedDialog, show_error_details
from ui.icons import FluentSystemIcon, SystemIcon


class _PickLibraryMessageBox(MessageBoxBase):
    """存在多个个人词典时，选择规则写入目标词典的轻量弹窗。"""

    def __init__(self, rule_desc: str, libraries: list[LexiconLibrary], parent=None):
        super().__init__(parent)
        self.titleLabel = SubtitleLabel('存入个人词典', self)
        self.desc_label = CaptionLabel(f'规则：{rule_desc}', self)
        self.desc_label.setWordWrap(True)
        self.combo = ComboBox(self)
        for lib in libraries:
            suffix = '' if lib.enabled else '（未启用）'
            self.combo.addItem(f'{lib.name}{suffix}', userData=lib.id)
        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.desc_label)
        self.viewLayout.addWidget(self.combo)
        self.yesButton.setText('存入')
        self.cancelButton.setText('取消')
        self.widget.setMinimumWidth(360)

    @property
    def selected_library_id(self) -> str:
        return str(self.combo.currentData() or '')


class AIStudioDialog(ThemedDialog):
    """以讲稿为中心的三栏 AI 审校工作台。

    左栏管理页面范围与审阅进度，中栏呈现行内修订/双栏对照/直接编辑、划词查读法与分段试听，
    右栏整合修改建议卡片、AI 流式过程与选词读法/词典规则。
    """

    def __init__(
        self,
        notes: dict[int, str],
        mark: str,
        app_settings,
        parent=None,
        *,
        cache_identity: str = '',
        tts_engine=None,
        playback_bus=None,
        on_settings_changed=None,
    ):
        super().__init__(parent)
        self.setWindowTitle('AI 讲稿审校')
        self.configure_workspace_size(1280, 800, minimum=(980, 620))

        self._app_settings = app_settings
        self._on_settings_changed = on_settings_changed
        self._cache_identity = cache_identity
        self._cache = StudioCache(cache_identity) if cache_identity else None

        self.document = ScriptDocument(notes, mark)
        self._libraries: list[LexiconLibrary] = parse_libraries(app_settings.get('ai_studio_lexicons'))
        self._custom_scenarios: list[StudioScenario] = [
            s for s in all_scenarios(app_settings.get('ai_studio_scenarios')) if not s.builtin
        ]

        default_scenario = str(app_settings.get('ai_studio_scenario') or 'pronunciation')
        self.session = StudioSession(
            self.document,
            scenario_id=default_scenario,
        )
        if self._cache is not None:
            saved_draft = self._cache.get_draft()
            if saved_draft:
                self.session.restore_from_draft(saved_draft)

        self._selected_suggestion_id = ''
        self._running_task: StudioWordReadingTask | StudioOptimizeTask | None = None
        self._pending_lookup_ctx: WordSelectionContext | None = None
        self._task_started_at = 0.0
        self._task_total_pages = 0
        self._task_done_pages = 0
        self._task_stage = ''
        self._pending_close_code: int | None = None
        self._applied_mapping: dict[int, str] = {}
        self._is_rollback = False
        self._audition_label_text = ''

        # 独立 TTS 试听播放器
        self._can_audition = tts_engine is not None
        self._preview = StudioAudioPreview(tts_engine, playback_bus, self) if self._can_audition else None
        if self._preview is not None:
            self._preview.changed.connect(self._sync_audition_bar)
            self._preview.failed.connect(self._on_audition_failed)
            self._preview.closed.connect(self._on_preview_closed)

        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._tick_elapsed)

        self._build_ui()
        self._bind_shortcuts()
        self._sync_scenarios_combo()
        self._sync_model_button()

        resolved = self._resolved_lexicon()
        self.navigator.bind(self.session)
        self.canvas.bind(self.session)
        self.inspector.bind(self.session, resolved)
        self._refresh_footer()
        self._refresh_more_menu_state()

        self._apply_chrome()
        bind_theme_refresh(self, lambda obj: obj._apply_chrome())

    # ---- 公开结果接口 ----

    def get_applied_notes(self) -> dict[int, str]:
        return dict(self._applied_mapping)

    def is_rollback(self) -> bool:
        return self._is_rollback

    def record_application(self, before: dict[int, str], after_revision: str) -> None:
        """在主页成功写回讲稿后记录回退快照，供下次打开时一键撤回。"""
        self.session.last_application = {
            'before': {str(k): v for k, v in before.items()},
            'after_revision': after_revision,
        }
        self._save_draft(after_revision=after_revision, changed_pages=before)

    def record_rollback(self, after_revision: str) -> None:
        self.session.last_application = {}
        self._save_draft(after_revision=after_revision, changed_pages=self._applied_mapping)

    # ---- 界面搭建 ----

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setHorizontalSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        # 顶栏命令条：与原版配音审听一致，直接置于窗口底色之上
        self.toolbar_host = QWidget(self)
        self.toolbar_host.setObjectName('aiStudioToolbar')
        tb = QHBoxLayout(self.toolbar_host)
        tb.setContentsMargins(0, 0, 0, 0)
        tb.setSpacing(8)

        self.scenario_combo = ComboBox(self.toolbar_host)
        self.scenario_combo.setMinimumWidth(148)
        self.scenario_combo.currentIndexChanged.connect(self._on_scenario_changed)
        tb.addWidget(self.scenario_combo)

        self.run_split_btn = PrimarySplitPushButton(self.toolbar_host)
        self.run_split_btn.setIcon(FluentIcon.SEND)
        self.run_split_btn.setText('开始优化')
        self.run_split_btn.clicked.connect(lambda: self._start_optimize())
        self.run_menu = RoundMenu(parent=self)
        self.run_menu.addAction(Action('仅优化当前页', triggered=self._optimize_current_page))
        self.run_menu.addSeparator()
        self.run_menu.addAction(Action('跳过缓存重新优化已选页', triggered=lambda: self._start_optimize(bypass_cache=True)))
        self.run_split_btn.setFlyout(self.run_menu)
        tb.addWidget(self.run_split_btn)

        self.stop_btn = PushButton(SystemIcon.STOP, '停止处理', self.toolbar_host)
        self.stop_btn.clicked.connect(self._stop_running_task)
        self.stop_btn.hide()
        tb.addWidget(self.stop_btn)

        self.extra_toggle_btn = TransparentPushButton(FluentIcon.EDIT, '补充要求', self.toolbar_host)
        self.extra_toggle_btn.setToolTip('添加本次优化的额外语气、受众或保留说明')
        self.extra_toggle_btn.clicked.connect(self._toggle_extra_bar)
        tb.addWidget(self.extra_toggle_btn)

        tb.addStretch()

        self.model_btn = SplitPushButton(self.toolbar_host)
        self.model_btn.setIcon(FluentSystemIcon.MODEL)
        self.model_btn.setText('配置接口')
        self.model_btn.setToolTip('点击配置大模型接口协议、地址、密钥与模型')
        self.model_btn.clicked.connect(self._open_llm_config)
        self.model_menu = RoundMenu(parent=self)
        self.model_btn.setFlyout(self.model_menu)
        tb.addWidget(self.model_btn)

        sep = VerticalSeparator(self.toolbar_host)
        sep.setFixedHeight(18)
        tb.addWidget(sep)

        self.lexicon_btn = TransparentPushButton(FluentIcon.DICTIONARY, '词典', self.toolbar_host)
        self.lexicon_btn.setToolTip('管理个人词典，支持多组词典开关、导入导出与冲突检测')
        self.lexicon_btn.clicked.connect(self._open_lexicon_dialog)
        tb.addWidget(self.lexicon_btn)

        self.external_btn = TransparentPushButton(FluentIcon.SHARE, '外部 AI', self.toolbar_host)
        self.external_btn.setToolTip('导出完整提示词到外部 AI 对话，或将结果导回审阅画布')
        self.external_btn.clicked.connect(self._open_exchange_dialog)
        tb.addWidget(self.external_btn)

        self.more_btn = TransparentToolButton(FluentIcon.MORE, self.toolbar_host)
        self.more_btn.setFixedSize(32, 32)
        self.more_btn.setToolTip('更多操作')
        self.more_menu = RoundMenu(parent=self)
        self.more_menu.addAction(Action('管理审校场景…', triggered=self._open_scenario_manager))
        self.more_menu.addAction(Action('离线套用词典', triggered=self._apply_lexicon_offline))
        self.more_menu.addSeparator()
        self.rollback_action = Action('撤回上次写回', triggered=self._trigger_rollback)
        self.more_menu.addAction(self.rollback_action)
        self.more_btn.clicked.connect(
            lambda: self.more_menu.exec(self.more_btn.mapToGlobal(self.more_btn.rect().bottomLeft()))
        )
        tb.addWidget(self.more_btn)

        root.addWidget(self.toolbar_host)

        # 可折叠“补充要求”单行卡片
        self.extra_bar = StudioCard(self, radius=8, elevated=True)
        self.extra_bar.setObjectName('aiStudioExtraBar')
        eb = QHBoxLayout(self.extra_bar)
        eb.setContentsMargins(12, 6, 8, 6)
        eb.setSpacing(8)
        self.extra_label = CaptionLabel('补充要求', self.extra_bar)
        eb.addWidget(self.extra_label)
        self.extra_edit = LineEdit(self.extra_bar)
        self.extra_edit.setPlaceholderText('可选，填写本次优化的受众、语气或需保留的表达')
        self.extra_edit.setClearButtonEnabled(True)
        self.extra_edit.setText(self.session.extra_instruction)
        self.extra_edit.textChanged.connect(self._on_extra_changed)
        eb.addWidget(self.extra_edit, 1)
        extra_close = QPushButton('', self.extra_bar)
        extra_close.setFixedSize(26, 26)
        extra_close.setToolTip('收起补充要求栏')
        style_micro_action_button(extra_close, muted=True, icon=FluentIcon.CLOSE)
        eb.addWidget(extra_close)
        self.extra_bar.setVisible(bool(self.session.extra_instruction))
        self._on_extra_changed(self.session.extra_instruction)
        extra_close.clicked.connect(self.extra_bar.hide)
        root.addWidget(self.extra_bar)

        self.workspace_card = WorkspaceShell(self, radius=10, fill_surface='canvas')
        ws_layout = QVBoxLayout(self.workspace_card)
        ws_layout.setContentsMargins(1, 1, 1, 1)
        ws_layout.setSpacing(0)

        self.splitter = ThemedSplitter(
            Qt.Orientation.Horizontal,
            self.workspace_card,
            pane_surfaces=('rail', 'canvas', 'rail'),
            header_line_y=PANEL_HEADER_HEIGHT,
        )

        self.navigator = PageNavigator(self.splitter)
        self.navigator.page_selected.connect(self._on_page_selected)
        self.navigator.scope_changed.connect(self._refresh_footer)

        self.canvas = ScriptCanvas(can_audition=self._can_audition, parent=self.splitter)
        self.canvas.suggestion_selected.connect(self._on_canvas_suggestion_selected)
        self.canvas.manual_edit_saved.connect(self._on_manual_saved)
        self.canvas.manual_edit_cleared.connect(self._on_manual_cleared)
        self.canvas.audition_requested.connect(self._start_audition)
        self.canvas.optimize_page_requested.connect(self._optimize_single_page)
        self.canvas.view_error_requested.connect(self._show_page_error_detail)
        self.canvas.word_lookup_requested.connect(self._on_canvas_word_lookup)

        self.inspector = StudioInspector(can_audition=self._can_audition, parent=self.splitter)
        self.inspector.suggestion_selected.connect(self._on_inspector_suggestion_selected)
        self.inspector.suggestion_status_changed.connect(self._on_suggestion_status_changed)
        self.inspector.suggestion_edited.connect(self._on_suggestion_edited)
        self.inspector.similar_status_requested.connect(self._on_similar_status_requested)
        self.inspector.save_suggestion_to_lexicon.connect(self._save_suggestion_to_lexicon)
        self.inspector.bulk_status_requested.connect(self._on_bulk_status_requested)
        self.inspector.audition_requested.connect(self._start_audition)
        self.inspector.word_lookup_requested.connect(self._on_inspector_word_lookup)
        self.inspector.reading_apply_single.connect(self._on_reading_apply_single)
        self.inspector.reading_apply_deck.connect(self._on_reading_apply_deck)
        self.inspector.reading_save_personal.connect(self._on_reading_save_personal)
        self.inspector.apply_lexicon_requested.connect(self._apply_lexicon_offline)
        self.inspector.open_lexicon_dialog_requested.connect(self._open_lexicon_dialog)
        self.inspector.deck_rule_added.connect(self._on_deck_rule_added)
        self.inspector.deck_rule_toggled.connect(self._on_deck_rule_toggled)
        self.inspector.deck_rule_removed.connect(self._on_deck_rule_removed)
        self.inspector.deck_rule_save_personal.connect(self._save_deck_rule_to_personal)
        self.inspector.jump_to_page.connect(self._jump_to_page)
        self.inspector.view_last_error_requested.connect(self._show_last_process_error)

        self.splitter.addWidget(self.navigator)
        self.splitter.addWidget(self.canvas)
        self.splitter.addWidget(self.inspector)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 3)
        self.splitter.setStretchFactor(2, 1)
        self.splitter.setSizes([224, 712, 344])
        ws_layout.addWidget(self.splitter)
        root.addWidget(self.workspace_card, 1)

        # 底部状态与提交栏
        self.footer_host = QWidget(self)
        self.footer_host.setObjectName('aiStudioFooter')
        ft = QHBoxLayout(self.footer_host)
        ft.setContentsMargins(0, 0, 0, 0)
        ft.setSpacing(8)

        self.undo_btn = TransparentPushButton(SystemIcon.UNDO, '撤销', self.footer_host)
        self.undo_btn.setToolTip('撤销上一步审校操作（Ctrl+Z）')
        self.undo_btn.clicked.connect(self._undo)
        ft.addWidget(self.undo_btn)

        self.redo_btn = TransparentPushButton(SystemIcon.REDO, '重做', self.footer_host)
        self.redo_btn.setToolTip('重做已撤销的操作（Ctrl+Y）')
        self.redo_btn.clicked.connect(self._redo)
        ft.addWidget(self.redo_btn)

        ft_sep = VerticalSeparator(self.footer_host)
        ft_sep.setFixedHeight(18)
        ft.addWidget(ft_sep)

        self.audition_bar = QWidget(self.footer_host)
        self.audition_bar.setObjectName('aiStudioAuditionBar')
        ab = QHBoxLayout(self.audition_bar)
        ab.setContentsMargins(10, 2, 6, 2)
        ab.setSpacing(6)
        self.audition_status = ElidedCaptionLabel('', self.audition_bar)
        self.audition_status.setMinimumWidth(90)
        ab.addWidget(self.audition_status)
        self.audition_stop_btn = TransparentPushButton(SystemIcon.STOP, '停止', self.audition_bar)
        self.audition_stop_btn.setFixedHeight(24)
        self.audition_stop_btn.clicked.connect(self._stop_audition)
        ab.addWidget(self.audition_stop_btn)
        self.audition_bar.hide()
        ft.addWidget(self.audition_bar)

        self.summary_label = ElidedCaptionLabel('', self.footer_host)
        ft.addWidget(self.summary_label, 1)

        self.close_btn = PushButton('关闭', self.footer_host)
        self.close_btn.clicked.connect(self.reject)
        ft.addWidget(self.close_btn)

        self.apply_btn = PrimaryPushButton(FluentIcon.ACCEPT, '应用到讲稿', self.footer_host)
        self.apply_btn.clicked.connect(self._apply_changes)
        ft.addWidget(self.apply_btn)
        root.addWidget(self.footer_host)

    def _bind_shortcuts(self):
        QShortcut(QKeySequence.StandardKey.Undo, self, activated=self._undo)
        QShortcut(QKeySequence.StandardKey.Redo, self, activated=self._redo)
        QShortcut(QKeySequence('Ctrl+Y'), self, activated=self._redo)
        QShortcut(QKeySequence('Alt+Up'), self, activated=lambda: self._step_page(-1))
        QShortcut(QKeySequence('Alt+Down'), self, activated=lambda: self._step_page(1))
        QShortcut(QKeySequence('Ctrl+Return'), self, activated=self._shortcut_run)

    def _apply_chrome(self, *_):
        p = studio_palette()
        self.extra_label.setStyleSheet(f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 12px; }}')
        self.summary_label.setStyleSheet(
            f'QLabel {{ color: {p["text_secondary"]}; background: transparent; font-size: 12.5px; }}'
        )
        self.audition_bar.setStyleSheet(
            f'QWidget#aiStudioAuditionBar {{ background: {p["info_bg"]};'
            f' border: 1px solid {p["info_border"]}; border-radius: 6px; }}'
            f'QLabel {{ color: {p["info_fg"]}; background: transparent; font-size: 12px; }}'
        )

    # ---- 状态同步 ----

    def _current_scenario(self) -> StudioScenario:
        return find_scenario(self.session.scenario_id, self._custom_scenarios)

    def _resolved_lexicon(self) -> ResolvedLexicon:
        return self.session.resolve_lexicon(self._libraries)

    def _llm_config(self) -> dict:
        return active_profile_from_settings(self._app_settings).to_request_config()

    def _sync_scenarios_combo(self):
        items = all_scenarios(self._custom_scenarios)
        with QSignalBlocker(self.scenario_combo):
            self.scenario_combo.clear()
            selected_idx = 0
            for idx, sc in enumerate(items):
                self.scenario_combo.addItem(sc.name, userData=sc.id)
                if sc.id == self.session.scenario_id:
                    selected_idx = idx
            self.scenario_combo.setCurrentIndex(selected_idx)
        fit_combo_width(self.scenario_combo, min_width=148, max_width=240, fixed=False)
        cur = self._current_scenario()
        self.session.scenario_id = cur.id
        self.scenario_combo.setToolTip(cur.description or cur.name)

    def _sync_model_button(self):
        profiles, active_id = load_profiles_from_settings(self._app_settings)
        active = next((p for p in profiles if p.id == active_id), profiles[0])

        theme.patch_fluent_menus()
        self.model_menu.clear()
        for prof in profiles:
            label = f'{prof.name} · {prof.model}' if prof.model else f'{prof.name}（未填模型）'
            if prof.id == active.id:
                action = Action(FluentIcon.ACCEPT, label, triggered=lambda _=False, pid=prof.id: self._switch_llm_profile(pid))
            else:
                action = Action(label, triggered=lambda _=False, pid=prof.id: self._switch_llm_profile(pid))
            self.model_menu.addAction(action)
        self.model_menu.addSeparator()
        self.model_menu.addAction(Action(FluentIcon.SETTING, '管理接口配置…', triggered=self._open_llm_config))

        if active.is_ready():
            short = active.model if len(active.model) <= 24 else active.model[:22] + '…'
            self.model_btn.setText(short)
            self.model_btn.setToolTip(
                f'接口：{active.name}（{active.spec.label}）\n'
                f'模型：{active.model}\n'
                '点击管理接口配置，或点击下拉箭头快速切换'
            )
        else:
            self.model_btn.setText('配置接口')
            self.model_btn.setToolTip('点击配置大模型接口协议、地址、密钥与模型')

    def _switch_llm_profile(self, profile_id: str):
        if self._running_task is not None:
            return
        profiles, active_id = load_profiles_from_settings(self._app_settings)
        if profile_id == active_id:
            return
        if not any(p.id == profile_id for p in profiles):
            return
        save_profiles_to_settings(self._app_settings, profiles, profile_id)
        self._notify_settings_changed()
        self._sync_model_button()

    def _refresh_all(self):
        resolved = self._resolved_lexicon()
        self.navigator.refresh()
        self.canvas.refresh()
        self.inspector.refresh(resolved)
        self._refresh_footer()
        self._refresh_more_menu_state()

    def _refresh_footer(self):
        self.undo_btn.setEnabled(self.session.can_undo and self._running_task is None)
        self.redo_btn.setEnabled(self.session.can_redo and self._running_task is None)

        changed = self.session.changed_pages(include_pending=False)
        pending = self.session.total_pending()
        checked = len(self.session.checked_pages & set(self.document.non_empty_pages))

        parts = []
        if changed:
            parts.append(f'已确认 {len(changed)} 页改动')
        if pending:
            parts.append(f'{pending} 条待确认建议')
        if not parts:
            parts.append(f'已勾选 {checked} 页待优化')
        self.summary_label.set_full_text(' · '.join(parts))

        if changed:
            self.apply_btn.setText(f'应用 {len(changed)} 页改动')
        else:
            self.apply_btn.setText('应用到讲稿')
        self.apply_btn.setEnabled(self._running_task is None and (bool(changed) or pending > 0))

    def _refresh_more_menu_state(self):
        last = self.session.last_application
        can_rollback = (
            isinstance(last, dict)
            and last.get('after_revision') == self.document.revision
            and isinstance(last.get('before'), dict)
            and bool(last.get('before'))
        )
        self.rollback_action.setEnabled(can_rollback and self._running_task is None)

    def _set_busy(self, busy: bool):
        if busy:
            hide_without_focus_jump(self.run_split_btn)
            self.stop_btn.show()
        else:
            hide_without_focus_jump(self.stop_btn)
            self.run_split_btn.show()
        self.stop_btn.setEnabled(busy)
        self.scenario_combo.setEnabled(not busy)
        self.extra_edit.setEnabled(not busy)
        self.extra_toggle_btn.setEnabled(not busy)
        self.lexicon_btn.setEnabled(not busy)
        self.external_btn.setEnabled(not busy)
        self.model_btn.setEnabled(not busy)
        self.more_btn.setEnabled(not busy)
        self.canvas.set_busy(busy)
        self.inspector.set_busy(busy)
        self._refresh_footer()
        self._refresh_more_menu_state()

    # ---- 工具栏与页面导航事件 ----

    def _on_scenario_changed(self, _index: int):
        sid = str(self.scenario_combo.currentData() or 'pronunciation')
        self.session.scenario_id = sid
        cur = self._current_scenario()
        self.scenario_combo.setToolTip(cur.description or cur.name)

    def _toggle_extra_bar(self):
        show = self.extra_bar.isHidden()
        if show:
            self.extra_bar.show()
            self.extra_edit.setFocus()
        else:
            hide_without_focus_jump(self.extra_bar)

    def _on_extra_changed(self, text: str):
        self.session.extra_instruction = text.strip()
        self.extra_toggle_btn.setText('补充要求 ●' if self.session.extra_instruction else '补充要求')

    def _on_page_selected(self, page: int):
        self.session.current_page = page
        self._selected_suggestion_id = ''
        self.canvas.set_selected_suggestion('', ensure_visible=False, refresh=False)
        self.inspector.set_selected_suggestion('', ensure_visible=False)
        self.canvas.refresh()
        self.inspector.refresh()

    def _jump_to_page(self, page: int):
        if page in self.document.slides:
            self.session.current_page = page
            self.navigator.select_page(page, emit=False)
            self._on_page_selected(page)

    def _step_page(self, delta: int):
        pages = self.document.pages
        if not pages:
            return
        try:
            idx = pages.index(self.session.current_page)
        except ValueError:
            idx = 0
        nxt = max(0, min(len(pages) - 1, idx + delta))
        if pages[nxt] != self.session.current_page:
            self._jump_to_page(pages[nxt])

    # ---- 审阅与手工编辑 ----

    def _on_canvas_suggestion_selected(self, sug_id: str):
        self.inspector.show_tab('suggestions')
        self._on_suggestion_selected(sug_id, scroll_canvas=False, scroll_inspector=True)

    def _on_inspector_suggestion_selected(self, sug_id: str):
        self._on_suggestion_selected(sug_id, scroll_canvas=True, scroll_inspector=False)

    def _on_suggestion_selected(
        self,
        sug_id: str,
        *,
        scroll_canvas: bool = True,
        scroll_inspector: bool = True,
    ):
        sug = self.session.find_suggestion(sug_id)
        if sug is not None and sug.page != self.session.current_page:
            self.session.current_page = sug.page
            self.navigator.select_page(sug.page, emit=False)
        self._selected_suggestion_id = sug_id
        self.canvas.set_selected_suggestion(sug_id, ensure_visible=scroll_canvas)
        self.inspector.set_selected_suggestion(sug_id, ensure_visible=scroll_inspector)

    def _on_suggestion_status_changed(self, sug_id: str, status: str):
        if self.session.set_suggestion_status(sug_id, status):  # type: ignore[arg-type]
            self._refresh_all()

    def _on_suggestion_edited(self, sug_id: str, new_text: str):
        if self.session.edit_suggestion_replacement(sug_id, new_text):
            self._refresh_all()

    def _on_similar_status_requested(self, sug_id: str, status: str):
        count = self.session.apply_status_to_similar(sug_id, status)  # type: ignore[arg-type]
        if count > 0:
            verb = '采用' if status == 'accepted' else '忽略'
            self._refresh_all()
            self._notify('success', f'已同步{verb}', f'已对全稿 {count} 处同类建议统一{verb}。')

    def _on_bulk_status_requested(self, scope: str, status: str):
        if scope == 'page':
            count = self.session.set_page_pending_status(self.session.current_page, status)  # type: ignore[arg-type]
        else:
            count = self.session.set_all_pending_status(status)  # type: ignore[arg-type]
        if count > 0:
            self._refresh_all()

    def _on_manual_saved(self, page: int, seg_index: int, text: str):
        if self.document.mark and self.document.mark in text:
            self._notify('warning', '片段含有页内分隔符', '请移除分隔符后再保存此段。')
            return
        changed = self.session.set_manual_segment(page, seg_index, text)
        self.canvas.set_edit_draft(page, seg_index, None)
        self._refresh_all()
        if changed:
            self._notify('success', '已保存修改', f'第 {page} 页片段 {seg_index + 1} 已更新。')

    def _on_manual_cleared(self, page: int, seg_index: int):
        if self.session.clear_manual_segment(page, seg_index):
            self.canvas.set_edit_draft(page, seg_index, None)
            self._refresh_all()

    def _undo(self):
        if self._running_task is None and self.session.undo():
            self._refresh_all()

    def _redo(self):
        if self._running_task is None and self.session.redo():
            self._refresh_all()

    # ---- 选词读法与个人词典 ----

    def _on_canvas_word_lookup(self, ctx: WordSelectionContext):
        self._start_word_reading_lookup(ctx, bypass_cache=False)

    def _on_inspector_word_lookup(self, word: str, bypass_cache: bool):
        clean = word.strip()
        if not clean:
            return
        if self._pending_lookup_ctx is not None and self._pending_lookup_ctx.word.casefold() == clean.casefold():
            ctx = self._pending_lookup_ctx
        else:
            ctx = self._build_context_for_typed_word(clean)
        self._start_word_reading_lookup(ctx, bypass_cache=bypass_cache)

    def _build_context_for_typed_word(self, word: str) -> WordSelectionContext:
        """手动输入词语时，优先在当前页查找所在片段，提供自然上下文。"""
        probe = LexiconRule(source=word, action='keep', whole_word=_default_whole_word(word))
        slide = self.document.slides.get(self.session.current_page)
        state = self.session.pages.get(self.session.current_page)
        if slide is not None:
            for seg in slide.segments:
                base_text = (
                    state.manual_segments[seg.seg_index]
                    if state is not None and seg.seg_index in state.manual_segments
                    else seg.text
                )
                if not base_text:
                    continue
                matches = find_matches(base_text, probe)
                if matches:
                    start, end = matches[0]
                    return WordSelectionContext(
                        word=word,
                        page=slide.page,
                        seg_index=seg.seg_index,
                        start=start,
                        end=end,
                        seg_text=base_text,
                    )
        return WordSelectionContext(word=word)

    def _on_reading_apply_single(self, ctx: WordSelectionContext, option: ReadingOption):
        if self._running_task is not None:
            return
        if ctx.page is None or ctx.seg_index is None or ctx.start is None or ctx.end is None:
            return
        state = self.session.pages.get(ctx.page)
        slide = self.document.slides.get(ctx.page)
        if state is None or slide is None or not 0 <= ctx.seg_index < len(slide.segments):
            return
        current_text = state.manual_segments.get(ctx.seg_index, slide.segments[ctx.seg_index].text)
        if current_text != ctx.seg_text:
            self._notify('warning', '此段讲稿已修改', '请重新选中词语并查询读法。')
            return
        was_manual = ctx.seg_index in state.manual_segments
        reason = f'读法（{option.style}）' if option.style else 'AI 读法推荐'
        changed = self.session.apply_word_reading_single(
            ctx.page, ctx.seg_index, ctx.start, ctx.end, option.text, reason=reason,
        )
        if not changed:
            self._notify('warning', '未发生改动', '当前位置已是相同文字，或原文范围已变化。')
            return
        if was_manual and state is not None and ctx.seg_index in state.manual_segments:
            updated_text = state.manual_segments[ctx.seg_index]
            updated_ctx = WordSelectionContext(
                word=ctx.word,
                page=ctx.page,
                seg_index=ctx.seg_index,
                start=ctx.start,
                end=ctx.start + len(option.text),
                seg_text=updated_text,
            )
            self._pending_lookup_ctx = updated_ctx
            self.inspector.update_lookup_context(updated_ctx)
        self._refresh_all()
        self._notify(
            'success', '已替换此处读法',
            f'第 {ctx.page} 页片段 {ctx.seg_index + 1} 已替换为“{option.text}”。',
        )

    def _on_reading_apply_deck(self, word: str, option: ReadingOption, meaning: str):
        if self._running_task is not None:
            return
        reason = f'读法（{option.style}）' if option.style else 'AI 读法推荐'
        pages_count, hit_count = self.session.apply_word_reading_to_deck(
            word,
            option.text,
            keep_original=option.keep_original,
            note=meaning or option.note,
            reason=reason,
        )
        self._refresh_all()
        if option.keep_original:
            extra = f'，并忽略 {hit_count} 处已有改写建议' if hit_count else ''
            self._notify('success', '已设为保持原文', f'已将“{word}”记入本文稿保留规则{extra}。')
        elif hit_count > 0:
            self._notify(
                'success', '已套用全稿读法',
                f'已将全稿 {pages_count} 页共 {hit_count} 处“{word}”替换为“{option.text}”，并记入本文稿规则。',
            )
        else:
            self._notify('success', '已记入本文稿规则', f'已添加规则：“{word}” → “{option.text}”。')

    def _on_reading_save_personal(self, word: str, option: ReadingOption, meaning: str):
        rule = LexiconRule(
            source=word,
            action='keep' if option.keep_original else 'replace',
            target='' if option.keep_original else option.text,
            note=meaning or option.note,
            whole_word=_default_whole_word(word),
        )
        self._save_rule_to_personal_library(rule)

    def _on_deck_rule_added(self, rule: LexiconRule):
        self.session.upsert_deck_rule(rule)
        self._refresh_all()

    def _on_deck_rule_toggled(self, rule_id: str, enabled: bool):
        for rule in self.session.deck_rules:
            if rule.id == rule_id:
                if rule.enabled != enabled:
                    self.session._push_undo()
                    rule.enabled = enabled
                    self.session._mark_affected_pages_stale(rule.source)
                    self._refresh_all()
                break

    def _on_deck_rule_removed(self, rule_id: str):
        if self.session.remove_deck_rule(rule_id):
            self._refresh_all()

    def _save_suggestion_to_lexicon(self, sug_id: str):
        sug = self.session.find_suggestion(sug_id)
        if sug is None or not sug.original.strip():
            return
        action = 'keep' if not sug.replacement.strip() else 'replace'
        rule = LexiconRule(
            source=sug.original.strip(),
            action=action,
            target=sug.replacement.strip() if action == 'replace' else '',
            note=sug.reason,
        )
        self._save_rule_to_personal_library(rule)

    def _save_deck_rule_to_personal(self, rule: LexiconRule):
        self._save_rule_to_personal_library(copy.deepcopy(rule))

    def _save_rule_to_personal_library(self, rule: LexiconRule):
        if not self._libraries:
            target_lib = LexiconLibrary(name='我的词典')
            self._libraries.append(target_lib)
        elif len(self._libraries) == 1:
            target_lib = self._libraries[0]
        else:
            desc = f'{rule.source} → {rule.target}' if rule.action == 'replace' else f'{rule.source}（保持原文）'
            picker = _PickLibraryMessageBox(desc, self._libraries, self)
            if not picker.exec():
                return
            lib_id = picker.selected_library_id
            target_lib = next((lib for lib in self._libraries if lib.id == lib_id), self._libraries[0])

        key = rule.source.casefold()
        for idx, existing in enumerate(target_lib.rules):
            if existing.source.casefold() == key:
                target_lib.rules[idx] = rule
                break
        else:
            target_lib.rules.insert(0, rule)

        self._persist_preferences()
        self._refresh_all()
        self._notify('success', '已存入个人词典', f'规则“{rule.source}”已保存到“{target_lib.name}”。')

    def _apply_lexicon_offline(self):
        if self._running_task is not None:
            return
        pages = sorted(self.session.checked_pages & set(self.document.non_empty_pages))
        if not pages:
            self._notify('warning', '未选择页面', '请先在“页面”中勾选要处理的页面。')
            return
        resolved = self._resolved_lexicon()
        found = scan_lexicon_suggestions(self.document, pages, resolved)
        if not found:
            self._notify('warning', '未命中词典规则', '当前已启用的替换规则在所选页面中未找到需要替换的词条。')
            return
        total = 0
        for page, sugs in found.items():
            self.session.merge_page_suggestions(page, sugs, source='lexicon', record_undo=(total == 0))
            total += len(sugs)
        self._refresh_all()
        self.inspector.show_tab('suggestions')
        self._notify('success', '已生成词典建议', f'离线命中 {len(found)} 页共 {total} 处替换建议，可在右侧确认采用。')

    # ---- 子弹窗 ----

    def _open_lexicon_dialog(self):
        dialog = LexiconManagerDialog(self._libraries, parent=self)
        if dialog.exec():
            self._libraries = dialog.result_libraries()
            self._persist_preferences()
            self._refresh_all()
            self._notify('success', '词典已更新', '已保存个人词典设置。')
        dialog.deleteLater()

    def _open_exchange_dialog(self):
        pages = sorted(self.session.checked_pages & set(self.document.non_empty_pages))
        if not pages:
            pages = list(self.document.non_empty_pages)
        dialog = ExternalExchangeDialog(
            self.document,
            pages,
            self._current_scenario(),
            self._resolved_lexicon(),
            extra_instruction=self.session.extra_instruction,
            parent=self,
        )
        if dialog.exec() and dialog.imported_result is not None:
            res = dialog.imported_result
            total = 0
            for page, sugs in res.by_page.items():
                self.session.merge_page_suggestions(
                    page, sugs, source='ai', scenario_id=self.session.scenario_id,
                    record_undo=(total == 0),
                )
                total += len(sugs)
            self._refresh_all()
            self.inspector.show_tab('suggestions')
            guard_msg = f'（拦截 {len(res.guarded_terms)} 处保留词）' if res.guarded_terms else ''
            self._notify(
                'success', '已导入外部 AI 建议',
                f'共导入 {len(res.by_page)} 页 {total} 条建议{guard_msg}。',
            )
        dialog.deleteLater()

    def _open_scenario_manager(self):
        dialog = ScenarioManagerDialog(
            self._custom_scenarios, selected_id=self.session.scenario_id, parent=self,
        )
        if dialog.exec():
            self._custom_scenarios = dialog.result_custom_scenarios()
            self.session.scenario_id = dialog.selected_scenario_id
            self._persist_preferences()
            self._sync_scenarios_combo()
        dialog.deleteLater()

    def _open_llm_config(self):
        box = StudioLLMConfigDialog(self._app_settings, self)
        if box.exec():
            box.apply_to_settings()
            self._notify_settings_changed()
        box.deleteLater()
        self._sync_model_button()

    # ---- AI 任务调度 ----

    def _ensure_llm_ready(self) -> dict | None:
        cfg = self._llm_config()
        if not cfg['base_url'] or not cfg['model']:
            self._notify('warning', '请先配置接口', '未填写服务地址或模型名称，也可使用“外部 AI”免配置协作。')
            self._open_llm_config()
            cfg = self._llm_config()
            if not cfg['base_url'] or not cfg['model']:
                return None
        return cfg

    def _shortcut_run(self):
        if self._running_task is None:
            self._start_optimize()

    def _optimize_current_page(self):
        self._optimize_single_page(self.session.current_page)

    def _optimize_single_page(self, page: int):
        if page not in self.document.non_empty_pages:
            self._notify('warning', '当前页为空', '空白页无需优化，请选择其他页面。')
            return
        self._start_optimize(target_pages=[page])

    def _start_word_reading_lookup(self, ctx: WordSelectionContext, *, bypass_cache: bool = False):
        if self._running_task is not None:
            self._notify('warning', '正在处理中', '请等待当前 AI 任务完成或点击“停止处理”。')
            return
        word = ctx.word.strip()
        if not word:
            return

        self.inspector.show_tab('readings')
        cfg = self._ensure_llm_ready()
        if cfg is None:
            with QSignalBlocker(self.inspector.word_input):
                self.inspector.word_input.setText(word)
            return

        _, _, examples = term_occurrence_summary(self.document, word, max_examples=3)
        primary_context = ctx.seg_text.strip() if ctx.seg_text else (examples[0] if examples else '')
        existing_rule = self._resolved_lexicon().find_rule(word)

        task = StudioWordReadingTask(
            word,
            cfg,
            context=primary_context,
            surrounding_examples=examples,
            existing_rule=existing_rule,
            cache_identity=self._cache_identity,
            bypass_cache=bypass_cache,
            parent=self,
        )
        task.stage_changed.connect(self._on_task_stage)
        task.trace_started.connect(self.inspector.start_trace)
        task.stream_connected.connect(self.inspector.mark_stream_connected)
        task.stream_delta.connect(self.inspector.append_stream)
        task.completed.connect(self._on_word_reading_completed)
        task.failed.connect(self._on_word_reading_failed)
        task.cancelled_signal.connect(self._on_word_reading_cancelled)
        task.finished.connect(self._on_task_finished)

        self._running_task = task
        self._pending_lookup_ctx = ctx
        self._task_started_at = time.monotonic()
        self._task_total_pages = 0
        self._task_done_pages = 0
        self._task_stage = f'正在为“{word}”推荐读法…'

        self._set_busy(True)
        self.inspector.start_word_lookup(ctx)
        self.inspector.start_process(self._task_stage, model=cfg['model'], total_steps=0)
        cache_tag = '（跳过缓存）' if bypass_cache else ''
        self.inspector.append_log(f'开始为“{word}”推荐读法{cache_tag}')
        self._elapsed_timer.start()
        task.start()

    def _start_optimize(
        self,
        *,
        target_pages: list[int] | None = None,
        bypass_cache: bool = False,
    ):
        if self._running_task is not None:
            return
        if target_pages is None:
            pages = sorted(self.session.checked_pages & set(self.document.non_empty_pages))
        else:
            pages = [p for p in target_pages if p in self.document.non_empty_pages]
        if not pages:
            self._notify('warning', '未选择页面', '请在左侧至少勾选一个有内容的页面。')
            return
        cfg = self._ensure_llm_ready()
        if cfg is None:
            return

        scenario = self._current_scenario()
        resolved = self._resolved_lexicon()

        for page in pages:
            st = self.session.pages[page]
            st.run_status = 'queued'
            st.error_message = ''
            st.error_detail = ''
        self.navigator.refresh()

        task = StudioOptimizeTask(
            self.document,
            pages,
            scenario,
            resolved,
            cfg,
            extra_instruction=self.session.extra_instruction,
            cache_identity='' if bypass_cache else self._cache_identity,
            parent=self,
        )
        task.stage_changed.connect(self._on_task_stage)
        task.trace_started.connect(self.inspector.start_trace)
        task.stream_connected.connect(self.inspector.mark_stream_connected)
        task.batch_started.connect(self._on_batch_started)
        task.stream_delta.connect(self.inspector.append_stream)
        task.page_ready.connect(self._on_page_ready)
        task.page_failed.connect(self._on_page_failed)
        task.failed.connect(self._on_optimize_failed)
        task.finished_summary.connect(self._on_optimize_finished)
        task.finished.connect(self._on_task_finished)

        self._running_task = task
        self._task_started_at = time.monotonic()
        self._task_total_pages = len(pages)
        self._task_done_pages = 0
        self._task_stage = f'准备使用“{scenario.name}”优化 {len(pages)} 页…'

        self._set_busy(True)
        self.inspector.show_tab('process')
        self.inspector.start_process(self._task_stage, model=cfg['model'], total_steps=len(pages))
        cache_tag = '（跳过缓存）' if bypass_cache else ''
        self.inspector.append_log(f'开始优化 {len(pages)} 页 · 场景：{scenario.name}{cache_tag}')
        self._elapsed_timer.start()
        task.start()

    def _stop_running_task(self):
        if self._running_task is None:
            return
        self.stop_btn.setEnabled(False)
        self._running_task.requestInterruption()
        self._on_task_stage('正在停止处理…')
        self.inspector.append_log('已请求停止处理，等待当前请求结束…')

    def _tick_elapsed(self):
        if self._running_task is None:
            return
        elapsed = max(1, int(time.monotonic() - self._task_started_at))
        self.inspector.update_process(
            self._task_stage,
            completed=self._task_done_pages if self._task_total_pages else None,
            total=self._task_total_pages if self._task_total_pages else None,
            elapsed=elapsed,
        )

    def _on_task_stage(self, text: str):
        if self._running_task is not None and self._running_task.isInterruptionRequested():
            text = '正在停止处理…'
        self._task_stage = text
        elapsed = int(time.monotonic() - self._task_started_at)
        self.inspector.update_process(
            text,
            completed=self._task_done_pages if self._task_total_pages else None,
            total=self._task_total_pages if self._task_total_pages else None,
            elapsed=elapsed,
        )

    def _on_batch_started(self, pages: list[int], index: int, total: int):
        for p in pages:
            if p in self.session.pages:
                self.session.pages[p].run_status = 'running'
        self.navigator.refresh()
        span = f'第 {pages[0]} 页' if len(pages) == 1 else f'第 {pages[0]}-{pages[-1]} 页'
        self.inspector.append_log(f'处理第 {index}/{total} 批（{span}）')

    def _on_page_ready(self, page: int, suggestions: list[EditSuggestion], from_cache: bool, guarded: list[str]):
        self._task_done_pages += 1
        self.session.merge_page_suggestions(
            page, suggestions, source='ai', scenario_id=self.session.scenario_id, record_undo=False,
        )
        tag = ' [命中缓存]' if from_cache else ''
        guard_note = f'（拦截保留词：{", ".join(guarded)}）' if guarded else ''
        self.inspector.append_log(f'第 {page} 页完成：{len(suggestions)} 条建议{tag}{guard_note}')
        self.navigator.refresh()
        if page == self.session.current_page:
            self.canvas.refresh()
        self.inspector.refresh()
        self._refresh_footer()
        self._tick_elapsed()

    def _on_page_failed(self, page: int, message: str, detail: str):
        self._task_done_pages += 1
        st = self.session.pages.get(page)
        if st is not None:
            st.run_status = 'error'
            st.error_message = message
            st.error_detail = detail
        self.inspector.append_log(f'第 {page} 页失败：{message}', error_detail=detail)
        self.navigator.refresh()
        if page == self.session.current_page:
            self.canvas.refresh()
        self._tick_elapsed()

    def _on_word_reading_completed(self, result: WordReadingResult):
        elapsed = max(1, int(time.monotonic() - self._task_started_at))
        cache_hint = '（命中缓存）' if result.from_cache else ''
        self.inspector.finish_process(
            f'已生成「{result.word}」读法方案',
            f'耗时 {elapsed} 秒 · {len(result.options)} 套方案{cache_hint}',
        )
        self.inspector.append_log(f'“{result.word}”读法推荐完成{cache_hint}：共 {len(result.options)} 套方案')
        self.inspector.set_word_reading_result(result, self._pending_lookup_ctx)
        self.inspector.show_tab('readings')

    def _on_word_reading_failed(self, message: str, detail: str):
        self.inspector.finish_process('读法推荐失败', message, status='error')
        self.inspector.append_log(f'读法推荐失败：{message}', error_detail=detail)
        self.inspector.set_word_reading_error(message)
        self._notify('error', '读法推荐失败', message)

    def _on_word_reading_cancelled(self):
        self.inspector.finish_process('已取消读法推荐', status='cancelled')
        self.inspector.append_log('已取消读法推荐')
        self.inspector.cancel_word_lookup()

    def _on_optimize_finished(self, summary: dict):
        # 清理残留排队状态
        for state in self.session.pages.values():
            if state.run_status in ('queued', 'running'):
                state.run_status = 'idle'

        elapsed = max(1, int(time.monotonic() - self._task_started_at))
        succeeded = int(summary.get('succeeded') or 0)
        failed = int(summary.get('failed') or 0)
        cached = int(summary.get('cached_pages') or 0)
        skipped = int(summary.get('skipped_edits') or 0)
        cancelled = bool(summary.get('cancelled'))
        guarded = summary.get('guarded_terms') or []

        meta_parts = [f'耗时 {elapsed} 秒', f'成功 {succeeded} 页']
        if cached:
            meta_parts.append(f'缓存命中 {cached} 页')
        if failed:
            meta_parts.append(f'失败 {failed} 页')
        if guarded:
            meta_parts.append(f'遵循 {len(guarded)} 条保留规则')
        if skipped:
            meta_parts.append(f'跳过 {skipped} 条无效建议')

        if cancelled:
            stage = '已停止优化'
        elif failed and not succeeded:
            stage = '优化失败'
        elif failed:
            stage = '优化完成（部分页面失败）'
        else:
            stage = '优化完成'
        status = 'cancelled' if cancelled else ('error' if failed and succeeded == 0 else 'done')
        self.inspector.finish_process(stage, ' · '.join(meta_parts), status=status)
        self.inspector.append_log(f'{stage}：{"，".join(meta_parts)}')
        self._refresh_all()

        if cancelled:
            self._notify('warning', '已停止优化', f'已完成 {succeeded} 页，已保留已生成的审校建议。')
        elif failed and succeeded == 0:
            self._notify('error', '优化失败', '所选页面均未成功生成结果，请在右侧“过程”页查看错误详情。')
        elif failed:
            self._notify('warning', '部分页面优化失败', f'成功 {succeeded} 页，失败 {failed} 页，可单独重试失败页。')
            if self.session.total_pending() > 0:
                self.inspector.show_tab('suggestions')
        else:
            cache_note = f'（其中 {cached} 页命中缓存）' if cached else ''
            pending = self.session.total_pending()
            self._notify('success', '优化完成', f'共处理 {succeeded} 页{cache_note}，当前有 {pending} 条待确认建议。')
            if pending > 0:
                self.inspector.show_tab('suggestions')

    def _on_optimize_failed(self, message: str, detail: str):
        for state in self.session.pages.values():
            if state.run_status in ('queued', 'running'):
                state.run_status = 'idle'
        self.inspector.finish_process('优化失败', message, status='error')
        self.inspector.append_log(message, error_detail=detail)
        self._refresh_all()
        self._notify('error', '优化失败', message)

    def _on_task_finished(self):
        self._elapsed_timer.stop()
        task = self._running_task
        self._running_task = None
        if task is not None:
            task.deleteLater()
        self._set_busy(False)
        if self._pending_close_code is not None:
            code = self._pending_close_code
            self._pending_close_code = None
            self._close_when_idle(code)

    # ---- 错误详情查看 ----

    def _show_page_error_detail(self, page: int):
        st = self.session.pages.get(page)
        if st and (st.error_detail or st.error_message):
            show_error_details(self, st.error_detail or st.error_message)

    def _show_last_process_error(self):
        if self.inspector.last_error_detail:
            show_error_details(self, self.inspector.last_error_detail)

    # ---- 分段试听 ----

    def _start_audition(self, text: str, label: str):
        if self._preview is None or not text.strip():
            return
        if self._preview.playing():
            self._preview.stop()
        self._audition_label_text = label
        self._preview.start(text)
        self._sync_audition_bar()

    def _stop_audition(self):
        if self._preview is not None:
            self._preview.stop()
            self._sync_audition_bar()

    def _sync_audition_bar(self):
        if self._preview is None:
            return
        busy = self._preview.busy()
        playing = self._preview.playing()
        if busy:
            self.audition_status.set_full_text(f'正在生成试听 · {self._audition_label_text}')
            self.audition_bar.show()
        elif playing:
            self.audition_status.set_full_text(f'正在试听 · {self._audition_label_text}')
            self.audition_bar.show()
        else:
            self.audition_bar.hide()

    def _on_audition_failed(self, message: str):
        self._sync_audition_bar()
        self._notify('error', '试听失败', message)

    def _on_preview_closed(self):
        if self._pending_close_code is not None and self._running_task is None:
            code = self._pending_close_code
            self._pending_close_code = None
            self._finalize_close(code)

    # ---- 应用与撤回 ----

    def _has_unsaved_edits(self) -> bool:
        draft = self.canvas.first_edit_draft()
        if draft is None:
            return False
        page, seg_index = draft
        self._jump_to_page(page)
        self.canvas.focus_edit_draft(seg_index)
        return True

    def _apply_changes(self):
        if self._running_task is not None:
            return
        if self._has_unsaved_edits():
            self._notify('warning', '有片段尚未保存', '请先保存当前片段的修改，再应用到讲稿。')
            return
        confirmed = self.session.build_applied_notes(include_pending=False)
        pending = self.session.total_pending()
        adopt_all = False

        if not confirmed and pending > 0:
            box = MessageBox(
                '存在待确认建议',
                f'目前有 {pending} 条待确认建议尚未采用。是否全部采用并立即写回讲稿？',
                self,
            )
            box.yesButton.setText('全部采用并应用')
            box.cancelButton.setText('返回查看')
            if not box.exec():
                return
            adopt_all = True
            confirmed = self.session.build_applied_notes(include_pending=True)
        elif confirmed and pending > 0:
            cleared = sum(self.session.pages[page].pending_count for page in confirmed)
            detail = (
                f'写回后，这些页面上剩余的 {cleared} 条待确认建议将被清除。'
                if cleared
                else '其他页面的待确认建议可稍后继续处理。'
            )
            box = MessageBox(
                '确认应用已采用改动',
                f'当前已确认 {len(confirmed)} 页改动，另有 {pending} 条待确认建议。\n{detail}',
                self,
            )
            box.yesButton.setText(f'仅应用 {len(confirmed)} 页已确认改动')
            box.cancelButton.setText('返回查看')
            if not box.exec():
                return

        if not confirmed:
            self._notify('warning', '暂无已确认改动', '请先采用至少一条修改建议或手动编辑段落。')
            return

        for number, text in confirmed.items():
            revised = parse_slide(number, text, self.document.mark)
            if revised.is_empty:
                self._notify('warning', f'第 {number} 页讲稿为空', '请保留要写回的讲稿内容。')
                return
            original = self.document.slide(number)
            if (len(revised.segments), revised.had_trailing_mark) != (len(original.segments), original.had_trailing_mark):
                self._notify('warning', f'第 {number} 页的分段有变化', '请检查片段文字中的页内分隔符。')
                return

        if adopt_all:
            self.session.set_all_pending_status('accepted')
        self._applied_mapping = confirmed
        self._is_rollback = False
        self.accept()

    def _trigger_rollback(self):
        if self._has_unsaved_edits():
            self._notify('warning', '有片段尚未保存', '请先保存当前片段的修改，再撤回讲稿。')
            return
        last = self.session.last_application
        if not isinstance(last, dict) or last.get('after_revision') != self.document.revision:
            return
        raw_before = last.get('before') or {}
        mapping = {int(k): v for k, v in raw_before.items() if str(k).isdigit() and isinstance(v, str)}
        if not mapping:
            return
        box = MessageBox(
            '撤回上次写回的讲稿',
            f'将把上次通过本工作台修改的 {len(mapping)} 页讲稿恢复为写回前的原文，是否继续？',
            self,
        )
        box.yesButton.setText('确认撤回')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        self._applied_mapping = mapping
        self._is_rollback = True
        self.accept()

    # ---- 持久化与优雅关闭 ----

    def _notify_settings_changed(self):
        if callable(self._on_settings_changed):
            self._on_settings_changed()

    def _persist_preferences(self):
        self._app_settings.set('ai_studio_lexicons', [lib.to_dict() for lib in self._libraries])
        self._app_settings.set('ai_studio_scenarios', [sc.to_dict() for sc in self._custom_scenarios])
        self._app_settings.set('ai_studio_scenario', self.session.scenario_id)
        self._notify_settings_changed()

    def _save_draft(self, *, after_revision: str | None = None, changed_pages=()):
        if self._cache is not None:
            draft = self.session.to_draft_dict()
            if after_revision is not None:
                draft['document_revision'] = after_revision
                for page in changed_pages:
                    draft['pages'].pop(str(page), None)
            self._cache.put_draft(draft)

    def done(self, code: int):
        if code == self.DialogCode.Rejected and self.canvas.first_edit_draft() is not None:
            box = MessageBox('有片段尚未保存', '关闭后，未保存的片段文字将被舍弃。', self)
            box.yesButton.setText('舍弃并关闭')
            box.cancelButton.setText('继续编辑')
            if not box.exec():
                return
        if self._running_task is not None:
            self._pending_close_code = code
            self._stop_running_task()
            return
        self._close_when_idle(code)

    def _close_when_idle(self, code: int):
        if self._preview is not None and not self._preview.close():
            self._pending_close_code = code
            return
        self._finalize_close(code)

    def _finalize_close(self, code: int):
        self._persist_preferences()
        self._save_draft()
        super().done(code)

    def _notify(self, kind: str, title: str, content: str):
        fn = {'success': InfoBar.success, 'warning': InfoBar.warning, 'error': InfoBar.error}[kind]
        fn(
            title=title, content=content, orient=Qt.Orientation.Horizontal,
            isClosable=True, position=InfoBarPosition.BOTTOM, duration=4500, parent=self,
        )
