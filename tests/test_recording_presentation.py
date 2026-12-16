"""COM 窗口绑定、32/64 位类型库与页码/动画控制的回归验证。"""

import ctypes
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QEvent, QRect
from PySide6.QtGui import QImage
from PySide6.QtMultimedia import QVideoFrame
from PySide6.QtWidgets import QDialog
from qt_test_case import QtTestCase

from app.presentation.com_window import slideshow_hwnd
from app.presentation.control import PresentationControl, list_presentations


class PresentationTests(unittest.TestCase):
    def setUp(self):
        self.identity = {'hwnd': 123, 'pid': 456, 'process': 'powerpnt.exe',
                             'class_name': 'screenClass', 'title': '', 'area': 1920*1080}
        self.user32 = Mock()
        self.user32.GetAncestor.return_value = 123
        self.user32.IsWindowVisible.return_value = True
        self.user32.IsIconic.return_value = False
        self.view = Mock()
        self.view.Slide = NS(SlideIndex=1)
        self.view.GetClickIndex.return_value = 0
        self.view.GetClickCount.return_value = 2
        def jump(page, reset):
            self.view.Slide.SlideIndex = page
        def click(index):
            self.view.GetClickIndex.return_value = index
        self.view.GotoSlide.side_effect = jump
        self.view.GotoClick.side_effect = click
        self.view.Next.side_effect = lambda: click(self.view.GetClickIndex.return_value + 1)
        self.presentation = NS(Name='test.pptx', FullName='D:/test.pptx', Slides=NS(Count=3),
                               PageSetup=NS(SlideWidth=960, SlideHeight=540),
                               SlideShowSettings=NS(AdvanceMode=2))
        self.show = NS(Presentation=self.presentation, View=self.view, IsFullScreen=True)
        for name, value in (
                ('app.presentation.control.slideshow_hwnd', 123),
                ('app.presentation.control.window_target.window_info', self.identity),
                ('app.presentation.control.window_target.is_fullscreen_window', True),
                ('app.presentation.control.ctypes.windll.user32', self.user32)):
            patcher = patch(name, value) if name.endswith('user32') else patch(name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.adapter = PresentationControl(self.show)

    def test_untitled_native_window_binds_without_title_guessing(self):
        self.assertEqual(self.adapter.hwnd, 123)
        self.adapter.begin(1)
        self.assertTrue(self.adapter.indexed_clicks)
        self.adapter.restore()
        self.assertEqual(self.presentation.SlideShowSettings.AdvanceMode, 2)

    def test_live_com_show_and_capture_readiness_are_separate(self):
        self.assertTrue(self.adapter.is_active())
        self.assertTrue(self.adapter.capture_ready())
        self.user32.IsIconic.return_value = True
        self.assertTrue(self.adapter.is_active())
        self.assertFalse(self.adapter.capture_ready())
        self.show.IsFullScreen = False
        self.assertFalse(self.adapter.is_active())

    def test_closed_com_show_is_not_active(self):
        self.show.View = Mock()
        type(self.show.View).Slide = property(lambda obj: (_ for _ in ()).throw(RuntimeError('closed')))
        self.assertFalse(self.adapter.is_active())

    def test_stale_wps_view_is_not_active_when_live_show_collection_is_empty(self):
        self.show._oleobj_ = object()
        windows = Mock(Count=1)
        windows.Item.return_value = self.show
        self.adapter.application = NS(SlideShowWindows=windows)
        self.assertTrue(self.adapter.is_active())
        windows.Count = 0
        self.assertTrue(self.show.IsFullScreen)
        self.assertEqual(self.show.View.Slide.SlideIndex, 1)
        self.assertFalse(self.adapter.is_active())

    def test_dying_powerpoint_show_window_without_presentation_is_not_active(self):
        dying = Mock(_oleobj_=object(), IsFullScreen=True)
        type(dying).Presentation = property(
            lambda _obj: (_ for _ in ()).throw(RuntimeError('There is currently no slide show view'))
        )
        self.show._oleobj_ = dying._oleobj_
        windows = Mock(Count=1)
        windows.Item.return_value = dying
        self.adapter.application = NS(SlideShowWindows=windows)
        self.assertFalse(self.adapter.is_active())

    def test_slide_change_skips_remaining_clicks(self):
        self.adapter.begin(1)
        self.adapter.advance(2, 1)
        self.view.GotoSlide.assert_called_with(2, True)
        self.view.Next.assert_not_called()
        self.view.GotoClick.assert_not_called()

    def test_animation_clicks_have_explicit_indexes(self):
        self.adapter.begin(1)
        self.adapter.advance(1, 1)
        self.adapter.advance(1, 1)
        self.assertEqual(self.view.Next.call_count, 2)
        self.assertEqual(self.adapter.click_index, 2)
        self.view.GotoClick.assert_not_called()

    def test_extra_segment_does_not_advance_to_next_page(self):
        self.adapter.begin(1)
        self.adapter.advance(1, 1)
        self.adapter.advance(1, 1)
        with self.assertRaisesRegex(RuntimeError, '只有 2 次点击'):
            self.adapter.advance(1, 1)
        self.assertEqual(self.view.Slide.SlideIndex, 1)
        self.assertEqual(self.view.Next.call_count, 2)

    def test_manual_click_and_page_changes_stop_recording(self):
        self.adapter.begin(1)
        self.view.GetClickIndex.return_value = 1
        with self.assertRaisesRegex(RuntimeError, '点击位置已改变'):
            self.adapter.advance(1, 1)
        self.view.Slide.SlideIndex = 3
        with self.assertRaisesRegex(RuntimeError, '第 3 页'):
            self.adapter.verify(1)

    def test_wps_retained_click_state_is_reset_at_start_and_on_jump(self):
        self.adapter.begin(1)
        self.adapter.advance(1, 1)
        self.adapter.advance(2, 1)
        self.view.GotoClick.assert_called_with(0)
        self.adapter.advance(1, 2)
        self.adapter.advance(1, 1)
        self.adapter.begin(1)
        self.view.GotoClick.assert_called_with(0)
        self.assertEqual(self.adapter.click_index, 0)

    def test_stale_or_recycled_window_identity_is_rejected(self):
        for identity in ({}, dict(self.identity, pid=999), dict(self.identity, class_name='editor')):
            with patch('app.presentation.control.window_target.window_info', return_value=identity):
                with self.assertRaisesRegex(RuntimeError, '窗口已关闭或改变'):
                    self.adapter.verify(1)

    def test_minimized_window_is_rejected(self):
        self.user32.IsIconic.return_value = True
        with self.assertRaisesRegex(RuntimeError, '最小化'):
            self.adapter.verify(1)

    def test_manual_binding_rejects_other_app_or_editor(self):
        for identity in (dict(self.identity, process='notepad.exe'),
                         dict(self.identity, hwnd=789, class_name='PPTFrameClass')):
            self.user32.GetAncestor.return_value = identity['hwnd']
            with patch('app.presentation.control.window_target.window_info', return_value=identity):
                with self.assertRaises(RuntimeError):
                    self.adapter.bind_capture_window(identity)
        self.assertEqual(self.adapter.hwnd, 123)

    def test_manual_override_changes_capture_and_keeps_com_control(self):
        target = dict(self.identity, hwnd=789)
        self.user32.GetAncestor.return_value = 789
        with patch('app.presentation.control.window_target.window_info', return_value=target):
            self.adapter.bind_capture_window(target)
            self.assertEqual(self.adapter.hwnd, 789)
            self.assertEqual(self.adapter.capture_mode, 'manual')
            self.adapter.begin(1)
            self.adapter.advance(2, 1)
        self.assertIs(self.adapter.window, self.show)
        self.assertEqual(self.adapter.auto_target['hwnd'], 123)
        self.view.GotoSlide.assert_called_with(2, True)
        self.user32.GetAncestor.return_value = 123
        self.adapter.restore_auto_window()
        self.assertEqual(self.adapter.hwnd, 123)
        self.assertEqual(self.adapter.capture_mode, 'auto')

    def test_failed_manual_or_auto_binding_keeps_previous_selection(self):
        with patch('app.presentation.control.window_target.is_fullscreen_window', return_value=False):
            with self.assertRaisesRegex(RuntimeError, '全屏'):
                self.adapter.bind_capture_window(self.identity)
        self.assertEqual(self.adapter.capture_mode, 'auto')
        self.adapter.capture_mode = 'manual'
        with patch('app.presentation.control.window_target.window_info', return_value={}):
            with self.assertRaises(RuntimeError):
                self.adapter.restore_auto_window()
        self.assertEqual(self.adapter.capture_mode, 'manual')
        self.assertEqual(self.adapter.hwnd, 123)

    def test_recycled_snapshot_is_rejected_before_binding(self):
        for target in (dict(self.identity, pid=999), dict(self.identity, class_name='other')):
            with self.assertRaisesRegex(RuntimeError, '窗口已关闭或改变'):
                self.adapter.bind_capture_window(target)

    def test_exiting_fullscreen_stops_capture(self):
        with patch('app.presentation.control.window_target.is_fullscreen_window', return_value=False):
            with self.assertRaisesRegex(RuntimeError, '退出全屏'):
                self.adapter.verify(1)

    def test_paused_show_is_rejected_without_treating_all_background_shows_as_paused(self):
        self.view.State = 1
        self.adapter.verify(1)
        self.view.State = 2
        with self.assertRaisesRegex(RuntimeError, '已暂停'):
            self.adapter.verify(1)

    def test_begin_resumes_paused_fullscreen_without_activating_window(self):
        self.view.State = 2
        run = Mock(side_effect=lambda: setattr(self.view, 'State', 1))
        self.presentation.SlideShowSettings.Run = run
        self.show.Activate = Mock()
        self.adapter.begin(1)
        run.assert_called_once_with()
        self.show.Activate.assert_not_called()
        self.adapter.verify(1)

    def test_resume_preserves_existing_page_and_click_position(self):
        self.view.State = 2
        self.view.Slide.SlideIndex = 2
        self.view.GetClickIndex.return_value = 1
        self.presentation.SlideShowSettings.Run = Mock(side_effect=lambda: setattr(self.view, 'State', 1))
        self.adapter.resume_background()
        self.assertEqual(self.view.Slide.SlideIndex, 2)
        self.assertEqual(self.view.GetClickIndex(), 1)
        self.view.GotoSlide.assert_not_called()
        self.view.GotoClick.assert_not_called()

    def test_running_windowed_or_wps_shows_are_not_resumed(self):
        self.presentation.SlideShowSettings.Run = Mock()
        for provider, fullscreen, state in (('PowerPoint', True, 1),
                                            ('PowerPoint', False, 2), ('WPS 演示', True, 2)):
            with self.subTest(provider=provider, fullscreen=fullscreen, state=state):
                self.adapter.provider = provider
                self.show.IsFullScreen = fullscreen
                self.view.State = state
                self.adapter.resume_background()
        self.presentation.SlideShowSettings.Run.assert_not_called()

    def test_failed_resume_still_reports_paused_show(self):
        self.view.State = 2
        self.presentation.SlideShowSettings.Run = Mock(side_effect=RuntimeError('COM rejected'))
        with self.assertRaisesRegex(RuntimeError, '已暂停'):
            self.adapter.begin(1)

    def test_windowed_show_binds_its_parent_and_rejects_editing_windows(self):
        self.show.IsFullScreen = False
        self.identity['class_name'] = 'PPTFrameClass'
        with patch('app.presentation.control.slideshow_hwnd', return_value=321), \
             patch('app.presentation.window_target._user32.GetAncestor', return_value=123), \
             patch('app.presentation.control.window_target.is_fullscreen_window', return_value=False):
            adapter = PresentationControl(self.show)
            self.assertEqual(adapter.hwnd, 123)
            self.assertEqual(adapter.viewport_hwnd, 321)
            self.assertFalse(adapter.require_fullscreen)
            adapter.verify(1)
            image = QImage(100, 80, QImage.Format.Format_RGB32)
            with patch('app.presentation.window_target.capture_client_rect', return_value=QRect(10, 20, 60, 40)):
                self.assertEqual(adapter.capture_image(image).size().toTuple(), (60, 40))
            with patch('app.presentation.window_target.capture_client_rect', return_value=QRect()):
                self.assertTrue(adapter.capture_image(image).isNull())
            with patch('app.presentation.window_target._user32.GetAncestor', return_value=999):
                with self.assertRaisesRegex(RuntimeError, '编辑窗口'):
                    adapter.bind_capture_window(self.identity)

    def test_next_can_finish_updating_its_index_after_returning(self):
        self.adapter.begin(1)
        self.view.Next.side_effect = None
        self.adapter.advance(1, 1)
        self.assertEqual(self.adapter.click_index, 1)
        self.view.GetClickIndex.return_value = 1
        self.adapter.advance(1, 1)
        self.assertEqual(self.view.Next.call_count, 2)

    def test_wps_process_and_unbound_shows_are_discoverable(self):
        application = NS(SlideShowWindows=Mock(return_value=self.show))
        application.SlideShowWindows.Count = 1
        with patch('app.presentation.control.slideshow_hwnd', return_value=0), \
                patch('app.presentation.control.running_applications', return_value=iter([
                    ('PowerPoint.Application', 'PowerPoint', application),
                    ('Kwpp.Application', 'WPS 演示', NS(SlideShowWindows=application.SlideShowWindows))])):
            found = list_presentations()
        self.assertEqual([p.provider for p in found], ['PowerPoint', 'WPS 演示'])
        self.assertEqual([p.hwnd for p in found], [0, 0])
        with self.assertRaisesRegex(RuntimeError, '选择窗口'):
            found[1].verify(1)
        self.identity['process'] = 'wpp.exe'
        self.identity['class_name'] = 'Qt5QWindowIcon'
        found[1].bind_capture_window(self.identity)
        self.assertEqual(found[1].hwnd, 123)

    def test_restore_auto_retries_lookup_when_initial_discovery_failed(self):
        with patch('app.presentation.control.slideshow_hwnd', return_value=0):
            adapter = PresentationControl(self.show)
        self.assertFalse(adapter.hwnd)
        adapter.bind_capture_window(self.identity)
        adapter.restore_auto_window()
        self.assertEqual(adapter.capture_mode, 'auto')
        self.assertEqual(adapter.auto_target['hwnd'], 123)

    def test_missing_index_api_falls_back_and_checks_page(self):
        self.view.GetClickIndex.side_effect = AttributeError('unsupported')
        self.adapter.begin(1)
        self.view.Next.side_effect = lambda: setattr(self.view.Slide, 'SlideIndex', 2)
        with self.assertRaisesRegex(RuntimeError, '第 2 页'):
            self.adapter.advance(1, 1)

    def test_wps_uses_page_entry_index_and_next_without_gotoclick_reset(self):
        self.adapter.provider = 'WPS 演示'
        self.identity['process'] = 'wpp.exe'
        self.identity['class_name'] = 'Qt5QWindowIcon'
        self.view.GetClickIndex.return_value = 1
        self.adapter.begin(1)
        self.assertEqual(self.adapter.click_index, 1)
        self.view.Next.side_effect = lambda: setattr(self.view.GetClickIndex, 'return_value', 2)
        self.adapter.advance(1, 1)
        self.assertEqual(self.adapter.click_index, 2)
        self.view.Next.assert_called_once()
        self.view.GotoClick.assert_not_called()

    def _track_document_changes(self, mode, timed=False, saved=True):
        document = self.presentation
        document.Saved = saved
        writes = []
        class Settings:
            @property
            def AdvanceMode(self):
                return self.mode

            @AdvanceMode.setter
            def AdvanceMode(self, value):
                writes.append(value)
                self.mode = value
                document.Saved = False
        settings = Settings()
        settings.mode = mode
        document.SlideShowSettings = settings
        document.Slides.Item = lambda index: NS(SlideShowTransition=NS(AdvanceOnTime=timed))
        return writes

    def test_manual_show_does_not_write_settings_or_mark_document_dirty(self):
        writes = self._track_document_changes(1)
        self.adapter.begin(1)
        self.adapter.restore()
        self.assertEqual(writes, [])
        self.assertTrue(self.presentation.Saved)

    def test_show_without_timed_transitions_does_not_mark_document_dirty(self):
        writes = self._track_document_changes(2)
        self.adapter.begin(1)
        self.adapter.advance(2, 1)
        self.adapter.restore()
        self.assertEqual(writes, [])
        self.assertTrue(self.presentation.Saved)
        self.assertEqual(self.presentation.SlideShowSettings.AdvanceMode, 2)

    def test_timed_show_restores_mode_without_hiding_unsaved_changes(self):
        writes = self._track_document_changes(2, timed=True)
        self.adapter.begin(1)
        self.adapter.restore()
        self.assertEqual(writes, [1, 2])
        self.assertFalse(self.presentation.Saved)

    def test_existing_unsaved_edits_remain_unsaved(self):
        writes = self._track_document_changes(2, saved=False)
        self.adapter.begin(1)
        self.adapter.restore()
        self.assertEqual(writes, [])
        self.assertFalse(self.presentation.Saved)

    def test_repeated_begin_keeps_original_mode_for_restoration(self):
        writes = self._track_document_changes(2, timed=True)
        self.adapter.begin(1)
        self.adapter.begin(1)
        self.adapter.restore()
        self.assertEqual(writes, [1, 2])

    def test_undone_auto_animation_resets_on_begin_and_is_detected_during_advance(self):
        self.view.GetClickIndex.return_value = -1
        self.adapter.begin(1)
        self.view.GotoClick.assert_called_with(0)
        self.assertEqual(self.adapter.click_index, 0)

        # 录制中若手动按向上翻将自动动画撤回至 -1，必须识别为位置变更而不是当成 0 继续错位推进。
        self.view.GetClickIndex.return_value = -1
        with self.assertRaisesRegex(RuntimeError, '点击位置已改变'):
            self.adapter.advance(1, 1)


class NativeGetterTests(unittest.TestCase):
    def _invoke(self, syskind, invalid=False, failed=False):
        from comtypes import HRESULT
        from comtypes.automation import VT_HRESULT, VT_I4, VT_PTR, IDispatch
        from comtypes.typeinfo import INVOKE_PROPERTYGET, TKIND_INTERFACE
        calls = []
        def get(pointer, output):
            calls.append(True)
            output[0] = -2147483500  # HWND's signed 32-bit declaration.
            return -1 if failed else 0
        callback = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.POINTER(ctypes.c_long))(get)
        table = (ctypes.c_void_p * 21)()
        table[20] = ctypes.cast(callback, ctypes.c_void_p).value
        instance = ctypes.pointer(ctypes.cast(table, ctypes.POINTER(ctypes.c_void_p)))
        pointer_size = 4 if syskind == 1 else 8
        parameter = NS(tdesc=NS(vt=VT_PTR, lptdesc=NS(contents=NS(vt=VT_I4))),
                       _=NS(paramdesc=NS(wParamFlags=0 if invalid else 10)))
        descriptor = NS(memid=1, invkind=INVOKE_PROPERTYGET, cParams=1,
                        elemdescFunc=NS(tdesc=NS(vt=VT_HRESULT)), oVft=20*pointer_size,
                        lprgelemdescParam=[parameter])
        attributes = NS(typekind=TKIND_INTERFACE, cFuncs=2, cbSizeVft=21*pointer_size, guid='unused')
        info = Mock()
        info.GetTypeAttr.return_value = attributes
        # Deliberately contradictory library bitness: native offsets are authoritative.
        info.GetContainingTypeLib.return_value = [NS(GetLibAttr=lambda: NS(syskind=1))]
        info.GetRefTypeInfo.return_value = NS(GetTypeAttr=lambda: NS(guid=IDispatch._iid_))
        first = NS(memid=2, invkind=INVOKE_PROPERTYGET, oVft=7*pointer_size)
        info.GetFuncDesc.side_effect = [first, descriptor]
        info.GetDocumentation.side_effect = lambda memid: ['HWND' if memid == 1 else 'Application']
        dispatch = Mock()
        dispatch.GetTypeInfo.return_value = info
        dispatch.QueryInterface.return_value = instance
        window = object()
        with patch('app.presentation.com_window._dispatch_from_window', return_value=dispatch) as bridge:
            result = slideshow_hwnd(window)
        bridge.assert_called_once_with(window)
        return result, calls

    def test_win32_and_win64_type_offsets_use_same_native_proxy_slot(self):
        for syskind in (1, 3):
            with self.subTest(syskind=syskind):
                result, calls = self._invoke(syskind)
                self.assertEqual(result, 2147483796)
                self.assertEqual(calls, [True])

    def test_invalid_signature_never_calls_native_function(self):
        self.assertEqual(self._invoke(1, invalid=True), (0, []))

    def test_failed_hresult_leaves_manual_binding_available(self):
        self.assertEqual(self._invoke(3, failed=True), (0, [True]))


class WindowSelectionTests(QtTestCase):

    def setUp(self):
        for target, value in (('find_obs', Path('obs64.exe')), ('check_obs_version', None)):
            patcher = patch('ui.dialogs.video_recording_dialog.' + target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_manual_recording_selection_does_not_change_page_turn_settings(self):
        from app.settings_store import AppSettings
        from ui.dialogs.video_recording_dialog import VideoRecordingDialog
        settings = AppSettings()
        settings.set('page_turn_window', {'hwnd': 77})
        presentation = NS(provider='WPS 演示', name='test.pptx', slide_count=2, hwnd=0,
                          target={}, matches_source=lambda source: False)
        def bind(target):
            presentation.hwnd = target['hwnd']
            presentation.target = target
            presentation.capture_mode = 'manual'
        presentation.bind_capture_window = bind
        def restore():
            presentation.capture_mode = 'auto'
        presentation.restore_auto_window = restore
        with patch('ui.dialogs.video_recording_dialog.list_presentations', return_value=[presentation]):
            dialog = VideoRecordingDialog([], [], ctx=NS(app_settings=settings), initial_mode='obs')
        self.assertFalse(dialog.start_button.isEnabled())
        picker = Mock(selected={'hwnd': 123}, DialogCode=QDialog.DialogCode)
        picker.exec.return_value = QDialog.DialogCode.Accepted
        with patch('ui.dialogs.video_recording_dialog.WindowTargetDialog', return_value=picker) as factory:
            dialog.choose_window()
        self.assertTrue(factory.call_args.kwargs['recording'])
        self.assertTrue(dialog.start_button.isEnabled())
        self.assertIn('手动', dialog.capture_label.text())
        self.assertFalse(dialog.auto_window_button.isHidden())
        self.assertEqual(settings.get('page_turn_window'), {'hwnd': 77})
        dialog._set_busy(True)
        self.assertFalse(dialog.window_button.isEnabled())
        self.assertFalse(dialog.start_button.isEnabled())
        self.assertFalse(dialog.auto_window_button.isEnabled())
        dialog._set_busy(False)
        dialog.restore_auto_window()
        self.assertIn('自动', dialog.capture_label.text())
        self.assertTrue(dialog.auto_window_button.isHidden())
        dialog.deleteLater()

    def test_shared_picker_keeps_ordinary_mode_and_can_pick_untitled_recording_window(self):
        from ui.dialogs.window_target_dialog import WindowTargetDialog
        window = {'hwnd': 123, 'pid': 456, 'title': '', 'process': 'wpp.exe', 'class_name': 'Qt5QWindowIcon', 'area': 100}
        with patch('app.presentation.window_target.list_windows', return_value=[window]) as enumerate_windows:
            dialog = WindowTargetDialog(recording=True)
            enumerate_windows.assert_called_with(include_untitled=True)
        with patch('ui.dialogs.window_preview.WindowPreview.show_target',
                   lambda preview, target: preview.readyChanged.emit(True)):
            dialog.table.selectRow(0)
        dialog.accept()
        self.assertEqual(dialog.selected['pid'], 456)
        self.assertEqual(dialog.windowTitle(), '选择录制窗口')
        dialog.deleteLater()
        with patch('app.presentation.window_target.list_windows', return_value=[]):
            ordinary = WindowTargetDialog()
        self.assertEqual(ordinary.windowTitle(), '选择翻页目标')
        ordinary.deleteLater()

    def test_automatic_detection_does_not_disable_manual_picker(self):
        from ui.dialogs.video_recording_dialog import VideoRecordingDialog
        presentation = NS(provider='PowerPoint', name='test.pptx', slide_count=2, hwnd=123,
                          target={'title': 'Automatic show'}, capture_mode='auto',
                          matches_source=lambda source: False)
        presentation.bind_capture_window = Mock()
        with patch('ui.dialogs.video_recording_dialog.list_presentations', return_value=[presentation]):
            dialog = VideoRecordingDialog([], [], initial_mode='obs')
        self.assertTrue(dialog.window_button.isEnabled())
        picker = Mock(selected={'hwnd': 789}, DialogCode=QDialog.DialogCode)
        picker.exec.return_value = QDialog.DialogCode.Accepted
        with patch('ui.dialogs.video_recording_dialog.WindowTargetDialog', return_value=picker):
            dialog.choose_window()
        presentation.bind_capture_window.assert_called_once_with({'hwnd': 789})
        picker.deleteLater.assert_called_once()
        dialog.deleteLater()

    def test_refresh_keeps_manual_choice_for_same_com_show(self):
        from ui.dialogs.video_recording_dialog import VideoRecordingDialog
        old = NS(provider='PowerPoint', name='test.pptx', slide_count=2, hwnd=789,
                 target={'hwnd': 789, 'title': 'Manual show'}, capture_mode='manual',
                 matches_source=lambda source: False)
        new = NS(provider='PowerPoint', name='test.pptx', slide_count=2, hwnd=123,
                 target={'hwnd': 123, 'title': 'Automatic show'}, capture_mode='auto',
                 matches_source=lambda source: False, same_show=lambda other: other is old)
        def bind(target):
            new.hwnd, new.target, new.capture_mode = target['hwnd'], target, 'manual'
        new.bind_capture_window = bind
        with patch('ui.dialogs.video_recording_dialog.list_presentations', side_effect=[[old], [new]]):
            dialog = VideoRecordingDialog([], [], initial_mode='obs')
            dialog.reload()
        self.assertEqual(new.hwnd, 789)
        self.assertIn('Manual show', dialog.capture_label.text())
        self.assertFalse(dialog.auto_window_button.isHidden())
        dialog.deleteLater()

    def test_lost_manual_window_on_refresh_does_not_silently_switch_to_auto(self):
        from ui.dialogs.video_recording_dialog import VideoRecordingDialog
        old = NS(provider='PowerPoint', name='test.pptx', slide_count=2, hwnd=789,
                 target={'hwnd': 789}, capture_mode='manual', matches_source=lambda source: False)
        new = NS(provider='PowerPoint', name='test.pptx', slide_count=2, hwnd=123,
                 target={'hwnd': 123}, capture_mode='auto', matches_source=lambda source: False,
                 same_show=lambda other: True, bind_capture_window=Mock(side_effect=RuntimeError('已关闭')))
        with patch('ui.dialogs.video_recording_dialog.list_presentations', side_effect=[[old], [new]]):
            dialog = VideoRecordingDialog([], [], initial_mode='obs')
            dialog.reload()
        self.assertFalse(dialog.start_button.isEnabled())
        self.assertFalse(dialog.auto_window_button.isHidden())
        self.assertIn('原手动窗口已失效', dialog.status.text())
        dialog.deleteLater()

    def test_preview_is_required_and_unsupported_window_cannot_be_confirmed(self):
        from ui.dialogs.window_target_dialog import WindowTargetDialog
        target = {'hwnd': 123, 'title': 'Edit window', 'process': 'powerpnt.exe', 'class_name': 'PPTFrameClass'}
        presentation = NS(capture_processes={'powerpnt.exe'},
                          validate_capture_window=Mock(side_effect=RuntimeError('编辑窗口暂不支持')))
        with patch('app.presentation.window_target.list_windows', return_value=[target]):
            dialog = WindowTargetDialog(recording=True, presentation=presentation)
        dialog.table.selectRow(0)
        self.assertFalse(dialog.confirm_button.isEnabled())
        self.assertIn('编辑窗口暂不支持', dialog.status_label.text())
        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
        self.assertEqual(dialog.selected, {})
        dialog.reject()
        dialog.deleteLater()


class WindowPreviewTests(QtTestCase):

    def setUp(self):
        from ui.dialogs.window_preview import WindowPreview
        self.preview = WindowPreview()
        self.window = Mock()
        # 验证预览的资源与回调生命周期，不依赖测试平台提供原生窗口句柄。
        self.target = {'hwnd': 123, 'pid': 456, 'class_name': 'test'}
        self.patchers = [patch('app.presentation.window_target.window_info', return_value=self.target),
                         patch('ui.dialogs.window_preview.QWindow', NS(fromWinId=lambda hwnd: self.window)),
                         patch('ui.dialogs.window_preview.QCapturableWindow', side_effect=lambda *args: Mock(isValid=lambda: True)),
                         patch('ui.dialogs.window_preview.QWindowCapture', side_effect=lambda *args: Mock()),
                         patch('ui.dialogs.window_preview.QMediaCaptureSession', side_effect=lambda *args: Mock()),
                         patch('ui.dialogs.window_preview.QVideoSink', side_effect=lambda *args: Mock())]
        for patcher in self.patchers:
            patcher.start()

    def tearDown(self):
        self.preview.stop()
        self.preview.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.window.destroy()
        for patcher in reversed(self.patchers):
            patcher.stop()

    def frame(self, color):
        image = QImage(160, 90, QImage.Format.Format_RGB32)
        image.fill(color)
        return QVideoFrame(image)

    def test_first_frame_releases_capture_and_keeps_preview_image(self):
        ready = []
        self.preview.readyChanged.connect(ready.append)
        self.preview.show_target(self.target)
        capture = self.preview.capture
        self.assertIsNotNone(capture)
        self.preview._frame(self.frame(0xff3377cc), self.preview.generation)
        self.assertIsNone(self.preview.capture)
        self.assertFalse(self.preview.timer.isActive())
        self.assertEqual(self.preview.image.pixelColor(0, 0).name(), '#3377cc')
        self.assertEqual(ready[-1], True)

    def test_switch_ignores_frames_and_errors_from_previous_capture(self):
        self.preview.show_target(self.target)
        previous = self.preview.generation
        self.preview.show_target(self.target)
        current_capture = self.preview.capture
        self.preview._frame(self.frame(0xff3377cc), previous)
        self.preview._error('old error', previous)
        self.assertIs(self.preview.capture, current_capture)
        self.assertTrue(self.preview.image.isNull())
        self.preview._frame(self.frame(0xffcc8833), self.preview.generation)
        self.assertEqual(self.preview.image.pixelColor(0, 0).name(), '#cc8833')

    def test_error_and_timeout_release_resources_and_disable_confirmation(self):
        ready = []
        self.preview.readyChanged.connect(ready.append)
        self.preview.show_target(self.target)
        self.preview._error('test failure', self.preview.generation)
        self.assertIsNone(self.preview.capture)
        self.assertFalse(ready[-1])
        self.assertIn('test failure', self.preview.text())
        self.preview.show_target(self.target)
        self.preview.timer.timeout.emit()
        self.assertIsNone(self.preview.capture)
        self.assertIn('预览超时', self.preview.text())


class FullscreenWindowTests(unittest.TestCase):
    def test_capture_crops_window_chrome_in_physical_pixels_and_waits_for_resize(self):
        from PySide6.QtCore import QSize

        from app.presentation import window_target
        user32 = Mock()
        def window_rect(hwnd, pointer):
            pointer._obj.left, pointer._obj.top = -8, -8
            pointer._obj.right, pointer._obj.bottom = 1288, 728
            return True
        def visible_rect(hwnd, attr, pointer, size):
            pointer._obj.left, pointer._obj.top = 0, 0
            pointer._obj.right, pointer._obj.bottom = 1280, 720
            return 0
        user32.GetWindowRect.side_effect = window_rect
        with patch('app.presentation.window_target._user32', user32), \
             patch('app.presentation.window_target.client_rect', return_value=QRect(10, 40, 1260, 660)), \
             patch('app.presentation.window_target.ctypes.windll.dwmapi.DwmGetWindowAttribute', side_effect=visible_rect):
            self.assertEqual(window_target.capture_client_rect(123, 456, QSize(1280, 720)),
                             QRect(10, 40, 1260, 660))
            self.assertEqual(window_target.capture_client_rect(123, 456, QSize(1260, 660)),
                             QRect(0, 0, 1260, 660))
            self.assertTrue(window_target.capture_client_rect(123, 456, QSize(1100, 800)).isEmpty())

    def test_capture_excludes_native_browse_scrollbar_without_color_detection(self):
        from PySide6.QtCore import QSize

        from app.presentation import window_target
        user32 = Mock()
        def window_rect(hwnd, pointer):
            rect = (0, 0, 1000, 800) if hwnd == 123 else (980, 30, 1000, 800)
            pointer._obj.left, pointer._obj.top, pointer._obj.right, pointer._obj.bottom = rect
            return True
        user32.GetWindowRect.side_effect = window_rect
        user32.EnumChildWindows.side_effect = lambda hwnd, callback, param: callback(456, 0)
        with patch('app.presentation.window_target._user32', user32), \
             patch('app.presentation.window_target.client_rect', return_value=QRect(0, 30, 1000, 770)), \
             patch('app.presentation.window_target._window_class', return_value='NUIScrollbar'), \
             patch('app.presentation.window_target.ctypes.windll.dwmapi.DwmGetWindowAttribute', return_value=-1):
            self.assertEqual(window_target.capture_client_rect(123, 789, QSize(1000, 800)),
                             QRect(0, 30, 980, 770))

    def test_fullscreen_on_second_monitor_and_windowed_client_area(self):
        from app.presentation import window_target
        user32 = Mock()
        user32.IsWindow.return_value = True
        user32.MonitorFromWindow.return_value = 123
        def client_rect(hwnd, pointer):
            pointer._obj.left, pointer._obj.top = 0, 0
            pointer._obj.right, pointer._obj.bottom = 1920, 1080
            return True
        def screen_point(hwnd, pointer):
            pointer._obj.x, pointer._obj.y = -1920, 0
            return True
        def monitor_info(handle, pointer):
            pointer._obj.rcMonitor.left, pointer._obj.rcMonitor.top = -1920, 0
            pointer._obj.rcMonitor.right, pointer._obj.rcMonitor.bottom = 0, 1080
            return True
        user32.GetClientRect.side_effect = client_rect
        user32.ClientToScreen.side_effect = screen_point
        user32.GetMonitorInfoW.side_effect = monitor_info
        with patch('app.presentation.window_target._user32', user32):
            self.assertTrue(window_target.is_fullscreen_window(123))
            def title_bar_offset(hwnd, pointer):
                pointer._obj.x, pointer._obj.y = -1920, 30
                return True
            user32.ClientToScreen.side_effect = title_bar_offset
            self.assertFalse(window_target.is_fullscreen_window(123))


if __name__ == '__main__':
    unittest.main()
