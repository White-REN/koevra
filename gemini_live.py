# -*- coding: utf-8 -*-
"""Gemini Live API（gemini-4-live-translate）WebSocket 客户端线程。

协议：BidiGenerateContent
  setup: model + generationConfig.translationConfig + 输入/输出转写 + 系统提示词
  上行: realtime_input.audio（16k PCM，base64）
  下行: serverContent.inputTranscription（日语增量）/ outputTranscription（中文增量）
自动处理 goAway 与断线重连（带 sessionResumption handle 续上下文）。
"""
import asyncio
import base64
import json
import logging
import queue
import threading
import time

import websockets

import netproxy
import valorant_terms

log = logging.getLogger("valo")

WS_URL = ("wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta."
          "GenerativeService.BidiGenerateContent?key={key}")

# 延迟监测：每隔多少秒发一次 WebSocket ping（频率越高延迟数字刷新越快，1s 即可）
PING_INTERVAL = 1.0
# 长时间没有音频上行时（PTT 待机 / 字幕被阈值全部静音），每 10 秒补 100ms 静音，
# 防止服务端按「client inactivity」在约 2 分钟后踢掉会话（PTT 待机时尤其常见）
IDLE_SILENCE_INTERVAL = 10.0
SILENCE_CHUNK = b"\x00" * 3200


class GeminiLiveClient(threading.Thread):
    def __init__(self, api_key, model, source_lang, target_lang, system_prompt, audio_queue, signals,
                 voice_mode=False, proxy="", terms_enabled=True):
        super().__init__(daemon=True)
        self.proxy_cfg = proxy or ""
        self.terms_enabled = bool(terms_enabled)
        self._last_proxy = object()   # 只在代理选择变化时写日志
        self.api_key = (api_key or "").strip()
        self.model = model or "gemini-4-live-translate"
        self.source_lang = source_lang or "ja-JP"
        self.target_lang = target_lang or "zh-CN"
        self.system_prompt = system_prompt or ""
        self.q = audio_queue
        self.sig = signals
        self.voice_mode = bool(voice_mode)   # True：语音输入方向（中文 → 外语语音输出），把模型返回的音频通过 sig.audio 发出去
        self._stop_evt = threading.Event()
        self._handle = None
        self._loop = None
        self._ws = None
        self._sender_task = None
        self._receiver_task = None
        self._pinger_task = None

    # ---------- 外部控制 ----------
    def stop(self):
        self._stop_evt.set()
        loop = self._loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(self._abort)
            except Exception:
                pass

    # 注意：不要发送 realtimeInput.audioStreamEnd。实测它会立刻把译文截断（例如
    # 「市場はどう？いける？」只剩「市場はどう？」），PTT 松开后改为继续送 ~0.35s 尾音/静音。

    def _abort(self):
        # 直接取消收发任务，让 _main 立刻退出，不依赖 ws.close() 的握手
        for t in (self._sender_task, self._receiver_task, self._pinger_task):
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

    # ---------- 线程入口 ----------
    def run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        except Exception as e:  # noqa: BLE001
            self._emit_error(f"连接线程异常：{e}")
        finally:
            try:
                self._loop.close()
            except Exception:
                pass
            self._loop = None

    def _emit_error(self, msg):
        try:
            self.sig.error.emit(msg)
        except Exception:
            pass

    def _emit_status(self, s):
        log.info("client status=%s", s)
        try:
            self.sig.status.emit(s)
        except Exception:
            pass

    # ---------- 协议 ----------
    def _build_setup(self):
        setup = {
            "model": "models/" + self.model,
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "translationConfig": {
                    "targetLanguageCode": self.target_lang,
                    "echoTargetLanguage": False,
                },
            },
            # 字幕方向不指定语言，模型自动识别语种；语音输入方向说话人固定是中文
            "inputAudioTranscription": (
                ({"languageCodes": ["zh-CN"], "customVocabulary": list(valorant_terms.asr_vocab_zh())}
                 if self.terms_enabled else {"languageCodes": ["zh-CN"]})
                if self.voice_mode else {}
            ),
            "outputAudioTranscription": {},
            "contextWindowCompression": {"slidingWindow": {}, "triggerTokens": 10000},
        }
        if self.system_prompt.strip():
            setup["systemInstruction"] = {"parts": [{"text": self.system_prompt.strip()}]}
        if self._handle:
            setup["sessionResumption"] = {"handle": self._handle}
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
            proxy = None
            try:
                self._emit_status("connecting")
                # 显式指定代理/直连：开游戏加速器时默认路由会被接管，直连 Gemini 会一直超时
                proxy = await asyncio.to_thread(netproxy.resolve_proxy, self.proxy_cfg)
                if proxy != self._last_proxy:
                    log.info("live proxy: %s", netproxy.label(proxy))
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
                        raise RuntimeError("握手失败：" + json.dumps(err, ensure_ascii=False)[:200])
                    attempt = 0
                    # 字幕方向重连后丢掉积压旧音频；语音输入方向保留（重连期间按住说的话不丢）
                    if not self.voice_mode:
                        self._drain_queue()
                    self._emit_status("ready")
                    sender = asyncio.create_task(self._sender(ws))
                    receiver = asyncio.create_task(self._receiver(ws))
                    pinger = asyncio.create_task(self._pinger(ws))
                    self._sender_task, self._receiver_task, self._pinger_task = sender, receiver, pinger
                    done, pending = await asyncio.wait({sender, receiver, pinger},
                                                       return_when=asyncio.FIRST_COMPLETED)
                    self._sender_task = self._receiver_task = self._pinger_task = None
                    for t in pending:
                        t.cancel()
                    for t in done:
                        exc = t.exception()
                        if exc is not None:
                            raise exc
            except asyncio.CancelledError:
                break
            except Exception as e:  # noqa: BLE001
                netproxy.invalidate(self.proxy_cfg)   # 代理可能重启/换端口，下次重新探测
                msg = str(e)
                low = msg.lower()
                if "1008" in msg or "session not found" in low or "not found" in low:
                    self._handle = None  # 断点句柄失效，下次全新连接
                    log.info("resume handle rejected -> fresh connect")
                if "401" in msg or "403" in msg or "api key" in low or "unauthenticated" in low:
                    self._emit_error("API Key 无效或无权限，请检查后重试。")
                    self._emit_status("error")
                    break
                log.warning("client error: %s | %s", type(e).__name__, msg[:240])
                if not self._stop_evt.is_set():
                    self._emit_status("reconnecting")
                    self._emit_info(f"连接中断（{type(e).__name__}），正在重连…")
            finally:
                self._ws = None
                self._sender_task = self._receiver_task = self._pinger_task = None
            if self._stop_evt.is_set():
                break
            await asyncio.sleep(min(1.5 * (attempt + 1), 6.0))
            attempt += 1
        self._emit_status("stopped")

    def _emit_info(self, msg):
        try:
            self.sig.info.emit(msg)
        except Exception:
            pass

    async def _sender(self, ws):
        last_sent = time.monotonic()
        while not self._stop_evt.is_set():
            try:
                chunk = self.q.get_nowait()
                last_sent = time.monotonic()
            except queue.Empty:
                now = time.monotonic()
                if now - last_sent < IDLE_SILENCE_INTERVAL:
                    await asyncio.sleep(0.02)
                    continue
                chunk = SILENCE_CHUNK      # 待机静音心跳，保活会话
                last_sent = now
            payload = {
                "realtime_input": {
                    "audio": {
                        "data": base64.b64encode(chunk).decode("ascii"),
                        "mime_type": "audio/pcm;rate=16000",
                    }
                }
            }
            await ws.send(json.dumps(payload))

    async def _pinger(self, ws):
        """每隔 PING_INTERVAL 秒发一次 WebSocket ping，量出到服务器的网络往返延迟并上报（ms）。"""
        while not self._stop_evt.is_set():
            try:
                t0 = time.perf_counter()
                pong_waiter = await ws.ping()
                await asyncio.wait_for(pong_waiter, timeout=5.0)
                rtt = int(round((time.perf_counter() - t0) * 1000))
                try:
                    self.sig.latency.emit(rtt)
                except Exception:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.info("ping failed: %s", type(e).__name__)
                return
            await asyncio.sleep(PING_INTERVAL)

    async def _receiver(self, ws):
        async for raw in ws:
            if self._stop_evt.is_set():
                break
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if "goAway" in msg:
                log.info("goAway received (handle=%s)", (self._handle or "")[:8])
                self._emit_info("会话即将到期，自动续接…")
                return
            u = msg.get("sessionResumptionUpdate")
            if isinstance(u, dict) and u.get("resumable") and u.get("newHandle"):
                self._handle = u["newHandle"]
            sc = msg.get("serverContent")
            if not isinstance(sc, dict):
                continue
            fi = sc.get("inputTranscription")
            if isinstance(fi, dict) and fi.get("text"):
                self.sig.source.emit(fi["text"])
            ot = sc.get("outputTranscription")
            if isinstance(ot, dict) and ot.get("text"):
                self.sig.target.emit(ot["text"])
            turn = sc.get("modelTurn")
            if isinstance(turn, dict):
                for part in turn.get("parts") or []:
                    if not isinstance(part, dict):
                        continue
                    idt = part.get("inlineData") or part.get("inline_data")
                    if isinstance(idt, dict) and idt.get("data"):
                        mime = str(idt.get("mimeType") or idt.get("mime_type") or "")
                        if "audio" in mime or not mime:
                            try:
                                self.sig.audio.emit(base64.b64decode(idt["data"]))
                            except Exception:
                                pass
            if sc.get("turnComplete"):
                try:
                    self.sig.turn_complete.emit()
                except Exception:
                    pass
