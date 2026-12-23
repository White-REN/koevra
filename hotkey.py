# -*- coding: utf-8 -*-
"""全局触发键：Raw Input 后台监听 + GetAsyncKeyState 轮询兜底。

- Raw Input（RIDEV_INPUTSINK）在独立线程的隐藏窗口里收键盘 / 鼠标侧键的 WM_INPUT，
  不抢焦点、不装钩子，KOEVRA 在后台、游戏窗口在前台时也能收到按下与松开。
- GetAsyncKeyState 作为兜底：Raw Input 启动失败或尚未就绪时仍能轮询。
- 若游戏以管理员权限运行（带反作弊的客户端常见），Windows 的权限隔离可能让普通权限
  进程读不到按键；界面上的「管理员重启」会调用 relaunch_as_admin() 重新以管理员身份启动。
"""
import ctypes
import os
import subprocess
import sys
import threading
from ctypes import wintypes

DEFAULT_PTT_VK = 0x77      # F8
MOUSE_BACK_VK = 0x05      # 鼠标侧键 1（后退键）
MOUSE_FWD_VK = 0x06       # 鼠标侧键 2（前进键）

_VK_NAMES = {
    0x05: "鼠标侧键 1",
    0x06: "鼠标侧键 2",
    0x08: "Backspace",
    0x09: "Tab",
    0x0D: "Enter",
    0x10: "Shift",
    0x11: "Ctrl",
    0x12: "Alt",
    0x13: "Pause",
    0x14: "CapsLock",
    0x1B: "Esc",
    0x20: "空格",
    0x21: "PageUp",
    0x22: "PageDown",
    0x23: "End",
    0x24: "Home",
    0x25: "←",
    0x26: "↑",
    0x27: "→",
    0x28: "↓",
    0x2C: "PrtSc",
    0x2D: "Insert",
    0x2E: "Delete",
    0x5B: "左 Win",
    0x5C: "右 Win",
    0x5D: "菜单键",
    0x90: "NumLock",
    0x91: "ScrollLock",
    0xA0: "左 Shift",
    0xA1: "右 Shift",
    0xA2: "左 Ctrl",
    0xA3: "右 Ctrl",
    0xA4: "左 Alt",
    0xA5: "右 Alt",
    0xBA: ";",
    0xBB: "=",
    0xBC: ",",
    0xBD: "-",
    0xBE: ".",
    0xBF: "/",
    0xC0: "`",
    0xDB: "[",
    0xDC: "\\",
    0xDD: "]",
    0xDE: "'",
}


def normalize_vk(value):
    """把配置里的键码收敛成合法虚拟键码（1~254），非法回默认 F8。"""
    try:
        v = int(value)
    except (TypeError, ValueError):
        return DEFAULT_PTT_VK
    if 1 <= v <= 254:
        return v
    return DEFAULT_PTT_VK


def vk_name(vk):
    """虚拟键码 → 给界面看的名字（尽量用系统键盘布局名称，取不到用兜底）。"""
    vk = normalize_vk(vk)
    if vk in _VK_NAMES:
        return _VK_NAMES[vk]
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x6F}"
    if 0x60 <= vk <= 0x69:
        return f"小键盘 {vk - 0x60}"
    if 0x30 <= vk <= 0x39:
        return chr(vk)
    if 0x41 <= vk <= 0x5A:
        return chr(vk)
    try:
        user32 = ctypes.windll.user32
        scan = user32.MapVirtualKeyW(vk, 0)   # MAPVK_VK_TO_VSC
        buf = ctypes.create_unicode_buffer(64)
        if user32.GetKeyNameTextW(scan << 16, buf, 64) and buf.value.strip():
            return buf.value.strip()
    except Exception:
        pass
    return f"VK {vk:02X}"


# ---------------- Win32 Raw Input 后台监听 ----------------
_IS_WIN = os.name == "nt"

_user32 = None
_shell32 = None

WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_INPUT = 0x00FF
RID_INPUT = 0x10000003
RIDEV_REMOVE = 0x00000001
RIDEV_INPUTSINK = 0x00000100
RIM_TYPEMOUSE = 0
RIM_TYPEKEYBOARD = 1
RI_KEY_BREAK = 0x01
RI_KEY_E0 = 0x02

_state_lock = threading.Lock()
_raw_down = set()        # Raw Input 维持的当前按下键码集合（全局）
_listener_lock = threading.Lock()
_listener_done = threading.Event()
_listener_started = False
_listener_ok = False
_listener_thread = None
_listener_hwnd = None
_wndproc_ref = None
_class_name = "KOEVRA_RAWINPUT_SINK"

# 鼠标按键位 → 虚拟键码
_MOUSE_DOWN = {0x0001: 0x01, 0x0004: 0x02, 0x0010: 0x04, 0x0040: MOUSE_BACK_VK, 0x0100: MOUSE_FWD_VK}
_MOUSE_UP = {0x0002: 0x01, 0x0008: 0x02, 0x0020: 0x04, 0x0080: MOUSE_BACK_VK, 0x0200: MOUSE_FWD_VK}
# 左右修饰键 → 通用修饰键（配置里存的是通用 VK 时也能匹配）
_GENERIC = {0xA0: 0x10, 0xA1: 0x10, 0xA2: 0x11, 0xA3: 0x11, 0xA4: 0x12, 0xA5: 0x12}

if _IS_WIN:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _LRESULT = ctypes.c_ssize_t
    _WNDPROC = ctypes.WINFUNCTYPE(_LRESULT, wintypes.HWND, wintypes.UINT,
                                  wintypes.WPARAM, wintypes.LPARAM)

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", _WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    class _RAWINPUTDEVICE(ctypes.Structure):
        _fields_ = [
            ("usUsagePage", wintypes.USHORT),
            ("usUsage", wintypes.USHORT),
            ("dwFlags", wintypes.DWORD),
            ("hwndTarget", wintypes.HWND),
        ]

    class _RAWINPUTHEADER(ctypes.Structure):
        _fields_ = [
            ("dwType", wintypes.DWORD),
            ("dwSize", wintypes.DWORD),
            ("hDevice", wintypes.HANDLE),
            ("wParam", wintypes.WPARAM),
        ]

    class _RAWKEYBOARD(ctypes.Structure):
        _fields_ = [
            ("MakeCode", wintypes.USHORT),
            ("Flags", wintypes.USHORT),
            ("Reserved", wintypes.USHORT),
            ("VKey", wintypes.USHORT),
            ("Message", wintypes.UINT),
            ("ExtraInformation", wintypes.ULONG),
        ]

    class _RAWMOUSE_BUTTONS(ctypes.Structure):
        _fields_ = [
            ("usButtonFlags", wintypes.USHORT),
            ("usButtonData", wintypes.USHORT),
        ]

    class _RAWMOUSE_BUTTONS_U(ctypes.Union):
        _fields_ = [
            ("ulButtons", wintypes.ULONG),
            ("btn", _RAWMOUSE_BUTTONS),
        ]

    class _RAWMOUSE(ctypes.Structure):
        _fields_ = [
            ("usFlags", wintypes.USHORT),
            ("_pad", wintypes.USHORT),
            ("u", _RAWMOUSE_BUTTONS_U),
            ("ulRawButtons", wintypes.ULONG),
            ("lLastX", wintypes.LONG),
            ("lLastY", wintypes.LONG),
            ("ulExtraInformation", wintypes.ULONG),
        ]

    class _RAWINPUT_DATA(ctypes.Union):
        _fields_ = [
            ("mouse", _RAWMOUSE),
            ("keyboard", _RAWKEYBOARD),
        ]

    class _RAWINPUT(ctypes.Structure):
        _fields_ = [
            ("header", _RAWINPUTHEADER),
            ("data", _RAWINPUT_DATA),
        ]

    # 显式声明参数/返回类型，避免 64 位下句柄被截断成 int
    _user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.DefWindowProcW.restype = _LRESULT
    _user32.GetRawInputData.argtypes = [
        wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p,
        ctypes.POINTER(wintypes.UINT), wintypes.UINT]
    _user32.GetRawInputData.restype = wintypes.UINT
    _user32.RegisterRawInputDevices.argtypes = [
        ctypes.POINTER(_RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT]
    _user32.RegisterRawInputDevices.restype = wintypes.BOOL
    _user32.RegisterClassExW.argtypes = [ctypes.c_void_p]
    _user32.RegisterClassExW.restype = ctypes.c_ushort
    _user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    _user32.UnregisterClassW.restype = wintypes.BOOL
    _user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
    _user32.CreateWindowExW.restype = wintypes.HWND
    _user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                    wintypes.UINT, wintypes.UINT]
    _user32.GetMessageW.restype = ctypes.c_int
    _user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.DispatchMessageW.restype = ctypes.c_ssize_t
    _user32.DestroyWindow.argtypes = [wintypes.HWND]
    _user32.PostQuitMessage.argtypes = [ctypes.c_int]
    _user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = ctypes.c_short
    _shell32.IsUserAnAdmin.restype = wintypes.BOOL
    _shell32.ShellExecuteW.argtypes = [
        wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
        wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int]
    _shell32.ShellExecuteW.restype = ctypes.c_void_p


def _vk_keys(vk, make_code, flags):
    """返回按下/松开时要同步更新的键码集合（含左右修饰键与通用修饰键的对应）。"""
    keys = {vk}
    if vk in _GENERIC:
        keys.add(_GENERIC[vk])
    elif vk == 0x10:
        keys.add(0xA1 if make_code == 0x36 else 0xA0)
    elif vk == 0x11:
        keys.add(0xA3 if (flags & RI_KEY_E0) else 0xA2)
    elif vk == 0x12:
        keys.add(0xA5 if (flags & RI_KEY_E0) else 0xA4)
    return keys


def _decode_raw_buffer(buf, nbytes):
    """解析一个完整 RAWINPUT 包，返回 [(vk, is_down), ...]。独立出来便于测试。"""
    hdr_sz = ctypes.sizeof(_RAWINPUTHEADER)
    if nbytes < hdr_sz:
        return []
    header = ctypes.cast(buf, ctypes.POINTER(_RAWINPUTHEADER)).contents
    body = ctypes.addressof(buf) + hdr_sz
    out = []
    # 实际包大小按设备类型不同（键盘 40 字节、鼠标 48 字节），不能按 sizeof(RAWINPUT) 判断
    if header.dwType == RIM_TYPEKEYBOARD:
        if nbytes < hdr_sz + ctypes.sizeof(_RAWKEYBOARD):
            return []
        kb = ctypes.cast(ctypes.c_void_p(body), ctypes.POINTER(_RAWKEYBOARD)).contents
        vk = int(kb.VKey)
        if vk == 0 or vk == 0xFF:
            return []
        down = not bool(kb.Flags & RI_KEY_BREAK)
        out.extend((k, down) for k in _vk_keys(vk, int(kb.MakeCode), int(kb.Flags)))
    elif header.dwType == RIM_TYPEMOUSE:
        if nbytes < hdr_sz + ctypes.sizeof(_RAWMOUSE):
            return []
        mouse = ctypes.cast(ctypes.c_void_p(body), ctypes.POINTER(_RAWMOUSE)).contents
        flags = int(mouse.u.btn.usButtonFlags)
        for bit, vk in _MOUSE_DOWN.items():
            if flags & bit:
                out.append((vk, True))
        for bit, vk in _MOUSE_UP.items():
            if flags & bit:
                out.append((vk, False))
    return out


def _handle_raw_input(lparam):
    size = wintypes.UINT(0)
    hdr_sz = ctypes.sizeof(_RAWINPUTHEADER)
    _user32.GetRawInputData(ctypes.c_void_p(lparam), RID_INPUT, None,
                            ctypes.byref(size), hdr_sz)
    if size.value == 0:
        return
    buf = ctypes.create_string_buffer(size.value)
    got = _user32.GetRawInputData(ctypes.c_void_p(lparam), RID_INPUT,
                                  ctypes.cast(buf, ctypes.c_void_p),
                                  ctypes.byref(size), hdr_sz)
    if got == 0 or got == 0xFFFFFFFF or got > size.value:
        return
    events = _decode_raw_buffer(buf, int(got))
    if events:
        with _state_lock:
            for vk, down in events:
                if down:
                    _raw_down.add(vk)
                else:
                    _raw_down.discard(vk)


def _wnd_proc(hwnd, msg, wparam, lparam):
    if msg == WM_INPUT:
        try:
            _handle_raw_input(lparam)
        except Exception:
            pass
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)
    if msg == WM_CLOSE:
        _user32.DestroyWindow(hwnd)
        return 0
    if msg == WM_DESTROY:
        _user32.PostQuitMessage(0)
        return 0
    return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def _listener_thread_main():
    global _listener_hwnd, _listener_ok
    hinst = _kernel32.GetModuleHandleW(None)
    atom = 0
    try:
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = _wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = _class_name
        atom = _user32.RegisterClassExW(ctypes.byref(wc))
        hwnd = _user32.CreateWindowExW(
            0, _class_name, "KOEVRA Input Listener", 0,
            0, 0, 0, 0, None, None, hinst, None)
        if not hwnd:
            return
        _listener_hwnd = hwnd
        devs = (_RAWINPUTDEVICE * 2)()
        devs[0].usUsagePage = 0x01
        devs[0].usUsage = 0x06          # 键盘
        devs[0].dwFlags = RIDEV_INPUTSINK
        devs[0].hwndTarget = hwnd
        devs[1].usUsagePage = 0x01
        devs[1].usUsage = 0x02          # 鼠标（侧键）
        devs[1].dwFlags = RIDEV_INPUTSINK
        devs[1].hwndTarget = hwnd
        if not _user32.RegisterRawInputDevices(devs, 2, ctypes.sizeof(_RAWINPUTDEVICE)):
            return
        _listener_ok = True
        _listener_done.set()
        msg = wintypes.MSG()
        while True:
            r = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if r <= 0:
                break
            _user32.TranslateMessage(ctypes.byref(msg))
            _user32.DispatchMessageW(ctypes.byref(msg))
    except Exception:
        pass
    finally:
        try:
            if _listener_hwnd:
                rm = (_RAWINPUTDEVICE * 1)()
                rm[0].usUsagePage = 0x01
                rm[0].dwFlags = RIDEV_REMOVE
                rm[0].hwndTarget = None
                rm[0].usUsage = 0x06
                _user32.RegisterRawInputDevices(rm, 1, ctypes.sizeof(_RAWINPUTDEVICE))
                rm[0].usUsage = 0x02
                _user32.RegisterRawInputDevices(rm, 1, ctypes.sizeof(_RAWINPUTDEVICE))
        except Exception:
            pass
        _listener_hwnd = None
        _listener_ok = False
        _listener_done.set()
        try:
            if atom:
                _user32.UnregisterClassW(_class_name, hinst)
        except Exception:
            pass


def start_listener(wait=0.8):
    """启动 Raw Input 后台监听线程（幂等）。返回是否已就绪；失败时 is_down 仍走轮询兜底。"""
    global _listener_started, _listener_thread, _listener_ok, _wndproc_ref
    if not _IS_WIN:
        return False
    with _listener_lock:
        if _listener_thread is not None and _listener_thread.is_alive():
            return bool(_listener_ok)
        _listener_started = True
        _listener_ok = False
        _listener_done.clear()
        if _wndproc_ref is None:
            _wndproc_ref = _WNDPROC(_wnd_proc)
        with _state_lock:
            _raw_down.clear()
        _listener_thread = threading.Thread(
            target=_listener_thread_main, name="koevra-rawinput", daemon=True)
        _listener_thread.start()
    _listener_done.wait(wait)
    return bool(_listener_ok)


def stop_listener():
    """停止 Raw Input 监听线程（程序退出或测试用）。"""
    hwnd = _listener_hwnd
    if _IS_WIN and hwnd:
        try:
            _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        except Exception:
            pass


def listener_ready():
    """Raw Input 监听线程当前是否在工作。"""
    return bool(_listener_ok and _listener_hwnd)


def raw_is_down(vk):
    """只看 Raw Input 维持的按下状态（测试/诊断用）。"""
    vk = normalize_vk(vk)
    with _state_lock:
        return vk in _raw_down


def is_down(vk):
    """全局查询某个虚拟键当前是否按下（Raw Input 监听 + GetAsyncKeyState 兜底）。"""
    vk = normalize_vk(vk)
    if raw_is_down(vk):
        return True
    if not _IS_WIN:
        return False
    try:
        state = _user32.GetAsyncKeyState(vk)
        return bool(state & 0x8000)
    except Exception:
        return False


def is_elevated():
    """当前进程是否以管理员权限运行。"""
    if not _IS_WIN:
        return False
    try:
        return bool(_shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin(argv=None):
    """以管理员身份（UAC）重新启动 KOEVRA；用户取消确认时返回 False。"""
    if not _IS_WIN:
        return False
    argv = list(sys.argv if argv is None else argv)
    try:
        exe = sys.executable
        if getattr(sys, "frozen", False):
            args = subprocess.list2cmdline(argv[1:])
            cwd = os.path.dirname(exe)
        else:
            args = subprocess.list2cmdline(argv)
            cwd = os.path.dirname(os.path.abspath(argv[0])) or os.getcwd()
        res = _shell32.ShellExecuteW(None, "runas", exe, args, cwd, 1)
        return bool(res) and int(res) > 32
    except Exception:
        return False
