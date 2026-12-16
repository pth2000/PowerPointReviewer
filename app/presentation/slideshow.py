"""放映控制：通过演示软件的 COM 接口翻页。

PowerPoint 的放映视图不响应投递的窗口消息，模拟按键只在它是前台窗口时有效。
COM 可控制对应放映，动画能否在后台播放还取决于演示软件的放映模式和运行状态。

只连接已在运行的实例，不会启动演示软件；没有正在进行的放映时调用方需自行回退。
"""

from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from app.presentation.com import _TYPELIB_PROVIDERS, ensure_com, running_applications

_COM_BUSY_HRESULTS = frozenset({
    -2147418111,  # RPC_E_CALL_REJECTED (0x80010001)
    -2147417846,  # RPC_E_SERVERCALL_RETRYLATER (0x8001010A)
})


def _is_com_busy(exc: Exception) -> bool:
    code = getattr(exc, 'hresult', None)
    if code in _COM_BUSY_HRESULTS:
        return True
    args = getattr(exc, 'args', ())
    return bool(args) and args[0] in _COM_BUSY_HRESULTS


def _running_apps():
    """逐个连接已在运行的演示软件，返回 (显示名, 应用对象)。"""
    if not ensure_com():
        return

    for _prog_id, label, application in running_applications():
        yield label, application


def _matches_source(presentation, source=None):
    if not source:
        return True
    try:
        return Path(str(presentation.FullName)).resolve() == Path(source).resolve()
    except Exception:
        return False


def _contains_source(application, source=None):
    try:
        count = int(application.Presentations.Count)
        if not source:
            return True
        if any(_matches_source(application.Presentations.Item(index), source)
               for index in range(1, count + 1)):
            return True
    except Exception:
        pass
    try:
        windows = application.SlideShowWindows
        count = int(windows.Count)
        for index in range(1, count + 1):
            try:
                window = windows.Item(index)
            except Exception:
                window = windows(index)
            if _matches_source(window.Presentation, source):
                return True
    except Exception:
        pass
    return False


def list_open_presentations():
    """列出已保存且已打开的文稿，供用户关联；不启动或修改演示软件。"""
    result, seen = [], set()
    for provider, app in _running_apps():
        try:
            count = int(app.Presentations.Count)
        except Exception:
            continue
        for index in range(1, count + 1):
            try:
                document = app.Presentations.Item(index)
                path = Path(str(document.FullName)).resolve()
                if path in seen or not path.is_file() or path.suffix.lower() not in ('.ppt', '.pptx'):
                    continue
                seen.add(path)
                result.append({'path': str(path), 'name': path.name, 'provider': provider,
                               'slide_count': int(document.Slides.Count)})
            except Exception:
                continue
    return result


def _active_views(source=None):
    """返回 (显示名, [放映视图, ...])，当前没有放映时返回 (None, [])。

    演讲者视图下可能存在多个放映窗口，全部返回以便同步推进。
    """
    for label, app in _running_apps():
        try:
            count = app.SlideShowWindows.Count
            if not count:
                continue
            views = []
            for index in range(1, count + 1):
                try:
                    window = app.SlideShowWindows(index)
                    if _matches_source(window.Presentation, source):
                        views.append(window.View)
                except Exception:
                    continue
            if views:
                return label, views
        except Exception:
            continue
    return None, []


def _slide_index(view):
    try:
        return int(view.Slide.SlideIndex)
    except Exception:
        return int(view.CurrentShowPosition)


def _click_count(view) -> int | None:
    try:
        getter = getattr(view, 'GetClickCount', None)
        if not callable(getter):
            return None
        value = getter()
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value if value >= 0 else None
    except Exception:
        return None


def _click_index(view) -> int | None:
    try:
        getter = getattr(view, 'GetClickIndex', None)
        if not callable(getter):
            return None
        value = getter()
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        if value >= 0:
            return value
        if value == -1:
            # PowerPoint 用 -1 (msoClickStateBeforeAutomaticAnimations) 表示
            # 页首自动播放动画被撤回到未放映状态；仅在时间轴有效（GetClickCount() >= 0）时视为该状态。
            count_getter = getattr(view, 'GetClickCount', None)
            if callable(count_getter):
                try:
                    raw_count = count_getter()
                except Exception:
                    raw_count = None
                if isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count < 0:
                    return None
            return -1
        return None
    except Exception:
        return None


def _detect_provider(label: str, app) -> str:
    if label in ('PowerPoint', 'WPS 演示'):
        return label
    try:
        library = app._oleobj_.GetTypeInfo().GetContainingTypeLib()[0]
        provider = _TYPELIB_PROVIDERS.get(str(library.GetLibAttr()[0]).upper())
        if provider is not None:
            return provider[1]
    except Exception:
        pass
    try:
        name = str(getattr(app, 'Name', '') or '').upper()
        if 'WPS' in name or 'KINGSOFT' in name:
            return 'WPS 演示'
        if 'POWERPOINT' in name:
            return 'PowerPoint'
    except Exception:
        pass
    return str(label or '')


def describe(source=None) -> str:
    """返回当前放映的简要信息，用于界面提示。"""
    for label, app in _running_apps():
        try:
            windows = app.SlideShowWindows
            for index in range(1, int(windows.Count) + 1):
                try:
                    window = windows(index)
                    if _matches_source(window.Presentation, source):
                        return describe_window(label, window)
                except Exception:
                    continue
        except Exception:
            continue
    return ''


def active_slideshow_hwnd(source=None) -> int:
    """返回当前活动 PPT 放映窗口句柄；优先匹配关联文稿，没有放映时返回 0。"""
    from app.presentation.com_window import slideshow_hwnd

    fallback = 0
    for _label, app in _running_apps():
        try:
            windows = app.SlideShowWindows
            for index in range(1, int(windows.Count) + 1):
                try:
                    window = windows(index)
                    hwnd = int(slideshow_hwnd(window) or 0)
                    if not hwnd:
                        continue
                    if _matches_source(window.Presentation, source):
                        return hwnd
                    if not fallback:
                        fallback = hwnd
                except Exception:
                    continue
        except Exception:
            continue
    return fallback


def describe_window(label, window):
    parts = []
    try:
        fullscreen = window.IsFullScreen
        if isinstance(fullscreen, (bool, int)):
            parts.append('全屏放映' if fullscreen else '窗口放映')
    except Exception:
        pass
    try:
        parts.append(f'第 {_slide_index(window.View)} 页')
        if label == 'PowerPoint' and int(window.View.State) == 2:
            parts.append('已暂停')
    except Exception:
        pass
    return f'{label}｜' + ' · '.join(parts) if parts else str(label)


def advance(source=None) -> bool:
    """让正在放映的演示前进一步；没有放映或全部调用失败时返回 False。

    与按一次翻页键等价，会依次触发页内动画。存在多个放映窗口时逐一推进。
    """
    _label, views = _active_views(source)
    if not views:
        return False

    advanced = False
    for view in views:
        try:
            try:
                before_slide = _slide_index(view)
            except Exception:
                before_slide = None
            was_before_auto = (_click_index(view) == -1)
            view.Next()
            if was_before_auto and before_slide is not None:
                try:
                    still_same_slide = (_slide_index(view) == before_slide)
                except Exception:
                    still_same_slide = False
                if still_same_slide and _click_index(view) == 0:
                    view.Next()
            advanced = True
        except Exception as e:
            print(f'[放映] COM 翻页失败：{e}')
    return advanced


class SlideshowWatcher(QObject):
    """订阅演示软件的放映事件，把换页与页内点击动画通知转成 Qt 信号。

    COM 事件要在有消息泵的线程上派发，这里用定时器在 GUI 线程调用
    PumpWaitingMessages；仅在启用期间占用该定时器。
    """

    slide_changed = Signal(int)
    click_changed = Signal(int, int)
    show_began = Signal()
    show_ended = Signal()
    show_checked = Signal()

    PUMP_INTERVAL_MS = 120
    RETRY_INTERVAL_MS = 1200
    CLICK_PROBE_DELAY_MS = 35
    END_PROBE_DELAY_MS = 40

    # 每隔若干次消息泵探测一次连接存活与放映状态变化，约合 0.6 秒
    PROBE_EVERY = 5

    def __init__(self, parent=None):
        super().__init__(parent)
        self._connection = None
        self._app = None
        self._provider = ''
        self._preferred_provider = ''
        self.source_path = None
        self._resolved_source_path = None
        self._resolved_source_raw = None
        self._preferred_app = None
        self._had_show = False
        self._last_slide = None
        self._last_click = None
        self._click_base = 0
        self._pump_ticks = 0
        self._pump_timer = QTimer(self)
        self._pump_timer.setInterval(self.PUMP_INTERVAL_MS)
        self._pump_timer.timeout.connect(self._pump)
        self._retry_timer = QTimer(self)
        self._retry_timer.setInterval(self.RETRY_INTERVAL_MS)
        self._retry_timer.timeout.connect(self._try_attach)
        self._click_probe_timer = QTimer(self)
        self._click_probe_timer.setSingleShot(True)
        self._click_probe_timer.setInterval(self.CLICK_PROBE_DELAY_MS)
        self._click_probe_timer.timeout.connect(self._sync_position)
        self._end_probe_timer = QTimer(self)
        self._end_probe_timer.setSingleShot(True)
        self._end_probe_timer.setInterval(self.END_PROBE_DELAY_MS)
        self._end_probe_timer.timeout.connect(self._confirm_show_ended)

    def start(self, source=None, application=None, provider=''):
        """开始订阅；演示软件未运行时会定期重试。"""
        provider = str(provider or '')
        if (source != self.source_path or application is not self._preferred_app
                or provider != self._preferred_provider):
            self.stop()
            self.source_path = source
            self._resolved_source_raw = None
            self._resolved_source_path = None
            self._preferred_app = application
            self._preferred_provider = provider
        if self._app is not None:
            return
        if not self._try_attach():
            self._retry_timer.start()

    def stop(self):
        """停止订阅并释放连接。"""
        self._retry_timer.stop()
        self._pump_timer.stop()
        self._click_probe_timer.stop()
        self._end_probe_timer.stop()
        self._release()
        self._preferred_app = None
        self._preferred_provider = ''
        self._provider = ''
        self._had_show = False
        self._last_slide = None
        self._last_click = None
        self._click_base = 0

    def _release(self):
        """断开事件接收器，避免演示软件继续持有回调引用。"""
        if self._connection is not None:
            try:
                self._connection.close()
            except Exception:
                pass
        self._connection = None
        self._app = None

    def _try_attach(self) -> bool:
        def candidates():
            if self._preferred_app is not None:
                yield (self._preferred_provider or '当前放映'), self._preferred_app
            yield from _running_apps()
        for label, app in candidates():
            if not _contains_source(app, self.source_path):
                continue
            try:
                # 只在已初始化 COM 的订阅入口加载，避免改变主线程的初始化顺序。
                import win32com.client
                self._connection = win32com.client.WithEvents(app, _make_handler(self))
            except Exception:
                # 部分 WPS / Office 环境未注册事件类型库时退化为轮询模式，避免完全失去放映跟踪与退出检测。
                self._connection = None
            self._app = app
            self._provider = _detect_provider(label, app)
            state, window = self._probe_show()
            self._had_show = (state == 'active') or (state == 'busy' and self._preferred_app is not None)
            self._initialize_position(window if state == 'active' else None)
            self._pump_ticks = 0
            self._retry_timer.stop()
            self._pump_timer.start()
            if self._had_show and self._preferred_app is None:
                self._emit_initial_position()
            return True
        return False

    def _initialize_position(self, window):
        """在发出开始信号前记录首帧位置，避免先触发位置回调。"""
        self._click_base = 0
        self._last_slide = self._last_click = None
        pos = self._read_window_position(window) if window is not None else None
        if pos is not None:
            page, raw_click = pos
            self._last_slide = page
            self._last_click = self._normalize_click(
                page, raw_click, slide_changed=True, prev_slide=None)

    def _emit_initial_position(self):
        self.show_began.emit()
        if self._last_slide is not None:
            self.slide_changed.emit(self._last_slide)
            if self._last_click is not None and self._last_click != 0:
                self.click_changed.emit(self._last_slide, self._last_click)

    def _detach(self):
        """丢弃失效连接并回到重试状态。"""
        had_show = self._had_show
        self._pump_timer.stop()
        self._click_probe_timer.stop()
        self._end_probe_timer.stop()
        self._release()
        self._provider = ''
        self._had_show = False
        self._last_slide = None
        self._last_click = None
        self._click_base = 0
        self._retry_timer.start()
        if had_show:
            self.show_ended.emit()

    def _alive(self) -> bool:
        """探测演示软件是否仍在运行。"""
        if self._app is None:
            return False
        return _contains_source(self._app, self.source_path)

    def _target_source_path(self) -> Path | None:
        if not self.source_path:
            self._resolved_source_raw = None
            self._resolved_source_path = None
            return None
        if self.source_path != self._resolved_source_raw:
            self._resolved_source_raw = self.source_path
            try:
                self._resolved_source_path = Path(self.source_path).resolve()
            except Exception:
                self._resolved_source_path = None
        return self._resolved_source_path

    def _probe_show(self) -> tuple[str, object | None]:
        """探测关联文稿的放映窗口状态，区分正常存在、COM 暂时忙碌与已退出。"""
        if self._app is None:
            return 'none', None
        saw_busy = False
        try:
            windows = self._app.SlideShowWindows
            count = int(windows.Count)
        except Exception as exc:
            return ('busy', None) if _is_com_busy(exc) else ('none', None)
        target_path = self._target_source_path() if self.source_path else None
        for index in range(1, count + 1):
            try:
                try:
                    window = windows.Item(index)
                except Exception as exc:
                    if _is_com_busy(exc):
                        saw_busy = True
                        continue
                    window = windows(index)
                presentation = window.Presentation
                if not self.source_path:
                    return 'active', window
                full_name = str(presentation.FullName)
            except Exception as exc:
                if _is_com_busy(exc):
                    saw_busy = True
                continue
            try:
                if target_path is not None and Path(full_name).resolve() == target_path:
                    return 'active', window
            except Exception:
                continue
        return ('busy', None) if saw_busy else ('none', None)

    def _matching_window(self):
        state, window = self._probe_show()
        return window if state == 'active' else None

    def _read_window_position(self, window=None) -> tuple[int, int | None] | None:
        if window is None:
            window = self._matching_window()
        if window is None:
            return None
        try:
            view = window.View
            return _slide_index(view), _click_index(view)
        except Exception:
            return None

    def _normalize_click(
        self,
        page: int,
        raw_click: int | None,
        *,
        slide_changed: bool,
        prev_slide: int | None,
    ) -> int | None:
        if raw_click is None:
            return None
        if self._provider == 'WPS 演示':
            if raw_click < 0:
                return raw_click
            if slide_changed:
                if prev_slide is None or page > prev_slide:
                    self._click_base = raw_click
                elif raw_click < self._click_base:
                    self._click_base = raw_click
            elif raw_click < self._click_base:
                self._click_base = raw_click
            return max(0, raw_click - self._click_base)
        self._click_base = 0
        return raw_click if raw_click >= -1 else None

    def _record_position(self, page: int, raw_click: int | None):
        prev_slide = self._last_slide
        prev_click = self._last_click
        slide_changed = (page != prev_slide)
        click = self._normalize_click(
            page, raw_click, slide_changed=slide_changed, prev_slide=prev_slide
        )
        self._last_slide = page
        self._last_click = click
        if slide_changed:
            self.slide_changed.emit(page)
            if click is not None and click != 0:
                self.click_changed.emit(page, click)
        elif click is not None and (
            (prev_click is not None and click != prev_click)
            or (prev_click is None and click != 0)
        ):
            self.click_changed.emit(page, click)

    def _handle_view_event(self, view, *, schedule_probe: bool = False):
        try:
            page = _slide_index(view)
        except Exception:
            page = None
        if page is not None:
            self._record_position(page, _click_index(view))
        if schedule_probe and self._app is not None:
            self._click_probe_timer.start(self.CLICK_PROBE_DELAY_MS)

    def _sync_position(self, window=None):
        pos = self._read_window_position(window)
        if pos is None:
            return
        self._record_position(pos[0], pos[1])

    def current_slide(self) -> int | None:
        """读取当前已连接放映窗口所在的幻灯片页码。"""
        pos = self._read_window_position()
        return pos[0] if pos is not None else None

    def current_click(self) -> int | None:
        """读取当前已连接放映窗口已推进的页内点击动画序号（-1 表示页首自动动画已退回未放映）。"""
        pos = self._read_window_position()
        if pos is None or pos[1] is None:
            return None
        page, raw_click = pos
        if self._provider == 'WPS 演示':
            if raw_click < 0:
                return raw_click
            if self._last_slide == page:
                return max(0, raw_click - self._click_base)
            return 0
        return raw_click if raw_click >= -1 else None

    def last_click_for(self, page: int) -> int | None:
        """返回监听器已缓存的该页点击序号（不额外发起 COM 调用）。"""
        if self._last_slide == int(page) and isinstance(self._last_click, int):
            return self._last_click
        return None

    def _handle_show_end_event(self):
        """处理演示软件派发的 OnSlideShowEnd 事件。

        PowerPoint 在移除 SlideShowWindow 之前就会同步派发 OnSlideShowEnd：
        此时 SlideShowWindows.Count 仍可能为 1（而 window.Presentation 已失效），
        且在事件回调栈内直接核验 is_active() 或关闭 COM 存在状态不一致与重入风险。
        这里始终保留 _had_show 并安排短延迟复查，待事件返回后确认放映已退出再发信号。
        """
        self._click_probe_timer.stop()
        self._last_slide = None
        self._last_click = None
        self._click_base = 0
        if not self._had_show:
            return
        self._end_probe_timer.start(self.END_PROBE_DELAY_MS)

    def _emit_show_ended(self):
        self._click_probe_timer.stop()
        self._end_probe_timer.stop()
        self._had_show = False
        self._last_slide = None
        self._last_click = None
        self._click_base = 0
        self.show_ended.emit()

    def _confirm_show_ended(self):
        if not self._had_show:
            return
        state, _window = self._probe_show()
        if state == 'active':
            return
        if state == 'busy':
            self._end_probe_timer.start(self.END_PROBE_DELAY_MS)
            return
        self._emit_show_ended()

    def _pump(self):
        """派发挂起的 COM 事件，持续对齐页内点击进度，并定期确认连接仍然有效。

        演示软件退出时 PumpWaitingMessages 不会报错，只能主动探测，
        否则重开演示软件后无法重新订阅。
        """
        try:
            import pythoncom
            pythoncom.PumpWaitingMessages()
        except Exception:
            self._detach()
            return

        if self._end_probe_timer.isActive():
            return

        self._pump_ticks += 1
        should_check = self._pump_ticks >= self.PROBE_EVERY
        if should_check:
            self._pump_ticks = 0

        if self._had_show:
            state, window = self._probe_show()
            if state == 'none':
                self._emit_show_ended()
                return
            if state == 'busy':
                return
            self._sync_position(window)
            if should_check:
                self.show_checked.emit()
            return

        if not should_check:
            return

        # WPS 有时不发送开始/换页/点击/退出事件，复用现有连接探测补齐通知。
        state, window = self._probe_show()
        if state == 'busy':
            return
        if state == 'active':
            self._had_show = True
            self._initialize_position(window)
            self._emit_initial_position()
            self.show_checked.emit()
            return
        if not self._alive():
            self._detach()


def _make_handler(watcher):
    """生成绑定到指定监听器的事件处理类。"""

    class _Handler:
        def OnSlideShowBegin(self, Wn):
            if _matches_source(Wn.Presentation, watcher.source_path):
                already = watcher._had_show
                watcher._end_probe_timer.stop()
                watcher._had_show = True
                watcher._last_slide = watcher._last_click = None
                watcher._click_base = 0
                if not already:
                    watcher.show_began.emit()

        def _forward_position_event(self, Wn):
            try:
                if _matches_source(Wn.Presentation, watcher.source_path):
                    # PowerPoint 的点击事件可早于索引更新，立即读取并安排短延迟复查。
                    watcher._handle_view_event(Wn.View, schedule_probe=True)
            except Exception:
                pass

        def OnSlideShowNextSlide(self, Wn):
            self._forward_position_event(Wn)

        def OnSlideShowNextClick(self, Wn, nEffect=None):
            self._forward_position_event(Wn)

        def OnSlideShowNextBuild(self, Wn):
            self._forward_position_event(Wn)

        def OnSlideShowOnNext(self, Wn):
            self._forward_position_event(Wn)

        def OnSlideShowOnPrevious(self, Wn):
            self._forward_position_event(Wn)

        def OnSlideShowEnd(self, Pres):
            if _matches_source(Pres, watcher.source_path):
                watcher._handle_show_end_event()

    return _Handler
