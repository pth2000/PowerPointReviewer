"""确认跨页操作后显示任务进展，取消操作时保留当前页面。"""

from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QEvent
from qt_test_case import QtTestCase

from app.audio.playback import PlaybackBus
from app.project.model import ProjectSession
from app.settings_store import AppSettings
from app.window import Window
from tts_engine import TTSEngine


class TaskNavigationTests(QtTestCase):
    def setUp(self):
        engine = TTSEngine()
        engine.set_mode('edge')
        context = NS(version='test', updated_to='', tts_engine=engine,
                     app_settings=AppSettings(), project=ProjectSession(), config=Mock(),
                     playback_bus=PlaybackBus(), hotkeys=Mock(), slideshow_watcher=Mock())
        for target in ('app.paths.ensure_runtime_dirs', 'app.window.Window._show_startup_guidance',
                       'ui.pages.settings_page.SettingInterface.check_updates_automatically'):
            mocked = patch(target)
            mocked.start()
            self.addCleanup(mocked.stop)
        with patch.object(engine, 'get_voices_list', return_value=['测试音色']):
            self.window = Window(context)
        self.settings = self.window.setting_interface
        self.page = self.window.ppt_r
        self.addCleanup(self.dispose)

    def dispose(self):
        self.settings.update_thread = None
        self.page.presentation_monitor.shutdown()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.qt.processEvents()

    def test_save_and_confirm_regeneration_returns_to_home(self):
        self.window.switchTo(self.settings)
        self.settings.can_regenerate_check = lambda: True
        with patch('ui.pages.settings_page.MessageBox') as dialog, \
             patch.object(self.page, 'regenerate', return_value=True) as regenerate:
            dialog.return_value.exec.return_value = True
            self.assertTrue(self.settings.save_settings())
        regenerate.assert_called_once_with()
        self.assertIs(self.window.stackedWidget.currentWidget(), self.page)

    def test_declined_regeneration_or_cancelled_preparation_keeps_settings(self):
        self.settings.can_regenerate_check = lambda: True
        for accepted, started in ((False, True), (True, False)):
            with self.subTest(accepted=accepted, started=started):
                self.window.switchTo(self.settings)
                with patch('ui.pages.settings_page.MessageBox') as dialog, \
                     patch.object(self.page, 'regenerate', return_value=started) as regenerate:
                    dialog.return_value.exec.return_value = accepted
                    self.settings.save_settings()
                self.assertEqual(regenerate.call_count, int(accepted))
                self.assertIs(self.window.stackedWidget.currentWidget(), self.settings)

    def test_update_download_opens_settings_and_scrolls_to_progress(self):
        info = NS(TargetFullRelease=NS(Version='test', Size=100, NotesMarkdown='说明'),
                  BaseRelease=None, DeltasToTarget=[])
        for width in (780, 1500):
            with self.subTest(width=width):
                self.window.resize(width, 710)
                self.window.switchTo(self.page)
                self.qt.processEvents()
                self.settings.bgScrollArea.verticalScrollBar().setValue(0)
                with patch('ui.pages.settings_page.MessageBox') as dialog, \
                     patch('ui.pages.settings_page.UpdateDownloadTask') as task:
                    dialog.return_value.exec.return_value = True
                    self.settings.show_update_dialog(info)
                    task.return_value.start.assert_called_once_with()
                    self.assertIs(self.window.stackedWidget.currentWidget(), self.settings)
                    self.qt.processEvents()
                    viewport = self.settings.bgScrollArea.viewport()
                    button = self.settings.versionPrimaryPushButton
                    self.assertTrue(viewport.rect().contains(button.mapTo(viewport, button.rect().center())))
                    callback = task.return_value.progress.connect.call_args.args[0]
                    callback(35)
                    self.assertEqual(button.text(), '正在下载 35%')
                self.settings.update_thread = None

    def test_deferring_update_keeps_home_and_does_not_download(self):
        info = NS(TargetFullRelease=NS(Version='test', Size=100, NotesMarkdown='说明'),
                  BaseRelease=None, DeltasToTarget=[])
        with patch('ui.pages.settings_page.MessageBox') as dialog, \
             patch('ui.pages.settings_page.UpdateDownloadTask') as task:
            dialog.return_value.exec.return_value = False
            self.settings.show_update_dialog(info)
            task.assert_not_called()
        self.assertIs(self.window.stackedWidget.currentWidget(), self.page)
