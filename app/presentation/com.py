"""只连接运行中的演示软件，并从文稿注册补查其他实例。"""

import contextlib
import ctypes
import os
import re
import sys
import threading
from pathlib import Path

# pythoncom / win32com 导入可能初始化当前线程的 COM，留在放映操作入口。
# winreg 的局部导入另用于不支持 Windows 注册表时的安装检测回退。

_com_state = threading.local()


def ensure_com() -> bool:
    """在当前线程初始化 COM，成功或已初始化时返回 True。"""
    if getattr(_com_state, 'ready', False):
        return True
    try:
        import pythoncom
        try:
            pythoncom.CoInitialize()
        except Exception:
            # Qt 可能已经初始化过，这种情况直接继续。
            pass
        _com_state.ready = True
    except ImportError:
        return False
    return True


@contextlib.contextmanager
def com_apartment():
    """在当前线程平衡初始化并释放 STA COM 套间，不撤销调用线程已有的初始化。"""
    if sys.platform != 'win32':
        yield False
        return
    ole32 = ctypes.WinDLL('ole32')
    initialize = ole32.CoInitializeEx
    initialize.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    initialize.restype = ctypes.c_long
    uninitialize = ole32.CoUninitialize
    uninitialize.argtypes = []
    uninitialize.restype = None
    result = initialize(None, 2)  # COINIT_APARTMENTTHREADED
    if result < 0 and result != -2147417850:  # RPC_E_CHANGED_MODE：沿用调用线程已有的模式。
        raise OSError(f'无法初始化演示软件连接：0x{result & 0xffffffff:08X}')
    was_ready = getattr(_com_state, 'ready', False)
    _com_state.ready = True
    try:
        yield True
    finally:
        _com_state.ready = was_ready
        if result >= 0:
            uninitialize()


def application_pid(application):
    """获取演示软件所属进程；实例不提供窗口句柄时返回 None。"""
    try:
        import win32process
        return win32process.GetWindowThreadProcessId(int(application.HWND))[1]
    except Exception:
        return None


PROG_IDS = (
    ('PowerPoint.Application', 'PowerPoint'),
    ('Kwpp.Application', 'WPS 演示'),
)

PREFERENCES = (('auto', '自动选择'), ('powerpoint', 'PowerPoint 优先'), ('wps', 'WPS 演示优先'))


def installed_applications():
    """检查两种注册表视图中的启动程序是否存在，不创建 COM 实例。"""
    try:
        import winreg
    except ImportError:
        return ()
    installed = []
    for prog_id, label in PROG_IDS:
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                access = winreg.KEY_READ | view
                with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog_id + r'\CLSID', 0, access) as key:
                    clsid = winreg.QueryValueEx(key, '')[0]
                with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT,
                                    rf'CLSID\{clsid}\LocalServer32', 0, access) as key:
                    try:
                        executable = winreg.QueryValueEx(key, 'ServerExecutable')[0]
                    except OSError:
                        command = str(winreg.QueryValueEx(key, '')[0]).strip()
                        match = re.match(r'^"([^"]+)"|^(.+?\.exe)(?:\s|$)', command, re.I)
                        executable = next((part for part in match.groups() if part), '') if match else ''
                if executable and Path(os.path.expandvars(str(executable))).is_file():
                    installed.append((prog_id, label))
                    break
            except OSError:
                continue
    return tuple(installed)


def ordered_prog_ids(preference='auto'):
    """显式偏好优先；未知配置按自动选择处理。"""
    preferred = {'powerpoint': PROG_IDS[0][0], 'wps': PROG_IDS[1][0]}.get(preference)
    return tuple(sorted(PROG_IDS, key=lambda item: bool(preferred and item[0] != preferred)))


def application_candidates(running, preference='auto'):
    """自动时先复用运行实例；显式偏好允许先启动指定软件，再回退。"""
    running = list(running)
    candidates = running + [(prog, name, None) for prog, name in ordered_prog_ids(preference)
                            if not any(item[0] == prog for item in running)]
    if preference in ('powerpoint', 'wps'):
        ranks = {prog: index for index, (prog, _name) in enumerate(ordered_prog_ids(preference))}
        candidates.sort(key=lambda item: ranks.get(item[0], len(ranks)))
    return candidates

# WPS 的 Application.Name 与接口 IID 也会返回 PowerPoint 的兼容值；
# 用类型库标识区分软件，不依赖界面语言或窗口标题。
_TYPELIB_PROVIDERS = {
    '{91493440-5A91-11CF-8700-00AA0060263B}': PROG_IDS[0],
    '{44720440-94BF-4940-926D-4F38FECF2A48}': PROG_IDS[1],
}


def _identity(application):
    import pythoncom
    try:
        return application._oleobj_.QueryInterface(pythoncom.IID_IUnknown)
    except Exception:
        return id(application)


def _rot_applications(seen=None):
    """仅读取 ROT 中现存的文稿对象；不绑定文件，也不启动程序。"""
    import pythoncom
    import win32com.client
    try:
        rot = pythoncom.GetRunningObjectTable()
        context = pythoncom.CreateBindCtx(0)
        monikers = rot.EnumRunning()
    except Exception:
        return
    for moniker in monikers:
        try:
            if moniker.IsSystemMoniker() != pythoncom.MKSYS_FILEMONIKER:
                continue
            name = moniker.GetDisplayName(context, None)
            if Path(name).suffix.lower() not in ('.ppt', '.pptx'):
                continue
            document = win32com.client.dynamic.Dispatch(
                rot.GetObject(moniker).QueryInterface(pythoncom.IID_IDispatch))
            if Path(str(document.FullName)).resolve() != Path(name).resolve():
                continue
            application = document.Application
            if seen is not None:
                identity = _identity(application)
                if any(identity == item for item in seen):
                    continue
            library = application._oleobj_.GetTypeInfo().GetContainingTypeLib()[0]
            provider = _TYPELIB_PROVIDERS.get(str(library.GetLibAttr()[0]).upper())
            if provider is None:
                continue
            # 注册失效、关闭中的文稿或非演示对象不进入候选列表。
            int(application.Presentations.Count)
            int(application.SlideShowWindows.Count)
            yield provider[0], provider[1], application
        except Exception:
            continue


def running_applications():
    """返回 (ProgID, 显示名, 实例)，按 COM 身份去重；调用线程需初始化 COM。"""
    import win32com.client
    seen = []
    for prog_id, label in PROG_IDS:
        try:
            application = win32com.client.GetActiveObject(prog_id)
            identity = _identity(application)
            if any(identity == item for item in seen):
                continue
            seen.append(identity)
            yield prog_id, label, application
        except Exception:
            continue
    for prog_id, label, application in _rot_applications(seen):
        identity = _identity(application)
        if any(identity == item for item in seen):
            continue
        seen.append(identity)
        yield prog_id, label, application
