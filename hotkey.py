# -*- coding: utf-8 -*-
"""全局触发键：Windows 虚拟键码 → 名称、GetAsyncKeyState 轮询。

不装钩子、不需要管理员权限，游戏窗口在前台时也能读到按键状态。
支持键盘任意键（F1~F24、字母数字、修饰键、空格等）和鼠标侧键（VK_XBUTTON1/2）。
"""
import ctypes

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


def is_down(vk):
    """全局查询某个虚拟键当前是否按下（含游戏窗口在前台时）。"""
    vk = normalize_vk(vk)
    try:
        state = ctypes.windll.user32.GetAsyncKeyState(vk)
        return bool(state & 0x8000)
    except Exception:
        return False
