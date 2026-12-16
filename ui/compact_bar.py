"""放映时的轻量无焦点悬浮控制条与主窗口标题栏入口。

悬浮控制条在 Windows 下通过 WS_EX_NOACTIVATE 与 WM_MOUSEACTIVATE(MA_NOACTIVATE) 避免抢占
前台焦点，从而在单屏全屏放映 PowerPoint / WPS 时也不会触发放映失活暂停。
支持横向控制条、纵向侧边条与贴边迷你胶囊三种形态；仅拖动手柄可移动位置，状态区支持
点击快速跳页，讲稿区支持滚轮浏览与字号调节，低频配置收纳在无焦点“更多”菜单中。
"""

import ctypes
import math
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRegion,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QWidget,
)
from qfluentwidgets import (
    FluentIcon,
    ToolTip,
    ToolTipFilter,
    ToolTipPosition,
    isDarkTheme,
    qconfig,
    themeColor,
)
from qfluentwidgets.common.style_sheet import ThemeColor
from qframelesswindow.titlebar import TitleBarButton
from qframelesswindow.titlebar.title_bar_buttons import TitleBarButtonState
from shiboken6 import isValid

import resource_rc  # noqa: F401  确保独立加载悬浮控制条时 SVG 资源已注册
from ui import icons, theme

_GWL_EXSTYLE = -20
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_WM_SETCURSOR = 0x0020
_WM_MOUSEACTIVATE = 0x0021
_WM_LBUTTONDOWN = 0x0201
_WM_LBUTTONUP = 0x0202
_WM_LBUTTONDBLCLK = 0x0203
_WM_RBUTTONDOWN = 0x0204
_WM_RBUTTONUP = 0x0205
_WM_RBUTTONDBLCLK = 0x0206
_WM_MBUTTONDOWN = 0x0207
_WM_MBUTTONUP = 0x0208
_WM_MBUTTONDBLCLK = 0x0209
_WM_XBUTTONDOWN = 0x020B
_WM_XBUTTONUP = 0x020C
_WM_XBUTTONDBLCLK = 0x020D
_WM_CAPTURECHANGED = 0x0215
_WM_MOUSE_BUTTON_DOWN_MESSAGES = (
    _WM_LBUTTONDOWN,
    _WM_LBUTTONDBLCLK,
    _WM_RBUTTONDOWN,
    _WM_RBUTTONDBLCLK,
    _WM_MBUTTONDOWN,
    _WM_MBUTTONDBLCLK,
    _WM_XBUTTONDOWN,
    _WM_XBUTTONDBLCLK,
)
_WM_MOUSE_BUTTON_UP_MESSAGES = (
    _WM_LBUTTONUP,
    _WM_RBUTTONUP,
    _WM_MBUTTONUP,
    _WM_XBUTTONUP,
)
_MK_MOUSE_BUTTONS = 0x0001 | 0x0002 | 0x0010 | 0x0020 | 0x0040
_HTCLIENT = 1
_MA_NOACTIVATE = 3
_WDA_NONE = 0x00000000
_WDA_EXCLUDEFROMCAPTURE = 0x00000011
_SW_MINIMIZE = 6
_SW_SHOWMINNOACTIVE = 7
_MONITOR_DEFAULTTONEAREST = 2
_VK_LBUTTON = 0x01
_VK_RBUTTON = 0x02

_WIN32_CURSOR_IDS = {
    Qt.CursorShape.ArrowCursor: 32512,        # IDC_ARROW
    Qt.CursorShape.PointingHandCursor: 32649, # IDC_HAND
    Qt.CursorShape.SizeHorCursor: 32644,      # IDC_SIZEWE
    Qt.CursorShape.SizeVerCursor: 32645,      # IDC_SIZENS
    Qt.CursorShape.SizeFDiagCursor: 32642,    # IDC_SIZENWSE
    Qt.CursorShape.SizeBDiagCursor: 32643,    # IDC_SIZENESW
}
_WIN32_CURSOR_CACHE: dict[Qt.CursorShape, int] = {}

SCREEN_MODES = ('slideshow', 'main', 'remember')
SCREEN_MODE_LABELS = (
    ('slideshow', '跟随放映屏'),
    ('main', '留在主窗口屏'),
    ('remember', '记住拖动位置'),
)
ORIENTATIONS = ('horizontal', 'vertical')
FONT_SIZES = ('small', 'medium', 'large', 'xlarge')
FONT_SIZE_PX = {'small': 12, 'medium': 14, 'large': 16, 'xlarge': 19}
FONT_SIZE_LABELS = (('small', '小'), ('medium', '中'), ('large', '大'), ('xlarge', '特大'))


class _Win32Msg(ctypes.Structure):
    _fields_ = [
        ('hwnd', wintypes.HWND),
        ('message', wintypes.UINT),
        ('wParam', wintypes.WPARAM),
        ('lParam', wintypes.LPARAM),
        ('time', wintypes.DWORD),
        ('pt', wintypes.POINT),
    ]


class _MonitorInfoExW(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.DWORD),
        ('rcMonitor', wintypes.RECT),
        ('rcWork', wintypes.RECT),
        ('dwFlags', wintypes.DWORD),
        ('szDevice', wintypes.WCHAR * 32),
    ]


_WIN32_USER32 = None


def _win32_user32():
    global _WIN32_USER32
    if sys.platform != 'win32':
        return None
    if _WIN32_USER32 is None:
        user32 = ctypes.WinDLL('user32')
        user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, ctypes.c_uint,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HMONITOR
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MonitorInfoExW)]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        user32.GetCapture.argtypes = []
        user32.GetCapture.restype = wintypes.HWND
        user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        user32.LoadCursorW.restype = wintypes.HANDLE
        user32.SetCursor.argtypes = [wintypes.HANDLE]
        user32.SetCursor.restype = wintypes.HANDLE
        _WIN32_USER32 = user32
    return _WIN32_USER32


class _Win32CaptureReleaseTracker:
    """区分正常松开鼠标键触发的 ReleaseCapture 与外部抢占导致的捕获丢失。

    Qt 在 Windows 下处理 WM_*BUTTONUP 时，会先调用 ReleaseCapture()（同步派发
    lParam==0 的 WM_CAPTURECHANGED），随后才派发 Qt 的 MouseButtonRelease 事件。
    仅在非正常松键导致的捕获丢失时才应重置按下、拖拽或缩放状态。
    """

    def __init__(self):
        self._expecting_release = False

    def reset(self):
        self._expecting_release = False

    def observe(self, msg: _Win32Msg) -> bool:
        """观测原生消息；返回 True 表示发生意外捕获丢失，调用方应取消进行中的交互。"""
        message = int(msg.message)
        if message in _WM_MOUSE_BUTTON_DOWN_MESSAGES:
            self._expecting_release = False
            return False
        if message in _WM_MOUSE_BUTTON_UP_MESSAGES:
            if (int(msg.wParam) & _MK_MOUSE_BUTTONS) == 0:
                user32 = _win32_user32()
                hwnd = int(msg.hwnd or 0)
                self._expecting_release = bool(
                    user32 is not None and hwnd and int(user32.GetCapture() or 0) == hwnd
                )
            else:
                self._expecting_release = False
            return False
        if message == _WM_CAPTURECHANGED:
            expected = self._expecting_release and int(msg.lParam or 0) == 0
            self._expecting_release = False
            return not expected
        return False


def _set_win32_cursor(shape: Qt.CursorShape) -> bool:
    """按给定 Qt 光标形状直接应用 Win32 系统光标，避免无焦点窗体出现光标残留。"""
    idc = _WIN32_CURSOR_IDS.get(shape)
    if idc is None:
        return False
    user32 = _win32_user32()
    if user32 is None:
        return False
    handle = _WIN32_CURSOR_CACHE.get(shape)
    if not handle:
        handle = user32.LoadCursorW(None, ctypes.c_void_p(idc))
        if not handle:
            return False
        _WIN32_CURSOR_CACHE[shape] = handle
    user32.SetCursor(handle)
    return True


def apply_no_activate_topmost(hwnd: int) -> bool:
    """为窗口附加无焦点置顶扩展样式，防止点击时激活窗口。"""
    user32 = _win32_user32()
    if user32 is None or not hwnd:
        return False
    try:
        ex_style = user32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
        target = ex_style | _WS_EX_NOACTIVATE | _WS_EX_TOPMOST | _WS_EX_TOOLWINDOW
        if target != ex_style:
            user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, target)
        return bool(user32.SetWindowPos(
            hwnd, wintypes.HWND(-1), 0, 0, 0, 0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
        ))
    except Exception:
        return False


def raise_topmost_no_activate(hwnd: int) -> bool:
    """不抢焦点地将窗口重新置顶。"""
    user32 = _win32_user32()
    if user32 is None or not hwnd:
        return False
    try:
        return bool(user32.SetWindowPos(
            hwnd, wintypes.HWND(-1), 0, 0, 0, 0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE,
        ))
    except Exception:
        return False


def set_capture_excluded(hwnd: int, excluded: bool) -> bool:
    """设置窗口是否对录屏、屏幕共享及远程桌面隐藏。"""
    user32 = _win32_user32()
    if user32 is None or not hwnd:
        return False
    try:
        affinity = _WDA_EXCLUDEFROMCAPTURE if excluded else _WDA_NONE
        return bool(user32.SetWindowDisplayAffinity(hwnd, affinity))
    except Exception:
        return False


def minimize_window_preserve_focus(hwnd: int) -> bool:
    """最小化窗口：已在前台时让出焦点，在后台时不打扰当前前台窗口。"""
    user32 = _win32_user32()
    if user32 is None or not hwnd:
        return False
    try:
        cmd = _SW_MINIMIZE if user32.GetForegroundWindow() == hwnd else _SW_SHOWMINNOACTIVE
        user32.ShowWindow(hwnd, cmd)
        return bool(user32.IsIconic(hwnd))
    except Exception:
        return False


def _screen_physical_rect(screen) -> tuple[int, int, int, int]:
    """将 QScreen 的逻辑尺寸还原为与 Win32 MONITORINFO 一致的物理坐标矩形。"""
    geom = screen.geometry()
    dpr = max(0.25, float(screen.devicePixelRatio() or 1.0))
    left, top = geom.left(), geom.top()
    return left, top, left + round(geom.width() * dpr), top + round(geom.height() * dpr)


def match_screen_by_physical_rect(rect: tuple[int, int, int, int], screens=None):
    """按物理屏幕矩形匹配对应的 QScreen，兼容混合 DPI 多屏。"""
    candidates = list(QGuiApplication.screens() if screens is None else screens)
    if not candidates:
        return None
    left, top, right, bottom = rect
    for screen in candidates:
        sl, st, sr, sb = _screen_physical_rect(screen)
        if abs(sl - left) <= 2 and abs(st - top) <= 2 and abs(sr - right) <= 2 and abs(sb - bottom) <= 2:
            return screen
    cx = (left + right) // 2
    cy = (top + bottom) // 2
    for screen in candidates:
        sl, st, sr, sb = _screen_physical_rect(screen)
        if sl <= cx < sr and st <= cy < sb:
            return screen
    return None


def screen_for_hwnd(hwnd: int):
    """根据 Win32 窗口句柄定位其所在的 QScreen。"""
    user32 = _win32_user32()
    if user32 is None or not hwnd:
        return None
    try:
        hmon = user32.MonitorFromWindow(int(hwnd), _MONITOR_DEFAULTTONEAREST)
        if not hmon:
            return None
        info = _MonitorInfoExW()
        info.cbSize = ctypes.sizeof(_MonitorInfoExW)
        if not user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            return None
        rc = info.rcMonitor
        return match_screen_by_physical_rect((rc.left, rc.top, rc.right, rc.bottom))
    except Exception:
        return None


def resolve_target_screen(mode: str, *, slideshow_hwnd: int = 0,
                          reference_widget: QWidget | None = None,
                          saved: dict | None = None):
    """按多屏显示策略决定悬浮控制条的目标屏幕。"""
    policy = mode if mode in SCREEN_MODES else 'slideshow'
    ref_screen = reference_widget.screen() if reference_widget is not None else None
    primary = QGuiApplication.primaryScreen()

    if policy == 'remember' and isinstance(saved, dict):
        name = str(saved.get('screen') or '')
        if name:
            found = next((s for s in QGuiApplication.screens() if s.name() == name), None)
            if found is not None:
                return found
        return ref_screen or primary

    if policy == 'main':
        return ref_screen or primary

    if slideshow_hwnd:
        show_screen = screen_for_hwnd(slideshow_hwnd)
        if show_screen is not None:
            return show_screen
    return ref_screen or primary


@dataclass(frozen=True)
class CompactPlaybackState:
    """悬浮控制条展示所需的只读状态快照。"""

    ready: bool = False
    audio_ready: bool | None = None
    has_notes: bool = False
    busy: bool = False
    preparing: bool = False
    playing: bool = False
    following_show: bool = False
    countdown_remaining: int | None = None
    countdown_total: int = 0
    page: int = 0
    page_count: int = 0
    page_segment: int = 0
    page_segment_count: int = 0
    max_page_segments: int = 1
    can_play: bool = False
    can_prev: bool = False
    can_next: bool = False
    can_replay: bool = False
    script_text: str = ''
    following_texts: tuple[str, ...] = ()
    page_entries: tuple[tuple[int, str], ...] = ()
    empty_text: str = '播放时显示当前讲稿'

    @property
    def has_audio(self) -> bool:
        if self.audio_ready is not None:
            return bool(self.audio_ready)
        return bool(self.ready and (self.can_play or self.playing or self.page_segment_count > 0))


def _accent_tint() -> QColor:
    color = themeColor()
    return color.lighter(150) if isDarkTheme() else color


_ICON_PIXMAP_CACHE: dict[tuple, QPixmap] = {}
_ICON_CACHE_LIMIT = 96
_CARD_PIXMAP_CACHE: dict[tuple, QPixmap] = {}
_CARD_CACHE_LIMIT = 20
_CARD_CACHE_PAD = 12


def _draw_cached_icon(painter: QPainter, icon_obj, rect: QRectF, color_hex: str, dpr: float = 1.0):
    """按逻辑尺寸、颜色与缩放比缓存图标光栅图，避免每次重绘反复解析 SVG XML。"""
    dpr = max(1.0, float(dpr or 1.0))
    w = max(1.0, float(rect.width()))
    h = max(1.0, float(rect.height()))
    key = (type(icon_obj).__name__, str(icon_obj), round(w * 2), round(h * 2), str(color_hex), round(dpr * 4))
    pixmap = _ICON_PIXMAP_CACHE.get(key)
    if pixmap is None:
        if len(_ICON_PIXMAP_CACHE) >= _ICON_CACHE_LIMIT:
            _ICON_PIXMAP_CACHE.pop(next(iter(_ICON_PIXMAP_CACHE)))
        pw = max(1, math.ceil(w * dpr))
        ph = max(1, math.ceil(h * dpr))
        pixmap = QPixmap(pw, ph)
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        ip = QPainter(pixmap)
        ip.setRenderHint(QPainter.RenderHint.Antialiasing)
        ip.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        icon_obj.render(ip, QRectF(0.0, 0.0, w, h), fill=color_hex)
        ip.end()
        _ICON_PIXMAP_CACHE[key] = pixmap
    painter.drawPixmap(rect.topLeft(), pixmap)


def _tabular_font(base: QFont, *, pixel_size: float, weight: QFont.Weight) -> QFont:
    font = QFont(base)
    font.setPixelSize(max(1, round(pixel_size)))
    font.setWeight(weight)
    font.setFeature(theme.TABULAR_NUMBERS_TAG, 1)
    return font


def _shared_baseline(font: QFont, center_y: float, sample: str = '0') -> float:
    """以参考字形光学居中得到整行唯一基线，保证同行数字与符号严丝合缝。"""
    tbr = QFontMetricsF(font).tightBoundingRect(sample)
    return center_y - tbr.center().y()


def _paint_card_surface(painter: QPainter, rect: QRectF, radius: float, *, dark: bool):
    """绘制分层悬浮阴影、微光泽圆角卡片底面、顶部高光内沿与高对比度极细描边。"""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)

    shadow_layers = (
        ((0.0, 4.2), 3.4, 11 if not dark else 30),
        ((0.0, 2.4), 1.8, 10 if not dark else 24),
        ((0.0, 1.0), 0.7, 8 if not dark else 18),
        ((0.0, 0.0), 1.4, 5 if not dark else 14),
    )
    for (dx, dy), spread, alpha in shadow_layers:
        shadow_rect = rect.adjusted(-spread + dx, -spread + dy, spread + dx, spread + dy)
        painter.setBrush(QColor(0, 0, 0, alpha))
        painter.drawRoundedRect(shadow_rect, radius + spread, radius + spread)

    surface_grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    if dark:
        surface_grad.setColorAt(0.0, QColor(43, 44, 50, 248))
        surface_grad.setColorAt(1.0, QColor(30, 31, 36, 250))
    else:
        surface_grad.setColorAt(0.0, QColor(255, 255, 255, 252))
        surface_grad.setColorAt(1.0, QColor(246, 248, 252, 249))
    painter.setBrush(surface_grad)
    painter.drawRoundedRect(rect, radius, radius)

    spec_grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    if dark:
        spec_grad.setColorAt(0.0, QColor(255, 255, 255, 36))
        spec_grad.setColorAt(0.35, QColor(255, 255, 255, 12))
        spec_grad.setColorAt(1.0, QColor(255, 255, 255, 4))
    else:
        spec_grad.setColorAt(0.0, QColor(255, 255, 255, 235))
        spec_grad.setColorAt(0.45, QColor(255, 255, 255, 110))
        spec_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
    painter.setPen(QPen(spec_grad, 1.0))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0), max(1.0, radius - 1.0), max(1.0, radius - 1.0))

    border = QColor(255, 255, 255, 28) if dark else QColor(15, 23, 42, 22)
    painter.setPen(QPen(border, 1.0))
    painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), max(1.0, radius - 0.5), max(1.0, radius - 0.5))
    painter.restore()


def _paint_floating_card(painter: QPainter, rect: QRectF, radius: float, *, dark: bool,
                         dpr: float = 1.0, cached: bool = True):
    """绘制悬浮卡片底面，默认走按尺寸/圆角/主题缓存的高分屏位图以实现低开销快速贴图。"""
    if not cached or rect.width() <= 0 or rect.height() <= 0:
        _paint_card_surface(painter, rect, radius, dark=dark)
        return
    dpr = max(1.0, float(dpr or 1.0))
    w = max(1, round(rect.width()))
    h = max(1, round(rect.height()))
    key = (w, h, round(radius * 2), bool(dark), round(dpr * 4))
    pixmap = _CARD_PIXMAP_CACHE.get(key)
    if pixmap is None:
        if len(_CARD_PIXMAP_CACHE) >= _CARD_CACHE_LIMIT:
            _CARD_PIXMAP_CACHE.pop(next(iter(_CARD_PIXMAP_CACHE)))
        pad = _CARD_CACHE_PAD
        pw = max(1, math.ceil((w + pad * 2) * dpr))
        ph = max(1, math.ceil((h + pad * 2) * dpr))
        pixmap = QPixmap(pw, ph)
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        cp = QPainter(pixmap)
        _paint_card_surface(cp, QRectF(float(pad), float(pad), float(w), float(h)), radius, dark=dark)
        cp.end()
        _CARD_PIXMAP_CACHE[key] = pixmap
    painter.drawPixmap(QPointF(rect.left() - _CARD_CACHE_PAD, rect.top() - _CARD_CACHE_PAD), pixmap)


class _TitleButtonToolTipFilter(ToolTipFilter):
    """标题栏按钮提示：按钮禁用时同样在下方显示禁用原因提示，并声明接管禁用态提示以免全局管理器重复弹出。"""

    handles_disabled_tooltips = True

    def _canShowToolTip(self) -> bool:
        parent = self.parent()
        return bool(parent is not None and parent.isVisible() and parent.toolTip())


class CompactModeTitleButton(TitleBarButton):
    """主窗口标题栏中的悬浮控制条入口按钮，融入原生标题栏按钮排布。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(46, 32)
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
        self.setToolTip('切换为悬浮控制条')
        self.setAccessibleName('切换为悬浮控制条')
        self.installEventFilter(_TitleButtonToolTipFilter(self, showDelay=300, position=ToolTipPosition.BOTTOM))
        qconfig.themeChanged.connect(self.update)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.EnabledChange:
            if not self.isEnabled():
                self._state = TitleBarButtonState.NORMAL
            self.update()

    def _title_colors(self):
        dark = isDarkTheme()
        if not self.isEnabled():
            fg = QColor(255, 255, 255, 78) if dark else QColor(0, 0, 0, 72)
            return fg, QColor(0, 0, 0, 0)
        fg = QColor('#f3f3f3' if dark else '#1a1a1a')
        if self._state == TitleBarButtonState.PRESSED:
            bg = QColor(255, 255, 255, 34) if dark else QColor(0, 0, 0, 28)
        elif self._state == TitleBarButtonState.HOVER:
            bg = QColor(255, 255, 255, 18) if dark else QColor(0, 0, 0, 14)
        else:
            bg = QColor(0, 0, 0, 0)
        return fg, bg

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fg, bg = self._title_colors()
        if bg.alpha() > 0:
            painter.fillRect(self.rect(), bg)

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        frame = QRectF(cx - 6.0, cy - 4.75, 12.0, 9.5)
        pen = QPen(fg, 1.05)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(frame, 2.0, 2.0)

        pill = QRectF(cx - 3.0, cy - 2.45, 6.0, 2.1)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fg)
        painter.drawRoundedRect(pill, 1.05, 1.05)


class _CompactToolTipFilter(ToolTipFilter):
    """悬浮控制条专用提示：独立顶层无焦点置顶，避免在透明父窗下触发原生子窗口提升，并兼容禁用按钮提示。"""

    handles_disabled_tooltips = True

    def __init__(self, parent: QWidget, owner: CompactFloatingBar, showDelay=420):
        super().__init__(parent, showDelay=showDelay, position=ToolTipPosition.BOTTOM)
        self._owner = owner
        owner._register_tooltip_filter(self)

    def _canShowToolTip(self) -> bool:
        parent = self.parent()
        return bool(parent is not None and isValid(parent) and parent.isWidgetType() and parent.toolTip())

    def _createToolTip(self):
        # 必须以 parent=None 创建顶层 ToolTip：若把透明顶层窗口 CompactFloatingBar 设为父控件，
        # 调用 winId() 会导致所有同级子控件（含缩放热区）被 Qt 提升为原生子 HWND，引发边缘框线偏移。
        tip = ToolTip(self.parent().toolTip(), None)
        tip.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, True)
        tip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._owner._track_tooltip_widget(tip)
        return tip

    def eventFilter(self, obj: QObject, e: QEvent) -> bool:
        kind = e.type()
        if kind == QEvent.Type.ToolTip:
            parent = self.parent()
            if (parent is not None and isValid(parent) and not parent.isEnabled()
                    and self._canShowToolTip()):
                if self._tooltip is None or not isValid(self._tooltip):
                    self._tooltip = self._createToolTip()
                self._tooltip.setDuration(2500)
                self.showToolTip(force=True)
            return True
        if kind == QEvent.Type.Enter:
            self.isEnter = True
            parent = self.parent()
            if self._canShowToolTip():
                if self._tooltip is None or not isValid(self._tooltip):
                    self._tooltip = self._createToolTip()
                duration = parent.toolTipDuration() if parent.toolTipDuration() > 0 else -1
                self._tooltip.setDuration(duration)
                self.timer.start(self._tooltipDelay)
            return False
        if kind in (QEvent.Type.Hide, QEvent.Type.Leave, QEvent.Type.MouseButtonPress):
            self.hideToolTip()
            return False
        return super().eventFilter(obj, e)

    def hideToolTip(self):
        self.isEnter = False
        self.timer.stop()
        if self._tooltip is not None and isValid(self._tooltip):
            self._tooltip.hide()

    def dispose(self):
        self.hideToolTip()
        tip = self._tooltip
        self._tooltip = None
        if tip is not None and isValid(tip):
            tip.close()
            tip.deleteLater()

    def showToolTip(self, *, force: bool = False):
        already_visible = bool(
            self._tooltip is not None and isValid(self._tooltip) and self._tooltip.isVisible()
        )
        if ((not force and not self.isEnter and not already_visible)
                or not self._owner.isVisible()
                or self._owner.is_dragging() or self._owner.is_resizing()
                or self._owner.has_open_popup()):
            return
        if self._owner.orientation == 'vertical':
            avoid_script = self._owner._effective_show_script()
            want_right = (not self._owner.opens_rightward()) if avoid_script else self._owner.opens_rightward()
            if avoid_script:
                ctrl_tl = self._owner.control_global_top_left()
                screen = self._owner._screen_for_point(ctrl_tl)
                if screen is not None:
                    bounds = screen.availableGeometry()
                    ctrl_left = ctrl_tl.x()
                    ctrl_right = ctrl_left + self._owner._pill_widget.width()
                    if want_right and bounds.right() - ctrl_right < 96:
                        want_right = False
                    elif not want_right and ctrl_left - bounds.left() < 96:
                        want_right = True
            self.position = ToolTipPosition.RIGHT if want_right else ToolTipPosition.LEFT
        else:
            avoid_script = self._owner._effective_show_script()
            want_bottom = (not self._owner.opens_downward()) if avoid_script else self._owner.opens_downward()
            if avoid_script:
                ctrl_tl = self._owner.control_global_top_left()
                screen = self._owner._screen_for_point(ctrl_tl)
                if screen is not None:
                    bounds = screen.availableGeometry()
                    ctrl_top = ctrl_tl.y()
                    ctrl_bottom = ctrl_top + self._owner._pill_widget.height()
                    if not want_bottom and ctrl_top - bounds.top() < 42:
                        want_bottom = True
                    elif want_bottom and bounds.bottom() - ctrl_bottom < 42:
                        want_bottom = False
            self.position = ToolTipPosition.BOTTOM if want_bottom else ToolTipPosition.TOP
        parent = self.parent()
        if not self._canShowToolTip():
            return
        if self._tooltip is None or not isValid(self._tooltip):
            self._tooltip = self._createToolTip()
        self._owner.hide_tooltips(except_filter=self)
        self._tooltip.setText(parent.toolTip())
        self._tooltip.adjustPos(parent, self.position)
        hwnd = int(self._tooltip.winId())
        apply_no_activate_topmost(hwnd)
        set_capture_excluded(hwnd, self._owner.capture_excluded)
        self._tooltip.show()
        raise_topmost_no_activate(hwnd)


class _NoFocusCircleButton(QAbstractButton):
    """悬浮控制条内所有圆形按钮的公共基类，响应即时且点击绝不抢占焦点。"""

    def __init__(self, size: int, owner: CompactFloatingBar, parent=None):
        super().__init__(parent)
        self._owner = owner
        self._hovered = False
        self.setFixedSize(size, size)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.installEventFilter(_CompactToolTipFilter(self, owner))
        qconfig.themeChanged.connect(self.update)
        qconfig.themeColorChanged.connect(self.update)

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def clear_hover(self):
        if self._hovered:
            self._hovered = False
            self.update()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.EnabledChange:
            self.setCursor(
                Qt.CursorShape.PointingHandCursor if self.isEnabled() else Qt.CursorShape.ArrowCursor
            )
            self.update()


def _rounded_play_path(size: float) -> QPainterPath:
    """构造视觉居中的圆角实心播放三角形路径（以原点为中心）。"""
    r = size * 0.5
    p1 = QPointF(-r * 0.66, -r * 0.86)
    p2 = QPointF(r * 0.92, 0.0)
    p3 = QPointF(-r * 0.66, r * 0.86)
    pts = (p1, p2, p3)
    cr = size * 0.16

    def towards(a: QPointF, b: QPointF, dist: float) -> QPointF:
        dx, dy = b.x() - a.x(), b.y() - a.y()
        length = max(1e-4, math.hypot(dx, dy))
        t = min(0.35, dist / length)
        return QPointF(a.x() + dx * t, a.y() + dy * t)

    path = QPainterPath()
    for i in range(3):
        prev_pt = pts[(i - 1) % 3]
        curr_pt = pts[i]
        next_pt = pts[(i + 1) % 3]
        start_pt = towards(curr_pt, prev_pt, cr)
        end_pt = towards(curr_pt, next_pt, cr)
        if i == 0:
            path.moveTo(start_pt)
        else:
            path.lineTo(start_pt)
        path.quadTo(curr_pt, end_pt)
    path.closeSubpath()
    return path


class _CompactPlayButton(_NoFocusCircleButton):
    """主题色圆形主播放/停止按钮：柔和光泽表面，准备放映时在环内显示旋转加载弧线。"""

    def __init__(self, owner: CompactFloatingBar, parent=None):
        super().__init__(34, owner, parent)
        self._playing = False
        self._preparing = False
        self._mini = False
        self.setToolTip('播放')
        self.setAccessibleName('播放')

    def set_mini(self, mini: bool):
        mini = bool(mini)
        if mini == self._mini:
            return
        self._mini = mini
        size = 26 if mini else 34
        self.setFixedSize(size, size)
        self.update()

    def set_playing(self, playing: bool, *, has_audio: bool = True, preparing: bool = False):
        playing = bool(playing)
        preparing = bool(preparing)
        name = '停止' if playing else ('播放' if has_audio else '尚未生成配音')
        tip = '正在准备 PPT 放映，点击取消' if preparing else name
        changed = (playing != self._playing or preparing != self._preparing)
        self._playing = playing
        self._preparing = preparing
        if self.toolTip() != tip:
            self.setToolTip(tip)
        if self.accessibleName() != name:
            self.setAccessibleName(name)
        if changed:
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = isDarkTheme()
        inset = 1.0 if self._mini else 1.2
        rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)

        if self.isEnabled():
            if self.isDown():
                base = ThemeColor.DARK_2.color()
            elif self._hovered:
                base = ThemeColor.DARK_1.color()
            else:
                base = themeColor()

            grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            grad.setColorAt(0.0, base.lighter(108))
            grad.setColorAt(0.55, base)
            grad.setColorAt(1.0, base.darker(106))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(grad)
            painter.drawEllipse(rect)

            rim = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            rim.setColorAt(0.0, QColor(255, 255, 255, 72 if not dark else 58))
            rim.setColorAt(0.5, QColor(255, 255, 255, 0))
            painter.setPen(QPen(rim, 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(rect.adjusted(0.6, 0.6, -0.6, -0.6))
        else:
            fill = QColor(255, 255, 255, 22) if dark else QColor(0, 0, 0, 20)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawEllipse(rect)

        if self._preparing:
            phase = self._owner.pulse_phase()
            arc_rect = rect.adjusted(2.2, 2.2, -2.2, -2.2)
            arc_color = QColor(255, 255, 255, 225) if self.isEnabled() else QColor(_accent_tint())
            if not self.isEnabled():
                arc_color.setAlpha(210)
            arc_pen = QPen(arc_color, 1.8)
            arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(arc_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            start_deg = -phase * 360.0 * 1.4
            painter.drawArc(arc_rect, round(start_deg * 16), round(115 * 16))

        cx, cy = self.width() / 2.0, self.height() / 2.0
        icon_color = QColor('#ffffff') if (self.isEnabled() or dark) else QColor('#202020')
        if not self.isEnabled():
            painter.setOpacity(0.42)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(icon_color)

        if self._playing:
            side = 7.4 if self._mini else 9.6
            if self._preparing:
                side *= 0.86
            rx = 1.7 if self._mini else 2.2
            painter.drawRoundedRect(QRectF(cx - side / 2.0, cy - side / 2.0, side, side), rx, rx)
        else:
            size = 9.6 if self._mini else 12.2
            painter.save()
            painter.translate(cx + (0.45 if self._mini else 0.65), cy)
            painter.drawPath(_rounded_play_path(size))
            painter.restore()


class _CompactStepButton(_NoFocusCircleButton):
    """上一页 / 下一页步进圆按钮：横向显示左右箭头，纵向旋转为上下箭头。"""

    def __init__(self, *, backward: bool, owner: CompactFloatingBar, parent=None):
        super().__init__(28, owner, parent)
        self._backward = backward
        self._vertical = False
        self._mini = False
        label = '上一页' if backward else '下一页'
        self.setToolTip(label)
        self.setAccessibleName(label)

    def set_vertical(self, vertical: bool):
        vertical = bool(vertical)
        if vertical != self._vertical:
            self._vertical = vertical
            self.update()

    def set_mini(self, mini: bool):
        mini = bool(mini)
        if mini == self._mini:
            return
        self._mini = mini
        size = 22 if mini else 28
        self.setFixedSize(size, size)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = isDarkTheme()

        if self.isEnabled() and (self._hovered or self.isDown()):
            if self.isDown():
                bg = QColor(255, 255, 255, 34) if dark else QColor(15, 23, 42, 24)
            else:
                bg = QColor(255, 255, 255, 22) if dark else QColor(15, 23, 42, 14)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawEllipse(QRectF(self.rect()).adjusted(0.6, 0.6, -0.6, -0.6))

        if not self.isEnabled():
            painter.setOpacity(0.32)

        size = 9.5 if self._mini else 11.0
        cx, cy = self.width() / 2.0, self.height() / 2.0
        icon_rect = QRectF(-size / 2.0, -size / 2.0, size, size)
        painter.save()
        painter.translate(cx, cy)
        if self._vertical:
            painter.rotate(-90.0 if self._backward else 90.0)
        elif self._backward:
            painter.scale(-1.0, 1.0)
        color = '#f0f0f0' if dark else '#2b2b2b'
        _draw_cached_icon(painter, FluentIcon.CHEVRON_RIGHT, icon_rect, color, self.devicePixelRatioF())
        painter.restore()


class _CompactToolButton(_NoFocusCircleButton):
    """工具图标按钮（重播、提词、更多、返回主窗口），采用缓存图标绘制，响应利落。"""

    def __init__(self, icon, tooltip: str, owner: CompactFloatingBar, *,
                 checked_icon=None, checkable: bool = False, icon_size: float = 13.5,
                 parent=None):
        super().__init__(28, owner, parent)
        self._icon = icon
        self._checked_icon = checked_icon or icon
        self._icon_size = icon_size
        self._active_highlight = False
        self.setCheckable(checkable)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)

    def set_active_highlight(self, active: bool):
        active = bool(active)
        if active != self._active_highlight:
            self._active_highlight = active
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = isDarkTheme()
        accent = _accent_tint()
        highlighted = (self.isCheckable() and self.isChecked()) or self._active_highlight

        if self.isEnabled():
            bg = None
            if highlighted:
                bg = QColor(accent)
                bg.setAlpha(60 if self._hovered else (42 if dark else 24))
            elif self.isDown():
                bg = QColor(255, 255, 255, 34) if dark else QColor(15, 23, 42, 24)
            elif self._hovered:
                bg = QColor(255, 255, 255, 22) if dark else QColor(15, 23, 42, 14)
            if bg is not None:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(bg)
                painter.drawEllipse(QRectF(self.rect()).adjusted(0.6, 0.6, -0.6, -0.6))
        else:
            painter.setOpacity(0.32)

        fg_color = accent.name() if (highlighted and self.isEnabled()) else ('#e6e6e6' if dark else '#333333')
        icon_obj = self._checked_icon if (self.isCheckable() and self.isChecked()) else self._icon
        size = self._icon_size
        rect = QRectF((self.width() - size) / 2.0, (self.height() - size) / 2.0, size, size)
        _draw_cached_icon(painter, icon_obj, rect, fg_color, self.devicePixelRatioF())


class _CompactGrip(QWidget):
    """专属 6 点拖动手柄：仅此区域响应左键拖动，双击可收起/展开迷你胶囊。"""

    def __init__(self, owner: CompactFloatingBar, parent=None):
        super().__init__(parent)
        self._owner = owner
        self._vertical = False
        self._minimized = False
        self._hovered = False
        self._pressed = False
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setAccessibleName('拖动位置')
        self.installEventFilter(_CompactToolTipFilter(self, owner))
        self._update_geometry_and_tip()
        qconfig.themeChanged.connect(self.update)
        qconfig.themeColorChanged.connect(self.update)

    def set_layout_mode(self, *, vertical: bool, minimized: bool):
        vertical = bool(vertical)
        minimized = bool(minimized)
        if vertical == self._vertical and minimized == self._minimized:
            return
        self._vertical = vertical
        self._minimized = minimized
        self._update_geometry_and_tip()
        self.update()

    def _update_geometry_and_tip(self):
        if self._vertical:
            self.setFixedSize(30 if self._minimized else 36, 16 if self._minimized else 20)
        else:
            self.setFixedSize(14 if self._minimized else 18, 24 if self._minimized else 34)
        tip = '拖动移动位置 · 双击展开' if self._minimized else '拖动移动位置 · 双击收起'
        self.setToolTip(tip)

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def reset_interaction(self):
        self._pressed = False
        self._hovered = False
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self._owner._begin_drag(event.globalPosition().toPoint())
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._pressed and (event.buttons() & Qt.MouseButton.LeftButton):
            self._owner._update_drag(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._pressed and event.button() == Qt.MouseButton.LeftButton:
            self._pressed = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self._owner._end_drag()
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self._owner._cancel_drag()
            self._owner.toggle_minimized_pill()
            self.update()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = isDarkTheme()

        if self._hovered or self._pressed:
            alpha = (30 if self._pressed else 18) if dark else (22 if self._pressed else 12)
            bg = QColor(255, 255, 255, alpha) if dark else QColor(15, 23, 42, alpha)
            pill_rect = QRectF(self.rect()).adjusted(2.0, 2.0, -2.0, -2.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(pill_rect, 6.0, 6.0)

        if self._pressed:
            color = QColor(_accent_tint())
            color.setAlpha(210 if dark else 190)
        else:
            alpha = (165 if self._hovered else 86) if dark else (145 if self._hovered else 72)
            color = QColor(255, 255, 255, alpha) if dark else QColor(15, 23, 42, alpha)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        dot_r = 1.1
        if self._vertical:
            for row in (-0.5, 0.5):
                y = cy + row * 4.4
                for col in (-1.0, 0.0, 1.0):
                    x = cx + col * 5.0
                    painter.drawEllipse(QPointF(x, y), dot_r, dot_r)
        else:
            for col in (-0.5, 0.5):
                x = cx + col * 4.4
                for row in (-1.0, 0.0, 1.0):
                    y = cy + row * 5.0
                    painter.drawEllipse(QPointF(x, y), dot_r, dot_r)


class _CompactStatusIndicator(QAbstractButton):
    """可点击的状态与页码指示：保持稳定宽度与固定格式不跳变，状态点清晰可读。"""

    _H_MIN_WIDTH = 56
    _H_HEIGHT = 32

    def __init__(self, owner: CompactFloatingBar, parent=None):
        super().__init__(parent)
        self._owner = owner
        self._state = CompactPlaybackState()
        self._vertical = False
        self._hovered = False
        self._popup_open = False
        self._max_horizontal_width = 122
        self.setFixedSize(78, self._H_HEIGHT)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAccessibleName('页码与快速跳页')
        self.installEventFilter(_CompactToolTipFilter(self, owner))
        self._sync_cursor()
        self._sync_horizontal_size()
        qconfig.themeChanged.connect(self.update)
        qconfig.themeColorChanged.connect(self.update)

    def clear_hover(self):
        if self._hovered:
            self._hovered = False
            self.update()

    def _can_jump(self) -> bool:
        return bool(self._state.ready and self._state.page_entries and not self._state.busy)

    def _sync_cursor(self):
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if self._can_jump() else Qt.CursorShape.ArrowCursor
        )

    def set_popup_open(self, opened: bool):
        opened = bool(opened)
        if opened != self._popup_open:
            self._popup_open = opened
            self.update()

    def set_max_horizontal_width(self, max_width: int):
        clamped = max(self._H_MIN_WIDTH, int(max_width))
        if clamped != self._max_horizontal_width:
            self._max_horizontal_width = clamped
            if not self._vertical:
                self._sync_horizontal_size()

    def set_vertical(self, vertical: bool):
        vertical = bool(vertical)
        if vertical == self._vertical:
            return
        self._vertical = vertical
        if vertical:
            self.setFixedSize(46, 38)
        else:
            self._sync_horizontal_size()
        self.update()

    def set_state(self, state: CompactPlaybackState):
        if state == self._state:
            return
        self._state = state
        self._sync_cursor()
        self._update_tooltip()
        if not self._vertical:
            self._sync_horizontal_size()
        self.update()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange and not self._vertical:
            self._sync_horizontal_size()
            self.update()

    def _horizontal_content(self):
        """构造横向模式绘制元素与稳定宽度模板，切换页码、段落或播放状态时不跳变。"""
        dark = isDarkTheme()
        state = self._state
        primary_ink = QColor('#f2f2f2' if dark else '#1f1f1f')
        muted_ink = QColor('#9a9a9a' if dark else '#767676')
        sep_ink = QColor('#7a7a7a' if dark else '#a4a4a4')
        idle_dot = QColor(255, 255, 255, 76) if dark else QColor(0, 0, 0, 56)
        accent = _accent_tint()

        num_bold = _tabular_font(self.font(), pixel_size=13, weight=QFont.Weight.DemiBold)
        num_normal = _tabular_font(self.font(), pixel_size=13, weight=QFont.Weight.Normal)
        sub_num = _tabular_font(self.font(), pixel_size=12, weight=QFont.Weight.Normal)
        label_font = _tabular_font(self.font(), pixel_size=12, weight=QFont.Weight.Normal)

        if state.countdown_remaining is not None:
            items = [
                ('text', f'{state.countdown_remaining}s', num_bold, accent),
                ('text', ' 倒计时', label_font, muted_ink),
            ]
            return {
                'dot_color': accent,
                'ref_font': num_bold,
                'sample': '0',
                'items': items,
                'measure_items': items,
                'chevron': False,
                'accent': accent,
                'muted': muted_ink,
            }

        if state.preparing:
            items = [('text', '准备中', label_font, primary_ink)]
            return {
                'dot_color': accent,
                'ref_font': label_font,
                'sample': '中',
                'items': items,
                'measure_items': items,
                'chevron': False,
                'accent': accent,
                'muted': muted_ink,
            }

        if state.ready and state.page > 0:
            page_count = max(1, state.page_count)
            p_sample = '8' * max(1, len(str(page_count)))
            live_green = QColor('#30b868' if dark else '#1f9d55')

            seg_count = max(0, state.page_segment_count)
            seg = max(1, state.page_segment) if seg_count > 0 else 0
            max_seg_count = max(1, seg_count, state.max_page_segments)
            s_sample = '8' * max(1, len(str(max_seg_count)))
            items = [
                ('text', str(state.page), num_bold, primary_ink),
                ('text', f'/{page_count}', num_normal, muted_ink),
            ]
            if seg_count > 0:
                items.extend([
                    ('mid_dot', '', sub_num, sep_ink),
                    ('text', f'{seg}/{seg_count}', sub_num, muted_ink),
                ])
            measure_items = [
                ('text', p_sample, num_bold, primary_ink),
                ('text', f'/{p_sample}', num_normal, muted_ink),
                ('mid_dot', '', sub_num, sep_ink),
                ('text', f'{s_sample}/{s_sample}', sub_num, muted_ink),
            ]
            dot_color = accent if state.playing else (live_green if state.following_show else idle_dot)
            return {
                'dot_color': dot_color,
                'ref_font': num_bold,
                'sample': '0',
                'items': items,
                'measure_items': measure_items,
                'chevron': self._can_jump(),
                'accent': accent,
                'muted': muted_ink,
            }

        placeholder = '未配音' if state.has_notes else '未导入'
        items = [('text', placeholder, label_font, muted_ink)]
        return {
            'dot_color': None,
            'ref_font': label_font,
            'sample': '中',
            'items': items,
            'measure_items': items,
            'chevron': False,
            'accent': accent,
            'muted': muted_ink,
        }

    def _measure_horizontal_width(self, spec: dict) -> int:
        x = 14.5 if spec['dot_color'] is not None else 6.5
        for kind, text, font, _color in spec['measure_items']:
            if kind == 'mid_dot':
                x += 10.0
            else:
                x += QFontMetricsF(font).horizontalAdvance(text)
        if spec['chevron']:
            x += 14.5
        else:
            x += 6.5
        return max(self._H_MIN_WIDTH, min(self._max_horizontal_width, math.ceil(x)))

    def _sync_horizontal_size(self):
        if self._vertical:
            return
        width = self._measure_horizontal_width(self._horizontal_content())
        if self.width() != width or self.height() != self._H_HEIGHT:
            self.setFixedSize(width, self._H_HEIGHT)
            if hasattr(self._owner, '_layout_pill_controls') and hasattr(self._owner, 'restore_button'):
                self._owner._layout_pill_controls()

    def _update_tooltip(self):
        state = self._state
        if state.countdown_remaining is not None:
            tip = f'倒计时 {state.countdown_remaining} 秒后开始朗读'
        elif state.preparing:
            tip = '正在准备 PPT 放映'
        elif state.ready and state.page > 0:
            if state.page_segment_count > 0:
                seg = max(1, state.page_segment)
                seg_count = max(1, state.page_segment_count)
                tip = f'第 {state.page}/{state.page_count} 页 · 本页第 {seg}/{seg_count} 段'
            else:
                tip = f'第 {state.page}/{state.page_count} 页 · 无讲稿'
            if state.following_show:
                tip += ' · 正在跟随放映'
            if state.page_entries:
                tip += ' · 点击快速跳页'
        elif state.has_notes:
            tip = '尚未生成配音'
        else:
            tip = '尚未导入讲稿'
        self.setToolTip(tip)

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if not self._can_jump():
            event.ignore()
            return
        super().mouseReleaseEvent(event)

    @staticmethod
    def _draw_aligned_runs(painter: QPainter, x: float, baseline: float, runs: list) -> float:
        for text, font, color in runs:
            painter.setFont(font)
            painter.setPen(color)
            painter.drawText(QPointF(x, baseline), text)
            x += QFontMetricsF(font).horizontalAdvance(text)
        return x

    @staticmethod
    def _runs_width(runs: list) -> float:
        return sum(QFontMetricsF(font).horizontalAdvance(text) for text, font, _ in runs)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        dark = isDarkTheme()

        if self._can_jump() and (self._hovered or self.isDown() or self._popup_open):
            if self._popup_open:
                bg = QColor(_accent_tint())
                bg.setAlpha(42 if dark else 24)
            elif self.isDown():
                bg = QColor(255, 255, 255, 32) if dark else QColor(15, 23, 42, 22)
            else:
                bg = QColor(255, 255, 255, 18) if dark else QColor(15, 23, 42, 12)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 1.0, -0.5, -1.0), 8.0, 8.0)

        if self._vertical:
            self._paint_vertical(painter)
        else:
            self._paint_horizontal(painter)

    def _paint_horizontal(self, painter: QPainter):
        spec = self._horizontal_content()
        cy = self.height() / 2.0
        baseline = _shared_baseline(spec['ref_font'], cy, spec['sample'])

        painter.save()
        painter.setClipRect(QRectF(self.rect()).adjusted(2.0, 0.0, -2.0, 0.0))

        if spec['dot_color'] is not None:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(spec['dot_color'])
            painter.drawEllipse(QPointF(8.5, cy), 2.5, 2.5)
            x = 14.5
        else:
            x = 6.5

        for kind, text, font, color in spec['items']:
            if kind == 'mid_dot':
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawEllipse(QPointF(x + 5.0, cy), 1.15, 1.15)
                x += 10.0
            else:
                painter.setFont(font)
                painter.setPen(color)
                painter.drawText(QPointF(x, baseline), text)
                x += QFontMetricsF(font).horizontalAdvance(text)

        if spec['chevron']:
            chev_x = self.width() - 8.5
            chev_color = spec['accent'] if self._popup_open else spec['muted']
            pen = QPen(chev_color, 1.28)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            if self._popup_open:
                painter.drawLine(QPointF(chev_x - 2.5, cy + 1.4), QPointF(chev_x, cy - 1.1))
                painter.drawLine(QPointF(chev_x, cy - 1.1), QPointF(chev_x + 2.5, cy + 1.4))
            else:
                painter.drawLine(QPointF(chev_x - 2.5, cy - 1.0), QPointF(chev_x, cy + 1.5))
                painter.drawLine(QPointF(chev_x, cy + 1.5), QPointF(chev_x + 2.5, cy - 1.0))

        painter.restore()

    def _paint_vertical(self, painter: QPainter):
        dark = isDarkTheme()
        state = self._state
        primary_ink = QColor('#f2f2f2' if dark else '#1f1f1f')
        muted_ink = QColor('#9a9a9a' if dark else '#767676')
        idle_dot = QColor(255, 255, 255, 76) if dark else QColor(0, 0, 0, 56)
        accent = _accent_tint()

        w = float(self.width())
        h = float(self.height())
        top_cy = h * 0.34
        bot_cy = h * 0.74

        def draw_centered(center_y: float, runs: list, ref_font: QFont, sample: str = '0',
                          *, dot_color=None):
            total_w = self._runs_width(runs) + (7.5 if dot_color is not None else 0.0)
            x = max(1.0, (w - total_w) / 2.0)
            if dot_color is not None:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(dot_color)
                painter.drawEllipse(QPointF(x + 2.5, center_y), 2.3, 2.3)
                x += 7.5
            baseline = _shared_baseline(ref_font, center_y, sample)
            self._draw_aligned_runs(painter, x, baseline, runs)

        if state.countdown_remaining is not None:
            top_font = _tabular_font(self.font(), pixel_size=13, weight=QFont.Weight.DemiBold)
            bot_font = _tabular_font(self.font(), pixel_size=10, weight=QFont.Weight.Normal)
            draw_centered(top_cy, [(f'{state.countdown_remaining}s', top_font, accent)], top_font, '0')
            draw_centered(bot_cy, [('倒计时', bot_font, muted_ink)], bot_font, '中')
            return

        if state.preparing:
            lbl = _tabular_font(self.font(), pixel_size=11, weight=QFont.Weight.Normal)
            draw_centered(h / 2.0, [('准备', lbl, primary_ink)], lbl, '中', dot_color=accent)
            return

        if state.ready and state.page > 0:
            top_bold = _tabular_font(self.font(), pixel_size=12, weight=QFont.Weight.DemiBold)
            top_norm = _tabular_font(self.font(), pixel_size=12, weight=QFont.Weight.Normal)
            bot_font = _tabular_font(self.font(), pixel_size=10, weight=QFont.Weight.Normal)
            live_green = QColor('#30b868' if dark else '#1f9d55')
            draw_centered(
                top_cy,
                [(str(state.page), top_bold, primary_ink), (f'/{state.page_count}', top_norm, muted_ink)],
                top_bold,
                '0',
                dot_color=accent if state.playing else (live_green if state.following_show else idle_dot),
            )
            if state.page_segment_count > 0:
                seg = max(1, state.page_segment)
                seg_count = max(1, state.page_segment_count)
                draw_centered(
                    bot_cy,
                    [(f'{seg}/{seg_count}段', bot_font, muted_ink)],
                    bot_font,
                    '0',
                )
            else:
                draw_centered(
                    bot_cy,
                    [('无讲稿', bot_font, muted_ink)],
                    bot_font,
                    '中',
                )
            return

        lbl = _tabular_font(self.font(), pixel_size=11, weight=QFont.Weight.Normal)
        placeholder = '未配音' if state.has_notes else '未导入'
        draw_centered(h / 2.0, [(placeholder, lbl, muted_ink)], lbl, '中')


class _MiniCapsuleButton(QAbstractButton):
    """迷你胶囊内的页码展示与一键展开按钮。"""

    def __init__(self, owner: CompactFloatingBar, parent=None):
        super().__init__(parent)
        self._owner = owner
        self._state = CompactPlaybackState()
        self._vertical = False
        self._hovered = False
        self.setFixedSize(62, 26)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip('展开完整悬浮控制条')
        self.setAccessibleName('展开悬浮控制条')
        self.installEventFilter(_CompactToolTipFilter(self, owner))
        qconfig.themeChanged.connect(self.update)
        qconfig.themeColorChanged.connect(self.update)

    def set_vertical(self, vertical: bool):
        vertical = bool(vertical)
        if vertical == self._vertical:
            return
        self._vertical = vertical
        self.setFixedSize(36, 36) if vertical else self.setFixedSize(62, 26)
        self.update()

    def set_state(self, state: CompactPlaybackState):
        if state != self._state:
            self._state = state
            self.update()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def clear_hover(self):
        if self._hovered:
            self._hovered = False
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        dark = isDarkTheme()
        accent = _accent_tint()

        if self._hovered or self.isDown():
            if self.isDown():
                bg = QColor(255, 255, 255, 32) if dark else QColor(15, 23, 42, 22)
            else:
                bg = QColor(255, 255, 255, 18) if dark else QColor(15, 23, 42, 12)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 10.0, 10.0)

        primary = QColor('#f2f2f2' if dark else '#1f1f1f')
        muted = QColor('#9a9a9a' if dark else '#767676')
        chev_color = accent if self._hovered else muted
        state = self._state

        if self._vertical:
            cx = self.width() / 2.0
            num_bold = _tabular_font(self.font(), pixel_size=11, weight=QFont.Weight.DemiBold)
            num_norm = _tabular_font(self.font(), pixel_size=10, weight=QFont.Weight.Normal)
            if state.countdown_remaining is not None:
                label = f'{state.countdown_remaining}s'
                painter.setFont(num_bold)
                painter.setPen(accent)
                tw = QFontMetricsF(num_bold).horizontalAdvance(label)
                painter.drawText(QPointF(cx - tw / 2.0, _shared_baseline(num_bold, 12.5, '0')), label)
            elif state.ready and state.page > 0:
                p_text = str(state.page)
                c_text = f'/{state.page_count}'
                pw = QFontMetricsF(num_bold).horizontalAdvance(p_text)
                cw = QFontMetricsF(num_norm).horizontalAdvance(c_text)
                baseline = _shared_baseline(num_bold, 12.5, '0')
                if pw + cw <= self.width() - 4.0:
                    x = cx - (pw + cw) / 2.0
                    painter.setFont(num_bold)
                    painter.setPen(primary)
                    painter.drawText(QPointF(x, baseline), p_text)
                    painter.setFont(num_norm)
                    painter.setPen(muted)
                    painter.drawText(QPointF(x + pw, baseline), c_text)
                else:
                    painter.setFont(num_bold)
                    painter.setPen(primary)
                    painter.drawText(QPointF(cx - pw / 2.0, baseline), p_text)
            else:
                painter.setFont(num_norm)
                painter.setPen(muted)
                tw = QFontMetricsF(num_norm).horizontalAdvance('—')
                painter.drawText(QPointF(cx - tw / 2.0, _shared_baseline(num_norm, 12.5, '0')), '—')

            pen = QPen(chev_color, 1.35)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            chev_y = 26.5
            if self._owner.opens_rightward():
                painter.drawLine(QPointF(cx - 1.6, chev_y - 3.0), QPointF(cx + 1.8, chev_y))
                painter.drawLine(QPointF(cx + 1.8, chev_y), QPointF(cx - 1.6, chev_y + 3.0))
            else:
                painter.drawLine(QPointF(cx + 1.6, chev_y - 3.0), QPointF(cx - 1.8, chev_y))
                painter.drawLine(QPointF(cx - 1.8, chev_y), QPointF(cx + 1.6, chev_y + 3.0))
            return

        cy = self.height() / 2.0
        num_bold = _tabular_font(self.font(), pixel_size=12, weight=QFont.Weight.DemiBold)
        num_norm = _tabular_font(self.font(), pixel_size=12, weight=QFont.Weight.Normal)
        lbl_font = _tabular_font(self.font(), pixel_size=11, weight=QFont.Weight.Normal)
        baseline = _shared_baseline(num_bold, cy, '0')

        if state.countdown_remaining is not None:
            runs = [(f'{state.countdown_remaining}s', num_bold, accent)]
            ref_baseline = baseline
        elif state.ready and state.page > 0:
            runs = [(str(state.page), num_bold, primary), (f'/{state.page_count}', num_norm, muted)]
            ref_baseline = baseline
        else:
            runs = [('展开', lbl_font, muted)]
            ref_baseline = _shared_baseline(lbl_font, cy, '中')

        text_w = sum(QFontMetricsF(font).horizontalAdvance(t) for t, font, _ in runs)
        chev_gap = 6.5
        chev_w = 5.6
        total_w = text_w + chev_gap + chev_w
        x = max(5.0, (self.width() - total_w) / 2.0)

        painter.save()
        painter.setClipRect(QRectF(self.rect()).adjusted(2.0, 0.0, -2.0, 0.0))
        for text, font, color in runs:
            painter.setFont(font)
            painter.setPen(color)
            painter.drawText(QPointF(x, ref_baseline), text)
            x += QFontMetricsF(font).horizontalAdvance(text)

        chev_x = min(self.width() - 8.5, x + chev_gap + chev_w / 2.0)
        pen = QPen(chev_color, 1.32)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        if self._owner.opens_downward():
            painter.drawLine(QPointF(chev_x - 2.8, cy - 1.3), QPointF(chev_x, cy + 1.7))
            painter.drawLine(QPointF(chev_x, cy + 1.7), QPointF(chev_x + 2.8, cy - 1.3))
        else:
            painter.drawLine(QPointF(chev_x - 2.8, cy + 1.3), QPointF(chev_x, cy - 1.7))
            painter.drawLine(QPointF(chev_x, cy - 1.7), QPointF(chev_x + 2.8, cy + 1.3))
        painter.restore()


class _PillSeparator(QWidget):
    """控制条内极细分隔线，随横纵与迷你形态自动切换尺寸。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._vertical = False
        self._mini = False
        self.setFixedSize(1, 18)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        qconfig.themeChanged.connect(self.update)

    def set_mode(self, *, vertical: bool, mini: bool = False):
        vertical = bool(vertical)
        mini = bool(mini)
        if vertical == self._vertical and mini == self._mini:
            return
        self._vertical = vertical
        self._mini = mini
        if vertical:
            self.setFixedSize(20 if mini else 24, 1)
        else:
            self.setFixedSize(1, 16 if mini else 18)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        color = QColor(255, 255, 255, 28) if isDarkTheme() else QColor(15, 23, 42, 22)
        painter.fillRect(self.rect(), color)


def _ensure_fade_layer(current: QImage | None, width_px: int, height_px: int, dpr: float) -> QImage:
    layer = current
    if (
        layer is None
        or layer.width() != width_px
        or layer.height() != height_px
        or abs(layer.devicePixelRatio() - dpr) > 1e-3
    ):
        layer = QImage(width_px, height_px, QImage.Format.Format_ARGB32_Premultiplied)
        layer.setDevicePixelRatio(dpr)
    layer.fill(Qt.GlobalColor.transparent)
    return layer


class _ScriptDrawer(QWidget):
    """融合在主悬浮卡片内的可滚动讲稿区域：左侧主题焦点条、透明边缘柔化与字号快捷缩放。"""

    _HORIZONTAL_LINES = 3
    _PAD_TOP = 10.0
    _PAD_BOTTOM = 10.0
    _PARA_GAP_H = 5.0
    _PARA_GAP_V = 7.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self._owner = parent
        self._text = ''
        self._following: tuple[str, ...] = ()
        self._empty_text = '播放时显示当前讲稿'
        self._header_text = ''
        self._playing = False
        self._vertical = False
        self._font_size_key = 'medium'
        self._scroll_offset = 0.0
        self._content_height = 0.0
        self._hovered = False
        self._layouts: list[tuple[QTextLayout, QColor, float, float, bool]] = []
        self._layout_key = None
        self._fade_layer: QImage | None = None
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        qconfig.themeChanged.connect(self._invalidate)
        qconfig.themeColorChanged.connect(self.update)

    @property
    def scroll_offset(self) -> float:
        return self._scroll_offset

    @property
    def max_scroll(self) -> float:
        return max(0.0, self._content_height - self._viewport_height())

    def release_buffers(self):
        self._fade_layer = None

    def hideEvent(self, event):
        self._fade_layer = None
        super().hideEvent(event)

    def set_font_size(self, size_key: str, *, auto_height: bool = True) -> bool:
        key = size_key if size_key in FONT_SIZES else 'medium'
        if key == self._font_size_key:
            return False
        self._font_size_key = key
        if not self._vertical and auto_height:
            self.setFixedHeight(self._horizontal_height())
        self._scroll_offset = 0.0
        self._invalidate()
        return True

    def set_mode(self, *, vertical: bool, width: int, height: int | None = None):
        vertical = bool(vertical)
        target_h = int(height) if height is not None else self._horizontal_height()
        if vertical == self._vertical and self.width() == width and self.height() == target_h:
            return
        orientation_changed = (vertical != self._vertical)
        self._vertical = vertical
        self.setFixedSize(width, target_h)
        if orientation_changed:
            self._scroll_offset = 0.0
        self._invalidate()

    def set_content(self, text: str, following: tuple[str, ...], *, playing: bool,
                    empty_text: str, header_text: str = ''):
        new_text = str(text or '')
        new_following = tuple(str(p) for p in following)
        text_changed = (new_text != self._text or new_following != self._following)
        state = (new_text, new_following, bool(playing), str(empty_text), str(header_text or ''))
        current = (self._text, self._following, self._playing, self._empty_text, self._header_text)
        if state == current:
            return
        self._text, self._following, self._playing, self._empty_text, self._header_text = state
        if text_changed:
            self._scroll_offset = 0.0
        self._invalidate()

    def _script_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(FONT_SIZE_PX.get(self._font_size_key, 14))
        return font

    def _header_font(self) -> QFont:
        return _tabular_font(self.font(), pixel_size=11, weight=QFont.Weight.DemiBold)

    def _line_height(self) -> float:
        return QFontMetricsF(self._script_font()).lineSpacing() + (3.5 if self._vertical else 3.0)

    def min_horizontal_height(self) -> int:
        return max(
            62,
            math.ceil(self._line_height() * 2 + self._PARA_GAP_H + self._PAD_TOP + self._PAD_BOTTOM),
        )

    def _horizontal_height(self) -> int:
        lines = self._HORIZONTAL_LINES
        gaps = self._PARA_GAP_H * (lines - 1)
        return max(
            84,
            math.ceil(self._line_height() * lines + gaps) + int(self._PAD_TOP + self._PAD_BOTTOM),
        )

    def _viewport_top(self) -> float:
        if not self._vertical:
            return self._PAD_TOP
        if self._header_text:
            return 12.0 + QFontMetricsF(self._header_font()).lineSpacing() + 8.0
        return 12.0

    def _viewport_bottom_pad(self) -> float:
        return 12.0 if self._vertical else self._PAD_BOTTOM

    def _viewport_height(self) -> float:
        return max(24.0, self.height() - self._viewport_top() - self._viewport_bottom_pad())

    def _text_width(self) -> int:
        return max(24, self.width() - 32)

    def _invalidate(self, *_):
        self._layout_key = None
        self.update()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._invalidate()

    def enterEvent(self, event):
        self._hovered = True
        if self.max_scroll > 0.5:
            self.update(QRect(max(0, self.width() - 14), 0, 14, self.height()))
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        if self.max_scroll > 0.5:
            self.update(QRect(max(0, self.width() - 14), 0, 14, self.height()))
        super().leaveEvent(event)

    def _ensure_layout(self):
        dark = isDarkTheme()
        font = self._script_font()
        width = self._text_width()
        key = (
            self._text, self._following, self._empty_text,
            width, self._vertical, font.toString(), dark,
        )
        if self._layout_key == key:
            limit = self.max_scroll
            self._scroll_offset = max(0.0, min(self._scroll_offset, limit))
            return

        line_height = self._line_height()
        para_gap = self._PARA_GAP_V if self._vertical else self._PARA_GAP_H

        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layouts: list[tuple[QTextLayout, QColor, float, float, bool]] = []
        y = 0.0

        paragraphs = [(self._text, True, 0), *((part, False, i + 1) for i, part in enumerate(self._following) if part.strip())]
        for text, current, idx in paragraphs:
            if layouts:
                y += para_gap
            content = ' '.join(text.split()) or (self._empty_text if current else '')
            if not content:
                continue
            has_real_current = bool(current and text.strip())
            if current:
                color = QColor('#f4f5f7' if dark else '#1b1d22')
                if not has_real_current:
                    color.setAlpha(132)
            elif idx == 1:
                color = QColor('#9ea3b0' if dark else '#6d7380')
            else:
                color = QColor('#787d8a' if dark else '#9399a6')
            para_top = y
            layout = QTextLayout(content, font)
            layout.setTextOption(option)
            layout.beginLayout()
            while True:
                line = layout.createLine()
                if not line.isValid():
                    break
                line.setLineWidth(max(1, width))
                line.setPosition(QPointF(0.0, y))
                y += line_height
            layout.endLayout()
            layouts.append((layout, color, para_top, y, has_real_current))

        self._layouts = layouts
        self._content_height = y
        self._layout_key = key
        limit = self.max_scroll
        self._scroll_offset = max(0.0, min(self._scroll_offset, limit))

    def scroll_by(self, delta_px: float):
        self._ensure_layout()
        limit = self.max_scroll
        if limit <= 0.0:
            return
        target = max(0.0, min(limit, self._scroll_offset + float(delta_px)))
        if abs(target - self._scroll_offset) >= 0.5:
            self._scroll_offset = target
            self.update()

    def wheelEvent(self, event):
        delta_y = event.angleDelta().y()
        if (event.modifiers() & Qt.KeyboardModifier.ControlModifier) and delta_y:
            if self._owner is not None and hasattr(self._owner, 'set_font_size'):
                cur_idx = FONT_SIZES.index(self._font_size_key) if self._font_size_key in FONT_SIZES else 1
                next_idx = max(0, min(len(FONT_SIZES) - 1, cur_idx + (1 if delta_y > 0 else -1)))
                if next_idx != cur_idx:
                    self._owner.set_font_size(FONT_SIZES[next_idx])
            event.accept()
            return
        self._ensure_layout()
        if self.max_scroll > 0.0:
            if delta_y:
                para_gap = self._PARA_GAP_V if self._vertical else self._PARA_GAP_H
                step = -(delta_y / 120.0) * (self._line_height() + para_gap)
                self.scroll_by(step)
            event.accept()
            return
        event.ignore()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._scroll_offset > 0.5:
            self._scroll_offset = 0.0
            self.update()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _ensure_fade_layer(self, width_px: int, height_px: int, dpr: float) -> QImage:
        self._fade_layer = _ensure_fade_layer(self._fade_layer, width_px, height_px, dpr)
        return self._fade_layer

    def _draw_script_body(self, painter: QPainter, *, pad_x: float, y_offset: float, view_h: float, dark: bool):
        accent = _accent_tint()
        for layout, color, para_top, para_bottom, is_active in self._layouts:
            if y_offset + para_bottom < -2.0 or y_offset + para_top > view_h + 2.0:
                continue
            if is_active:
                bar_color = QColor(accent)
                bar_color.setAlpha(235 if self._playing else (175 if dark else 160))
                bar_top = y_offset + para_top + 2.5
                bar_h = max(10.0, (para_bottom - para_top) - 5.5)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(bar_color)
                painter.drawRoundedRect(QRectF(8.0, bar_top, 2.5, bar_h), 1.25, 1.25)
            painter.setPen(color)
            layout.draw(painter, QPointF(pad_x, y_offset))

    def _paint_vertical_header(self, painter: QPainter, pad_x: float, dark: bool):
        hfont = self._header_font()
        hm = QFontMetricsF(hfont)
        text = self._header_text
        badge_text = ''
        badge_color = None
        for suffix, color in (
            (' · 准备放映中', _accent_tint()),
            (' · 跟随放映', QColor('#30b868' if dark else '#1f9d55')),
        ):
            if text.endswith(suffix):
                text = text[:-len(suffix)]
                badge_text = suffix[3:]
                badge_color = color
                break

        baseline = 12.0 + hm.ascent()
        bfont = None
        bw = 0.0
        bh = 17.0
        show_badge = False
        if badge_text and badge_color is not None:
            bfont = _tabular_font(self.font(), pixel_size=10, weight=QFont.Weight.DemiBold)
            bm = QFontMetricsF(bfont)
            bw = bm.horizontalAdvance(badge_text) + 18.0
            show_badge = (pad_x + 28.0 + 8.0 + bw) <= self.width() - pad_x

        avail_text_w = self.width() - pad_x * 2.0 - (bw + 8.0 if show_badge else 0.0)
        display_text = (
            hm.elidedText(text, Qt.TextElideMode.ElideRight, max(0.0, avail_text_w))
            if avail_text_w > 0.0 else ''
        )
        painter.setFont(hfont)
        painter.setPen(QColor('#9ca1ad' if dark else '#6b707d'))
        painter.drawText(QPointF(pad_x, baseline), display_text)

        if show_badge and bfont is not None and badge_color is not None:
            bx = self.width() - pad_x - bw
            by = 12.0 + (hm.lineSpacing() - bh) / 2.0
            pill = QRectF(bx, by, bw, bh)
            bg = QColor(badge_color)
            bg.setAlpha(34 if dark else 22)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(pill, bh / 2.0, bh / 2.0)
            painter.setBrush(badge_color)
            painter.drawEllipse(QPointF(pill.left() + 6.5, pill.center().y()), 2.2, 2.2)
            painter.setFont(bfont)
            painter.setPen(badge_color)
            painter.drawText(
                QPointF(pill.left() + 12.0, _shared_baseline(bfont, pill.center().y(), '中')),
                badge_text,
            )

    def paintEvent(self, event):
        self._ensure_layout()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        dark = isDarkTheme()

        pad_x = 16.0
        top = self._viewport_top()
        view_h = self._viewport_height()
        max_scroll = self.max_scroll
        display_scroll = max(0.0, min(max_scroll, self._scroll_offset))

        if self._vertical and self._header_text:
            self._paint_vertical_header(painter, pad_x, dark)

        y_offset = -display_scroll
        if not self._vertical and self._content_height < view_h:
            y_offset = (view_h - self._content_height) / 2.0

        top_fade = min(1.0, display_scroll / 12.0) if max_scroll > 0.5 else 0.0
        bottom_fade = min(1.0, max(0.0, max_scroll - display_scroll) / 14.0) if max_scroll > 0.5 else 0.0
        use_fade = (
            (top_fade > 0.01 or bottom_fade > 0.01)
            and not (self._owner is not None and self._owner.is_resizing())
        )

        painter.save()
        if use_fade:
            # 复用离屏缓冲并仅对上下边缘窄带执行 DestinationIn 透明柔化，兼顾观感与流畅度。
            dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
            layer_w = max(1, math.ceil(self.width() * dpr))
            layer_h = max(1, math.ceil(view_h * dpr))
            layer = self._ensure_fade_layer(layer_w, layer_h, dpr)
            lp = QPainter(layer)
            lp.setRenderHint(QPainter.RenderHint.Antialiasing)
            lp.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            lp.setClipRect(QRectF(0.0, 0.0, float(self.width()) - 11.0, view_h))
            self._draw_script_body(lp, pad_x=pad_x, y_offset=y_offset, view_h=view_h, dark=dark)
            lp.setClipping(False)

            lp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            if top_fade > 0.01:
                top_h = min(14.0, view_h * 0.24)
                top_mask = QLinearGradient(0.0, 0.0, 0.0, top_h)
                top_mask.setColorAt(0.0, QColor(0, 0, 0, round(255 * (1.0 - top_fade))))
                top_mask.setColorAt(1.0, QColor(0, 0, 0, 255))
                lp.fillRect(QRectF(0.0, 0.0, float(self.width()), top_h), top_mask)
            if bottom_fade > 0.01:
                bot_h = min(18.0, view_h * 0.30)
                bot_y = max(0.0, view_h - bot_h)
                bot_mask = QLinearGradient(0.0, bot_y, 0.0, view_h)
                bot_mask.setColorAt(0.0, QColor(0, 0, 0, 255))
                bot_mask.setColorAt(1.0, QColor(0, 0, 0, round(255 * (1.0 - bottom_fade))))
                lp.fillRect(QRectF(0.0, bot_y, float(self.width()), bot_h), bot_mask)
            lp.end()
            painter.drawImage(QPointF(0.0, top), layer)
        else:
            painter.setClipRect(QRectF(0.0, top, float(self.width()) - 11.0, view_h))
            painter.translate(0.0, top)
            self._draw_script_body(painter, pad_x=pad_x, y_offset=y_offset, view_h=view_h, dark=dark)
        painter.restore()

        if max_scroll > 0.5:
            track_top = max(top, 16.0)
            track_bottom = min(top + view_h, self.height() - 16.0)
            track_h = max(16.0, track_bottom - track_top)
            visible_ratio = max(0.16, min(1.0, view_h / max(1.0, self._content_height)))
            thumb_h = max(14.0, track_h * visible_ratio)
            scroll_ratio = display_scroll / max_scroll
            thumb_y = track_top + (track_h - thumb_h) * scroll_ratio
            thumb_w = 3.5 if self._hovered else 2.6
            alpha = (118 if self._hovered else 56) if dark else (98 if self._hovered else 46)
            thumb_color = QColor(255, 255, 255, alpha) if dark else QColor(15, 23, 42, alpha)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(thumb_color)
            painter.drawRoundedRect(
                QRectF(self.width() - 6.0 - thumb_w, thumb_y, thumb_w, thumb_h),
                thumb_w / 2.0,
                thumb_w / 2.0,
            )


class _NoFocusFloatingPopup(QWidget):
    """无焦点置顶弹出浮层基类，保证打开和点击都不会抢占全屏放映焦点。"""

    _no_global_tooltips = True
    closed = Signal()

    _SHADOW_PAD = 10
    _CARD_RADIUS = 12.0

    def __init__(self, owner: CompactFloatingBar):
        super().__init__(None)
        self._owner = owner
        self._anchor: QWidget | None = None
        self._mouse_down_prev = False
        self._app_filter_installed = False
        self._capture_tracker = _Win32CaptureReleaseTracker()

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.ArrowCursor)

        self._outside_timer = QTimer(self)
        self._outside_timer.setInterval(35)
        self._outside_timer.timeout.connect(self._poll_outside_click)
        self._theme_signals_connected = True
        qconfig.themeChanged.connect(self._on_theme_changed)
        qconfig.themeColorChanged.connect(self._on_theme_changed)

    def _on_theme_changed(self, *_):
        if isValid(self):
            self.update()

    def _disconnect_theme_signals(self):
        if not self._theme_signals_connected:
            return
        self._theme_signals_connected = False
        for sig in (qconfig.themeChanged, qconfig.themeColorChanged):
            try:
                sig.disconnect(self._on_theme_changed)
            except (RuntimeError, TypeError):
                pass

    def _card_rect(self) -> QRectF:
        pad = float(self._SHADOW_PAD)
        return QRectF(pad, pad, self.width() - pad * 2, self.height() - pad * 2)

    def _card_global_rect(self) -> QRect:
        card = self._card_rect().toRect()
        return QRect(self.mapToGlobal(card.topLeft()), card.size())

    def _set_card_size(self, width: int, height: int):
        pad = self._SHADOW_PAD * 2
        self.setFixedSize(int(width) + pad, int(height) + pad)

    def _is_inside_self_or_anchor(self, global_pos: QPoint) -> bool:
        if self._card_global_rect().contains(global_pos):
            return True
        if self._anchor is not None and self._anchor.isVisible():
            top_left = self._anchor.mapToGlobal(QPoint(0, 0))
            if QRect(top_left, self._anchor.size()).contains(global_pos):
                return True
        return False

    def _reset_interaction(self):
        pass

    def _desired_cursor_at(self, pos: QPointF) -> Qt.CursorShape:
        return Qt.CursorShape.ArrowCursor

    def _poll_outside_click(self):
        if not self.isVisible():
            self._outside_timer.stop()
            return
        user32 = _win32_user32()
        if user32 is None:
            return
        down = bool((user32.GetAsyncKeyState(_VK_LBUTTON) & 0x8000)
                    or (user32.GetAsyncKeyState(_VK_RBUTTON) & 0x8000))
        if down and not self._mouse_down_prev:
            pos = QCursor.pos()
            if not self.frameGeometry().contains(pos) and not self._is_inside_self_or_anchor(pos):
                self.hide_popup()
        self._mouse_down_prev = down

    def eventFilter(self, watched, event):
        if (
            watched is not self
            and watched is not self.windowHandle()
            and self.isVisible()
            and event.type() == QEvent.Type.MouseButtonPress
        ):
            global_pos = event.globalPosition().toPoint() if hasattr(event, 'globalPosition') else QCursor.pos()
            if not self._is_inside_self_or_anchor(global_pos):
                self.hide_popup()
        return super().eventFilter(watched, event)

    def show_near(self, anchor: QWidget):
        self._anchor = anchor
        anchor_top_left = anchor.mapToGlobal(QPoint(0, 0))
        anchor_rect = QRect(anchor_top_left, anchor.size())
        body = self._owner._body_rect
        bar_rect = QRect(
            self._owner.pos().x() + round(body.left()),
            self._owner.pos().y() + round(body.top()),
            round(body.width()),
            round(body.height()),
        )
        center = anchor_rect.center()
        screen = QGuiApplication.screenAt(center) or QGuiApplication.primaryScreen()
        bounds = screen.availableGeometry() if screen is not None else QRect(0, 0, 1920, 1080)

        pad = self._SHADOW_PAD
        card_w = self.width() - pad * 2
        card_h = self.height() - pad * 2
        gap = 10

        if self._owner.orientation == 'vertical':
            if self._owner.opens_rightward():
                x = bar_rect.right() + gap - pad
            else:
                x = bar_rect.left() - gap - card_w - pad
            y = anchor_rect.top() - pad
        else:
            x = anchor_rect.left() - pad
            if self._owner.opens_downward():
                y = bar_rect.bottom() + gap - pad
            else:
                y = bar_rect.top() - gap - card_h - pad

        min_x = bounds.left() + 6 - pad
        max_x = max(min_x, bounds.right() - card_w - 6 - pad)
        min_y = bounds.top() + 6 - pad
        max_y = max(min_y, bounds.bottom() - card_h - 6 - pad)
        x = max(min_x, min(max_x, x))
        y = max(min_y, min(max_y, y))

        self._capture_tracker.reset()
        self._reset_interaction()
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.move(x, y)
        self.show()
        self.sync_styles()
        self._mouse_down_prev = True
        if not self._app_filter_installed and QApplication.instance() is not None:
            QApplication.instance().installEventFilter(self)
            self._app_filter_installed = True
        self._outside_timer.start()
        self._owner._on_popup_visibility_changed()

    def _detach_outside_watch(self):
        self._outside_timer.stop()
        if self._app_filter_installed and QApplication.instance() is not None:
            QApplication.instance().removeEventFilter(self)
            self._app_filter_installed = False

    def hide_popup(self):
        was_visible = self.isVisible()
        self._detach_outside_watch()
        self._capture_tracker.reset()
        self._reset_interaction()
        self.unsetCursor()
        if was_visible:
            self.hide()
            self.closed.emit()
            if isValid(self._owner):
                self._owner._on_popup_visibility_changed()

    def hideEvent(self, event):
        self._detach_outside_watch()
        self._capture_tracker.reset()
        super().hideEvent(event)

    def closeEvent(self, event):
        self._detach_outside_watch()
        self._disconnect_theme_signals()
        super().closeEvent(event)

    def sync_styles(self):
        if self.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
            hwnd = int(self.winId())
            apply_no_activate_topmost(hwnd)
            set_capture_excluded(hwnd, self._owner.capture_excluded)

    def sync_capture_excluded(self, excluded: bool):
        if self.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
            set_capture_excluded(int(self.winId()), excluded)

    def nativeEvent(self, eventType, message):
        if sys.platform == 'win32' and eventType == b'windows_generic_MSG':
            msg = ctypes.cast(int(message), ctypes.POINTER(_Win32Msg)).contents
            if msg.message == _WM_MOUSEACTIVATE:
                return True, _MA_NOACTIVATE
            if self._capture_tracker.observe(msg):
                self._reset_interaction()
            elif msg.message == _WM_SETCURSOR and (int(msg.lParam) & 0xFFFF) == _HTCLIENT:
                local_pos = QPointF(self.mapFromGlobal(QCursor.pos()))
                if _set_win32_cursor(self._desired_cursor_at(local_pos)):
                    return True, 1
        return super().nativeEvent(eventType, message)

    def showEvent(self, event):
        super().showEvent(event)
        self.sync_styles()


class _PageJumpPopup(_NoFocusFloatingPopup):
    """点击页码弹出的无焦点快速跳页列表：清晰页数标签、即时行悬停与透明边缘柔化。"""

    page_selected = Signal(int)

    _CARD_WIDTH = 248
    _HEADER_HEIGHT = 32
    _ROW_HEIGHT = 32
    _MAX_VISIBLE_ROWS = 7

    def __init__(self, owner: CompactFloatingBar):
        super().__init__(owner)
        self._entries: tuple[tuple[int, str], ...] = ()
        self._current_page = 0
        self._page_count = 0
        self._scroll_offset = 0.0
        self._hover_index = -1
        self._pressed_index = -1
        self._list_hovered = False
        self._fade_layer: QImage | None = None

    def _reset_interaction(self):
        self._hover_index = -1
        self._pressed_index = -1
        self._list_hovered = False

    def hide_popup(self):
        self._fade_layer = None
        super().hide_popup()

    def _desired_cursor_at(self, pos: QPointF) -> Qt.CursorShape:
        return Qt.CursorShape.PointingHandCursor if self._index_at(pos) >= 0 else Qt.CursorShape.ArrowCursor

    def set_entries(
        self,
        entries: tuple[tuple[int, str], ...],
        *,
        current_page: int,
        page_count: int,
        preserve_interaction: bool = False,
    ):
        new_entries = tuple(entries)
        new_current = int(current_page)
        new_count = int(page_count)
        if preserve_interaction and new_entries == self._entries:
            if new_current == self._current_page and new_count == self._page_count:
                return
            self._current_page = new_current
            self._page_count = new_count
            self.update()
            return

        entries_changed = new_entries != self._entries
        self._entries = new_entries
        self._current_page = new_current
        self._page_count = new_count
        if not preserve_interaction or entries_changed:
            self._hover_index = -1
            self._pressed_index = -1
        visible_rows = max(1, min(self._MAX_VISIBLE_ROWS, len(self._entries)))
        list_h = visible_rows * self._ROW_HEIGHT
        self._set_card_size(self._CARD_WIDTH, self._HEADER_HEIGHT + list_h + 8)
        if preserve_interaction:
            self._scroll_offset = max(0.0, min(self._max_scroll(), self._scroll_offset))
        else:
            self._scroll_to_current()
        self.update()

    def _list_rect(self) -> QRectF:
        card = self._card_rect()
        return QRectF(
            card.left() + 4.0,
            card.top() + self._HEADER_HEIGHT + 4.0,
            card.width() - 8.0,
            card.height() - self._HEADER_HEIGHT - 8.0,
        )

    def _max_scroll(self) -> float:
        total = len(self._entries) * self._ROW_HEIGHT
        return max(0.0, total - self._list_rect().height())

    def _scroll_to_current(self):
        idx = next((i for i, (p, _t) in enumerate(self._entries) if p == self._current_page), -1)
        if idx < 0:
            self._scroll_offset = 0.0
            return
        list_h = self._list_rect().height()
        target = idx * self._ROW_HEIGHT - (list_h - self._ROW_HEIGHT) / 2.0
        self._scroll_offset = max(0.0, min(self._max_scroll(), target))

    def _index_at(self, pos: QPointF) -> int:
        rect = self._list_rect()
        if not rect.contains(pos):
            return -1
        idx = int((pos.y() - rect.top() + self._scroll_offset) // self._ROW_HEIGHT)
        return idx if 0 <= idx < len(self._entries) else -1

    def enterEvent(self, event):
        self._list_hovered = True
        if self._max_scroll() > 0.5:
            self.update()
        super().enterEvent(event)

    def mouseMoveEvent(self, event):
        idx = self._index_at(event.position())
        if idx != self._hover_index:
            self._hover_index = idx
            self.setCursor(Qt.CursorShape.PointingHandCursor if idx >= 0 else Qt.CursorShape.ArrowCursor)
            self.update(self._list_rect().toAlignedRect())
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        need_update = self._list_hovered or self._hover_index != -1
        self._list_hovered = False
        self._hover_index = -1
        self.setCursor(Qt.CursorShape.ArrowCursor)
        if need_update:
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._card_rect().contains(event.position()):
                self._pressed_index = -2
            else:
                self._pressed_index = self._index_at(event.position())
                self.update(self._list_rect().toAlignedRect())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._capture_tracker.reset()
            pressed = self._pressed_index
            self._pressed_index = -1
            if pressed == -2:
                self.hide_popup()
                event.accept()
                return
            idx = self._index_at(event.position())
            if idx >= 0 and pressed == idx:
                page = self._entries[idx][0]
                self.hide_popup()
                self.page_selected.emit(page)
                event.accept()
                return
            self.update(self._list_rect().toAlignedRect())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        limit = self._max_scroll()
        if limit > 0.0:
            delta_y = event.angleDelta().y()
            if delta_y:
                step = -(delta_y / 120.0) * self._ROW_HEIGHT * 1.5
                new_offset = max(0.0, min(limit, self._scroll_offset + step))
                if abs(new_offset - self._scroll_offset) >= 0.5:
                    self._scroll_offset = new_offset
                    self.update()
            event.accept()
            return
        event.ignore()

    def _ensure_fade_layer(self, width_px: int, height_px: int, dpr: float) -> QImage:
        self._fade_layer = _ensure_fade_layer(self._fade_layer, width_px, height_px, dpr)
        return self._fade_layer

    def _draw_list_rows(self, painter: QPainter, *, width: float, height: float,
                        display_scroll: float, dark: bool, accent: QColor, right_margin: float):
        page_font_bold = _tabular_font(self.font(), pixel_size=12, weight=QFont.Weight.DemiBold)
        page_font_norm = _tabular_font(self.font(), pixel_size=12, weight=QFont.Weight.Medium)
        snippet_font = QFont(self.font())
        snippet_font.setPixelSize(12)
        snippet_fm = QFontMetricsF(snippet_font)

        primary = QColor('#f2f3f6' if dark else '#1b1d22')
        muted = QColor('#9aa0ad' if dark else '#6f7582')
        hover_bg = QColor(255, 255, 255, 18) if dark else QColor(15, 23, 42, 12)

        first = max(0, int(display_scroll // self._ROW_HEIGHT))
        stop = min(len(self._entries), int((display_scroll + height) // self._ROW_HEIGHT) + 1)
        for i in range(first, stop):
            page, snippet = self._entries[i]
            row_top = i * self._ROW_HEIGHT - display_scroll
            row_rect = QRectF(2.0, row_top + 1.0, width - right_margin, self._ROW_HEIGHT - 2.0)
            if row_rect.bottom() < 0.0 or row_rect.top() > height:
                continue

            is_current = (page == self._current_page)
            if is_current:
                bg = QColor(accent)
                bg.setAlpha(44 if dark else 24)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(bg)
                painter.drawRoundedRect(row_rect, 7.5, 7.5)
                painter.setBrush(accent)
                painter.drawRoundedRect(
                    QRectF(row_rect.left() + 2.5, row_rect.top() + 7.0, 2.6, row_rect.height() - 14.0),
                    1.3,
                    1.3,
                )
            elif i == self._hover_index:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(hover_bg)
                painter.drawRoundedRect(row_rect, 7.5, 7.5)

            cy = row_rect.center().y()
            p_font = page_font_bold if is_current else page_font_norm
            painter.setFont(p_font)
            painter.setPen(accent if is_current else primary)
            painter.drawText(QPointF(row_rect.left() + 10.5, _shared_baseline(p_font, cy, '0')), f'P{page}')

            snippet_x = row_rect.left() + 46.0
            avail_w = max(20.0, row_rect.right() - snippet_x - 8.0)
            text = snippet or '（无讲稿）'
            elided = snippet_fm.elidedText(text, Qt.TextElideMode.ElideRight, int(avail_w))
            painter.setFont(snippet_font)
            painter.setPen(primary if is_current else muted)
            painter.drawText(QPointF(snippet_x, _shared_baseline(snippet_font, cy, '中')), elided)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        dark = isDarkTheme()
        accent = _accent_tint()
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))

        card = self._card_rect()
        _paint_floating_card(painter, card, self._CARD_RADIUS, dark=dark, dpr=dpr)

        header_rect = QRect(int(card.left()), int(card.top()), math.ceil(card.width()) + 1, self._HEADER_HEIGHT + 2)
        if event.rect().intersects(header_rect):
            header_font = _tabular_font(self.font(), pixel_size=11, weight=QFont.Weight.DemiBold)
            header_cy = card.top() + self._HEADER_HEIGHT / 2.0
            painter.setFont(header_font)
            painter.setPen(QColor('#a4a9b5' if dark else '#666c78'))
            painter.drawText(QPointF(card.left() + 12.0, _shared_baseline(header_font, header_cy, '中')), '快速跳页')

            count_text = f'共 {self._page_count or len(self._entries)} 页'
            badge_font = _tabular_font(self.font(), pixel_size=10, weight=QFont.Weight.Medium)
            cw = QFontMetricsF(badge_font).horizontalAdvance(count_text)
            badge_rect = QRectF(card.right() - 10.0 - (cw + 12.0), header_cy - 8.5, cw + 12.0, 17.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 16) if dark else QColor(15, 23, 42, 11))
            painter.drawRoundedRect(badge_rect, 8.5, 8.5)
            painter.setFont(badge_font)
            painter.setPen(QColor('#9ca1ad' if dark else '#6b707d'))
            painter.drawText(
                QPointF(badge_rect.left() + 6.0, _shared_baseline(badge_font, header_cy, '0')),
                count_text,
            )

            seam = QColor(255, 255, 255, 20) if dark else QColor(15, 23, 42, 14)
            painter.setPen(QPen(seam, 1.0))
            sep_y = card.top() + self._HEADER_HEIGHT + 0.5
            painter.drawLine(QPointF(card.left() + 1.0, sep_y), QPointF(card.right() - 1.0, sep_y))

        list_rect = self._list_rect()
        max_scroll = self._max_scroll()
        has_scroll = max_scroll > 0.5
        display_scroll = max(0.0, min(max_scroll, self._scroll_offset))
        right_margin = 12.0 if has_scroll else 4.0

        top_fade = min(1.0, display_scroll / 12.0) if has_scroll else 0.0
        bottom_fade = min(1.0, max(0.0, max_scroll - display_scroll) / 14.0) if has_scroll else 0.0

        painter.save()
        if top_fade > 0.01 or bottom_fade > 0.01:
            lw = max(1, math.ceil(list_rect.width() * dpr))
            lh = max(1, math.ceil(list_rect.height() * dpr))
            layer = self._ensure_fade_layer(lw, lh, dpr)
            lp = QPainter(layer)
            lp.setRenderHint(QPainter.RenderHint.Antialiasing)
            lp.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            self._draw_list_rows(
                lp,
                width=list_rect.width(),
                height=list_rect.height(),
                display_scroll=display_scroll,
                dark=dark,
                accent=accent,
                right_margin=right_margin,
            )
            lp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            if top_fade > 0.01:
                top_h = min(12.0, list_rect.height() * 0.18)
                top_mask = QLinearGradient(0.0, 0.0, 0.0, top_h)
                top_mask.setColorAt(0.0, QColor(0, 0, 0, round(255 * (1.0 - top_fade))))
                top_mask.setColorAt(1.0, QColor(0, 0, 0, 255))
                lp.fillRect(QRectF(0.0, 0.0, list_rect.width(), top_h), top_mask)
            if bottom_fade > 0.01:
                bot_h = min(14.0, list_rect.height() * 0.20)
                bot_y = max(0.0, list_rect.height() - bot_h)
                bot_mask = QLinearGradient(0.0, bot_y, 0.0, list_rect.height())
                bot_mask.setColorAt(0.0, QColor(0, 0, 0, 255))
                bot_mask.setColorAt(1.0, QColor(0, 0, 0, round(255 * (1.0 - bottom_fade))))
                lp.fillRect(QRectF(0.0, bot_y, list_rect.width(), bot_h), bot_mask)
            lp.end()
            painter.drawImage(list_rect.topLeft(), layer)
        else:
            painter.setClipRect(list_rect)
            painter.translate(list_rect.topLeft())
            self._draw_list_rows(
                painter,
                width=list_rect.width(),
                height=list_rect.height(),
                display_scroll=display_scroll,
                dark=dark,
                accent=accent,
                right_margin=right_margin,
            )
        painter.restore()

        if has_scroll:
            track_h = max(16.0, list_rect.height() - 4.0)
            total_h = len(self._entries) * self._ROW_HEIGHT
            thumb_h = max(18.0, track_h * (list_rect.height() / max(1.0, total_h)))
            thumb_y = list_rect.top() + 2.0 + (track_h - thumb_h) * (display_scroll / max_scroll)
            thumb_w = 3.4 if self._list_hovered else 2.6
            alpha = (112 if self._list_hovered else 56) if dark else (94 if self._list_hovered else 46)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, alpha) if dark else QColor(15, 23, 42, alpha))
            painter.drawRoundedRect(
                QRectF(card.right() - 4.5 - thumb_w, thumb_y, thumb_w, thumb_h),
                thumb_w / 2.0,
                thumb_w / 2.0,
            )


class _CompactMorePopup(_NoFocusFloatingPopup):
    """无焦点“更多”设置浮层：分段胶囊、开关项与清晰分层收纳，使用缓存表面与图标快速绘制。"""

    _CARD_WIDTH = 240

    def __init__(self, owner: CompactFloatingBar):
        super().__init__(owner)
        self._hit_regions: list[tuple[str, str, QRectF]] = []
        self._hover_key: tuple[str, str] | None = None
        self._pressed_key: tuple[str, str] | None = None
        self._dismiss_on_release = False
        self._rebuild_regions()

    def _reset_interaction(self):
        self._hover_key = None
        self._pressed_key = None
        self._dismiss_on_release = False

    def sync_from_owner(self):
        if self.isVisible():
            self.update()

    def _desired_cursor_at(self, pos: QPointF) -> Qt.CursorShape:
        return Qt.CursorShape.PointingHandCursor if self._hit_at(pos) is not None else Qt.CursorShape.ArrowCursor

    def _rebuild_regions(self):
        pad = float(self._SHADOW_PAD)
        w = float(self._CARD_WIDTH)
        x0 = pad + 12.0
        inner_w = w - 24.0
        y = pad + 10.0

        regions: list[tuple[str, str, QRectF]] = []
        seg_h = 28.0
        half_w = (inner_w - 4.0) / 2.0

        # 1. 布局形态分段胶囊
        y += 18.0
        regions.append(('orientation', 'horizontal', QRectF(x0 + 2.0, y + 2.0, half_w, seg_h - 4.0)))
        regions.append(('orientation', 'vertical', QRectF(x0 + 2.0 + half_w, y + 2.0, half_w, seg_h - 4.0)))
        self._orient_track = QRectF(x0, y, inner_w, seg_h)
        y += seg_h + 10.0

        # 2. 提词字号分段胶囊（小 / 中 / 大 / 特大）
        y += 18.0
        font_w = (inner_w - 4.0) / float(len(FONT_SIZE_LABELS))
        for idx, (key, _label) in enumerate(FONT_SIZE_LABELS):
            regions.append(('font_size', key, QRectF(x0 + 2.0 + idx * font_w, y + 2.0, font_w, seg_h - 4.0)))
        self._font_track = QRectF(x0, y, inner_w, seg_h)
        y += seg_h + 10.0

        # 3. 多屏显示策略
        y += 20.0
        row_h = 29.0
        for key, _label in SCREEN_MODE_LABELS:
            regions.append(('screen_mode', key, QRectF(pad + 6.0, y, w - 12.0, row_h)))
            y += row_h

        self._divider_y = y + 5.0
        y += 11.0

        # 4. 放映自动弹出开关行
        row_h2 = 32.0
        regions.append(('action', 'auto_enter', QRectF(pad + 6.0, y, w - 12.0, row_h2)))
        y += row_h2 + 2.0

        # 5. 防录屏隐藏开关行
        regions.append(('action', 'privacy', QRectF(pad + 6.0, y, w - 12.0, row_h2)))
        y += row_h2 + 2.0

        # 6. 收起为迷你胶囊
        regions.append(('action', 'minimize', QRectF(pad + 6.0, y, w - 12.0, row_h2)))
        y += row_h2 + 8.0

        self._hit_regions = regions
        self._set_card_size(self._CARD_WIDTH, int(math.ceil(y - pad)))

    def trigger_item(self, kind: str, value: str):
        """执行菜单项动作（供点击事件与自动化测试调用）。"""
        if kind == 'orientation':
            self.hide_popup()
            self._owner.set_orientation(value, reposition=True)
        elif kind == 'font_size':
            self._owner.set_font_size(value)
            self.sync_from_owner()
        elif kind == 'screen_mode':
            self.hide_popup()
            self._owner.set_screen_mode(value)
        elif kind == 'action' and value == 'auto_enter':
            self._owner.set_auto_enter(not self._owner.auto_enter)
            self.sync_from_owner()
        elif kind == 'action' and value == 'privacy':
            self._owner.set_capture_excluded(not self._owner.capture_excluded)
            self.sync_from_owner()
        elif kind == 'action' and value == 'minimize':
            self.hide_popup()
            self._owner.set_minimized_pill(True)

    def _hit_at(self, pos: QPointF) -> tuple[str, str] | None:
        for kind, value, rect in self._hit_regions:
            if rect.contains(pos):
                return kind, value
        return None

    def mouseMoveEvent(self, event):
        hit = self._hit_at(event.position())
        if hit != self._hover_key:
            self._hover_key = hit
            self.setCursor(
                Qt.CursorShape.PointingHandCursor if hit is not None else Qt.CursorShape.ArrowCursor
            )
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._hover_key is not None:
            self._hover_key = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._card_rect().contains(event.position()):
                self._dismiss_on_release = True
                self._pressed_key = None
            else:
                self._dismiss_on_release = False
                self._pressed_key = self._hit_at(event.position())
                self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._capture_tracker.reset()
            dismiss = self._dismiss_on_release
            pressed = self._pressed_key
            self._dismiss_on_release = False
            self._pressed_key = None
            if dismiss:
                self.hide_popup()
                event.accept()
                return
            hit = self._hit_at(event.position())
            if hit is not None and pressed == hit:
                self.trigger_item(hit[0], hit[1])
                event.accept()
                return
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        dark = isDarkTheme()
        accent = _accent_tint()
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))

        card = self._card_rect()
        _paint_floating_card(painter, card, self._CARD_RADIUS, dark=dark, dpr=dpr)

        section_font = _tabular_font(self.font(), pixel_size=11, weight=QFont.Weight.DemiBold)
        item_font = QFont(self.font())
        item_font.setPixelSize(12)
        item_bold = QFont(item_font)
        item_bold.setWeight(QFont.Weight.DemiBold)
        hint_font = QFont(self.font())
        hint_font.setPixelSize(11)

        primary = QColor('#f2f3f6' if dark else '#1b1d22')
        muted = QColor('#9aa0ad' if dark else '#6b707d')
        track_bg = QColor(255, 255, 255, 13) if dark else QColor(15, 23, 42, 10)
        track_border = QColor(255, 255, 255, 14) if dark else QColor(15, 23, 42, 12)
        hover_bg = QColor(255, 255, 255, 17) if dark else QColor(15, 23, 42, 11)

        def draw_section_title(text: str, track_top: float):
            painter.setFont(section_font)
            painter.setPen(muted)
            painter.drawText(QPointF(card.left() + 12.0, _shared_baseline(section_font, track_top - 9.0, '中')), text)

        def draw_segmented(track: QRectF, items: list[tuple[str, str, str]], active_val: str):
            painter.setPen(QPen(track_border, 0.8))
            painter.setBrush(track_bg)
            painter.drawRoundedRect(track, 8.5, 8.5)

            for kind, value, label in items:
                rect = next(r for k, v, r in self._hit_regions if k == kind and v == value)
                active = (value == active_val)
                hovered = (self._hover_key == (kind, value))
                if active:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(0, 0, 0, 36 if dark else 16))
                    painter.drawRoundedRect(rect.translated(0.0, 1.0), 6.5, 6.5)

                    pill_grad = QLinearGradient(rect.left(), rect.top(), rect.left(), rect.bottom())
                    if dark:
                        pill_grad.setColorAt(0.0, QColor(68, 70, 80))
                        pill_grad.setColorAt(1.0, QColor(56, 58, 66))
                    else:
                        pill_grad.setColorAt(0.0, QColor(255, 255, 255))
                        pill_grad.setColorAt(1.0, QColor(246, 248, 252))
                    painter.setPen(QPen(QColor(255, 255, 255, 28) if dark else QColor(15, 23, 42, 16), 0.8))
                    painter.setBrush(pill_grad)
                    painter.drawRoundedRect(rect, 6.5, 6.5)
                elif hovered:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(hover_bg)
                    painter.drawRoundedRect(rect, 6.5, 6.5)

                f = item_bold if active else item_font
                painter.setFont(f)
                painter.setPen(accent if active else primary)
                tw = QFontMetricsF(f).horizontalAdvance(label)
                painter.drawText(
                    QPointF(rect.center().x() - tw / 2.0, _shared_baseline(f, rect.center().y(), '中')),
                    label,
                )

        def draw_switch_row(row_rect: QRectF, action_key: str, icon_obj, label: str, enabled: bool):
            hovered = (self._hover_key == ('action', action_key))
            if hovered:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(hover_bg)
                painter.drawRoundedRect(row_rect, 7.5, 7.5)
            rcy = row_rect.center().y()
            icon_color = '#e6e8ee' if dark else '#2e3340'
            _draw_cached_icon(painter, icon_obj, QRectF(row_rect.left() + 8.0, rcy - 6.5, 13.0, 13.0), icon_color, dpr)
            painter.setFont(item_font)
            painter.setPen(primary)
            painter.drawText(QPointF(row_rect.left() + 28.0, _shared_baseline(item_font, rcy, '中')), label)

            sw_w, sw_h = 31.0, 17.0
            sw_rect = QRectF(row_rect.right() - sw_w - 8.0, rcy - sw_h / 2.0, sw_w, sw_h)
            sw_bg = themeColor() if enabled else (QColor(255, 255, 255, 44) if dark else QColor(15, 23, 42, 34))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(sw_bg)
            painter.drawRoundedRect(sw_rect, sw_h / 2.0, sw_h / 2.0)

            knob_r = 5.6
            knob_x = (sw_rect.right() - 2.6 - knob_r) if enabled else (sw_rect.left() + 2.6 + knob_r)
            painter.setBrush(QColor(0, 0, 0, 38 if dark else 26))
            painter.drawEllipse(QPointF(knob_x, sw_rect.center().y() + 0.8), knob_r, knob_r)
            painter.setBrush(QColor('#ffffff'))
            painter.drawEllipse(QPointF(knob_x, sw_rect.center().y()), knob_r, knob_r)

        # 1. 布局形态
        draw_section_title('布局形态', self._orient_track.top())
        draw_segmented(
            self._orient_track,
            [('orientation', 'horizontal', '横向条'), ('orientation', 'vertical', '纵向条')],
            self._owner.orientation,
        )

        # 2. 提词字号
        draw_section_title('提词字号', self._font_track.top())
        draw_segmented(
            self._font_track,
            [('font_size', key, label) for key, label in FONT_SIZE_LABELS],
            self._owner.font_size,
        )

        # 3. 多屏显示
        first_screen_rect = next(r for k, _v, r in self._hit_regions if k == 'screen_mode')
        draw_section_title('显示屏幕', first_screen_rect.top())
        current_screen_mode = self._owner.screen_mode
        for key, label in SCREEN_MODE_LABELS:
            rect = next(r for k, v, r in self._hit_regions if k == 'screen_mode' and v == key)
            active = (key == current_screen_mode)
            hovered = (self._hover_key == ('screen_mode', key))
            if hovered:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(hover_bg)
                painter.drawRoundedRect(rect, 7.5, 7.5)
            cy = rect.center().y()
            f = item_bold if active else item_font
            painter.setFont(f)
            painter.setPen(accent if active else primary)
            painter.drawText(QPointF(rect.left() + 8.0, _shared_baseline(f, cy, '中')), label)
            if active:
                pen = QPen(accent, 1.65)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                cx = rect.right() - 14.0
                painter.drawLine(QPointF(cx - 3.5, cy + 0.2), QPointF(cx - 0.8, cy + 2.8))
                painter.drawLine(QPointF(cx - 0.8, cy + 2.8), QPointF(cx + 4.0, cy - 2.6))

        # 分隔线
        seam = QColor(255, 255, 255, 20) if dark else QColor(15, 23, 42, 14)
        painter.setPen(QPen(seam, 1.0))
        painter.drawLine(QPointF(card.left() + 10.0, self._divider_y), QPointF(card.right() - 10.0, self._divider_y))

        # 4. 放映自动弹出开关行
        auto_rect = next(r for k, v, r in self._hit_regions if k == 'action' and v == 'auto_enter')
        draw_switch_row(auto_rect, 'auto_enter', icons.FluentSystemIcon.SLIDESHOW, '放映自动弹出', self._owner.auto_enter)

        # 5. 防录屏隐藏开关行
        priv_rect = next(r for k, v, r in self._hit_regions if k == 'action' and v == 'privacy')
        draw_switch_row(priv_rect, 'privacy', FluentIcon.HIDE, '防录屏隐藏', self._owner.capture_excluded)

        # 6. 收起为迷你胶囊
        min_rect = next(r for k, v, r in self._hit_regions if k == 'action' and v == 'minimize')
        if self._hover_key == ('action', 'minimize'):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(hover_bg)
            painter.drawRoundedRect(min_rect, 7.5, 7.5)
        mcy = min_rect.center().y()
        icon_color = '#e6e8ee' if dark else '#2e3340'
        _draw_cached_icon(painter, FluentIcon.MINIMIZE, QRectF(min_rect.left() + 8.0, mcy - 6.0, 12.0, 12.0), icon_color, dpr)
        painter.setFont(item_font)
        painter.setPen(primary)
        painter.drawText(QPointF(min_rect.left() + 28.0, _shared_baseline(item_font, mcy, '中')), '收起为迷你胶囊')
        hint_text = '双击把手'
        hw = QFontMetricsF(hint_font).horizontalAdvance(hint_text)
        painter.setFont(hint_font)
        painter.setPen(muted)
        painter.drawText(QPointF(min_rect.right() - hw - 8.0, _shared_baseline(hint_font, mcy, '中')), hint_text)


class _ToastCloseButton(QAbstractButton):
    """提示条右侧极简关闭按钮，绝不抢占焦点。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._hovered = False
        self.setFixedSize(22, 22)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName('关闭提示')
        qconfig.themeChanged.connect(self.update)

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = isDarkTheme()
        if self._hovered or self.isDown():
            if self.isDown():
                bg = QColor(255, 255, 255, 34) if dark else QColor(15, 23, 42, 24)
            else:
                bg = QColor(255, 255, 255, 22) if dark else QColor(15, 23, 42, 14)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawEllipse(QRectF(self.rect()).adjusted(1, 1, -1, -1))
        ink = QColor('#f4f5f7' if dark else '#1b1d22') if self._hovered else QColor('#b8bdc8' if dark else '#666c78')
        pen = QPen(ink, 1.38)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        cx, cy, r = self.width() / 2.0, self.height() / 2.0, 3.6
        painter.drawLine(QPointF(cx - r, cy - r), QPointF(cx + r, cy + r))
        painter.drawLine(QPointF(cx + r, cy - r), QPointF(cx - r, cy + r))


class _CompactToast(QWidget):
    """悬浮控制条下替代主窗口 InfoBar 的轻量提示条，悬停时自动暂停消失计时。"""

    dismissed = Signal()
    hover_changed = Signal(bool)

    _LEVEL_COLORS = {
        'success': ('#1e8e5a', '#4cc38a'),
        'warning': ('#c97a00', '#f0b429'),
        'error': ('#c42b1c', '#f1707a'),
    }

    def __init__(self, width: int, parent=None):
        super().__init__(parent)
        self._owner = parent
        self._level = 'warning'
        self._title = ''
        self._text = ''
        self._hovered = False
        self._body_layout = None
        self.setFixedWidth(width)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_button = _ToastCloseButton(self)
        self.close_button.clicked.connect(self.dismissed.emit)
        qconfig.themeChanged.connect(self.update)

    def enterEvent(self, event):
        self._hovered = True
        self.hover_changed.emit(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.hover_changed.emit(False)
        super().leaveEvent(event)

    def set_toast_width(self, width: int):
        width = max(220, int(width))
        if width != self.width():
            self.setFixedWidth(width)
            self._update_height()
            self.update()

    def set_message(self, level: str, title: str, text: str):
        self._level = level if level in self._LEVEL_COLORS else 'warning'
        self._title = str(title or '').strip()
        self._text = str(text or '').strip()
        self._update_height()
        self.update()

    def _title_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        return font

    def _body_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(12)
        return font

    def _layout_body(self, width: int) -> list:
        if not self._text:
            return []
        layout = QTextLayout(' '.join(self._text.split()), self._body_font())
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        lines = []
        y = 0.0
        lh = QFontMetricsF(self._body_font()).lineSpacing() + 1.0
        while len(lines) < 2:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(max(1, width))
            line.setPosition(QPointF(0.0, y))
            y += lh
            lines.append(line)
        layout.endLayout()
        return [layout, len(lines), lh]

    def _update_height(self):
        text_w = max(40, self.width() - 56)
        title_h = QFontMetricsF(self._title_font()).lineSpacing() if self._title else 0.0
        self._body_layout = self._layout_body(text_w)
        body_h = self._body_layout[1] * self._body_layout[2] if self._body_layout else 0.0
        gap = 2.0 if (title_h and body_h) else 0.0
        height = max(42, math.ceil(title_h + gap + body_h + 18))
        self.setFixedHeight(height)
        self.close_button.move(self.width() - self.close_button.width() - 10, (height - self.close_button.height()) // 2)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        dark = isDarkTheme()

        light_hex, dark_hex = self._LEVEL_COLORS.get(self._level, self._LEVEL_COLORS['warning'])
        bar_color = QColor(dark_hex if dark else light_hex)

        # 左侧状态微染色柔光，提升信息层级同时保持轻盈。
        wash_w = min(110.0, self.width() * 0.45)
        wash = QLinearGradient(0.0, 0.0, wash_w, 0.0)
        wash_start = QColor(bar_color)
        wash_start.setAlpha(28 if dark else 18)
        wash_end = QColor(bar_color)
        wash_end.setAlpha(0)
        wash.setColorAt(0.0, wash_start)
        wash.setColorAt(1.0, wash_end)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(wash)
        painter.drawRoundedRect(QRectF(0.8, 0.8, wash_w, self.height() - 1.6), 11.2, 11.2)

        painter.setBrush(bar_color)
        painter.drawRoundedRect(QRectF(10.0, 9.5, 3.0, self.height() - 19.0), 1.5, 1.5)

        x = 20.0
        title_font = self._title_font()
        title_fm = QFontMetricsF(title_font)
        title_h = title_fm.lineSpacing() if self._title else 0.0
        body = self._body_layout
        body_h = body[1] * body[2] if body else 0.0
        gap = 2.0 if (title_h and body_h) else 0.0
        y = max(8.0, (self.height() - (title_h + gap + body_h)) / 2.0)

        if self._title:
            painter.setFont(title_font)
            painter.setPen(QColor('#f4f5f7' if dark else '#1b1d22'))
            painter.drawText(QPointF(x, y + title_fm.ascent()), self._title)
            y += title_h + gap
        if body:
            painter.setPen(QColor('#c4c8d2' if dark else '#525866'))
            body[0].draw(painter, QPointF(x, y))


class _CompactResizeHandle(QWidget):
    """悬浮控制条的无焦点边缘/边角缩放热区，悬停时点亮对应边框提示且不抢占放映焦点。"""

    _CURSORS = {
        'l': Qt.CursorShape.SizeHorCursor,
        'r': Qt.CursorShape.SizeHorCursor,
        't': Qt.CursorShape.SizeVerCursor,
        'b': Qt.CursorShape.SizeVerCursor,
        'lt': Qt.CursorShape.SizeFDiagCursor,
        'rb': Qt.CursorShape.SizeFDiagCursor,
        'rt': Qt.CursorShape.SizeBDiagCursor,
        'lb': Qt.CursorShape.SizeBDiagCursor,
    }

    def __init__(self, edges: str, owner: CompactFloatingBar, parent=None):
        super().__init__(parent)
        self._edges = edges
        self._owner = owner
        self._hovered = False
        self._pressed = False
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setCursor(self._CURSORS[edges])

    def paintEvent(self, event):
        # 透明热区仅承担命中与光标切换，不额外填充像素，避免子控件独立合成偏移。
        return

    @property
    def edges(self) -> str:
        return self._edges

    @property
    def active(self) -> bool:
        return self._hovered or self._pressed

    def enterEvent(self, event):
        self._hovered = True
        self._owner._on_resize_handle_hover(self._edges, True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._owner._on_resize_handle_hover(self._edges, False)
        super().leaveEvent(event)

    def reset_interaction(self):
        was_hovered = self._hovered
        self._hovered = False
        self._pressed = False
        if was_hovered:
            self._owner._on_resize_handle_hover(self._edges, False)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self._owner._begin_resize(self._edges, event.globalPosition().toPoint())
            self._owner.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._pressed and (event.buttons() & Qt.MouseButton.LeftButton):
            self._owner._update_resize(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._pressed and event.button() == Qt.MouseButton.LeftButton:
            self._pressed = False
            self._owner._end_resize()
            self._owner.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = False
            self._owner._cancel_resize()
            self._owner.reset_custom_size()
            self._owner.update()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


def _close_tracked_tooltips(tips: list[QWidget]):
    for tip in list(tips):
        if tip is not None and isValid(tip):
            tip.hide()
            tip.close()
            tip.deleteLater()
    tips.clear()


def _ease_out_cubic(t: float) -> float:
    inv = 1.0 - max(0.0, min(1.0, t))
    return 1.0 - inv * inv * inv


def _ease_out_quart(t: float) -> float:
    inv = 1.0 - max(0.0, min(1.0, t))
    inv2 = inv * inv
    return 1.0 - inv2 * inv2


def _lerp_rect(a: QRectF, b: QRectF, t: float) -> QRectF:
    return QRectF(
        a.left() + (b.left() - a.left()) * t,
        a.top() + (b.top() - a.top()) * t,
        a.width() + (b.width() - a.width()) * t,
        a.height() + (b.height() - a.height()) * t,
    )


def _lerp_point(a: QPointF, b: QPointF, t: float) -> QPointF:
    return QPointF(
        a.x() + (b.x() - a.x()) * t,
        a.y() + (b.y() - a.y()) * t,
    )


@dataclass
class _CardLayoutPlan:
    """单次纯布局计算产物：描述目标窗口外框与所有子卡片精确坐标。"""

    win_rect: QRect
    body_rect: QRectF
    pill_pos: QPoint
    drawer_pos: QPoint
    toast_pos: QPoint | None
    radius: float


@dataclass
class _CardTransition:
    """固定透明画布上的形态过渡状态（讲稿抽屉展开/收起、完整条↔迷你胶囊切换）。"""

    kind: str
    start_time: float
    duration: float
    ease_power: int
    canvas_rect: QRect
    start_body: QRectF
    end_body: QRectF
    start_radius: float
    end_radius: float
    start_pill_local: QRectF
    end_pill_local: QRectF
    final_plan: _CardLayoutPlan
    expanding: bool = True
    vertical: bool = False
    opens_downward: bool = True
    opens_rightward: bool = False
    drawer_pixmap: QPixmap | None = None
    drawer_full_size: tuple[int, int] = (0, 0)
    start_content: QPixmap | None = None
    end_content: QPixmap | None = None
    origin_ctrl_rect: QRect | None = None
    start_toast_pos: QPointF | None = None
    end_toast_pos: QPointF | None = None
    progress: float = 0.0
    eased: float = 0.0
    last_dirty_rect: QRect | None = None

    @property
    def canvas_origin(self) -> QPoint:
        return self.canvas_rect.topLeft()

    def current_body(self) -> QRectF:
        return _lerp_rect(self.start_body, self.end_body, self.eased)

    def current_radius(self) -> float:
        return self.start_radius + (self.end_radius - self.start_radius) * self.eased

    def current_pill_rect(self) -> QRectF:
        return _lerp_rect(self.start_pill_local, self.end_pill_local, self.eased)

    def current_drawer_rect(self, cur_body: QRectF, cur_pill: QRectF) -> QRectF:
        if self.vertical:
            if self.opens_rightward:
                return QRectF(
                    cur_pill.right(),
                    cur_body.top(),
                    max(0.0, cur_body.right() - cur_pill.right()),
                    cur_body.height(),
                )
            return QRectF(
                cur_body.left(),
                cur_body.top(),
                max(0.0, cur_pill.left() - cur_body.left()),
                cur_body.height(),
            )
        if self.opens_downward:
            return QRectF(
                cur_body.left(),
                cur_pill.bottom(),
                cur_body.width(),
                max(0.0, cur_body.bottom() - cur_pill.bottom()),
            )
        return QRectF(
            cur_body.left(),
            cur_body.top(),
            cur_body.width(),
            max(0.0, cur_pill.top() - cur_body.top()),
        )


class CompactFloatingBar(QWidget):
    """无焦点置顶的悬浮控制条（横纵一体化卡片、自由缩放、实时跟随放映与点击动画、迷你胶囊与无焦点跳页）。"""

    _no_global_tooltips = True

    play_toggled = Signal()
    prev_requested = Signal()
    next_requested = Signal()
    replay_requested = Signal()
    page_jump_requested = Signal(int)
    restore_requested = Signal()
    show_script_changed = Signal(bool)
    hide_capture_changed = Signal(bool)
    orientation_changed = Signal(str)
    screen_mode_changed = Signal(str)
    font_size_changed = Signal(str)
    auto_enter_changed = Signal(bool)
    position_changed = Signal(dict)
    size_changed = Signal(dict)

    _SHADOW_PAD = 12
    _H_WIDTH = 400
    _H_MIN_WIDTH = 380
    _H_MAX_WIDTH = 780
    _H_MAX_SCRIPT_HEIGHT = 420
    _H_CTRL_HEIGHT = 48
    _H_MINI_WIDTH = 172
    _H_MINI_HEIGHT = 36
    _V_CTRL_WIDTH = 54
    _V_CTRL_HEIGHT = 396
    _V_MIN_HEIGHT = 344
    _V_MAX_HEIGHT = 680
    _V_MINI_WIDTH = 44
    _V_MINI_HEIGHT = 152
    _V_SCRIPT_WIDTH = 260
    _V_MIN_SCRIPT_WIDTH = 180
    _V_MAX_SCRIPT_WIDTH = 520
    _V_COLLAPSED_TOAST_WIDTH = 264
    _RESIZE_OUTER = 8
    _RESIZE_INNER = 5
    _RESIZE_CORNER = 8
    _CARD_RADIUS = 16.0
    _V_PILL_RADIUS = 22.0
    _TOAST_GAP = 8
    _EDGE_MARGIN = 12
    _SNAP_DISTANCE = 18
    _ACTIVE_OPACITY = 0.98
    _IDLE_OPACITY = 0.80
    _PULSE_PERIOD = 1.8
    _SCRIPT_EXPAND_DURATION = 0.185
    _SCRIPT_COLLAPSE_DURATION = 0.150
    _MINI_COLLAPSE_DURATION = 0.185
    _MINI_EXPAND_DURATION = 0.205

    def __init__(self, context, parent=None):
        super().__init__(parent)
        self.ctx = context
        self._state = CompactPlaybackState()
        self._progress = 0.0
        self._hovered_resize_edges = ''
        self._in_relayout = False
        self._handles_need_raise = True
        self._transition: _CardTransition | None = None
        self._pulse_origin = time.monotonic() - 0.32 * self._PULSE_PERIOD
        self._toast_remaining_ms = 0
        self._tooltip_filters: list[_CompactToolTipFilter] = []
        self._tracked_tooltips: list[QWidget] = []

        settings = context.app_settings if context is not None else None
        self._show_script = bool(settings.get('compact_mode_show_script')) if settings else False
        self._capture_excluded = bool(settings.get('compact_mode_hide_capture')) if settings else False
        self._auto_enter = bool(settings.get('compact_mode_auto_enter')) if settings else False
        saved_orient = str(settings.get('compact_mode_orientation') or 'horizontal') if settings else 'horizontal'
        self._orientation = saved_orient if saved_orient in ORIENTATIONS else 'horizontal'
        saved_screen = str(settings.get('compact_mode_screen') or 'slideshow') if settings else 'slideshow'
        self._screen_mode_value = saved_screen if saved_screen in SCREEN_MODES else 'slideshow'
        saved_font = str(settings.get('compact_mode_font_size') or 'medium') if settings else 'medium'
        self._font_size = saved_font if saved_font in FONT_SIZES else 'medium'

        self._h_width = self._H_WIDTH
        self._h_script_height: int | None = None
        self._v_height = self._V_CTRL_HEIGHT
        self._v_script_width = self._V_SCRIPT_WIDTH

        self._minimized_pill = False
        self._hovered = False
        self._dragging = False
        self._drag_press_global = QPoint()
        self._drag_origin = QPoint()
        self._drag_moved = False
        self._resizing = False
        self._resize_edges = ''
        self._resize_press_global = QPoint()
        self._resize_start_body = QRect()
        self._resize_bounds = QRect()
        self._resize_changed = False
        self._resize_origin_moved = False
        self._shutting_down = False
        self._positioned = False
        self._opens_downward = True
        self._opens_rightward = False
        self._toast_visible = False
        self._body_rect = QRectF()
        self._capture_tracker = _Win32CaptureReleaseTracker()

        self.setObjectName('CompactFloatingBar')
        self.setWindowTitle('悬浮控制条')
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.ArrowCursor)

        self._pill_widget = QWidget(self)
        self._pill_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._pill_widget.setMouseTracking(True)
        self._build_pill_controls()

        self._script_drawer = _ScriptDrawer(self)
        self._script_drawer.set_font_size(self._font_size)
        self._script_drawer.setVisible(self._effective_show_script())
        self._load_saved_size(settings.get('compact_mode_size') if settings else None)

        self._toast = _CompactToast(self._h_width, self)
        self._toast.hide()
        self._toast.dismissed.connect(self.dismiss_toast)
        self._toast.hover_changed.connect(self._on_toast_hover_changed)

        self._resize_handles = {
            edges: _CompactResizeHandle(edges, self, self)
            for edges in ('l', 'r', 't', 'b', 'lt', 'rt', 'lb', 'rb')
        }

        self._page_popup = _PageJumpPopup(self)
        self._page_popup.page_selected.connect(self.page_jump_requested.emit)
        self._page_popup.closed.connect(lambda: self.status_indicator.set_popup_open(False))

        self._more_popup = _CompactMorePopup(self)
        self._more_popup.closed.connect(lambda: self.more_button.set_active_highlight(False))

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self.dismiss_toast)

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(40)
        self._pulse_timer.timeout.connect(self._on_pulse_tick)

        self._transition_timer = QTimer(self)
        self._transition_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._transition_timer.setInterval(16)
        self._transition_timer.timeout.connect(self._on_transition_tick)

        self._opacity_anim = QPropertyAnimation(self, b'windowOpacity', self)
        self._opacity_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.setWindowOpacity(self._ACTIVE_OPACITY)

        self._apply_orientation_layout()
        self._relayout_cards(anchor_pill=False)

        tracked_tips = self._tracked_tooltips
        tracked_popups = (self._page_popup, self._more_popup)

        def _cleanup_owned_windows(_=None, tips=tracked_tips, popups=tracked_popups):
            _close_tracked_tooltips(tips)
            for popup in popups:
                if isValid(popup):
                    popup.close()
                    popup.deleteLater()

        self.destroyed.connect(_cleanup_owned_windows)
        self._theme_signals_connected = True
        qconfig.themeChanged.connect(self._on_theme_changed)
        qconfig.themeColorChanged.connect(self._on_theme_changed)

    def _on_theme_changed(self, *_):
        if self._transition is not None:
            self.finish_transition()
        self.update()

    def pulse_phase(self) -> float:
        """返回准备态旋转与扫光使用的 [0, 1) 相位。"""
        elapsed = max(0.0, time.monotonic() - self._pulse_origin)
        return (elapsed % self._PULSE_PERIOD) / self._PULSE_PERIOD

    def _needs_pulse(self) -> bool:
        return (not self._shutting_down) and self.isVisible() and bool(self._state.preparing)

    def _sync_pulse_timer(self):
        if self._needs_pulse():
            if not self._pulse_timer.isActive():
                self._pulse_origin = time.monotonic() - 0.32 * self._PULSE_PERIOD
                self._pulse_timer.start()
        elif self._pulse_timer.isActive():
            self._pulse_timer.stop()

    def _on_pulse_tick(self):
        if not self._needs_pulse():
            self._pulse_timer.stop()
            return
        self.play_button.update()
        rect = self._progress_dirty_rect()
        if not rect.isEmpty():
            self.update(rect)

    def _on_resize_handle_hover(self, edges: str, entered: bool):
        prev = self._hovered_resize_edges
        if entered:
            new_edges = edges
        else:
            new_edges = next((e for e, h in self._resize_handles.items() if h._hovered), '')
        if new_edges == prev:
            return
        self._hovered_resize_edges = new_edges
        for edge_key in (prev, new_edges):
            if edge_key:
                rect = self._resize_edge_dirty_rect(edge_key)
                if not rect.isEmpty():
                    self.update(rect)

    def _on_toast_hover_changed(self, hovered: bool):
        if not self._toast_visible:
            return
        if hovered:
            if self._toast_timer.isActive():
                self._toast_remaining_ms = max(600, self._toast_timer.remainingTime())
                self._toast_timer.stop()
        elif self._toast_remaining_ms > 0:
            self._toast_timer.start(self._toast_remaining_ms)

    def _load_saved_size(self, saved):
        if not isinstance(saved, dict):
            return
        try:
            if 'h_width' in saved:
                self._h_width = max(self._H_MIN_WIDTH, min(self._H_MAX_WIDTH, int(saved['h_width'])))
        except (TypeError, ValueError):
            pass
        try:
            if saved.get('h_script_height') is not None:
                min_h = self._script_drawer.min_horizontal_height()
                self._h_script_height = max(min_h, min(self._H_MAX_SCRIPT_HEIGHT, int(saved['h_script_height'])))
        except (TypeError, ValueError):
            pass
        try:
            if 'v_height' in saved:
                self._v_height = max(self._V_MIN_HEIGHT, min(self._V_MAX_HEIGHT, int(saved['v_height'])))
        except (TypeError, ValueError):
            pass
        try:
            if 'v_script_width' in saved:
                self._v_script_width = max(
                    self._V_MIN_SCRIPT_WIDTH,
                    min(self._V_MAX_SCRIPT_WIDTH, int(saved['v_script_width'])),
                )
        except (TypeError, ValueError):
            pass

    def _effective_h_script_height(self) -> int:
        if self._h_script_height is None:
            return self._script_drawer._horizontal_height()
        return max(self._script_drawer.min_horizontal_height(), self._h_script_height)

    def _update_status_max_width(self):
        self.status_indicator.set_max_horizontal_width(max(56, min(128, self._h_width - 278)))

    def _serialize_size(self) -> dict:
        data = {
            'h_width': int(self._h_width),
            'v_height': int(self._v_height),
            'v_script_width': int(self._v_script_width),
        }
        if self._h_script_height is not None:
            data['h_script_height'] = int(self._h_script_height)
        return data

    def _build_pill_controls(self):
        self.grip = _CompactGrip(self, self._pill_widget)
        self.status_indicator = _CompactStatusIndicator(self, self._pill_widget)
        self.expand_capsule_button = _MiniCapsuleButton(self, self._pill_widget)
        self.expand_capsule_button.hide()

        self.left_separator = _PillSeparator(self._pill_widget)
        self.prev_button = _CompactStepButton(backward=True, owner=self, parent=self._pill_widget)
        self.play_button = _CompactPlayButton(owner=self, parent=self._pill_widget)
        self.next_button = _CompactStepButton(backward=False, owner=self, parent=self._pill_widget)
        self.replay_button = _CompactToolButton(
            icons.SystemIcon.RESET,
            '重播本页',
            owner=self,
            icon_size=13.0,
            parent=self._pill_widget,
        )

        self.right_separator = _PillSeparator(self._pill_widget)
        self.script_button = _CompactToolButton(
            icons.SystemIcon.DOCUMENT,
            '显示当前讲稿',
            owner=self,
            checkable=True,
            icon_size=13.5,
            parent=self._pill_widget,
        )
        self.more_button = _CompactToolButton(
            icons.SystemIcon.MORE,
            '更多选项',
            owner=self,
            icon_size=14.0,
            parent=self._pill_widget,
        )
        self.restore_button = _CompactToolButton(
            FluentIcon.FULL_SCREEN,
            '返回主窗口',
            owner=self,
            icon_size=13.0,
            parent=self._pill_widget,
        )

        self.script_button.setChecked(self._show_script)
        self._refresh_script_button_tip()

        self.status_indicator.clicked.connect(self.open_page_jump_popup)
        self.expand_capsule_button.clicked.connect(lambda: self.set_minimized_pill(False))
        self.prev_button.clicked.connect(self.prev_requested.emit)
        self.play_button.clicked.connect(self.play_toggled.emit)
        self.next_button.clicked.connect(self.next_requested.emit)
        self.replay_button.clicked.connect(self.replay_requested.emit)
        self.script_button.toggled.connect(self.set_script_visible)
        self.more_button.clicked.connect(self.open_more_popup)
        self.restore_button.clicked.connect(self.restore_requested.emit)

    def _effective_show_script(self) -> bool:
        return (not self._minimized_pill) and self._show_script

    def _full_mode_widgets(self):
        return (
            self.status_indicator,
            self.left_separator,
            self.prev_button,
            self.play_button,
            self.next_button,
            self.replay_button,
            self.right_separator,
            self.script_button,
            self.more_button,
            self.restore_button,
        )

    def _apply_orientation_layout(self):
        vertical = self._orientation == 'vertical'
        minimized = self._minimized_pill
        self.grip.set_layout_mode(vertical=vertical, minimized=minimized)
        self.status_indicator.set_vertical(vertical)
        self.expand_capsule_button.set_vertical(vertical)
        self.left_separator.set_mode(vertical=vertical, mini=minimized)
        self.right_separator.set_mode(vertical=vertical, mini=minimized)
        self.prev_button.set_vertical(vertical)
        self.next_button.set_vertical(vertical)
        self.prev_button.set_mini(minimized)
        self.play_button.set_mini(minimized)
        self.next_button.set_mini(minimized)

        if minimized:
            for widget in (
                self.status_indicator,
                self.left_separator,
                self.replay_button,
                self.script_button,
                self.more_button,
                self.restore_button,
            ):
                widget.hide()
            for widget in (
                self.grip,
                self.prev_button,
                self.play_button,
                self.next_button,
                self.right_separator,
                self.expand_capsule_button,
            ):
                widget.show()
            if vertical:
                self._pill_widget.setFixedSize(self._V_MINI_WIDTH, self._V_MINI_HEIGHT)
            else:
                self._pill_widget.setFixedSize(self._H_MINI_WIDTH, self._H_MINI_HEIGHT)
            self._layout_pill_controls()
            self._script_drawer.hide()
            return

        self.expand_capsule_button.hide()
        self.grip.show()
        for widget in self._full_mode_widgets():
            widget.show()

        if vertical:
            self._pill_widget.setFixedSize(self._V_CTRL_WIDTH, self._v_height)
            self._script_drawer.set_mode(vertical=True, width=self._v_script_width, height=self._v_height)
        else:
            self._pill_widget.setFixedSize(self._h_width, self._H_CTRL_HEIGHT)
            self._update_status_max_width()
            self._script_drawer.set_mode(
                vertical=False,
                width=self._h_width,
                height=self._effective_h_script_height(),
            )

        self._layout_pill_controls()
        self._script_drawer.setVisible(self._effective_show_script())

    def _layout_pill_controls(self):
        """按整条几何尺寸精确定位控件，使核心播放/翻页区始终居中于整条控制栏。"""
        w = self._pill_widget.width()
        h = self._pill_widget.height()
        vertical = self._orientation == 'vertical'

        if self._minimized_pill:
            if vertical:
                cx = w / 2.0

                def place_v(widget: QWidget, y: float):
                    widget.move(round(cx - widget.width() / 2.0), round(y))

                items = (
                    (self.grip, 3.0),
                    (self.prev_button, 3.0),
                    (self.play_button, 3.0),
                    (self.next_button, 5.0),
                    (self.right_separator, 4.0),
                    (self.expand_capsule_button, 0.0),
                )
                y = 6.0
                for widget, gap in items:
                    place_v(widget, y)
                    y += widget.height() + gap
            else:
                cy = h / 2.0

                def place_h(widget: QWidget, x: float):
                    widget.move(round(x), round(cy - widget.height() / 2.0))

                items = (
                    (self.grip, 2.0),
                    (self.prev_button, 2.0),
                    (self.play_button, 2.0),
                    (self.next_button, 4.0),
                    (self.right_separator, 4.0),
                    (self.expand_capsule_button, 0.0),
                )
                x = 6.0
                for widget, gap in items:
                    place_h(widget, x)
                    x += widget.width() + gap
            return

        if vertical:
            cx = w / 2.0

            def place_v(widget: QWidget, y: float):
                widget.move(round(cx - widget.width() / 2.0), round(y))

            # 顶部区：把手 + 页码状态 + 分隔线
            y = 8.0
            place_v(self.grip, y)
            y += self.grip.height() + 2.0
            place_v(self.status_indicator, y)
            y += self.status_indicator.height() + 5.0
            place_v(self.left_separator, y)
            top_end = y + self.left_separator.height()

            # 底部区
            y = h - 10.0
            bottom_items = (
                (self.restore_button, 2.0),
                (self.more_button, 2.0),
                (self.script_button, 2.0),
                (self.replay_button, 6.0),
                (self.right_separator, 0.0),
            )
            for widget, gap in bottom_items:
                y -= widget.height()
                place_v(widget, y)
                y -= gap
            bot_start = y

            step_gap = 4.0
            center_h = self.prev_button.height() + step_gap + self.play_button.height() + step_gap + self.next_button.height()
            half_c = center_h / 2.0
            min_gap = 6.0
            min_cy = top_end + min_gap + half_c
            max_cy = bot_start - min_gap - half_c
            center_y = max(min_cy, min(max_cy, h / 2.0)) if min_cy <= max_cy else (top_end + bot_start) / 2.0
            play_y = center_y - self.play_button.height() / 2.0
            place_v(self.prev_button, play_y - step_gap - self.prev_button.height())
            place_v(self.play_button, play_y)
            place_v(self.next_button, play_y + self.play_button.height() + step_gap)
        else:
            cy = h / 2.0

            def place_h(widget: QWidget, x: float):
                widget.move(round(x), round(cy - widget.height() / 2.0))

            # 左侧区
            x = 8.0
            place_h(self.grip, x)
            x += self.grip.width() + 2.0
            place_h(self.status_indicator, x)
            x += self.status_indicator.width() + 6.0
            place_h(self.left_separator, x)
            left_end = x + self.left_separator.width()

            # 右侧区
            x = w - 10.0
            right_items = (
                (self.restore_button, 2.0),
                (self.more_button, 2.0),
                (self.script_button, 2.0),
                (self.replay_button, 6.0),
                (self.right_separator, 0.0),
            )
            for widget, gap in right_items:
                x -= widget.width()
                place_h(widget, x)
                x -= gap
            right_start = x

            # 核心区居中于整条控制栏中轴
            step_gap = 4.0
            center_w = self.prev_button.width() + step_gap + self.play_button.width() + step_gap + self.next_button.width()
            half_c = center_w / 2.0
            min_gap = 6.0
            min_cx = left_end + min_gap + half_c
            max_cx = right_start - min_gap - half_c
            center_x = max(min_cx, min(max_cx, w / 2.0)) if min_cx <= max_cx else (left_end + right_start) / 2.0
            play_x = center_x - self.play_button.width() / 2.0
            place_h(self.prev_button, play_x - step_gap - self.prev_button.width())
            place_h(self.play_button, play_x)
            place_h(self.next_button, play_x + self.play_button.width() + step_gap)

    # 只读属性与方向查询

    @property
    def capture_excluded(self) -> bool:
        return self._capture_excluded

    @property
    def script_visible(self) -> bool:
        return self._show_script

    @property
    def orientation(self) -> str:
        return self._orientation

    @property
    def screen_mode(self) -> str:
        return self._screen_mode_value

    @property
    def font_size(self) -> str:
        return self._font_size

    @property
    def auto_enter(self) -> bool:
        return self._auto_enter

    @property
    def minimized_pill(self) -> bool:
        return self._minimized_pill

    def is_dragging(self) -> bool:
        return self._dragging

    def is_resizing(self) -> bool:
        return self._resizing

    def is_transitioning(self) -> bool:
        return self._transition is not None

    def has_open_popup(self) -> bool:
        return self._page_popup.isVisible() or self._more_popup.isVisible()

    def opens_downward(self) -> bool:
        return self._opens_downward

    def opens_rightward(self) -> bool:
        return self._opens_rightward

    def control_global_top_left(self) -> QPoint:
        return self.pos() + self._pill_widget.pos()

    def _update_opening_directions_for_point(self, center: QPoint, screen=None):
        screen = screen or self._screen_for_point(center)
        if screen is None:
            self._opens_downward = True
            self._opens_rightward = False
            return
        geom = screen.availableGeometry()
        self._opens_downward = center.y() <= geom.top() + int(geom.height() * 0.62)
        self._opens_rightward = center.x() < geom.left() + geom.width() // 2

    def _compute_opening_directions(self):
        ctrl_top_left = self.control_global_top_left()
        center = ctrl_top_left + QPoint(self._pill_widget.width() // 2, self._pill_widget.height() // 2)
        self._update_opening_directions_for_point(center)

    def _body_radius_for(self, body: QRectF, *, show_script: bool | None = None) -> float:
        expanded = self._effective_show_script() if show_script is None else bool(show_script)
        if expanded:
            return self._CARD_RADIUS
        if self._orientation == 'vertical':
            return min(self._V_PILL_RADIUS, body.width() / 2.0)
        return body.height() / 2.0

    def _solve_card_layout(
        self,
        *,
        anchor_pill: bool,
        recompute_directions: bool = True,
        target_body_top_left: QPoint | None = None,
        target_pill_global: QPoint | None = None,
    ) -> _CardLayoutPlan:
        """纯几何计算目标窗口外框及各子卡片位置，不直接改动顶层窗口尺寸与坐标。"""
        ctrl_global = (
            target_pill_global
            if target_pill_global is not None
            else (self.control_global_top_left() if anchor_pill else None)
        )
        if recompute_directions and target_pill_global is None and (anchor_pill or self._positioned):
            self._compute_opening_directions()

        pad = self._SHADOW_PAD
        ctrl_w = self._pill_widget.width()
        ctrl_h = self._pill_widget.height()
        show_script = self._effective_show_script()
        drawer_pos = QPoint(0, 0)
        toast_pos: QPoint | None = None

        if self._orientation == 'vertical':
            body_w = ctrl_w + (self._script_drawer.width() if show_script else 0)
            body_h = ctrl_h
            toast_w = body_w if show_script else self._V_COLLAPSED_TOAST_WIDTH
            self._toast.set_toast_width(toast_w)
            toast_h = self._toast.height() if self._toast_visible else 0

            content_w = max(body_w, toast_w if self._toast_visible else body_w)
            if self._opens_rightward:
                body_x = pad
                toast_x = pad
            else:
                body_x = pad + content_w - body_w
                toast_x = pad + content_w - toast_w

            toast_below = self._opens_downward
            if self._toast_visible and not toast_below:
                toast_y = pad
                body_y = pad + toast_h + self._TOAST_GAP
                total_h = body_y + body_h + pad
            else:
                body_y = pad
                toast_y = body_y + body_h + self._TOAST_GAP
                total_h = (toast_y + toast_h + pad) if self._toast_visible else (body_y + body_h + pad)

            if show_script:
                if self._opens_rightward:
                    pill_pos = QPoint(body_x, body_y)
                    drawer_pos = QPoint(body_x + ctrl_w, body_y)
                else:
                    drawer_pos = QPoint(body_x, body_y)
                    pill_pos = QPoint(body_x + self._script_drawer.width(), body_y)
            else:
                pill_pos = QPoint(body_x, body_y)

            if self._toast_visible:
                toast_pos = QPoint(toast_x, toast_y)

            body_rect = QRectF(body_x, body_y, body_w, body_h)
            total_w = content_w + pad * 2
        else:
            body_w = ctrl_w
            script_h = self._script_drawer.height() if show_script else 0
            body_h = ctrl_h + script_h
            toast_w = max(body_w, self._V_COLLAPSED_TOAST_WIDTH) if self._minimized_pill else body_w
            self._toast.set_toast_width(toast_w)
            toast_h = self._toast.height() if self._toast_visible else 0
            content_w = max(body_w, toast_w if self._toast_visible else body_w)

            if self._opens_rightward:
                body_x = pad
                toast_x = pad
            else:
                body_x = pad + content_w - body_w
                toast_x = pad + content_w - toast_w

            if self._opens_downward:
                body_y = pad
                pill_pos = QPoint(body_x, body_y)
                if show_script:
                    drawer_pos = QPoint(body_x, body_y + ctrl_h)
                if self._toast_visible:
                    toast_pos = QPoint(toast_x, body_y + body_h + self._TOAST_GAP)
                    total_h = body_y + body_h + self._TOAST_GAP + toast_h + pad
                else:
                    total_h = body_y + body_h + pad
            else:
                if self._toast_visible:
                    toast_pos = QPoint(toast_x, pad)
                    body_y = pad + toast_h + self._TOAST_GAP
                else:
                    body_y = pad
                if show_script:
                    drawer_pos = QPoint(body_x, body_y)
                    pill_pos = QPoint(body_x, body_y + script_h)
                else:
                    pill_pos = QPoint(body_x, body_y)
                total_h = body_y + body_h + pad

            body_rect = QRectF(body_x, body_y, body_w, body_h)
            total_w = content_w + pad * 2

        if target_body_top_left is not None:
            win_pos = target_body_top_left - body_rect.topLeft().toPoint()
        elif ctrl_global is not None:
            win_pos = self._clamp_window_pos(
                ctrl_global - pill_pos,
                win_size=(total_w, total_h),
                pill_offset=pill_pos,
            )
        else:
            win_pos = self.pos()

        return _CardLayoutPlan(
            win_rect=QRect(win_pos.x(), win_pos.y(), total_w, total_h),
            body_rect=body_rect,
            pill_pos=pill_pos,
            drawer_pos=drawer_pos,
            toast_pos=toast_pos,
            radius=self._body_radius_for(body_rect, show_script=show_script),
        )

    def _apply_window_geometry(self, rect: QRect):
        size_changed = (self.width() != rect.width() or self.height() != rect.height())
        pos_changed = (self.pos() != rect.topLeft())
        if not size_changed and not pos_changed:
            return
        if size_changed and pos_changed:
            self.setMinimumSize(min(self.width(), rect.width()), min(self.height(), rect.height()))
            self.setMaximumSize(max(self.width(), rect.width()), max(self.height(), rect.height()))
            self.setGeometry(rect)
            self.setFixedSize(rect.size())
        elif size_changed:
            self.setFixedSize(rect.size())
        else:
            self.move(rect.topLeft())

    def _apply_layout_plan(self, plan: _CardLayoutPlan):
        self._in_relayout = True
        try:
            self._pill_widget.move(plan.pill_pos)
            if self._effective_show_script():
                self._script_drawer.move(plan.drawer_pos)
            if self._toast_visible and plan.toast_pos is not None:
                self._toast.move(plan.toast_pos)
            self._body_rect = QRectF(plan.body_rect)
            self._apply_window_geometry(plan.win_rect)
            self._layout_resize_handles()
        finally:
            self._in_relayout = False

    def _relayout_cards(self, *, anchor_pill: bool, recompute_directions: bool = True,
                        target_body_top_left: QPoint | None = None,
                        target_pill_global: QPoint | None = None):
        """将控制条与讲稿区排布在同一张连续卡片内，并锁定控制区在屏幕上的位置。"""
        if self._transition is not None:
            self._cancel_transition_state()
        plan = self._solve_card_layout(
            anchor_pill=anchor_pill,
            recompute_directions=recompute_directions,
            target_body_top_left=target_body_top_left,
            target_pill_global=target_pill_global,
        )
        self._apply_layout_plan(plan)
        self.update()

    def _layout_resize_handles(self):
        """将透明无焦点缩放热区贴合主卡片边界排布，不覆盖任何按钮或滚轮条。"""
        if self._minimized_pill or self._transition is not None:
            for handle in self._resize_handles.values():
                if not handle.isHidden():
                    handle.hide()
            return

        rect = self._body_rect.toRect()
        outer = self._RESIZE_OUTER
        inner = self._RESIZE_INNER
        thick = outer + inner
        corner = self._RESIZE_CORNER
        show_script = self._effective_show_script()

        allow_h = (self._orientation == 'horizontal') or show_script
        allow_v = (self._orientation == 'vertical') or show_script
        allow_corners = allow_h and allow_v

        left_x = rect.left() - outer
        right_x = rect.right() - inner + 1
        top_y = rect.top() - outer
        bottom_y = rect.bottom() - inner + 1

        c_inset_x = corner if allow_corners else 6
        c_inset_y = corner if allow_corners else 4
        edge_x = rect.left() + c_inset_x
        edge_w = max(8, rect.width() - c_inset_x * 2)
        edge_y = rect.top() + c_inset_y
        edge_h = max(8, rect.height() - c_inset_y * 2)

        geometries = {
            'l': QRect(left_x, edge_y, thick, edge_h) if allow_h else None,
            'r': QRect(right_x, edge_y, thick, edge_h) if allow_h else None,
            't': QRect(edge_x, top_y, edge_w, thick) if allow_v else None,
            'b': QRect(edge_x, bottom_y, edge_w, thick) if allow_v else None,
            'lt': QRect(left_x, top_y, corner + outer, corner + outer) if allow_corners else None,
            'rt': QRect(rect.right() - corner + 1, top_y, corner + outer, corner + outer) if allow_corners else None,
            'lb': QRect(left_x, rect.bottom() - corner + 1, corner + outer, corner + outer) if allow_corners else None,
            'rb': QRect(
                rect.right() - corner + 1,
                rect.bottom() - corner + 1,
                corner + outer,
                corner + outer,
            ) if allow_corners else None,
        }

        # 先抬升边缘热区、再抬升边角热区，使视觉堆叠与命中优先级完全一致；无可见性变化时跳过重复 raise_。
        changed_vis = False
        for edges in ('l', 'r', 't', 'b', 'lt', 'rt', 'lb', 'rb'):
            handle = self._resize_handles[edges]
            geom = geometries[edges]
            if geom is None:
                if not handle.isHidden():
                    handle.hide()
            else:
                if handle.geometry() != geom:
                    handle.setGeometry(geom)
                if handle.isHidden():
                    handle.show()
                    changed_vis = True
        if changed_vis or self._handles_need_raise:
            for edges in ('l', 'r', 't', 'b', 'lt', 'rt', 'lb', 'rb'):
                if geometries[edges] is not None:
                    self._resize_handles[edges].raise_()
            self._handles_need_raise = False
        if self._toast_visible:
            self._toast.raise_()

    def _pill_rect(self) -> QRectF:
        return QRectF(self._pill_widget.geometry())

    def _drawer_rect(self) -> QRectF:
        return QRectF(self._script_drawer.geometry())

    def _toast_rect(self) -> QRectF:
        return QRectF(self._toast.geometry())

    def _apply_win32_styles(self):
        hwnd = int(self.winId())
        apply_no_activate_topmost(hwnd)
        set_capture_excluded(hwnd, self._capture_excluded)

    def ensure_topmost(self):
        if self.isVisible():
            raise_topmost_no_activate(int(self.winId()))

    def _register_tooltip_filter(self, flt: _CompactToolTipFilter):
        if flt not in self._tooltip_filters:
            self._tooltip_filters.append(flt)

    def _track_tooltip_widget(self, tip: QWidget):
        if tip not in self._tracked_tooltips:
            self._tracked_tooltips.append(tip)

    def hide_tooltips(self, *, except_filter: _CompactToolTipFilter | None = None):
        alive: list[_CompactToolTipFilter] = []
        for flt in self._tooltip_filters:
            if not isValid(flt):
                continue
            alive.append(flt)
            if flt is not except_filter:
                flt.hideToolTip()
        self._tooltip_filters = alive

    def _hide_stale_disabled_tooltips(self, global_pos: QPoint):
        for flt in list(self._tooltip_filters):
            if not isValid(flt) or flt.isEnter:
                continue
            tip = flt._tooltip
            parent = flt.parent()
            if tip is None or not isValid(tip) or not tip.isVisible():
                continue
            if parent is None or not isValid(parent) or not parent.rect().contains(parent.mapFromGlobal(global_pos)):
                flt.hideToolTip()

    def _dispose_tooltips(self):
        for flt in list(self._tooltip_filters):
            if isValid(flt):
                flt.dispose()
        self._tooltip_filters.clear()
        _close_tracked_tooltips(self._tracked_tooltips)

    def close_popups(self):
        self.hide_tooltips()
        self._page_popup.hide_popup()
        self._more_popup.hide_popup()

    def _clear_child_hover_states(self):
        for widget in (
            self.status_indicator,
            self.expand_capsule_button,
            self.prev_button,
            self.play_button,
            self.next_button,
            self.replay_button,
            self.script_button,
            self.more_button,
            self.restore_button,
        ):
            widget.clear_hover()
        if self.grip._hovered:
            self.grip._hovered = False
            self.grip.update()
        for handle in self._resize_handles.values():
            handle._hovered = False
        prev_edges = self._hovered_resize_edges
        self._hovered_resize_edges = ''
        if prev_edges:
            rect = self._resize_edge_dirty_rect(prev_edges)
            if not rect.isEmpty():
                self.update(rect)

    def _cancel_active_interactions(self):
        self._capture_tracker.reset()
        self.grip.reset_interaction()
        for handle in self._resize_handles.values():
            handle.reset_interaction()
        if self._dragging:
            self._cancel_drag()
        if self._resizing:
            self._cancel_resize()
        self.update()

    def _desired_cursor_at(self, local_pos: QPoint) -> Qt.CursorShape:
        if self._resizing:
            return _CompactResizeHandle._CURSORS.get(self._resize_edges, Qt.CursorShape.ArrowCursor)
        if self._dragging:
            return Qt.CursorShape.ClosedHandCursor
        if self._toast_visible and self._toast.isVisible() and self._toast.geometry().contains(local_pos):
            toast_local = self._toast.mapFrom(self, local_pos)
            if self._toast.close_button.geometry().contains(toast_local):
                return Qt.CursorShape.PointingHandCursor
            return Qt.CursorShape.ArrowCursor
        # 边角优先于边缘，与 _layout_resize_handles 抬升顺序一致。
        for edges in ('lt', 'rt', 'lb', 'rb', 'l', 'r', 't', 'b'):
            handle = self._resize_handles[edges]
            if handle.isVisible() and handle.geometry().contains(local_pos):
                return _CompactResizeHandle._CURSORS[edges]
        child = self.childAt(local_pos)
        while child is not None and child is not self:
            if child is self.grip:
                return Qt.CursorShape.ClosedHandCursor if self.grip._pressed else Qt.CursorShape.OpenHandCursor
            if child is self.status_indicator:
                return (
                    Qt.CursorShape.PointingHandCursor
                    if self.status_indicator._can_jump()
                    else Qt.CursorShape.ArrowCursor
                )
            if isinstance(child, QAbstractButton):
                return Qt.CursorShape.PointingHandCursor if child.isEnabled() else Qt.CursorShape.ArrowCursor
            child = child.parentWidget()
        return Qt.CursorShape.ArrowCursor

    def _on_popup_visibility_changed(self):
        self._clear_child_hover_states()
        self._update_idle_opacity()
        if self.isVisible() and not self.has_open_popup():
            global_pos = QCursor.pos()
            if self.frameGeometry().contains(global_pos):
                _set_win32_cursor(self._desired_cursor_at(self.mapFromGlobal(global_pos)))

    def open_page_jump_popup(self):
        self.finish_transition()
        if self._minimized_pill or not self._state.ready or not self._state.page_entries:
            return
        self.hide_tooltips()
        if self._page_popup.isVisible():
            self._page_popup.hide_popup()
            return
        self._more_popup.hide_popup()
        self._page_popup.set_entries(
            self._state.page_entries,
            current_page=self._state.page,
            page_count=self._state.page_count,
        )
        self.status_indicator.set_popup_open(True)
        self._page_popup.show_near(self.status_indicator)

    def open_more_popup(self):
        self.finish_transition()
        if self._minimized_pill:
            return
        self.hide_tooltips()
        if self._more_popup.isVisible():
            self._more_popup.hide_popup()
            return
        self._page_popup.hide_popup()
        self.more_button.set_active_highlight(True)
        self._more_popup.update()
        self._more_popup.show_near(self.more_button)

    def show_floating(self, reference_widget: QWidget | None = None, *, slideshow_hwnd: int = 0):
        """无焦点置顶显示，并按多屏策略定位到目标屏幕。"""
        self._cancel_transition_state()
        self.close_popups()
        self._place_on_target_screen(reference_widget=reference_widget, slideshow_hwnd=slideshow_hwnd)
        self._positioned = True
        self._relayout_cards(anchor_pill=True)
        self.show()
        self._apply_win32_styles()
        self._update_idle_opacity(animate=False)
        self._sync_pulse_timer()

    def reposition_for_slideshow(self, slideshow_hwnd: int, reference_widget: QWidget | None = None):
        """放映开始时，若策略为“跟随放映屏”，将已打开的悬浮条迁移到放映所在屏幕。"""
        if not slideshow_hwnd or self._screen_mode_value != 'slideshow':
            return
        target = screen_for_hwnd(slideshow_hwnd)
        if target is None:
            return
        current_center = self.control_global_top_left() + QPoint(
            self._pill_widget.width() // 2, self._pill_widget.height() // 2
        )
        current_screen = self._screen_for_point(current_center)
        if current_screen is not None and current_screen.name() == target.name():
            return
        self.finish_transition()
        self.close_popups()
        self._move_to_screen(target)
        self._positioned = True
        self._relayout_cards(anchor_pill=True)
        self.ensure_topmost()

    def prepare_shutdown(self):
        """应用退出时放行窗口关闭，不再触发恢复主窗口。"""
        self._shutting_down = True
        self._cancel_transition_state()
        self.close_popups()
        self._dispose_tooltips()
        self._toast_timer.stop()
        self._pulse_timer.stop()
        self._opacity_anim.stop()
        self._script_drawer.release_buffers()
        if self._theme_signals_connected:
            self._theme_signals_connected = False
            for sig in (qconfig.themeChanged, qconfig.themeColorChanged):
                try:
                    sig.disconnect(self._on_theme_changed)
                except (RuntimeError, TypeError):
                    pass
        for popup in (self._page_popup, self._more_popup):
            if isValid(popup):
                popup.close()
                popup.deleteLater()
        self.close()

    def _script_header_text(self, state: CompactPlaybackState) -> str:
        if state.ready and state.page > 0:
            if state.page_segment_count > 0:
                seg = max(1, min(state.page_segment, state.page_segment_count))
                base = f'第 {state.page}/{state.page_count} 页 · 第 {seg}/{state.page_segment_count} 段'
            else:
                base = f'第 {state.page}/{state.page_count} 页'
            if state.preparing:
                return f'{base} · 准备放映中'
            if state.following_show:
                return f'{base} · 跟随放映'
            return base
        return '正在准备 PPT 放映' if state.preparing else '当前讲稿'

    def update_state(self, state: CompactPlaybackState):
        was_playing = self._state.playing
        was_preparing = self._state.preparing
        prev_progress = self._progress
        old_status_w = self.status_indicator.width()
        self._state = state

        self.status_indicator.set_state(state)
        self.expand_capsule_button.set_state(state)
        self.play_button.set_playing(state.playing, has_audio=state.has_audio, preparing=state.preparing)
        self.play_button.setEnabled(state.can_play)
        self.prev_button.setEnabled(state.can_prev)
        self.next_button.setEnabled(state.can_next)
        self.replay_button.setEnabled(state.can_replay)
        replay_tip = '重播本页' if state.has_audio else '尚未生成配音'
        if self.replay_button.toolTip() != replay_tip:
            self.replay_button.setToolTip(replay_tip)
            self.replay_button.setAccessibleName(replay_tip)

        if not self._minimized_pill and self.status_indicator.width() != old_status_w:
            self._layout_pill_controls()

        self._script_drawer.set_content(
            state.script_text,
            state.following_texts,
            playing=state.playing,
            empty_text=state.empty_text,
            header_text=self._script_header_text(state),
        )
        if self._page_popup.isVisible():
            if state.ready and state.page_entries:
                self._page_popup.set_entries(
                    state.page_entries,
                    current_page=state.page,
                    page_count=state.page_count,
                    preserve_interaction=True,
                )
            else:
                self._page_popup.hide_popup()
        if self._more_popup.isVisible():
            self._more_popup.update()
        if state.countdown_remaining is not None and state.countdown_total > 0:
            self._progress = max(0.0, min(1.0, state.countdown_remaining / float(state.countdown_total)))
        elif not state.playing:
            self._progress = 0.0
        if state.playing and not was_playing and self._toast_visible and self._toast._level == 'error':
            self.dismiss_toast()
        self._update_idle_opacity()
        self._sync_pulse_timer()
        if self._transition is not None:
            self._refresh_transition_snapshots()
        elif (
            state.playing != was_playing
            or state.preparing != was_preparing
            or abs(self._progress - prev_progress) >= 1e-4
        ):
            rect = self._progress_dirty_rect()
            if not rect.isEmpty():
                self.update(rect)
        if state.preparing and not was_preparing and self.isVisible():
            self.repaint()

    def set_progress(self, ratio: float):
        if self._state.countdown_remaining is not None:
            return
        clamped = max(0.0, min(1.0, float(ratio)))
        if abs(clamped - self._progress) < 0.006 and clamped not in (0.0, 1.0):
            return
        self._progress = clamped
        if self._transition is not None:
            return
        rect = self._progress_dirty_rect()
        if not rect.isEmpty():
            self.update(rect)

    # 固定画布上的丝滑形态过渡（讲稿展开/收起、完整条↔迷你胶囊）

    def _transition_frame_interval_ms(self) -> int:
        screen = (
            self._screen_for_point(self.frameGeometry().center())
            if self._positioned else QGuiApplication.primaryScreen()
        )
        hz = float(screen.refreshRate() or 60.0) if screen is not None else 60.0
        hz = max(60.0, min(120.0, hz))
        return max(8, min(16, int(1000.0 / hz)))

    def finish_transition(self):
        """立即完成当前形态过渡并落位到最终尺寸与布局。"""
        if self._transition is not None:
            self._complete_transition()

    def _cancel_transition_state(self):
        self._transition_timer.stop()
        if self._transition is not None:
            self._transition = None
            if self._pill_widget.isHidden():
                self._pill_widget.show()
            self._script_drawer.setVisible(self._effective_show_script())

    def _capture_widget_pixmap(self, widget: QWidget, *, dpr: float | None = None) -> QPixmap:
        dpr_val = max(1.0, float(dpr or self.devicePixelRatioF() or 1.0))
        w = max(1, widget.width())
        h = max(1, widget.height())
        pm = QPixmap(max(1, math.ceil(w * dpr_val)), max(1, math.ceil(h * dpr_val)))
        pm.setDevicePixelRatio(dpr_val)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        widget.render(p, QPoint(0, 0), QRegion(), QWidget.RenderFlag.DrawChildren)
        p.end()
        return pm

    def _capture_card_content(
        self,
        *,
        body_size,
        pill_offset: QPoint,
        show_script: bool,
        drawer_offset: QPoint,
        radius: float,
        dark: bool,
        dpr: float,
        vertical: bool | None = None,
        opens_downward: bool | None = None,
        opens_rightward: bool | None = None,
    ) -> QPixmap:
        """将单帧卡片内的前景控件（控制区、集成讲稿底面与文本、进度细条）离屏光栅化为高分屏快照。"""
        bw = max(1, int(body_size.width()))
        bh = max(1, int(body_size.height()))
        pm = QPixmap(max(1, math.ceil(bw * dpr)), max(1, math.ceil(bh * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        body_local = QRectF(0.0, 0.0, float(bw), float(bh))
        vert = (self._orientation == 'vertical') if vertical is None else bool(vertical)
        down = self._opens_downward if opens_downward is None else bool(opens_downward)
        right = self._opens_rightward if opens_rightward is None else bool(opens_rightward)
        drawer_rect = None
        if show_script:
            drawer_rect = QRectF(
                float(drawer_offset.x()),
                float(drawer_offset.y()),
                float(self._script_drawer.width()),
                float(self._script_drawer.height()),
            )
            self._paint_integrated_script_surface(
                p,
                body_local,
                radius,
                dark=dark,
                drawer_rect=drawer_rect,
                vertical=vert,
                opens_downward=down,
                opens_rightward=right,
            )
            self._script_drawer.render(p, drawer_offset, QRegion(), QWidget.RenderFlag.DrawChildren)
        self._paint_progress_hairline(
            p,
            body_local,
            radius,
            dark=dark,
            expanded_override=show_script,
            drawer_override=drawer_rect,
            vertical_override=vert,
            opens_downward_override=down,
            opens_rightward_override=right,
        )
        self._pill_widget.render(p, pill_offset, QRegion(), QWidget.RenderFlag.DrawChildren)
        p.end()
        return pm

    def _paint_mini_transition_content(self, painter: QPainter, tr: _CardTransition, *, origin_offset: QPointF):
        e = tr.eased
        cur_pill_center = _lerp_point(tr.start_pill_local.center(), tr.end_pill_local.center(), e) - origin_offset

        if tr.start_content is not None and not tr.start_content.isNull():
            out_ratio = min(1.0, e / 0.42)
            alpha_out = max(0.0, 1.0 - out_ratio)
            alpha_out = alpha_out * math.pow(alpha_out, 0.2) if alpha_out > 0.0 else 0.0
            if alpha_out > 0.01:
                scale_out = 1.0 - 0.03 * out_ratio
                rel_start = tr.start_body.topLeft() - tr.start_pill_local.center()
                painter.save()
                painter.setOpacity(alpha_out)
                if abs(scale_out - 1.0) > 1e-4:
                    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                    painter.translate(cur_pill_center)
                    painter.scale(scale_out, scale_out)
                    painter.drawPixmap(rel_start, tr.start_content)
                else:
                    painter.drawPixmap(cur_pill_center + rel_start, tr.start_content)
                painter.restore()

        if tr.end_content is not None and not tr.end_content.isNull():
            raw_in = max(0.0, min(1.0, (e - 0.24) / 0.64))
            alpha_in = raw_in * (2.0 - raw_in)
            if alpha_in > 0.01:
                scale_in = 0.97 + 0.03 * alpha_in
                rel_end = tr.end_body.topLeft() - tr.end_pill_local.center()
                painter.save()
                painter.setOpacity(alpha_in)
                if abs(scale_in - 1.0) > 1e-4:
                    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                    painter.translate(cur_pill_center)
                    painter.scale(scale_in, scale_in)
                    painter.drawPixmap(rel_end, tr.end_content)
                else:
                    painter.drawPixmap(cur_pill_center + rel_end, tr.end_content)
                painter.restore()

    def _capture_current_mini_blend(self, prev: _CardTransition, *, dpr: float) -> QPixmap:
        cur_body = prev.current_body()
        bw = max(1, math.ceil(cur_body.width()))
        bh = max(1, math.ceil(cur_body.height()))
        pm = QPixmap(max(1, math.ceil(bw * dpr)), max(1, math.ceil(bh * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._paint_mini_transition_content(p, prev, origin_offset=cur_body.topLeft())
        p.end()
        return pm

    def _refresh_transition_snapshots(self):
        tr = self._transition
        if tr is None:
            return
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
        if tr.kind == 'script':
            tr.drawer_pixmap = self._capture_widget_pixmap(self._script_drawer, dpr=dpr)
        elif tr.kind == 'mini':
            plan = tr.final_plan
            tr.end_content = self._capture_card_content(
                body_size=plan.body_rect.size().toSize(),
                pill_offset=plan.pill_pos - plan.body_rect.topLeft().toPoint(),
                show_script=self._effective_show_script(),
                drawer_offset=plan.drawer_pos - plan.body_rect.topLeft().toPoint(),
                radius=plan.radius,
                dark=isDarkTheme(),
                dpr=dpr,
            )

    def _start_script_transition(self, expanding: bool):
        prev = self._transition if (self._transition is not None and self._transition.kind == 'script') else None
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))

        if prev is not None:
            start_win_rect = prev.canvas_rect
            start_body_global = prev.current_body().translated(prev.canvas_origin)
            start_radius = prev.current_radius()
            start_pill_global = prev.current_pill_rect().translated(prev.canvas_origin)
            start_toast_global = (
                QRectF(self.pos() + self._toast.pos(), self._toast.size())
                if self._toast_visible else None
            )
            drawer_pixmap = prev.drawer_pixmap
            origin_ctrl_rect = prev.origin_ctrl_rect or QRect(
                prev.final_plan.win_rect.topLeft() + prev.final_plan.pill_pos,
                self._pill_widget.size(),
            )
            anchor_ctrl_global = origin_ctrl_rect.topLeft()
        else:
            start_win_rect = self.geometry()
            start_body_global = self._body_rect.translated(self.pos())
            start_radius = self._body_radius_for(self._body_rect, show_script=(not expanding))
            start_pill_global = QRectF(self.control_global_top_left(), self._pill_widget.size())
            start_toast_global = (
                QRectF(self.pos() + self._toast.pos(), self._toast.size())
                if self._toast_visible else None
            )
            drawer_pixmap = self._capture_widget_pixmap(self._script_drawer, dpr=dpr)
            anchor_ctrl_global = start_pill_global.topLeft().toPoint()
            origin_ctrl_rect = QRect(anchor_ctrl_global, self._pill_widget.size())
            self._compute_opening_directions()

        if drawer_pixmap is None or drawer_pixmap.isNull():
            drawer_pixmap = self._capture_widget_pixmap(self._script_drawer, dpr=dpr)

        plan = self._solve_card_layout(
            anchor_pill=False,
            recompute_directions=False,
            target_pill_global=anchor_ctrl_global,
        )
        end_body_global = plan.body_rect.translated(plan.win_rect.topLeft())
        end_pill_global = QRectF(plan.win_rect.topLeft() + plan.pill_pos, self._pill_widget.size())
        end_toast_global = (
            QRectF(plan.win_rect.topLeft() + plan.toast_pos, self._toast.size())
            if (self._toast_visible and plan.toast_pos is not None) else None
        )

        pad = self._SHADOW_PAD
        canvas_rect = start_win_rect.united(plan.win_rect).united(
            start_body_global.united(end_body_global).toAlignedRect().adjusted(-pad, -pad, pad, pad)
        )
        origin = canvas_rect.topLeft()
        start_body_local = start_body_global.translated(-origin)
        end_body_local = end_body_global.translated(-origin)
        start_pill_local = start_pill_global.translated(-origin)
        end_pill_local = end_pill_global.translated(-origin)

        vertical = (self._orientation == 'vertical')
        full_ext = float(self._script_drawer.width() if vertical else self._script_drawer.height())
        start_ext = max(
            0.0,
            (start_body_global.width() - start_pill_global.width())
            if vertical else (start_body_global.height() - start_pill_global.height()),
        )
        target_ext = full_ext if expanding else 0.0
        frac = abs(target_ext - start_ext) / max(1.0, full_ext)
        base_dur = self._SCRIPT_EXPAND_DURATION if expanding else self._SCRIPT_COLLAPSE_DURATION
        duration = max(0.085, base_dur * max(0.35, min(1.0, frac)))

        init_dirty = start_body_local.adjusted(-14.0, -14.0, 14.0, 14.0).toAlignedRect()
        start_toast_pos = (
            QPointF(start_toast_global.topLeft() - origin) if start_toast_global is not None else None
        )
        end_toast_pos = (
            QPointF(end_toast_global.topLeft() - origin) if end_toast_global is not None else None
        )
        if start_toast_pos is not None:
            init_dirty = init_dirty.united(
                QRect(start_toast_pos.toPoint(), self._toast.size()).adjusted(-14, -14, 14, 14)
            )

        tr = _CardTransition(
            kind='script',
            start_time=0.0,
            duration=duration,
            ease_power=4 if expanding else 3,
            canvas_rect=canvas_rect,
            start_body=start_body_local,
            end_body=end_body_local,
            start_radius=start_radius,
            end_radius=plan.radius,
            start_pill_local=start_pill_local,
            end_pill_local=end_pill_local,
            final_plan=plan,
            expanding=expanding,
            vertical=vertical,
            opens_downward=self._opens_downward,
            opens_rightward=self._opens_rightward,
            drawer_pixmap=drawer_pixmap,
            drawer_full_size=(self._script_drawer.width(), self._script_drawer.height()),
            origin_ctrl_rect=origin_ctrl_rect,
            start_toast_pos=start_toast_pos,
            end_toast_pos=end_toast_pos,
            last_dirty_rect=init_dirty,
        )

        self._in_relayout = True
        try:
            self._transition = tr
            self._hovered_resize_edges = ''
            for handle in self._resize_handles.values():
                if not handle.isHidden():
                    handle.hide()
            if not self._script_drawer.isHidden():
                self._script_drawer.hide()
            self._pill_widget.move(start_pill_local.topLeft().toPoint())
            if self._pill_widget.isHidden():
                self._pill_widget.show()
            if self._toast_visible and start_toast_pos is not None:
                self._toast.move(start_toast_pos.toPoint())
            self._body_rect = QRectF(start_body_local)
            self._apply_window_geometry(canvas_rect)
        finally:
            self._in_relayout = False

        tr.start_time = time.monotonic()
        self._transition_timer.setInterval(self._transition_frame_interval_ms())
        if not self._transition_timer.isActive():
            self._transition_timer.start()
        self.update()

    def _compute_mini_target_pill_pos(self, old_ctrl_rect: QRect, screen, new_w: int, new_h: int) -> QPoint:
        geom = screen.availableGeometry()
        if self._orientation == 'vertical':
            near_right = old_ctrl_rect.center().x() >= geom.left() + geom.width() // 2
            px = (old_ctrl_rect.right() - new_w + 1) if near_right else old_ctrl_rect.left()
            cy = old_ctrl_rect.center().y()
            if cy < geom.top() + geom.height() // 3:
                py = old_ctrl_rect.top()
            elif cy > geom.top() + (geom.height() * 2) // 3:
                py = old_ctrl_rect.bottom() - new_h + 1
            else:
                py = cy - new_h // 2
        else:
            near_bottom = old_ctrl_rect.center().y() > geom.top() + int(geom.height() * 0.62)
            py = (old_ctrl_rect.bottom() - new_h + 1) if near_bottom else old_ctrl_rect.top()
            cx = old_ctrl_rect.center().x()
            if cx < geom.left() + geom.width() // 3:
                px = old_ctrl_rect.left()
            elif cx > geom.left() + (geom.width() * 2) // 3:
                px = old_ctrl_rect.right() - new_w + 1
            else:
                px = cx - new_w // 2
        self._update_opening_directions_for_point(QPoint(px + new_w // 2, py + new_h // 2), screen)
        return QPoint(px, py)

    def _start_mini_transition(self, minimized: bool):
        prev = self._transition if (self._transition is not None and self._transition.kind == 'mini') else None
        dark = isDarkTheme()
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))

        if prev is not None:
            start_win_rect = prev.canvas_rect
            start_body_global = prev.current_body().translated(prev.canvas_origin)
            start_radius = prev.current_radius()
            start_pill_global = prev.current_pill_rect().translated(prev.canvas_origin)
            start_toast_global = (
                QRectF(self.pos() + self._toast.pos(), self._toast.size())
                if self._toast_visible else None
            )
            start_content = self._capture_current_mini_blend(prev, dpr=dpr)
            origin_ctrl_rect = prev.origin_ctrl_rect or start_pill_global.toRect()
            reversing_frac = max(0.35, min(1.0, prev.eased))
        else:
            start_win_rect = self.geometry()
            start_body_global = self._body_rect.translated(self.pos())
            start_radius = self._body_radius()
            old_ctrl_rect = QRect(self.control_global_top_left(), self._pill_widget.size())
            start_pill_global = QRectF(old_ctrl_rect)
            start_toast_global = (
                QRectF(self.pos() + self._toast.pos(), self._toast.size())
                if self._toast_visible else None
            )
            origin_ctrl_rect = old_ctrl_rect
            self._clear_child_hover_states()
            start_content = self._capture_card_content(
                body_size=self._body_rect.size().toSize(),
                pill_offset=self._pill_widget.pos() - self._body_rect.topLeft().toPoint(),
                show_script=self._effective_show_script(),
                drawer_offset=self._script_drawer.pos() - self._body_rect.topLeft().toPoint(),
                radius=start_radius,
                dark=dark,
                dpr=dpr,
            )
            reversing_frac = 1.0

        self._in_relayout = True
        try:
            self._hovered_resize_edges = ''
            for handle in self._resize_handles.values():
                if not handle.isHidden():
                    handle.hide()
            self._pill_widget.hide()
            self._script_drawer.hide()

            self._minimized_pill = minimized
            self._apply_orientation_layout()
            self._pill_widget.hide()
            self._script_drawer.hide()

            screen = self._screen_for_point(origin_ctrl_rect.center())
            if (
                prev is not None
                and prev.origin_ctrl_rect is not None
                and prev.origin_ctrl_rect.size() == self._pill_widget.size()
                and screen is not None
            ):
                target_pill_pos = prev.origin_ctrl_rect.topLeft()
                self._update_opening_directions_for_point(prev.origin_ctrl_rect.center(), screen)
            elif screen is not None:
                target_pill_pos = self._compute_mini_target_pill_pos(
                    origin_ctrl_rect,
                    screen,
                    self._pill_widget.width(),
                    self._pill_widget.height(),
                )
            else:
                target_pill_pos = origin_ctrl_rect.topLeft()

            plan = self._solve_card_layout(
                anchor_pill=False,
                recompute_directions=False,
                target_pill_global=target_pill_pos,
            )
            end_content = self._capture_card_content(
                body_size=plan.body_rect.size().toSize(),
                pill_offset=plan.pill_pos - plan.body_rect.topLeft().toPoint(),
                show_script=self._effective_show_script(),
                drawer_offset=plan.drawer_pos - plan.body_rect.topLeft().toPoint(),
                radius=plan.radius,
                dark=dark,
                dpr=dpr,
            )

            end_body_global = plan.body_rect.translated(plan.win_rect.topLeft())
            end_pill_global = QRectF(plan.win_rect.topLeft() + plan.pill_pos, self._pill_widget.size())
            end_toast_global = (
                QRectF(plan.win_rect.topLeft() + plan.toast_pos, self._toast.size())
                if (self._toast_visible and plan.toast_pos is not None) else None
            )

            pad = self._SHADOW_PAD
            canvas_rect = start_win_rect.united(plan.win_rect).united(
                start_body_global.united(end_body_global).toAlignedRect().adjusted(-pad, -pad, pad, pad)
            )
            origin = canvas_rect.topLeft()
            start_body_local = start_body_global.translated(-origin)
            end_body_local = end_body_global.translated(-origin)
            start_pill_local = start_pill_global.translated(-origin)
            end_pill_local = end_pill_global.translated(-origin)

            base_dur = self._MINI_COLLAPSE_DURATION if minimized else self._MINI_EXPAND_DURATION
            duration = max(0.095, base_dur * reversing_frac)

            init_dirty = start_body_local.adjusted(-14.0, -14.0, 14.0, 14.0).toAlignedRect()
            start_toast_pos = (
                QPointF(start_toast_global.topLeft() - origin) if start_toast_global is not None else None
            )
            end_toast_pos = (
                QPointF(end_toast_global.topLeft() - origin) if end_toast_global is not None else None
            )
            if start_toast_pos is not None:
                init_dirty = init_dirty.united(
                    QRect(start_toast_pos.toPoint(), self._toast.size()).adjusted(-14, -14, 14, 14)
                )

            tr = _CardTransition(
                kind='mini',
                start_time=0.0,
                duration=duration,
                ease_power=4,
                canvas_rect=canvas_rect,
                start_body=start_body_local,
                end_body=end_body_local,
                start_radius=start_radius,
                end_radius=plan.radius,
                start_pill_local=start_pill_local,
                end_pill_local=end_pill_local,
                final_plan=plan,
                expanding=not minimized,
                vertical=(self._orientation == 'vertical'),
                opens_downward=self._opens_downward,
                opens_rightward=self._opens_rightward,
                start_content=start_content,
                end_content=end_content,
                origin_ctrl_rect=origin_ctrl_rect,
                start_toast_pos=start_toast_pos,
                end_toast_pos=end_toast_pos,
                last_dirty_rect=init_dirty,
            )

            self._transition = tr
            self._body_rect = QRectF(start_body_local)
            if self._toast_visible and start_toast_pos is not None:
                self._toast.move(start_toast_pos.toPoint())
            self._apply_window_geometry(canvas_rect)
        finally:
            self._in_relayout = False

        tr.start_time = time.monotonic()
        self._transition_timer.setInterval(self._transition_frame_interval_ms())
        if not self._transition_timer.isActive():
            self._transition_timer.start()
        self._update_idle_opacity()
        self.update()

    def _on_transition_tick(self):
        tr = self._transition
        if tr is None:
            self._transition_timer.stop()
            return
        elapsed = max(0.0, time.monotonic() - tr.start_time)
        t = min(1.0, elapsed / max(1e-3, tr.duration))
        tr.progress = t
        tr.eased = _ease_out_quart(t) if tr.ease_power >= 4 else _ease_out_cubic(t)
        if t >= 1.0:
            self._complete_transition()
            return

        cur_body = tr.current_body()
        self._body_rect = cur_body
        if tr.kind == 'script':
            cur_pill_pos = tr.current_pill_rect().topLeft().toPoint()
            if cur_pill_pos != self._pill_widget.pos():
                self._pill_widget.move(cur_pill_pos)
        if self._toast_visible and tr.start_toast_pos is not None and tr.end_toast_pos is not None:
            cur_toast_pos = _lerp_point(tr.start_toast_pos, tr.end_toast_pos, tr.eased).toPoint()
            if cur_toast_pos != self._toast.pos():
                self._toast.move(cur_toast_pos)

        cur_dirty = cur_body.adjusted(-14.0, -14.0, 14.0, 14.0).toAlignedRect()
        if self._toast_visible and not self._toast.isHidden():
            cur_dirty = cur_dirty.united(self._toast.geometry().adjusted(-14, -14, 14, 14))
        update_rect = cur_dirty if tr.last_dirty_rect is None else tr.last_dirty_rect.united(cur_dirty)
        tr.last_dirty_rect = cur_dirty
        self.update(update_rect)

    def _complete_transition(self):
        tr = self._transition
        self._transition_timer.stop()
        self._transition = None
        if tr is None:
            return
        self._handles_need_raise = True
        self._apply_layout_plan(tr.final_plan)
        self._pill_widget.show()
        self._script_drawer.setVisible(self._effective_show_script())
        self._update_idle_opacity()
        if self.isVisible():
            global_pos = QCursor.pos()
            if self.frameGeometry().contains(global_pos):
                _set_win32_cursor(self._desired_cursor_at(self.mapFromGlobal(global_pos)))
        self.update()

    def set_script_visible(self, visible: bool, *, emit: bool = True, animate: bool | None = None):
        visible = bool(visible)
        if visible == self._show_script:
            return
        should_animate = (
            bool(self.isVisible() and self._positioned and not self._shutting_down)
            if animate is None else bool(animate)
        )
        if self._transition is not None and self._transition.kind != 'script':
            self.finish_transition()

        self._show_script = visible
        if self.script_button.isChecked() != visible:
            self.script_button.blockSignals(True)
            self.script_button.setChecked(visible)
            self.script_button.blockSignals(False)
        self._refresh_script_button_tip()

        if not self._minimized_pill:
            if should_animate:
                self._start_script_transition(visible)
            else:
                if self._transition is not None:
                    self._cancel_transition_state()
                self._script_drawer.setVisible(visible)
                self._relayout_cards(anchor_pill=self._positioned)
        self._update_idle_opacity()
        if emit:
            self.show_script_changed.emit(visible)

    def _refresh_script_button_tip(self):
        tip = '隐藏当前讲稿' if self._show_script else '显示当前讲稿'
        self.script_button.setToolTip(tip)
        self.script_button.setAccessibleName(tip)

    def set_auto_enter(self, enabled: bool, *, emit: bool = True):
        enabled = bool(enabled)
        if enabled == self._auto_enter:
            return
        self._auto_enter = enabled
        self._more_popup.sync_from_owner()
        if emit:
            self.auto_enter_changed.emit(enabled)

    def set_font_size(self, size_key: str, *, emit: bool = True):
        key = size_key if size_key in FONT_SIZES else 'medium'
        if key == self._font_size:
            return
        self.finish_transition()
        self._font_size = key
        self._script_drawer.set_font_size(key, auto_height=(self._h_script_height is None))
        if self._h_script_height is not None:
            self._h_script_height = max(self._h_script_height, self._script_drawer.min_horizontal_height())
            if self._orientation == 'horizontal':
                self._script_drawer.set_mode(
                    vertical=False,
                    width=self._h_width,
                    height=self._effective_h_script_height(),
                )
        if self._effective_show_script() and self._orientation == 'horizontal':
            self._relayout_cards(anchor_pill=self._positioned)
        self._more_popup.sync_from_owner()
        if emit:
            self.font_size_changed.emit(key)

    def set_screen_mode(self, mode: str, *, emit: bool = True):
        policy = mode if mode in SCREEN_MODES else 'slideshow'
        if policy == self._screen_mode_value:
            return
        self._screen_mode_value = policy
        self._more_popup.update()
        if emit:
            self.screen_mode_changed.emit(policy)

    def set_orientation(self, orientation: str, *, reposition: bool = True):
        mode = orientation if orientation in ORIENTATIONS else 'horizontal'
        if mode == self._orientation:
            return
        self.finish_transition()
        self.close_popups()
        prev_center = self.control_global_top_left() + QPoint(
            self._pill_widget.width() // 2, self._pill_widget.height() // 2
        )
        screen = self._screen_for_point(prev_center) if self._positioned else None

        self._orientation = mode
        self._apply_orientation_layout()
        if reposition and self._positioned and screen is not None:
            self._dock_after_orientation_switch(screen, prev_center)
            self.position_changed.emit(self._serialize_position())
        else:
            self._relayout_cards(anchor_pill=self._positioned)
        self.orientation_changed.emit(mode)

    def toggle_minimized_pill(self):
        self.set_minimized_pill(not self._minimized_pill)

    def set_minimized_pill(self, minimized: bool, *, animate: bool | None = None):
        minimized = bool(minimized)
        if minimized == self._minimized_pill:
            return
        self.close_popups()
        should_animate = (
            bool(self.isVisible() and self._positioned and not self._shutting_down)
            if animate is None else bool(animate)
        )
        if self._transition is not None and self._transition.kind != 'mini':
            self.finish_transition()

        if should_animate:
            self._start_mini_transition(minimized)
            return

        prev_origin_ctrl_rect = None
        if self._transition is not None:
            prev_origin_ctrl_rect = self._transition.origin_ctrl_rect
            self.finish_transition()
        old_ctrl_rect = QRect(self.control_global_top_left(), self._pill_widget.size())
        screen = self._screen_for_point(old_ctrl_rect.center()) if self._positioned else None

        self._minimized_pill = minimized
        self._apply_orientation_layout()
        if self._positioned and screen is not None:
            if (
                prev_origin_ctrl_rect is not None
                and prev_origin_ctrl_rect.size() == self._pill_widget.size()
            ):
                target_pill_pos = prev_origin_ctrl_rect.topLeft()
                self._update_opening_directions_for_point(prev_origin_ctrl_rect.center(), screen)
            else:
                target_pill_pos = self._compute_mini_target_pill_pos(
                    old_ctrl_rect,
                    screen,
                    self._pill_widget.width(),
                    self._pill_widget.height(),
                )
            self._relayout_cards(
                anchor_pill=False,
                recompute_directions=False,
                target_pill_global=target_pill_pos,
            )
        else:
            self._relayout_cards(anchor_pill=False)
        self._update_idle_opacity()
        self.update()

    def _dock_after_orientation_switch(self, screen, prev_center: QPoint):
        """横纵切换时停靠在同屏最自然的边缘位置，保持桌面工具手感。"""
        geom = screen.availableGeometry()
        ctrl_w = self._pill_widget.width()
        ctrl_h = self._pill_widget.height()
        if self._orientation == 'vertical':
            on_left = prev_center.x() < geom.left() + geom.width() // 2
            x = geom.left() + 16 if on_left else geom.right() - ctrl_w - 15
            y = geom.top() + int((geom.height() - ctrl_h) * 0.36)
        else:
            near_bottom = prev_center.y() > geom.top() + int(geom.height() * 0.65)
            x = geom.left() + (geom.width() - ctrl_w) // 2
            y = geom.bottom() - ctrl_h - 15 if near_bottom else geom.top() + 16
        self._update_opening_directions_for_point(QPoint(x + ctrl_w // 2, y + ctrl_h // 2), screen)
        self._relayout_cards(
            anchor_pill=False,
            recompute_directions=False,
            target_pill_global=QPoint(x, y),
        )

    def set_capture_excluded(self, excluded: bool):
        excluded = bool(excluded)
        if excluded == self._capture_excluded:
            return
        self._capture_excluded = excluded
        if self.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
            set_capture_excluded(int(self.winId()), excluded)
        for tip in list(self._tracked_tooltips):
            if tip is not None and isValid(tip) and tip.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
                set_capture_excluded(int(tip.winId()), excluded)
        self._page_popup.sync_capture_excluded(excluded)
        self._more_popup.sync_capture_excluded(excluded)
        self._more_popup.sync_from_owner()
        self.hide_capture_changed.emit(excluded)

    def show_toast(self, level: str, title: str, text: str, *, duration_ms: int | None = None):
        """在悬浮控制条旁展示轻量提示，不弹出主窗口，支持悬停暂停自动消失。"""
        self.finish_transition()
        self._toast_timer.stop()
        self._toast.set_message(level, title, text)
        self._toast_visible = True
        self._toast.show()
        self._relayout_cards(anchor_pill=self._positioned)
        self._update_idle_opacity()
        if duration_ms is None:
            duration_ms = -1 if level == 'error' else 3200
        self._toast_remaining_ms = int(duration_ms) if duration_ms > 0 else 0
        if self._toast_remaining_ms > 0:
            self._toast_timer.start(self._toast_remaining_ms)

    def dismiss_toast(self):
        self._toast_timer.stop()
        self._toast_remaining_ms = 0
        if not self._toast_visible:
            return
        self.finish_transition()
        self._toast_visible = False
        self._toast.hide()
        self._relayout_cards(anchor_pill=self._positioned)
        self._update_idle_opacity()

    def _update_idle_opacity(self, *, animate: bool = True):
        dim = (self._state.playing and not self._state.preparing
               and not self._hovered
               and not self._dragging and not self._resizing
               and not self._transition
               and not self._toast_visible and not self.has_open_popup()
               and not self._effective_show_script())
        target = self._IDLE_OPACITY if dim else self._ACTIVE_OPACITY
        if not animate:
            self._opacity_anim.stop()
            self.setWindowOpacity(target)
            return
        if abs(self.windowOpacity() - target) < 0.01:
            return
        self._opacity_anim.stop()
        self._opacity_anim.setDuration(220 if dim else 130)
        self._opacity_anim.setStartValue(self.windowOpacity())
        self._opacity_anim.setEndValue(target)
        self._opacity_anim.start()

    # 专属把手拖动钩子

    def _begin_drag(self, global_pos: QPoint):
        self.finish_transition()
        self.close_popups()
        self._dragging = True
        self._drag_moved = False
        self._drag_press_global = global_pos
        self._drag_origin = self.pos()
        self._update_idle_opacity()

    def _update_drag(self, global_pos: QPoint):
        if not self._dragging:
            return
        delta = global_pos - self._drag_press_global
        if not self._drag_moved and delta.manhattanLength() < 4:
            return
        self._drag_moved = True
        self.move(self._clamp_window_pos(self._drag_origin + delta, snap=False))

    def _end_drag(self):
        self._capture_tracker.reset()
        if not self._dragging:
            return
        moved = self._drag_moved
        self._dragging = False
        self._drag_moved = False
        if moved:
            snapped = self._clamp_window_pos(self.pos(), snap=True)
            if snapped != self.pos():
                self.move(snapped)
            self._relayout_cards(anchor_pill=True)
            self.position_changed.emit(self._serialize_position())
        self._update_idle_opacity()

    def _cancel_drag(self):
        self._dragging = False
        self._drag_moved = False
        self._update_idle_opacity()

    # 边缘与边角自由缩放钩子（纯 Qt 实现，不触发 Win32 激活）

    def _begin_resize(self, edges: str, global_pos: QPoint):
        self.finish_transition()
        if self._minimized_pill:
            return
        self.close_popups()
        self._resizing = True
        self._resize_edges = edges
        self._hovered_resize_edges = edges
        self._resize_press_global = global_pos
        body_local = self._body_rect.toRect()
        self._resize_start_body = QRect(self.pos() + body_local.topLeft(), body_local.size())
        screen = self._screen_for_point(self._resize_start_body.center())
        self._resize_bounds = (
            screen.geometry().adjusted(4, 4, -4, -4)
            if screen is not None
            else QRect(-10000, -10000, 20000, 20000)
        )
        self._resize_changed = False
        self._resize_origin_moved = False
        self._update_idle_opacity()

    def _update_resize(self, global_pos: QPoint):
        if not self._resizing:
            return
        edges = self._resize_edges
        dx = global_pos.x() - self._resize_press_global.x()
        dy = global_pos.y() - self._resize_press_global.y()
        start = self._resize_start_body
        bounds = self._resize_bounds

        new_left = start.left()
        new_top = start.top()
        show_script = self._effective_show_script()

        if self._orientation == 'horizontal':
            new_w = start.width()
            if 'r' in edges or 'l' in edges:
                max_w = max(self._H_MIN_WIDTH, min(self._H_MAX_WIDTH, bounds.width()))
                if 'r' in edges:
                    target_right = min(bounds.right(), start.right() + dx)
                    new_w = max(self._H_MIN_WIDTH, min(max_w, target_right - start.left() + 1))
                else:
                    target_left = max(bounds.left(), start.left() + dx)
                    new_w = max(self._H_MIN_WIDTH, min(max_w, start.right() - target_left + 1))
                    new_left = start.right() - new_w + 1

            new_script_h = self._script_drawer.height() if show_script else None
            if show_script and ('t' in edges or 'b' in edges):
                ctrl_h = self._H_CTRL_HEIGHT
                min_sh = self._script_drawer.min_horizontal_height()
                max_sh = max(min_sh, min(self._H_MAX_SCRIPT_HEIGHT, bounds.height() - ctrl_h))
                min_total_h = ctrl_h + min_sh
                max_total_h = ctrl_h + max_sh
                if 'b' in edges:
                    target_bottom = min(bounds.bottom(), start.bottom() + dy)
                    new_total_h = max(min_total_h, min(max_total_h, target_bottom - start.top() + 1))
                else:
                    target_top = max(bounds.top(), start.top() + dy)
                    new_total_h = max(min_total_h, min(max_total_h, start.bottom() - target_top + 1))
                    new_top = start.bottom() - new_total_h + 1
                new_script_h = new_total_h - ctrl_h

            changed = (new_w != self._h_width) or (
                show_script and ('t' in edges or 'b' in edges)
                and new_script_h != self._script_drawer.height()
            )
            if not changed:
                return
            self._h_width = int(new_w)
            if show_script and ('t' in edges or 'b' in edges) and new_script_h is not None:
                self._h_script_height = int(new_script_h)
            self._pill_widget.setFixedSize(self._h_width, self._H_CTRL_HEIGHT)
            self._update_status_max_width()
            self._layout_pill_controls()
            self._script_drawer.set_mode(
                vertical=False,
                width=self._h_width,
                height=self._effective_h_script_height(),
            )
        else:
            new_h = start.height()
            if 't' in edges or 'b' in edges:
                max_h = max(self._V_MIN_HEIGHT, min(self._V_MAX_HEIGHT, bounds.height()))
                if 'b' in edges:
                    target_bottom = min(bounds.bottom(), start.bottom() + dy)
                    new_h = max(self._V_MIN_HEIGHT, min(max_h, target_bottom - start.top() + 1))
                else:
                    target_top = max(bounds.top(), start.top() + dy)
                    new_h = max(self._V_MIN_HEIGHT, min(max_h, start.bottom() - target_top + 1))
                    new_top = start.bottom() - new_h + 1

            new_script_w = self._v_script_width
            if show_script and ('l' in edges or 'r' in edges):
                ctrl_w = self._V_CTRL_WIDTH
                max_sw = max(
                    self._V_MIN_SCRIPT_WIDTH,
                    min(self._V_MAX_SCRIPT_WIDTH, bounds.width() - ctrl_w),
                )
                min_total_w = ctrl_w + self._V_MIN_SCRIPT_WIDTH
                max_total_w = ctrl_w + max_sw
                if 'r' in edges:
                    target_right = min(bounds.right(), start.right() + dx)
                    new_total_w = max(min_total_w, min(max_total_w, target_right - start.left() + 1))
                else:
                    target_left = max(bounds.left(), start.left() + dx)
                    new_total_w = max(min_total_w, min(max_total_w, start.right() - target_left + 1))
                    new_left = start.right() - new_total_w + 1
                new_script_w = new_total_w - ctrl_w

            changed = (new_h != self._v_height) or (
                show_script and new_script_w != self._v_script_width
            )
            if not changed:
                return
            self._v_height = int(new_h)
            if show_script and ('l' in edges or 'r' in edges):
                self._v_script_width = int(new_script_w)
            self._pill_widget.setFixedSize(self._V_CTRL_WIDTH, self._v_height)
            self._layout_pill_controls()
            self._script_drawer.set_mode(
                vertical=True,
                width=self._v_script_width,
                height=self._v_height,
            )

        self._resize_changed = True
        if new_left != start.left() or new_top != start.top():
            self._resize_origin_moved = True
        self._relayout_cards(
            anchor_pill=False,
            recompute_directions=False,
            target_body_top_left=QPoint(new_left, new_top),
        )

    def _end_resize(self):
        self._capture_tracker.reset()
        if not self._resizing:
            return
        changed = self._resize_changed
        moved = self._resize_origin_moved
        self._resizing = False
        self._resize_edges = ''
        self._resize_changed = False
        self._resize_origin_moved = False
        self._hovered_resize_edges = next((e for e, h in self._resize_handles.items() if h._hovered), '')
        if self._effective_show_script() and not self._script_drawer.isHidden():
            self._script_drawer.update()
        if changed:
            self.size_changed.emit(self._serialize_size())
            if moved:
                self.position_changed.emit(self._serialize_position())
        self._update_idle_opacity()

    def _cancel_resize(self):
        self._resizing = False
        self._resize_edges = ''
        self._resize_changed = False
        self._resize_origin_moved = False
        self._hovered_resize_edges = ''
        if self._effective_show_script() and not self._script_drawer.isHidden():
            self._script_drawer.update()
        self._update_idle_opacity()

    def reset_custom_size(self):
        """双击缩放边/角时恢复当前方向的默认尺寸。"""
        self.finish_transition()
        if self._minimized_pill:
            return
        changed = False
        if self._orientation == 'horizontal':
            if self._h_width != self._H_WIDTH or self._h_script_height is not None:
                self._h_width = self._H_WIDTH
                self._h_script_height = None
                changed = True
        else:
            if self._v_height != self._V_CTRL_HEIGHT or self._v_script_width != self._V_SCRIPT_WIDTH:
                self._v_height = self._V_CTRL_HEIGHT
                self._v_script_width = self._V_SCRIPT_WIDTH
                changed = True
        if not changed:
            return
        self._apply_orientation_layout()
        self._relayout_cards(anchor_pill=self._positioned)
        self.size_changed.emit(self._serialize_size())
        if self._positioned:
            self.position_changed.emit(self._serialize_position())

    # 多屏定位、位置恢复、越界保护与贴边吸附

    @staticmethod
    def _screen_for_point(point: QPoint):
        return QGuiApplication.screenAt(point) or QGuiApplication.primaryScreen()

    def _saved_position(self) -> dict:
        saved = self.ctx.app_settings.get('compact_mode_position') if self.ctx else None
        return saved if isinstance(saved, dict) else {}

    def _place_on_target_screen(self, *, reference_widget: QWidget | None = None, slideshow_hwnd: int = 0):
        mode = self._screen_mode_value
        saved = self._saved_position()
        target_screen = resolve_target_screen(
            mode,
            slideshow_hwnd=slideshow_hwnd,
            reference_widget=reference_widget,
            saved=saved,
        )
        if target_screen is None:
            return
        saved_screen = str(saved.get('screen') or '')
        can_use_saved = (
            'rx' in saved and 'ry' in saved
            and (mode == 'remember' or saved_screen == target_screen.name())
        )
        self._move_to_screen(target_screen, saved=(saved if can_use_saved else None))

    def _move_to_screen(self, screen, *, saved: dict | None = None):
        geom = screen.availableGeometry()
        ctrl_w = self._pill_widget.width()
        ctrl_h = self._pill_widget.height()
        px = py = None
        if isinstance(saved, dict) and 'rx' in saved and 'ry' in saved:
            try:
                rx = max(0.0, min(1.0, float(saved['rx'])))
                ry = max(0.0, min(1.0, float(saved['ry'])))
            except (TypeError, ValueError):
                rx = ry = None
            if rx is not None and ry is not None:
                avail_w = max(0, geom.width() - ctrl_w - self._EDGE_MARGIN * 2)
                avail_h = max(0, geom.height() - ctrl_h - self._EDGE_MARGIN * 2)
                px = geom.left() + self._EDGE_MARGIN + round(avail_w * rx)
                py = geom.top() + self._EDGE_MARGIN + round(avail_h * ry)

        if px is None or py is None:
            if self._orientation == 'vertical':
                px = geom.right() - ctrl_w - 15
                py = geom.top() + int((geom.height() - ctrl_h) * 0.36)
            else:
                px = geom.left() + (geom.width() - ctrl_w) // 2
                py = geom.top() + 16

        self._update_opening_directions_for_point(QPoint(px + ctrl_w // 2, py + ctrl_h // 2), screen)
        self._relayout_cards(
            anchor_pill=False,
            recompute_directions=False,
            target_pill_global=QPoint(px, py),
        )

    def _clamp_window_pos(self, window_pos: QPoint, *, snap: bool = False,
                          win_size: tuple[int, int] | None = None,
                          pill_offset: QPoint | None = None) -> QPoint:
        pill_offset = pill_offset if pill_offset is not None else self._pill_widget.pos()
        ctrl_w = self._pill_widget.width()
        ctrl_h = self._pill_widget.height()
        win_w, win_h = win_size if win_size is not None else (self.width(), self.height())
        pill_pos = window_pos + pill_offset
        center = pill_pos + QPoint(ctrl_w // 2, ctrl_h // 2)
        screen = self._screen_for_point(center)
        if screen is None:
            return window_pos
        bounds = screen.geometry()
        margin = self._EDGE_MARGIN
        min_x = bounds.left() + margin
        max_x = max(min_x, bounds.right() - ctrl_w - margin + 1)
        min_y = bounds.top() + margin
        max_y = max(min_y, bounds.bottom() - ctrl_h - margin + 1)

        px = max(min_x, min(max_x, pill_pos.x()))
        py = max(min_y, min(max_y, pill_pos.y()))
        if snap:
            if abs(px - min_x) <= self._SNAP_DISTANCE:
                px = min_x
            elif abs(px - max_x) <= self._SNAP_DISTANCE:
                px = max_x
            if abs(py - min_y) <= self._SNAP_DISTANCE:
                py = min_y
            elif abs(py - max_y) <= self._SNAP_DISTANCE:
                py = max_y

        new_win = QPoint(px, py) - pill_offset
        if new_win.x() + self._SHADOW_PAD < bounds.left() + 4:
            new_win.setX(bounds.left() + 4 - self._SHADOW_PAD)
        right_overflow = (new_win.x() + win_w - self._SHADOW_PAD) - (bounds.right() - 4)
        if right_overflow > 0:
            new_win.setX(max(bounds.left() + 4 - self._SHADOW_PAD, new_win.x() - right_overflow))
        if new_win.y() + self._SHADOW_PAD < bounds.top() + 4:
            new_win.setY(bounds.top() + 4 - self._SHADOW_PAD)
        bottom_overflow = (new_win.y() + win_h - self._SHADOW_PAD) - (bounds.bottom() - 4)
        if bottom_overflow > 0:
            new_win.setY(max(bounds.top() + 4 - self._SHADOW_PAD, new_win.y() - bottom_overflow))
        return new_win

    def _serialize_position(self) -> dict:
        pill_pos = self.control_global_top_left()
        ctrl_w = self._pill_widget.width()
        ctrl_h = self._pill_widget.height()
        center = pill_pos + QPoint(ctrl_w // 2, ctrl_h // 2)
        screen = self._screen_for_point(center)
        if screen is None:
            return {}
        geom = screen.availableGeometry()
        avail_w = max(1, geom.width() - ctrl_w - self._EDGE_MARGIN * 2)
        avail_h = max(1, geom.height() - ctrl_h - self._EDGE_MARGIN * 2)
        rx = max(0.0, min(1.0, (pill_pos.x() - geom.left() - self._EDGE_MARGIN) / avail_w))
        ry = max(0.0, min(1.0, (pill_pos.y() - geom.top() - self._EDGE_MARGIN) / avail_h))
        return {'screen': screen.name(), 'rx': round(rx, 4), 'ry': round(ry, 4)}

    # 事件与绘制

    def nativeEvent(self, eventType, message):
        if sys.platform == 'win32' and eventType == b'windows_generic_MSG':
            msg = ctypes.cast(int(message), ctypes.POINTER(_Win32Msg)).contents
            if msg.message == _WM_MOUSEACTIVATE:
                return True, _MA_NOACTIVATE
            if self._capture_tracker.observe(msg):
                self._cancel_active_interactions()
            elif msg.message == _WM_SETCURSOR and (int(msg.lParam) & 0xFFFF) == _HTCLIENT:
                local_pos = self.mapFromGlobal(QCursor.pos())
                if _set_win32_cursor(self._desired_cursor_at(local_pos)):
                    return True, 1
        return super().nativeEvent(eventType, message)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._in_relayout and not self._body_rect.isEmpty():
            self._layout_resize_handles()

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_win32_styles()
        self._sync_pulse_timer()

    def hideEvent(self, event):
        self.finish_transition()
        self._pulse_timer.stop()
        self._hovered_resize_edges = ''
        self._script_drawer.release_buffers()
        self.close_popups()
        self._cancel_active_interactions()
        super().hideEvent(event)

    def closeEvent(self, event):
        if self._shutting_down:
            super().closeEvent(event)
            return
        event.ignore()
        self.restore_requested.emit()

    def enterEvent(self, event):
        self._hovered = True
        self._update_idle_opacity()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.hide_tooltips()
        self._update_idle_opacity()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event):
        self._hide_stale_disabled_tooltips(event.globalPosition().toPoint())
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        if self._transition is not None and self._transition.kind == 'mini':
            if (
                event.button() == Qt.MouseButton.LeftButton
                and self._transition.current_body().contains(event.position())
            ):
                self.finish_transition()
                event.accept()
                return
        if event.button() == Qt.MouseButton.RightButton and not self._minimized_pill:
            self.finish_transition()
            if self._pill_widget.geometry().contains(event.position().toPoint()):
                self.open_more_popup()
                event.accept()
                return
        super().mousePressEvent(event)

    def _body_radius(self) -> float:
        return self._body_radius_for(self._body_rect)

    def _progress_bar_geometry(
        self,
        *,
        body_override: QRectF | None = None,
        radius_override: float | None = None,
        expanded_override: bool | None = None,
        drawer_override: QRectF | None = None,
        vertical_override: bool | None = None,
        opens_downward_override: bool | None = None,
        opens_rightward_override: bool | None = None,
    ) -> tuple[QRectF, bool]:
        """返回进度细条的轨道矩形与是否纵向布局；展开讲稿时严格贴合控制区一侧，避免重绘波及讲稿区。"""
        body = body_override if body_override is not None else self._body_rect
        if body.isEmpty():
            return QRectF(), False
        radius = radius_override if radius_override is not None else self._body_radius()
        expanded = self._effective_show_script() if expanded_override is None else bool(expanded_override)
        vertical = (self._orientation == 'vertical') if vertical_override is None else bool(vertical_override)
        opens_downward = self._opens_downward if opens_downward_override is None else bool(opens_downward_override)
        opens_rightward = self._opens_rightward if opens_rightward_override is None else bool(opens_rightward_override)
        if vertical:
            bar_w = 2.0 if expanded else 2.4
            if expanded:
                drawer = drawer_override if drawer_override is not None else self._drawer_rect()
                bar_x = (drawer.left() - bar_w) if opens_rightward else drawer.right()
                inset = 12.0
            else:
                bar_x = (body.right() - bar_w - 0.8) if opens_rightward else (body.left() + 0.8)
                inset = min(radius, body.height() * 0.25)
            track_y = body.top() + inset
            track_h = max(1.0, body.height() - inset * 2.0)
            return QRectF(bar_x, track_y, bar_w, track_h), True

        bar_h = 2.0 if expanded else 2.4
        if expanded:
            drawer = drawer_override if drawer_override is not None else self._drawer_rect()
            bar_y = (drawer.top() - bar_h) if opens_downward else drawer.bottom()
            inset = 14.0
        else:
            bar_y = body.bottom() - bar_h - 0.8
            inset = min(radius, body.width() * 0.25)
        track_x = body.left() + inset
        track_w = max(1.0, body.width() - inset * 2.0)
        return QRectF(track_x, bar_y, track_w, bar_h), False

    def _progress_dirty_rect(self) -> QRect:
        track, vertical = self._progress_bar_geometry()
        if track.isEmpty():
            return QRect()
        rect = track.adjusted(-1.0, -1.0, 1.0, 1.0).toAlignedRect()
        if self._effective_show_script() and not self._script_drawer.isHidden():
            drawer = self._script_drawer.geometry()
            if vertical:
                if self._opens_rightward:
                    rect.setRight(min(rect.right(), drawer.left() - 1))
                else:
                    rect.setLeft(max(rect.left(), drawer.right() + 1))
            else:
                if self._opens_downward:
                    rect.setBottom(min(rect.bottom(), drawer.top() - 1))
                else:
                    rect.setTop(max(rect.top(), drawer.bottom() + 1))
        return rect if rect.isValid() else QRect()

    def _resize_edge_dirty_rect(self, edges: str) -> QRect:
        body = self._body_rect
        if body.isEmpty() or not edges:
            return QRect()
        pad = 4
        if len(edges) == 1:
            if edges == 'l':
                return QRect(
                    math.floor(body.left()) - pad,
                    math.floor(body.top()) - pad,
                    pad * 2 + 2,
                    math.ceil(body.height()) + pad * 2,
                )
            if edges == 'r':
                return QRect(
                    math.floor(body.right()) - pad,
                    math.floor(body.top()) - pad,
                    pad * 2 + 2,
                    math.ceil(body.height()) + pad * 2,
                )
            if edges == 't':
                return QRect(
                    math.floor(body.left()) - pad,
                    math.floor(body.top()) - pad,
                    math.ceil(body.width()) + pad * 2,
                    pad * 2 + 2,
                )
            if edges == 'b':
                return QRect(
                    math.floor(body.left()) - pad,
                    math.floor(body.bottom()) - pad,
                    math.ceil(body.width()) + pad * 2,
                    pad * 2 + 2,
                )
            return QRect()
        radius = self._body_radius()
        span = math.ceil(radius + 16.0) + pad * 2
        left_x = math.floor(body.left()) - pad
        right_x = math.ceil(body.right()) + pad - span
        top_y = math.floor(body.top()) - pad
        bottom_y = math.ceil(body.bottom()) + pad - span
        if edges == 'lt':
            return QRect(left_x, top_y, span, span)
        if edges == 'rt':
            return QRect(right_x, top_y, span, span)
        if edges == 'lb':
            return QRect(left_x, bottom_y, span, span)
        if edges == 'rb':
            return QRect(right_x, bottom_y, span, span)
        return QRect()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = isDarkTheme()
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
        if self._transition is not None:
            self._paint_transition(painter, dark=dark, dpr=dpr)
            return
        dirty = event.rect()

        body = self._body_rect
        radius = self._body_radius()
        card_bounds = body.adjusted(-12.0, -12.0, 12.0, 12.0).toAlignedRect()
        if dirty.intersects(card_bounds):
            self._paint_resize_hit_halo(painter, body, radius)
            _paint_floating_card(
                painter,
                body,
                radius,
                dark=dark,
                dpr=dpr,
                cached=not self._resizing,
            )

            if (
                self._effective_show_script()
                and not self._script_drawer.isHidden()
                and dirty.intersects(self._script_drawer.geometry())
            ):
                self._paint_integrated_script_surface(painter, body, radius, dark=dark)

            prog_rect = self._progress_dirty_rect()
            if not prog_rect.isEmpty() and dirty.intersects(prog_rect):
                self._paint_progress_hairline(painter, body, radius, dark=dark)

            if self._resizing:
                ring = QColor(_accent_tint())
                ring.setAlpha(125 if dark else 108)
                painter.save()
                painter.setPen(QPen(ring, 1.25))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(
                    body.adjusted(0.5, 0.5, -0.5, -0.5),
                    max(1.0, radius - 0.5),
                    max(1.0, radius - 0.5),
                )
                painter.restore()
                if self._resize_edges:
                    self._paint_resize_edge_highlight(
                        painter, body, radius, self._resize_edges, 1.0, dark=dark, active=True
                    )
            elif self._hovered_resize_edges:
                edge_rect = self._resize_edge_dirty_rect(self._hovered_resize_edges)
                if dirty.intersects(edge_rect):
                    self._paint_resize_edge_highlight(
                        painter, body, radius, self._hovered_resize_edges, 1.0, dark=dark, active=False
                    )

        if self._toast_visible and not self._toast.isHidden():
            toast_r = self._toast_rect()
            if dirty.intersects(toast_r.adjusted(-12.0, -12.0, 12.0, 12.0).toAlignedRect()):
                _paint_floating_card(painter, toast_r, 12.0, dark=dark, dpr=dpr, cached=True)

    def _paint_transition(self, painter: QPainter, *, dark: bool, dpr: float):
        """在固定画布内单帧绘制形态过渡（展开/收起讲稿、完整条↔迷你胶囊），全程零顶层窗口缩放。"""
        tr = self._transition
        if tr is None:
            return
        body = tr.current_body()
        radius = tr.current_radius()
        if not body.isEmpty():
            _paint_card_surface(painter, body, radius, dark=dark)

            if tr.kind == 'script':
                pill = tr.current_pill_rect()
                drawer = tr.current_drawer_rect(body, pill)
                full_w, full_h = tr.drawer_full_size
                open_ratio = (
                    min(1.0, drawer.width() / max(1.0, float(full_w)))
                    if tr.vertical else min(1.0, drawer.height() / max(1.0, float(full_h)))
                )
                if drawer.width() > 0.5 and drawer.height() > 0.5:
                    surface_alpha = min(1.0, open_ratio / 0.35)
                    self._paint_integrated_script_surface(
                        painter,
                        body,
                        radius,
                        dark=dark,
                        drawer_rect=drawer,
                        vertical=tr.vertical,
                        opens_downward=tr.opens_downward,
                        opens_rightward=tr.opens_rightward,
                        opacity=surface_alpha,
                    )
                    if tr.drawer_pixmap is not None and not tr.drawer_pixmap.isNull():
                        raw_alpha = max(0.0, min(1.0, (open_ratio - 0.14) / 0.56))
                        content_alpha = raw_alpha * (2.0 - raw_alpha)
                        if content_alpha > 0.01:
                            shift = (1.0 - open_ratio) * 10.0
                            if tr.vertical:
                                draw_pt = QPointF(
                                    drawer.left() - shift if tr.opens_rightward else drawer.left() + shift,
                                    drawer.top(),
                                )
                            else:
                                draw_pt = QPointF(
                                    drawer.left(),
                                    drawer.top() - shift if tr.opens_downward else drawer.top() + shift,
                                )
                            clip = QPainterPath()
                            clip.addRoundedRect(
                                body.adjusted(1.0, 1.0, -1.0, -1.0),
                                max(1.0, radius - 1.0),
                                max(1.0, radius - 1.0),
                            )
                            painter.save()
                            painter.setClipPath(clip)
                            painter.setClipRect(drawer, Qt.ClipOperation.IntersectClip)
                            painter.setOpacity(content_alpha)
                            if shift > 0.01:
                                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                            painter.drawPixmap(draw_pt, tr.drawer_pixmap)
                            painter.restore()
                self._paint_progress_hairline(
                    painter,
                    body,
                    radius,
                    dark=dark,
                    expanded_override=(open_ratio >= 0.08),
                    drawer_override=drawer,
                    vertical_override=tr.vertical,
                    opens_downward_override=tr.opens_downward,
                    opens_rightward_override=tr.opens_rightward,
                )
            elif tr.kind == 'mini':
                clip = QPainterPath()
                clip.addRoundedRect(
                    body.adjusted(1.0, 1.0, -1.0, -1.0),
                    max(1.0, radius - 1.0),
                    max(1.0, radius - 1.0),
                )
                painter.save()
                painter.setClipPath(clip)
                self._paint_mini_transition_content(painter, tr, origin_offset=QPointF(0.0, 0.0))
                painter.restore()

        if self._toast_visible and not self._toast.isHidden():
            toast_r = self._toast_rect()
            _paint_floating_card(painter, toast_r, 12.0, dark=dark, dpr=dpr, cached=True)

    def _paint_resize_edge_highlight(self, painter: QPainter, body: QRectF, radius: float,
                                     edges: str, strength: float, *, dark: bool, active: bool):
        """悬停或拖动缩放热区时，柔和点亮对应边或圆角，提供明确而克制的缩放手感。"""
        if body.isEmpty() or strength <= 0.01:
            return
        b = body.adjusted(0.6, 0.6, -0.6, -0.6)
        r = min(max(2.0, radius - 0.6), b.width() / 2.0, b.height() / 2.0)
        accent = _accent_tint()
        peak_alpha = round((215 if active else (150 if dark else 132)) * max(0.0, min(1.0, strength)))
        pen_w = 2.0 if active else 1.65

        painter.save()
        if len(edges) == 1:
            c_mid = QColor(accent)
            c_mid.setAlpha(peak_alpha)
            c_end = QColor(accent)
            c_end.setAlpha(0)
            if edges in ('l', 'r'):
                x = b.left() if edges == 'l' else b.right()
                y1, y2 = b.top() + r, b.bottom() - r
                if y2 > y1 + 4.0:
                    grad = QLinearGradient(x, y1, x, y2)
                    grad.setColorAt(0.0, c_end)
                    grad.setColorAt(0.22, c_mid)
                    grad.setColorAt(0.78, c_mid)
                    grad.setColorAt(1.0, c_end)
                    pen = QPen(grad, pen_w)
                    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                    painter.setPen(pen)
                    painter.drawLine(QPointF(x, y1), QPointF(x, y2))
            else:
                y = b.top() if edges == 't' else b.bottom()
                x1, x2 = b.left() + r, b.right() - r
                if x2 > x1 + 4.0:
                    grad = QLinearGradient(x1, y, x2, y)
                    grad.setColorAt(0.0, c_end)
                    grad.setColorAt(0.22, c_mid)
                    grad.setColorAt(0.78, c_mid)
                    grad.setColorAt(1.0, c_end)
                    pen = QPen(grad, pen_w)
                    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                    painter.setPen(pen)
                    painter.drawLine(QPointF(x1, y), QPointF(x2, y))
        else:
            arm = min(14.0, max(6.0, min(b.width(), b.height()) * 0.16))
            path = QPainterPath()
            d = r * 2.0
            if edges == 'lt':
                path.moveTo(b.left(), b.top() + r + arm)
                path.lineTo(b.left(), b.top() + r)
                path.arcTo(QRectF(b.left(), b.top(), d, d), 180.0, -90.0)
                path.lineTo(b.left() + r + arm, b.top())
            elif edges == 'rt':
                path.moveTo(b.right() - r - arm, b.top())
                path.lineTo(b.right() - r, b.top())
                path.arcTo(QRectF(b.right() - d, b.top(), d, d), 90.0, -90.0)
                path.lineTo(b.right(), b.top() + r + arm)
            elif edges == 'rb':
                path.moveTo(b.right(), b.bottom() - r - arm)
                path.lineTo(b.right(), b.bottom() - r)
                path.arcTo(QRectF(b.right() - d, b.bottom() - d, d, d), 0.0, -90.0)
                path.lineTo(b.right() - r - arm, b.bottom())
            elif edges == 'lb':
                path.moveTo(b.left() + r + arm, b.bottom())
                path.lineTo(b.left() + r, b.bottom())
                path.arcTo(QRectF(b.left(), b.bottom() - d, d, d), 270.0, -90.0)
                path.lineTo(b.left(), b.bottom() - r - arm)
            c = QColor(accent)
            c.setAlpha(peak_alpha)
            pen = QPen(c, pen_w)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
        painter.restore()

    def _paint_resize_hit_halo(self, painter: QPainter, body: QRectF, radius: float):
        """在可缩放方向外缘铺设 1/255 不可见命中层，让 Windows 分层窗口外扩 8px 边角都能轻松点中缩放。"""
        if self._minimized_pill or body.isEmpty():
            return
        show_script = self._effective_show_script()
        allow_h = (self._orientation == 'horizontal') or show_script
        allow_v = (self._orientation == 'vertical') or show_script
        if not (allow_h or allow_v):
            return
        dx = float(self._RESIZE_OUTER) if allow_h else 0.0
        dy = float(self._RESIZE_OUTER) if allow_v else 0.0
        halo = body.adjusted(-dx, -dy, dx, dy)
        # 边角可缩放时采用小圆角，确保四角外侧热区不被过度倒角裁成透明穿透。
        halo_r = 6.0 if (allow_h and allow_v) else min(halo.width() / 2.0, halo.height() / 2.0, radius)
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 1))
        painter.drawRoundedRect(halo, halo_r, halo_r)
        painter.restore()

    def _paint_integrated_script_surface(
        self,
        painter: QPainter,
        body: QRectF,
        radius: float,
        *,
        dark: bool,
        drawer_rect: QRectF | None = None,
        vertical: bool | None = None,
        opens_downward: bool | None = None,
        opens_rightward: bool | None = None,
        opacity: float = 1.0,
    ):
        """在主悬浮卡片内部绘制微沉降底色、轻柔内阴影与极细内分隔线，使提词区与控制区自然融合。"""
        drawer = drawer_rect if drawer_rect is not None else self._drawer_rect()
        if drawer.width() <= 0.0 or drawer.height() <= 0.0 or opacity <= 0.005:
            return
        vert = (self._orientation == 'vertical') if vertical is None else bool(vertical)
        down = self._opens_downward if opens_downward is None else bool(opens_downward)
        right = self._opens_rightward if opens_rightward is None else bool(opens_rightward)

        painter.save()
        if opacity < 0.999:
            painter.setOpacity(painter.opacity() * max(0.0, min(1.0, opacity)))
        clip = QPainterPath()
        clip.addRoundedRect(body.adjusted(1.0, 1.0, -1.0, -1.0), max(1.0, radius - 1.0), max(1.0, radius - 1.0))
        painter.setClipPath(clip)

        tint = QColor(12, 13, 18, 56) if dark else QColor(15, 23, 42, 8)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(tint)
        painter.drawRect(drawer)

        # 沿分界处叠加极浅内阴影，营造层次分明但不生硬的微沉降玻璃质感。
        shadow_alpha = 26 if dark else 11
        if vert:
            span = min(8.0, drawer.width())
            if span > 0.5:
                if right:
                    g = QLinearGradient(drawer.left(), 0.0, drawer.left() + span, 0.0)
                    g.setColorAt(0.0, QColor(0, 0, 0, shadow_alpha))
                    g.setColorAt(1.0, QColor(0, 0, 0, 0))
                    painter.fillRect(QRectF(drawer.left(), drawer.top(), span, drawer.height()), g)
                else:
                    g = QLinearGradient(drawer.right(), 0.0, drawer.right() - span, 0.0)
                    g.setColorAt(0.0, QColor(0, 0, 0, shadow_alpha))
                    g.setColorAt(1.0, QColor(0, 0, 0, 0))
                    painter.fillRect(QRectF(drawer.right() - span, drawer.top(), span, drawer.height()), g)
        else:
            span = min(7.0, drawer.height())
            if span > 0.5:
                if down:
                    g = QLinearGradient(0.0, drawer.top(), 0.0, drawer.top() + span)
                    g.setColorAt(0.0, QColor(0, 0, 0, shadow_alpha))
                    g.setColorAt(1.0, QColor(0, 0, 0, 0))
                    painter.fillRect(QRectF(drawer.left(), drawer.top(), drawer.width(), span), g)
                else:
                    g = QLinearGradient(0.0, drawer.bottom(), 0.0, drawer.bottom() - span)
                    g.setColorAt(0.0, QColor(0, 0, 0, shadow_alpha))
                    g.setColorAt(1.0, QColor(0, 0, 0, 0))
                    painter.fillRect(QRectF(drawer.left(), drawer.bottom() - span, drawer.width(), span), g)

        seam = QColor(255, 255, 255, 22) if dark else QColor(15, 23, 42, 16)
        painter.setPen(QPen(seam, 1.0))
        if vert:
            x = drawer.left() + 0.5 if right else drawer.right() - 0.5
            painter.drawLine(QPointF(x, body.top() + 1.0), QPointF(x, body.bottom() - 1.0))
        else:
            y = drawer.top() + 0.5 if down else drawer.bottom() - 0.5
            painter.drawLine(QPointF(body.left() + 1.0, y), QPointF(body.right() - 1.0, y))
        painter.restore()

    def _paint_progress_hairline(
        self,
        painter: QPainter,
        body: QRectF,
        radius: float,
        *,
        dark: bool,
        expanded_override: bool | None = None,
        drawer_override: QRectF | None = None,
        vertical_override: bool | None = None,
        opens_downward_override: bool | None = None,
        opens_rightward_override: bool | None = None,
    ):
        ratio = max(0.0, min(1.0, self._progress))
        preparing = bool(self._state.preparing)
        if not preparing and not self._state.playing and ratio <= 0.001:
            return
        track, vertical = self._progress_bar_geometry(
            body_override=body,
            radius_override=radius,
            expanded_override=expanded_override,
            drawer_override=drawer_override,
            vertical_override=vertical_override,
            opens_downward_override=opens_downward_override,
            opens_rightward_override=opens_rightward_override,
        )
        if track.isEmpty():
            return

        painter.save()
        track_color = QColor(255, 255, 255, 22) if dark else QColor(15, 23, 42, 15)
        accent = _accent_tint()
        accent_bright = accent.lighter(125 if dark else 118)
        painter.setPen(Qt.PenStyle.NoPen)

        if vertical:
            bar_w = track.width()
            bar_x = track.left()
            track_y = track.top()
            track_h = track.height()
            painter.setBrush(track_color)
            painter.drawRoundedRect(track, bar_w / 2.0, bar_w / 2.0)

            if preparing:
                seg_h = max(24.0, track_h * 0.34)
                p = self.pulse_phase()
                seg_y = track_y - seg_h + (track_h + seg_h) * p
                shimmer = QLinearGradient(bar_x, seg_y, bar_x, seg_y + seg_h)
                c0 = QColor(accent)
                c0.setAlpha(0)
                shimmer.setColorAt(0.0, c0)
                shimmer.setColorAt(0.5, accent_bright)
                shimmer.setColorAt(1.0, c0)
                painter.setClipRect(track)
                painter.setBrush(shimmer)
                painter.drawRoundedRect(QRectF(bar_x, seg_y, bar_w, seg_h), bar_w / 2.0, bar_w / 2.0)
            elif ratio > 0.001:
                fill_h = max(bar_w, track_h * ratio)
                fill_grad = QLinearGradient(bar_x, track_y, bar_x, track_y + fill_h)
                tail = QColor(accent)
                tail.setAlpha(185)
                fill_grad.setColorAt(0.0, tail)
                fill_grad.setColorAt(0.82, accent)
                fill_grad.setColorAt(1.0, accent_bright)
                painter.setBrush(fill_grad)
                painter.drawRoundedRect(QRectF(bar_x, track_y, bar_w, fill_h), bar_w / 2.0, bar_w / 2.0)
        else:
            bar_h = track.height()
            bar_y = track.top()
            track_x = track.left()
            track_w = track.width()
            painter.setBrush(track_color)
            painter.drawRoundedRect(track, bar_h / 2.0, bar_h / 2.0)

            if preparing:
                seg_w = max(32.0, track_w * 0.32)
                p = self.pulse_phase()
                seg_x = track_x - seg_w + (track_w + seg_w) * p
                shimmer = QLinearGradient(seg_x, bar_y, seg_x + seg_w, bar_y)
                c0 = QColor(accent)
                c0.setAlpha(0)
                shimmer.setColorAt(0.0, c0)
                shimmer.setColorAt(0.5, accent_bright)
                shimmer.setColorAt(1.0, c0)
                painter.setClipRect(track)
                painter.setBrush(shimmer)
                painter.drawRoundedRect(QRectF(seg_x, bar_y, seg_w, bar_h), bar_h / 2.0, bar_h / 2.0)
            elif ratio > 0.001:
                fill_w = max(bar_h, track_w * ratio)
                fill_grad = QLinearGradient(track_x, bar_y, track_x + fill_w, bar_y)
                tail = QColor(accent)
                tail.setAlpha(185)
                fill_grad.setColorAt(0.0, tail)
                fill_grad.setColorAt(0.82, accent)
                fill_grad.setColorAt(1.0, accent_bright)
                painter.setBrush(fill_grad)
                painter.drawRoundedRect(QRectF(track_x, bar_y, fill_w, bar_h), bar_h / 2.0, bar_h / 2.0)
        painter.restore()
