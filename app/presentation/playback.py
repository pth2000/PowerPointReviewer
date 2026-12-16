"""普通朗读的放映准备与页内位置对齐，COM 控制在界面线程执行，启动耗时在后台 STA 线程完成。"""

import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal

from app.presentation.com import com_apartment
from app.presentation.session import (
    PresentationSession,
    SessionStartCancelled,
    discard_marshaled_session,
    marshal_session_for_gui,
    session_cancel_scope,
    unmarshal_session_on_gui,
)
from app.presentation.slideshow import _click_count as _read_click_count
from app.presentation.slideshow import _click_index as _read_click_index


class _SessionStartWorker(QThread):
    """在后台 STA 线程中启动/连接演示软件，完成后通过 COM 封送交还界面线程。"""

    succeeded = Signal(object, int, float, float)
    failed = Signal(object, int, str)

    def __init__(self, token: int, source: Path, *, allow_start: bool, windowed: bool,
                 preference: str, starter):
        super().__init__(None)
        self.token = int(token)
        self._source = source
        self._allow_start = bool(allow_start)
        self._windowed = bool(windowed)
        self._preference = preference
        self._starter = starter
        self._cancel_event = threading.Event()
        self._bundle_lock = threading.Lock()
        self._pending_bundle = None
        self._bundle_consumed = threading.Event()

    def acknowledge_bundle(self):
        self._bundle_consumed.set()

    def cancel(self):
        self._cancel_event.set()

    def take_pending_bundle(self):
        with self._bundle_lock:
            bundle = self._pending_bundle
            self._pending_bundle = None
            return bundle

    def run(self):
        try:
            with com_apartment():
                with session_cancel_scope(self._cancel_event.is_set):
                    started_at = time.monotonic()
                    try:
                        session = self._starter(
                            self._source,
                            reuse_open=True,
                            allow_start=self._allow_start,
                            windowed=self._windowed,
                            preference=self._preference,
                        )
                    except SessionStartCancelled:
                        return
                    except Exception as exc:
                        if self._cancel_event.is_set():
                            return
                        message = (str(exc) if isinstance(exc, RuntimeError) else
                                   '无法连接对应的 PPT 放映，请确认 PowerPoint 或 WPS 可以打开该文稿。')
                        self.failed.emit(self, self.token, message)
                        return

                    finished_at = time.monotonic()
                    if self._cancel_event.is_set():
                        try:
                            session.close(restore_position=False)
                        except Exception:
                            pass
                        return

                    try:
                        bundle = marshal_session_for_gui(session)
                    except Exception:
                        try:
                            session.close(restore_position=False)
                        except Exception:
                            pass
                        if not self._cancel_event.is_set():
                            self.failed.emit(
                                self,
                                self.token,
                                '无法连接对应的 PPT 放映，请确认 PowerPoint 或 WPS 可以打开该文稿。',
                            )
                        return

                    if self._cancel_event.is_set():
                        discard_marshaled_session(bundle)
                        return

                    with self._bundle_lock:
                        self._pending_bundle = bundle
                    self.succeeded.emit(self, self.token, finished_at - started_at, finished_at)
                    if bundle[0] == 'marshaled':
                        import pythoncom

                        # 接收线程解封前保留发送方 STA，并继续派发 COM 消息。
                        while not self._bundle_consumed.wait(0.01):
                            if self._cancel_event.is_set():
                                pending = self.take_pending_bundle()
                                if pending is not None:
                                    discard_marshaled_session(pending)
                                    return
                            pythoncom.PumpWaitingMessages()
        except OSError as exc:
            if not self._cancel_event.is_set():
                self.failed.emit(self, self.token, str(exc))


class SlideshowPlayback(QObject):
    ready = Signal()
    failed = Signal(str)
    restart_required = Signal(int)
    workers_settled = Signal()

    _START_DELAY_MS = 1
    _RETIRE_WAIT_INTERVAL_MS = 40
    _ACTIVE_POLL_INTERVAL_MS = 50
    _ACTIVE_POLL_MAX_ATTEMPTS = 100
    _CLICK_WAIT_INTERVAL_MS = 50
    _CLICK_WAIT_MIN_ATTEMPTS = 60

    def __init__(self, parent=None, *, async_start: bool = True):
        super().__init__(parent)
        self.session = None
        self.source = None
        self.preparing = False
        self.segment = None
        self.click_base = None
        self.last_launch_elapsed = 0.0
        self.last_launch_finished_at = 0.0
        self._async_start = bool(async_start)
        self._starter = None
        self._request_token = 0
        self._active_worker = None
        self._workers = set()
        self._waiting_retire = False
        self._new_session = False
        self._click_wait_attempts = 0
        self._pending_alignment_click = None
        self._slide_timeline_cache = None
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._prepare_step)

    @property
    def target_path(self):
        return Path(self.session.presentation.path) if self.session else None

    @property
    def application(self):
        return self.session.presentation.application if self.session else None

    @property
    def provider(self) -> str:
        return str(self.session.presentation.provider) if self.session else ''

    def prepare(self, source, page, offset, *, allow_start=True, align=True, windowed=False,
                preference='auto'):
        self._request_token += 1
        if self._active_worker is not None:
            self._active_worker.cancel()
            self._active_worker = None
        self._waiting_retire = False
        self.requested_source = Path(source).resolve()
        self.requested_page, self.requested_offset = int(page), int(offset)
        self.allow_start, self.align = bool(allow_start), bool(align)
        self.windowed = bool(windowed)
        self.preference = preference
        self.attempts = 0
        self.last_launch_elapsed = 0.0
        self.last_launch_finished_at = 0.0
        self._click_wait_attempts = 0
        self._pending_alignment_click = None
        self._slide_timeline_cache = None
        self.preparing = True
        self.timer.start(self._START_DELAY_MS)

    def _start_session_async(self):
        starter = self._starter if self._starter is not None else PresentationSession.start
        worker = _SessionStartWorker(
            self._request_token,
            self.requested_source,
            allow_start=self.allow_start,
            windowed=self.windowed,
            preference=self.preference,
            starter=starter,
        )
        worker.setParent(self)
        self._active_worker = worker
        self._workers.add(worker)
        worker.succeeded.connect(self._on_worker_succeeded, Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(self._on_worker_failed, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(self._on_worker_finished, Qt.ConnectionType.QueuedConnection)
        worker.start()

    def _on_worker_succeeded(self, worker, token: int, elapsed: float, finished_at: float):
        if self._active_worker is worker:
            self._active_worker = None
        bundle = worker.take_pending_bundle()
        if bundle is None:
            return
        try:
            if token != self._request_token or not self.preparing:
                discard_marshaled_session(bundle)
                return
            self.session = unmarshal_session_on_gui(bundle)
            worker.acknowledge_bundle()
            self.last_launch_elapsed = float(elapsed)
            self.last_launch_finished_at = float(finished_at)
            self.source = self.requested_source
            self._new_session = True
            self._continue_after_session()
        except Exception as exc:
            self._handle_prepare_error(exc)
        finally:
            worker.acknowledge_bundle()

    def _on_worker_failed(self, worker, token: int, message: str):
        if self._active_worker is worker:
            self._active_worker = None
        if token != self._request_token or not self.preparing:
            return
        self.cancel_preparation()
        self.failed.emit(message)

    def _on_worker_finished(self):
        worker = self.sender()
        if worker is None or worker not in self._workers:
            return
        if self._active_worker is worker:
            self._active_worker = None
        bundle = worker.take_pending_bundle()
        if bundle is not None:
            discard_marshaled_session(bundle)
        self._workers.discard(worker)
        worker.deleteLater()
        if (self._waiting_retire
                and self.preparing
                and self._active_worker is None
                and not any(item.isRunning() for item in self._workers)):
            self._waiting_retire = False
            self._prepare_step()
        if not self._workers:
            self.workers_settled.emit()

    def _handle_prepare_error(self, exc: Exception):
        self.cancel_preparation()
        message = (str(exc) if isinstance(exc, RuntimeError) else
                   '无法连接对应的 PPT 放映，请确认 PowerPoint 或 WPS 可以打开该文稿。')
        self.failed.emit(message)

    def _prepare_step(self):
        self.timer.stop()
        if not self.preparing:
            return
        try:
            active_checked = False
            needs_start = (
                not self.session
                or self.source != self.requested_source
                or (self.attempts == 0 and not (active_checked := self.session.presentation.is_active()))
            )
            if needs_start:
                if self._async_start:
                    if self._active_worker is not None:
                        return
                    if any(worker.isRunning() for worker in self._workers):
                        self._waiting_retire = True
                        self.timer.start(self._RETIRE_WAIT_INTERVAL_MS)
                        return
                    self._waiting_retire = False
                    self._release_session()
                    self._start_session_async()
                    return
                self._release_session()
                started_at = time.monotonic()
                self.session = PresentationSession.start(
                    self.requested_source, reuse_open=True, allow_start=self.allow_start,
                    windowed=self.windowed, preference=self.preference)
                finished_at = time.monotonic()
                self.last_launch_elapsed = finished_at - started_at
                self.last_launch_finished_at = finished_at
                self.source = self.requested_source
                self._new_session = True
                active_checked = False
            self._continue_after_session(active_checked=active_checked)
        except Exception as exc:
            self._handle_prepare_error(exc)

    def _continue_after_session(self, *, active_checked: bool = False):
        presentation = self.session.presentation
        if not active_checked and not presentation.is_active():
            self.attempts += 1
            if self.attempts >= self._ACTIVE_POLL_MAX_ATTEMPTS:
                raise RuntimeError('PPT 放映尚未就绪，请稍后重试。')
            self.timer.start(self._ACTIVE_POLL_INTERVAL_MS)
            return
        page, offset = self.requested_page, self.requested_offset
        if not 1 <= page <= presentation.slide_count:
            raise RuntimeError('当前讲稿页码超出了关联 PPT 的页数。')
        presentation.resume_background()
        self.ensure_running()
        view = presentation.window.View
        if self.align:
            outcome = self._align_to_segment(presentation, view, page, offset)
            if outcome == 'wait':
                self.timer.start(self._CLICK_WAIT_INTERVAL_MS)
                return
            if outcome == 'restart':
                self.restart_required.emit(page)
                return
        else:
            self.click_base = self._base_click(presentation.provider, self._click_index(view))
        self.ensure_running()
        self.segment = page, offset
        self.preparing = False
        self._new_session = False
        self._click_wait_attempts = 0
        self.ready.emit()

    def _align_to_segment(self, presentation, view, page, offset) -> str:
        """将放映视图对齐到目标页和点击位置，同页切段不重播切页动画，切页过渡期自动等待时间轴就绪。"""
        current_page = int(view.Slide.SlideIndex)
        current_click = self._click_index(view)
        click_count = self._click_count(view)

        if self._pending_alignment_click is not None:
            return self._poll_alignment_click(current_page, current_click)

        # 首次连接或已在目标位置时保持现状，避免重入重置正在播放的动画。
        if (presentation.provider == 'PowerPoint'
                and current_page == page
                and current_click == offset):
            self.click_base = 0
            return 'ready'
        if (self.segment == (page, offset)
                and current_page == page
                and self.click_base is not None
                and current_click == self.click_base + offset):
            return 'ready'

        if presentation.provider == 'WPS 演示':
            if offset == 0:
                view.GotoSlide(page, True)
                self.click_base = self._base_click(presentation.provider, self._click_index(view))
                return 'ready'
            # WPS 不支持任意 GotoClick，但同页顺推紧邻下一段时可直接调用 Next()。
            if (current_page == page
                    and self.segment == (page, offset - 1)
                    and self.click_base is not None
                    and current_click == self.click_base + offset - 1
                    and (click_count is None or current_click - self.click_base < click_count)):
                return self._advance_for_alignment(view, page, self.click_base + offset)
            return 'restart'

        # PowerPoint：仅在跨页时调用 GotoSlide，避免同页切段重播切页过渡导致 GetClickCount 归零。
        if current_page != page:
            view.GotoSlide(page, True)
            self._click_wait_attempts = 0
            current_click = self._click_index(view)
            self.click_base = self._base_click(presentation.provider, current_click)
            if offset == 0:
                return 'ready'
            click_count = self._click_count(view)

        if offset == 0:
            if current_click == -1:
                # 页首自动动画被手动向上翻撤回到未放映状态（-1），推进一次即可重播自动动画并回到 0，不重播切页过渡。
                self.click_base = 0
                return self._advance_for_alignment(view, page, 0)
            if click_count is not None:
                try:
                    view.GotoClick(0)
                except Exception:
                    pass
                if self._click_index(view) == 0:
                    self.click_base = 0
                    return 'ready'
            view.GotoSlide(page, True)
            self.click_base = self._base_click(presentation.provider, self._click_index(view))
            return 'ready'

        if click_count is None or offset > click_count:
            if self._should_wait_for_click_timeline(presentation, page, offset, click_count):
                return 'wait'
            return 'restart'

        if current_click is not None and offset == current_click + 1:
            self.click_base = 0
            return self._advance_for_alignment(view, page, offset)

        view.GotoClick(offset)
        if self._click_index(view) != offset:
            return 'restart'
        self.click_base = 0
        return 'ready'

    def _advance_for_alignment(self, view, page, click) -> str:
        self._pending_alignment_click = int(page), int(click)
        self._click_wait_attempts = 0
        view.Next()
        return self._poll_alignment_click(int(view.Slide.SlideIndex), self._click_index(view))

    def _poll_alignment_click(self, page, click) -> str:
        target_page, target_click = self._pending_alignment_click
        if page == target_page and click == target_click:
            self._pending_alignment_click = None
            self._click_wait_attempts = 0
            return 'ready'
        if page != target_page or self._click_wait_attempts >= self._CLICK_WAIT_MIN_ATTEMPTS:
            self._pending_alignment_click = None
            return 'restart'
        self._click_wait_attempts += 1
        return 'wait'

    def _slide_timeline_info(self, presentation, page) -> tuple[int | None, bool, int]:
        cache_key = (id(presentation), int(page))
        if self._slide_timeline_cache is not None and self._slide_timeline_cache[0] == cache_key:
            return self._slide_timeline_cache[1]
        expected = self._expected_click_count(presentation, page)
        has_transition = self._has_slide_transition(presentation, page) if expected is None else False
        wait_limit = self._transition_wait_attempts(presentation, page)
        info = (expected, has_transition, wait_limit)
        self._slide_timeline_cache = (cache_key, info)
        return info

    def _should_wait_for_click_timeline(self, presentation, page, offset, click_count) -> bool:
        """切页过渡（如平滑/淡出）播放期间 GetClickCount() 会暂时为 0，确认该页存在点击动画时等待过渡结束。"""
        if click_count != 0:
            return False
        expected, has_transition, limit = self._slide_timeline_info(presentation, page)
        if expected is not None and offset > expected:
            return False
        if expected is None and not has_transition:
            return False
        if self._click_wait_attempts >= limit:
            return False
        self._click_wait_attempts += 1
        return True

    @staticmethod
    def _base_click(provider, click):
        if click is None:
            return None
        return 0 if provider == 'PowerPoint' else max(0, click)

    @staticmethod
    def _click_index(view):
        return _read_click_index(view)

    @staticmethod
    def _click_count(view):
        return _read_click_count(view)

    @staticmethod
    def _expected_click_count(presentation, page):
        try:
            slide = presentation.presentation.Slides.Item(int(page))
            sequence = slide.TimeLine.MainSequence
            total = int(sequence.Count)
            return sum(
                1 for idx in range(1, total + 1)
                if int(sequence.Item(idx).Timing.TriggerType) == 1
            )
        except Exception:
            return None

    @staticmethod
    def _has_slide_transition(presentation, page) -> bool:
        try:
            transition = presentation.presentation.Slides.Item(int(page)).SlideShowTransition
            return int(transition.EntryEffect) != 0
        except Exception:
            return False

    @staticmethod
    def _transition_wait_attempts(presentation, page) -> int:
        try:
            transition = presentation.presentation.Slides.Item(int(page)).SlideShowTransition
            if int(transition.EntryEffect) != 0:
                duration = float(transition.Duration)
                if duration > 0:
                    return max(
                        SlideshowPlayback._CLICK_WAIT_MIN_ATTEMPTS,
                        int((duration + 1.5) * 1000 / SlideshowPlayback._CLICK_WAIT_INTERVAL_MS),
                    )
        except Exception:
            pass
        return SlideshowPlayback._CLICK_WAIT_MIN_ATTEMPTS

    def set_segment(self, page, offset):
        self.segment = int(page), int(offset)

    def sync_external_position(self, page, offset, raw_click=None):
        """用户在放映中手动换页或调整页内点击动画时同步内部位置基准。"""
        page, offset = int(page), int(offset)
        self.segment = page, offset
        if not self.session or self.session.presentation is None:
            return
        if self.session.presentation.provider == 'WPS 演示':
            if raw_click is None:
                try:
                    raw_click = self._click_index(self.session.presentation.window.View)
                except Exception:
                    raw_click = None
            if raw_click is not None:
                self.click_base = max(0, int(raw_click) - offset)
        else:
            self.click_base = 0

    def ensure_running(self, *, resume=False):
        """检查放映本身是否暂停，不以是否拥有前台焦点作为判断条件。"""
        if not self.session or self.session.presentation.provider != 'PowerPoint':
            return
        presentation = self.session.presentation
        show = presentation.window
        try:
            paused = int(show.View.State) == 2
        except Exception:
            return
        if paused and resume:
            presentation.resume_background()
            try:
                paused = int(show.View.State) == 2
            except Exception:
                return
        if paused:
            raise RuntimeError('PPT 放映已暂停，请恢复放映后再播放。')

    def _effective_click_count(self, presentation, raw_count):
        if (presentation.provider == 'WPS 演示'
                and raw_count is not None
                and self.click_base is not None):
            return raw_count + self.click_base
        return raw_count

    def advance_to(self, page):
        if not self.session or not self.session.presentation.is_active():
            raise RuntimeError('PPT 放映已退出，配音已停止。')
        self.ensure_running(resume=True)
        presentation = self.session.presentation
        view = presentation.window.View
        if int(view.Slide.SlideIndex) != page:
            view.GotoSlide(page, True)
            self.click_base = self._base_click(presentation.provider, self._click_index(view))
        else:
            click = self._click_index(view)
            raw_count = self._click_count(view)
            count = self._effective_click_count(presentation, raw_count)
            if click == -1:
                if raw_count is not None and raw_count <= 0:
                    raise RuntimeError(f'第 {page} 页的讲稿分段超过了点击动画数量，请检查页内分隔符。')
                # 页首自动播放动画被撤回到未放映状态（-1），先恢复到 0，再推进本次点击动画。
                view.Next()
                if int(view.Slide.SlideIndex) != page:
                    self.ensure_running()
                    return
                click = self._click_index(view)
                raw_count = self._click_count(view)
                count = self._effective_click_count(presentation, raw_count)
            if click is not None and count is not None and click >= count:
                expected = self._expected_click_count(presentation, page)
                if raw_count == 0 and expected is not None and expected > 0:
                    # 切页过渡尚未结束时先结束过渡，避免误报点击动画不足。
                    view.Next()
                    new_click = self._click_index(view)
                    new_raw_count = self._click_count(view)
                    new_count = self._effective_click_count(presentation, new_raw_count)
                    if int(view.Slide.SlideIndex) == page and new_click is not None and new_click > click:
                        self.ensure_running()
                        return
                    click, count = new_click, new_count
                if click is not None and count is not None and click >= count:
                    raise RuntimeError(f'第 {page} 页的讲稿分段超过了点击动画数量，请检查页内分隔符。')
            view.Next()
        self.ensure_running()

    def goto_page(self, page):
        presentation = self.session.presentation
        view = presentation.window.View
        view.GotoSlide(page, True)
        self.click_base = self._base_click(presentation.provider, self._click_index(view))
        self.segment = page, 0

    def cancel_preparation(self):
        self._request_token += 1
        self.timer.stop()
        self.preparing = False
        self._waiting_retire = False
        self._click_wait_attempts = 0
        self._pending_alignment_click = None
        self._slide_timeline_cache = None
        if self._active_worker is not None:
            self._active_worker.cancel()
            self._active_worker = None
        if self._new_session:
            self._release_session()
        self._new_session = False

    def _release_session(self):
        if self.session:
            self.session.close(restore_position=False)
        self.session = None
        self.source = None
        self.segment = None
        self.click_base = None
        self._slide_timeline_cache = None

    def release(self):
        self.cancel_preparation()
        for worker in list(self._workers):
            worker.cancel()
            if worker.isRunning():
                worker.wait(5000)
            bundle = worker.take_pending_bundle()
            if bundle is not None:
                discard_marshaled_session(bundle)
            if not worker.isRunning():
                self._workers.discard(worker)
                worker.deleteLater()
        self._release_session()
        self._new_session = False
