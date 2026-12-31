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
import model_quota
import netproxy
from ptt_translator import HTTP_POOL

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

HTTP_PATH = "/v1beta/models/{model}:generateContent?key={key}"

CHAT_MODELS = [
    {"name": "gemini-3.5-flash-lite", "think": {"thinkingLevel": "MINIMAL"}},
    {"name": "gemini-3.1-flash-lite", "think": {"thinkingBudget": 0}},
    {"name": "gemini-3.1-flash-lite-preview", "think": {"thinkingBudget": 0}},
]

CHAT_PROMPT = (
    "图中是一块游戏内聊天框截图。请完成：\n"
    "1. 只提取玩家之间的聊天消息（[队伍]/[全体]/[Team]/[All]/[チーム] 等频道行），"
    "忽略输入框、光标、滚动条、装饰线和玩家头像/图标。\n"
    "2. 只保留频道前缀和消息正文，不要输出玩家昵称/ID/括号特工名；"
    "频道统一写成 [队伍] 或 [全体]。例如“[队伍] 123: 下包了”只输出“[队伍] 下包了”。\n"
    "3. 直接忽略系统消息与广播，不要输出："
    "(システム)/(系统)/(ブロードキャスト)/(广播)/(播报)/(System)/(Broadcast) 开头的行，"
    "以及“が敵を発見 / 発見 / 发现了敌人 / 发现敌人 / 投降 / 投票 / 连接 / 退出 / 回合开始”等自动报点、系统提示。\n"
    "4. 把每条玩家消息正文翻译成自然、口语化的简体中文；游戏报点用国服常用说法"
    "（A点/B点/C点/A大道/B主道/中路/天堂/爆能器/下包/拆包/转点/闪光/掩护等），"
    "数字、人数、位置必须准确，人名/特工名/枪名用国服常用译名。\n"
    "5. 只输出 JSON（不要解释、不要 markdown 代码块）："
    '{"messages":[{"src":"[频道] 原文消息","dst":"[频道] 简体中文译文"}]}。'
    "听不清或不是玩家聊天消息的内容不要输出；没有玩家消息时 messages 为空数组。"
)

_FENCE_RE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")
# 助手口吻的误回复（把聊天原文当对话回应）要丢弃
_META_RE = re.compile(r"(请发送|请提供|请给出|请告诉我).{0,16}(聊天|原文|内容)|无法识别|没有(可)?识别的")
# 对象形式里可能出现的字段别名（模型偶尔不按 src/dst 输出）
_SRC_KEYS = ("src", "original", "text", "source", "message", "msg", "content", "orig")
_DST_KEYS = ("dst", "translation", "zh", "target", "zh_cn", "cn", "trans", "result")
# 顶层对象里装列表的别名（除 messages 外）
_LIST_KEYS = ("messages", "data", "items", "results", "chats", "list", "messages_list")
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

# 频道前缀（统一成 [队伍] / [全体]）+ 发送者昵称剥离：昵称字号很小、容易被 OCR 误读，而且对字幕没有意义
_CHANNEL_RE = re.compile(
    r"^\s*[\(\[（【]\s*(队伍|隊伍|チーム|Team|TEAM|team|全体|全體|All|ALL|all|所有人)\s*[\)\]）】]\s*")
_CHANNEL_MAP = {
    "隊伍": "队伍", "チーム": "队伍", "Team": "队伍", "TEAM": "队伍", "team": "队伍",
    "全體": "全体", "All": "全体", "ALL": "全体", "all": "全体", "所有人": "全体",
}
_SENDER_COLON_RE = re.compile(r"^([^:：\n]{1,24}?)\s*[:：]\s*(.+)$")
_SENDER_OK_RE = re.compile(r"^[A-Za-z0-9_\-\.\(\)（）\[\] ]{1,20}$")


def _clean_chat_line(text):
    """把模型读到的消息统一成 `[队伍]/[全体] 正文`，去掉易误识的发送者昵称。"""
    t = " ".join(str(text or "").split())
    if not t:
        return ""
    m = _CHANNEL_RE.match(t)
    if not m:
        return t
    ch = _CHANNEL_MAP.get(m.group(1), m.group(1))
    rest = t[m.end():].strip()
    sm = _SENDER_COLON_RE.match(rest)
    if sm:
        name, body = sm.group(1).strip(), sm.group(2).strip()
        if name and body and _SENDER_OK_RE.match(name) and any(c.isalnum() for c in name):
            rest = body
    return f"[{ch}] {rest}".strip()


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
    """POST JSON，返回 (payload | None, err)。复用共享 HTTP_POOL 长连接（不每张图重建 TLS）。"""
    path = HTTP_PATH.format(model=model, key=api_key)
    return HTTP_POOL.post_json(path, body, proxy_cfg=proxy_cfg, timeout=timeout, retries=1)


def _slice_between(text, left, right):
    i = text.find(left)
    j = text.rfind(right)
    if i < 0 or j <= i:
        return ""
    return text[i:j + 1]


def _decode_json_container(raw_text):
    """从模型文本里取出 JSON 容器（dict 或 list）；失败返回 None。"""
    t = (raw_text or "").strip()
    if not t:
        return None
    t = _FENCE_RE.sub("", t).strip()
    if not t:
        return None
    # 优先尝试整段/按首个括号类型截取，其次另一个括号类型
    order = ((("[", "]"), ("{", "}")) if t.startswith("[") else (("{", "}"), ("[", "]")))
    for left, right in order:
        for cand in (t, _slice_between(t, left, right)):
            if not cand:
                continue
            try:
                val = json.loads(cand)
            except Exception:
                continue
            if isinstance(val, (dict, list)):
                return val
    return None


def _extract_items(obj):
    """把顶层 dict/list 归一成消息条目列表（保留 list 原元素）；结构不认返回 None。"""
    if isinstance(obj, list):
        return obj
    if not isinstance(obj, dict):
        return None
    if "messages" in obj:
        items = obj["messages"]
        if isinstance(items, dict):
            return [items]
        if isinstance(items, list):
            return items
        return None
    for k in _LIST_KEYS:
        if k == "messages":
            continue
        v = obj.get(k)
        if isinstance(v, list):
            return v
    # 模型直接输出单条消息对象 {"src": ..., "dst": ...}
    if any(k in obj for k in _SRC_KEYS) and any(k in obj for k in _DST_KEYS):
        return [obj]
    return None


def _pick(item, keys):
    for k in keys:
        v = item.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return str(v)
    return ""


def _parse_messages(raw_text):
    """解析模型返回的 JSON；返回 list[dict] 或 None（格式不对）。

    兼容：{"messages":[...]} / 顶层数组 [{"src","dst"}] / 元素为 [src, dst] 数组 /
    单条 {"src","dst"} / 字段别名（original/text/source、translation/zh/target 等）。
    合法空结果返回 []（= 画面里没有玩家聊天消息），与“格式不对”(None) 区分。
    """
    obj = _decode_json_container(raw_text)
    if obj is None:
        return None
    items = _extract_items(obj)
    if not isinstance(items, list):
        return None
    out = []
    seen = set()
    structural = 0
    for it in items[:30]:
        if isinstance(it, dict):
            structural += 1
            src = _pick(it, _SRC_KEYS)
            dst = _pick(it, _DST_KEYS)
        elif isinstance(it, (list, tuple)) and len(it) >= 2:
            structural += 1
            a, b = it[0], it[1]
            src = a.strip() if isinstance(a, str) else ""
            dst = b.strip() if isinstance(b, str) else ""
        else:
            continue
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
        src = _clean_chat_line(src)
        dst = _clean_chat_line(dst)
        if not src or not dst or _is_system_or_broadcast(src, dst):
            continue
        key = " ".join(src.split())
        if key in seen:
            continue
        seen.add(key)
        out.append({"src": key, "dst": " ".join(dst.split())})
    if items and not structural:
        # 有元素但一个消息结构都不认（如 [1, 2]）：当格式错误处理，触发重试
        return None
    return out


def _extract_text(payload):
    cands = payload.get("candidates") or []
    if not cands:
        raise RuntimeError("no candidates: " + json.dumps(payload, ensure_ascii=False)[:140])
    parts = ((cands[0].get("content") or {}).get("parts") or [])
    return "".join(p.get("text", "") for p in parts
                   if isinstance(p, dict) and not p.get("thought")).strip()


def recognize_chat(png_bytes, api_key, proxy_cfg="", timeout=12.0):
    """返回 (messages 或 None, err)。同一模型返回非法 JSON 时先重试 1 次再回退下一模型；
    整次调用共用 timeout 总时长（默认 12s），单个模型最多等 6.5s，避免一个模型卡住整条链。"""
    key = (api_key or "").strip()
    if not key:
        return None, "no api key"
    if not png_bytes:
        return None, "empty image"
    if not _chat_has_room():
        return None, "chat local soft quota reached (8 RPM / 250 per 24h)"
    b64 = base64.b64encode(png_bytes).decode("ascii")
    err = ""
    deadline = time.monotonic() + max(6.0, float(timeout))
    for spec in CHAT_MODELS:
        name = spec["name"]
        if deadline - time.monotonic() < 2.0:
            break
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
        for attempt in range(2):
            if not model_quota.acquire(name, timeout=0):
                err = f"{name}: local quota busy" if attempt == 0 else f"{name}: invalid json (retry skipped: quota busy)"
                break
            remain = deadline - time.monotonic()
            if remain < 1.5:
                err = f"{name}: deadline exceeded"
                break
            req_timeout = min(6.5, max(2.5, remain))
            _chat_record()
            t0 = time.time()
            payload, perr = _http_post(name, body, key, proxy_cfg, timeout=req_timeout)
            if payload is None:
                if perr.startswith("HTTP "):
                    try:
                        code = int(perr.split()[1])
                    except (IndexError, ValueError):
                        code = 0
                    detail = perr[5:].strip()[:160]
                    if code == 429:
                        model_quota.mark_rate_limited(name, 90 if "day" in detail.lower() else 60)
                    elif code >= 500:
                        model_quota.mark_rate_limited(name, 20)
                    err = f"{name}: {perr[:240]}"
                    log.warning("chat ocr %s", err)
                    break   # HTTP 错误不重试，直接换下一个模型
                netproxy.invalidate(proxy_cfg)
                err = f"{name}: {perr}"
                log.warning("chat ocr %s", err)
                break
            try:
                txt = _extract_text(payload)
            except Exception as e:  # noqa: BLE001
                err = f"{name}: {e}"
                log.warning("chat ocr %s", err[:240])
                break
            msgs = _parse_messages(txt)
            if msgs is None:
                err = f"{name}: invalid json: {txt[:80]}"
                log.warning("chat ocr %s%s", err,
                            " (retrying same model once)" if attempt == 0 else "")
                continue
            log.info("chat ocr ok: model=%s %.2fs msgs=%d", name, time.time() - t0, len(msgs))
            return msgs, ""
    return None, err or "chat ocr unavailable"


class ChatOcrThread(threading.Thread):
    """后台线程执行一次聊天框 OCR+翻译，结果通过 on_done(seq, messages, err) 回调。"""

    def __init__(self, seq, png_bytes, api_key, proxy_cfg="", on_done=None, timeout=12.0):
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
        """全屏半透明遮罩：拖动鼠标拖出矩形，松开鼠标确认，Esc/右键取消（不需要热键）。"""

        selected = Signal(object)   # [x, y, w, h]（虚拟桌面逻辑坐标）
        cancelled = Signal()

        def __init__(self):
            super().__init__(None)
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
                # 松开鼠标直接确认（矩形太小则取消）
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
            hint = "拖动鼠标框选聊天框  ·  松开鼠标确认  ·  Esc / 右键取消"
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
