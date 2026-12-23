# -*- coding: utf-8 -*-
"""把流式到达的原文/译文片段拼成字幕行。

模型吐的是增量片段（例如 "A点" + "有两" + "个敌人。"），这里负责拼接与断句：
- 译文流：按句末标点 / 超长 / 停顿超时收成一行，作为字幕主体
- 原文流：独立断句，只保留最近一句作为底部小字
两路分开断句，避免日语句子还没说完时中文字幕已收尾导致的原文错位。
"""
import re
import time
from collections import deque

SENT_END = ("。", "！", "？", "!", "?", "…", ".")
SOFT_END = ("，", ",", "、", "；", ";", "：", ":")

_CJK = r"\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef"
_RE_CJK_SPACE = re.compile(rf"(?<=[{_CJK}A-Za-z0-9])\s+(?=[{_CJK}])")
_RE_PUNCT_SPACE = re.compile(rf"\s+([。、，！？!?,])")


def tidy_japanese(text):
    """去掉日语转写片段之间多余的空格：'A サイト に敵 が 2人 。' → 'Aサイトに敵が2人。'"""
    if not text:
        return text
    t = _RE_CJK_SPACE.sub("", text)
    t = _RE_PUNCT_SPACE.sub(r"\1", t)
    t = re.sub(r"[ \t]{2,}", " ", t)
    return t.strip()


class SubtitleBuffer:
    def __init__(self, max_lines=3, tidy=True):
        self.max_lines = max(1, int(max_lines))
        self.tidy = bool(tidy)   # 只有日语才需要去假名/汉字间多余空格
        self.dst_lines = deque(maxlen=self.max_lines)
        self.src_lines = deque(maxlen=self.max_lines + 1)
        self.src_cur = ""
        self.dst_cur = ""
        self.last_src = 0.0
        self.last_dst = 0.0
        self.last_update = 0.0
        self.total_dst = 0   # 本次会话已收尾的译文句数
        self.on_final = None  # 每收尾一句译文时回调 on_final(text)（用于字幕记录）

    def set_tidy(self, on):
        self.tidy = bool(on)

    def _clean(self, text):
        if self.tidy:
            return tidy_japanese(text)
        return " ".join((text or "").split())

    def set_max_lines(self, n):
        n = max(1, int(n))
        if n == self.max_lines:
            return
        self.max_lines = n
        self.dst_lines = deque(list(self.dst_lines)[-n:], maxlen=n)
        self.src_lines = deque(list(self.src_lines)[-(n + 1):], maxlen=n + 1)

    def reset(self):
        self.dst_lines.clear()
        self.src_lines.clear()
        self.src_cur = ""
        self.dst_cur = ""
        self.last_src = self.last_dst = self.last_update = 0.0
        self.total_dst = 0

    def clear_visible(self):
        """只清屏幕上的当前字幕/半句，不清本次会话已翻译句数（按住说话新一轮用）。"""
        self.dst_lines.clear()
        self.src_lines.clear()
        self.src_cur = ""
        self.dst_cur = ""
        self.last_src = self.last_dst = self.last_update = 0.0

    # ---------- 写入 ----------
    def add_source(self, frag):
        frag = frag or ""
        if not frag:
            return False
        self.src_cur += frag
        self.last_src = self.last_update = time.time()
        t = self.src_cur.rstrip()
        if t.endswith(SENT_END) or len(t) >= 90:
            self.finalize_source()
        return True

    def add_target(self, frag):
        frag = frag or ""
        if not frag:
            return False
        self.dst_cur += frag
        self.last_dst = self.last_update = time.time()
        if self._should_finalize_target():
            self.finalize_target()
        return True

    def _should_finalize_target(self):
        t = self.dst_cur.rstrip()
        if not t:
            return False
        if t.endswith(SENT_END):
            return True
        if len(t) >= 44 and t.endswith(SOFT_END):
            return True
        if len(t) >= 64:
            return True
        return False

    # ---------- 收尾 ----------
    def finalize_source(self):
        s = self.src_cur.strip()
        self.src_cur = ""
        if s:
            self.src_lines.append(self._clean(s))
            return True
        return False

    def finalize_target(self):
        s = self.dst_cur.strip()
        self.dst_cur = ""
        if s:
            self.dst_lines.append(s)
            self.total_dst += 1
            if self.on_final is not None:
                try:
                    self.on_final(s)
                except Exception:  # noqa: BLE001  记录失败不影响字幕
                    pass
            return True
        return False

    def finalize(self):
        a = self.finalize_source()
        b = self.finalize_target()
        return a or b

    def tick(self, idle_sec=2.2):
        """定时调用：停顿超时就把两路当前句收尾。返回是否有变化。"""
        now = time.time()
        changed = False
        if self.src_cur and now - self.last_src > idle_sec:
            changed = self.finalize_source() or changed
        if self.dst_cur and now - self.last_dst > idle_sec:
            changed = self.finalize_target() or changed
        return changed

    def src_tail(self):
        """底部原文小字：优先正在说的半句，否则最近收尾的一句。"""
        if self.src_cur.strip():
            return self._clean(self.src_cur)
        return self.src_lines[-1] if self.src_lines else ""
