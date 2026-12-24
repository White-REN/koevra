# -*- coding: utf-8 -*-
"""中翻外「按住说话」的离线两段式翻译。

按住期间只在本地录 16k PCM，松开（含尾音）后：
1. `gemini-transcribe-1`（失败回退 `gemini-3.5-transcribe`）把整段中文语音转写成完整原文；
2. `gemini-3.1-flash-lite`（失败按链回退）把整句原文翻译成目标语言，带术语特化提示词。

相比常驻 Live 流式翻译：请求短、无会话空闲/重连问题，返回的是一整句完整译文，
不会出现边听边译的半句、分片超时和 audioStreamEnd 截断。
"""
import base64
import io
import json
import logging
import threading
import time
import urllib.error
import urllib.request
import wave

import netproxy
import valorant_terms

log = logging.getLogger("valo")

TRANSCRIBE_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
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


class PttTranslator(threading.Thread):
    """一次按住说话请求：整段音频 → 转写 → 整句翻译。"""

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
        proxy = netproxy.resolve_proxy(self.proxy_cfg)
        url = TRANSCRIBE_URL.format(model=model, key=self.api_key)
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            if proxy:
                opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
            else:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8")), ""
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode("utf-8", "replace")[:160].replace("\n", " ")
            except Exception:
                detail = ""
            return None, f"HTTP {e.code} {detail}"
        except Exception as e:  # noqa: BLE001
            netproxy.invalidate(self.proxy_cfg)
            return None, f"{type(e).__name__}: {e}"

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
            payload, err = self._post(model, body, timeout=min(5.0, self.timeout))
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
                log.info("ptt transcribe ok: model=%s text=%r", model, text[:80])
                return text, ""
            last_err = f"{model}: empty transcript"
        return "", last_err or "transcribe failed"

    # ---------- 整句翻译 ----------
    def _translate(self, text, deadline=None):
        system = self.system_prompt.strip() + "\n\n" + PTT_SUFFIX
        last_err = ""
        for spec in TEXT_MODELS:
            if self._cancel.is_set():
                return "", "cancelled"
            if deadline and time.monotonic() >= deadline:
                break
            gc = {"temperature": 0.2, "maxOutputTokens": 256}
            if spec.get("think"):
                gc["thinkingConfig"] = dict(spec["think"])
            body = {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": text}]}],
                "generationConfig": gc,
            }
            payload, err = self._post(spec["name"], body, timeout=min(4.0, self.timeout))
            if payload is None:
                last_err = f"{spec['name']}: {err}"
                log.warning("ptt translate %s failed: %s", spec["name"], err[:160])
                continue
            try:
                cand = (payload.get("candidates") or [])[0]
                parts = (cand.get("content") or {}).get("parts") or []
                out = "".join(p.get("text", "") for p in parts
                              if isinstance(p, dict) and not p.get("thought")).strip()
            except Exception as e:  # noqa: BLE001
                last_err = f"{spec['name']}: parse {e}"
                continue
            if out:
                out = valorant_terms.normalize_for_target(out, self.target_lang) if self.terms_enabled else out
                log.info("ptt translate ok: model=%s in=%d out=%d", spec["name"], len(text), len(out))
                return out, ""
            last_err = f"{spec['name']}: empty translation"
        return "", last_err or "translate failed"

    def run(self):
        src = dst = ""
        ok = False
        err = ""
        t0 = time.perf_counter()
        deadline = time.monotonic() + 14.0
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
