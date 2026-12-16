"""装配主窗口导航，并协调页面之间的少量跨页事件。"""

import sys

from PySide6.QtCore import QEvent, QSize, Qt, QThread, QTimer
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import QApplication
from qfluentwidgets import (
    FluentIcon,
    FluentWindow,
    InfoBar,
    InfoBarPosition,
    NavigationItemPosition,
    SplashScreen,
)
from shiboken6 import isValid

from app.app_context import AppContext
from ui.compact_bar import (
    CompactFloatingBar,
    CompactModeTitleButton,
    minimize_window_preserve_focus,
)
from ui.file_drop import FileDropImport
from ui.onboarding import UsageGuide
from ui.pages.reviewer_page import PPTReviewer
from ui.pages.settings_page import SettingInterface
from ui.pages.tools_page import ToolsInterface
from ui.widget_state import active_modal_dialog


class Window(FluentWindow):
    """应用主窗体，负责页面生命周期和跨页信号接线。"""

    def __init__(self, context: AppContext):
        super().__init__()
        self.context = context
        self.resize(780, 710)
        # 宽度预留导航栏与页面边距，高度在主页构建后按完整内容计算。
        self.setMinimumSize(QSize(760, 560))
        self.setWindowTitle('PowerPointReviewer')
        self.setWindowIcon(QIcon(':/image/image/ppt_ico.svg'))

        self.splashScreen = SplashScreen(self.windowIcon(), self)
        self.splashScreen.setIconSize(QSize(106, 106))
        self.show()
        # 同步构造页面前先绘制启动页，此时主事件循环尚未运行。
        QApplication.processEvents()

        self.ppt_r = PPTReviewer(self.context, self, project=self.context.project)
        self.setting_interface = SettingInterface(self.context, self)
        self.tools_interface = ToolsInterface(self.context, self.ppt_r, self)

        self.addSubInterface(self.ppt_r, FluentIcon.HOME, '主页')
        self.addSubInterface(self.tools_interface, FluentIcon.APPLICATION, '实用工具')
        self.addSubInterface(self.setting_interface, FluentIcon.SETTING, '设置', NavigationItemPosition.BOTTOM)
        self.ppt_r.minimum_home_height_changed.connect(self._set_home_minimum_height)
        self._set_home_minimum_height(self.ppt_r.minimumHeight())
        self.file_drop_import = FileDropImport(
            self, self._import_dropped_files, overlay_parent=self.stackedWidget,
            busy_check=self.ppt_r.is_busy, linked_check=self.ppt_r.has_presentation)

        # 设置页通过回调和信号表达意图，避免直接依赖主页实例。
        self.setting_interface.can_regenerate_check = (
            lambda: self.ppt_r.project.audio_loaded and not self.ppt_r.is_busy())
        self.setting_interface.regenerate_requested.connect(self._regenerate_from_settings)
        self.setting_interface.update_download_started.connect(self._show_update_progress)
        self.setting_interface.resume_session_changed.connect(self.ppt_r.on_resume_preference_changed)

        self.context.hotkeys.triggered.connect(self.ppt_r.handle_hotkey)
        self.context.slideshow_watcher.show_began.connect(
            self.ppt_r.on_slideshow_began)
        self.context.slideshow_watcher.slide_changed.connect(
            self.ppt_r.on_slideshow_slide_changed)
        self.context.slideshow_watcher.click_changed.connect(
            self.ppt_r.on_slideshow_click_changed)
        self.context.slideshow_watcher.show_ended.connect(self.ppt_r.on_slideshow_ended)
        self.context.slideshow_watcher.show_checked.connect(self.ppt_r.on_slideshow_checked)
        self.setting_interface.page_turn_mode_changed.connect(
            self.ppt_r.refresh_slideshow_watch)
        self._bind_sync_playback()
        self._bind_countdown()
        self._setup_compact_mode()
        self.ppt_r.refresh_slideshow_watch()
        self.setting_interface.hotkeys_changed.connect(self.ppt_r.refresh_hotkeys)

        self.usage_guide = UsageGuide(self)

        self.splashScreen.finish()
        if self.context.updated_to:
            QTimer.singleShot(300, self, self.show_updated_tip)
        QTimer.singleShot(750, self, self._show_startup_guidance)
        QTimer.singleShot(4000, self.setting_interface, self.setting_interface.check_updates_automatically)

    def _regenerate_from_settings(self):
        if self.ppt_r.regenerate():
            self.switchTo(self.ppt_r)

    def _show_update_progress(self):
        settings = self.setting_interface
        self.switchTo(settings)
        QTimer.singleShot(0, settings, lambda: settings.bgScrollArea.ensureWidgetVisible(
            settings.importCardWidget_2, 0, 24))

    def _set_home_minimum_height(self, height):
        margins = self.widgetLayout.contentsMargins()
        self.setMinimumHeight(height + margins.top() + margins.bottom())

    def _show_startup_guidance(self):
        if self.usage_guide.step is not None:
            return
        self.ppt_r.prompt_resume_session()
        self.usage_guide.maybe_offer()

    def _bind_sync_playback(self):
        page, settings = self.ppt_r, self.setting_interface
        settings.sync_playback_available_check = page.can_sync_playback
        settings.sync_playback_unavailable_hint = page.sync_playback_unavailable_reason
        settings.playback_preferences_locked_check = page.playback_preferences_locked
        settings.page_turn_source = page.slideshow_source
        settings.page_turn_description = page.describe_slideshow
        settings.sync_playback_changed.connect(page.set_sync_playback_enabled)
        settings.slideshow_preferences_changed.connect(page.refresh_slideshow_watch)
        page.sync_playback_changed.connect(lambda _enabled: settings.refresh_sync_playback_state())
        page.presentation_state_changed.connect(settings.refresh_sync_playback_state)
        page.save_thread.started.connect(settings.refresh_sync_playback_state)
        page.save_thread.finished.connect(settings.refresh_sync_playback_state)
        page.playback_preferences_lock_changed.connect(settings.refresh_playback_preferences_state)
        settings.refresh_playback_preferences_state()

    def _bind_countdown(self):
        page, settings = self.ppt_r, self.setting_interface
        settings.countdown_seconds_spin.setRange(page.currentSpinBox.minimum(), page.currentSpinBox.maximum())
        settings.countdown_preferences_changed.connect(page.set_countdown_preferences)
        page.countdown_preferences_changed.connect(settings.refresh_countdown_preferences)
        settings.refresh_countdown_preferences()

    def _setup_compact_mode(self):
        self._in_compact_mode = False
        self._compact_auto_entered = False
        self._compact_auto_suppressed = False
        self._compact_restore_maximized = False
        self.compact_mode_button = CompactModeTitleButton(self.titleBar)
        self.compact_mode_button.clicked.connect(lambda: self.enter_compact_mode(auto=False))
        self.titleBar.buttonLayout.insertWidget(0, self.compact_mode_button)

        self.compact_bar = CompactFloatingBar(self.context)
        self.compact_bar.play_toggled.connect(self.ppt_r.toggle_play)
        self.compact_bar.prev_requested.connect(lambda: self.ppt_r.step_page(-1))
        self.compact_bar.next_requested.connect(lambda: self.ppt_r.step_page(1))
        self.compact_bar.replay_requested.connect(self.ppt_r.restart_page)
        self.compact_bar.page_jump_requested.connect(self.ppt_r.jump_to_page)
        self.compact_bar.restore_requested.connect(lambda: self.exit_compact_mode(manual=True))
        self.compact_bar.show_script_changed.connect(self._on_compact_script_toggled)
        self.compact_bar.hide_capture_changed.connect(self._on_compact_capture_toggled)
        self.compact_bar.orientation_changed.connect(self._on_compact_orientation_changed)
        self.compact_bar.screen_mode_changed.connect(self._on_compact_screen_changed_from_bar)
        self.compact_bar.font_size_changed.connect(self._on_compact_font_size_changed)
        self.compact_bar.auto_enter_changed.connect(self._on_compact_auto_enter_changed_from_bar)
        self.compact_bar.position_changed.connect(self._on_compact_position_changed)
        self.compact_bar.size_changed.connect(self._on_compact_size_changed)
        self.setting_interface.compact_auto_enter_changed.connect(self._on_compact_auto_enter_changed)
        self.setting_interface.compact_screen_changed.connect(self._on_compact_screen_changed)
        self.setting_interface.compact_hide_capture_changed.connect(self.compact_bar.set_capture_excluded)

        self.ppt_r._compact_notifier = self._notify_compact_bar
        self.ppt_r.playback_state_changed.connect(self._sync_compact_bar)
        self.ppt_r.playback_progress_changed.connect(self.compact_bar.set_progress)
        self.ppt_r.slideshow_playback_started.connect(self._on_slideshow_playback_started)
        self.ppt_r.slideshow_playback_ended.connect(self._on_slideshow_playback_ended)
        self.ppt_r.external_slideshow_started.connect(self._on_external_slideshow_started)
        self.ppt_r.external_slideshow_ended.connect(self._on_external_slideshow_ended)
        self._sync_compact_bar()

    def enter_compact_mode(self, *, auto: bool = False, show_script: bool | None = None):
        """最小化主窗口到任务栏并显示无焦点置顶的悬浮控制条。"""
        if active_modal_dialog(self) is not None:
            return
        if not self.ppt_r.can_enter_compact_mode():
            return
        if not auto:
            self._compact_auto_suppressed = False
        if self._in_compact_mode:
            self._sync_compact_bar()
            if show_script is not None:
                self.compact_bar.set_script_visible(bool(show_script), emit=False)
            self.compact_bar.ensure_topmost()
            return
        self._in_compact_mode = True
        self._compact_auto_entered = bool(auto)
        self._compact_restore_maximized = self.isMaximized()
        self.ppt_r.set_compact_mode_active(True)
        self._sync_compact_bar()
        if show_script is not None:
            target_script = bool(show_script)
        elif not self.ppt_r.project.audio_loaded or self.ppt_r._external_show_active:
            target_script = True
        else:
            target_script = bool(self.context.app_settings.get('compact_mode_show_script'))
        self.compact_bar.set_script_visible(target_script, emit=False)
        # 先显示悬浮条再最小化主窗口，保留任务栏入口以便随时恢复主界面。
        self.compact_bar.show_floating(
            reference_widget=self,
            slideshow_hwnd=self.ppt_r.active_slideshow_hwnd(),
        )
        self._minimize_for_compact_mode()

    def _minimize_for_compact_mode(self):
        if (sys.platform == 'win32'
                and QGuiApplication.platformName() == 'windows'
                and self.isVisible()
                and minimize_window_preserve_focus(int(self.winId()))):
            return
        self.showMinimized()

    def exit_compact_mode(self, *, activate: bool = True, manual: bool = False):
        """关闭悬浮控制条并恢复主窗口，不中断当前播放与放映会话。"""
        if not self._in_compact_mode:
            return
        was_auto = self._compact_auto_entered
        self._in_compact_mode = False
        self._compact_auto_entered = False
        if manual and (was_auto or self.ppt_r.has_active_slideshow() or self.ppt_r._playing_sequence):
            self._compact_auto_suppressed = True
        self.ppt_r.set_compact_mode_active(False)
        restore_maximized = getattr(self, '_compact_restore_maximized', False)
        self._compact_restore_maximized = False
        self.compact_bar.close_popups()
        self.compact_bar.dismiss_toast()
        if self.isMinimized() or self.isHidden():
            if restore_maximized:
                self.showMaximized()
            else:
                self.showNormal()
        if activate:
            self.raise_()
            self.activateWindow()
        self.compact_bar.hide()

    def changeEvent(self, event):
        if (event.type() == QEvent.Type.WindowStateChange
                and getattr(self, '_in_compact_mode', False)
                and bool(event.oldState() & Qt.WindowState.WindowMinimized)
                and not self.isMinimized()):
            self.exit_compact_mode(activate=False, manual=True)
        super().changeEvent(event)

    def _sync_compact_bar(self):
        can_enter = self.ppt_r.can_enter_compact_mode()
        if hasattr(self, 'compact_mode_button'):
            self.compact_mode_button.setEnabled(can_enter)
            tip = '切换为悬浮控制条' if can_enter else '请先导入 PPT 或讲稿后再使用悬浮控制条'
            self.compact_mode_button.setToolTip(tip)
        if getattr(self, '_in_compact_mode', False) and hasattr(self, 'compact_bar'):
            self.compact_bar.update_state(self.ppt_r.compact_state())
        if not can_enter:
            self._compact_auto_suppressed = False
            if getattr(self, '_in_compact_mode', False):
                self.exit_compact_mode(activate=False)

    def _notify_compact_bar(self, level: str, title: str, text: str) -> bool:
        if not self._in_compact_mode:
            return False
        self.compact_bar.show_toast(level, title, text)
        return True

    def _on_compact_script_toggled(self, visible: bool):
        self.context.app_settings.set('compact_mode_show_script', bool(visible))
        self.context.config.save_later()

    def _on_compact_capture_toggled(self, excluded: bool):
        self.context.app_settings.set('compact_mode_hide_capture', bool(excluded))
        self.context.config.save_later()
        self.setting_interface.refresh_compact_hide_capture_state()

    def _on_compact_orientation_changed(self, orientation: str):
        self.context.app_settings.set('compact_mode_orientation', str(orientation))
        self.context.config.save_later()

    def _on_compact_font_size_changed(self, size_key: str):
        self.context.app_settings.set('compact_mode_font_size', str(size_key))
        self.context.config.save_later()

    def _on_compact_auto_enter_changed_from_bar(self, enabled: bool):
        self._compact_auto_suppressed = False
        self.context.app_settings.set('compact_mode_auto_enter', bool(enabled))
        self.context.config.save_later()
        self.setting_interface.refresh_compact_auto_enter_state()
        self.ppt_r.refresh_slideshow_watch()

    def _on_compact_auto_enter_changed(self, enabled: bool):
        self._compact_auto_suppressed = False
        self.compact_bar.set_auto_enter(enabled, emit=False)
        self.ppt_r.refresh_slideshow_watch()

    def _on_compact_screen_changed_from_bar(self, mode: str):
        self.context.app_settings.set('compact_mode_screen', str(mode))
        self.context.config.save_later()
        self.setting_interface.refresh_compact_screen_state()
        if self._in_compact_mode:
            self.compact_bar.show_floating(
                reference_widget=self,
                slideshow_hwnd=self.ppt_r.active_slideshow_hwnd(),
            )

    def _on_compact_screen_changed(self, mode: str):
        self.compact_bar.set_screen_mode(mode, emit=False)
        if self._in_compact_mode:
            self.compact_bar.show_floating(
                reference_widget=self,
                slideshow_hwnd=self.ppt_r.active_slideshow_hwnd(),
            )

    def _on_compact_position_changed(self, position: dict):
        if isinstance(position, dict) and position:
            self.context.app_settings.set('compact_mode_position', position)
            self.context.config.save_later()

    def _on_compact_size_changed(self, size: dict):
        if isinstance(size, dict):
            self.context.app_settings.set('compact_mode_size', size)
            self.context.config.save_later()

    def _on_slideshow_playback_started(self):
        if self._in_compact_mode:
            self.compact_bar.reposition_for_slideshow(
                self.ppt_r.active_slideshow_hwnd(),
                reference_widget=self,
            )
            self.compact_bar.ensure_topmost()
            return
        if (bool(self.context.app_settings.get('compact_mode_auto_enter'))
                and not self._compact_auto_suppressed):
            self.enter_compact_mode(auto=True)

    def _on_slideshow_playback_ended(self):
        self._compact_auto_suppressed = False
        if self._in_compact_mode and self._compact_auto_entered:
            self.exit_compact_mode(activate=True)

    def _on_external_slideshow_started(self):
        if not self.ppt_r.can_enter_compact_mode():
            return
        if self._in_compact_mode:
            if not self.ppt_r._playing_sequence:
                self.compact_bar.set_script_visible(True, emit=False)
            if self.compact_bar.isVisible():
                self.compact_bar.reposition_for_slideshow(
                    self.ppt_r.active_slideshow_hwnd(),
                    reference_widget=self,
                )
                self.compact_bar.ensure_topmost()
            return
        if (bool(self.context.app_settings.get('compact_mode_auto_enter'))
                and not self._compact_auto_suppressed):
            self.enter_compact_mode(auto=True, show_script=True)

    def _on_external_slideshow_ended(self):
        self._compact_auto_suppressed = False
        if self._in_compact_mode and self._compact_auto_entered:
            self.exit_compact_mode(activate=True)

    def show_updated_tip(self):
        """更新后首次启动时提示新版本号。"""
        InfoBar.success('已更新', f'当前版本 {self.context.updated_to}', isClosable=True,
                        position=InfoBarPosition.TOP, duration=5000, parent=self.ppt_r)

    def _import_dropped_files(self, files):
        if active_modal_dialog(self) is not None:
            return
        settings = getattr(self, 'setting_interface', None)
        if settings is not None and settings.is_dirty():
            if not settings.prompt_unsaved_changes(allow_regenerate=False):
                return
        self.switchTo(self.ppt_r)
        if len(files) != 1:
            self.ppt_r.create_warning_info_bar('请选择一个文件', '每次拖入一个讲稿文件或工程包')
            return
        self.ppt_r.import_file(files[0])

    def _resume_after_close_veto(self):
        """关闭流程被取消或受阻时，撤销待安装更新并恢复监听状态。"""
        self.setting_interface.cancel_pending_update()
        self.ppt_r.presentation_monitor.resume()

    def closeEvent(self, event):
        """处理未保存设置，并在退出前清空延迟写入队列。"""
        workers = [task for task in self.findChildren(QThread) if task.isRunning()]
        if workers:
            event.ignore()
            if getattr(self, '_in_compact_mode', False):
                self.exit_compact_mode(activate=True)
            if not getattr(self, '_waiting_to_close', False):
                self._waiting_to_close = True
                self._closing_workers = []
                self.ppt_r.presentation_monitor.timer.stop()
                self.setting_interface.on_stop_requested(self)
                self.ppt_r.stop_audio()
                if self.ppt_r.save_thread.isRunning():
                    self.ppt_r.save_thread.requestInterruption()
                audio_review = getattr(self.ppt_r, 'audio_review_dialog', None)
                if audio_review is not None and audio_review.task is not None:
                    audio_review.task.requestInterruption()
                for attr in ('update_thread', '_qwentts_task', 'preview_thread', '_catalog_thread'):
                    task = getattr(self.setting_interface, attr, None)
                    if task is not None and task.isRunning():
                        task.requestInterruption()
                self._closing_info_bar = InfoBar.warning(
                    '正在退出', '正在结束当前任务，完成后将自动退出。',
                    isClosable=False, position=InfoBarPosition.TOP,
                    duration=-1, parent=self.ppt_r)
                self.setEnabled(False)
            watched = getattr(self, '_closing_workers', None)
            if watched is None:
                watched = []
                self._closing_workers = watched
            for worker in workers:
                worker.requestInterruption()
                if worker not in watched:
                    watched.append(worker)
                    worker.finished.connect(
                        self._finish_pending_close,
                        Qt.ConnectionType.SingleShotConnection,
                    )
            if not any(task.isRunning() for task in workers):
                QTimer.singleShot(0, self._finish_pending_close)
            return
        self._waiting_to_close = False
        if hasattr(self, '_closing_workers'):
            self._closing_workers.clear()
        closing_bar = getattr(self, '_closing_info_bar', None)
        self._closing_info_bar = None
        if closing_bar is not None and isValid(closing_bar):
            closing_bar.close()
        self.setEnabled(True)
        audio_review = getattr(self.ppt_r, 'audio_review_dialog', None)
        if audio_review is not None and audio_review.isVisible() and not audio_review.close():
            self._resume_after_close_veto()
            event.ignore()
            return
        if getattr(self, '_in_compact_mode', False) and self.setting_interface.is_dirty():
            self.exit_compact_mode(activate=True)
        # 窗口即将关闭，此时重新生成音频没有可见收益。
        if self.setting_interface.prompt_unsaved_changes(allow_regenerate=False) is False:
            self._resume_after_close_veto()
            event.ignore()
            return
        if not self.ppt_r.presentation_monitor.shutdown():
            self._resume_after_close_veto()
            event.ignore()
            return
        if not self.setting_interface.apply_pending_update():
            if getattr(self, '_in_compact_mode', False):
                self.exit_compact_mode(activate=True)
            self._resume_after_close_veto()
            event.ignore()
            return
        self.ppt_r.remember_session()
        self.ppt_r.stop_audio()
        self.setting_interface.release_preview_workspace()
        self.ppt_r.release_playback_show()
        self.context.hotkeys.clear()
        self.context.slideshow_watcher.stop()
        if hasattr(self, 'compact_bar'):
            self.compact_bar.prepare_shutdown()
        self.context.config.flush()
        super().closeEvent(event)

    def _finish_pending_close(self):
        if getattr(self, '_waiting_to_close', False):
            self.close()
