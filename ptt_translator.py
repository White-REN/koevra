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
import base64
import http.client
import io
import json
import logging
import queue
import threading
import time
import wave

import netproxy
import valorant_terms

log = logging.getLogger("valo")

API_HOST = "generativelanguage.googleapis.com"
API_PATH = "/v1beta/models/{model}:generateContent?key={key}"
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

    def __init__(self, host=API_HOST):
        self.host = host
        self._lock = threading.Lock()
        self._idle = []          # [(proxy, conn), ...]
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

    def _take(self, proxy):
        with self._lock:
            for i, (p, conn) in enumerate(self._idle):
                if p == proxy:
                    return self._idle.pop(i)[1]
        return None

    def _put(self, proxy, conn):
        with self._lock:
            if len(self._idle) < self.MAX_IDLE:
                self._idle.append((proxy, conn))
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
        for _p, conn in idle:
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
    def post_json(self, path, body, proxy_cfg="", timeout=6.0):
        """POST JSON，返回 (payload_dict | None, err)。复用同代理的空闲长连接。"""
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Connection": "keep-alive"}
        proxy = netproxy.resolve_proxy(proxy_cfg) or ""
        last_err = ""
        for attempt in range(2):
            conn = self._take(proxy)
            reused = conn is not None
            if conn is None:
                try:
                    conn = self._new_conn(proxy, timeout)
                except Exception as e:  # noqa: BLE001
                    last_err = f"{type(e).__name__}: {e}"
                    if attempt == 0:
                        netproxy.invalidate(proxy_cfg)
                        proxy = netproxy.resolve_proxy(proxy_cfg) or ""
                        continue
                    break
            try:
                conn.timeout = timeout
                if conn.sock is not None:
                    conn.sock.settimeout(timeout)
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
                if attempt == 0:
                    # 复用的旧连接可能已被服务端/代理关闭：换新连接立刻重试一次；
                    # 新连接也失败则视为代理失效，重新探测后再试一次
                    if not reused:
                        netproxy.invalidate(proxy_cfg)
                        proxy = netproxy.resolve_proxy(proxy_cfg) or ""
                    continue
                break
        return None, last_err or "request failed"

# 全局连接池：中翻外所有 PTT 任务共享；语音方向启动时 warm 一次
HTTP_POOL = HttpPool()


def warmup_connection(proxy_cfg="", timeout=4.0):
    """给后台线程调用：预热到 Gemini 的代理长连接。"""
    return HTTP_POOL.warm(proxy_cfg, timeout=timeout)


class PttTranslator(threading.Thread):
    """一次按住说话请求：整段音频 → 转写 → 整句翻译。"""

    ASR_TIMEOUT = 2.6
    TRANSLATE_REQ_TIMEOUT = 2.6
    TRANSLATE_BUDGET = 3.8
    HEDGE_DELAY = 0.45

    def __init__(self, seq, api_key, pcm, target_lang, system_prompt,
                 on_result, proxy="", terms_enabled=True, timeout=10.0):
        super().__init__(daemon=True, name=f"koevra-ptt-{seq}")
        self.seq = int(seq)
        self.api_key = (api_key or "").strip()
        self.pcm = pcm or b""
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
