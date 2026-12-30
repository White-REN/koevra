# -*- coding: utf-8 -*-
"""中翻外「按住说话」：本地录音 → 整段转写 → 整句翻译。

按住期间只在本地录 16k PCM，松开（含尾音）后：
1. `gemini-transcribe-1`（失败回退 `gemini-3.5-transcribe`）把整段中文语音转写成完整原文；
2. 文本模型把整句翻译成目标语言（带术语特化提示词）。

速度优化（2026-12-24）：
- 所有 HTTP 请求走模块级 `HTTP_POOL`：经代理保持长连接、同一条连接先转写再翻译，
  省掉每句两次 TLS 握手；语音方向启动时预热一条连接。
- 翻译用「对冲请求」：主模型（3.1-flash-lite）发出 0.65s 后尚未返回，就并行再发
  3.5-flash-lite，谁先返回有效的整句译文就用谁，把网络抖动造成的 4~9 秒长尾压到 2~3 秒。
- 单次请求超时收紧到 2.8s，整句翻译总等待上限 4.2s；失败/取消不影响旧逻辑。
"""
import asyncio
import base64
import http.client
import io
import json
import logging
import queue
import select
import threading
import time
import wave

import websockets

import netproxy
import valorant_terms

log = logging.getLogger("valo")

API_HOST = "generativelanguage.googleapis.com"
API_PATH = "/v1beta/models/{model}:generateContent?key={key}"
WS_URL = ("wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta."
          "GenerativeService.BidiGenerateContent?key={key}")
STREAM_MODEL = "gemini-transcribe-live-1"
TRANSCRIBE_MODELS = ["gemini-transcribe-1", "gemini-3.5-transcribe"]
TEXT_MODELS = [
    {"name": "gemini-3.1-flash-lite", "think": {"thinkingBudget": 0}},
    {"name": "gemini-3.5-flash-lite", "think": {"thinkingLevel": "MINIMAL"}},
    {"name": "gemini-3.1-flash-lite-preview", "think": {"thinkingBudget": 0}},
]
PTT_SUFFIX = (
    "\n你收到的是说话人刚说完的一句完整中文口语（来自语音转写，可能有轻微同音字）。"
    "请完整、准确地翻译成目标语言，只输出译文，不要解释、不要保留中文；"
    "口语化、简短，像游戏语音里队友会说的话。"
)


class HttpPool:
    """经系统/手动代理到 Gemini 的 HTTP/1.1 长连接池（线程安全、自动重连）。

    一次按住说话要发「转写」和「翻译」两个请求；以前每个请求都新建 TLS 连接，
    经代理时握手本身就要 0.5~1 秒。这里复用空闲连接，失效时自动新建。
    """

    MAX_IDLE = 4
    MAX_IDLE_AGE = 30.0          # 空闲超过 30 秒的连接不再复用（避免代理静默断开后白等超时）

    def __init__(self, host=API_HOST):
        self.host = host
        self._lock = threading.Lock()
        self._idle = []          # [(proxy, conn, last_used_ts), ...]
        self._last_proxy_cfg = ""

    # ---------- 连接管理 ----------
    @staticmethod
    def _split_proxy(proxy):
        hp = (proxy or "").split("://", 1)[-1].rstrip("/")
        host, _, port = hp.partition(":")
        return host, int(port) if port.isdigit() else 80

    def _new_conn(self, proxy, timeout):
        if proxy:
            ph, pp = self._split_proxy(proxy)
            conn = http.client.HTTPSConnection(ph, pp, timeout=timeout)
            conn.set_tunnel(self.host, 443)
        else:
            conn = http.client.HTTPSConnection(self.host, 443, timeout=timeout)
        return conn

    @staticmethod
    def _is_stale(conn, ts):
        """空闲连接是否已失效：空闲太久、socket 已断，或出现可读事件（EOF/异常/残留）。"""
        if time.time() - ts > HttpPool.MAX_IDLE_AGE:
            return True
        sock = getattr(conn, "sock", None)
        if sock is None:
            return True
        try:
            r, _, _ = select.select([sock], [], [], 0)
            return bool(r)
        except Exception:  # noqa: BLE001
            return True

    def _take(self, proxy):
        stale = []
        picked = None
        with self._lock:
            keep = []
            for p, conn, ts in self._idle:
                if p == proxy and picked is None and not self._is_stale(conn, ts):
                    picked = conn
                elif self._is_stale(conn, ts):
                    stale.append(conn)
                else:
                    keep.append((p, conn, ts))
            self._idle = keep
        for conn in stale:
            self._close(conn)
        return picked

    def _put(self, proxy, conn):
        with self._lock:
            if len(self._idle) < self.MAX_IDLE:
                self._idle.append((proxy, conn, time.time()))
                return True
        return False

    @staticmethod
    def _close(conn):
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass

    def drop_all(self):
        """代理切换/网络恢复后清掉旧连接。"""
        with self._lock:
            idle, self._idle = self._idle, []
        for _p, conn, _ts in idle:
            self._close(conn)

    def warm(self, proxy_cfg="", timeout=4.0):
        """提前完成代理 CONNECT + TLS 握手并放回池里，让第一次按键也快。"""
        proxy = netproxy.resolve_proxy(proxy_cfg) or ""
        conn = None
        try:
            # 先看池里有没有可用旧连接
            old = self._take(proxy)
            if old is not None:
                self._close(old)
            conn = self._new_conn(proxy, timeout)
            conn.connect()
            if not self._put(proxy, conn):
                self._close(conn)
            log.info("ptt pool warm ok (proxy=%s)", "yes" if proxy else "direct")
            return True
        except Exception as e:  # noqa: BLE001
            if conn is not None:
                self._close(conn)
            log.info("ptt pool warm failed: %s: %s", type(e).__name__, str(e)[:100])
            netproxy.invalidate(proxy_cfg)
            return False

    # ---------- 请求 ----------
    def post_json(self, path, body, proxy_cfg="", timeout=6.0, retries=1):
        """POST JSON，返回 (payload_dict | None, err)。复用同代理的空闲长连接。

        retries=1 时：复用的旧连接失效会换新连接立刻重试一次；新建连接超时不重试
        （把等待上限控制在单个 timeout 内，由调用方对冲/降级），其它连接错误会
        重新探测代理后再试一次。
        """
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Connection": "keep-alive"}
        proxy = netproxy.resolve_proxy(proxy_cfg) or ""
        last_err = ""
        total = 1 + max(0, int(retries))
        for attempt in range(total):
            conn = self._take(proxy)
            reused = conn is not None
            if conn is None:
                try:
                    conn = self._new_conn(proxy, timeout)
                except Exception as e:  # noqa: BLE001
                    last_err = f"{type(e).__name__}: {e}"
                    if attempt + 1 < total:
                        netproxy.invalidate(proxy_cfg)
                        proxy = netproxy.resolve_proxy(proxy_cfg) or ""
                        continue
                    break
            try:
                # 复用的旧连接可能已被代理静默断开：给它更短的等待，超时后立刻换新连接重试
                tmo = timeout if not reused else min(float(timeout), 1.5)
                conn.timeout = tmo
                if conn.sock is not None:
                    conn.sock.settimeout(tmo)
                conn.request("POST", path, body=data, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                status = resp.status
                if resp.will_close or status != 200:
                    self._close(conn)
                elif not self._put(proxy, conn):
                    self._close(conn)
                if status == 200:
                    try:
                        return json.loads(raw.decode("utf-8")), ""
                    except Exception as e:  # noqa: BLE001
                        return None, f"parse: {e}"
                detail = ""
                try:
                    detail = raw.decode("utf-8", "replace")[:180].replace("\n", " ")
                except Exception:  # noqa: BLE001
                    pass
                return None, f"HTTP {status} {detail}"
            except Exception as e:  # noqa: BLE001
                self._close(conn)
                last_err = f"{type(e).__name__}: {e}"
                if attempt + 1 >= total:
                    break
                if reused:
                    # 复用的旧连接可能已被服务端/代理关闭：换新连接立刻重试一次
                    continue
                if isinstance(e, TimeoutError):
                    # 新建连接也超时：不再重试，避免把等待时间翻倍
                    break
                netproxy.invalidate(proxy_cfg)
                proxy = netproxy.resolve_proxy(proxy_cfg) or ""
                continue
        return None, last_err or "request failed"

# 全局连接池：中翻外所有 PTT 任务共享；语音方向启动时 warm 一次
HTTP_POOL = HttpPool()


def warmup_connection(proxy_cfg="", timeout=4.0):
    """给后台线程调用：预热到 Gemini 的代理长连接。"""
    return HTTP_POOL.warm(proxy_cfg, timeout=timeout)


class AudioTee:
    """语音采集的出口：音频块同时写入本地录音队列和流式转写队列。

    `get_nowait()` 只读本地录音队列（流式转写失败时回退离线管线要用整段录音）。
    `AudioCapture` 只调用 `put_nowait`，队列满时各自丢最旧块，不阻塞采集线程。
    """

    def __init__(self, rec_q, stream_q):
        self.rec_q = rec_q
        self.stream_q = stream_q

    @staticmethod
    def _offer(q, chunk):
        try:
            q.put_nowait(chunk)
        except queue.Full:
            try:
                q.get_nowait()
            except queue.Empty:
                pass
            try:
                q.put_nowait(chunk)
            except queue.Full:
                pass

    def put_nowait(self, chunk):
        self._offer(self.rec_q, chunk)
        self._offer(self.stream_q, chunk)

    def get_nowait(self):
        return self.rec_q.get_nowait()

    def empty(self):
        return self.rec_q.empty()

    def drain(self):
        for q in (self.rec_q, self.stream_q):
            while True:
                try:
                    q.get_nowait()
                except queue.Empty:
                    break


class PttStreamTranscriber(threading.Thread):
    """按住说话用的常驻流式转写（gemini-transcribe-live-1）。

    按住期间音频块边采边推（经 `audio_queue`），松开后由主窗口补 100ms 静音块
    让 VAD 收句，FINAL 通常在松开后 0.1–0.6 秒到达。
    空转时每 10 秒发 100ms 静音保活；断线自动重连，重连期间队列里的音频不丢。
    """

    HEARTBEAT_INTERVAL = 10.0
    SILENCE_CHUNK = b"\x00" * 3200   # 100ms 16k s16le 静音

    def __init__(self, api_key, audio_queue, vocab=None, on_final=None, on_interim=None,
                 on_status=None, proxy="", model=STREAM_MODEL):
        super().__init__(daemon=True, name="koevra-ptt-stream")
        self.api_key = (api_key or "").strip()
        self.q = audio_queue
        self.vocab = list(vocab or [])
        self.on_final = on_final        # on_final(text)
        self.on_interim = on_interim    # on_interim(text)
        self.on_status = on_status      # on_status("connecting"|"ready"|"reconnecting"|"stopped")
        self.proxy_cfg = proxy or ""
        self.model = model or STREAM_MODEL
        self._stop_evt = threading.Event()
        self._loop = None
        self._ws = None
        self._sender_task = None
        self._receiver_task = None
        self._last_send_at = 0.0

    # ---------- 外部接口 ----------
    def clear_audio(self):
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                break

    def push_silence(self):
        try:
            self.q.put_nowait(self.SILENCE_CHUNK)
        except queue.Full:
            try:
                self.q.get_nowait()
            except queue.Empty:
                pass
            try:
                self.q.put_nowait(self.SILENCE_CHUNK)
            except queue.Full:
                pass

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

    # ---------- 事件 ----------
    def _emit_status(self, s):
        log.info("ptt stream status=%s", s)
        if self.on_status is not None:
            try:
                self.on_status(s)
            except Exception:
                pass

    def _emit_final(self, text):
        log.info("ptt stream final: %s", (text or "")[:80])
        if self.on_final is not None:
            try:
                self.on_final(text)
            except Exception:
                pass

    def _emit_interim(self, text):
        if self.on_interim is not None:
            try:
                self.on_interim(text)
            except Exception:
                pass

    # ---------- 连接 ----------
    def _build_setup(self):
        asr_cfg = {"languageCodes": ["zh-CN"]}
        if self.vocab:
            asr_cfg["customVocabulary"] = list(self.vocab)
        return {"setup": {
            "model": "models/" + self.model,
            "generationConfig": {"responseModalities": ["TEXT"]},
            "inputAudioTranscription": asr_cfg,
            "realtimeInputConfig": {"automaticActivityDetection": {
                "silenceDurationMs": 300,
                "prefixPaddingMs": 100,
                "startOfSpeechSensitivity": "START_SENSITIVITY_HIGH",
                "endOfSpeechSensitivity": "END_SENSITIVITY_HIGH",
            }},
        }}

    def run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        except Exception as e:  # noqa: BLE001
            log.warning("ptt stream thread error: %s", e)
        finally:
            try:
                self._loop.close()
            except Exception:
                pass
            self._loop = None

    async def _main(self):
        attempt = 0
        while not self._stop_evt.is_set():
            try:
                self._emit_status("connecting")
                proxy = await asyncio.to_thread(netproxy.resolve_proxy, self.proxy_cfg)
                async with websockets.connect(
                    WS_URL.format(key=self.api_key), max_size=None,
                    open_timeout=12, ping_interval=20, ping_timeout=20, proxy=proxy,
                ) as ws:
                    self._ws = ws
                    await ws.send(json.dumps(self._build_setup(), ensure_ascii=False))
                    ack = json.loads(await asyncio.wait_for(ws.recv(), 12))
                    if "setupComplete" not in ack:
                        err = ack.get("error", ack)
                        raise RuntimeError("ptt stream setup failed: "
                                           + json.dumps(err, ensure_ascii=False)[:200])
                    attempt = 0
                    self._last_send_at = time.monotonic()
                    self._emit_status("ready")
                    sender = asyncio.create_task(self._sender(ws))
                    receiver = asyncio.create_task(self._receiver(ws))
                    self._sender_task, self._receiver_task = sender, receiver
                    done, pending = await asyncio.wait({sender, receiver},
                                                       return_when=asyncio.FIRST_COMPLETED)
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
                    log.warning("ptt stream auth error: %s", msg[:160])
                    self._emit_status("error")
                    break
                log.warning("ptt stream error: %s | %s", type(e).__name__, msg[:160])
                if not self._stop_evt.is_set():
                    self._emit_status("reconnecting")
            finally:
                self._ws = None
                self._sender_task = self._receiver_task = None
            if self._stop_evt.is_set():
                break
            await asyncio.sleep(min(1.0 * (attempt + 1), 4.0))
            attempt += 1
        self._emit_status("stopped")

    async def _sender(self, ws):
        while not self._stop_evt.is_set():
            try:
                chunk = self.q.get_nowait()
            except queue.Empty:
                now = time.monotonic()
                if now - self._last_send_at >= self.HEARTBEAT_INTERVAL:
                    # 空闲 10 秒补 100ms 静音保活（否则服务端约 1 分钟无音频会 1008 断开）
                    await ws.send(json.dumps({"realtimeInput": {"audio": {
                        "data": base64.b64encode(self.SILENCE_CHUNK).decode("ascii"),
                        "mime_type": "audio/pcm;rate=16000",
                    }}}))
                    self._last_send_at = time.monotonic()
                await asyncio.sleep(0.01)
                continue
            self._last_send_at = time.monotonic()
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
                log.info("ptt stream goAway")
                return
            sc = msg.get("serverContent")
            if not isinstance(sc, dict):
                continue
            ii = sc.get("interimInputTranscription") or sc.get("interim_input_transcription")
            if isinstance(ii, dict) and ii.get("text"):
                self._emit_interim(ii["text"])
            fi = sc.get("inputTranscription")
            if isinstance(fi, dict) and fi.get("text"):
                self._emit_final(fi["text"])


class PttTranslator(threading.Thread):
    """一次按住说话请求：整段音频 → 转写 → 整句翻译。"""

    ASR_TIMEOUT = 2.6
    TRANSLATE_REQ_TIMEOUT = 2.6
    TRANSLATE_BUDGET = 4.5
    HEDGE_DELAY = 0.45

    def __init__(self, seq, api_key, pcm, target_lang, system_prompt,
                 on_result, proxy="", terms_enabled=True, timeout=10.0, src_text=None):
        super().__init__(daemon=True, name=f"koevra-ptt-{seq}")
        self.seq = int(seq)
        self.api_key = (api_key or "").strip()
        self.pcm = pcm or b""
        self._pre_src = (src_text or "").strip()   # 流式转写已拿到原文时跳过离线转写
        self.target_lang = target_lang or "ja-JP"
        self.system_prompt = system_prompt or ""
        self.on_result = on_result
        self.proxy_cfg = proxy or ""
        self.terms_enabled = bool(terms_enabled)
        self.timeout = float(timeout)
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    # ---------- 网络 ----------
    def _post(self, model, body, timeout):
        path = API_PATH.format(model=model, key=self.api_key)
        return HTTP_POOL.post_json(path, body, proxy_cfg=self.proxy_cfg, timeout=timeout)

    @staticmethod
    def _pcm_to_wav(pcm, rate=16000):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm)
        return buf.getvalue()

    # ---------- 转写 ----------
    def _transcribe(self, deadline=None):
        wav = self._pcm_to_wav(self.pcm)
        cfg = {"languageCodes": ["zh-CN"]}
        if self.terms_enabled:
            cfg["customVocabulary"] = list(valorant_terms.asr_vocab_zh())
        body = {
            "contents": [{"role": "user", "parts": [
                {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(wav).decode("ascii")}}
            ]}],
            "generationConfig": {"audioTranscriptionConfig": cfg},
        }
        last_err = ""
        for model in TRANSCRIBE_MODELS:
            if self._cancel.is_set():
                return "", "cancelled"
            if deadline and time.monotonic() >= deadline:
                break
            payload, err = self._post(model, body, timeout=min(self.ASR_TIMEOUT, self.timeout))
            if payload is None:
                last_err = f"{model}: {err}"
                log.warning("ptt transcribe %s failed: %s", model, err[:160])
                continue
            try:
                cand = (payload.get("candidates") or [])[0]
                parts = (cand.get("content") or {}).get("parts") or []
                texts = []
                for p in parts:
                    at = p.get("audioTranscription") or {}
                    if at.get("text"):
                        texts.append(at["text"])
                    elif p.get("text"):
                        texts.append(p["text"])
                text = "".join(texts).strip()
            except Exception as e:  # noqa: BLE001
                last_err = f"{model}: parse {e}"
                continue
            if text:
                if self.terms_enabled:
                    text = valorant_terms.clean_asr_zh(text)
                log.info("ptt transcribe ok: model=%s text=%r", model, text[:80])
                return text, ""
            last_err = f"{model}: empty transcript"
        return "", last_err or "transcribe failed"

    # ---------- 整句翻译（对冲请求） ----------
    def _translate_one(self, spec, text, system, timeout):
        gc = {"temperature": 0.2, "maxOutputTokens": 256}
        if spec.get("think"):
            gc["thinkingConfig"] = dict(spec["think"])
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": gc,
        }
        payload, err = self._post(spec["name"], body, timeout=min(timeout, self.timeout))
        if payload is None:
            return "", f"{spec['name']}: {err}"
        try:
            cand = (payload.get("candidates") or [])[0]
            parts = (cand.get("content") or {}).get("parts") or []
            out = "".join(p.get("text", "") for p in parts
                          if isinstance(p, dict) and not p.get("thought")).strip()
        except Exception as e:  # noqa: BLE001
            return "", f"{spec['name']}: parse {e}"
        if not out:
            return "", f"{spec['name']}: empty translation"
        if self.terms_enabled:
            out = valorant_terms.normalize_for_target(out, self.target_lang)
        return out, ""

    def _translate(self, text, deadline=None):
        system = self.system_prompt.strip() + "\n\n" + PTT_SUFFIX
        specs = TEXT_MODELS
        results = queue.Queue()
        launched = 0
        next_at = time.monotonic() + self.HEDGE_DELAY
        end_at = time.monotonic() + self.TRANSLATE_BUDGET
        if deadline:
            end_at = min(end_at, deadline)
        last_err = ""

        def launch(idx):
            spec = specs[idx]

            def work():
                if self._cancel.is_set():
                    return
                out, err = self._translate_one(spec, text, system, self.TRANSLATE_REQ_TIMEOUT)
                results.put((idx, out, err))

            threading.Thread(target=work, daemon=True,
                             name=f"koevra-ptt-tr-{self.seq}-{idx}").start()

        launch(0)
        launched = 1
        pending = 1
        while pending > 0 and not self._cancel.is_set():
            now = time.monotonic()
            if launched < len(specs) and now >= next_at:
                launch(launched)
                launched += 1
                pending += 1
                next_at = time.monotonic() + self.HEDGE_DELAY
            wait_until = min(end_at, next_at if launched < len(specs) else end_at)
            wait = max(0.02, wait_until - time.monotonic())
            try:
                idx, out, err = results.get(timeout=wait)
            except queue.Empty:
                if time.monotonic() >= end_at:
                    break
                continue
            pending -= 1
            if out:
                log.info("ptt translate ok: model=%s in=%d out=%d",
                         specs[idx]["name"], len(text), len(out))
                return out, ""
            last_err = err
            # 主模型很快报错（429/400/空）时立刻启动下一个，不必等对冲延迟
            if launched < len(specs):
                launch(launched)
                launched += 1
                pending += 1
                next_at = time.monotonic() + self.HEDGE_DELAY
        return "", last_err or "translate failed"

    def run(self):
        src = dst = ""
        ok = False
        err = ""
        t0 = time.perf_counter()
        deadline = time.monotonic() + 7.5
        try:
            if self._pre_src:
                src = self._pre_src
                if self.terms_enabled:
                    src = valorant_terms.clean_asr_zh(src)
                if not self._cancel.is_set():
                    dst, err = self._translate(src, deadline)
                    ok = bool(dst)
            else:
                src, err = self._transcribe(deadline)
                if src and not self._cancel.is_set():
                    dst, err = self._translate(src, deadline)
                    ok = bool(dst)
                elif not src:
                    ok = False
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {e}"
        log.info("ptt job #%s done ok=%s in %.2fs err=%s", self.seq, ok, time.perf_counter() - t0, err[:120])
        if self._cancel.is_set():
            log.info("ptt job #%s cancelled", self.seq)
            return
        try:
            self.on_result(self.seq, src, dst, ok, err)
        except Exception:  # noqa: BLE001
            pass
