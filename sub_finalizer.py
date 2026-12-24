# -*- coding: utf-8 -*-
"""外翻中字幕的「整句重译」层。

三路分工（仅字幕方向，语音输入方向不变）：
1. gemini-4-live-translate：继续做实时预览（首字快，边听边出）；
2. gemini-3.5-transcribe-live：同一路音频再推一份，靠专用 VAD 出可靠的 FINAL 原文句；
3. 文本模型（默认 gemini-3.1-flash-lite，失败按顺序降级轮换）：拿完整原文句整句重译，
   结果回来后替换那一句的实时译文。

限额保护：整句层全局限流（默认 60 秒内最多 12 次请求）；单个模型 429/503/超时/出错
就冷却 60 秒并切到链上的下一个模型；全部不可用时回调失败，界面保留实时译文。
"""
import asyncio
import base64
import collections
import json
import logging
import queue
import threading
import time
import urllib.error
import urllib.request

import websockets

import netproxy
import valorant_terms

log = logging.getLogger("valo")

WS_URL = ("wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta."
          "GenerativeService.BidiGenerateContent?key={key}")
HTTP_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"

TRANSCRIBE_MODEL = "gemini-3.5-transcribe-live"

# 转写模型的自定义词表：偏置无畏契约常用报点，减少「ミッド→ミット」这类误听
BASE_ASR_VOCAB = [
    "Aサイト", "Bサイト", "Cサイト", "Aメイン", "Bメイン", "ミッド", "ヘブン",
    "スパイク", "ローテート", "フラッシュ", "援護", "設置", "解除", "敵一人",
    "A site", "B site", "C site", "A main", "B main", "mid", "heaven",
    "spike", "rotate", "flash", "cover me", "planting", "defusing",
]


def _dedup(words):
    out, seen = [], set()
    for w in words:
        k = w.lower()
        if w and k not in seen:
            seen.add(k)
            out.append(w)
    return out


ASR_CUSTOM_VOCAB = _dedup(BASE_ASR_VOCAB + valorant_terms.asr_vocab())

# 整句重译模型链：按顺序使用，失败的模型冷却 60 秒后才会再试。
# think：各模型接受的思考关闭 / 最小参数（3.5-flash-lite 不接受 thinkingBudget:0）
FINALIZER_MODELS = [
    {"name": "gemini-3.1-flash-lite", "think": {"thinkingBudget": 0}},
    {"name": "gemini-3.5-flash-lite", "think": {"thinkingLevel": "MINIMAL"}},
    {"name": "gemini-3.1-flash-lite-preview", "think": {"thinkingBudget": 0}},
    {"name": "gemini-3-flash-preview", "think": {"thinkingBudget": 0}},
]
FINALIZER_SUFFIX = (
    "\n你收到的是说话人刚说完的一句完整原文（来自语音转写，可能有轻微口语重复或同音字）。"
    "请把它整句翻译成简体中文，只输出译文，不要解释。否定、转折、纠正和数量对比必须准确完整。"
)


class AudioFanout:
    """把采集到的 PCM 块同时投递给多个有界队列（live-translate 与 transcribe-live）。"""

    def __init__(self, queues):
        self.queues = list(queues)

    def put_nowait(self, item):
        for q in self.queues:
            try:
                q.put_nowait(item)
            except queue.Full:
                try:
                    q.get_nowait()          # 丢最旧一块，保持实时
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(item)
                except queue.Full:
                    pass

    def get_nowait(self):
        raise queue.Empty()


class TranscribeLiveClient(threading.Thread):
    """gemini-3.5-transcribe-live：只负责把连续音频流切成可靠 FINAL 原文句。"""

    def __init__(self, api_key, audio_queue, on_final=None, on_status=None, model=TRANSCRIBE_MODEL,
                 proxy="", terms_enabled=True):
        super().__init__(daemon=True, name="koevra-transcribe")
        self.api_key = (api_key or "").strip()
        self.proxy_cfg = proxy or ""
        self.terms_enabled = bool(terms_enabled)
        self._last_proxy = object()
        self.q = audio_queue
        self.on_final = on_final      # on_final(text)
        self.on_status = on_status    # on_status("connecting"|"ready"|"reconnecting"|"stopped")
        self.model = model or TRANSCRIBE_MODEL
        self._stop_evt = threading.Event()
        self._loop = None
        self._ws = None
        self._sender_task = None
        self._receiver_task = None

    def stop(self):
        self._stop_evt.set()
        loop = self._loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(self._abort)
            except Exception:
                pass

    def _abort(self):
        for t in (self._sender_task, self._receiver_task):
            if t is not None:
                try:
                    t.cancel()
                except Exception:
                    pass
        ws = self._ws
        if ws is not None:
            asyncio.ensure_future(self._close_ws(ws))

    @staticmethod
    async def _close_ws(ws):
        try:
            await ws.close()
        except Exception:
            pass

    def _emit_status(self, s):
        log.info("transcribe status=%s", s)
        if self.on_status is not None:
            try:
                self.on_status(s)
            except Exception:
                pass

    def _emit_final(self, text):
        log.info("transcribe final: %s", (text or "")[:80])
        if self.on_final is not None:
            try:
                self.on_final(text)
            except Exception:
                pass

    def run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        except Exception as e:  # noqa: BLE001
            log.warning("transcribe thread error: %s", e)
        finally:
            try:
                self._loop.close()
            except Exception:
                pass
            self._loop = None

    def _build_setup(self):
        setup = {
            "model": "models/" + self.model,
            "generationConfig": {"responseModalities": ["TEXT"]},
            "inputAudioTranscription": {
                "customVocabulary": list(ASR_CUSTOM_VOCAB if self.terms_enabled else BASE_ASR_VOCAB)},
            "realtimeInputConfig": {"automaticActivityDetection": {
                "silenceDurationMs": 500,
                "prefixPaddingMs": 100,
                "startOfSpeechSensitivity": "START_SENSITIVITY_HIGH",
                "endOfSpeechSensitivity": "END_SENSITIVITY_HIGH",
            }},
        }
        return {"setup": setup}

    def _drain_queue(self):
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                return

    async def _main(self):
        attempt = 0
        while not self._stop_evt.is_set():
            try:
                self._emit_status("connecting")
                proxy = await asyncio.to_thread(netproxy.resolve_proxy, self.proxy_cfg)
                if proxy != self._last_proxy:
                    log.info("transcribe proxy: %s", netproxy.label(proxy))
                    self._last_proxy = proxy
                async with websockets.connect(
                    WS_URL.format(key=self.api_key), max_size=None,
                    open_timeout=15, ping_interval=20, ping_timeout=20,
                    proxy=proxy,
                ) as ws:
                    self._ws = ws
                    await ws.send(json.dumps(self._build_setup(), ensure_ascii=False))
                    ack = json.loads(await asyncio.wait_for(ws.recv(), 15))
                    if "setupComplete" not in ack:
                        err = ack.get("error", ack)
                        raise RuntimeError("transcribe setup failed: " + json.dumps(err, ensure_ascii=False)[:200])
                    attempt = 0
                    self._drain_queue()
                    self._emit_status("ready")
                    sender = asyncio.create_task(self._sender(ws))
                    receiver = asyncio.create_task(self._receiver(ws))
                    self._sender_task, self._receiver_task = sender, receiver
                    done, pending = await asyncio.wait({sender, receiver}, return_when=asyncio.FIRST_COMPLETED)
                    self._sender_task = self._receiver_task = None
                    for t in pending:
                        t.cancel()
                    for t in done:
                        exc = t.exception()
                        if exc is not None:
                            raise exc
            except asyncio.CancelledError:
                break
            except Exception as e:  # noqa: BLE001
                netproxy.invalidate(self.proxy_cfg)
                msg = str(e)
                low = msg.lower()
                if "401" in msg or "403" in msg or "api key" in low or "unauthenticated" in low:
                    log.warning("transcribe auth error: %s", msg[:160])
                    self._emit_status("error")
                    break
                log.warning("transcribe error: %s | %s", type(e).__name__, msg[:200])
                if not self._stop_evt.is_set():
                    self._emit_status("reconnecting")
            finally:
                self._ws = None
                self._sender_task = self._receiver_task = None
            if self._stop_evt.is_set():
                break
            await asyncio.sleep(min(1.2 * (attempt + 1), 5.0))
            attempt += 1
        self._emit_status("stopped")

    async def _sender(self, ws):
        while not self._stop_evt.is_set():
            try:
                chunk = self.q.get_nowait()
            except queue.Empty:
                await asyncio.sleep(0.02)
                continue
            payload = {"realtimeInput": {"audio": {
                "data": base64.b64encode(chunk).decode("ascii"),
                "mime_type": "audio/pcm;rate=16000",
            }}}
            await ws.send(json.dumps(payload))

    async def _receiver(self, ws):
        async for raw in ws:
            if self._stop_evt.is_set():
                break
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if "goAway" in msg:
                log.info("transcribe goAway")
                return
            sc = msg.get("serverContent")
            if not isinstance(sc, dict):
                continue
            fi = sc.get("inputTranscription")
            if isinstance(fi, dict) and fi.get("text"):
                self._emit_final(fi["text"])


class SentenceFinalizer(threading.Thread):
    """整句重译工作线程：限流 + 模型链降级/冷却 + 失败回调。"""

    RATE_MAX = 12
    RATE_WINDOW = 60.0
    COOLDOWN = 60.0            # 限额/服务错误冷却
    NET_COOLDOWN = 20.0        # 网络超时等临时错误冷却（更短，好尽快回主模型）
    JOB_DEADLINE = 12.0

    def __init__(self, api_key, system_prompt, on_result, models=None,
                 rate_max=RATE_MAX, rate_window=RATE_WINDOW, cooldown=COOLDOWN, timeout=6.0,
                 proxy=""):
        super().__init__(daemon=True, name="koevra-finalizer")
        self.api_key = (api_key or "").strip()
        self.proxy_cfg = proxy or ""
        self.system_prompt = system_prompt or ""
        self.on_result = on_result      # on_result(seq, final_text_or_None, src_text, ok)
        self.models = list(models or FINALIZER_MODELS)
        self.rate_max = max(1, int(rate_max))
        self.rate_window = float(rate_window)
        self.cooldown = float(cooldown)
        self.timeout = float(timeout)
        self._q = queue.Queue(maxsize=24)
        self._stop_evt = threading.Event()
        self._recent = collections.deque()
        self._cooldown_until = {}
        self._active = 0

    def stop(self):
        self._stop_evt.set()
        try:
            self._q.put_nowait(None)
        except queue.Full:
            pass

    def submit(self, seq, text):
        text = (text or "").strip()
        if not text or self._stop_evt.is_set():
            return
        try:
            self._q.put_nowait((int(seq), text))
        except queue.Full:
            self._report(seq, None, text, False)

    def _report(self, seq, text, src, ok):
        if self.on_result is None:
            return
        try:
            self.on_result(seq, text, src, ok)
        except Exception:
            pass

    def _rate_wait(self):
        now = time.time()
        while self._recent and now - self._recent[0] >= self.rate_window:
            self._recent.popleft()
        if len(self._recent) < self.rate_max:
            return 0.0
        return max(0.0, self._recent[0] + self.rate_window - now)

    def _pick_model(self):
        """按优先级选第一个没在冷却的模型（主模型冷却结束会重新优先）。"""
        now = time.time()
        for i, spec in enumerate(self.models):
            if self._cooldown_until.get(spec["name"], 0.0) <= now:
                return i, spec
        return -1, None

    def _build_body(self, spec, text):
        gc = {"temperature": 0.2, "maxOutputTokens": 512}
        think = spec.get("think")
        if think:
            gc["thinkingConfig"] = dict(think)
        return {
            "systemInstruction": {"parts": [{"text": self.system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": gc,
        }

    def _call_model(self, spec, text):
        """返回 (译文或 None, 错误描述)。"""
        url = HTTP_URL.format(model=spec["name"], key=self.api_key)
        data = json.dumps(self._build_body(spec, text), ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        # 显式走选中的代理（或直连），不受加速器改写默认路由 / 系统代理开关影响
        proxy = netproxy.resolve_proxy(self.proxy_cfg)
        try:
            if proxy:
                opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
            else:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read()
            payload = json.loads(raw.decode("utf-8"))
            cands = payload.get("candidates") or []
            if not cands:
                return None, "no candidates: " + json.dumps(payload, ensure_ascii=False)[:160]
            parts = ((cands[0].get("content") or {}).get("parts") or [])
            out = "".join(p.get("text", "") for p in parts
                          if isinstance(p, dict) and not p.get("thought")).strip()
            if not out:
                return None, "empty translation (finish=" + str(cands[0].get("finishReason")) + ")"
            return out, ""
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:200].replace("\n", " ")
            except Exception:
                pass
            return None, f"HTTP {e.code} {body}"
        except Exception as e:  # noqa: BLE001
            netproxy.invalidate(self.proxy_cfg)
            return None, f"{type(e).__name__}: {e}"

    def _translate(self, text):
        deadline = time.time() + self.JOB_DEADLINE
        while time.time() < deadline and not self._stop_evt.is_set():
            idx, spec = self._pick_model()
            if spec is None:
                return None
            out, err = self._call_model(spec, text)
            if out:
                log.info("finalizer ok: model=%s in=%d out=%d",
                         spec["name"], len(text), len(out))
                return out
            # 429/5xx/4xx 通常是限额或配置问题，冷却久一点；超时/连接错误短冷却
            if err.startswith("HTTP "):
                cd = self.cooldown
            else:
                cd = min(self.NET_COOLDOWN, self.cooldown)
            self._cooldown_until[spec["name"]] = time.time() + cd
            log.warning("finalizer %s failed (%s), cooldown %.0fs",
                        spec["name"], err[:160], cd)
        return None

    def run(self):
        while not self._stop_evt.is_set():
            try:
                item = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                break
            seq, text = item
            wait = self._rate_wait()
            if wait > 2.5:
                log.info("finalizer rate limited, fallback seq=%s (wait %.1fs)", seq, wait)
                self._report(seq, None, text, False)
                continue
            if wait > 0 and self._stop_evt.wait(wait):
                break
            if self._stop_evt.is_set():
                break
            self._recent.append(time.time())
            out = self._translate(text)
            if self._stop_evt.is_set():
                break
            if out:
                self._report(seq, out, text, True)
            else:
                self._report(seq, None, text, False)
