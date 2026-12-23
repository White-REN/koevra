# -*- coding: utf-8 -*-
"""WASAPI 回环/输入设备采集，重采样为 16k 单声道 16bit PCM，按 100ms 分块入队。"""
import queue
import threading
import time

import numpy as np
import pyaudiowpatch as pyaudio

TARGET_RATE = 16000
CHUNK_SAMPLES = 1600  # 100ms @ 16kHz
GATE_HOLD_SEC = 0.30  # 低于阈值后仍放行的时间，避免把句尾轻声切掉

# 游戏模式专属音频来源：进程级回环，只抓无畏契约游戏内语音进程（RiotClientServices.exe），
# 不需要虚拟声卡、不改游戏/系统输出，枪声/脚步/音乐完全不会进来。
GAME_VOICE_KEY = "gamevoice:riot"
GAME_VOICE_LABEL = "[游戏语音] 仅队友麦"
GAME_VOICE_PROCESS = "RiotClientServices.exe"


def find_process_ids(exe_name):
    """按进程名（不区分大小写）返回 PID 列表（ctypes Toolhelp32，不依赖 psutil）。"""
    if not exe_name:
        return []
    try:
        import ctypes
        from ctypes import wintypes

        TH32CS_SNAPPROCESS = 0x00000002

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32FirstW.restype = wintypes.BOOL
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        invalid = wintypes.HANDLE(-1).value
        if not snap or snap == invalid or snap == -1:
            return []
        target = exe_name.lower()
        pids = []
        try:
            pe = PROCESSENTRY32W()
            pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(pe))
            while ok:
                if pe.szExeFile.lower() == target:
                    pids.append(int(pe.th32ProcessID))
                ok = k32.Process32NextW(snap, ctypes.byref(pe))
        finally:
            k32.CloseHandle(snap)
        return pids
    except Exception:
        return []


def game_voice_component_available():
    """进程级捕获组件（capture-system-or-process-audio，MIT/Apache-2.0）是否可用。"""
    try:
        import capture_system_or_process_audio  # noqa: F401
        return True
    except Exception:
        return False


def game_voice_available():
    """游戏语音进程是否在运行（进程级捕获组件也要在）。"""
    return game_voice_component_available() and bool(find_process_ids(GAME_VOICE_PROCESS))


def _level_percent(x):
    """把浮点采样（-1~1）换算成 0~100 的电平百分比（-60dB~0dB 线性映射）。"""
    rms = float(np.sqrt(np.mean(x * x) + 1e-12))
    db = 20.0 * np.log10(rms + 1e-9)
    return max(0.0, min(100.0, (db + 60.0) / 60.0 * 100.0))


class _NoiseGate:
    """分块噪声门限：低于阈值的块替换为等长静音（保持流节拍不断流）。

    阈值是电平百分比（与电平条同刻度，0=关闭）。超过阈值的块照常放行并
    保持 0.30s 放行窗口（hangover），避免说话停顿/句尾被瞬间切掉。
    """

    def __init__(self, threshold=0.0, hold=GATE_HOLD_SEC):
        self.threshold = max(0.0, min(100.0, float(threshold or 0)))
        self.hold = float(hold)
        self._open_until = 0.0

    def apply(self, chunk, now=None):
        t = float(self.threshold or 0)
        if t <= 0.0:
            return chunk
        if now is None:
            now = time.time()
        if _level_percent(chunk) >= t:
            self._open_until = now + self.hold
            return chunk
        if now < self._open_until:
            return chunk
        return np.zeros_like(chunk)

# 整个进程共用一个 PyAudio(PortAudio) 实例：多个线程各自 new/terminate 会把别的线程正在用的
# 音频流一起关掉（直接崩）。这里只初始化一次，活动流计数用于刷新设备时安全重建。
_shared = None
_shared_lock = threading.Lock()
_active_streams = 0


def shared_pyaudio():
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = pyaudio.PyAudio()
        return _shared


def reset_shared_pyaudio():
    """没有活动流时重建 PortAudio 实例，让设备列表重新枚举（热插拔后点「刷新」用）。"""
    global _shared
    with _shared_lock:
        if _active_streams > 0 or _shared is None:
            return False
        try:
            _shared.terminate()
        except Exception:
            pass
        _shared = pyaudio.PyAudio()
        return True


def _stream_opened():
    global _active_streams
    with _shared_lock:
        _active_streams += 1


def _stream_closed():
    global _active_streams
    with _shared_lock:
        _active_streams = max(0, _active_streams - 1)


def list_devices(include_game_voice=False):
    """列出所有 WASAPI 回环设备（电脑声音）和输入设备（麦克风/虚拟线路）。
    include_game_voice=True（游戏场景）时在最前面加一个「游戏语音 · 仅队友麦」进程级来源。"""
    p = shared_pyaudio()
    devices = []
    if True:
        api_idx = p.get_host_api_info_by_type(pyaudio.paWASAPI)["index"]
        default_loop_name = ""
        try:
            default_loop_name = p.get_default_wasapi_loopback()["name"]
        except Exception:
            pass
        for i in range(p.get_device_count()):
            d = p.get_device_info_by_index(i)
            if d.get("hostApi") != api_idx:
                continue
            name = d["name"]
            if d.get("isLoopbackDevice"):
                star = "★ " if name == default_loop_name else ""
                devices.append({
                    "key": "loopback:" + name,
                    "label": f"{star}[电脑声音] {name.replace(' [Loopback]', '')}",
                    "name": name,
                    "index": i,
                    "rate": int(d["defaultSampleRate"]),
                    "channels": int(d["maxInputChannels"]),
                })
            elif d["maxInputChannels"] > 0:
                devices.append({
                    "key": "input:" + name,
                    "label": f"[麦克风/线路] {name}",
                    "name": name,
                    "index": i,
                    "rate": int(d["defaultSampleRate"]),
                    "channels": int(d["maxInputChannels"]),
                })
    # 回环设备排前面，默认回环（带★）最前
    devices.sort(key=lambda x: (0 if x["key"].startswith("loopback:") else 1,
                                0 if x["label"].startswith("★") else 1))
    if include_game_voice:
        devices.insert(0, {
            "key": GAME_VOICE_KEY,
            "label": GAME_VOICE_LABEL,
            "name": GAME_VOICE_PROCESS,
            "index": -1,
            "rate": TARGET_RATE,
            "channels": 1,
        })
    return devices


def list_inputs():
    """列出可用的麦克风/线路输入设备（系统默认输入带 ★），给语音输入选麦克风用。"""
    p = shared_pyaudio()
    api_idx = p.get_host_api_info_by_type(pyaudio.paWASAPI)["index"]
    default_name = ""
    try:
        default_name = p.get_default_input_device_info()["name"]
    except Exception:
        pass
    out = []
    for i in range(p.get_device_count()):
        d = p.get_device_info_by_index(i)
        if d.get("hostApi") != api_idx or d.get("isLoopbackDevice"):
            continue
        if int(d.get("maxInputChannels", 0)) <= 0:
            continue
        name = d["name"]
        star = "★ " if name == default_name else ""
        out.append({
            "key": "input:" + name,
            "label": f"{star}[麦克风] {name}",
            "name": name,
            "index": i,
            "rate": int(d["defaultSampleRate"]),
            "channels": int(d["maxInputChannels"]),
        })
    out.sort(key=lambda x: 0 if x["label"].startswith("★") else 1)
    return out


class _Resampler:
    """流式线性插值重采样，够语音用且无额外依赖。"""

    def __init__(self, in_rate, out_rate=TARGET_RATE):
        self.step = float(in_rate) / float(out_rate)
        self.buf = np.zeros(0, dtype=np.float32)
        self.pos = 0.0

    def process(self, x):
        if x.size == 0:
            return np.zeros(0, dtype=np.float32)
        self.buf = np.concatenate((self.buf, x.astype(np.float32, copy=False)))
        n = self.buf.size
        if n < 2:
            return np.zeros(0, dtype=np.float32)
        max_pos = n - 2
        if self.pos > max_pos:
            return np.zeros(0, dtype=np.float32)
        k = int((max_pos - self.pos) / self.step) + 1
        idx = self.pos + self.step * np.arange(k, dtype=np.float64)
        i0 = idx.astype(np.int32)
        frac = (idx - i0).astype(np.float32)
        out = self.buf[i0] * (1.0 - frac) + self.buf[i0 + 1] * frac
        self.pos += k * self.step
        drop = int(self.pos)
        if drop > 0:
            self.buf = self.buf[drop:]
            self.pos -= drop
        return out


class AudioCapture(threading.Thread):
    def __init__(self, device_key, out_queue, on_level=None, on_error=None,
                 gate=None, fallback_kind="loopback", mute_below=0.0):
        super().__init__(daemon=True)
        self.device_key = device_key or ""
        self.q = out_queue
        self.on_level = on_level
        self.on_error = on_error
        self.gate = gate                  # 可选：返回 True 才把音频入队（语音输入只在听的时候入队 / 字幕通道播放译音时丢弃）
        self.fallback_kind = fallback_kind  # 设备找不到时退回：loopback=默认电脑声音，input=默认麦克风
        self._noise_gate = _NoiseGate(mute_below)
        self._stop = threading.Event()
        self.last_data_at = 0.0   # 最近一次读到音频数据的时间（心跳，用于发现采集中断）
        self.device_name = ""

    @property
    def mute_below(self):
        """阈值（0~100 电平百分比，0=关闭）；运行中可直接改，下一块立即生效。"""
        return self._noise_gate.threshold

    @mute_below.setter
    def mute_below(self, value):
        try:
            v = float(value or 0)
        except (TypeError, ValueError):
            v = 0.0
        self._noise_gate.threshold = max(0.0, min(100.0, v))

    def stop(self):
        self._stop.set()

    def _resolve(self, p):
        api_idx = p.get_host_api_info_by_type(pyaudio.paWASAPI)["index"]
        if self.device_key:
            kind, _, name = self.device_key.partition(":")
            for i in range(p.get_device_count()):
                d = p.get_device_info_by_index(i)
                if d.get("hostApi") != api_idx:
                    continue
                if kind == "loopback" and d.get("isLoopbackDevice") and d["name"] == name:
                    return d
                if (kind == "input" and not d.get("isLoopbackDevice")
                        and d["name"] == name and d["maxInputChannels"] > 0):
                    return d
        if self.fallback_kind == "input":
            default_name = ""
            try:
                default_name = p.get_default_input_device_info()["name"]
            except Exception:
                pass
            first = None
            for i in range(p.get_device_count()):
                d = p.get_device_info_by_index(i)
                if d.get("hostApi") != api_idx or d.get("isLoopbackDevice"):
                    continue
                if int(d.get("maxInputChannels", 0)) > 0:
                    if first is None:
                        first = d
                    if default_name and d["name"] == default_name:
                        return d
            if first is not None:
                return first
        return p.get_default_wasapi_loopback()

    def run(self):
        p = shared_pyaudio()
        stream = None
        opened = False
        try:
            dev = self._resolve(p)
            self.device_name = dev.get("name", "")
            rate = int(dev["defaultSampleRate"])
            ch = max(1, min(2, int(dev["maxInputChannels"])))
            resampler = _Resampler(rate)
            block = max(256, int(rate * 0.05))
            stream = p.open(format=pyaudio.paFloat32, channels=ch, rate=rate, input=True,
                            input_device_index=dev["index"], frames_per_buffer=block)
            opened = True
            _stream_opened()
            pending = np.zeros(0, dtype=np.float32)
            last_level = 0.0
            while not self._stop.is_set():
                raw = stream.read(block, exception_on_overflow=False)
                self.last_data_at = time.time()
                x = np.frombuffer(raw, dtype=np.float32)
                if ch > 1 and x.size >= ch:
                    x = x[: x.size - (x.size % ch)].reshape(-1, ch).mean(axis=1)
                if self.on_level is not None:
                    now = time.time()
                    if now - last_level > 0.08:
                        last_level = now
                        self.on_level(int(_level_percent(x)))
                y = resampler.process(x)
                if y.size:
                    pending = np.concatenate((pending, y))
                    while pending.size >= CHUNK_SAMPLES:
                        chunk = pending[:CHUNK_SAMPLES]
                        pending = pending[CHUNK_SAMPLES:]
                        chunk = self._noise_gate.apply(chunk)   # 低于阈值 → 等长静音（保持 100ms 节拍）
                        pcm = np.clip(chunk * 32767.0, -32768, 32767).astype("<i2").tobytes()
                        if self.gate is not None and not self.gate():
                            continue
                        try:
                            self.q.put_nowait(pcm)
                        except queue.Full:
                            try:
                                self.q.get_nowait()
                            except queue.Empty:
                                pass
                            try:
                                self.q.put_nowait(pcm)
                            except queue.Full:
                                pass
        except Exception as e:  # noqa: BLE001
            if self.on_error:
                self.on_error(str(e))
        finally:
            try:
                if stream is not None:
                    stream.stop_stream()
                    stream.close()
            except Exception:
                pass
            if opened:
                _stream_closed()


class GameVoiceCapture(threading.Thread):
    """进程级回环采集：只抓 RiotClientServices.exe（无畏契约游戏内语音）的输出。

    接口与 AudioCapture 对齐（start/stop/on_level/on_error/gate/mute_below/last_data_at），
    内部用开源组件 capture-system-or-process-audio（Windows WASAPI Application Loopback）：
    - 不改系统/游戏音频输出，不需要虚拟声卡，队友语音照常从耳机播放
    - 只收该进程的声音，枪声、脚步、音乐不会混进来
    - 统一转换为 16k 单声道 s16 100ms 分块入队，可复用噪声门限
    """

    def __init__(self, out_queue, on_level=None, on_error=None, gate=None,
                 mute_below=0.0, process_name=GAME_VOICE_PROCESS):
        super().__init__(daemon=True)
        self.q = out_queue
        self.on_level = on_level
        self.on_error = on_error
        self.gate = gate
        self.process_name = process_name or GAME_VOICE_PROCESS
        self.device_name = self.process_name
        self._noise_gate = _NoiseGate(mute_below)
        self._stop = threading.Event()
        self.last_data_at = 0.0

    @property
    def mute_below(self):
        return self._noise_gate.threshold

    @mute_below.setter
    def mute_below(self, value):
        try:
            v = float(value or 0)
        except (TypeError, ValueError):
            v = 0.0
        self._noise_gate.threshold = max(0.0, min(100.0, v))

    def stop(self):
        self._stop.set()

    def _put_pcm(self, pcm):
        try:
            self.q.put_nowait(pcm)
        except queue.Full:
            try:
                self.q.get_nowait()
            except queue.Empty:
                pass
            try:
                self.q.put_nowait(pcm)
            except queue.Full:
                pass

    def run(self):
        try:
            import capture_system_or_process_audio as cspa
        except Exception as e:  # noqa: BLE001
            if self.on_error:
                self.on_error(f"缺少进程音频捕获组件：{e}")
            return
        pids = find_process_ids(self.process_name)
        if not pids:
            if self.on_error:
                self.on_error(f"未找到游戏语音进程 {self.process_name}，请先启动游戏")
            return
        stream_cm = None
        try:
            target = cspa.process(pids[0])
            stream_cm = cspa.capture(target, silence_on_idle=True)
            stream = stream_cm.__enter__()
            resampler = None
            pending = np.zeros(0, dtype=np.float32)
            last_level = 0.0
            while not self._stop.is_set():
                out = stream.read(frames=4800, timeout_ms=100)
                self.last_data_at = time.time()
                if not out.frames:
                    continue
                for block in out.blocks:
                    arr = block.to_numpy()
                    x = np.asarray(arr, dtype=np.float32)
                    if x.ndim == 2:
                        x = x.mean(axis=1)
                    else:
                        x = x.reshape(-1)
                    if self.on_level is not None:
                        now = time.time()
                        if now - last_level > 0.08:
                            last_level = now
                            self.on_level(int(_level_percent(x)))
                    if resampler is None:
                        resampler = _Resampler(int(block.rate) or 48000)
                    y = resampler.process(x)
                    if y.size:
                        pending = np.concatenate((pending, y))
                        while pending.size >= CHUNK_SAMPLES:
                            chunk = pending[:CHUNK_SAMPLES]
                            pending = pending[CHUNK_SAMPLES:]
                            chunk = self._noise_gate.apply(chunk)
                            pcm = np.clip(chunk * 32767.0, -32768, 32767).astype("<i2").tobytes()
                            if self.gate is not None and not self.gate():
                                continue
                            self._put_pcm(pcm)
        except Exception as e:  # noqa: BLE001
            if not self._stop.is_set() and self.on_error:
                self.on_error(str(e))
        finally:
            if stream_cm is not None:
                try:
                    stream_cm.__exit__(None, None, None)
                except Exception:
                    pass
