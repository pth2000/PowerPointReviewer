"""外部 AI 任务导出与结果导入对话框（零 API 也可完整使用审校画布）。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
)

from app.ai_studio.exchange import (
    ImportedExchangeResult,
    export_task_markdown,
    parse_external_result,
)
from app.ai_studio.lexicon import ResolvedLexicon
from app.ai_studio.prompts import StudioScenario
from app.ai_studio.script import ScriptDocument
from ui.dialogs.ai_studio.widgets import (
    SubtleChoiceGroup,
    WorkspaceShell,
    bind_theme_refresh,
    make_divider,
    make_muted_section_title,
    studio_palette,
    style_micro_action_button,
    style_studio_text_edit,
)
from ui.dialogs.base import ThemedDialog


class ExternalExchangeDialog(ThemedDialog):
    """导出与在线接口完全一致的提示词任务，并将外部 AI 回复解析导回审阅工作台。"""

    def __init__(
        self,
        document: ScriptDocument,
        selected_pages: list[int],
        scenario: StudioScenario,
        resolved: ResolvedLexicon,
        *,
        extra_instruction: str = '',
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle('外部 AI 协作')
        self.configure_workspace_size(840, 600, minimum=(680, 460))

        self._document = document
        self._selected_pages = (
            [p for p in document.non_empty_pages if p in set(selected_pages)]
            or list(document.non_empty_pages)
        )
        self._scenario = scenario
        self._resolved = resolved
        self._extra_instruction = extra_instruction
        self._parsed: ImportedExchangeResult | None = None

        self._parse_timer = QTimer(self)
        self._parse_timer.setSingleShot(True)
        self._parse_timer.setInterval(220)
        self._parse_timer.timeout.connect(self._try_parse)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(10)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_col.addWidget(StrongBodyLabel('外部 AI 协作', self))
        self.subtitle_label = CaptionLabel('导出提示词给外部 AI 处理，再将回复导回审阅。', self)
        self.subtitle_label.setWordWrap(True)
        title_col.addWidget(self.subtitle_label)
        top.addLayout(title_col, 1)

        self.mode_switch = SubtleChoiceGroup(self, equal_width=True)
        self.mode_switch.addItem('export', '导出任务', lambda: self._switch_tab('export'))
        self.mode_switch.addItem('import', '导入结果', lambda: self._switch_tab('import'))
        self.mode_switch.setCurrentItem('export')
        top.addWidget(self.mode_switch)
        root.addLayout(top)

        self.stack = QStackedWidget(self)
        self._build_export_page()
        self._build_import_page()
        root.addWidget(self.stack, 1)

        self._apply_theme_tones()
        bind_theme_refresh(self, lambda obj: obj._apply_theme_tones())
        self._refresh_export_text()

    def _apply_theme_tones(self):
        p = studio_palette()
        muted_css = f'QLabel {{ color: {p["muted"]}; background: transparent; font-size: 12px; }}'
        self.subtitle_label.setStyleSheet(muted_css)
        self.export_meta.setStyleSheet(muted_css)
        self.preview_label.setStyleSheet(muted_css)

    @property
    def imported_result(self) -> ImportedExchangeResult | None:
        return self._parsed

    def _switch_tab(self, key: str):
        with QSignalBlocker(self.mode_switch):
            self.mode_switch.setCurrentItem(key)
        self.stack.setCurrentIndex(0 if key == 'export' else 1)

    def _build_export_page(self):
        page = QWidget(self.stack)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        shell = WorkspaceShell(page, radius=10, fill_surface='canvas')
        sl = QVBoxLayout(shell)
        sl.setContentsMargins(1, 1, 1, 1)
        sl.setSpacing(0)

        bar_host = QWidget(shell)
        bar_host.setFixedHeight(40)
        bar = QHBoxLayout(bar_host)
        bar.setContentsMargins(14, 0, 12, 0)
        bar.setSpacing(8)
        bar.addWidget(make_muted_section_title('导出提示词', bar_host))
        bar.addStretch()
        self.export_meta = CaptionLabel('', bar_host)
        bar.addWidget(self.export_meta)
        sl.addWidget(bar_host)
        sl.addWidget(make_divider(shell))

        self.export_view = PlainTextEdit(shell)
        self.export_view.setReadOnly(True)
        style_studio_text_edit(
            self.export_view, readonly=True, borderless=True, monospace=True, font_px=12.5, doc_margin=12,
        )
        sl.addWidget(self.export_view, 1)
        layout.addWidget(shell, 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch()
        save_btn = PushButton('保存文件…', page)
        save_btn.clicked.connect(self._save_export_file)
        actions.addWidget(save_btn)
        copy_btn = PrimaryPushButton('复制任务', page)
        copy_btn.clicked.connect(self._copy_export_text)
        actions.addWidget(copy_btn)
        close_btn = PushButton('关闭', page)
        close_btn.clicked.connect(self.reject)
        actions.addWidget(close_btn)
        layout.addLayout(actions)
        self.stack.addWidget(page)

    def _build_import_page(self):
        page = QWidget(self.stack)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        shell = WorkspaceShell(page, radius=10, fill_surface='canvas')
        sl = QVBoxLayout(shell)
        sl.setContentsMargins(1, 1, 1, 1)
        sl.setSpacing(0)

        bar_host = QWidget(shell)
        bar_host.setFixedHeight(40)
        bar = QHBoxLayout(bar_host)
        bar.setContentsMargins(14, 0, 10, 0)
        bar.setSpacing(4)
        bar.addWidget(make_muted_section_title('外部 AI 回复', bar_host))
        bar.addStretch()
        paste_btn = QPushButton('粘贴', bar_host)
        paste_btn.setFixedHeight(26)
        style_micro_action_button(paste_btn, muted=False, icon=FluentIcon.COPY)
        paste_btn.clicked.connect(self._paste_clipboard)
        bar.addWidget(paste_btn)
        load_btn = QPushButton('读取文件…', bar_host)
        load_btn.setFixedHeight(26)
        style_micro_action_button(load_btn, muted=False, icon=FluentIcon.DOCUMENT)
        load_btn.clicked.connect(self._load_import_file)
        bar.addWidget(load_btn)
        self.clear_btn = QPushButton('清空', bar_host)
        self.clear_btn.setFixedHeight(26)
        self.clear_btn.setEnabled(False)
        style_micro_action_button(self.clear_btn, muted=True, icon=FluentIcon.DELETE)
        self.clear_btn.clicked.connect(self._clear_import)
        bar.addWidget(self.clear_btn)
        sl.addWidget(bar_host)
        sl.addWidget(make_divider(shell))

        self.import_edit = PlainTextEdit(shell)
        style_studio_text_edit(
            self.import_edit, readonly=False, borderless=True, monospace=True, font_px=12.5, doc_margin=12,
        )
        self.import_edit.setPlaceholderText('粘贴外部 AI 的回复内容，自动解析修改建议…')
        self.import_edit.textChanged.connect(self._on_import_text_changed)
        sl.addWidget(self.import_edit, 1)
        layout.addWidget(shell, 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.preview_label = CaptionLabel('粘贴回复后将自动解析', page)
        self.preview_label.setWordWrap(True)
        self.preview_label.setMinimumWidth(0)
        actions.addWidget(self.preview_label, 1)
        cancel_btn = PushButton('取消', page)
        cancel_btn.clicked.connect(self.reject)
        actions.addWidget(cancel_btn)
        self.import_btn = PrimaryPushButton('导入建议', page)
        self.import_btn.clicked.connect(self._confirm_import)
        actions.addWidget(self.import_btn)
        layout.addLayout(actions)
        self.stack.addWidget(page)

    def _refresh_export_text(self):
        text = export_task_markdown(
            self._document,
            self._selected_pages,
            self._scenario,
            self._resolved,
            extra_instruction=self._extra_instruction,
        )
        self.export_view.setPlainText(text)
        self.export_meta.setText(
            f'场景：{self._scenario.name} · {len(self._selected_pages)} 页 · 约 {len(text)} 字'
        )

    def _copy_export_text(self):
        QApplication.clipboard().setText(self.export_view.toPlainText())
        self._notify('success', '已复制到剪贴板', '发送给外部 AI 后，可切至“导入结果”粘贴回复。')

    def _save_export_file(self):
        path, _ = QFileDialog.getSaveFileName(
            self, '保存外部 AI 任务', 'ai_studio_optimize_task.md', 'Markdown (*.md);;文本文件 (*.txt)',
        )
        if not path:
            return
        try:
            Path(path).write_text(self.export_view.toPlainText(), encoding='utf-8')
        except OSError as exc:
            self._notify('error', '保存失败', str(exc))
            return
        self._notify('success', '保存成功', f'已保存任务文件：{path}')

    def _paste_clipboard(self):
        text = QApplication.clipboard().text()
        if text:
            self.import_edit.setPlainText(text)
            self._parse_timer.stop()
            self._try_parse()

    def _load_import_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, '读取外部 AI 回复', '', '文本与 JSON (*.json *.txt *.md);;所有文件 (*.*)',
        )
        if not path:
            return
        try:
            content = Path(path).read_text(encoding='utf-8')
        except OSError as exc:
            self._notify('error', '读取失败', str(exc))
            return
        self.import_edit.setPlainText(content)
        self._parse_timer.stop()
        self._try_parse()

    def _clear_import(self):
        self.import_edit.clear()

    def _on_import_text_changed(self):
        self._parsed = None
        has_text = bool(self.import_edit.toPlainText().strip())
        self.clear_btn.setEnabled(has_text)
        if not has_text:
            self._parse_timer.stop()
            self.preview_label.setText('粘贴回复后将自动解析')
            return
        self._parse_timer.start()

    def _try_parse(self) -> bool:
        self._parse_timer.stop()
        raw = self.import_edit.toPlainText()
        if not raw.strip():
            self._parsed = None
            self.preview_label.setText('粘贴回复后将自动解析')
            return False
        try:
            result = parse_external_result(raw, self._document, self._resolved)
        except Exception as exc:
            self._parsed = None
            self.preview_label.setText(f'解析失败：{exc}')
            return False

        page_count = len(result.by_page)
        sug_count = sum(len(v) for v in result.by_page.values())
        guard_note = f' · 遵循 {len(result.guarded_terms)} 条保留规则' if result.guarded_terms else ''
        if not sug_count:
            self._parsed = None
            self.preview_label.setText(f'没有可导入的修改建议{guard_note}')
            return False
        self._parsed = result
        self.preview_label.setText(f'已识别 {page_count} 页 · {sug_count} 条修改建议{guard_note}')
        return True

    def _confirm_import(self):
        if self._parsed is None and not self._try_parse():
            self._notify('warning', '无法导入', self.preview_label.text())
            return
        self.accept()

    def _notify(self, kind: str, title: str, content: str):
        fn = {'success': InfoBar.success, 'warning': InfoBar.warning, 'error': InfoBar.error}[kind]
        fn(
            title=title, content=content, orient=Qt.Orientation.Horizontal,
            isClosable=True, position=InfoBarPosition.TOP, duration=4000, parent=self,
        )
