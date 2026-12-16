"""悬浮控制条、无焦点浮层、把手拖动、迷你胶囊、快速跳页、可滚动提词与主窗口联动测试。"""

import ctypes
import sys
import tempfile
import threading
import time
import unittest
import warnings
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QRect, Qt, QThread
from PySide6.QtGui import (
    QCloseEvent,
    QEnterEvent,
    QHelpEvent,
    QImage,
    QMouseEvent,
    QPainter,
    QWheelEvent,
)
from PySide6.QtWidgets import QAbstractButton, QWidget
from qt_test_case import QtTestCase

from app.audio.playback import PlaybackBus
from app.presentation.com import PROG_IDS
from app.project.model import ProjectSession
from app.settings_store import AppSettings
from app.window import Window
from tts_engine import TTSEngine
from ui import theme
from ui.compact_bar import (
    _HTCLIENT,
    _MA_NOACTIVATE,
    _WM_CAPTURECHANGED,
    _WM_LBUTTONDOWN,
    _WM_LBUTTONUP,
    _WM_MOUSEACTIVATE,
    _WM_SETCURSOR,
    CompactFloatingBar,
    CompactModeTitleButton,
    CompactPlaybackState,
    _Win32Msg,
    match_screen_by_physical_rect,
    resolve_target_screen,
)
from ui.tooltips import install_fluent_tooltips


def _make_context():
    engine = TTSEngine()
    engine.set_mode('edge')
    settings = AppSettings()
    settings.set('onboarding_seen', True)
    settings.set('auto_check_updates', False)
    settings.set('resume_last_session', False)
    return NS(
        version='1.10.0',
        tts_engine=engine,
        app_settings=settings,
        config=Mock(),
        playback_bus=PlaybackBus(),
        hotkeys=Mock(),
        slideshow_watcher=Mock(),
        updated_to='',
        project=ProjectSession(),
    )


def _mouse_event(etype, local_pos: QPointF, global_pos: QPointF,
                 button=Qt.MouseButton.LeftButton, buttons=Qt.MouseButton.LeftButton):
    return QMouseEvent(etype, local_pos, local_pos, global_pos, button, buttons, Qt.KeyboardModifier.NoModifier)


class CompactFloatingBarUnitTests(QtTestCase):

    def setUp(self):
        super().setUp()
        self.ctx = _make_context()
        self.bar = CompactFloatingBar(self.ctx)
        self.addCleanup(self._dispose_bar)

    def _dispose_bar(self):
        self.bar.prepare_shutdown()
        self.bar.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def _sample_state(self, **overrides):
        params = {
            'ready': True,
            'has_notes': True,
            'playing': True,
            'page': 3,
            'page_count': 12,
            'page_segment': 2,
            'page_segment_count': 4,
            'max_page_segments': 4,
            'can_play': True,
            'can_prev': True,
            'can_next': True,
            'can_replay': True,
            'script_text': '这是当前正在朗读的讲稿段落，用来验证悬浮提词条的显示与滚动效果。' * 4,
            'following_texts': (
                '接下来是本页第二段讲稿内容，包含更多演示要点与过渡句。' * 3,
                '本页最后一段总结要点，用于确认长讲稿可以滚轮顺畅浏览。' * 3,
            ),
            'page_entries': (
                (1, '开场引入与演示议程'),
                (2, '核心背景与问题拆解'),
                (3, '这是当前正在朗读的讲稿段落'),
                (4, '方案架构与性能对比'),
            ),
        }
        params.update(overrides)
        return CompactPlaybackState(**params)

    def test_bar_popups_and_controls_never_accept_focus(self):
        for widget in (self.bar, self.bar._page_popup, self.bar._more_popup):
            with self.subTest(widget=type(widget).__name__):
                flags = widget.windowFlags()
                self.assertTrue(bool(flags & Qt.WindowType.FramelessWindowHint))
                self.assertTrue(bool(flags & Qt.WindowType.WindowStaysOnTopHint))
                self.assertTrue(bool(flags & Qt.WindowType.WindowDoesNotAcceptFocus))
                self.assertTrue(widget.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
                self.assertEqual(widget.focusPolicy(), Qt.FocusPolicy.NoFocus)
        for button in self.bar.findChildren(QAbstractButton):
            with self.subTest(button=button.accessibleName()):
                self.assertEqual(button.focusPolicy(), Qt.FocusPolicy.NoFocus)

    def test_win32_mouse_activate_returns_ma_noactivate_for_bar_and_popups(self):
        if sys.platform != 'win32':
            self.skipTest('Windows only')
        msg = _Win32Msg()
        msg.message = _WM_MOUSEACTIVATE
        for widget in (self.bar, self.bar._page_popup, self.bar._more_popup):
            with self.subTest(widget=type(widget).__name__):
                handled, result = widget.nativeEvent(b'windows_generic_MSG', ctypes.addressof(msg))
                self.assertTrue(handled)
                self.assertEqual(result, _MA_NOACTIVATE)

    def test_naming_uses_floating_control_bar(self):
        title_btn = CompactModeTitleButton()
        self.addCleanup(title_btn.deleteLater)
        self.assertEqual(self.bar.windowTitle(), '悬浮控制条')
        self.assertEqual(title_btn.toolTip(), '切换为悬浮控制条')
        self.assertNotIn('精简模式', self.bar.windowTitle())
        self.assertNotIn('精简模式', title_btn.toolTip())

    def test_only_grip_handle_drags_window(self):
        self.bar.show_floating()
        self.qt.processEvents()
        self.bar.move(320, 220)
        self.qt.processEvents()
        start_pos = self.bar.pos()

        # 在非把手的背景区拖动不应移动悬浮条。
        pill_center = QPointF(self.bar._pill_widget.geometry().center())
        g_press = QPointF(self.bar.mapToGlobal(pill_center.toPoint()))
        QCoreApplication.sendEvent(
            self.bar,
            _mouse_event(QEvent.Type.MouseButtonPress, pill_center, g_press),
        )
        QCoreApplication.sendEvent(
            self.bar,
            _mouse_event(QEvent.Type.MouseMove, pill_center + QPointF(60, 40), g_press + QPointF(60, 40)),
        )
        QCoreApplication.sendEvent(
            self.bar,
            _mouse_event(
                QEvent.Type.MouseButtonRelease,
                pill_center + QPointF(60, 40),
                g_press + QPointF(60, 40),
                buttons=Qt.MouseButton.NoButton,
            ),
        )
        self.assertFalse(self.bar.is_dragging())
        self.assertEqual(self.bar.pos(), start_pos)

        # 仅在专属拖动手柄上拖动才移动窗口并发出位置变更信号。
        positions = []
        self.bar.position_changed.connect(positions.append)
        grip = self.bar.grip
        local = QPointF(grip.rect().center())
        g_start = QPointF(grip.mapToGlobal(local.toPoint()))
        g_end = g_start + QPointF(72, 48)
        QCoreApplication.sendEvent(grip, _mouse_event(QEvent.Type.MouseButtonPress, local, g_start))
        self.assertTrue(self.bar.is_dragging())
        QCoreApplication.sendEvent(grip, _mouse_event(QEvent.Type.MouseMove, local, g_end))
        QCoreApplication.sendEvent(
            grip,
            _mouse_event(QEvent.Type.MouseButtonRelease, local, g_end, buttons=Qt.MouseButton.NoButton),
        )
        self.assertFalse(self.bar.is_dragging())
        self.assertEqual(self.bar.pos(), start_pos + QPoint(72, 48))
        self.assertEqual(len(positions), 1)

    def test_grip_double_click_and_mini_capsule_toggle(self):
        self.bar.update_state(self._sample_state())
        self.bar.show_floating()
        self.qt.processEvents()
        full_width = self.bar.width()

        # 双击把手收起为贴边迷你胶囊，仍保留核心翻页与播放控制。
        grip = self.bar.grip
        local = QPointF(grip.rect().center())
        g_pos = QPointF(grip.mapToGlobal(local.toPoint()))
        QCoreApplication.sendEvent(grip, _mouse_event(QEvent.Type.MouseButtonDblClick, local, g_pos))
        self.qt.processEvents()
        self.assertTrue(self.bar.minimized_pill)
        self.assertTrue(self.bar.is_transitioning())
        self.bar.finish_transition()
        self.qt.processEvents()
        self.assertLess(self.bar.width(), full_width // 2)
        self.assertTrue(self.bar.expand_capsule_button.isVisible())
        self.assertTrue(self.bar.prev_button.isVisible())
        self.assertTrue(self.bar.play_button.isVisible())
        self.assertTrue(self.bar.next_button.isVisible())
        self.assertTrue(self.bar.status_indicator.isHidden())
        self.assertTrue(self.bar.replay_button.isHidden())
        self.assertTrue(self.bar.script_button.isHidden())
        self.assertTrue(self.bar.more_button.isHidden())
        self.assertTrue(self.bar.restore_button.isHidden())

        # 在迷你胶囊内可直接操作上一页 / 播放停止 / 下一页，不会误展开。
        events = []
        self.bar.prev_requested.connect(lambda: events.append('prev'))
        self.bar.play_toggled.connect(lambda: events.append('play'))
        self.bar.next_requested.connect(lambda: events.append('next'))
        self.bar.prev_button.click()
        self.bar.play_button.click()
        self.bar.next_button.click()
        self.assertEqual(events, ['prev', 'play', 'next'])
        self.assertTrue(self.bar.minimized_pill)

        # 点击迷你胶囊页码展开按钮恢复完整控制条。
        self.bar.expand_capsule_button.click()
        self.qt.processEvents()
        self.assertFalse(self.bar.minimized_pill)
        self.assertTrue(self.bar.is_transitioning())
        self.bar.finish_transition()
        self.qt.processEvents()
        self.assertEqual(self.bar.width(), full_width)
        self.assertTrue(self.bar.status_indicator.isVisible())
        self.assertTrue(self.bar.play_button.isVisible())

    def test_state_updates_replay_script_scroll_and_toast(self):
        self.bar.update_state(self._sample_state())
        self.bar.set_progress(0.45)

        self.assertTrue(self.bar.play_button.isEnabled())
        self.assertEqual(self.bar.play_button.accessibleName(), '停止')
        self.assertEqual(self.bar.prev_button.accessibleName(), '上一页')
        self.assertEqual(self.bar.next_button.accessibleName(), '下一页')
        self.assertEqual(self.bar.replay_button.accessibleName(), '重播本页')
        self.assertTrue(self.bar.prev_button.isEnabled())
        self.assertTrue(self.bar.next_button.isEnabled())
        self.assertTrue(self.bar.replay_button.isEnabled())
        self.assertFalse(self.bar.script_visible)
        self.assertFalse(self.bar.capture_excluded)

        # 左侧状态指示器在同一演示文稿内切换单段/多段、个位/双位页码或播放/暂停时不跳变。
        self.assertLess(self.bar.status_indicator.width(), 110)
        self.bar.update_state(self._sample_state(
            page=1, page_count=12, page_segment=1, page_segment_count=1, max_page_segments=9, playing=False,
        ))
        w_single_paused = self.bar.status_indicator.width()
        self.bar.update_state(self._sample_state(
            page=2, page_count=12, page_segment=4, page_segment_count=9, max_page_segments=9, playing=True,
        ))
        w_multi_playing = self.bar.status_indicator.width()
        self.bar.update_state(self._sample_state(
            page=10, page_count=12, page_segment=9, page_segment_count=9, max_page_segments=9, playing=False,
        ))
        w_two_digit = self.bar.status_indicator.width()
        self.assertEqual(w_single_paused, w_multi_playing)
        self.assertEqual(w_multi_playing, w_two_digit)

        # 中间主播放按钮始终严格居中于整条控制栏，不随左侧状态宽度变化偏移。
        pill = self.bar._pill_widget
        self.assertLessEqual(abs(self.bar.play_button.geometry().center().x() - pill.rect().center().x()), 1)
        self.assertLess(self.bar.left_separator.geometry().right(), self.bar.prev_button.geometry().left())
        self.assertLess(self.bar.next_button.geometry().right(), self.bar.right_separator.geometry().left())
        self.assertEqual(
            self.bar.play_button.geometry().left() - self.bar.prev_button.geometry().right(),
            self.bar.next_button.geometry().left() - self.bar.play_button.geometry().right(),
        )
        self.bar.update_state(self._sample_state(
            page=2, page_count=3, page_segment=1, page_segment_count=1, max_page_segments=1, playing=True,
        ))
        self.assertLess(self.bar.status_indicator.width(), w_multi_playing)
        self.assertLessEqual(abs(self.bar.play_button.geometry().center().x() - pill.rect().center().x()), 1)
        self.bar.update_state(self._sample_state())

        replayed = Mock()
        self.bar.replay_requested.connect(replayed)
        self.bar.replay_button.click()
        replayed.assert_called_once()

        base_height = self.bar.height()
        self.bar.set_script_visible(True)
        self.assertTrue(self.bar.script_visible)
        self.assertGreater(self.bar.height(), base_height)

        # 提词区域长讲稿支持滚轮浏览，并在切换段落时自动回到顶部。
        drawer = self.bar._script_drawer
        drawer._ensure_layout()
        self.assertGreater(drawer.max_scroll, 0.0)
        wheel = QWheelEvent(
            QPointF(20, 20),
            QPointF(20, 20),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QCoreApplication.sendEvent(drawer, wheel)
        self.assertGreater(drawer.scroll_offset, 0.0)

        self.bar.update_state(self._sample_state(script_text='切换到下一段讲稿。', following_texts=()))
        self.assertEqual(drawer.scroll_offset, 0.0)

        # 提词字号调节立即改变横向讲稿区高度并保持默认中号回切一致。
        medium_height = self.bar.height()
        self.bar.set_font_size('large')
        self.assertGreater(self.bar.height(), medium_height)
        self.bar.set_font_size('small')
        self.assertLess(self.bar.height(), medium_height)
        self.bar.set_font_size('medium')
        self.assertEqual(self.bar.height(), medium_height)

        expanded_height = self.bar.height()
        self.bar.show_toast('warning', '同步播放已停止', 'PPT 放映已暂停，请恢复放映后再播放。', duration_ms=0)
        self.assertGreater(self.bar.height(), expanded_height)
        self.bar.dismiss_toast()
        self.assertEqual(self.bar.height(), expanded_height)

    def test_script_drawer_fits_three_short_segments_without_clipping(self):
        self.bar.update_state(self._sample_state(
            script_text='支持朗读前插入并设置倒计时',
            following_texts=('支持PPT同步翻页功能', '支持停止朗读后重新从当前语句开始朗读'),
        ))
        self.bar.set_script_visible(True)
        drawer = self.bar._script_drawer
        drawer._ensure_layout()
        self.assertLessEqual(drawer.max_scroll, 0.5)

    def test_resize_handles_adjust_size_anchor_edges_reset_and_persist(self):
        self.bar.update_state(self._sample_state())
        self.bar.set_script_visible(True)
        self.bar.show_floating()
        self.qt.processEvents()
        self.bar.move(260, 180)
        self.qt.processEvents()

        # 所有缩放热区均不抢占焦点。
        for handle in self.bar._resize_handles.values():
            self.assertEqual(handle.focusPolicy(), Qt.FocusPolicy.NoFocus)
            self.assertTrue(handle.isVisible())

        saved_sizes = []
        self.bar.size_changed.connect(saved_sizes.append)

        # 卡片外缘 8px 缩放命中层在四边与四角均具备非零 alpha，确保 Windows 分层窗口不发生鼠标穿透。
        grabbed = self.bar.grab().toImage()
        body = self.bar._body_rect.toRect()
        for pt in (
            QPoint(body.center().x(), body.top() - 4),
            QPoint(body.center().x(), body.bottom() + 4),
            QPoint(body.left() - 4, body.center().y()),
            QPoint(body.right() + 4, body.center().y()),
            QPoint(body.left() - 3, body.top() - 3),
            QPoint(body.right() + 3, body.top() - 3),
            QPoint(body.left() - 3, body.bottom() + 3),
            QPoint(body.right() + 3, body.bottom() + 3),
        ):
            self.assertGreaterEqual(grabbed.pixelColor(pt).alpha(), 1)

        # 横向右下角拖动：同时加宽控制条并拉高提词区，左上角保持不动，且播放按钮仍居中。
        start_w = self.bar._pill_widget.width()
        start_sh = self.bar._script_drawer.height()
        start_tl = self.bar.pos() + self.bar._body_rect.topLeft().toPoint()
        rb = self.bar._resize_handles['rb']
        local = QPointF(rb.rect().center())
        g_start = QPointF(rb.mapToGlobal(local.toPoint()))
        g_end = g_start + QPointF(90, 64)
        QCoreApplication.sendEvent(rb, _mouse_event(QEvent.Type.MouseButtonPress, local, g_start))
        self.assertTrue(self.bar.is_resizing())
        QCoreApplication.sendEvent(rb, _mouse_event(QEvent.Type.MouseMove, local, g_end))
        QCoreApplication.sendEvent(
            rb,
            _mouse_event(QEvent.Type.MouseButtonRelease, local, g_end, buttons=Qt.MouseButton.NoButton),
        )
        self.assertFalse(self.bar.is_resizing())
        self.assertEqual(self.bar._pill_widget.width(), start_w + 90)
        self.assertEqual(self.bar._script_drawer.height(), start_sh + 64)
        self.assertEqual(self.bar.pos() + self.bar._body_rect.topLeft().toPoint(), start_tl)
        self.assertLessEqual(
            abs(self.bar.play_button.geometry().center().x() - self.bar._pill_widget.rect().center().x()),
            1,
        )
        self.assertEqual(len(saved_sizes), 1)
        self.assertEqual(saved_sizes[-1]['h_width'], start_w + 90)
        self.assertEqual(saved_sizes[-1]['h_script_height'], start_sh + 64)

        # 横向左边缘拖动：保持右边缘锚定不动。
        right_before = (self.bar.pos() + self.bar._body_rect.topRight().toPoint()).x()
        lh = self.bar._resize_handles['l']
        local_l = QPointF(lh.rect().center())
        g_l0 = QPointF(lh.mapToGlobal(local_l.toPoint()))
        g_l1 = g_l0 + QPointF(-40, 0)
        QCoreApplication.sendEvent(lh, _mouse_event(QEvent.Type.MouseButtonPress, local_l, g_l0))
        QCoreApplication.sendEvent(lh, _mouse_event(QEvent.Type.MouseMove, local_l, g_l1))
        QCoreApplication.sendEvent(
            lh,
            _mouse_event(QEvent.Type.MouseButtonRelease, local_l, g_l1, buttons=Qt.MouseButton.NoButton),
        )
        self.assertEqual(self.bar._pill_widget.width(), start_w + 130)
        self.assertEqual((self.bar.pos() + self.bar._body_rect.topRight().toPoint()).x(), right_before)

        # 从持久化配置重新构造时恢复自定义尺寸。
        self.ctx.app_settings.set('compact_mode_size', saved_sizes[-1])
        restored = CompactFloatingBar(self.ctx)
        self.addCleanup(restored.prepare_shutdown)
        self.addCleanup(restored.deleteLater)
        self.assertEqual(restored._pill_widget.width(), start_w + 130)
        self.assertEqual(restored._effective_h_script_height(), start_sh + 64)

        # 双击缩放热区恢复默认尺寸。
        QCoreApplication.sendEvent(rb, _mouse_event(QEvent.Type.MouseButtonDblClick, local, g_end))
        self.assertEqual(self.bar._pill_widget.width(), CompactFloatingBar._H_WIDTH)
        self.assertIsNone(self.bar._h_script_height)

        # 纵向形态下同样可拉高与加宽侧边提词区；收起为迷你胶囊后隐藏所有缩放热区。
        self.bar.set_orientation('vertical', reposition=False)
        self.qt.processEvents()
        v_start_h = self.bar._pill_widget.height()
        v_start_sw = self.bar._script_drawer.width()
        v_corner = self.bar._resize_handles['rb' if self.bar.opens_rightward() else 'lb']
        v_local = QPointF(v_corner.rect().center())
        vg0 = QPointF(v_corner.mapToGlobal(v_local.toPoint()))
        dx = 60 if self.bar.opens_rightward() else -60
        vg1 = vg0 + QPointF(dx, 70)
        QCoreApplication.sendEvent(v_corner, _mouse_event(QEvent.Type.MouseButtonPress, v_local, vg0))
        QCoreApplication.sendEvent(v_corner, _mouse_event(QEvent.Type.MouseMove, v_local, vg1))
        QCoreApplication.sendEvent(
            v_corner,
            _mouse_event(QEvent.Type.MouseButtonRelease, v_local, vg1, buttons=Qt.MouseButton.NoButton),
        )
        self.assertEqual(self.bar._pill_widget.height(), v_start_h + 70)
        self.assertEqual(self.bar._script_drawer.width(), v_start_sw + 60)
        self.assertLessEqual(
            abs(self.bar.play_button.geometry().center().y() - self.bar._pill_widget.rect().center().y()),
            1,
        )

        self.bar.set_minimized_pill(True)
        for handle in self.bar._resize_handles.values():
            self.assertTrue(handle.isHidden())

    def test_page_jump_and_more_popups(self):
        self.bar.update_state(self._sample_state())
        self.bar.show_floating()
        self.qt.processEvents()

        # 点击页码指示器打开无焦点跳页浮层，选中后发出 page_jump_requested 并自动收起。
        jumped = []
        self.bar.page_jump_requested.connect(jumped.append)
        self.bar.status_indicator.click()
        self.qt.processEvents()
        self.assertTrue(self.bar._page_popup.isVisible())
        self.assertTrue(self.bar.has_open_popup())

        list_rect = self.bar._page_popup._list_rect()
        fourth_row = QPointF(list_rect.center().x(), list_rect.top() + self.bar._page_popup._ROW_HEIGHT * 3 + 10)
        g_pos = QPointF(self.bar._page_popup.mapToGlobal(fourth_row.toPoint()))
        # 按下不提前隐藏浮层，松开后再提交选择并收起，避免 Win32 吞掉 WM_LBUTTONUP。
        QCoreApplication.sendEvent(
            self.bar._page_popup,
            _mouse_event(QEvent.Type.MouseButtonPress, fourth_row, g_pos),
        )
        self.qt.processEvents()
        self.assertTrue(self.bar._page_popup.isVisible())
        self.assertEqual(jumped, [])
        QCoreApplication.sendEvent(
            self.bar._page_popup,
            _mouse_event(QEvent.Type.MouseButtonRelease, fourth_row, g_pos, buttons=Qt.MouseButton.NoButton),
        )
        self.qt.processEvents()
        self.assertEqual(jumped, [4])
        self.assertFalse(self.bar._page_popup.isVisible())

        # 点击“更多”打开设置浮层，切换字号、屏幕策略、防录屏、布局与迷你胶囊。
        font_changes = []
        screen_changes = []
        self.bar.font_size_changed.connect(font_changes.append)
        self.bar.screen_mode_changed.connect(screen_changes.append)

        self.bar.more_button.click()
        self.qt.processEvents()
        self.assertTrue(self.bar._more_popup.isVisible())

        self.bar._more_popup.trigger_item('font_size', 'large')
        self.assertEqual(self.bar.font_size, 'large')
        self.assertEqual(font_changes, ['large'])

        self.bar._more_popup.trigger_item('action', 'privacy')
        self.assertTrue(self.bar.capture_excluded)

        self.bar._more_popup.trigger_item('screen_mode', 'main')
        self.assertEqual(self.bar.screen_mode, 'main')
        self.assertEqual(screen_changes, ['main'])
        self.assertFalse(self.bar._more_popup.isVisible())

        self.bar.more_button.click()
        self.bar._more_popup.trigger_item('orientation', 'vertical')
        self.assertEqual(self.bar.orientation, 'vertical')

        self.bar.more_button.click()
        self.bar._more_popup.trigger_item('action', 'minimize')
        self.assertTrue(self.bar.minimized_pill)

    def test_close_event_requests_restore_instead_of_closing(self):
        restored = Mock()
        self.bar.restore_requested.connect(restored)
        self.bar.show_floating()
        self.qt.processEvents()
        self.assertFalse(self.bar.close())
        restored.assert_called_once()
        self.assertTrue(self.bar.isVisible())

    def test_renders_cleanly_in_light_and_dark_themes(self):
        self.bar.update_state(self._sample_state())
        self.bar.set_script_visible(True)
        self.bar.show_toast('error', '提示标题', '提示正文内容', duration_ms=0)
        title_btn = CompactModeTitleButton()
        self.addCleanup(title_btn.deleteLater)
        for orientation in ('horizontal', 'vertical'):
            self.bar.set_orientation(orientation, reposition=False)
            for mode in ('light', 'dark'):
                with self.subTest(orientation=orientation, mode=mode):
                    theme.apply_theme(mode, theme.DEFAULT_COLOR)
                    self.qt.processEvents()
                    self.assertFalse(self.bar.grab().isNull())
                    self.assertFalse(self.bar._more_popup.grab().isNull())
                    self.bar._page_popup.set_entries(self._sample_state().page_entries, current_page=3, page_count=12)
                    self.assertFalse(self.bar._page_popup.grab().isNull())
                    self.assertFalse(title_btn.grab().isNull())
        theme.apply_theme('light', theme.DEFAULT_COLOR)

    def test_unified_card_fusion_and_horizontal_vertical_orientations(self):
        self.bar.show_floating()
        self.qt.processEvents()
        self.assertEqual(self.bar.orientation, 'horizontal')

        # 横向展开提词后，提词区与控制条无缝贴合在同一张卡片内，且控制条锚点不漂移。
        anchor_before = self.bar.control_global_top_left()
        self.bar.set_script_visible(True)
        self.qt.processEvents()
        self.assertEqual(self.bar.control_global_top_left(), anchor_before)
        self.bar.finish_transition()
        self.qt.processEvents()
        self.assertEqual(self.bar.control_global_top_left(), anchor_before)
        pill_rect = self.bar._pill_rect()
        drawer_rect = self.bar._drawer_rect()
        self.assertEqual(pill_rect.width(), drawer_rect.width())
        seam_gap = (drawer_rect.top() - pill_rect.bottom()) if self.bar.opens_downward() else (pill_rect.top() - drawer_rect.bottom())
        self.assertEqual(seam_gap, 0.0)
        self.assertEqual(self.bar._body_rect, pill_rect.united(drawer_rect))

        # 通过“更多”浮层切换到纵向形态：收起时呈窄高侧边条，展开时提词面板横向无缝贴合。
        self.bar.set_script_visible(False)
        self.bar._more_popup.trigger_item('orientation', 'vertical')
        self.qt.processEvents()
        self.assertEqual(self.bar.orientation, 'vertical')
        self.assertLess(self.bar._pill_widget.width(), self.bar._pill_widget.height())

        # 纵向收起时弹出提示条仍应保持足够阅读宽度。
        self.bar.show_toast('warning', '提示标题', '这是一段需要完整阅读的较长提示正文内容。', duration_ms=0)
        self.assertGreaterEqual(self.bar._toast.width(), 240)
        self.bar.dismiss_toast()

        v_anchor_before = self.bar.control_global_top_left()
        self.bar.set_script_visible(True)
        self.qt.processEvents()
        self.assertEqual(self.bar.control_global_top_left(), v_anchor_before)
        self.bar.finish_transition()
        self.qt.processEvents()
        self.assertEqual(self.bar.control_global_top_left(), v_anchor_before)
        v_pill = self.bar._pill_rect()
        v_drawer = self.bar._drawer_rect()
        self.assertEqual(v_pill.height(), v_drawer.height())
        h_gap = (v_drawer.left() - v_pill.right()) if self.bar.opens_rightward() else (v_pill.left() - v_drawer.right())
        self.assertEqual(h_gap, 0.0)
        self.assertEqual(self.bar._body_rect, v_pill.united(v_drawer))

    def test_mixed_dpi_monitor_matching_and_screen_policies(self):
        def fake_screen(name, geom, dpr):
            return NS(
                name=lambda: name,
                geometry=lambda: QRect(*geom),
                availableGeometry=lambda: QRect(*geom),
                devicePixelRatio=lambda: dpr,
            )

        primary = fake_screen('PS27QD2', (0, 0, 2048, 1152), 1.25)
        secondary = fake_screen('LEN L1710', (2560, 0, 1280, 1024), 1.0)
        ref_widget = NS(screen=lambda: primary)

        # 物理坐标匹配兼容 125% + 100% 混合缩放双屏。
        self.assertIs(match_screen_by_physical_rect((0, 0, 2560, 1440), [primary, secondary]), primary)
        self.assertIs(match_screen_by_physical_rect((2560, 0, 3840, 1024), [primary, secondary]), secondary)

        with patch('ui.compact_bar.QGuiApplication.screens', return_value=[primary, secondary]), \
             patch('ui.compact_bar.QGuiApplication.primaryScreen', return_value=primary), \
             patch('ui.compact_bar.screen_for_hwnd', return_value=secondary):
            # 默认 slideshow：放映在副屏时落在副屏，未放映时回退到主窗口所在屏。
            self.assertIs(resolve_target_screen('slideshow', slideshow_hwnd=999, reference_widget=ref_widget), secondary)
            self.assertIs(resolve_target_screen('slideshow', slideshow_hwnd=0, reference_widget=ref_widget), primary)
            # main：始终留在主窗口所在屏，避免投屏暴露。
            self.assertIs(resolve_target_screen('main', slideshow_hwnd=999, reference_widget=ref_widget), primary)
            # remember：优先恢复已记录的屏幕，屏幕断开时回退主窗口屏。
            self.assertIs(
                resolve_target_screen('remember', slideshow_hwnd=0, reference_widget=ref_widget,
                                      saved={'screen': 'LEN L1710', 'rx': 0.5, 'ry': 0.2}),
                secondary,
            )
            self.assertIs(
                resolve_target_screen('remember', slideshow_hwnd=0, reference_widget=ref_widget,
                                      saved={'screen': 'MISSING', 'rx': 0.5, 'ry': 0.2}),
                primary,
            )

    def test_reposition_for_slideshow_respects_screen_policy(self):
        screen_a = NS(
            name=lambda: 'SCREEN_A',
            geometry=lambda: QRect(0, 0, 1920, 1080),
            availableGeometry=lambda: QRect(0, 0, 1920, 1040),
            devicePixelRatio=lambda: 1.0,
        )
        screen_b = NS(
            name=lambda: 'SCREEN_B',
            geometry=lambda: QRect(1920, 0, 1920, 1080),
            availableGeometry=lambda: QRect(1920, 0, 1920, 1040),
            devicePixelRatio=lambda: 1.0,
        )

        self.bar.set_screen_mode('slideshow', emit=False)
        with patch('ui.compact_bar.screen_for_hwnd', return_value=screen_b), \
             patch.object(self.bar, '_screen_for_point', return_value=screen_a), \
             patch.object(self.bar, '_move_to_screen') as move_to:
            self.bar.reposition_for_slideshow(4321)
        move_to.assert_called_once_with(screen_b)

        self.bar.set_screen_mode('main', emit=False)
        with patch('ui.compact_bar.screen_for_hwnd', return_value=screen_b), \
             patch.object(self.bar, '_screen_for_point', return_value=screen_a), \
             patch.object(self.bar, '_move_to_screen') as move_to:
            self.bar.reposition_for_slideshow(4321)
        move_to.assert_not_called()

    def test_popup_release_lifecycle_resize_alignment_and_cursor_resolution(self):
        self.bar.update_state(self._sample_state())
        self.bar.set_script_visible(True)
        self.bar.show_floating()
        self.qt.processEvents()
        self.bar.move(260, 180)
        self.qt.processEvents()

        # 打开页码浮层后，浮层卡片与主卡片间距至少 10px，不侵占 8px 外缘缩放热区。
        self.bar.status_indicator.click()
        self.qt.processEvents()
        self.assertTrue(self.bar._page_popup.isVisible())
        popup_card = self.bar._page_popup._card_global_rect()
        bar_body = QRect(
            self.bar.pos() + self.bar._body_rect.topLeft().toPoint(),
            self.bar._body_rect.size().toSize(),
        )
        v_gap = (popup_card.top() - bar_body.bottom()) if self.bar.opens_downward() else (bar_body.top() - popup_card.bottom())
        self.assertGreaterEqual(v_gap, 10)

        # 点击浮层阴影留白处：按下不提前隐藏，松开后再关闭，保证光标和按键状态干净。
        pad_pt = QPointF(2.0, 2.0)
        pad_global = QPointF(self.bar._page_popup.mapToGlobal(pad_pt.toPoint()))
        QCoreApplication.sendEvent(
            self.bar._page_popup,
            _mouse_event(QEvent.Type.MouseButtonPress, pad_pt, pad_global),
        )
        self.assertTrue(self.bar._page_popup.isVisible())
        QCoreApplication.sendEvent(
            self.bar._page_popup,
            _mouse_event(QEvent.Type.MouseButtonRelease, pad_pt, pad_global, buttons=Qt.MouseButton.NoButton),
        )
        self.qt.processEvents()
        self.assertFalse(self.bar._page_popup.isVisible())

        # 跳页后缩放热区始终严格贴合当前 _body_rect，不会错位。
        self.bar.update_state(self._sample_state(page=10, page_count=12))
        self.qt.processEvents()
        body = self.bar._body_rect.toRect()
        self.assertEqual(self.bar._resize_handles['l'].geometry().left(), body.left() - self.bar._RESIZE_OUTER)
        self.assertEqual(self.bar._resize_handles['r'].geometry().right(), body.right() + self.bar._RESIZE_OUTER)
        self.assertEqual(self.bar._resize_handles['t'].geometry().top(), body.top() - self.bar._RESIZE_OUTER)
        self.assertEqual(self.bar._resize_handles['b'].geometry().bottom(), body.bottom() + self.bar._RESIZE_OUTER)

        # 按实时坐标解析光标：缩放热区、把手、按钮、禁用按钮与空白区互不污染。
        expected_handles = {
            'l': Qt.CursorShape.SizeHorCursor,
            'r': Qt.CursorShape.SizeHorCursor,
            't': Qt.CursorShape.SizeVerCursor,
            'b': Qt.CursorShape.SizeVerCursor,
            'lt': Qt.CursorShape.SizeFDiagCursor,
            'rb': Qt.CursorShape.SizeFDiagCursor,
            'rt': Qt.CursorShape.SizeBDiagCursor,
            'lb': Qt.CursorShape.SizeBDiagCursor,
        }
        for edges, expected_cursor in expected_handles.items():
            handle = self.bar._resize_handles[edges]
            self.assertEqual(self.bar._desired_cursor_at(handle.geometry().center()), expected_cursor)
        grip_pos = self.bar.grip.mapTo(self.bar, self.bar.grip.rect().center())
        self.assertEqual(self.bar._desired_cursor_at(grip_pos), Qt.CursorShape.OpenHandCursor)
        play_pos = self.bar.play_button.mapTo(self.bar, self.bar.play_button.rect().center())
        self.assertEqual(self.bar._desired_cursor_at(play_pos), Qt.CursorShape.PointingHandCursor)
        status_pos = self.bar.status_indicator.mapTo(self.bar, self.bar.status_indicator.rect().center())
        self.assertEqual(self.bar._desired_cursor_at(status_pos), Qt.CursorShape.PointingHandCursor)
        drawer_pos = self.bar._script_drawer.mapTo(self.bar, self.bar._script_drawer.rect().center())
        self.assertEqual(self.bar._desired_cursor_at(drawer_pos), Qt.CursorShape.ArrowCursor)

        # 禁用按钮返回箭头光标而非点击手形。
        self.bar.update_state(self._sample_state(can_prev=False))
        prev_pos = self.bar.prev_button.mapTo(self.bar, self.bar.prev_button.rect().center())
        self.assertEqual(self.bar._desired_cursor_at(prev_pos), Qt.CursorShape.ArrowCursor)

        # Win32 WM_SETCURSOR 直接同步光标，WM_CAPTURECHANGED 取消进行中的缩放。
        if sys.platform == 'win32':
            rb = self.bar._resize_handles['rb']
            rb_center = rb.mapToGlobal(rb.rect().center())
            msg_cursor = _Win32Msg()
            msg_cursor.message = _WM_SETCURSOR
            msg_cursor.lParam = _HTCLIENT
            with patch('ui.compact_bar.QCursor.pos', return_value=rb_center), \
                 patch('ui.compact_bar._set_win32_cursor', return_value=True) as set_cursor:
                handled, result = self.bar.nativeEvent(b'windows_generic_MSG', ctypes.addressof(msg_cursor))
            self.assertTrue(handled)
            self.assertEqual(result, 1)
            set_cursor.assert_called_once_with(Qt.CursorShape.SizeFDiagCursor)

            local = QPointF(rb.rect().center())
            g_start = QPointF(rb.mapToGlobal(local.toPoint()))
            QCoreApplication.sendEvent(rb, _mouse_event(QEvent.Type.MouseButtonPress, local, g_start))
            self.assertTrue(self.bar.is_resizing())
            msg_cap = _Win32Msg()
            msg_cap.message = _WM_CAPTURECHANGED
            with patch('PySide6.QtWidgets.QWidget.nativeEvent', return_value=(False, 0)):
                self.bar.nativeEvent(b'windows_generic_MSG', ctypes.addressof(msg_cap))
            self.assertFalse(self.bar.is_resizing())

    def test_unified_appearance_for_unvoiced_following_and_xlarge_font(self):
        state = self._sample_state(
            audio_ready=True,
            playing=False,
            following_show=True,
            page=2,
            page_count=5,
            page_segment=1,
            page_segment_count=2,
            script_text='第二页第一段核心内容，用于自练演讲提词。',
            following_texts=('第二页点击动画后出现的新要点。',),
        )
        self.bar.update_state(state)
        self.bar.set_script_visible(True)
        self.bar.show_floating()
        self.qt.processEvents()

        # 统一悬浮条外观：不区分两种外观模式，保留播放/重播/讲稿按钮位置，并显示跟随放映状态。
        self.assertFalse(hasattr(self.bar, 'work_mode'))
        self.assertFalse(hasattr(self.bar, 'mode_button'))
        self.assertTrue(self.bar._effective_show_script())
        self.assertTrue(self.bar._script_drawer.isVisible())
        self.assertFalse(self.bar.play_button.isHidden())
        self.assertFalse(self.bar.replay_button.isHidden())
        self.assertFalse(self.bar.script_button.isHidden())
        self.assertIn('跟随放映', self.bar.status_indicator.toolTip())
        self.assertIn('跟随放映', self.bar._script_header_text(state))

        # 特大字号可正常切换并高于大字号。
        self.bar.set_font_size('large')
        large_h = self.bar.height()
        self.bar.set_font_size('xlarge')
        self.assertEqual(self.bar.font_size, 'xlarge')
        self.assertGreater(self.bar.height(), large_h)

        # 横向、纵向及迷你胶囊态在亮暗主题下均可稳定绘制。
        for orientation in ('horizontal', 'vertical'):
            self.bar.set_orientation(orientation, reposition=False)
            for mode in ('light', 'dark'):
                theme.apply_theme(mode, theme.DEFAULT_COLOR)
                self.qt.processEvents()
                self.assertFalse(self.bar.grab().isNull())
        self.bar.set_minimized_pill(True)
        self.qt.processEvents()
        self.assertFalse(self.bar.grab().isNull())
        self.bar.set_minimized_pill(False)
        theme.apply_theme('light', theme.DEFAULT_COLOR)

        # 未生成配音时：保持统一布局，播放与重播按钮原地禁用并给出“尚未生成配音”提示。
        notes_only = self._sample_state(
            audio_ready=False,
            playing=False,
            can_play=False,
            can_replay=False,
            following_show=False,
            page=4,
            page_segment=0,
            page_segment_count=0,
            script_text='',
            following_texts=(),
            empty_text='第 4 页无讲稿',
        )
        self.bar.update_state(notes_only)
        self.qt.processEvents()
        self.assertFalse(self.bar.play_button.isHidden())
        self.assertFalse(self.bar.play_button.isEnabled())
        self.assertEqual(self.bar.play_button.toolTip(), '尚未生成配音')
        self.assertFalse(self.bar.replay_button.isHidden())
        self.assertFalse(self.bar.replay_button.isEnabled())
        self.assertEqual(self.bar.replay_button.toolTip(), '尚未生成配音')
        self.assertEqual(self.bar._script_header_text(notes_only), '第 4/12 页')
        self.assertFalse(self.bar.grab().isNull())

    def test_tooltips_on_enabled_and_disabled_buttons_never_promote_child_to_native_window(self):
        manager = install_fluent_tooltips(self.qt)
        self.addCleanup(self._cleanup_global_tooltips, manager)

        unvoiced = self._sample_state(
            audio_ready=False,
            playing=False,
            can_play=False,
            can_replay=False,
        )
        self.bar.update_state(unvoiced)
        self.bar.set_script_visible(True)
        self.bar.show_floating()
        self.qt.processEvents()

        # 确认初始没有任何子控件被提升为原生子 HWND，缩放热区也不再带 WA_TranslucentBackground。
        for handle in self.bar._resize_handles.values():
            self.assertFalse(handle.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
        for child in self.bar.findChildren(QWidget):
            self.assertFalse(child.testAttribute(Qt.WidgetAttribute.WA_NativeWindow), repr(child))
            self.assertEqual(child.internalWinId(), 0, repr(child))

        # 1. 触发启用按钮（讲稿切换）的局部悬浮提示：应以 parent=None 创建顶层无焦点 ToolTip。
        script_filter = next(f for f in self.bar._tooltip_filters if f.parent() is self.bar.script_button)
        center = QPointF(self.bar.script_button.rect().center())
        enter = QEnterEvent(center, center, QPointF(self.bar.script_button.mapToGlobal(center.toPoint())))
        self.qt.sendEvent(self.bar.script_button, enter)
        script_filter.showToolTip()
        self.qt.processEvents()
        self.assertIsNotNone(script_filter._tooltip)
        self.assertIsNone(script_filter._tooltip.parentWidget())
        self.assertTrue(script_filter._tooltip.isVisible())
        self.assertTrue(bool(script_filter._tooltip.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus))

        # 2. 触发禁用按钮（未配音时的播放、重播按钮）的 QEvent.ToolTip：由局部顶层提示接管，全局提示不创建父窗子控件。
        for disabled_btn in (self.bar.play_button, self.bar.replay_button):
            pt = disabled_btn.rect().center()
            help_ev = QHelpEvent(QEvent.Type.ToolTip, pt, disabled_btn.mapToGlobal(pt))
            self.qt.sendEvent(disabled_btn, help_ev)
            self.qt.processEvents()
            flt = next(f for f in self.bar._tooltip_filters if f.parent() is disabled_btn)
            self.assertIsNotNone(flt._tooltip)
            self.assertIsNone(flt._tooltip.parentWidget())
            self.assertTrue(flt._tooltip.isVisible())
            self.assertEqual(flt._tooltip.text(), '尚未生成配音')
            self.assertTrue(manager._tooltip is None or manager._tooltip.parentWidget() is not self.bar)
            self.assertTrue(manager._anchor is None or manager._anchor.parentWidget() is not self.bar)

        # 3. 任何子控件（含控制条、提词抽屉、提示条及 8 个缩放热区）都绝不提升为原生子窗口。
        for child in self.bar.findChildren(QWidget):
            self.assertFalse(child.testAttribute(Qt.WidgetAttribute.WA_NativeWindow), repr(child))
            self.assertEqual(child.internalWinId(), 0, repr(child))

        # 4. 打开浮层或离开悬浮条时自动收起顶层提示。
        self.bar.open_more_popup()
        self.qt.processEvents()
        for flt in self.bar._tooltip_filters:
            if flt._tooltip is not None:
                self.assertFalse(flt._tooltip.isVisible())
        self.bar.close_popups()

    def test_idle_opacity_stays_crisp_when_script_visible_or_preparing(self):
        self.bar.show_floating()
        self.qt.processEvents()

        # 播放中且未展开讲稿、鼠标不在悬浮条上时允许温和降透，减少遮挡。
        self.bar.update_state(self._sample_state(playing=True, preparing=False))
        self.bar.set_script_visible(False)
        self.bar._hovered = False
        self.bar._update_idle_opacity(animate=False)
        self.assertAlmostEqual(self.bar.windowOpacity(), self.bar._IDLE_OPACITY, places=2)

        # 展开讲稿字幕后，即便鼠标移出悬浮条也不触发透明化，确保讲稿清晰可读。
        self.bar.set_script_visible(True)
        self.qt.sendEvent(self.bar, QEvent(QEvent.Type.Leave))
        self.bar._update_idle_opacity(animate=False)
        self.assertAlmostEqual(self.bar.windowOpacity(), self.bar._ACTIVE_OPACITY, places=2)

        # 准备放映中同样保持清晰不透明，并展示“准备放映中”与可取消提示。
        prep_state = self._sample_state(playing=True, preparing=True)
        self.bar.set_script_visible(False)
        self.bar.update_state(prep_state)
        self.bar._update_idle_opacity(animate=False)
        self.assertAlmostEqual(self.bar.windowOpacity(), self.bar._ACTIVE_OPACITY, places=2)
        self.assertIn('准备放映中', self.bar._script_header_text(prep_state))
        self.assertIn('取消', self.bar.play_button.toolTip())

        # 收起为迷你胶囊（无讲稿区）且正式播放时，过渡期间保持清晰，落位后恢复静置降透。
        self.bar.update_state(self._sample_state(playing=True, preparing=False))
        self.bar.set_script_visible(True)
        self.bar.set_minimized_pill(True)
        self.bar._hovered = False
        self.bar._update_idle_opacity(animate=False)
        self.assertAlmostEqual(self.bar.windowOpacity(), self.bar._ACTIVE_OPACITY, places=2)
        self.bar.finish_transition()
        self.bar._update_idle_opacity(animate=False)
        self.assertAlmostEqual(self.bar.windowOpacity(), self.bar._IDLE_OPACITY, places=2)

    def test_motion_ergonomics_ctrl_wheel_zoom_double_click_top_toast_pause_and_pulse_lifecycle(self):
        self.bar.update_state(self._sample_state(playing=False, preparing=False, following_show=False))
        self.bar.show_floating()
        self.qt.processEvents()

        # 1. 准备态定时器零常驻开销：闲置、常规播放与跟随放映均不空转，仅准备放映中运行，隐藏后立刻停表。
        self.assertFalse(self.bar._pulse_timer.isActive())
        self.bar.update_state(self._sample_state(playing=True, preparing=False, following_show=False))
        self.assertFalse(self.bar._pulse_timer.isActive())
        self.bar.update_state(self._sample_state(playing=False, preparing=False, following_show=True))
        self.assertFalse(self.bar._pulse_timer.isActive())
        self.bar.update_state(self._sample_state(playing=False, preparing=True, following_show=False))
        self.assertTrue(self.bar._pulse_timer.isActive())
        self.bar.hide()
        self.qt.processEvents()
        self.assertFalse(self.bar._pulse_timer.isActive())
        self.bar.show_floating()
        self.qt.processEvents()
        self.assertTrue(self.bar._pulse_timer.isActive())
        self.bar.update_state(self._sample_state(playing=False, preparing=False, following_show=False))
        self.assertFalse(self.bar._pulse_timer.isActive())

        # 2. 讲稿区支持 Ctrl+滚轮 快捷缩放字号，以及双击回到顶部；进度条局部脏区不波及讲稿区。
        self.bar.set_script_visible(True)
        self.bar.finish_transition()
        self.assertFalse(self.bar._progress_dirty_rect().intersects(self.bar._script_drawer.geometry()))
        self.bar.set_font_size('medium', emit=False)
        font_changes = []
        self.bar.font_size_changed.connect(font_changes.append)
        drawer = self.bar._script_drawer
        center = QPointF(drawer.rect().center())
        global_center = QPointF(drawer.mapToGlobal(center.toPoint()))

        ctrl_up = QWheelEvent(
            center,
            global_center,
            QPoint(),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QCoreApplication.sendEvent(drawer, ctrl_up)
        self.assertEqual(self.bar.font_size, 'large')
        self.assertEqual(font_changes, ['large'])

        ctrl_down = QWheelEvent(
            center,
            global_center,
            QPoint(),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QCoreApplication.sendEvent(drawer, ctrl_down)
        self.assertEqual(self.bar.font_size, 'medium')

        self.bar.update_state(
            self._sample_state(
                script_text='第一段非常长的演示讲稿内容，用于验证滚动与双击回到顶部。' * 4,
                following_texts=('第二段补充内容。' * 6, '第三段总结内容。' * 6),
            )
        )
        self.qt.processEvents()
        wheel_down = QWheelEvent(
            center,
            global_center,
            QPoint(),
            QPoint(0, -240),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QCoreApplication.sendEvent(drawer, wheel_down)
        self.assertGreater(drawer.scroll_offset, 0.0)
        QCoreApplication.sendEvent(drawer, _mouse_event(QEvent.Type.MouseButtonDblClick, center, global_center))
        self.assertEqual(drawer.scroll_offset, 0.0)

        # 3. 提示条悬停暂停自动消失倒计时，移开后恢复计时。
        self.bar.show_toast('warning', '自动提示', '悬停时应暂停消失以便阅读。', duration_ms=2500)
        self.qt.processEvents()
        self.assertTrue(self.bar._toast_timer.isActive())
        t_pos = QPointF(self.bar._toast.rect().center())
        t_global = QPointF(self.bar._toast.mapToGlobal(t_pos.toPoint()))
        QCoreApplication.sendEvent(self.bar._toast, QEnterEvent(t_pos, t_pos, t_global))
        self.assertFalse(self.bar._toast_timer.isActive())
        QCoreApplication.sendEvent(self.bar._toast, QEvent(QEvent.Type.Leave))
        self.assertTrue(self.bar._toast_timer.isActive())
        self.bar.dismiss_toast()

        # 4. 悬停缩放边角热区即时点亮对应边缘提示，控件交互不提升子控件为原生窗口。
        rb = self.bar._resize_handles['rb']
        rb_pos = QPointF(rb.rect().center())
        rb_global = QPointF(rb.mapToGlobal(rb_pos.toPoint()))
        QCoreApplication.sendEvent(rb, QEnterEvent(rb_pos, rb_pos, rb_global))
        self.assertEqual(self.bar._hovered_resize_edges, 'rb')
        self.assertFalse(self.bar.grab().isNull())
        QCoreApplication.sendEvent(rb, QEvent(QEvent.Type.Leave))
        self.assertEqual(self.bar._hovered_resize_edges, '')

        self.bar.replay_button.click()
        self.qt.processEvents()
        for child in self.bar.findChildren(QWidget):
            self.assertFalse(child.testAttribute(Qt.WidgetAttribute.WA_NativeWindow), repr(child))
            self.assertEqual(child.internalWinId(), 0, repr(child))

    def test_smooth_script_drawer_transition_all_directions_and_mid_flight_reversal(self):
        self.bar.update_state(self._sample_state(playing=True, preparing=False))
        self.bar.set_progress(0.45)
        self.bar.show_floating()
        self.qt.processEvents()

        screen = self.bar._screen_for_point(self.bar.pos())
        geom = screen.availableGeometry()
        cases = (
            ('horizontal', QPoint(geom.left() + 260, geom.top() + 30), True),
            ('horizontal', QPoint(geom.left() + 260, geom.bottom() - 90), False),
            ('vertical', QPoint(geom.left() + 24, geom.top() + 180), True),
            ('vertical', QPoint(geom.right() - 100, geom.top() + 180), False),
        )

        for orientation, pos, expected_dir in cases:
            self.bar.set_script_visible(False, animate=False)
            self.bar.set_orientation(orientation, reposition=False)
            self.bar.move(pos)
            self.bar._relayout_cards(anchor_pill=True)
            self.qt.processEvents()

            collapsed_size = self.bar.size()
            anchor = self.bar.control_global_top_left()

            # 展开讲稿：固定画布零中间缩放，控制条锚点像素锁定，渲染正常。
            self.bar.set_script_visible(True)
            self.assertTrue(self.bar.is_transitioning())
            self.assertTrue(self.bar._transition_timer.isActive())
            tr = self.bar._transition
            self.assertEqual(tr.kind, 'script')
            self.assertEqual(tr.opens_downward if orientation == 'horizontal' else tr.opens_rightward, expected_dir)
            self.assertTrue(all(h.isHidden() for h in self.bar._resize_handles.values()))

            canvas_geom = self.bar.geometry()
            mid_resizes = 0
            orig_resize = self.bar.resizeEvent

            def _count_resize(ev, _orig=orig_resize):
                nonlocal mid_resizes
                if self.bar.is_transitioning():
                    mid_resizes += 1
                return _orig(ev)

            self.bar.resizeEvent = _count_resize
            try:
                prev_extent = 0.0
                for frac in (0.2, 0.5, 0.85):
                    tr.start_time = time.monotonic() - tr.duration * frac
                    self.bar._on_transition_tick()
                    self.assertTrue(self.bar.is_transitioning())
                    self.assertEqual(self.bar.geometry(), canvas_geom)
                    self.assertEqual(self.bar.control_global_top_left(), anchor)
                    cur_body = tr.current_body()
                    extent = cur_body.height() if orientation == 'horizontal' else cur_body.width()
                    self.assertGreater(extent, prev_extent)
                    prev_extent = extent
                    self.assertFalse(self.bar.grab().isNull())

                self.assertEqual(mid_resizes, 0)
            finally:
                self.bar.resizeEvent = orig_resize

            # 中途反转收起：从当前中间形态无缝回弹，无位置漂移且收起后回到原尺寸。
            mid_body_global = tr.current_body().translated(tr.canvas_origin)
            self.bar.set_script_visible(False)
            self.assertTrue(self.bar.is_transitioning())
            tr_rev = self.bar._transition
            rev_start_global = tr_rev.start_body.translated(tr_rev.canvas_origin)
            self.assertAlmostEqual(rev_start_global.width(), mid_body_global.width(), delta=1.0)
            self.assertAlmostEqual(rev_start_global.height(), mid_body_global.height(), delta=1.0)
            tr_rev.start_time = time.monotonic() - tr_rev.duration * 0.5
            self.bar._on_transition_tick()
            self.assertFalse(self.bar.grab().isNull())
            self.bar.finish_transition()
            self.qt.processEvents()

            self.assertFalse(self.bar.is_transitioning())
            self.assertFalse(self.bar._transition_timer.isActive())
            self.assertEqual(self.bar.size(), collapsed_size)
            self.assertEqual(self.bar.control_global_top_left(), anchor)

        # 隐藏窗口时自动收尾并停表，全程不产生子原生窗口句柄。
        self.bar.set_script_visible(True)
        self.assertTrue(self.bar.is_transitioning())
        self.bar.hide()
        self.qt.processEvents()
        self.assertFalse(self.bar.is_transitioning())
        self.assertFalse(self.bar._transition_timer.isActive())
        for child in self.bar.findChildren(QWidget):
            self.assertFalse(child.testAttribute(Qt.WidgetAttribute.WA_NativeWindow), repr(child))
            self.assertEqual(child.internalWinId(), 0, repr(child))

    def test_smooth_mini_capsule_transition_horizontal_vertical_with_script_and_reversal(self):
        self.bar.update_state(self._sample_state(playing=True, preparing=False))
        self.bar.set_progress(0.55)
        self.bar.show_floating()
        self.qt.processEvents()

        for orientation, with_script in (('horizontal', False), ('horizontal', True), ('vertical', True)):
            self.bar.set_minimized_pill(False, animate=False)
            self.bar.set_orientation(orientation, reposition=True)
            self.bar.set_script_visible(with_script, animate=False)
            self.qt.processEvents()

            orig_ctrl_rect = QRect(self.bar.control_global_top_left(), self.bar._pill_widget.size())
            orig_size = self.bar.size()

            # 完整条 -> 迷你胶囊：固定画布变形，中途无窗口尺寸抖动，更新状态刷新快照不报错。
            self.bar.set_minimized_pill(True)
            self.assertTrue(self.bar.is_transitioning())
            tr = self.bar._transition
            self.assertEqual(tr.kind, 'mini')
            self.assertIsNotNone(tr.start_content)
            self.assertIsNotNone(tr.end_content)
            self.assertFalse(tr.start_content.isNull())
            self.assertFalse(tr.end_content.isNull())
            canvas_geom = self.bar.geometry()

            tr.start_time = time.monotonic() - tr.duration * 0.45
            self.bar._on_transition_tick()
            self.assertEqual(self.bar.geometry(), canvas_geom)
            self.bar.update_state(self._sample_state(page=4, playing=True, preparing=False))
            self.assertFalse(self.bar.grab().isNull())

            # 连续中途反转（迷你 -> 完整 -> 迷你 -> 完整）：最终仍精准落回原始完整条位置与尺寸。
            self.bar.set_minimized_pill(False)
            self.assertTrue(self.bar.is_transitioning())
            self.bar._transition.start_time = time.monotonic() - self.bar._transition.duration * 0.4
            self.bar._on_transition_tick()
            self.assertFalse(self.bar.grab().isNull())

            self.bar.set_minimized_pill(True)
            self.assertTrue(self.bar.is_transitioning())
            self.bar._transition.start_time = time.monotonic() - self.bar._transition.duration * 0.4
            self.bar._on_transition_tick()

            self.bar.set_minimized_pill(False)
            self.bar.finish_transition()
            self.qt.processEvents()

            self.assertFalse(self.bar.is_transitioning())
            self.assertFalse(self.bar.minimized_pill)
            self.assertEqual(self.bar.size(), orig_size)
            self.assertEqual(QRect(self.bar.control_global_top_left(), self.bar._pill_widget.size()), orig_ctrl_rect)
            self.assertEqual(not self.bar._script_drawer.isHidden(), with_script)

        # 迷你过渡中途点击卡片主体立即落位，避免用户需要二次等待。
        self.bar.set_minimized_pill(True)
        self.assertTrue(self.bar.is_transitioning())
        center = self.bar._transition.current_body().center()
        g_center = QPointF(self.bar.mapToGlobal(center.toPoint()))
        QCoreApplication.sendEvent(self.bar, _mouse_event(QEvent.Type.MouseButtonPress, center, g_center))
        self.qt.processEvents()
        self.assertFalse(self.bar.is_transitioning())
        self.assertTrue(self.bar.minimized_pill)
        self.assertTrue(self.bar.expand_capsule_button.isVisible())
        self.assertFalse(self.bar._transition_timer.isActive())

        for child in self.bar.findChildren(QWidget):
            self.assertFalse(child.testAttribute(Qt.WidgetAttribute.WA_NativeWindow), repr(child))
            self.assertEqual(child.internalWinId(), 0, repr(child))

    def test_win32_user32_isolation_between_compact_bar_and_window_target(self):
        if sys.platform != 'win32':
            self.skipTest('Windows-only Win32 DLL isolation test')
        from app.presentation import window_target
        from ui import compact_bar

        bar_user32 = compact_bar._win32_user32()
        self.assertIsNotNone(bar_user32)
        self.assertIsNot(bar_user32, ctypes.windll.user32)
        self.assertIsNot(window_target._user32, ctypes.windll.user32)
        self.assertIsNot(bar_user32, window_target._user32)

    def test_set_minimized_pill_non_animated_mid_transition_restores_geometry(self):
        self.bar.update_state(self._sample_state(playing=True, preparing=False))
        self.bar.show_floating()
        self.qt.processEvents()
        orig_ctrl_rect = QRect(self.bar.control_global_top_left(), self.bar._pill_widget.size())
        orig_size = self.bar.size()

        self.bar.set_minimized_pill(True)
        self.assertTrue(self.bar.is_transitioning())
        self.bar.set_minimized_pill(False, animate=False)
        self.qt.processEvents()

        self.assertFalse(self.bar.is_transitioning())
        self.assertFalse(self.bar.minimized_pill)
        self.assertEqual(self.bar.size(), orig_size)
        self.assertEqual(QRect(self.bar.control_global_top_left(), self.bar._pill_widget.size()), orig_ctrl_rect)

    def test_popup_close_and_prepare_shutdown_emit_no_runtime_warnings(self):
        bar = CompactFloatingBar(_make_context())
        bar.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        bar.update_state(self._sample_state())
        bar.show_floating()
        bar.open_page_jump_popup()
        self.qt.processEvents()
        popup = bar._page_popup

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always', RuntimeWarning)
            bar.prepare_shutdown()
            popup.close()
            bar.close()
            bar.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.qt.processEvents()

        runtime_warnings = [w for w in caught if issubclass(w.category, RuntimeWarning)]
        self.assertEqual(runtime_warnings, [], [str(w.message) for w in runtime_warnings])

    def test_page_jump_popup_release_mismatch_does_not_emit(self):
        self.bar.update_state(self._sample_state())
        self.bar.show_floating()
        self.bar.open_page_jump_popup()
        self.qt.processEvents()
        popup = self.bar._page_popup
        popup.set_entries(((1, '第一页'), (2, '第二页'), (3, '第三页')), current_page=1, page_count=3)
        rect = popup._list_rect()
        row0 = QPointF(rect.center().x(), rect.top() + popup._ROW_HEIGHT * 0.5)
        row1 = QPointF(rect.center().x(), rect.top() + popup._ROW_HEIGHT * 1.5)
        selected: list[int] = []
        popup.page_selected.connect(selected.append)

        # 按在第 1 行，拖到第 2 行松开不应误触发跳转。
        popup.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, row0, row0))
        popup.mouseReleaseEvent(_mouse_event(QEvent.Type.MouseButtonRelease, row1, row1))
        self.assertEqual(selected, [])

        # 在第 2 行按下并松开正常跳转。
        popup.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, row1, row1))
        popup.mouseReleaseEvent(_mouse_event(QEvent.Type.MouseButtonRelease, row1, row1))
        self.assertEqual(selected, [2])

    def test_page_jump_popup_preserves_interaction_and_scroll_during_live_state_updates(self):
        entries = tuple((i, f'第 {i} 页主题') for i in range(1, 13))
        self.bar.update_state(self._sample_state(page=1, page_count=12, page_entries=entries))
        self.bar.show_floating()
        self.bar.open_page_jump_popup()
        self.qt.processEvents()
        popup = self.bar._page_popup
        popup._scroll_offset = popup._ROW_HEIGHT * 3.0
        popup.update()

        rect = popup._list_rect()
        row_pt = QPointF(rect.center().x(), rect.top() + popup._ROW_HEIGHT * 1.5)
        g_pt = QPointF(popup.mapToGlobal(row_pt.toPoint()))
        jumped: list[int] = []
        self.bar.page_jump_requested.connect(jumped.append)

        # 按住列表行期间收到倒计时和切页刷新时，不重置按下索引与滚动位置。
        popup.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, row_pt, g_pt))
        pressed_before = popup._pressed_index
        scroll_before = popup._scroll_offset
        self.bar.update_state(
            self._sample_state(page=1, page_count=12, page_entries=entries, countdown_remaining=1.5, countdown_total=5.0)
        )
        self.bar.update_state(
            self._sample_state(page=2, page_count=12, page_entries=entries, countdown_remaining=1.2, countdown_total=5.0)
        )
        self.assertEqual(popup._pressed_index, pressed_before)
        self.assertAlmostEqual(popup._scroll_offset, scroll_before, places=2)
        popup.mouseReleaseEvent(
            _mouse_event(QEvent.Type.MouseButtonRelease, row_pt, g_pt, buttons=Qt.MouseButton.NoButton)
        )
        self.assertEqual(jumped, [5])

        # 若目录条目列表本身发生变化，安全清空旧的按下索引，避免误跳到错位页码。
        self.bar.open_page_jump_popup()
        self.qt.processEvents()
        popup.mousePressEvent(_mouse_event(QEvent.Type.MouseButtonPress, row_pt, g_pt))
        self.assertGreaterEqual(popup._pressed_index, 0)
        self.bar.update_state(
            self._sample_state(page=1, page_count=2, page_entries=((1, '新第一页'), (2, '新第二页')))
        )
        self.assertEqual(popup._pressed_index, -1)

    def test_win32_mouse_release_capture_order_preserves_popup_clicks_drag_and_resize(self):
        if sys.platform != 'win32' or self.qt.platformName() != 'windows':
            self.skipTest('Windows QPA only')
        from ctypes import wintypes

        user32 = ctypes.WinDLL('user32', use_last_error=True)
        user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.SendMessageW.restype = ctypes.c_ssize_t
        user32.ReleaseCapture.argtypes = []
        user32.ReleaseCapture.restype = wintypes.BOOL

        wm_mousemove = 0x0200
        mk_lbutton = 0x0001
        mk_control = 0x0008

        def lparam(widget: QWidget, pt: QPointF) -> int:
            dpr = float(widget.devicePixelRatioF() or 1.0)
            return (round(pt.y() * dpr) << 16) | (round(pt.x() * dpr) & 0xFFFF)

        self.bar.update_state(self._sample_state(page=1))
        self.bar.show_floating()
        self.qt.processEvents()
        self.bar.move(260, 180)
        self.qt.processEvents()

        # 1) 快速跳页浮层：真实 Win32 WM_LBUTTONDOWN -> WM_LBUTTONUP（含 Ctrl 修饰键）正常跳转，
        #    跨行松开或外部 ReleaseCapture 抢占时取消，阴影留白按下时不提前隐藏、松开后再关闭。
        jumped: list[int] = []
        self.bar.page_jump_requested.connect(jumped.append)
        self.bar.open_page_jump_popup()
        self.qt.processEvents()
        popup = self.bar._page_popup
        popup_hwnd = int(popup.winId())
        rect = popup._list_rect()
        row1 = QPointF(rect.center().x(), rect.top() + popup._ROW_HEIGHT * 0.5)
        row3 = QPointF(rect.center().x(), rect.top() + popup._ROW_HEIGHT * 2.5)
        row4 = QPointF(rect.center().x(), rect.top() + popup._ROW_HEIGHT * 3.5)

        user32.SendMessageW(popup_hwnd, _WM_LBUTTONDOWN, mk_lbutton, lparam(popup, row4))
        self.qt.processEvents()
        user32.SendMessageW(popup_hwnd, _WM_LBUTTONUP, 0, lparam(popup, row4))
        self.qt.processEvents()
        self.assertEqual(jumped, [4])
        self.assertFalse(popup.isVisible())

        jumped.clear()
        self.bar.open_page_jump_popup()
        self.qt.processEvents()
        user32.SendMessageW(popup_hwnd, _WM_LBUTTONDOWN, mk_lbutton | mk_control, lparam(popup, row3))
        self.qt.processEvents()
        user32.SendMessageW(popup_hwnd, _WM_LBUTTONUP, mk_control, lparam(popup, row3))
        self.qt.processEvents()
        self.assertEqual(jumped, [3])

        jumped.clear()
        self.bar.open_page_jump_popup()
        self.qt.processEvents()
        user32.SendMessageW(popup_hwnd, _WM_LBUTTONDOWN, mk_lbutton, lparam(popup, row1))
        self.qt.processEvents()
        user32.SendMessageW(popup_hwnd, _WM_LBUTTONUP, 0, lparam(popup, row3))
        self.qt.processEvents()
        self.assertEqual(jumped, [])
        self.assertTrue(popup.isVisible())

        user32.SendMessageW(popup_hwnd, _WM_LBUTTONDOWN, mk_lbutton, lparam(popup, row1))
        self.qt.processEvents()
        self.assertEqual(popup._pressed_index, 0)
        user32.ReleaseCapture()
        self.qt.processEvents()
        self.assertEqual(popup._pressed_index, -1)
        user32.SendMessageW(popup_hwnd, _WM_LBUTTONUP, 0, lparam(popup, row1))
        self.qt.processEvents()
        self.assertEqual(jumped, [])

        pad_pt = QPointF(3.0, 3.0)
        user32.SendMessageW(popup_hwnd, _WM_LBUTTONDOWN, mk_lbutton, lparam(popup, pad_pt))
        self.qt.processEvents()
        self.assertTrue(popup.isVisible())
        user32.SendMessageW(popup_hwnd, _WM_LBUTTONUP, 0, lparam(popup, pad_pt))
        self.qt.processEvents()
        self.assertFalse(popup.isVisible())

        # 2) 更多设置浮层：跨项松开不误触，同项点击正常生效。
        fonts: list[str] = []
        self.bar.font_size_changed.connect(fonts.append)
        self.bar.open_more_popup()
        self.qt.processEvents()
        more = self.bar._more_popup
        more_hwnd = int(more.winId())
        small_rect = next(r for k, v, r in more._hit_regions if k == 'font_size' and v == 'small')
        large_rect = next(r for k, v, r in more._hit_regions if k == 'font_size' and v == 'large')
        user32.SendMessageW(more_hwnd, _WM_LBUTTONDOWN, mk_lbutton, lparam(more, small_rect.center()))
        self.qt.processEvents()
        user32.SendMessageW(more_hwnd, _WM_LBUTTONUP, 0, lparam(more, large_rect.center()))
        self.qt.processEvents()
        self.assertEqual(fonts, [])
        user32.SendMessageW(more_hwnd, _WM_LBUTTONDOWN, mk_lbutton, lparam(more, large_rect.center()))
        self.qt.processEvents()
        user32.SendMessageW(more_hwnd, _WM_LBUTTONUP, 0, lparam(more, large_rect.center()))
        self.qt.processEvents()
        self.assertEqual(fonts, ['large'])
        more.hide_popup()

        # 3) 悬浮控制条：真实 Win32 把手拖拽与边缘缩放正常落盘，外部 ReleaseCapture 仍能立即取消。
        bar_hwnd = int(self.bar.winId())
        positions: list[dict] = []
        sizes: list[dict] = []
        self.bar.position_changed.connect(positions.append)
        self.bar.size_changed.connect(sizes.append)

        grip_pt = QPointF(self.bar.grip.mapTo(self.bar, self.bar.grip.rect().center()))
        grip_moved = QPointF(grip_pt.x() + 40.0, grip_pt.y() + 20.0)
        user32.SendMessageW(bar_hwnd, _WM_LBUTTONDOWN, mk_lbutton, lparam(self.bar, grip_pt))
        self.qt.processEvents()
        self.assertTrue(self.bar.is_dragging())
        user32.SendMessageW(bar_hwnd, wm_mousemove, mk_lbutton, lparam(self.bar, grip_moved))
        self.qt.processEvents()
        user32.SendMessageW(bar_hwnd, _WM_LBUTTONUP, 0, lparam(self.bar, grip_moved))
        self.qt.processEvents()
        self.assertFalse(self.bar.is_dragging())
        self.assertEqual(len(positions), 1)

        r_handle = self.bar._resize_handles['r']
        r_pt = QPointF(r_handle.mapTo(self.bar, r_handle.rect().center()))
        r_moved = QPointF(r_pt.x() + 50.0, r_pt.y())
        user32.SendMessageW(bar_hwnd, _WM_LBUTTONDOWN, mk_lbutton, lparam(self.bar, r_pt))
        self.qt.processEvents()
        self.assertTrue(self.bar.is_resizing())
        user32.SendMessageW(bar_hwnd, wm_mousemove, mk_lbutton, lparam(self.bar, r_moved))
        self.qt.processEvents()
        user32.SendMessageW(bar_hwnd, _WM_LBUTTONUP, 0, lparam(self.bar, r_moved))
        self.qt.processEvents()
        self.assertFalse(self.bar.is_resizing())
        self.assertEqual(len(sizes), 1)

        sizes.clear()
        r_pt2 = QPointF(r_handle.mapTo(self.bar, r_handle.rect().center()))
        r_moved2 = QPointF(r_pt2.x() + 30.0, r_pt2.y())
        user32.SendMessageW(bar_hwnd, _WM_LBUTTONDOWN, mk_lbutton, lparam(self.bar, r_pt2))
        self.qt.processEvents()
        self.assertTrue(self.bar.is_resizing())
        user32.SendMessageW(bar_hwnd, wm_mousemove, mk_lbutton, lparam(self.bar, r_moved2))
        self.qt.processEvents()
        user32.ReleaseCapture()
        self.qt.processEvents()
        self.assertFalse(self.bar.is_resizing())
        user32.SendMessageW(bar_hwnd, _WM_LBUTTONUP, 0, lparam(self.bar, r_moved2))
        self.qt.processEvents()
        self.assertEqual(sizes, [])

    def test_script_drawer_vertical_header_handles_narrow_width(self):
        drawer = self.bar._script_drawer
        drawer.set_content('测试正文内容。', (), playing=False, empty_text='', header_text='第 1 页 / 共 12 页 · 跟随放映')
        for width in (32, 72, 120):
            drawer.resize(width, 160)
            image = QImage(width, 160, QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            try:
                drawer._paint_vertical_header(painter, 10.0, dark=True)
                drawer._paint_vertical_header(painter, 10.0, dark=False)
            finally:
                painter.end()
            self.assertFalse(image.isNull())

    def _cleanup_global_tooltips(self, manager):
        self.qt.removeEventFilter(manager)
        manager.hide()
        if getattr(self.qt, '_fluent_tooltips', None) is manager:
            del self.qt._fluent_tooltips
        manager.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class CompactModeIntegrationTests(QtTestCase):

    def setUp(self):
        super().setUp()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.ctx = _make_context()
        with patch('app.window.QTimer.singleShot'), \
             patch('app.paths.ensure_runtime_dirs'), \
             patch('ui.pages.settings_page.installed_applications', return_value=PROG_IDS), \
             patch.object(self.ctx.tts_engine, 'get_voices_list', return_value=['zh-CN-XiaoxiaoNeural']), \
             patch('ui.theme.available_fonts', return_value=(('', theme.DEFAULT_FONT_LABEL),)):
            self.window = Window(self.ctx)
        self.addCleanup(self._dispose_window)

        self.page = self.window.ppt_r
        media_dir = Path(self.folder.name) / 'audio'
        media_dir.mkdir(parents=True, exist_ok=True)
        files = []
        for idx, (slide, _text) in enumerate(((1, '第一页首段'), (1, '第一页二段'), (2, '第二页首段'))):
            path = media_dir / f'{slide}_{idx}.wav'
            path.write_bytes(b'RIFF')
            files.append(path)
        self.page.project.notes = {1: '第一页首段●第一页二段', 2: '第二页首段'}
        self.page.project.notes_list = [
            {'page': 1, 'text': '第一页首段'},
            {'page': 1, 'text': '第一页二段'},
            {'page': 2, 'text': '第二页首段'},
        ]
        self.page.project.media_list = files
        self.page.project.notes_duration_list = [2.0, 2.0, 2.0]
        self.page.project.audio_loaded = True
        self.page.project.current_index = 0
        self.page._refresh_playing_script()

    def _dispose_window(self):
        self.window.ppt_r.presentation_monitor.shutdown()
        self.window.compact_bar.prepare_shutdown()
        self.window.hide()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.qt.processEvents()

    def test_compact_status_reserves_width_for_segment_count_instead_of_script_length(self):
        self.page.project.notes[2] = '长讲稿' * 200
        self.page.project.notes_list[2]['text'] = self.page.project.notes[2]
        self.assertEqual(self.page.compact_state().max_page_segments, 2)

    def test_close_cancels_background_slideshow_start_and_waits_for_cleanup(self):
        entered = threading.Event()
        release = threading.Event()
        session = Mock()

        def starter(*_args, **_kwargs):
            entered.set()
            release.wait(3.0)
            return session

        controller = self.page.playback_show
        controller._starter = starter
        controller.prepare(Path(self.folder.name) / 'deck.pptx', 1, 0)
        controller._prepare_step()
        try:
            self.assertTrue(entered.wait(2.0))
            self.assertIn(controller._active_worker, self.window.findChildren(QThread))
            event = QCloseEvent()
            with patch.object(self.window, '_finish_pending_close') as finish_close, \
                 patch('app.window.InfoBar.warning'):
                self.window.closeEvent(event)
                self.assertFalse(event.isAccepted())
                self.assertTrue(self.window._waiting_to_close)
                self.assertFalse(self.window.isEnabled())
                self.assertFalse(controller.preparing)
                release.set()
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and controller._workers:
                    self.qt.processEvents()
                    time.sleep(0.01)
                self.qt.processEvents()
                self.assertFalse(controller._workers)
                finish_close.assert_called_once()
                session.close.assert_called_once_with(restore_position=False)
        finally:
            release.set()
            controller.release()
            self.window._waiting_to_close = False
            self.window.setEnabled(True)

    def test_title_bar_button_is_counted_outside_drag_region(self):
        self.qt.processEvents()
        self.assertIsInstance(self.window.compact_mode_button, CompactModeTitleButton)
        btn_pos = self.window.compact_mode_button.geometry().center()
        self.assertFalse(self.window.titleBar._isDragRegion(btn_pos))

    def test_enter_exit_compact_mode_playback_jump_replay_and_notifications(self):
        self.window.enter_compact_mode()
        self.qt.processEvents()
        self.assertTrue(self.window._in_compact_mode)
        self.assertTrue(self.window.isMinimized())
        self.assertTrue(self.window.isVisible())
        self.assertTrue(self.window.compact_bar.isVisible())

        # 上一页 / 下一页按整页切换（在停止状态只移动索引，不自动开播）。
        self.assertFalse(self.window.compact_bar.prev_button.isEnabled())
        self.assertTrue(self.window.compact_bar.next_button.isEnabled())
        self.window.compact_bar.next_button.click()
        self.assertEqual(self.page.project.current_index, 2)
        self.assertFalse(self.page._playing_sequence)
        self.assertTrue(self.window.compact_bar.prev_button.isEnabled())
        self.assertFalse(self.window.compact_bar.next_button.isEnabled())

        self.window.compact_bar.prev_button.click()
        self.assertEqual(self.page.project.current_index, 0)

        # 在第 1 页第 2 段时，“上一页”仍禁用，“下一页”直接跳至第 2 页首段。
        self.page.project.current_index = 1
        self.page._refresh_playing_script()
        self.assertFalse(self.window.compact_bar.prev_button.isEnabled())
        self.assertTrue(self.window.compact_bar.next_button.isEnabled())

        # 重播本页从当前页第一段重新播放。
        with patch.object(self.page, '_seek_segment') as seek:
            self.window.compact_bar.replay_button.click()
        seek.assert_called_once_with(-1)

        # 快速跳页浮层跳转到第 2 页。
        self.window.compact_bar.page_jump_requested.emit(2)
        self.assertEqual(self.page.project.current_index, 2)

        # 悬浮条尺寸变化同步写入持久化配置。
        self.window.compact_bar.size_changed.emit({'h_width': 480, 'h_script_height': 140})
        self.assertEqual(
            self.ctx.app_settings.get('compact_mode_size'),
            {'h_width': 480, 'h_script_height': 140},
        )

        # 悬浮控制条模式下通知路由到气泡提示，不弹出主窗口。
        with patch.object(self.window.compact_bar, 'show_toast', wraps=self.window.compact_bar.show_toast) as toast, \
             patch('ui.pages.reviewer_page.log_error') as logged:
            self.page.create_error_info_bar('同步播放已停止', '放映已暂停')
        logged.assert_called_once_with('同步播放已停止', '放映已暂停')
        toast.assert_called_once_with('error', '同步播放已停止', '放映已暂停')
        self.assertTrue(self.window.isMinimized())

        # 点击返回主窗口按钮恢复主窗口，且未触发关闭清理。
        self.window.compact_bar.restore_button.click()
        self.qt.processEvents()
        self.assertFalse(self.window._in_compact_mode)
        self.assertFalse(self.window.isMinimized())
        self.assertTrue(self.window.isVisible())
        self.assertTrue(self.window.compact_bar.isHidden())
        self.ctx.hotkeys.clear.assert_not_called()

    def test_restoring_minimized_main_window_exits_compact_mode(self):
        self.window.enter_compact_mode()
        self.qt.processEvents()
        self.assertTrue(self.window._in_compact_mode)
        self.assertTrue(self.window.isMinimized())

        # 从任务栏恢复主窗口时自动关闭悬浮控制条。
        self.window.showNormal()
        self.qt.processEvents()
        self.assertFalse(self.window._in_compact_mode)
        self.assertFalse(self.window.isMinimized())
        self.assertTrue(self.window.compact_bar.isHidden())

    def test_followed_empty_page_is_cleared_on_play_same_index_jump_reset_and_seek(self):
        # 外部放映停在无讲稿页后，跳回已选中同索引段落时应清除空页占位并恢复真实页码与讲稿。
        self.page._followed_empty_page = 99
        self.assertEqual(self.page.compact_state().page, 99)
        self.page.project.current_index = 0
        self.page._jump_to_position('page', 1)
        self.assertIsNone(self.page._followed_empty_page)
        self.assertEqual(self.page.compact_state().page, 1)

        # reset_audio、_seek_segment 和 play_audio 都必须清除残留的空页状态。
        self.page._followed_empty_page = 99
        self.page.reset_audio()
        self.assertIsNone(self.page._followed_empty_page)

        self.page._followed_empty_page = 99
        self.page.project.current_index = 1
        with patch.object(self.page, 'play_audio') as play_mock:
            self.page._seek_segment(-1)
        self.assertIsNone(self.page._followed_empty_page)
        self.assertEqual(self.page.project.current_index, 0)
        play_mock.assert_called_once()

        self.page._followed_empty_page = 99
        self.page.is_play_notes = True
        with patch.object(self.page.player, 'setSource'), \
             patch.object(self.page.player, 'play'):
            self.page.play_audio()
        self.assertIsNone(self.page._followed_empty_page)
        self.assertEqual(self.page.compact_state().page, 1)

    def test_auto_enter_and_auto_restore_follow_slideshow_lifecycle(self):
        self.ctx.app_settings.set('compact_mode_auto_enter', True)
        self.page.slideshow_playback_started.emit()
        self.qt.processEvents()
        self.assertTrue(self.window._in_compact_mode)
        self.assertTrue(self.window._compact_auto_entered)
        self.assertTrue(self.window.compact_bar.isVisible())

        self.page.slideshow_playback_ended.emit()
        self.qt.processEvents()
        self.assertFalse(self.window._in_compact_mode)
        self.assertFalse(self.window.isMinimized())
        self.assertTrue(self.window.isVisible())

        # 手动切换悬浮控制条后，放映结束不强制弹回主窗口。
        self.window.enter_compact_mode(auto=False)
        self.qt.processEvents()
        self.page.slideshow_playback_ended.emit()
        self.qt.processEvents()
        self.assertTrue(self.window._in_compact_mode)
        self.assertTrue(self.window.compact_bar.isVisible())

    def test_modal_playback_dialog_restores_main_window_from_compact_mode(self):
        self.window.enter_compact_mode()
        self.qt.processEvents()
        self.assertTrue(self.window._in_compact_mode)
        self.page._bring_playback_dialog_forward()
        self.qt.processEvents()
        self.assertFalse(self.window._in_compact_mode)
        self.assertFalse(self.window.isMinimized())
        self.assertTrue(self.window.isVisible())

    def test_more_popup_and_settings_sync_bidirectionally(self):
        self.assertFalse(self.ctx.app_settings.get('compact_mode_hide_capture'))
        self.assertFalse(self.window.setting_interface.compact_hide_capture_switch.isChecked())
        self.assertEqual(self.ctx.app_settings.get('compact_mode_screen'), 'slideshow')
        self.assertEqual(self.ctx.app_settings.get('compact_mode_orientation'), 'horizontal')
        self.assertEqual(self.ctx.app_settings.get('compact_mode_font_size'), 'medium')

        bar = self.window.compact_bar
        bar.script_button.click()
        self.assertTrue(self.ctx.app_settings.get('compact_mode_show_script'))

        # 从悬浮条“更多”浮层切换布局、提词字号、防录屏与显示屏幕，全部落盘并同步设置页。
        bar._more_popup.trigger_item('orientation', 'vertical')
        self.assertEqual(self.ctx.app_settings.get('compact_mode_orientation'), 'vertical')

        bar._more_popup.trigger_item('font_size', 'xlarge')
        self.assertEqual(self.ctx.app_settings.get('compact_mode_font_size'), 'xlarge')

        bar._more_popup.trigger_item('action', 'auto_enter')
        self.assertTrue(self.ctx.app_settings.get('compact_mode_auto_enter'))
        self.assertTrue(self.window.setting_interface.compact_auto_enter_switch.isChecked())

        self.window.setting_interface.compact_auto_enter_switch.setChecked(False)
        self.assertFalse(self.ctx.app_settings.get('compact_mode_auto_enter'))
        self.assertFalse(bar.auto_enter)

        bar._more_popup.trigger_item('action', 'privacy')
        self.assertTrue(self.ctx.app_settings.get('compact_mode_hide_capture'))
        self.assertTrue(self.window.setting_interface.compact_hide_capture_switch.isChecked())

        bar._more_popup.trigger_item('screen_mode', 'main')
        self.assertEqual(self.ctx.app_settings.get('compact_mode_screen'), 'main')
        self.assertEqual(self.window.setting_interface.compact_screen_combo.currentData(), 'main')

        # 设置页反向切换屏幕策略与防录屏，悬浮条状态同步更新。
        self.window.setting_interface.compact_screen_combo.setCurrentIndex(2)
        self.assertEqual(self.ctx.app_settings.get('compact_mode_screen'), 'remember')
        self.assertEqual(bar.screen_mode, 'remember')

        self.window.setting_interface.compact_hide_capture_switch.setChecked(False)
        self.assertFalse(self.ctx.app_settings.get('compact_mode_hide_capture'))
        self.assertFalse(bar.capture_excluded)
        self.assertGreaterEqual(self.ctx.config.save_later.call_count, 8)

    def test_unimported_disables_entry_button_guards_entry_and_auto_exits(self):
        # 未导入讲稿时：标题栏入口禁用且给出明确提示，直接调用 enter_compact_mode 也不生效。
        self.page.project.notes = {}
        self.page.project.notes_list = []
        self.page.clean_and_reset()
        self.qt.processEvents()
        self.assertFalse(self.page.can_enter_compact_mode())
        self.assertFalse(self.window.compact_mode_button.isEnabled())
        self.assertIn('请先导入', self.window.compact_mode_button.toolTip())
        self.window.enter_compact_mode()
        self.assertFalse(self.window._in_compact_mode)
        self.assertTrue(self.window.compact_bar.isHidden())

        # 仅导入讲稿（未生成配音）即可启用入口，进入后默认展开当前讲稿且不覆盖已保存的开关偏好。
        self.ctx.app_settings.set('compact_mode_show_script', False)
        self.page.project.notes = {1: '第一页首段●第一页二段', 2: '第二页讲稿'}
        self.page.project.notes_list = [
            {'page': 1, 'text': '第一页首段'},
            {'page': 1, 'text': '第一页二段'},
            {'page': 2, 'text': '第二页讲稿'},
        ]
        self.page.project.audio_loaded = False
        self.page.project.current_index = 0
        self.page.check_import()
        self.qt.processEvents()
        self.assertTrue(self.window.compact_mode_button.isEnabled())
        self.window.enter_compact_mode()
        self.qt.processEvents()
        self.assertTrue(self.window._in_compact_mode)
        self.assertTrue(self.window.compact_bar.script_visible)
        self.assertFalse(self.ctx.app_settings.get('compact_mode_show_script'))
        self.assertFalse(self.window.compact_bar.play_button.isEnabled())
        self.assertEqual(self.window.compact_bar.play_button.toolTip(), '尚未生成配音')
        self.assertTrue(self.window.compact_bar.next_button.isEnabled())
        self.window.compact_bar.next_button.click()
        self.assertEqual(self.page.project.current_index, 2)
        self.window.compact_bar.page_jump_requested.emit(1)
        self.assertEqual(self.page.project.current_index, 0)

        # 运行中清空讲稿时自动退出悬浮控制条并重新禁用入口按钮。
        self.page.project.notes = {}
        self.page.project.notes_list = []
        self.page.clean_and_reset()
        self.qt.processEvents()
        self.assertFalse(self.window._in_compact_mode)
        self.assertTrue(self.window.compact_bar.isHidden())
        self.assertFalse(self.window.compact_mode_button.isEnabled())

    def test_external_slideshow_auto_enters_and_tracks_slides_clicks_and_blank_pages(self):
        ppt_path = Path(self.folder.name) / 'rehearsal.pptx'
        ppt_path.write_bytes(b'PK')
        self.page.project.presentation_path = ppt_path
        self.page.project.notes = {1: '第一页首段●第一页二段●第一页三段', 2: '第二页首段'}
        self.page.project.notes_list = [
            {'page': 1, 'text': '第一页首段'},
            {'page': 1, 'text': '第一页二段'},
            {'page': 1, 'text': '第一页三段'},
            {'page': 2, 'text': '第二页首段'},
        ]
        self.page.project.audio_loaded = False
        self.page.project.current_index = 0
        self.ctx.app_settings.set('scroll_enabled', False)
        self.ctx.app_settings.set('compact_mode_show_script', False)
        self.ctx.slideshow_watcher.click_changed.connect.assert_any_call(self.page.on_slideshow_click_changed)
        self.window.setting_interface.compact_auto_enter_switch.setChecked(True)
        self.ctx.slideshow_watcher.start.assert_called_with(ppt_path)

        # 用户直接在 PPT/WPS 启动放映（停在第 1 页第 1 句）：自动弹出悬浮条、展开当前讲稿并对齐到对应段落。
        self.ctx.slideshow_watcher.current_slide.return_value = 1
        self.ctx.slideshow_watcher.current_click.return_value = 0
        self.page.on_slideshow_began()
        self.qt.processEvents()
        self.assertTrue(self.window._in_compact_mode)
        self.assertTrue(self.window._compact_auto_entered)
        self.assertTrue(self.window.compact_bar.script_visible)
        self.assertFalse(self.ctx.app_settings.get('compact_mode_show_script'))
        state = self.page.compact_state()
        self.assertTrue(state.following_show)
        self.assertEqual((state.page, state.page_segment, state.page_segment_count), (1, 1, 3))
        self.assertEqual(state.script_text, '第一页首段')
        self.assertEqual(state.following_texts, ('第一页二段', '第一页三段'))

        # PPT 中点击动画推进：实时切到下一句，超出讲稿段数时稳妥停在末段，回退点击也能同步回到前一句。
        self.page.on_slideshow_click_changed(1, 1)
        self.qt.processEvents()
        s2 = self.page.compact_state()
        self.assertEqual((s2.page, s2.page_segment, s2.page_segment_count), (1, 2, 3))
        self.assertEqual(s2.script_text, '第一页二段')
        self.assertEqual(s2.following_texts, ('第一页三段',))

        self.page.on_slideshow_click_changed(1, 2)
        self.qt.processEvents()
        s3 = self.page.compact_state()
        self.assertEqual((s3.page, s3.page_segment, s3.page_segment_count), (1, 3, 3))
        self.assertEqual(s3.script_text, '第一页三段')
        self.assertEqual(s3.following_texts, ())

        # 额外点击动画超出本页讲稿段数时夹紧到本页末段。
        self.page.on_slideshow_click_changed(1, 5)
        self.qt.processEvents()
        self.assertEqual(self.page.project.current_index, 2)

        # 在 PPT 中按上一步撤回点击动画：同步退回前一句。
        self.page.on_slideshow_click_changed(1, 1)
        self.qt.processEvents()
        self.assertEqual(self.page.project.current_index, 1)
        self.assertEqual(self.page.compact_state().script_text, '第一页二段')

        # 翻到第 2 页再翻到无讲稿过渡页（第 3 页）：保留有效索引并显示“第 3 页无讲稿”。
        self.page.on_slideshow_slide_changed(2)
        self.qt.processEvents()
        self.assertEqual(self.page.project.current_index, 3)
        self.page.on_slideshow_slide_changed(3)
        self.qt.processEvents()
        blank_state = self.page.compact_state()
        self.assertEqual(blank_state.page, 3)
        self.assertEqual(blank_state.page_segment_count, 0)
        self.assertEqual(blank_state.script_text, '')
        self.assertEqual(blank_state.empty_text, '第 3 页无讲稿')
        self.assertEqual(self.page.project.current_index, 3)
        # 空页上的点击动画不报错，维持空页提示。
        self.page.on_slideshow_click_changed(3, 1)
        self.assertEqual(self.page.compact_state().empty_text, '第 3 页无讲稿')

        # 在已配音工程中从无讲稿过渡页按“上一页”回到原有效页索引时，也立即清除空页提示。
        self.page.project.audio_loaded = True
        self.page.project.media_list = [Path(self.folder.name) / 'audio' / f'p_{i}.wav' for i in range(4)]
        self.page.step_page(-1)
        self.qt.processEvents()
        back_state = self.page.compact_state()
        self.assertEqual(back_state.page, 2)
        self.assertEqual(back_state.script_text, '第二页首段')

        # 配音主动朗读期间忽略异步点击回调，不打断软件自身朗读节奏。
        self.page._playing_sequence = True
        self.page.on_slideshow_click_changed(1, 2)
        self.assertEqual(self.page.project.current_index, 3)
        self.page._playing_sequence = False

        # 回退到第 1 页末段点击状态（PowerPoint 向前翻回上一页的典型行为）：直接对齐第 1 页第 3 段。
        self.page.project.audio_loaded = False
        self.page.on_slideshow_slide_changed(1)
        self.page.on_slideshow_click_changed(1, 2)
        self.qt.processEvents()
        p1_back = self.page.compact_state()
        self.assertEqual((p1_back.page, p1_back.page_segment, p1_back.page_segment_count), (1, 3, 3))
        self.assertEqual(p1_back.script_text, '第一页三段')

        # 结束外部放映：自动收起悬浮条并恢复主窗口。
        self.page.on_slideshow_ended()
        self.qt.processEvents()
        self.assertFalse(self.window._in_compact_mode)
        self.assertFalse(self.window.isMinimized())
        self.assertFalse(self.page.compact_state().following_show)

        # 关闭自动弹出但手动打开悬浮条时，仍跟随外部放映，结束放映时不强制关闭手动条。
        self.window.setting_interface.compact_auto_enter_switch.setChecked(False)
        self.ctx.slideshow_watcher.reset_mock()
        self.window.enter_compact_mode(auto=False)
        self.ctx.slideshow_watcher.start.assert_called_with(ppt_path)
        self.ctx.slideshow_watcher.current_slide.return_value = 2
        self.ctx.slideshow_watcher.current_click.return_value = 0
        self.page.on_slideshow_began()
        self.qt.processEvents()
        self.assertTrue(self.page.compact_state().following_show)
        self.page.on_slideshow_ended()
        self.qt.processEvents()
        self.assertTrue(self.window._in_compact_mode)
        self.assertFalse(self.page.compact_state().following_show)

    def test_enter_and_slideshow_start_pass_active_slideshow_hwnd(self):
        with patch.object(self.page, 'active_slideshow_hwnd', return_value=2468), \
             patch.object(self.window.compact_bar, 'show_floating', wraps=self.window.compact_bar.show_floating) as shown:
            self.window.enter_compact_mode()
        shown.assert_called_once_with(reference_widget=self.window, slideshow_hwnd=2468)

        with patch.object(self.page, 'active_slideshow_hwnd', return_value=1357), \
             patch.object(self.window.compact_bar, 'reposition_for_slideshow') as reposition:
            self.page.slideshow_playback_started.emit()
        reposition.assert_called_once_with(1357, reference_widget=self.window)

    def test_manual_restore_during_slideshow_is_not_overridden_until_show_ends(self):
        self.ctx.app_settings.set('compact_mode_auto_enter', True)
        self.page.slideshow_playback_started.emit()
        self.qt.processEvents()
        self.assertTrue(self.window._in_compact_mode)
        self.assertTrue(self.window._compact_auto_entered)

        # 放映期间用户点击“返回主窗口”手动恢复主界面。
        self.window.compact_bar.restore_button.click()
        self.qt.processEvents()
        self.assertFalse(self.window._in_compact_mode)
        self.assertTrue(self.window._compact_auto_suppressed)

        # 本次放映内继续翻页、跳转或外部换页事件都不再把用户强行切回悬浮条。
        self.page.slideshow_playback_started.emit()
        self.page.external_slideshow_started.emit()
        self.qt.processEvents()
        self.assertFalse(self.window._in_compact_mode)
        self.assertTrue(self.window.compact_bar.isHidden())

        # 本次放映结束后解除抑制，下次新放映再次自动弹出悬浮条。
        self.page.slideshow_playback_ended.emit()
        self.qt.processEvents()
        self.assertFalse(self.window._compact_auto_suppressed)
        self.page.slideshow_playback_started.emit()
        self.qt.processEvents()
        self.assertTrue(self.window._in_compact_mode)

        # 通过任务栏恢复主窗口同样抑制本次放映的自动切回，且用户仍可随时手动切回悬浮条。
        self.window.showNormal()
        self.qt.processEvents()
        self.assertFalse(self.window._in_compact_mode)
        self.assertTrue(self.window._compact_auto_suppressed)
        self.page.external_slideshow_started.emit()
        self.qt.processEvents()
        self.assertFalse(self.window._in_compact_mode)

        self.window.enter_compact_mode(auto=False)
        self.qt.processEvents()
        self.assertTrue(self.window._in_compact_mode)
        self.assertFalse(self.window._compact_auto_suppressed)


if __name__ == '__main__':
    unittest.main()
