"""为已导入的 PPT 连接或启动放映，管理本次打开的临时文稿。"""

import contextlib
import logging
import shutil
import threading
from pathlib import Path

from app.presentation.com import (
    application_candidates,
    application_pid,
    ensure_com,
    running_applications,
)
from app.presentation.control import PresentationControl, list_presentations
from app.workspaces import TemporaryWorkspace

logger = logging.getLogger(__name__)

_cancel_state = threading.local()


class SessionStartCancelled(Exception):
    """放映启动在后台线程中被用户主动取消。"""


@contextlib.contextmanager
def session_cancel_scope(check):
    """在当前线程为 PresentationSession.start 绑定取消检查回调。"""
    previous = getattr(_cancel_state, 'check', None)
    _cancel_state.check = check
    try:
        yield
    finally:
        _cancel_state.check = previous


def _check_cancelled():
    check = getattr(_cancel_state, 'check', None)
    if callable(check) and check():
        raise SessionStartCancelled()


def _is_com_dispatch(obj) -> bool:
    ole = getattr(obj, '_oleobj_', None)
    if ole is None:
        return False
    return any(cls.__name__ == 'PyIUnknown' for cls in type(ole).__mro__)


def marshal_session_for_gui(session):
    """将后台 STA 线程创建的 COM 会话封送为跨线程流；测试桩对象直接透传。"""
    if (not isinstance(session, PresentationSession)
            or session.presentation is None
            or not _is_com_dispatch(session.presentation.window)):
        return 'direct', session

    import pythoncom

    streams = []
    index_by_id = {}

    def marshal_obj(obj):
        if obj is None or not _is_com_dispatch(obj):
            return None
        key = id(obj)
        slot = index_by_id.get(key)
        if slot is None:
            stream = pythoncom.CoMarshalInterThreadInterfaceInStream(
                pythoncom.IID_IDispatch, obj._oleobj_
            )
            slot = len(streams)
            streams.append(stream)
            index_by_id[key] = slot
        return slot

    pres = session.presentation
    try:
        app_slot = marshal_obj(session.application)
        doc_slot = marshal_obj(session.document)
        win_slot = marshal_obj(session.window)
        pres_win_slot = marshal_obj(pres.window)
        pres_app_slot = marshal_obj(pres.application)
    except Exception:
        for stream in streams:
            try:
                stream.Seek(0, 0)
                pythoncom.CoReleaseMarshalData(stream)
            except Exception:
                pass
        raise

    payload = {
        'streams': streams,
        'app_slot': app_slot,
        'doc_slot': doc_slot,
        'win_slot': win_slot,
        'pres_win_slot': pres_win_slot,
        'pres_app_slot': pres_app_slot,
        'owned_pid': session.owned_pid,
        'directory': session.directory,
        'original_position': session.original_position,
        'control': {
            'provider': pres.provider,
            'prog_id': pres.prog_id,
            'show_index': pres.show_index,
            'require_fullscreen': pres.require_fullscreen,
            'name': pres.name,
            'path': pres.path,
            'slide_count': pres.slide_count,
            'slide_size': pres.slide_size,
            'viewport_hwnd': pres.viewport_hwnd,
            'source_path': getattr(pres, 'source_path', ''),
        },
    }
    # 解除后台线程对 COM 代理和临时目录的引用，所有权转交封送流与界面线程。
    pres.window = None
    pres.application = None
    pres.presentation = None
    session.presentation = None
    session.window = None
    session.document = None
    session.application = None
    session.directory = None
    return 'marshaled', payload


def unmarshal_session_on_gui(bundle):
    """在界面线程解封后台线程创建的 COM 会话并重建控制对象。"""
    kind, payload = bundle
    if kind == 'direct':
        return payload

    import pythoncom
    import win32com.client

    ensure_com()
    unmarshaled = []
    first_error = None
    for stream in payload['streams']:
        try:
            disp = pythoncom.CoGetInterfaceAndReleaseStream(stream, pythoncom.IID_IDispatch)
            unmarshaled.append(win32com.client.dynamic.Dispatch(disp))
        except Exception as exc:
            unmarshaled.append(None)
            if first_error is None:
                first_error = exc

    def slot(name):
        idx = payload[name]
        return unmarshaled[idx] if idx is not None and idx < len(unmarshaled) else None

    session = PresentationSession()
    session.application = slot('app_slot')
    session.document = slot('doc_slot')
    session.window = slot('win_slot')
    session.owned_pid = payload['owned_pid']
    session.directory = payload['directory']
    session.original_position = payload['original_position']
    if first_error is not None:
        session.close(restore_position=False)
        raise first_error

    try:
        session.presentation = PresentationControl.from_marshaled(
            slot('pres_win_slot'), slot('pres_app_slot'), payload['control']
        )
    except Exception:
        session.close(restore_position=False)
        raise
    return session


def discard_marshaled_session(bundle):
    """安全丢弃已取消或过期的封送会话，确保释放 COM 流、放映副本与临时目录。"""
    if bundle is None:
        return
    try:
        session = unmarshal_session_on_gui(bundle)
    except Exception:
        return
    try:
        session.close(restore_position=False)
    except Exception:
        logger.debug('丢弃过期放映会话时清理失败', exc_info=True)


class PresentationSession:
    def __init__(self):
        self.presentation = None
        self.application = None
        self.document = None
        self.directory = None
        self.window = None
        self.owned_pid = None
        self.original_position = None

    @classmethod
    def start(cls, source, *, reuse_open=False, allow_start=True, windowed=False, preference='auto'):
        """复用对应放映；普通播放可从已打开文稿启动，否则使用只读副本。"""
        # COM 桥接库在放映操作的线程内加载，不在应用导入阶段初始化。
        import win32com.client
        import win32process

        source = Path(source).resolve()
        if not source.is_file() or source.suffix.lower() not in ('.ppt', '.pptx'):
            raise RuntimeError('找不到关联的 PPT，请重新关联文稿。')
        if not ensure_com():
            raise RuntimeError('无法连接演示软件，请检查 PowerPoint 或 WPS 演示。')
        _check_cancelled()
        running_cache = {}
        shows = list_presentations(
            fullscreen_only=False, capture_window=not reuse_open, applications_cache=running_cache)
        _check_cancelled()
        if preference in ('powerpoint', 'wps'):
            label = 'WPS 演示' if preference == 'wps' else 'PowerPoint'
            shows.sort(key=lambda show: show.provider != label)
        for presentation in shows:
            if presentation.matches_source(source):
                session = cls()
                session.presentation = presentation
                session.remember_position()
                return session

        if not allow_start:
            raise RuntimeError('请先在 PowerPoint 或 WPS 中开始放映对应 PPT，再点击播放。')

        running = list(running_cache['items']) if 'items' in running_cache else list(running_applications())
        opened = []
        preferred = set()
        for prog_id, provider, application in running:
            _check_cancelled()
            try:
                for index in range(1, int(application.Presentations.Count) + 1):
                    try:
                        document = application.Presentations.Item(index)
                        if Path(str(document.FullName)).resolve() == source:
                            preferred.add(id(application))
                            opened.append((prog_id, provider, application, document))
                    except Exception:
                        continue
            except Exception:
                continue
        providers = application_candidates(sorted(running, key=lambda item: id(item[2]) not in preferred),
                                          preference)
        if reuse_open and opened:
            if preference in ('powerpoint', 'wps'):
                opened.sort(key=lambda item: item[1] != ('WPS 演示' if preference == 'wps' else 'PowerPoint'))
            for prog_id, provider, application, document in opened:
                _check_cancelled()
                session = cls()
                try:
                    session.application = application
                    # 使用内存中的文稿；不改放映设置、保存状态或编辑窗口。
                    # 只拥有本次启动的放映，不拥有用户的文稿或演示软件。
                    session.window = cls._run_open_document(document,
                                                            windowed and provider == 'PowerPoint')
                    session.presentation = PresentationControl(
                        session.window, provider, prog_id, session._show_index(), session.application,
                        capture_window=False)
                    session.presentation.require_fullscreen = False
                    return session
                except SessionStartCancelled:
                    session.close(restore_position=False)
                    raise
                except Exception:
                    logger.warning('%s 从已打开文稿启动放映失败', provider, exc_info=True)
                    session.close(restore_position=False)
            raise RuntimeError('无法从已打开的 PPT 启动放映，请在演示软件中手动开始放映后重试。')
        for prog_id, provider, running_application in providers:
            _check_cancelled()
            session = cls()
            security = None
            application = None

            def restore_security(target=session):
                nonlocal security
                if target.application is not None and security is not None:
                    try:
                        target.application.AutomationSecurity = security
                    except Exception:
                        logger.warning('无法恢复演示软件安全设置', exc_info=True)
                    security = None

            try:
                started = running_application is None
                original_pids = set(win32process.EnumProcesses()) if started else None
                application = running_application if not started else win32com.client.DispatchEx(prog_id)
                session.application = win32com.client.dynamic.Dispatch(application)
                if started:
                    pid = application_pid(session.application)
                    session.owned_pid = pid if pid and pid not in original_pids else None
                else:
                    session.owned_pid = None
                _check_cancelled()
                session.directory = TemporaryWorkspace(prefix='pptreviewer-show-')
                copy = Path(session.directory.name) / (source.stem + '-slideshow' + source.suffix)
                shutil.copyfile(source, copy)
                _check_cancelled()
                try:
                    security = session.application.AutomationSecurity
                    session.application.AutomationSecurity = 3
                except Exception:
                    pass
                session.document = session.application.Presentations.Open(str(copy), -1, 0, 0)
                _check_cancelled()
                settings = session.document.SlideShowSettings
                settings.ShowType = 2 if windowed and provider == 'PowerPoint' else 1
                if windowed and provider == 'PowerPoint':
                    settings.ShowScrollbar = 0
                settings.RangeType = 1  # ppShowAll：配音时间轴可以访问所有页面。
                settings.AdvanceMode = 1
                settings.ShowWithAnimation = -1
                if not reuse_open:
                    try:
                        settings.ShowPresenterView = 0
                    except Exception:
                        pass  # 部分 WPS 版本没有此属性。
                session.window = settings.Run()
                # 修改 SlideShowSettings 会把只读副本标为已修改；启动后立刻复位，
                # 避免自然播完或按 Esc 退出隐藏副本时 PowerPoint 弹出保存提示。
                try:
                    session.document.Saved = -1
                except Exception:
                    logger.debug('无法清除放映副本的修改状态', exc_info=True)
                index = session._show_index()
                session.presentation = PresentationControl(session.window, provider, prog_id, index,
                                                             session.application,
                                                             capture_window=not reuse_open)
                session.presentation.source_path = str(source)
                session.presentation.name = source.name
                return session
            except SessionStartCancelled:
                restore_security()
                session.close(restore_position=False)
                raise
            except Exception:
                logger.warning('%s 自动启动放映失败', provider, exc_info=True)
                restore_security()
                session.close()
            finally:
                restore_security()
        raise RuntimeError('无法启动 PPT 放映，请确认已安装 PowerPoint 或 WPS 演示，且文稿能正常打开。')

    @staticmethod
    def _run_open_document(document, windowed):
        if not windowed:
            return document.SlideShowSettings.Run()
        settings = document.SlideShowSettings
        original, scrollbar, saved = settings.ShowType, settings.ShowScrollbar, document.Saved
        try:
            settings.ShowType = 2
            settings.ShowScrollbar = 0
            return settings.Run()
        finally:
            # 只影响本次启动；保留用户文稿的原设置及未保存状态。
            try:
                settings.ShowScrollbar = scrollbar
            finally:
                try:
                    settings.ShowType = original
                finally:
                    document.Saved = saved

    def _show_index(self):
        windows = self.application.SlideShowWindows
        for index in range(1, int(windows.Count) + 1):
            try:
                if windows.Item(index)._oleobj_ == self.window._oleobj_:
                    return index
            except AttributeError:
                if windows.Item(index) is self.window:
                    return index
        raise RuntimeError('未找到刚启动的 PPT 放映。')

    def remember_position(self):
        try:
            view = self.presentation.window.View
            page = int(view.Slide.SlideIndex)
            try:
                click = int(view.GetClickIndex())
            except Exception:
                click = None
            self.original_position = page, click
        except Exception:
            pass

    def refresh_window(self):
        if self.presentation.hwnd:
            self.presentation._verify_window()
            return True
        if self.application is not None:
            self.presentation.show_index = self._show_index()
        self.presentation.restore_auto_window()
        return True

    def close(self, *, restore_position=True):
        if self.presentation is not None:
            self.presentation.restore()
            if restore_position and self.original_position is not None and self.presentation.is_active():
                try:
                    page, click = self.original_position
                    view = self.presentation.window.View
                    view.GotoSlide(page, True)
                    if click is not None and self.presentation.provider != 'WPS 演示':
                        view.GotoClick(click)
                except Exception:
                    logger.warning('无法恢复原放映位置', exc_info=True)
            self.presentation = None
            self.original_position = None
        # 只读副本的放映设置和加载项也可能标记为已修改。
        # 退出放映前丢弃副本变更，避免保存提示阻塞清理；不涉及用户文稿。
        if self.document is not None and self.directory is not None:
            try:
                self.document.Saved = -1
            except Exception:
                logger.debug('无法清除放映副本的修改状态', exc_info=True)
        if self.window is not None:
            try:
                self.window.View.Exit()
            except Exception:
                logger.debug('本次放映已结束', exc_info=True)
            self.window = None
        if self.document is not None:
            try:
                self.document.Close()
            except Exception:
                # 隐藏打开的 PowerPoint 文稿可能随放映退出而自动关闭。
                still_open = True
                try:
                    documents = self.application.Presentations
                    still_open = any(documents.Item(index)._oleobj_ == self.document._oleobj_
                                     for index in range(1, int(documents.Count) + 1))
                except Exception:
                    pass
                if still_open:
                    logger.warning('无法关闭放映文稿副本', exc_info=True)
                else:
                    logger.debug('放映文稿副本已随放映关闭')
            self.document = None
        if self.application is not None and self.owned_pid:
            try:
                if int(self.application.Presentations.Count) == 0:
                    self.application.Quit()
            except Exception:
                logger.debug('未退出放映使用的演示软件', exc_info=True)
        self.application = None
        self.owned_pid = None
        if self.directory is not None:
            try:
                self.directory.cleanup()
            except OSError:
                logger.warning('放映文稿副本清理失败', exc_info=True)
            self.directory = None
