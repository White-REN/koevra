# -*- coding: utf-8 -*-
"""本地共享配额闸门：按模型限制每分钟 / 每 24 小时请求数。

免费层 gemini-3.1-flash-lite / gemini-3.5-flash-lite 官方约 15 RPM、500 RPD；
这里保守设成 13 RPM、480 次/24h（滑动窗口比自然日更严格，跨太平洋午夜也不会超）。
整句重译（sub_finalizer）与聊天框识别（chat_ocr）共用同一份计数，避免两边同时抢额度。
"""
import collections
import threading
import time

RPM = 13
RPD = 480
WINDOW_MIN = 60.0
WINDOW_DAY = 24 * 3600.0

_lock = threading.Lock()
_events = collections.defaultdict(collections.deque)   # model -> deque[timestamp]
_cooldown = {}                                         # model -> 解禁时间戳


def acquire(model, rpm=RPM, rpd=RPD, timeout=0.0):
    """尝试占用一次请求额度并登记时间戳；返回 True 表示可以发请求。"""
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        now = time.time()
        with _lock:
            if _cooldown.get(model, 0.0) <= now:
                dq = _events[model]
                while dq and now - dq[0] >= WINDOW_DAY:
                    dq.popleft()
                recent = sum(1 for t in dq if now - t < WINDOW_MIN)
                if len(dq) < rpd and recent < rpm:
                    dq.append(now)
                    return True
        if timeout <= 0 or time.monotonic() >= deadline:
            return False
        time.sleep(0.12)


def mark_rate_limited(model, seconds=60.0):
    """收到 429 后把该模型冷却一段时间，避免继续撞限流。"""
    until = time.time() + max(1.0, float(seconds))
    with _lock:
        if until > _cooldown.get(model, 0.0):
            _cooldown[model] = until


def cooldown_left(model):
    return max(0.0, _cooldown.get(model, 0.0) - time.time())


def usage(model):
    """返回 (最近60秒请求数, 最近24小时请求数)，用于日志/测试。"""
    now = time.time()
    with _lock:
        dq = _events.get(model) or ()
        return (sum(1 for t in dq if now - t < WINDOW_MIN),
                sum(1 for t in dq if now - t < WINDOW_DAY))


def reset():
    """测试用：清空全部计数与冷却。"""
    with _lock:
        _events.clear()
        _cooldown.clear()
