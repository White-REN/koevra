# -*- coding: utf-8 -*-
"""游戏聊天框识别：屏幕区域框选 + 变化检测抓图 + Gemini 视觉 OCR/翻译。

流程：
1. 按住自选热键，在主屏拖出聊天框矩形，松开热键保存区域坐标（config: chat_region）。
2. 字幕翻译运行且开关打开时，每 ~400ms 抓一次该小区域做灰度缩略签名对比；
   只有内容稳定变化（防抖 ~450ms、忽略光标闪烁级别的小差异）才发请求。
3. 调用 gemini-3.5-flash-lite（失败回退 gemini-3.1-flash-lite，thinking 关闭）
   一次完成「读出聊天原文 + 翻成简体中文」，返回 [{"src","dst"}]。
4. 与本地已见消息去重，只把新增消息交给主窗口显示。

配额：与整句重译共用 model_quota 闸门（每个模型 13 RPM / 480 次每 24h），
聊天识别走非阻塞占用，额度紧时直接跳过本次变化，不抢整句重译的请求。
"""
import base64
import collections
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request

import model_quota
import netproxy

log = logging.getLogger("valo")

# 聊天识别自己的软上限：给整句重译（字幕）留出额度，最多 8 次/分钟、250 次/24h
CHAT_RPM = 8
CHAT_RPD = 250
_chat_lock = threading.Lock()
_chat_sent = collections.deque()      # 最近 24h 的聊天识别请求时间戳


def _chat_has_room():
    now = time.time()
    with _chat_lock:
        while _chat_sent and now - _chat_sent[0] >= 24 * 3600.0:
            _chat_sent.popleft()
        recent = sum(1 for t in _chat_sent if now - t < 60.0)
        return len(_chat_sent) < CHAT_RPD and recent < CHAT_RPM


def _chat_record():
    with _chat_lock:
        _chat_sent.append(time.time())


def chat_usage():
    now = time.time()
    with _chat_lock:
        while _chat_sent and now - _chat_sent[0] >= 24 * 3600.0:
            _chat_sent.popleft()
        return (sum(1 for t in _chat_sent if now - t < 60.0), len(_chat_sent))

HTTP_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"

CHAT_MODELS = [
    {"name": "gemini-3.5-flash-lite", "think": {"thinkingLevel": "MINIMAL"}},
    {"name": "gemini-3.1-flash-lite", "think": {"thinkingBudget": 0}},
]

CHAT_PROMPT = (
    "图中是一块游戏内聊天框截图。请完成：\n"
    "1. 只提取玩家之间的聊天消息（[队伍]/[全体]/[Team]/[All]/[チーム]/[全体] 或带玩家名的聊天行），"
    "忽略输入框、光标、滚动条和装饰线；保留频道前缀和玩家名。\n"
    "2. 直接忽略系统消息与广播，不要输出："
    "(システム)/(系统)/(ブロードキャスト)/(广播)/(播报)/(System)/(Broadcast) 开头的行，"
    "以及“が敵を発見 / 発見 / 发现了敌人 / 发现敌人 / 投降 / 投票 / 连接 / 退出 / 回合开始”等自动报点、系统提示。\n"
    "3. 把每条玩家消息翻译成自然、口语化的简体中文；游戏报点用国服常用说法"
    "（A点/B点/C点/A大道/B主道/中路/天堂/爆能器/下包/拆包/转点/闪光/掩护等），"
    "数字、人数、位置必须准确，人名/特工名/枪名用国服常用译名。\n"
    "4. 只输出 JSON（不要解释、不要 markdown 代码块）："
    '{"messages":[{"src":"原文（含前缀）","dst":"简体中文译文（含前缀）"}]}。'
    "听不清或不是玩家聊天消息的内容不要输出；没有玩家消息时 messages 为空数组。"
)

_FENCE_RE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")
# 助手口吻的误回复（把聊天原文当对话回应）要丢弃
_META_RE = re.compile(r"(请发送|请提供|请给出|请告诉我).{0,16}(聊天|原文|内容)|无法识别|没有(可)?识别的")
# 系统消息 / 自动广播：前缀或典型内容命中就过滤
_SYS_PREFIX_RE = re.compile(
    r"^\s*[\(\[（【]?\s*(?:システム|系统|系統|ブロードキャスト|广播|播報|播报|System|Broadcast|SYSTEM|BROADCAST)\s*[\)\]）】]?\s*[:：]?")
_SYS_TEXT_RE = re.compile(
    r"あなたのチームが降参|投票開始|投票の申請|降参できるのは|"
    r"が(?:複数の|一名|二人|三人)?\s*敵を.*発見|"
    r"が敵を.*発見|"
    r"[\(（][^()（）]{1,16}[\)）]\s*が\s*[^。]{0,30}発見|"
    r"重新连接|投票开始|发起投降|投降投票|"
    r"已?发现了?\s*(?:一名|多名|多个|\d+\s*名)?敌人")
_SYS_DST_RE = re.compile(r"^\s*[\(\[（【]?\s*(?:系统|系統|广播|播报|轉播|转播)\s*[\)\]）】]?\s*[:：]?")


def _is_system_or_broadcast(src, dst):
    """系统消息、自动报点广播一律过滤（即使模型把前缀错翻成 [队伍]）。"""
    for t in (src or "", dst or ""):
        if not t:
            continue
        if _SYS_PREFIX_RE.search(t) or _SYS_DST_RE.search(t):
            return True
        if _SYS_TEXT_RE.search(t):
            return True
    return False


def _http_post(model, body, api_key, proxy_cfg, timeout=10.0):
    url = HTTP_URL.format(model=model, key=api_key)
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    proxy = netproxy.resolve_proxy(proxy_cfg)
    if proxy:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _parse_messages(raw_text):
    """解析模型返回的 JSON；返回 list[dict] 或 None（格式不对）。"""
    t = (raw_text or "").strip()
    if not t:
        return None
    t = _FENCE_RE.sub("", t).strip()
    start = t.find("{")
    end = t.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(t[start:end + 1])
    except Exception:
        return None
    items = obj.get("messages") if isinstance(obj, dict) else None
    if not isinstance(items, list):
        return None
    out = []
    seen = set()
    for it in items[:30]:
        if not isinstance(it, dict):
            continue
        src = str(it.get("src") or it.get("original") or it.get("text") or "").strip()
        dst = str(it.get("dst") or it.get("translation") or it.get("zh") or "").strip()
        if not src or not dst:
            continue
        if _META_RE.search(dst):
            continue
        if _is_system_or_broadcast(src, dst):
            continue
        # 去掉候选输出偶发的包裹引号
        for a, b in (('"', '"'), ("“", "”"), ("「", "」"), ("『", "』")):
            if len(dst) >= 2 and dst.startswith(a) and dst.endswith(b):
                dst = dst[1:-1].strip()
                break
        key = " ".join(src.split())
        if key in seen:
            continue
        seen.add(key)
        out.append({"src": key, "dst": " ".join(dst.split())})
    return out


def recognize_chat(png_bytes, api_key, proxy_cfg="", timeout=10.0):
    """返回 (messages 或 None, err)。只做一次视觉调用（按模型链回退）。"""
    key = (api_key or "").strip()
    if not key:
        return None, "no api key"
    if not png_bytes:
        return None, "empty image"
    if not _chat_has_room():
        return None, "chat local soft quota reached (8 RPM / 250 per 24h)"
    b64 = base64.b64encode(png_bytes).decode("ascii")
    err = ""
    for spec in CHAT_MODELS:
        name = spec["name"]
        if not model_quota.acquire(name, timeout=0):
            err = f"{name}: local quota busy"
            continue
        _chat_record()
        gc = {"temperature": 0, "maxOutputTokens": 1536, "responseMimeType": "application/json"}
        if spec.get("think"):
            gc["thinkingConfig"] = dict(spec["think"])
        body = {
            "contents": [{"role": "user", "parts": [
                {"inline_data": {"mime_type": "image/png", "data": b64}},
                {"text": CHAT_PROMPT},
            ]}],
            "generationConfig": gc,
        }
        try:
            payload = _http_post(name, body, key, proxy_cfg, timeout=timeout)
            cands = payload.get("candidates") or []
            if not cands:
                raise RuntimeError("no candidates: " + json.dumps(payload, ensure_ascii=False)[:140])
            parts = ((cands[0].get("content") or {}).get("parts") or [])
            txt = "".join(p.get("text", "") for p in parts
                          if isinstance(p, dict) and not p.get("thought")).strip()
            msgs = _parse_messages(txt)
            if msgs is None:
                err = f"{name}: invalid json: {txt[:80]}"
                log.warning("chat ocr %s", err)
                continue
            return msgs, ""
        except urllib.error.HTTPError as e:
            code = e.code
            try:
                detail = e.read().decode("utf-8", "replace")[:160].replace("\n", " ")
            except Exception:
                detail = ""
            if code == 429:
                model_quota.mark_rate_limited(name, 90 if "day" in detail.lower() else 60)
            elif code >= 500:
                model_quota.mark_rate_limited(name, 20)
            err = f"{name}: HTTP {code} {detail}"
            log.warning("chat ocr %s", err)
        except Exception as e:  # noqa: BLE001
            netproxy.invalidate(proxy_cfg)
            err = f"{name}: {type(e).__name__}: {e}"
            log.warning("chat ocr %s", err)
    return None, err or "chat ocr unavailable"


class ChatOcrThread(threading.Thread):
    """后台线程执行一次聊天框 OCR+翻译，结果通过 on_done(seq, messages, err) 回调。"""

    def __init__(self, seq, png_bytes, api_key, proxy_cfg="", on_done=None, timeout=10.0):
        super().__init__(daemon=True, name="koevra-chat-ocr")
        self.seq = seq
        self.png = png_bytes
        self.api_key = api_key
        self.proxy_cfg = proxy_cfg or ""
        self.on_done = on_done
        self.timeout = timeout

    def run(self):
        try:
            msgs, err = recognize_chat(self.png, self.api_key, self.proxy_cfg, self.timeout)
        except Exception as e:  # noqa: BLE001
            msgs, err = None, f"{type(e).__name__}: {e}"
        if self.on_done is not None:
            try:
                self.on_done(self.seq, msgs, err)
            except Exception:
                pass


# ---------------- 屏幕区域框选 ----------------
try:
    from PySide6.QtCore import QRect, Qt, QTimer, Signal
    from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen
    from PySide6.QtWidgets import QWidget
    _HAS_QT = True
except Exception:  # noqa: BLE001
    _HAS_QT = False


if _HAS_QT:
    class RegionSelector(QWidget):
        """全屏半透明遮罩：按住热键期间拖出矩形，松开热键确认，Esc/右键取消。"""

        selected = Signal(object)   # [x, y, w, h]（虚拟桌面逻辑坐标）
        cancelled = Signal()

        def __init__(self, vk, key_name, require_key=True):
            super().__init__(None)
            self.vk = int(vk)
            self.key_name = key_name
            self._require_key = bool(require_key)
            self._drag_start = None
            self._dragging = False
            self._rect = None
            self._done = False
            self.setWindowFlags(Qt.WindowType.FramelessWindowHint
                                | Qt.WindowType.WindowStaysOnTopHint
                                | Qt.WindowType.Tool
                                | Qt.WindowType.WindowDoesNotAcceptFocus)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.setCursor(Qt.CursorShape.CrossCursor)
            self.setMouseTracking(True)
            scr = QGuiApplication.primaryScreen().availableGeometry()
            self._screen_geo = scr
            self.setGeometry(scr)
            self._timer = QTimer(self)
            self._timer.setInterval(40)
            self._timer.timeout.connect(self._poll_key)

        def start(self):
            self.show()
            self.raise_()
            try:
                self.grabMouse()
            except Exception:
                pass
            self._timer.start()
            self.update()

        def _global_rect(self):
            if self._rect is None:
                return None
            r = self._rect.normalized()
            return [int(self._screen_geo.x() + r.x()), int(self._screen_geo.y() + r.y()),
                    int(r.width()), int(r.height())]

        def _finish_ok(self):
            if self._done:
                return
            r = self._global_rect()
            if r is None or r[2] < 40 or r[3] < 24:
                self._finish_cancel()
                return
            self._done = True
            self._timer.stop()
            try:
                self.releaseMouse()
            except Exception:
                pass
            self.hide()
            self.selected.emit(r)

        def _finish_cancel(self):
            if self._done:
                return
            self._done = True
            self._timer.stop()
            try:
                self.releaseMouse()
            except Exception:
                pass
            self.hide()
            self.cancelled.emit()

        def _poll_key(self):
            import hotkey
            if hotkey.is_down(0x1B):          # Esc 取消
                self._finish_cancel()
                return
            if self._require_key and not hotkey.is_down(self.vk):   # 松开热键：确认（矩形太小则取消）
                self._finish_ok()

        def mousePressEvent(self, e):  # noqa: N802
            if e.button() == Qt.MouseButton.RightButton:
                self._finish_cancel()
                return
            if e.button() == Qt.MouseButton.LeftButton:
                self._drag_start = e.position().toPoint()
                self._dragging = True
                self._rect = QRect(self._drag_start, self._drag_start)
                self.update()

        def mouseMoveEvent(self, e):  # noqa: N802
            if self._dragging and self._drag_start is not None:
                self._rect = QRect(self._drag_start, e.position().toPoint()).normalized()
                self.update()

        def mouseReleaseEvent(self, e):  # noqa: N802
            if e.button() == Qt.MouseButton.LeftButton and self._dragging:
                self._dragging = False
                if self._drag_start is not None:
                    self._rect = QRect(self._drag_start, e.position().toPoint()).normalized()
                self.update()
                if not self._require_key:
                    # 设置页按钮启动的“点一下框选”模式：松开鼠标直接确认
                    self._finish_ok()
                    return
                # 鼠标已松开：如果热键也已经松开就立刻确认（否则继续等热键松开）
                import hotkey
                if not hotkey.is_down(self.vk):
                    self._finish_ok()

        def keyPressEvent(self, e):  # noqa: N802
            if e.key() == Qt.Key.Key_Escape:
                self._finish_cancel()

        def paintEvent(self, _e):  # noqa: N802
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            full = self.rect()
            p.fillRect(full, QColor(6, 8, 12, 130))
            if self._rect is not None and not self._rect.isEmpty():
                r = self._rect.normalized()
                p.fillRect(r, QColor(76, 141, 255, 45))
                pen = QPen(QColor(76, 141, 255, 245), 2)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(r)
                g = self._global_rect()
                if g:
                    p.setFont(QFont("Microsoft YaHei UI", 10))
                    p.setPen(QColor(255, 255, 255, 235))
                    p.drawText(r.x() + 4, max(22, r.y() - 8), f"{g[2]} × {g[3]}")
            # 顶部提示条
            p.setFont(QFont("Microsoft YaHei UI", 13, QFont.Weight.DemiBold))
            hint = ("按住 %s 并拖动鼠标框选聊天框  ·  松开 %s 确认  ·  Esc / 右键取消"
                    % (self.key_name, self.key_name)) if self._require_key else \
                   "拖动鼠标框选聊天框  ·  松开鼠标确认  ·  Esc / 右键取消"
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(hint)
            bw = min(self.width() - 40, tw + 44)
            bh = fm.height() + 22
            bx = (self.width() - bw) // 2
            by = 34
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(10, 12, 18, 225))
            p.drawRoundedRect(bx, by, bw, bh, 12, 12)
            p.setPen(QColor(255, 255, 255, 240))
            p.drawText(QRect(bx, by, bw, bh), int(Qt.AlignmentFlag.AlignCenter), hint)
            p.end()
