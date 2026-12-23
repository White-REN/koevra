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

# 虚拟输出设备（渲染端点）名字里的特征：它们可以充当「队麦专用输出」——
# 游戏把「语音聊天 → 输出设备」设为它，KOEVRA 只抓这个端点的回环，同时在耳机里回放。
TEAM_VOICE_PATTERNS = (
    "steam streaming speakers",
    "cable input",              # VB-Audio Virtual Cable
    "voicemeeter input",        # VoiceMeeter
    "voicemeeter aux input",
    "voicemeeter vaio3 input",
    "voicemeeter vaio",
    "virtual audio cable",      # Virtual Audio Cable / 其它同类驱动
)


def base_device_name(name):
    """去掉回环设备名结尾的 ' [Loopback]'。"""
    return (name or "").replace(" [Loopback]", "").strip()


def is_team_voice_device_name(name):
    """是否是可用于「队麦分流」的虚拟输出设备（Steam Streaming Speakers / CABLE Input / VoiceMeeter 等）。"""
    low = base_device_name(name).lower()
    return any(p in low for p in TEAM_VOICE_PATTERNS)


def is_team_voice_key(key):
    """音频来源 key 是否指向队麦虚拟设备（只认 loopback: 开头）。"""
    if not (key or "").startswith("loopback:"):
        return False
    return is_team_voice_device_name(key.partition(":")[2])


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


def list_devices():
    """列出所有 WASAPI 回环设备（电脑声音）和输入设备（麦克风/虚拟线路）。
"""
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
                base = base_device_name(name)
                team = is_team_voice_device_name(base)
                star = "" if team else ("★ " if name == default_loop_name else "")
                if team:
                    label = f"[队麦] {base}"
                else:
                    label = f"{star}[电脑声音] {base}"
                devices.append({
                    "key": "loopback:" + name,
                    "label": label,
                    "name": name,
                    "index": i,
                    "rate": int(d["defaultSampleRate"]),
                    "channels": int(d["maxInputChannels"]),
                    "team": team,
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
    # 队麦虚拟设备排最前，其次默认回环（带★），再次其它回环，最后麦克风
    devices.sort(key=lambda x: (0 if x.get("team") else (1 if x["key"].startswith("loopback:") else 2),
                                0 if x["label"].startswith("★") else 1))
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


class TeamMonitor:
    """把虚拟声卡（队麦）里采集到的原声回放到系统默认输出（耳机），替代 Windows 的「侦听此设备」。

    只在字幕方向选了「[队麦] …」虚拟设备时启用：
    - 采集线程每读到一块原始音频就 feed()，这里做重采样 + 音量 + 入队；
    - 独立线程往默认输出设备阻塞写（约 40ms 一块），队列满时丢最旧的，避免延迟越积越大；
    - 音量 0 = 静音（仍保持流打开，拖动滑块立即生效）；回放设备与采集的虚拟设备相同会成环，直接报错不打开。
    """

    def __init__(self, source_name="", volume=80.0, on_error=None):
        self.source_name = base_device_name(source_name)
        self.on_error = on_error
        self._volume = self._clamp(volume)
        self._q = queue.Queue(maxsize=8)
        self._stop = threading.Event()
        self._thread = None
        self._out_rate = 48000
        self._ctx = None      # (in_rate, [resampler_L, resampler_R])，仅 feed 线程使用
        self._open_error = ""

    @staticmethod
    def _clamp(v):
        try:
            return max(0.0, min(100.0, float(v)))
        except (TypeError, ValueError):
            return 0.0

    @property
    def volume(self):
        return self._volume

    def set_volume(self, v):
        self._volume = self._clamp(v)

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._open_error = ""
        self._thread = threading.Thread(target=self._run, name="team-monitor", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        try:
            self._q.put_nowait(None)
        except queue.Full:
            try:
                self._q.get_nowait()
            except queue.Empty:
                pass
            try:
                self._q.put_nowait(None)
            except queue.Full:
                pass
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.5)
        self._thread = None

    @property
    def alive(self):
        return self._thread is not None and self._thread.is_alive()

    def feed(self, x, ch, rate):
        """AudioCapture 线程调用：x 是交错的 float32 采样，ch 为声道数（1/2），rate 为采集采样率。"""
        if self._stop.is_set() or self._volume <= 0.0:
            return
        if x.size == 0:
            return
        ch = max(1, int(ch))
        frames = x[: x.size - (x.size % ch)].reshape(-1, ch)
        if ch == 1:
            frames = np.repeat(frames, 2, axis=1)
        elif ch > 2:
            frames = frames[:, :2]
        if self._ctx is None or self._ctx[0] != rate:
            self._ctx = (rate, [_Resampler(rate, self._out_rate), _Resampler(rate, self._out_rate)])
        if rate != self._out_rate:
            left = self._ctx[1][0].process(frames[:, 0])
            right = self._ctx[1][1].process(frames[:, 1])
            n = min(left.size, right.size)
            if n == 0:
                return
            stereo = np.empty((n, 2), dtype=np.float32)
            stereo[:, 0] = left[:n]
            stereo[:, 1] = right[:n]
        else:
            stereo = frames.astype(np.float32, copy=False)
        gain = self._volume / 100.0
        if gain != 1.0:
            stereo = stereo * gain
        data = np.clip(stereo, -1.0, 1.0).astype("<f4", copy=False).tobytes()
        try:
            self._q.put_nowait(data)
        except queue.Full:
            try:
                self._q.get_nowait()
            except queue.Empty:
                pass
            try:
                self._q.put_nowait(data)
            except queue.Full:
                pass

    def _run(self):
        p = shared_pyaudio()
        stream = None
        opened = False
        try:
            out = p.get_default_output_device_info()
            out_name = base_device_name(out.get("name", ""))
            if out_name and self.source_name and out_name.lower() == self.source_name.lower():
                raise RuntimeError("队麦虚拟设备同时是系统默认输出（回放会循环），请把系统默认输出切回耳机")
            self._out_rate = int(out.get("defaultSampleRate", 48000) or 48000)
            self._ctx = None
            stream = p.open(format=pyaudio.paFloat32, channels=2, rate=self._out_rate, output=True,
                            output_device_index=out["index"],
                            frames_per_buffer=max(256, int(self._out_rate * 0.04)))
            opened = True
            _stream_opened()
            while not self._stop.is_set():
                try:
                    data = self._q.get(timeout=0.1)
                except queue.Empty:
                    continue
                if data is None:
                    break
                if self._volume <= 0.0:
                    continue
                stream.write(data)
        except Exception as e:  # noqa: BLE001
            self._open_error = str(e)
            if not self._stop.is_set() and self.on_error is not None:
                try:
                    self.on_error(str(e))
                except Exception:
                    pass
        finally:
            try:
                if stream is not None:
                    stream.stop_stream()
                    stream.close()
            except Exception:
                pass
            if opened:
                _stream_closed()


class AudioCapture(threading.Thread):
    def __init__(self, device_key, out_queue, on_level=None, on_error=None,
                 gate=None, fallback_kind="loopback", mute_below=0.0, monitor=None):
        super().__init__(daemon=True)
        self.device_key = device_key or ""
        self.q = out_queue
        self.on_level = on_level
        self.on_error = on_error
        self.gate = gate                  # 可选：返回 True 才把音频入队（语音输入只在听的时候入队 / 字幕通道播放译音时丢弃）
        self.fallback_kind = fallback_kind  # 设备找不到时退回：loopback=默认电脑声音，input=默认麦克风
        self.monitor = monitor            # 可选 TeamMonitor：队麦虚拟设备采集时同步回放到耳机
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
                if self.monitor is not None:
                    try:
                        self.monitor.feed(x, ch, rate)
                    except Exception:
                        pass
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
