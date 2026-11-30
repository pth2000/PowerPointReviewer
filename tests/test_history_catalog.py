"""历史列表异步读取、搜索、关闭和摘要缓存的回归测试。"""

import json
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtTest import QSignalSpy
from qt_test_case import QtTestCase

from app import paths
from app.audio import cache as audio_cache
from app.project import history_catalog
from ui.dialogs.session_history_dialog import SessionHistoryDialog


class HistoryCatalogTests(QtTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.history = self.root / 'history'
        self.history.mkdir()
        cache = self.root / 'audio'
        cache.mkdir()
        patcher = patch.object(paths, 'AUDIO_CACHE_DIR', cache)
        patcher.start()
        self.addCleanup(patcher.stop)
        history_catalog._summary.cache_clear()

    def record(self, name, **values):
        path = self.history / f'{name}.json'
        data = {'source_name': name, 'speaker': '测试音色', 'items': [], **values}
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        return path

    def dialog(self):
        dialog = SessionHistoryDialog(self.history)
        self.addCleanup(dialog.deleteLater)
        self.wait_for_history(dialog)
        return dialog

    def test_search_and_select_all_only_target_visible_records(self):
        self.record('数学课', speaker='声音甲')
        self.record('英语课', speaker='声音乙')
        dialog = self.dialog()
        for query, expected in [('数学', '数学课.json'), ('声音乙', '英语课.json')]:
            dialog.search_edit.setText(query)
            dialog.select_all_records()
            self.assertEqual([p.name for p in dialog.selected_record_paths()], [expected])
            self.assertEqual(dialog.count_label.text(), '1 / 2 条')
        dialog.search_edit.setText('无匹配')
        self.assertFalse(dialog.open_button.isEnabled())
        self.assertFalse(dialog.delete_button.isEnabled())

    def test_reopening_reuses_parsed_summary_but_refresh_sees_record_changes(self):
        source = self.record('课程', speaker='旧音色')
        with patch.object(history_catalog.json, 'load', wraps=json.load) as read:
            dialog = self.dialog()
            first = read.call_count
            dialog.reload_records()
            self.wait_for_history(dialog)
            self.assertEqual(read.call_count, first)
            self.record('课程', speaker='更新后的音色')
            dialog.reload_records(selected_path=source)
            self.wait_for_history(dialog)
            self.assertEqual(dialog.table.item(0, 4).text(), '更新后的音色')
            self.assertGreater(read.call_count, first)

    def test_association_availability_is_rechecked_without_reparsing_json(self):
        source = self.root / '课程.pptx'
        source.write_bytes(b'fixture')
        record = self.record('课程', presentation={'path': str(source)})
        self.assertEqual(history_catalog.read_record_summary(record)['presentation_state'], '已关联')
        source.unlink()
        self.assertEqual(history_catalog.read_record_summary(record)['presentation_state'], '文件缺失')

    def test_refresh_and_cache_statistics_preserve_search_and_selection(self):
        self.record('英语课')
        path = self.record('数学课')
        dialog = self.dialog()
        dialog.search_edit.setText('数学')
        dialog.select_all_records()
        dialog.refresh_cache_label()
        self.wait_for_history(dialog)
        self.assertEqual(dialog.selected_record_paths(), [path])
        dialog.refresh_button.click()
        self.wait_for_history(dialog)
        self.assertEqual(dialog.search_edit.text(), '数学')
        self.assertEqual(dialog.selected_record_paths(), [path])

    def test_corrupt_record_can_be_deleted_but_not_loaded_or_associated(self):
        (self.history / 'invalid.json').write_text('[]', encoding='utf-8')
        dialog = self.dialog()
        self.assertEqual(dialog.table.rowCount(), 1)
        self.assertFalse(dialog.open_button.isEnabled())
        self.assertFalse(dialog.link_ppt_button.isEnabled())
        self.assertTrue(dialog.delete_button.isEnabled())

    def test_background_scan_keeps_event_loop_responsive_and_can_close_early(self):
        for index in range(200):
            self.record(str(index))
        read = history_catalog.read_record_summary
        def slow_read(*args):
            time.sleep(.005)
            return read(*args)
        with patch('tasks.history_scan_task.read_record_summary', side_effect=slow_read):
            dialog = SessionHistoryDialog(self.history)
            self.addCleanup(dialog.deleteLater)
            timer = QTimer()
            ticks = []
            timer.timeout.connect(lambda: ticks.append(1))
            timer.start(5)
            loop = QEventLoop()
            QTimer.singleShot(80, dialog.reject)
            dialog.finished.connect(loop.quit)
            QTimer.singleShot(3000, loop.quit)
            loop.exec()
            timer.stop()
            self.wait_for_history(dialog)
            self.assertGreater(len(ticks), 3)
            self.assertTrue(dialog._closing)
            self.assertLess(dialog.table.rowCount(), 200)

    def test_cleanup_runs_in_background_preserves_selection_and_reports_result(self):
        self.record('课程')
        dialog = self.dialog()
        selected = dialog.selected_record_paths()
        dialog.active_cache_keys = {'active'}
        release = threading.Event()
        self.addCleanup(release.set)
        threads, ticks = [], []

        def cleanup(keys, *, should_cancel):
            threads.append(threading.get_ident())
            self.assertEqual(keys, frozenset({'active'}))
            if not release.wait(3):
                raise TimeoutError('界面没有继续处理事件')
            self.assertFalse(should_cancel())
            return 2, 3 * 1024 ** 3

        timer = QTimer()
        timer.timeout.connect(lambda: ticks.append(1))
        timer.start(5)
        try:
            with patch.object(audio_cache, 'clear_orphans', side_effect=cleanup) as clean, \
                 patch.object(dialog, '_show_success') as success:
                dialog.clean_orphan_audio()
                dialog.clean_orphan_audio()
                self.assertEqual(dialog.clean_button.text(), '正在清理…')
                for button in (dialog.clean_button, dialog.refresh_button, dialog.open_button,
                               dialog.link_ppt_button, dialog.delete_button):
                    self.assertFalse(button.isEnabled())
                QTimer.singleShot(80, release.set)
                self.wait_for_history(dialog)
                clean.assert_called_once()
                self.assertNotEqual(threads, [threading.get_ident()])
                self.assertGreater(len(ticks), 3)
                success.assert_called_once_with('清理完成', '已删除 2 条闲置音频，释放 3.0 GB')
            self.assertEqual(dialog.selected_record_paths(), selected)
            self.assertEqual(dialog.clean_button.text(), '清理闲置音频')
            self.assertTrue(dialog.clean_button.isEnabled())
            self.assertTrue(dialog.open_button.isEnabled())
        finally:
            release.set()
            timer.stop()
            self.wait_for_history(dialog)

    def test_cleanup_failure_restores_controls_and_reports_error(self):
        dialog = self.dialog()
        with patch.object(audio_cache, 'clear_orphans', side_effect=OSError('disk unavailable')), \
             patch.object(dialog, '_show_error') as error, \
             patch.object(dialog, '_show_success') as success:
            dialog.clean_orphan_audio()
            self.wait_for_history(dialog)
            error.assert_called_once_with('清理失败', 'disk unavailable')
            success.assert_not_called()
        self.assertFalse(dialog._cleaning)
        self.assertTrue(dialog.clean_button.isEnabled())
        self.assertEqual(dialog.clean_button.text(), '清理闲置音频')

    def test_interrupted_reference_scan_does_not_delete_cache_files(self):
        self.record('课程', items=[{'cache_key': 'used'}])
        for name in ('used.wav', 'orphan.wav'):
            (paths.AUDIO_CACHE_DIR / name).write_bytes(b'audio')
        cancelled = threading.Event()
        read = audio_cache.keys_of_record

        def interrupt_after_read(*args, **kwargs):
            result = read(*args, **kwargs)
            cancelled.set()
            return result

        with patch.object(paths, 'SESSION_DIR', self.history), \
             patch.object(audio_cache, 'keys_of_record', side_effect=interrupt_after_read):
            with self.assertRaises(InterruptedError):
                audio_cache.clear_orphans(should_cancel=cancelled.is_set)
        self.assertTrue((paths.AUDIO_CACHE_DIR / 'used.wav').is_file())
        self.assertTrue((paths.AUDIO_CACHE_DIR / 'orphan.wav').is_file())

    def test_close_interrupts_cleanup_without_showing_completion(self):
        dialog = self.dialog()
        dialog.show()
        entered = threading.Event()

        def cleanup(_keys, *, should_cancel):
            entered.set()
            deadline = time.monotonic() + 3
            while not should_cancel() and time.monotonic() < deadline:
                time.sleep(.005)
            if not should_cancel():
                raise TimeoutError('清理没有响应关闭请求')
            raise InterruptedError

        with patch.object(audio_cache, 'clear_orphans', side_effect=cleanup), \
             patch.object(dialog, '_show_success') as success, \
             patch.object(dialog, '_show_error') as error:
            dialog.clean_orphan_audio()
            self.assertTrue(entered.wait(1))
            finished = QSignalSpy(dialog.finished)
            dialog.close()
            self.wait_for_history(dialog)
            self.assertEqual(finished.count(), 1)
            self.assertFalse(dialog.isVisible())
            success.assert_not_called()
            error.assert_not_called()

