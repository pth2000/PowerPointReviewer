"""普通播放自动放映、运行期副本匹配和资源清理。"""

import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt, QThread
from qt_test_case import QtTestCase
from test_sync_playback import SyncPlaybackFixture

from app.presentation import slideshow
from app.presentation.playback import SlideshowPlayback, _SessionStartWorker


def fake_session(source, provider='PowerPoint'):
    state = NS(page=1, click=0)
    view = Mock(Slide=NS(SlideIndex=1))
    def goto(page, reset=True):
        state.page, state.click = page, 0
        view.Slide.SlideIndex = page
    def click(index):
        state.click = index
    view.GotoSlide.side_effect = goto
    view.GotoClick.side_effect = click
    view.GetClickIndex.side_effect = lambda: state.click
    view.GetClickCount.return_value = 3
    view.State = 1
    view.Next.side_effect = lambda: setattr(state, 'click', state.click + 1)
    document = NS(FullName=str(source.with_name('runtime-copy.pptx')))
    window = NS(View=view, Presentation=document, IsFullScreen=True)
    app = Mock()
    app.Presentations.Count = 1
    app.Presentations.Item.return_value = document
    app.SlideShowWindows.Count = 1
    app.SlideShowWindows.Item.return_value = window
    presentation = NS(path=document.FullName, provider=provider, window=window,
                      slide_count=2, application=app, is_active=Mock(return_value=True),
                      resume_background=Mock())
    return NS(presentation=presentation, close=Mock()), state


class SlideshowPlaybackTests(QtTestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / 'lesson.pptx'
        self.source.write_bytes(b'source')
        self.session, self.state = fake_session(self.source)
        self.controller = SlideshowPlayback(async_start=False)
        self.addCleanup(self.controller.deleteLater)
        self.addCleanup(self.controller.release)

    def prepare(self, page=1, offset=0):
        with patch('app.presentation.playback.PresentationSession.start', return_value=self.session) as start:
            self.controller.prepare(self.source, page, offset)
            self.controller._prepare_step()
        return start

    def test_start_positions_page_before_emitting_ready_and_uses_runtime_path(self):
        ready = Mock()
        self.controller.ready.connect(ready)
        self.prepare(page=2)
        self.assertEqual(self.state.page, 2)
        ready.assert_called_once()
        self.assertFalse(self.controller.preparing)
        self.assertFalse(self.controller.timer.isActive())
        self.assertEqual(self.controller.target_path, Path(self.session.presentation.path))
        self.assertNotEqual(self.controller.target_path, self.source)

    def test_powerpoint_can_seek_an_existing_click_position(self):
        self.prepare(offset=2)
        self.session.presentation.window.View.GotoSlide.assert_not_called()
        self.session.presentation.window.View.GotoClick.assert_called_once_with(2)
        self.assertEqual(self.state.click, 2)

    def test_powerpoint_same_slide_step_avoids_replaying_slide_transition(self):
        self.prepare(page=2, offset=0)
        view = self.session.presentation.window.View
        view.GotoSlide.reset_mock()
        view.GotoClick.reset_mock()
        view.Next.reset_mock()

        # 同页前进到下一段：不调用 GotoSlide，直接推进点击动画。
        self.prepare(page=2, offset=1)
        view.GotoSlide.assert_not_called()
        view.Next.assert_called_once()
        self.assertEqual((self.state.page, self.state.click), (2, 1))

        # 同页回退到上一段（含回到段 0）：直接 GotoClick 复位，不重播切页过渡。
        self.prepare(page=2, offset=0)
        view.GotoSlide.assert_not_called()
        view.GotoClick.assert_called_once_with(0)
        self.assertEqual((self.state.page, self.state.click), (2, 0))

    def test_powerpoint_waits_for_slide_transition_before_seeking_mid_page_click(self):
        slide = NS(
            TimeLine=NS(MainSequence=NS(
                Count=3,
                Item=lambda i: NS(Timing=NS(TriggerType=1 if i >= 2 else 2)),
            )),
            SlideShowTransition=NS(EntryEffect=3954, Duration=0.75),
        )
        self.session.presentation.presentation = NS(Slides=NS(Item=lambda _p: slide))
        view = self.session.presentation.window.View
        clicks_ready = {'count': 0}
        view.GetClickCount.side_effect = lambda: clicks_ready['count']

        ready, restart = Mock(), Mock()
        self.controller.ready.connect(ready)
        self.controller.restart_required.connect(restart)

        with patch('app.presentation.playback.PresentationSession.start', return_value=self.session):
            self.controller.prepare(self.source, 2, 1)
            self.controller._prepare_step()
            # 首次切到第 2 页后过渡动画尚未结束，GetClickCount()==0：等待而不误报 restart_required。
            restart.assert_not_called()
            ready.assert_not_called()
            self.assertTrue(self.controller.preparing)
            self.assertTrue(self.controller.timer.isActive())
            view.GotoSlide.assert_called_once_with(2, True)

            # 过渡完成，点击时间轴变为 2：再次步进时不重复调用 GotoSlide，顺利推进到 click 1。
            clicks_ready['count'] = 2
            self.controller._prepare_step()
        view.GotoSlide.assert_called_once_with(2, True)
        restart.assert_not_called()
        ready.assert_called_once()
        self.assertEqual((self.state.page, self.state.click), (2, 1))

    def test_wps_can_step_forward_one_segment_on_same_slide_without_restart(self):
        self.session.presentation.provider = 'WPS 演示'
        self.prepare(page=1, offset=0)
        view = self.session.presentation.window.View
        view.GotoSlide.reset_mock()
        restart, ready = Mock(), Mock()
        self.controller.restart_required.connect(restart)
        self.controller.ready.connect(ready)

        with patch('app.presentation.playback.PresentationSession.start') as start:
            self.controller.prepare(self.source, 1, 1)
            self.controller._prepare_step()
        start.assert_not_called()
        restart.assert_not_called()
        ready.assert_called_once()
        view.GotoSlide.assert_not_called()
        view.Next.assert_called_once()
        self.assertEqual((self.state.page, self.state.click), (1, 1))

    def test_same_slide_alignment_waits_for_delayed_click_without_skipping_animation(self):
        self.prepare()
        view = self.session.presentation.window.View
        view.Next.side_effect = None
        ready = Mock()
        self.controller.ready.connect(ready)

        self.controller.prepare(self.source, 1, 1)
        self.controller._prepare_step()
        self.assertTrue(self.controller.preparing)
        view.Next.assert_called_once()
        view.GotoClick.assert_not_called()
        self.controller._prepare_step()
        view.Next.assert_called_once()
        ready.assert_not_called()

        self.state.click = 1
        self.controller._prepare_step()
        ready.assert_called_once()
        view.GotoClick.assert_not_called()

    def test_wps_one_based_click_can_reach_final_animation(self):
        self.session.presentation.provider = 'WPS 演示'
        view = self.session.presentation.window.View
        view.GetClickCount.return_value = 2
        self.controller.session = self.session
        self.controller.source = self.source.resolve()
        self.controller.segment = (1, 1)
        self.controller.click_base = 1
        self.state.click = 2
        self.controller.prepare(self.source, 1, 2)
        self.controller._prepare_step()
        self.assertFalse(self.controller.preparing)
        self.assertEqual(self.state.click, 3)
        view.GotoSlide.assert_not_called()

        self.state.click = 2
        self.controller.advance_to(1)
        self.assertEqual(self.state.click, 3)
        with self.assertRaisesRegex(RuntimeError, '点击动画数量'):
            self.controller.advance_to(1)

    def test_marshaled_handoff_keeps_sender_alive_until_acknowledged(self):
        delivered = threading.Event()
        worker = _SessionStartWorker(
            1, self.source, allow_start=True, windowed=False,
            preference='auto', starter=lambda *_args, **_kwargs: self.session,
        )
        worker.succeeded.connect(lambda *_args: delivered.set(), Qt.ConnectionType.DirectConnection)
        with patch('app.presentation.playback.marshal_session_for_gui',
                   return_value=('marshaled', {})), \
             patch('pythoncom.PumpWaitingMessages'):
            try:
                worker.start()
                self.assertTrue(delivered.wait(2.0))
                self.assertTrue(worker.isRunning())
                self.assertEqual(worker.take_pending_bundle(), ('marshaled', {}))
                self.assertTrue(worker.isRunning())
            finally:
                worker.acknowledge_bundle()
                worker.cancel()
                self.assertTrue(worker.wait(2000))

    def test_connecting_at_actual_position_preserves_running_animation(self):
        self.state.click = 1
        self.prepare(offset=1)
        view = self.session.presentation.window.View
        view.GotoSlide.assert_not_called()
        view.GotoClick.assert_not_called()
        self.assertEqual(self.controller.click_base, 0)

    def test_failed_resume_blocks_audio_without_repositioning(self):
        self.session.presentation.window.View.State = 2
        ready, failed = Mock(), Mock()
        self.controller.ready.connect(ready)
        self.controller.failed.connect(failed)
        self.prepare()
        ready.assert_not_called()
        self.assertIn('放映已暂停', failed.call_args.args[0])
        self.session.presentation.resume_background.assert_called_once()
        self.session.presentation.window.View.GotoSlide.assert_not_called()

    def test_paused_fullscreen_can_resume_before_audio_without_resetting_position(self):
        presentation = self.session.presentation
        presentation.window.View.State = 2
        self.state.click = 1
        presentation.resume_background.side_effect = lambda: setattr(presentation.window.View, 'State', 1)
        ready, failed = Mock(), Mock()
        self.controller.ready.connect(ready)
        self.controller.failed.connect(failed)
        self.prepare(offset=1)
        ready.assert_called_once()
        failed.assert_not_called()
        presentation.window.View.GotoSlide.assert_not_called()
        presentation.window.View.GotoClick.assert_not_called()

    def test_paused_show_does_not_consume_a_click_when_advancing(self):
        self.prepare()
        self.session.presentation.resume_background.reset_mock()
        view = self.session.presentation.window.View
        view.State = 2
        with self.assertRaisesRegex(RuntimeError, '已暂停'):
            self.controller.advance_to(1)
        view.Next.assert_not_called()
        self.session.presentation.resume_background.assert_called_once()

    def test_paused_show_recovers_in_background_when_advancing(self):
        self.prepare()
        presentation = self.session.presentation
        presentation.resume_background.reset_mock()
        view = presentation.window.View
        view.State = 2
        presentation.resume_background.side_effect = lambda: setattr(view, 'State', 1)
        self.controller.advance_to(1)
        presentation.resume_background.assert_called_once()
        view.Next.assert_called_once()

    def test_connect_only_and_no_alignment_preserve_existing_wps_page_and_animation(self):
        self.session.presentation.provider = 'WPS 演示'
        self.state.page = self.session.presentation.window.View.Slide.SlideIndex = 2
        self.state.click = 2
        ready, restart = Mock(), Mock()
        self.controller.ready.connect(ready)
        self.controller.restart_required.connect(restart)
        with patch('app.presentation.playback.PresentationSession.start', return_value=self.session) as start:
            self.controller.prepare(self.source, 1, 1, allow_start=False, align=False)
            self.controller._prepare_step()
        start.assert_called_once_with(self.source, reuse_open=True, allow_start=False, windowed=False, preference='auto')
        self.session.presentation.window.View.GotoSlide.assert_not_called()
        self.session.presentation.window.View.GotoClick.assert_not_called()
        self.assertEqual((self.state.page, self.state.click), (2, 2))
        ready.assert_called_once()
        restart.assert_not_called()

    def test_click_count_is_read_from_the_requested_page(self):
        self.session.presentation.window.View.GetClickCount.side_effect = (
            lambda: 0 if self.state.page == 1 else 3)
        ready = Mock()
        self.controller.ready.connect(ready)
        self.prepare(page=2, offset=2)
        ready.assert_called_once()
        self.assertEqual((self.state.page, self.state.click), (2, 2))

    def test_wps_requests_page_restart_without_calling_gotoclick(self):
        self.session.presentation.provider = 'WPS 演示'
        restart = Mock()
        self.controller.restart_required.connect(restart)
        self.prepare(offset=1)
        restart.assert_called_once_with(1)
        self.session.presentation.window.View.GotoClick.assert_not_called()
        self.session.presentation.window.View.GotoSlide.assert_not_called()
        self.controller.cancel_preparation()
        self.session.close.assert_called_once_with(restore_position=False)

    def test_stopped_wps_can_resume_its_known_segment_without_resetting_animation(self):
        self.session.presentation.provider = 'WPS 演示'
        self.prepare()
        self.controller.advance_to(1)
        self.controller.set_segment(1, 1)
        view = self.session.presentation.window.View
        view.GotoSlide.reset_mock()
        with patch('app.presentation.playback.PresentationSession.start') as start:
            self.controller.prepare(self.source, 1, 1)
            self.controller._prepare_step()
        start.assert_not_called()
        view.GotoSlide.assert_not_called()
        view.GotoClick.assert_not_called()
        self.assertFalse(self.controller.preparing)

    def test_show_readiness_wait_does_not_relaunch_the_application(self):
        self.session.presentation.is_active.return_value = False
        with patch('app.presentation.playback.PresentationSession.start', return_value=self.session) as start:
            self.controller.prepare(self.source, 1, 0)
            self.controller._prepare_step()
            self.controller._prepare_step()
            self.assertTrue(self.controller.preparing)
            self.session.presentation.is_active.return_value = True
            self.controller._prepare_step()
            start.assert_called_once()
        self.assertFalse(self.controller.timer.isActive())

    def test_cancel_before_launch_and_failure_never_emit_ready(self):
        ready, failed = Mock(), Mock()
        self.controller.ready.connect(ready)
        self.controller.failed.connect(failed)
        with patch('app.presentation.playback.PresentationSession.start', side_effect=RuntimeError('failed')) as start:
            self.controller.prepare(self.source, 1, 0)
            self.controller.cancel_preparation()
            self.controller._prepare_step()
            start.assert_not_called()
            self.controller.prepare(self.source, 1, 0)
            self.controller._prepare_step()
        ready.assert_not_called()
        failed.assert_called_once_with('failed')
        self.assertFalse(self.controller.preparing)

    def test_cleanup_keeps_borrowed_position_and_is_idempotent(self):
        self.prepare()
        self.controller.release()
        self.controller.release()
        self.session.close.assert_called_once_with(restore_position=False)
        self.assertIsNone(self.controller.target_path)

    def test_page_changes_use_goto_and_same_page_only_advances_one_animation(self):
        self.prepare()
        view = self.session.presentation.window.View
        view.GotoSlide.reset_mock()
        self.controller.advance_to(1)
        view.Next.assert_called_once()
        self.controller.advance_to(2)
        view.GotoSlide.assert_called_once_with(2, True)
        self.assertEqual(view.Next.call_count, 1)
        self.state.click = 3
        with self.assertRaisesRegex(RuntimeError, '点击动画数量'):
            self.controller.advance_to(2)

    def test_undone_opening_auto_animation_realigns_and_advances_without_offset(self):
        self.prepare(page=1, offset=0)
        view = self.session.presentation.window.View
        view.GotoSlide.reset_mock()
        view.GotoClick.reset_mock()
        view.Next.reset_mock()

        # 页首自动动画被手动向上翻撤回至 -1：从段 0 继续播放时推进一次恢复到 0，不重播切页过渡。
        self.state.click = -1
        self.prepare(page=1, offset=0)
        view.GotoSlide.assert_not_called()
        view.Next.assert_called_once()
        self.assertEqual(self.state.click, 0)

        # 仅有自动动画（clickCount == 0）时同样恢复到 0。
        view.Next.reset_mock()
        view.GetClickCount.return_value = 0
        self.state.click = -1
        self.prepare(page=1, offset=0)
        view.GotoSlide.assert_not_called()
        view.Next.assert_called_once()
        self.assertEqual(self.state.click, 0)

        # 无点击动画但处于 -1 时推进同页下一段，仍按点击动画不足报错而不误吞自动动画。
        view.Next.reset_mock()
        self.state.click = -1
        with self.assertRaisesRegex(RuntimeError, '点击动画数量'):
            self.controller.advance_to(1)
        view.Next.assert_not_called()

        # 存在点击动画且处于 -1 时推进同页下一段：先恢复自动动画（-1 -> 0），再推进首次点击（0 -> 1）。
        view.GetClickCount.return_value = 2
        self.state.click = -1
        self.controller.advance_to(1)
        self.assertEqual(view.Next.call_count, 2)
        self.assertEqual(self.state.click, 1)

        # 处于 -1 时直接定位到段 1：不误走单次 Next()（否则只会停在 0），而是直接 GotoClick(1)。
        view.Next.reset_mock()
        view.GotoClick.reset_mock()
        self.state.click = -1
        self.prepare(page=1, offset=1)
        view.Next.assert_not_called()
        view.GotoClick.assert_called_once_with(1)
        self.assertEqual(self.state.click, 1)

    def _wait_until(self, predicate, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.qt.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        self.qt.processEvents()
        return predicate()

    def test_async_background_start_keeps_gui_thread_responsive_and_delivers_on_main_thread(self):
        entered = threading.Event()
        release = threading.Event()
        worker_threads = []
        ready_threads = []

        def fake_starter(source, **kwargs):
            worker_threads.append(threading.current_thread())
            entered.set()
            release.wait(2.0)
            return self.session

        self.controller._async_start = True
        self.controller._starter = fake_starter
        self.controller.ready.connect(lambda: ready_threads.append(QThread.currentThread()))

        self.controller.prepare(self.source, 2, 0)
        self.controller._prepare_step()
        self.assertTrue(entered.wait(2.0))
        self.assertTrue(self.controller.preparing)
        # 后台阻塞期间主线程事件循环持续响应，不卡死界面。
        for _ in range(5):
            self.qt.processEvents()
        release.set()

        self.assertTrue(self._wait_until(lambda: bool(ready_threads) and not self.controller._workers))
        self.assertIsNot(worker_threads[0], threading.main_thread())
        self.assertIs(ready_threads[0], self.qt.thread())
        self.assertFalse(self.controller.preparing)
        self.assertEqual(self.state.page, 2)
        self.assertGreaterEqual(self.controller.last_launch_elapsed, 0.0)

    def test_async_cancel_during_background_start_discards_late_session_without_emitting(self):
        entered = threading.Event()
        release = threading.Event()
        ready = Mock()
        failed = Mock()
        self.controller.ready.connect(ready)
        self.controller.failed.connect(failed)

        def fake_starter(source, **kwargs):
            entered.set()
            release.wait(2.0)
            return self.session

        self.controller._async_start = True
        self.controller._starter = fake_starter
        self.controller.prepare(self.source, 1, 0)
        self.controller._prepare_step()
        self.assertTrue(entered.wait(2.0))

        self.controller.cancel_preparation()
        self.assertFalse(self.controller.preparing)
        release.set()

        self.assertTrue(self._wait_until(lambda: not self.controller._workers))
        ready.assert_not_called()
        failed.assert_not_called()
        self.assertIsNone(self.controller.session)
        self.session.close.assert_called_once_with(restore_position=False)

    def test_async_cancel_and_restart_serializes_retiring_worker_and_delivers_second_session(self):
        first_entered = threading.Event()
        first_release = threading.Event()
        second_session, second_state = fake_session(self.source)
        calls = []

        def fake_starter(source, **kwargs):
            idx = len(calls)
            calls.append(idx)
            if idx == 0:
                first_entered.set()
                first_release.wait(2.0)
                return self.session
            return second_session

        ready = Mock()
        failed = Mock()
        self.controller.ready.connect(ready)
        self.controller.failed.connect(failed)
        self.controller._async_start = True
        self.controller._starter = fake_starter

        self.controller.prepare(self.source, 1, 0)
        self.controller._prepare_step()
        self.assertTrue(first_entered.wait(2.0))

        # 取消第一次后台启动并立即重新准备：在旧线程退出前不得并发启动第二个 COM 线程。
        self.controller.cancel_preparation()
        self.controller.prepare(self.source, 2, 0)
        self.controller._prepare_step()
        self.assertEqual(calls, [0])

        first_release.set()
        self.assertTrue(self._wait_until(lambda: ready.call_count == 1 and not self.controller._workers))
        failed.assert_not_called()
        self.assertEqual(calls, [0, 1])
        self.assertIs(self.controller.session, second_session)
        self.assertEqual(second_state.page, 2)
        self.session.close.assert_called_once_with(restore_position=False)

    def test_async_background_failure_emits_failed_on_gui_thread_and_clears_preparing(self):
        failed_events = []

        def fake_starter(source, **kwargs):
            raise RuntimeError('后台启动失败')

        self.controller._async_start = True
        self.controller._starter = fake_starter
        self.controller.failed.connect(lambda msg: failed_events.append((msg, QThread.currentThread())))
        self.controller.prepare(self.source, 1, 0)
        self.controller._prepare_step()

        self.assertTrue(self._wait_until(lambda: bool(failed_events) and not self.controller._workers))
        self.assertEqual(failed_events[0][0], '后台启动失败')
        self.assertIs(failed_events[0][1], self.qt.thread())
        self.assertFalse(self.controller.preparing)

    def test_session_start_worker_reports_com_oserror_unless_cancelled(self):
        from PySide6.QtTest import QSignalSpy

        worker = _SessionStartWorker(
            starter=Mock(), source=Path('demo.pptx'), token=7,
            allow_start=True, windowed=False, preference='auto',
        )
        failed_spy = QSignalSpy(worker.failed)
        with patch('app.presentation.playback.com_apartment', side_effect=OSError('无法初始化演示软件连接：0x8007000E')):
            worker.run()
        self.assertEqual(failed_spy.count(), 1)
        self.assertEqual(failed_spy.at(0)[1], 7)
        self.assertIn('0x8007000E', failed_spy.at(0)[2])

        worker2 = _SessionStartWorker(
            starter=Mock(), source=Path('demo.pptx'), token=8,
            allow_start=True, windowed=False, preference='auto',
        )
        worker2.cancel()
        failed_spy2 = QSignalSpy(worker2.failed)
        with patch('app.presentation.playback.com_apartment', side_effect=OSError('boom')):
            worker2.run()
        self.assertEqual(failed_spy2.count(), 0)


class ReviewerAutoShowTests(SyncPlaybackFixture):
    def setUp(self):
        super().setUp()
        self.page.playback_show._async_start = False
        self.page.project.notes_list = [{'page': 1, 'text': '第一页'}, {'page': 2, 'text': '第二页'}]
        self.page.project.media_list = [self.source.with_suffix('.wav')] * 2
        self.session, self.state = fake_session(self.source)
        self.addCleanup(self.page.playback_show.release)
        self.page.currentSwitch.setChecked(False)
        self.page.set_sync_playback_enabled(True)
        self.ctx.slideshow_watcher.reset_mock()

    def launch(self):
        with patch('app.presentation.playback.PresentationSession.start', return_value=self.session) as start, \
             patch.object(self.page, 'play_audio') as audio:
            self.page.init_play()
            audio.assert_not_called()
            self.assertTrue(self.page.playback_show.preparing)
            self.page.playback_show._prepare_step()
            audio.assert_called_once()
        return start

    def test_enabled_com_prepares_before_audio_and_watches_actual_application(self):
        self.launch().assert_called_once_with(self.source, reuse_open=True, allow_start=True, windowed=False, preference='auto')
        self.ctx.slideshow_watcher.start.assert_called_with(
            Path(self.session.presentation.path),
            application=self.session.presentation.application,
            provider='PowerPoint',
        )
        self.assertEqual(self.settings.page_turn_source(), Path(self.session.presentation.path))
        self.assertEqual(self.page.describe_slideshow(), 'PowerPoint｜全屏放映 · 第 1 页')

    def test_existing_show_reports_actual_mode_even_when_windowed_is_selected(self):
        self.settings.slideshow_display_combo.setCurrentIndex(1)
        self.launch()
        self.assertIn('全屏放映', self.page.describe_slideshow())
        self.session.presentation.window.View.State = 2
        self.assertIn('已暂停', self.page.describe_slideshow())

    def test_paused_show_stops_current_audio_once_and_keeps_borrowed_show(self):
        self.launch()
        self.page._playing_sequence = True
        self.session.presentation.window.View.State = 2
        with patch.object(self.page, 'create_warning_info_bar') as notice:
            self.page.on_slideshow_checked()
            self.page.on_slideshow_checked()
        self.assertFalse(self.page._playing_sequence)
        notice.assert_called_once()
        self.session.close.assert_not_called()
        self.assertIs(self.page.playback_show.session, self.session)

    def test_paused_show_recovers_during_watcher_check_without_stopping_audio(self):
        self.launch()
        self.page._playing_sequence = True
        presentation = self.session.presentation
        presentation.window.View.State = 2
        presentation.resume_background.side_effect = lambda: setattr(presentation.window.View, 'State', 1)
        with patch.object(self.page, 'create_warning_info_bar') as notice:
            self.page.on_slideshow_checked()
        self.assertTrue(self.page._playing_sequence)
        notice.assert_not_called()

    def test_background_window_show_stays_running_without_focus_requirement(self):
        self.session.presentation.window.IsFullScreen = False
        self.launch()
        self.page._playing_sequence = True
        with patch.object(self.page, 'create_warning_info_bar') as notice:
            self.page.on_slideshow_checked()
        self.assertTrue(self.page._playing_sequence)
        notice.assert_not_called()

    def test_selected_windowed_display_is_used_when_starting_playback(self):
        self.settings.slideshow_display_combo.setCurrentIndex(1)
        self.assertTrue(self.ctx.app_settings.get('slideshow_windowed'))
        self.launch().assert_called_once_with(self.source, reuse_open=True, allow_start=True, windowed=True, preference='auto')

    def test_countdown_starts_after_show_and_stopping_keeps_show(self):
        self.page.currentSwitch.setChecked(True)
        with patch('app.presentation.playback.PresentationSession.start', return_value=self.session), \
             patch.object(self.page, 'play_wait') as countdown:
            self.page.init_play()
            countdown.assert_not_called()
            self.page.playback_show._prepare_step()
            countdown.assert_called_once()
        self.page.stop_audio()
        self.session.close.assert_not_called()
        self.assertIs(self.page.playback_show.session, self.session)

    def test_sync_off_or_manual_modes_play_without_starting_office(self):
        with patch('app.presentation.playback.PresentationSession.start') as start, \
             patch.object(self.page, 'play_audio') as audio:
            self.page.set_sync_playback_enabled(False)
            self.page.init_play()
            self.assertEqual(audio.call_count, 1)
            self.page.set_sync_playback_enabled(True)
            for mode in ('window', 'foreground'):
                self.ctx.app_settings.set('page_turn_mode', mode)
                self.page.init_play()
            self.assertEqual(audio.call_count, 3)
            start.assert_not_called()

    def test_cancel_preparation_stops_timer_and_prevents_audio(self):
        with patch('app.presentation.playback.PresentationSession.start') as start, \
             patch.object(self.page, 'play_audio') as audio:
            self.page.init_play()
            self.page.stop_audio()
            self.page.playback_show._prepare_step()
            start.assert_not_called()
            audio.assert_not_called()
        self.assertTrue(self.page.getFileButton.isEnabled())
        self.assertFalse(self.page.is_busy())

    def test_failed_show_only_notifies_and_waits_for_the_next_explicit_play(self):
        with patch('app.presentation.playback.PresentationSession.start',
                   side_effect=[RuntimeError('请先开始放映'), self.session]) as start, \
             patch.object(self.page, 'create_warning_info_bar') as notice, \
             patch.object(self.page, '_bring_playback_dialog_forward') as focus, \
             patch.object(self.page, 'play_audio') as audio, \
             patch.object(self.page, 'play_wait') as countdown, \
             patch('ui.pages.reviewer_page._press_page_down') as keys:
            self.page.init_play()
            self.page.playback_show._prepare_step()
            notice.assert_called_once_with('无法准备播放', '请先开始放映')
            focus.assert_not_called()
            start.assert_called_once()
            audio.assert_not_called()
            countdown.assert_not_called()
            keys.assert_not_called()
            self.assertFalse(self.page.is_busy())
            self.assertFalse(self.page._playing_sequence)
            self.assertFalse(self.page._audio_only_playback)
            self.assertTrue(self.page.playButton.isEnabled())
            self.assertTrue(self.page.getFileButton.isEnabled())
            self.assertEqual(self.page.playButton.accessibleName(), '播放')
            self.assertFalse(self.page.playback_show.timer.isActive())
            # Starting a show and clicking play again remains the user's choice.
            self.page.init_play()
            self.page.playback_show._prepare_step()
            audio.assert_called_once()
            self.assertEqual(start.call_count, 2)
            keys.assert_not_called()
        self.assertTrue(self.ctx.app_settings.get('scroll_enabled'))

    def test_audio_only_page_jump_does_not_control_a_retained_show(self):
        self.launch()
        self.page._audio_only_playback = True
        view = self.session.presentation.window.View
        view.GotoSlide.reset_mock()
        self.page.playing_script_preview.page_requested.emit(2)
        self.assertEqual(self.page.project.current_index, 1)
        view.GotoSlide.assert_not_called()
        with patch.object(self.page, 'play_audio') as audio, \
             patch.object(self.page, '_prepare_playback_show') as prepare:
            self.page.restart_segment()
            audio.assert_called_once()
            prepare.assert_not_called()

    def test_wps_restart_confirmation_rewinds_to_page_first_segment(self):
        self.session.presentation.provider = 'WPS 演示'
        self.page.project.notes_list = [{'page': 1, 'text': 'a'}, {'page': 1, 'text': 'b'}]
        self.page.project.current_index = 1
        with patch('app.presentation.playback.PresentationSession.start', return_value=self.session), \
             patch('ui.pages.reviewer_page.MessageBox') as box, \
             patch.object(self.page, 'play_audio') as audio:
            box.return_value.exec.return_value = True
            self.page.init_play()
            self.page.playback_show._prepare_step()
            self.assertEqual(self.page.project.current_index, 0)
            self.page.playback_show._prepare_step()
            audio.assert_called_once()
        self.session.presentation.window.View.GotoClick.assert_not_called()

    def test_show_exit_stops_audio_and_releases_only_managed_session(self):
        self.launch()
        self.page._playing_sequence = True
        self.session.presentation.is_active.return_value = False
        self.page.on_slideshow_ended()
        self.assertFalse(self.page._playing_sequence)
        self.assertIsNone(self.page.playback_show.session)
        self.session.close.assert_called_once_with(restore_position=False)

    def test_disabling_auto_start_connects_without_launching_and_keeps_countdown_order(self):
        self.ctx.app_settings.set('slideshow_auto_start', False)
        self.launch().assert_called_once_with(self.source, reuse_open=True, allow_start=False, windowed=False, preference='auto')

    def test_navigation_off_keeps_show_position_for_start_jump_reset_and_seek(self):
        self.settings.slideshow_preference_switches['slideshow_sync_navigation'].setChecked(False)
        self.state.page = self.session.presentation.window.View.Slide.SlideIndex = 2
        self.launch()
        view = self.session.presentation.window.View
        self.page.playing_script_preview.page_requested.emit(1)
        self.page.reset_audio()
        with patch.object(self.page, 'play_audio') as audio, \
             patch.object(self.page, '_prepare_playback_show') as prepare:
            self.page.next_segment()
            audio.assert_called_once()
            prepare.assert_not_called()
        view.GotoSlide.assert_not_called()
        view.GotoClick.assert_not_called()
        # Automatic advances remain controlled by the master switch.
        self.page.project.current_index = 0
        self.page.is_play_notes = True
        self.page._playing_sequence = True
        with patch.object(self.page, 'play_audio'):
            self.page.timeout_play_next_audio()
        self.assertEqual(self.page.project.current_index, 1)
        view.Next.assert_called_once()

    def test_exit_without_stop_continues_audio_and_never_controls_the_closed_show(self):
        self.launch()
        self.settings.slideshow_preference_switches['slideshow_stop_on_exit'].setChecked(False)
        self.page._playing_sequence = True
        self.page.is_play_notes = True
        self.session.presentation.is_active.return_value = False
        with patch.object(self.page, 'stop_audio') as stop, \
             patch.object(self.page, 'play_audio') as audio, \
             patch('ui.pages.reviewer_page._press_page_down') as keys:
            self.page.on_slideshow_ended()
            stop.assert_not_called()
            self.assertTrue(self.page._playing_sequence)
            self.assertTrue(self.page._audio_only_playback)
            self.page.timeout_play_next_audio()
            audio.assert_called_once()
            keys.assert_not_called()
        self.assertEqual(self.page.project.current_index, 1)
        self.session.close.assert_called_once_with(restore_position=False)
        self.assertIsNone(self.page.playback_show.session)

    def test_exit_before_watcher_probe_also_continues_when_stop_is_disabled(self):
        self.launch()
        self.ctx.app_settings.set('slideshow_stop_on_exit', False)
        self.page._playing_sequence = True
        self.page.is_play_notes = True
        self.session.presentation.is_active.return_value = False
        with patch.object(self.page, 'play_audio') as audio, \
             patch('ui.pages.reviewer_page._press_page_down') as keys:
            self.page.timeout_play_next_audio()
            audio.assert_called_once()
            keys.assert_not_called()
        self.assertEqual(self.page.project.current_index, 1)
        self.assertTrue(self.page._audio_only_playback)
        self.assertIsNone(self.page.playback_show.session)

    def test_end_of_script_keeps_last_slide_and_stop_cancels_pending_next(self):
        self.launch()
        view = self.session.presentation.window.View
        self.page.project.current_index = 1
        self.state.page = view.Slide.SlideIndex = 2
        self.page.is_play_notes = True
        self.page._playing_sequence = True
        view.GotoSlide.reset_mock()
        self.page.timeout_play_next_audio()
        view.Next.assert_not_called()
        view.GotoSlide.assert_not_called()
        self.session.close.assert_not_called()
        self.assertEqual(self.state.page, 2)
        self.page.next_timer.start(100)
        self.page.stop_audio()
        self.assertFalse(self.page.next_timer.isActive())

    def test_switching_script_releases_runtime_show_without_changing_original_link(self):
        self.launch()
        self.page.clean_and_reset()
        self.session.close.assert_called_once_with(restore_position=False)
        self.assertEqual(self.page.project.presentation_path, self.source)

    def test_self_click_suppression_uses_live_position_instead_of_stale_watcher_cache(self):
        self.page.project.notes = {1: '一段●二段●三段', 2: '二页'}
        self.page.project.notes_list = [
            {'page': 1, 'text': '一段'}, {'page': 1, 'text': '二段'},
            {'page': 1, 'text': '三段'}, {'page': 2, 'text': '二页'},
        ]
        self.page.project.media_list = [self.source.with_suffix('.wav')] * 4
        self.launch()
        self.ctx.app_settings.set('slideshow_sync_navigation', False)
        self.page.project.current_index = 1
        self.page._playing_sequence = True
        self.page.is_play_notes = True
        self.state.click = 0
        self.ctx.slideshow_watcher._last_slide = 1
        self.ctx.slideshow_watcher._last_click = 1
        with patch.object(self.page, 'play_audio') as audio:
            self.page.timeout_play_next_audio()
            self.assertEqual(self.page.project.current_index, 2)
            self.page.on_slideshow_click_changed(1, 1)
            self.assertEqual(self.page.project.current_index, 2)
            audio.assert_called_once()

    def test_cancel_before_launch_and_launch_failure_restore_slideshow_watching(self):
        self.ctx.slideshow_watcher.start.reset_mock()
        self.page.init_play()
        self.page.stop_audio()
        self.ctx.slideshow_watcher.start.assert_called_with(self.source)

        self.ctx.slideshow_watcher.start.reset_mock()
        with patch('app.presentation.playback.PresentationSession.start',
                   side_effect=RuntimeError('无法启动')), \
             patch.object(self.page, 'create_warning_info_bar'):
            self.page.init_play()
            self.page.playback_show._prepare_step()
        self.ctx.slideshow_watcher.start.assert_called_with(self.source)

    def test_manual_click_advance_and_rollback_during_sync_playback_resync_audio(self):
        self.page.project.notes = {1: '一段●二段●三段', 2: '二页一段'}
        self.page.project.notes_list = [
            {'page': 1, 'text': '一段'},
            {'page': 1, 'text': '二段'},
            {'page': 1, 'text': '三段'},
            {'page': 2, 'text': '二页一段'},
        ]
        self.page.project.media_list = [self.source.with_suffix('.wav')] * 4
        self.page.project.current_index = 0
        self.launch()
        self.page._playing_sequence = True
        self.page.is_play_notes = True

        with patch.object(self.page, 'play_audio') as audio:
            # 播放中手动提前触发页内动画：立即跳到第 2 段并重启朗读。
            self.state.click = 1
            self.page.on_slideshow_click_changed(1, 1)
            self.assertEqual(self.page.project.current_index, 1)
            self.assertEqual(self.page.playback_show.segment, (1, 1))
            audio.assert_called_once()

            # 继续提前触发到第 3 段。
            self.state.click = 2
            self.page.on_slideshow_click_changed(1, 2)
            self.assertEqual(self.page.project.current_index, 2)
            self.assertEqual(audio.call_count, 2)

            # 手动回滚动画回到第 1 段：同样实时跟上并重启朗读。
            self.state.click = 0
            self.page.on_slideshow_click_changed(1, 0)
            self.assertEqual(self.page.project.current_index, 0)
            self.assertEqual(self.page.playback_show.segment, (1, 0))
            self.assertEqual(audio.call_count, 3)

            # 软件自身推进页内动画后到达的异步点击回调（即使未对齐偏移）不打断当前朗读。
            self.ctx.app_settings.set('slideshow_sync_navigation', False)
            self.page.project.current_index = 1
            self.state.click = 0
            self.page.timeout_play_next_audio()
            self.assertEqual(self.page.project.current_index, 2)
            self.assertEqual(audio.call_count, 4)
            self.page.on_slideshow_click_changed(1, 1)
            self.assertEqual(self.page.project.current_index, 2)
            self.assertEqual(audio.call_count, 4)

            # 从第 2 页手动退回第 1 页末段点击状态：一步到位切至末段，后续重复点击回调不再二次重播。
            self.page.project.current_index = 3
            self.state.page = 1
            self.state.click = 2
            self.ctx.slideshow_watcher.last_click_for.return_value = 2
            self.page.on_slideshow_slide_changed(1)
            self.assertEqual(self.page.project.current_index, 2)
            self.assertEqual(audio.call_count, 5)
            self.page.on_slideshow_click_changed(1, 2)
            self.assertEqual(audio.call_count, 5)

    def test_undone_opening_auto_animation_resyncs_on_manual_replay_and_continue(self):
        self.page.project.notes = {1: '一段●二段●三段', 2: '二页一段'}
        self.page.project.notes_list = [
            {'page': 1, 'text': '一段'},
            {'page': 1, 'text': '二段'},
            {'page': 1, 'text': '三段'},
            {'page': 2, 'text': '二页一段'},
        ]
        self.page.project.media_list = [self.source.with_suffix('.wav')] * 4
        self.page.project.current_index = 0
        self.launch()
        self.page._playing_sequence = True
        self.page.is_play_notes = True

        with patch.object(self.page, 'play_audio') as audio:
            # 正在播放第 1 段时用户在 PPT 按向上翻撤回自动动画（0 -> -1）：记录状态，不打断也不抢回控制权。
            self.state.click = -1
            self.ctx.slideshow_watcher._last_slide = 1
            self.ctx.slideshow_watcher._last_click = -1
            self.page.on_slideshow_click_changed(1, -1)
            self.assertEqual(self.page.project.current_index, 0)
            self.assertEqual(self.page._pre_auto_animation_page, 1)
            audio.assert_not_called()

            # 用户手动向下翻重播页首自动动画（-1 -> 0）：同步从头重播第 1 段。
            self.state.click = 0
            self.ctx.slideshow_watcher._last_click = 0
            self.page.on_slideshow_click_changed(1, 0)
            self.assertEqual(self.page.project.current_index, 0)
            self.assertIsNone(self.page._pre_auto_animation_page)
            audio.assert_called_once()

            # 再次向上翻撤回自动动画（0 -> -1）后不再操作，待第 1 段播完继续推进到第 2 段：
            # PPT 恢复自动动画并推进到 click 1，与第 2 段保持对齐且后续异步回调不打断朗读。
            self.state.click = -1
            self.ctx.slideshow_watcher._last_click = -1
            self.page.on_slideshow_click_changed(1, -1)
            self.page.timeout_play_next_audio()
            self.assertEqual(self.page.project.current_index, 1)
            self.assertEqual(self.state.click, 1)
            self.assertEqual(audio.call_count, 2)
            self.page.on_slideshow_click_changed(1, 1)
            self.assertEqual(self.page.project.current_index, 1)
            self.assertEqual(audio.call_count, 2)

    def test_preparing_displays_status_progress_tooltip_and_guards_buffered_double_click(self):
        self.page.resize(780, 700)
        self.page.show()
        self.addCleanup(self.page.hide)
        self.qt.processEvents()
        self.assertTrue(self.page.IndeterminateProgressBar.isHidden())
        self.assertTrue(self.page.playback_status_widget.isHidden())
        self.assertNotEqual(
            self.page.playback_status_ring.aniGroup.state(),
            self.page.playback_status_ring.aniGroup.State.Running,
        )
        self.assertEqual(self.page.statusLabel.text(), '已导入')

        with patch('app.presentation.playback.PresentationSession.start', return_value=self.session), \
             patch.object(self.page, 'play_audio') as audio:
            self.page.init_play()
            self.assertTrue(self.page.playback_show.preparing)
            self.assertGreater(self.page.playback_show.timer.interval(), 0)
            # 准备放映时保持导入状态与进度条稳定，仅在播放控制标题行展示旋转加载环与完整文字。
            self.assertEqual(self.page.statusLabel.text(), '已导入')
            self.assertTrue(self.page.IndeterminateProgressBar.isHidden())
            self.assertFalse(self.page.playback_status_widget.isHidden())
            self.assertEqual(
                self.page.playback_status_ring.aniGroup.state(),
                self.page.playback_status_ring.aniGroup.State.Running,
            )
            self.assertIn('准备 PPT 放映', self.page.playback_status_label.text())
            self.assertGreaterEqual(
                self.page.playback_status_label.width(),
                self.page.playback_status_label.sizeHint().width(),
            )
            self.assertEqual(self.page.playButton.accessibleName(), '停止')
            self.assertIn('取消', self.page.playButton.toolTip())

            # 模拟冷启动阻塞耗时超过阈值（0.6s），就绪后积压在消息队列里的重复点击不会误停播放。
            with patch('app.presentation.playback.time.monotonic', side_effect=[100.0, 100.6, 100.6]):
                self.page.playback_show._prepare_step()
            audio.assert_called_once()
            self.assertEqual(self.page.statusLabel.text(), '已导入')
            self.assertTrue(self.page.IndeterminateProgressBar.isHidden())
            self.assertTrue(self.page.playback_status_widget.isHidden())
            self.assertNotEqual(
                self.page.playback_status_ring.aniGroup.state(),
                self.page.playback_status_ring.aniGroup.State.Running,
            )

            self.page._playing_sequence = True
            with patch('ui.pages.reviewer_page.time.monotonic', return_value=100.7):
                self.page.toggle_play()
            self.assertTrue(self.page._playing_sequence)

            # 超过短暂防误触保护期后，主动点击停止立即生效。
            with patch('ui.pages.reviewer_page.time.monotonic', return_value=101.2):
                self.page.toggle_play()
            self.assertFalse(self.page._playing_sequence)

    def test_async_preparing_keeps_progress_ring_active_and_cancel_stops_immediately(self):
        entered = threading.Event()
        release = threading.Event()

        def fake_starter(source, **kwargs):
            entered.set()
            release.wait(2.0)
            return self.session

        self.page.playback_show._async_start = True
        self.page.playback_show._starter = fake_starter
        with patch.object(self.page, 'play_audio') as audio:
            self.page.init_play()
            self.page.playback_show._prepare_step()
            self.assertTrue(entered.wait(2.0))
            self.assertTrue(self.page.playback_show.preparing)
            self.assertFalse(self.page.playback_status_widget.isHidden())
            self.assertEqual(
                self.page.playback_status_ring.aniGroup.state(),
                self.page.playback_status_ring.aniGroup.State.Running,
            )

            # 后台启动中点击停止：主界面立即恢复，后台晚到会话被静默清理且不播放音频。
            self.ctx.slideshow_watcher.start.reset_mock()
            self.page.toggle_play()
            self.ctx.slideshow_watcher.start.assert_not_called()
            self.assertFalse(self.page.playback_show.preparing)
            self.assertTrue(self.page.playback_status_widget.isHidden())
            self.assertNotEqual(
                self.page.playback_status_ring.aniGroup.state(),
                self.page.playback_status_ring.aniGroup.State.Running,
            )
            self.assertEqual(self.page.playButton.accessibleName(), '播放')

            release.set()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and self.page.playback_show._workers:
                self.qt.processEvents()
                time.sleep(0.01)
            self.qt.processEvents()
            audio.assert_not_called()
            self.session.close.assert_called_once_with(restore_position=False)
            self.ctx.slideshow_watcher.start.assert_called_with(self.source)

    def test_powerpoint_on_slideshow_end_while_window_closing_waits_and_stops_audio(self):
        watcher = slideshow.SlideshowWatcher()
        self.addCleanup(watcher.stop)
        watcher.show_ended.connect(self.page.on_slideshow_ended)
        self.ctx.slideshow_watcher = watcher

        captured = {}

        def fake_with_events(app, cls):
            captured['handler'] = cls()
            return Mock()

        with patch('win32com.client.WithEvents', side_effect=fake_with_events):
            self.launch()
        self.page._playing_sequence = True
        self.page.is_play_notes = True
        self.assertTrue(watcher._had_show)

        # 真实 PowerPoint 派发 OnSlideShowEnd 时 SlideShowWindows 仍为 1，但 window.Presentation 会抛出无放映视图错误，
        # 而旧的 is_active() 仍可能暂时返回 True；回调内不得提前清空 _had_show，必须走短延迟复查确认退出。
        dying_window = Mock()
        type(dying_window).Presentation = property(
            lambda _obj: (_ for _ in ()).throw(RuntimeError('no slide show view'))
        )
        pres = self.session.presentation.window.Presentation
        self.session.presentation.application.SlideShowWindows.Item.return_value = dying_window
        captured['handler'].OnSlideShowEnd(pres)
        self.assertTrue(watcher._had_show)
        self.assertTrue(watcher._end_probe_timer.isActive())
        self.assertTrue(self.page._playing_sequence)

        # 等待短延迟复查期间的 _pump 不提前清空状态。
        with patch('pythoncom.PumpWaitingMessages'):
            watcher._pump()
        self.assertTrue(watcher._had_show)

        # 若复查瞬间 PowerPoint 暂时返回 RPC_E_CALL_REJECTED，则继续顺延复查而不丢失退出事件。
        def raise_busy(_index):
            raise RuntimeError(-2147418111, 'RPC_E_CALL_REJECTED')

        self.session.presentation.application.SlideShowWindows.Item.side_effect = raise_busy
        watcher._confirm_show_ended()
        self.assertTrue(watcher._had_show)
        self.assertTrue(watcher._end_probe_timer.isActive())

        # 随后放映窗口真正关闭，复查立即触发 show_ended 并按开关停止朗读、释放会话。
        self.session.presentation.application.SlideShowWindows.Item.side_effect = None
        self.session.presentation.application.SlideShowWindows.Count = 0
        self.session.presentation.is_active.return_value = False
        with patch('app.presentation.slideshow._running_apps', return_value=[]):
            watcher._confirm_show_ended()
        self.assertFalse(watcher._had_show)
        self.assertFalse(self.page._playing_sequence)
        self.assertIsNone(self.page.playback_show.session)
        self.session.close.assert_called_once_with(restore_position=False)

    def test_powerpoint_on_slideshow_end_respects_stop_on_exit_off(self):
        self.ctx.app_settings.set('slideshow_stop_on_exit', False)
        watcher = slideshow.SlideshowWatcher()
        self.addCleanup(watcher.stop)
        watcher.show_ended.connect(self.page.on_slideshow_ended)
        self.ctx.slideshow_watcher = watcher

        captured = {}

        def fake_with_events(app, cls):
            captured['handler'] = cls()
            return Mock()

        with patch('win32com.client.WithEvents', side_effect=fake_with_events):
            self.launch()
        self.page._playing_sequence = True
        self.page.is_play_notes = True

        captured['handler'].OnSlideShowEnd(self.session.presentation.window.Presentation)
        self.session.presentation.application.SlideShowWindows.Count = 0
        self.session.presentation.is_active.return_value = False
        with patch('app.presentation.slideshow._running_apps', return_value=[]):
            watcher._confirm_show_ended()

        self.assertTrue(self.page._playing_sequence)
        self.assertTrue(self.page._audio_only_playback)
        self.assertIsNone(self.page.playback_show.session)
        self.session.close.assert_called_once_with(restore_position=False)

    def test_external_slide_sync_updates_playback_show_and_ignores_transient_events(self):
        self.launch()
        self.assertIsNotNone(self.page.playback_show.session)

        # 外部手动切页同步时，应更新当前索引并通知 playback_show 同步坐标。
        with patch.object(self.page.playback_show, 'sync_external_position') as sync_pos:
            self.page._sync_to_external_slide(2)
        sync_pos.assert_called_once_with(2, 0)
        self.assertEqual(self.page.project.current_index, 1)

        # 放映准备期或本程序主动翻页期到达的切页/动画事件应直接忽略，解除后正常响应。
        self.page.project.current_index = 0
        self.page._playing_sequence = True
        self.ctx.app_settings.set('slideshow_follow_page', True)
        self.ctx.app_settings.set('page_turn_mode', 'com')
        with patch.object(self.page, '_sync_to_external_slide') as sync_slide, \
             patch.object(self.page, '_apply_external_playback_sync') as apply_sync:
            self.page.playback_show.preparing = True
            self.page.on_slideshow_slide_changed(2)
            self.page.on_slideshow_click_changed(2, 0)
            self.page.playback_show.preparing = False
            self.page._advancing_show = True
            self.page.on_slideshow_slide_changed(2)
            self.page.on_slideshow_click_changed(2, 0)
            self.page._advancing_show = False
            sync_slide.assert_not_called()
            apply_sync.assert_not_called()

            self.page.on_slideshow_slide_changed(2)
            apply_sync.assert_called_once_with(2, 1)


class PreferredWatcherTests(QtTestCase):

    def test_direct_application_is_used_and_existing_probe_detects_wps_exit(self):
        session, _ = fake_session(Path('lesson.pptx'))
        watcher = slideshow.SlideshowWatcher()
        self.addCleanup(watcher.stop)
        with patch('win32com.client.WithEvents', return_value=Mock()) as events, \
             patch('app.presentation.slideshow._running_apps') as lookup:
            watcher.start(session.presentation.path, application=session.presentation.application)
            events.assert_called_once()
            lookup.assert_not_called()
        self.assertTrue(watcher._had_show)
        ended = Mock()
        watcher.show_ended.connect(ended)
        watcher.show_ended.connect(watcher.stop)
        session.presentation.application.SlideShowWindows.Count = 0
        watcher._pump_ticks = watcher.PROBE_EVERY - 1
        with patch('pythoncom.PumpWaitingMessages'):
            watcher._pump()
        ended.assert_called_once()
        self.assertFalse(watcher._pump_timer.isActive())
        self.assertFalse(watcher._retry_timer.isActive())

    def test_existing_show_probe_checks_playback_without_an_extra_timer(self):
        session, _ = fake_session(Path('lesson.pptx'))
        watcher = slideshow.SlideshowWatcher()
        self.addCleanup(watcher.stop)
        watcher._app = session.presentation.application
        watcher.source_path = session.presentation.path
        checked = Mock()
        watcher.show_checked.connect(checked)
        with patch('pythoncom.PumpWaitingMessages'):
            for _ in range(watcher.PROBE_EVERY):
                watcher._pump()
        checked.assert_called_once()

    def test_custom_show_events_use_document_page_instead_of_show_order(self):
        watcher = slideshow.SlideshowWatcher()
        watcher.source_path = Path('lesson.pptx')
        changed = Mock()
        watcher.slide_changed.connect(changed)
        handler = slideshow._make_handler(watcher)()
        window = NS(Presentation=NS(FullName='lesson.pptx'),
                    View=NS(Slide=NS(SlideIndex=5), CurrentShowPosition=1))
        handler.OnSlideShowNextSlide(window)
        changed.assert_called_once_with(5)
        self.assertEqual(slideshow._slide_index(NS(CurrentShowPosition=2)), 2)
        watcher.stop()

    def test_external_attach_emits_began_and_initial_slide_and_polls_wps_fallback(self):
        session, state = fake_session(Path('lesson.pptx'))
        state.page = 2
        session.presentation.window.View.Slide.SlideIndex = 2
        watcher = slideshow.SlideshowWatcher()
        self.addCleanup(watcher.stop)
        began = Mock()
        changed = Mock()
        ended = Mock()
        watcher.show_began.connect(began)
        watcher.slide_changed.connect(changed)
        watcher.show_ended.connect(ended)

        with patch('win32com.client.WithEvents', return_value=Mock()), \
             patch('app.presentation.slideshow._running_apps',
                   return_value=[('WPS 演示', session.presentation.application)]):
            watcher.start(session.presentation.path)
        began.assert_called_once()
        changed.assert_called_once_with(2)

        # WPS 未派发换页 COM 事件时，轮询补齐页码同步。
        session.presentation.window.View.Slide.SlideIndex = 4
        watcher._pump_ticks = watcher.PROBE_EVERY - 1
        with patch('pythoncom.PumpWaitingMessages'):
            watcher._pump()
        self.assertEqual(changed.call_args_list[-1].args, (4,))

        # 放映结束后再重新单独启动放映，轮询补齐 show_ended 与再次 show_began。
        session.presentation.application.SlideShowWindows.Count = 0
        watcher._pump_ticks = watcher.PROBE_EVERY - 1
        with patch('pythoncom.PumpWaitingMessages'):
            watcher._pump()
        ended.assert_called_once()

        session.presentation.application.SlideShowWindows.Count = 1
        session.presentation.window.View.Slide.SlideIndex = 1
        watcher._pump_ticks = watcher.PROBE_EVERY - 1
        with patch('pythoncom.PumpWaitingMessages'):
            watcher._pump()
        self.assertEqual(began.call_count, 2)
        self.assertEqual(changed.call_args_list[-1].args, (1,))

    def test_powerpoint_click_events_probe_delayed_increment_and_previous_undo(self):
        session, state = fake_session(Path('lesson.pptx'))
        session.presentation.application.Name = 'Microsoft PowerPoint'
        state.page = 1
        state.click = 0
        session.presentation.window.View.Slide.SlideIndex = 1

        watcher = slideshow.SlideshowWatcher()
        self.addCleanup(watcher.stop)
        slides = []
        clicks = []
        watcher.slide_changed.connect(slides.append)
        watcher.click_changed.connect(lambda p, c: clicks.append((p, c)))

        captured_handler = {}

        def fake_with_events(app, cls):
            captured_handler['inst'] = cls()
            return Mock()

        with patch('win32com.client.WithEvents', side_effect=fake_with_events), \
             patch('app.presentation.slideshow._running_apps',
                   return_value=[('PowerPoint', session.presentation.application)]):
            watcher.start(session.presentation.path)
        self.assertEqual(slides, [1])
        self.assertEqual(clicks, [])

        handler = captured_handler['inst']
        wn = session.presentation.window

        # PowerPoint 在 GetClickIndex 递增前先发 OnSlideShowNextClick：触发 35ms 微探测后补发 click_changed。
        handler.OnSlideShowNextClick(wn, None)
        self.assertEqual(clicks, [])
        self.assertTrue(watcher._click_probe_timer.isActive())
        state.click = 1
        watcher._sync_position()
        self.assertEqual(clicks, [(1, 1)])

        # 继续推进到第 2 次点击动画。
        state.click = 2
        handler.OnSlideShowNextClick(wn, None)
        self.assertEqual(clicks, [(1, 1), (1, 2)])

        # 在 PowerPoint 中按上一步撤回一次点击动画：OnSlideShowOnPrevious 同步退回。
        state.click = 1
        handler.OnSlideShowOnPrevious(wn)
        self.assertEqual(clicks, [(1, 1), (1, 2), (1, 1)])

        # 翻到第 2 页后又退回第 1 页末段（GetClickIndex 直接为 2）：先换页再同步点击序号。
        state.page = 2
        state.click = 0
        wn.View.Slide.SlideIndex = 2
        handler.OnSlideShowNextSlide(wn)
        self.assertEqual(slides, [1, 2])

        state.page = 1
        state.click = 2
        wn.View.Slide.SlideIndex = 1
        handler.OnSlideShowNextSlide(wn)
        self.assertEqual(slides, [1, 2, 1])
        self.assertEqual(clicks[-1], (1, 2))

    def test_wps_one_based_click_index_is_normalized_and_synced_on_pump(self):
        session, state = fake_session(Path('lesson.pptx'))
        session.presentation.application.Name = 'WPS Presentation'
        state.page = 1
        state.click = 1  # WPS 在部分版本中进入页面时即返回 1
        session.presentation.window.View.Slide.SlideIndex = 1

        watcher = slideshow.SlideshowWatcher()
        self.addCleanup(watcher.stop)
        slides = []
        clicks = []
        watcher.slide_changed.connect(slides.append)
        watcher.click_changed.connect(lambda p, c: clicks.append((p, c)))

        with patch('win32com.client.WithEvents', return_value=Mock()), \
             patch('app.presentation.slideshow._running_apps',
                   return_value=[('WPS 演示', session.presentation.application)]):
            watcher.start(session.presentation.path)
        self.assertEqual(slides, [1])
        self.assertEqual(clicks, [])
        self.assertEqual(watcher.current_click(), 0)

        # WPS 未派发点击事件，仅通过消息泵轮询检测到 raw click 从 1 增至 2、3 -> 归一化为 1、2。
        state.click = 2
        with patch('pythoncom.PumpWaitingMessages'):
            watcher._pump()
        self.assertEqual(clicks, [(1, 1)])
        self.assertEqual(watcher.current_click(), 1)

        state.click = 3
        with patch('pythoncom.PumpWaitingMessages'):
            watcher._pump()
        self.assertEqual(clicks, [(1, 1), (1, 2)])

        # 切到下一页且 WPS 初始 click 仍为 1：归零基准，不误发 click_changed。
        state.page = 2
        state.click = 1
        session.presentation.window.View.Slide.SlideIndex = 2
        with patch('pythoncom.PumpWaitingMessages'):
            watcher._pump()
        self.assertEqual(slides, [1, 2])
        self.assertEqual(clicks, [(1, 1), (1, 2)])
        self.assertEqual(watcher.current_click(), 0)

        # 非整数 GetClickIndex 返回值被安全忽略。
        self.assertIsNone(slideshow._click_index(NS(GetClickIndex=lambda: True)))
        self.assertIsNone(slideshow._click_index(NS()))

    def test_watcher_fast_exit_polling_detach_and_withevents_fallback(self):
        session, state = fake_session(Path('lesson.pptx'))
        session.presentation.application.Name = 'Microsoft PowerPoint'
        watcher = slideshow.SlideshowWatcher()
        self.addCleanup(watcher.stop)
        ended = Mock()
        clicks = []
        watcher.show_ended.connect(ended)
        watcher.click_changed.connect(lambda p, c: clicks.append((p, c)))

        # WithEvents 注册失败时退化为轮询模式，不丢失点击推进与退出检测。
        with patch('win32com.client.WithEvents', side_effect=RuntimeError('no typelib')), \
             patch('app.presentation.slideshow._running_apps',
                   return_value=[('PowerPoint', session.presentation.application)]):
            watcher.start(session.presentation.path)
        self.assertIs(watcher._app, session.presentation.application)
        self.assertIsNone(watcher._connection)
        self.assertTrue(watcher._pump_timer.isActive())
        self.assertTrue(watcher._had_show)

        state.click = 1
        with patch('pythoncom.PumpWaitingMessages'):
            watcher._pump()
        self.assertEqual(clicks, [(1, 1)])

        # 放映窗口关闭后，下一次 _pump（无需等满 PROBE_EVERY 次）即立刻触发 show_ended。
        session.presentation.application.SlideShowWindows.Count = 0
        watcher._pump_ticks = 0
        with patch('pythoncom.PumpWaitingMessages'):
            watcher._pump()
        ended.assert_called_once()

        # 演示软件在放映中异常断开时，_detach 也补发 show_ended。
        watcher._had_show = True
        with patch('pythoncom.PumpWaitingMessages', side_effect=RuntimeError('disconnected')):
            watcher._pump()
        self.assertEqual(ended.call_count, 2)
        self.assertFalse(watcher._had_show)

    def test_active_probe_preserves_show_when_later_liveness_check_would_report_busy(self):
        session, _state = fake_session(Path('lesson.pptx'))
        watcher = slideshow.SlideshowWatcher()
        self.addCleanup(watcher.stop)
        ended = Mock()
        watcher.show_ended.connect(ended)
        with patch('win32com.client.WithEvents', return_value=Mock()):
            watcher.start(session.presentation.path, application=session.presentation.application)
        for had_show in (True, False):
            with self.subTest(had_show=had_show):
                watcher._had_show = had_show
                watcher._pump_ticks = watcher.PROBE_EVERY - 1
                with patch('pythoncom.PumpWaitingMessages'), \
                     patch.object(watcher, '_alive', return_value=False):
                    watcher._pump()
                self.assertTrue(watcher._had_show)
                self.assertIs(watcher._app, session.presentation.application)
                ended.assert_not_called()

    def test_watcher_ignores_transient_com_busy_during_pump(self):
        session, _state = fake_session(Path('lesson.pptx'))
        watcher = slideshow.SlideshowWatcher()
        self.addCleanup(watcher.stop)
        ended = Mock()
        watcher.show_ended.connect(ended)
        with patch('win32com.client.WithEvents', return_value=Mock()):
            watcher.start(session.presentation.path, application=session.presentation.application)
        self.assertTrue(watcher._had_show)

        # COM 瞬时返回 RPC_E_CALL_REJECTED 时跳过本次探测，不误报放映退出也不主动断连。
        def busy_windows():
            raise RuntimeError(-2147418111, 'RPC_E_CALL_REJECTED')

        orig_windows = session.presentation.application.SlideShowWindows
        type(session.presentation.application).SlideShowWindows = property(lambda _self: busy_windows())
        try:
            with patch('pythoncom.PumpWaitingMessages'):
                watcher._pump()
        finally:
            del type(session.presentation.application).SlideShowWindows
            session.presentation.application.SlideShowWindows = orig_windows
        self.assertTrue(watcher._had_show)
        self.assertIs(watcher._app, session.presentation.application)
        ended.assert_not_called()

    def test_session_start_reuses_single_running_applications_scan(self):
        from app.presentation.session import PresentationSession

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        source = Path(folder.name) / 'deck.pptx'
        source.write_bytes(b'pptx')
        doc = Mock(FullName=str(source))
        show = NS(View=Mock(Slide=NS(SlideIndex=1)), Presentation=doc, _oleobj_=object())
        doc.SlideShowSettings.Run.return_value = show
        app = Mock()
        app.Presentations.Count = 1
        app.Presentations.Item.return_value = doc
        app.SlideShowWindows.Count = 0
        app.SlideShowWindows.Item.return_value = show
        adapter = Mock(window=show, path=str(source), provider='PowerPoint')

        def after_run():
            app.SlideShowWindows.Count = 1
            return show

        doc.SlideShowSettings.Run.side_effect = after_run
        with patch('app.presentation.session.ensure_com', return_value=True), \
             patch('app.presentation.control.ensure_com', return_value=True), \
             patch('app.presentation.control.running_applications',
                   return_value=[('PowerPoint.Application', 'PowerPoint', app)]) as ctrl_scan, \
             patch('app.presentation.session.running_applications') as session_scan, \
             patch('app.presentation.session.PresentationControl', return_value=adapter):
            session = PresentationSession.start(source, reuse_open=True)
        ctrl_scan.assert_called_once()
        session_scan.assert_not_called()
        self.assertIs(session.presentation, adapter)

    def test_watcher_pump_probes_once_per_tick_even_on_probe_boundary(self):
        session, _state = fake_session(Path('lesson.pptx'))
        watcher = slideshow.SlideshowWatcher()
        self.addCleanup(watcher.stop)
        checked = Mock()
        watcher.show_checked.connect(checked)
        with patch('win32com.client.WithEvents', return_value=Mock()):
            watcher.start(session.presentation.path, application=session.presentation.application,
                          provider='PowerPoint')
        self.assertEqual(watcher._provider, 'PowerPoint')

        watcher._pump_ticks = watcher.PROBE_EVERY - 1
        with patch('pythoncom.PumpWaitingMessages'), \
             patch.object(watcher, '_probe_show', wraps=watcher._probe_show) as probe_spy, \
             patch.object(watcher, '_sync_position', wraps=watcher._sync_position) as sync_spy:
            watcher._pump()
        probe_spy.assert_called_once()
        sync_spy.assert_called_once()
        checked.assert_called_once()

    def test_watcher_tracks_minus_one_auto_animation_state_and_ignores_invalid_timeline(self):
        # 有效时间轴下 -1 表示页首自动动画已撤回；GetClickCount() == -1 表示无有效时间轴。
        self.assertEqual(slideshow._click_index(NS(GetClickIndex=lambda: -1, GetClickCount=lambda: 2)), -1)
        self.assertEqual(slideshow._click_index(NS(GetClickIndex=lambda: -1, GetClickCount=lambda: 0)), -1)
        self.assertIsNone(slideshow._click_index(NS(GetClickIndex=lambda: -1, GetClickCount=lambda: -1)))
        self.assertIsNone(slideshow._click_count(NS(GetClickCount=lambda: -1)))

        session, state = fake_session(Path('lesson.pptx'))
        session.presentation.application.Name = 'Microsoft PowerPoint'
        state.page = 1
        state.click = 0
        session.presentation.window.View.Slide.SlideIndex = 1
        session.presentation.window.View.GetClickCount.return_value = 2

        watcher = slideshow.SlideshowWatcher()
        self.addCleanup(watcher.stop)
        clicks = []
        watcher.click_changed.connect(lambda p, c: clicks.append((p, c)))

        captured_handler = {}

        def fake_with_events(app, cls):
            captured_handler['inst'] = cls()
            return Mock()

        with patch('win32com.client.WithEvents', side_effect=fake_with_events), \
             patch('app.presentation.slideshow._running_apps',
                   return_value=[('PowerPoint', session.presentation.application)]):
            watcher.start(session.presentation.path)
        handler = captured_handler['inst']
        wn = session.presentation.window

        # 按向上翻撤回页首自动动画：0 -> -1 立即发出 click_changed(1, -1)。
        state.click = -1
        handler.OnSlideShowOnPrevious(wn)
        self.assertEqual(clicks, [(1, -1)])
        self.assertEqual(watcher.current_click(), -1)

        # 再次向下翻重播自动动画：-1 -> 0 发出 click_changed(1, 0)。
        state.click = 0
        handler.OnSlideShowOnNext(wn)
        self.assertEqual(clicks, [(1, -1), (1, 0)])
        self.assertEqual(watcher.current_click(), 0)

        # 兜底 slideshow.advance() 遇到 -1 时先恢复自动动画再执行实际前进。
        state.click = -1
        with patch('app.presentation.slideshow._active_views', return_value=('PowerPoint', [wn.View])):
            self.assertTrue(slideshow.advance(session.presentation.path))
        self.assertEqual(state.click, 1)


if __name__ == '__main__':
    unittest.main()
