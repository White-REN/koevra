# -*- coding: utf-8 -*-
"""日语原文假名注音：用 SudachiPy 分词取读音，拆成 (base, ruby|None) 片段。

- 纯假名 / 英文 / 标点：ruby 为 None，原样显示
- 含汉字的词：读音转平假名，按「汉字部分 ↔ 读音」对齐后挂在汉字上方
  （例如 食べる → 食(た) + べる；回り込む → 回(まわ)+り+込(こ)+む）
- SudachiPy 不可用时自动退化为纯文本（available() 返回 False）
"""
import re
from functools import lru_cache

_KANJI = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_KANA = r"\u3040-\u309f\u30a0-\u30ff"
_re_kd = re.compile(rf"[{_KANJI}0-9０-９]")
_re_kana = re.compile(rf"[{_KANA}]")

_tokenizer = None
try:
    from sudachipy import dictionary as _sudachi_dict

    _tokenizer = _sudachi_dict.Dictionary().create()
except Exception:  # noqa: BLE001
    _tokenizer = None


def available():
    return _tokenizer is not None


def _to_hiragana(s):
    out = []
    for ch in s:
        o = ord(ch)
        if 0x30A1 <= o <= 0x30F6:
            out.append(chr(o - 0x60))
        else:
            out.append(ch)
    return "".join(out)


def _is_kd(ch):
    return bool(_re_kd.match(ch))


def _is_kana(ch):
    return bool(_re_kana.match(ch))


def align(surface, reading):
    """把词表面和读音对齐成 [(base, ruby|None), ...]。"""
    out = []
    n, m = len(surface), len(reading)
    s_i = r_i = 0
    while s_i < n:
        if _is_kd(surface[s_i]):
            j = s_i
            while j < n and _is_kd(surface[j]):
                j += 1
            run = surface[s_i:j]
            ruby = ""
            if j < n and _is_kana(surface[j]):
                k = j
                while k < n and _is_kana(surface[k]):
                    k += 1
                next_kana = surface[j:k]
                idx = reading.find(next_kana, r_i + 1) if next_kana else -1
                ruby = reading[r_i:idx] if idx > r_i else ""
            else:
                ruby = reading[r_i:]
            if ruby and r_i + len(ruby) <= m:
                out.append((run, ruby))
                r_i += len(ruby)
            else:
                out.append((run, None))
            s_i = j
        else:
            j = s_i
            while j < n and not _is_kd(surface[j]):
                j += 1
            run = surface[s_i:j]
            if reading.startswith(run, r_i):
                r_i += len(run)
            else:
                # 假名和读音不完全一致（如助词は读わ）：原样显示，尽量推进读音位置
                r_i = min(m, r_i + len(run))
            out.append((run, None))
            s_i = j
    return out


@lru_cache(maxsize=128)
def segments(text):
    """把日语文本切成 [(base, ruby|None), ...]，可直接用于注音排版。"""
    text = text or ""
    if not text or _tokenizer is None:
        return [(text, None)] if text else []
    try:
        from sudachipy import tokenizer as _tk

        result = []
        for tok in _tokenizer.tokenize(text, _tk.Tokenizer.SplitMode.C):
            surface = tok.surface()
            if not any(_is_kd(c) for c in surface):
                result.append((surface, None))
                continue
            reading = _to_hiragana(tok.reading_form() or "")
            if not reading or reading == surface or "*" in reading:
                result.append((surface, None))
                continue
            parts = align(surface, reading)
            # 对齐失败（出现空读音或没吃掉任何读音）时整词注音兜底
            if not any(r for _, r in parts):
                result.append((surface, reading))
            else:
                result.extend(parts)
        return result
    except Exception:  # noqa: BLE001
        return [(text, None)]
