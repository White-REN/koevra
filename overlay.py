# -*- coding: utf-8 -*-
"""置顶、半透明、可鼠标穿透的字幕悬浮窗（每个方向一个独立窗口）。

- 外翻中（kind="sub"）：对方语音的中文译文大字 + 原文小字（日语带假名注音）
- 中翻外（kind="voice"）：你说的中文翻成外语大字 + 中文原话小字

两个窗口完全独立：各自的位置（overlay_x/y 与 voice_overlay_x/y）、宽度、不透明度、
字号、原文/假名开关都取自各自的样式（cfg["styles"][kind]），互不挤压；
锁定状态鼠标穿透，解除锁定后可用鼠标拖动，松开时把新位置写回配置。

行数约束只作用于译文：`max_lines` = 译文最多显示的视觉行数（自动换行也计入，假名附在
同一行内不另计），超出时从最旧的行开始丢，始终保留最新内容。原文小字由独立的
「显示原文」开关控制，最多占 1 行、不计入 `max_lines`。

排版：外翻中（kind="sub"）一句一行，每句从新行起排、长句在框宽内自动换行；
中翻外（kind="voice"）多句接成连续一段铺满框宽（句间「。」+两空格）。
"""
from PySide6.QtCore import (
    Property, QAbstractAnimation, QEasingCurve, QPropertyAnimation, Qt, QRectF, Signal,
)
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPen, QTextLayout, QTextOption,
)
from PySide6.QtWidgets import QWidget

from furigana import segments as ruby_segments


def _wrap_plain(text, font, inner_w):
    """按字体与可用宽度把纯文本拆成视觉行（与最终绘制完全一致，不依赖 drawText 自己换行）。"""
    out = []
    for para in str(text or "").split("\n"):
        if not para:
            out.append("")
            continue
        layout = QTextLayout(para, font)
        opt = QTextOption()
        opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(opt)
        layout.beginLayout()
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(float(inner_w))
            start = line.textStart()
            out.append(para[start:start + line.textLength()].rstrip())
        layout.endLayout()
    return out


def _ellipsis_tail(text, font, inner_w):
    """只留一行末尾，放不下时去掉开头并加 …（原文小字被截断时用）。"""
    fm = QFontMetrics(font)
    t = str(text or "")
    while t and fm.horizontalAdvance("…" + t) > inner_w:
        t = t[1:]
    return "…" + t


class SubtitleOverlay(QWidget):
    geometry_changed = Signal(int, int, int)  # x, y, width

    PAD_X = 22
    PAD_Y = 14
    GAP_SRC = 6
    GAP_BLOCK = 10
    GAP_SRCLINE = 12
    GAP_CHAT_TOP = 9          # 语音区与聊天区之间分隔线的上方间距
    GAP_CHAT_BOTTOM = 7       # 分隔线下方到聊天文字的间距
    GAP_RUBY = 2
    SENT_GAP = "  "            # 同一段里句子之间的空隙（两个空格，稍微隔开）
    CHAT_MAX_LINES = 3         # 下方聊天区最多显示几行（同时不超过样式里的 max_lines）
    BOTTOM_MARGIN = {"sub": 130, "voice": 130 + 170}   # 首次出现的默认离屏底距离

    def __init__(self, cfg, kind="sub"):
        super().__init__(None)
        self.cfg = cfg
        self.kind = "voice" if kind == "voice" else "sub"
        self.locked = True
        self._lines = []       # 上方语音区：已收尾的译文行
        self._dst_cur = ""     # 上方语音区：正在增长的译文
        self._src_tail = ""    # 底部原文小字（外翻中=原文；中翻外=中文原话）
        self._chat_lines = []  # 下方聊天区：聊天框识别出的消息（与语音区分开排版，不混在一起）
        self._items = []
        self._height = 48
        self._width = self._style_width()
        self._bg_opacity = self._style_opacity()
        self._drag_offset = None
        self._preview = None   # dict(lines=[...], dst=..., src=...) 或 None
        self._placeholder = ""   # 启动后的待命提示（如「待命」），有实录内容时不显示
        self._placeholder_t = 0.0

        self._ph_anim = QPropertyAnimation(self, b"placeholder_t", self)
        self._ph_anim.setDuration(1500)
        self._ph_anim.setLoopCount(-1)
        self._ph_anim.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._ph_anim.setKeyValues([(0.0, 0.0), (0.5, 1.0), (1.0, 0.0)])

        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setWindowTitle("KOEVRA")
        self._apply_flags(keep_geometry=False, show=False)
        self._place_initial()
        self._recalc(keep_bottom=False)

    # ---------- 窗口属性 ----------
    def _apply_flags(self, keep_geometry=True, show=True):
        geo = self.geometry() if keep_geometry else None
        flags = (Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                 | Qt.WindowDoesNotAcceptFocus)
        if self.locked:
            flags |= Qt.WindowTransparentForInput
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        if geo is not None:
            self.setGeometry(geo)
        if show:
            self.show()

    def _get_ph_t(self) -> float:
        return self._placeholder_t

    def _set_ph_t(self, v: float) -> None:
        self._placeholder_t = float(v)
        # 只有待命提示真正显示时（无内容、无预览、可见）才需要重绘
        if self._ph_should_run() and self.isVisible():
            self.update()

    def _ph_should_run(self):
        return bool(self._placeholder) and not self._items and not self._preview

    def _sync_ph_anim(self):
        """待命呼吸只在空字幕、显示占位提示时运行；出字后立刻停掉，避免透明窗口每帧重绘。"""
        want = self._ph_should_run() and self.isVisible()
        running = self._ph_anim.state() == QAbstractAnimation.State.Running
        if want and not running:
            self._ph_anim.start()
        elif not want and running:
            self._ph_anim.stop()
            self._placeholder_t = 0.0

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        self._sync_ph_anim()

    def hideEvent(self, e):  # noqa: N802
        super().hideEvent(e)
        if self._ph_anim.state() == QAbstractAnimation.State.Running:
            self._ph_anim.stop()
            self._placeholder_t = 0.0

    placeholder_t = Property(float, _get_ph_t, _set_ph_t)

    def set_placeholder(self, text):
        """待命提示（开始翻译后、第一句字幕出来前显示）；传空字符串清除。"""
        text = text or ""
        if text == self._placeholder:
            return
        self._placeholder = text
        if not text:
            self._ph_anim.stop()
            self._placeholder_t = 0.0
        self._sync_visibility()
        self._sync_ph_anim()
        self.update()

    def _sync_visibility(self):
        """锁定且没有内容（也没有待命提示）时自动隐藏，不在屏幕上留一个空黑框。"""
        if self._items or self._placeholder or not self.locked:
            if not self.isVisible():
                self.show()
        else:
            if self.isVisible():
                self.hide()

    def set_locked(self, locked):
        locked = bool(locked)
        if locked == self.locked:
            return
        geo = self.geometry()
        self.locked = locked
        self._apply_flags(keep_geometry=False)
        self.setGeometry(geo)
        self._recalc(keep_bottom=False)
        self._sync_visibility()
        self.update()

    def _pos_keys(self):
        return ("voice_overlay_x", "voice_overlay_y") if self.kind == "voice" else ("overlay_x", "overlay_y")

    def _place_initial(self):
        scr = QGuiApplication.primaryScreen().availableGeometry()
        kx, ky = self._pos_keys()
        x = self.cfg.get(kx)
        y = self.cfg.get(ky)
        if x is None or y is None:
            x = scr.x() + (scr.width() - self._width) // 2
            y = scr.y() + scr.height() - self._height - self.BOTTOM_MARGIN[self.kind]
        self.move(int(x), int(y))

    # ---------- 内容 ----------
    def set_content(self, dst_lines, dst_cur, src_tail):
        dst_lines = list(dst_lines or [])
        dst_cur = dst_cur or ""
        src_tail = src_tail or ""
        if dst_lines == self._lines and dst_cur == self._dst_cur and src_tail == self._src_tail:
            return
        self._lines = dst_lines
        self._dst_cur = dst_cur
        self._src_tail = src_tail
        self._recalc(keep_bottom=True)
        self._sync_visibility()
        self._sync_ph_anim()
        self.update()

    def set_voice_content(self, v_lines, v_cur, v_src):
        """旧接口名，等价于 set_content：语音窗口传入外语译文与中文原话。"""
        self.set_content(v_lines, v_cur, v_src)

    def set_chat(self, lines):
        """下方聊天区内容（与上方语音字幕分开排版，同一悬浮窗内上下分区、整体移动）。"""
        lines = [str(x).strip() for x in (lines or []) if str(x).strip()]
        if lines == self._chat_lines:
            return
        self._chat_lines = lines
        self._recalc(keep_bottom=True)
        self._sync_visibility()
        self._sync_ph_anim()
        self.update()

    def set_preview(self, preview):
        """preview: dict(lines=[str], dst=str, src=str, kind="sub"|"voice") 或 None；kind 不匹配的预览忽略。"""
        if preview is not None and preview.get("kind") not in (None, self.kind):
            return
        self._preview = preview
        self._recalc(keep_bottom=True)
        self._sync_visibility()
        self._sync_ph_anim()
        self.update()

    def apply_style(self):
        self._recalc(keep_bottom=True)
        self.update()

    # ---------- 样式（取本方向那一套；旧版平铺配置回退到 cfg 顶层） ----------
    def _style(self):
        styles = self.cfg.get("styles")
        if isinstance(styles, dict):
            st = styles.get(self.kind)
            if isinstance(st, dict):
                return st
        return self.cfg

    def _style_width(self):
        return int(self._style().get("overlay_width", 760))

    def _style_opacity(self):
        return max(0, min(100, int(self._style().get("bg_opacity", 55))))

    # ---------- 排版 ----------
    def _fonts(self):
        style = self._style()
        size = max(10, int(style.get("font_size", 22)))
        f_dst = QFont("Microsoft YaHei UI", size)
        f_dst.setWeight(QFont.Weight.DemiBold)
        src_size = max(9, size - 7)
        f_src = QFont("Yu Gothic UI", src_size)
        f_ruby = QFont("Yu Gothic UI", max(8, int(round(src_size * 0.62))))
        f_ruby_dst = QFont("Yu Gothic UI", max(8, int(round(size * 0.46))))   # 中翻外日语译文汉字上方的假名
        f_ruby_dst.setWeight(QFont.Weight.Normal)
        return f_dst, f_src, f_ruby, f_ruby_dst

    def _voice_ruby(self):
        """中翻外：译文是日语且开了假名注音时，给译文汉字上方标假名。"""
        if self.kind != "voice":
            return False
        if not bool(self._style().get("furigana", True)):
            return False
        return self.cfg.get("voice_target", "ja-JP") == "ja-JP"

    def _blocks(self):
        """返回 [(kind, text, live)]；外翻中 dst/src，中翻外 vdst(_ruby)/vsrc。"""
        if self.kind == "voice":
            dst_kind = "vdst_ruby" if self._voice_ruby() else "vdst"
            src_kind = "vsrc"
        else:
            dst_kind, src_kind = "dst", "src"
        if self._preview is not None:
            lines = list(self._preview.get("lines", []))
            cur = self._preview.get("dst", "")
            src = self._preview.get("src", "")
        else:
            lines, cur, src = list(self._lines), self._dst_cur, self._src_tail
        blocks = []
        blocks.extend((dst_kind, t, False) for t in lines if t)
        if cur:
            blocks.append((dst_kind, cur, True))
        if src and bool(self._style().get("show_source", True)):
            blocks.append((src_kind, src, True))
        return blocks

    _END_PUNCT = set("。！？!?…～~.」』）)】\"'")
    _SOFT_PUNCT = set("、，,;；:：")

    _SENT_END = set("。！？!?…～~")
    _SENT_CLOSE = set("」』）)】\"'”’")

    @classmethod
    def _split_sentences(cls, text):
        """把一段译文按句末标点拆成句子（外翻中一句一行：即使同一条里有多句也各占一行）。"""
        out = []
        for para in str(text or "").split("\n"):
            para = para.strip()
            if not para:
                continue
            buf = []
            i = 0
            n = len(para)
            while i < n:
                ch = para[i]
                buf.append(ch)
                i += 1
                end = ch in cls._SENT_END
                if not end and ch == "." and i < n and (para[i].isspace() or para[i].isupper() or (
                        "\u4e00" <= para[i] <= "\u9fff")):
                    end = True
                if end:
                    while i < n and (para[i] in cls._SENT_END or para[i] in cls._SENT_CLOSE):
                        buf.append(para[i])
                        i += 1
                    s = "".join(buf).strip()
                    if s:
                        out.append(s)
                    buf = []
            s = "".join(buf).strip()
            if s:
                out.append(s)
        return out

    @classmethod
    def _flow_text(cls, parts):
        """把多句字幕接成一段连续文字（中翻外译文用；外翻中是一句一行）：
        句子之间用两个空格稍微隔开；前句没有句末标点时补「。」（句末逗号改「。」）。"""
        text = ""
        for p in parts:
            p = str(p or "").strip()
            if not p:
                continue
            if text:
                if text[-1] in cls._SOFT_PUNCT:
                    text = text[:-1] + "。"
                elif text[-1] not in cls._END_PUNCT:
                    text += "。"
                text += cls.SENT_GAP
            text += p
        return text

    def _ruby_lines(self, text, inner_w, f_base, f_ruby):
        """把日语原文按假名注音片段排成多行，返回 (lines, 总高度)。"""
        fm_b = QFontMetrics(f_base)
        fm_r = QFontMetrics(f_ruby)
        lines = []
        cur = []
        cur_w = 0.0
        for base, ruby in ruby_segments(text):
            if not base and not ruby:
                continue
            bw = float(fm_b.horizontalAdvance(base))
            rw = float(fm_r.horizontalAdvance(ruby)) if ruby else 0.0
            w = max(bw, rw)
            if cur and cur_w + w > inner_w:
                lines.append(cur)
                cur = []
                cur_w = 0.0
            cur.append({"base": base, "ruby": ruby, "bw": bw, "rw": rw, "w": w})
            cur_w += w
        if cur:
            lines.append(cur)
        ruby_h = fm_r.ascent() + fm_r.descent()
        line_base = fm_b.ascent() + fm_b.descent()
        total = 0
        for line in lines:
            has_ruby = any(s["ruby"] for s in line)
            total += (ruby_h + self.GAP_RUBY if has_ruby else 0) + line_base
        return lines, max(1, total)

    def _layout(self, width):
        style = self._style()
        f_dst, f_src, f_ruby, f_ruby_dst = self._fonts()
        max_lines = max(1, int(style.get("max_lines", 3) or 3))
        inner_w = max(140, width - 2 * self.PAD_X)
        fm_dst = QFontMetrics(f_dst)
        fm_src = QFontMetrics(f_src)
        fm_ruby = QFontMetrics(f_ruby)
        fm_rd = QFontMetrics(f_ruby_dst)
        dst_lh = fm_dst.ascent() + fm_dst.descent()
        src_lh = fm_src.ascent() + fm_src.descent()
        blocks = self._blocks()
        dst_blocks = [(k, t, live) for k, t, live in blocks
                      if k in ("dst", "vdst", "vdst_ruby")]
        src_blocks = [(k, t, live) for k, t, live in blocks
                      if k in ("src", "src_plain", "vsrc")]

        # 1) 译文行：外翻中一句一行（同一段里有多句也按句末标点拆开，长句在框宽内自动换行）；
        #    中翻外仍把多句接成一段连续排版铺满。超过上限时丢掉最旧的行，保留最新 / 正在增长的部分
        dst_rows = []
        if dst_blocks:
            dst_kind = dst_blocks[0][0]
            if dst_kind == "dst":
                for _k, t, live in dst_blocks:
                    for sent in self._split_sentences(t):
                        for ln in _wrap_plain(sent, f_dst, inner_w):
                            if ln:
                                dst_rows.append({"kind": dst_kind, "text": ln, "live": live})
            else:
                joined = self._flow_text([t for _k, t, _live in dst_blocks])
                tail_live = bool(dst_blocks[-1][2])
                if dst_kind == "vdst_ruby":
                    rlines, _h = self._ruby_lines(joined, inner_w, f_dst, f_ruby_dst)
                    for ln in rlines:
                        if ln:
                            dst_rows.append({"kind": "vdst_ruby", "line": ln, "live": tail_live})
                else:
                    for ln in _wrap_plain(joined, f_dst, inner_w):
                        if ln:
                            dst_rows.append({"kind": dst_kind, "text": ln, "live": tail_live})

        # 2) 原文小字由「显示原文」开关单独控制，最多 1 行，不占译文行数额度
        src_kind, src_text, src_live = (src_blocks[-1] if src_blocks else (None, "", False))
        show_src = bool(src_text) and bool(style.get("show_source", True))
        dst_budget = max_lines
        if len(dst_rows) > dst_budget:
            dst_rows = dst_rows[-dst_budget:]

        items = []
        y = self.PAD_Y
        if dst_rows:
            kind = dst_rows[0]["kind"]
            if kind == "vdst_ruby":
                rows = []
                total_h = 0
                for r in dst_rows:
                    has_ruby = any(seg["ruby"] for seg in r["line"])
                    rh = ((fm_rd.ascent() + fm_rd.descent() + self.GAP_RUBY)
                          if has_ruby else 0) + dst_lh
                    rows.append({"line": r["line"], "live": r["live"], "top": total_h})
                    total_h += rh
                items.append({"kind": "vdst_ruby", "rows": rows, "y": y, "h": total_h})
            else:
                rows = [{"text": r["text"], "live": r["live"]} for r in dst_rows]
                total_h = dst_lh * len(rows)
                items.append({"kind": kind, "rows": rows, "y": y, "h": total_h})
            y += total_h

        if show_src:
            if items:
                y += self.GAP_SRCLINE
            ruby_src = (src_kind == "src") and bool(style.get("furigana", True))
            if ruby_src:
                rlines, _h = self._ruby_lines(src_text, inner_w, f_src, f_ruby)
                truncated = len(rlines) > 1
                row = list(rlines[-1]) if rlines else []
                if truncated:
                    row = self._ellipsis_ruby_row(row, inner_w, fm_src)
                has_ruby = any(seg["ruby"] for seg in row)
                rh = ((fm_ruby.ascent() + fm_ruby.descent() + self.GAP_RUBY)
                      if has_ruby else 0) + src_lh
                items.append({"kind": "src", "line": row, "live": src_live,
                              "y": y, "h": rh})
            else:
                lines = [ln for ln in _wrap_plain(src_text, f_src, inner_w) if ln]
                truncated = len(lines) > 1
                ln = lines[-1] if lines else ""
                if truncated:
                    ln = _ellipsis_tail(ln, f_src, inner_w)
                items.append({"kind": "vsrc" if src_kind == "vsrc" else "src_plain",
                              "text": ln, "live": src_live, "y": y, "h": src_lh})
            y += items[-1]["h"]

        # 3) 下方聊天区：与上方语音字幕完全分开排版（同一窗口内上下分区，整体移动）
        chat_lines = [] if self._preview is not None else self._chat_lines
        chat_rows = []
        if chat_lines:
            for t in chat_lines:
                for ln in _wrap_plain(t, f_dst, inner_w):
                    if ln:
                        chat_rows.append(ln)
            chat_budget = max(1, min(self.CHAT_MAX_LINES, max_lines))
            if len(chat_rows) > chat_budget:
                chat_rows = chat_rows[-chat_budget:]
        if chat_rows:
            if items:
                y += self.GAP_CHAT_TOP
                items.append({"kind": "chat_divider", "y": y, "h": 1})
                y += 1 + self.GAP_CHAT_BOTTOM
            chat_h = dst_lh * len(chat_rows)
            items.append({"kind": "chat", "rows": chat_rows, "y": y, "h": chat_h})
            y += chat_h
        height = max(44, y + self.PAD_Y)
        return items, height

    def _ellipsis_ruby_row(self, row, inner_w, fm_base):
        """原文假名行只留最后一行时，前面加 … 并裁掉放不下的整段。"""
        ew = float(fm_base.horizontalAdvance("…"))
        segs = list(row)
        while segs and sum(s["w"] for s in segs) + ew > inner_w:
            segs.pop(0)
        return [{"base": "…", "ruby": "", "bw": ew, "rw": 0.0, "w": ew}] + segs

    def _recalc(self, keep_bottom=True):
        geo = self.geometry()
        bottom = geo.y() + geo.height()
        width = self._style_width()
        self._width = width
        self._bg_opacity = self._style_opacity()
        items, h = self._layout(width)
        self._items = items
        self._height = h
        # 宽高没变就不要重设固定尺寸/移动窗口：透明置顶窗口每次几何变更都会让 DWM 重新合成
        if geo.width() != width or geo.height() != h:
            self.setFixedSize(width, h)
            if keep_bottom:
                self.move(geo.x(), bottom - h)
            else:
                self.move(geo.x(), geo.y())

    # ---------- 绘制 ----------
    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        r = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        opacity = max(0, min(100, int(self._bg_opacity)))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(8, 10, 16, int(255 * opacity / 100)))
        p.drawRoundedRect(r, 14, 14)
        if not self.locked:
            p.setPen(QPen(QColor(76, 141, 255, 235), 1.2, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r, 14, 14)

        f_dst, f_src, f_ruby, f_ruby_dst = self._fonts()
        if not self._items:
            if not self.locked:
                p.setFont(f_dst)
                p.setPen(QColor(255, 255, 255, 210))
                p.drawText(self.rect(), int(Qt.AlignCenter), "按住这里拖动字幕框")
            elif self._placeholder:
                # 待命：小字居中 + 缓慢呼吸，接到第一句字幕后自动让位
                p.setFont(f_src)
                alpha = int(150 + 70 * self._placeholder_t)
                p.setPen(QColor(255, 255, 255, alpha))
                p.drawText(self.rect(), int(Qt.AlignCenter), self._placeholder)
            return

        fm_dst = QFontMetrics(f_dst)
        fm_src = QFontMetrics(f_src)
        fm_r = QFontMetrics(f_ruby)
        fm_rd = QFontMetrics(f_ruby_dst)
        dst_lh = fm_dst.ascent() + fm_dst.descent()
        x = self.PAD_X
        for it in self._items:
            kind = it["kind"]
            if kind in ("dst", "vdst"):
                p.setFont(f_dst)
                for i, r in enumerate(it["rows"]):
                    alpha = 255 if r["live"] else 228
                    ty = it["y"] + i * dst_lh + fm_dst.ascent()
                    p.setPen(QColor(0, 0, 0, 165))
                    p.drawText(x, ty + 1, r["text"])
                    p.setPen(QColor(255, 255, 255, alpha))
                    p.drawText(x, ty, r["text"])
            elif kind in ("src_plain", "vsrc"):
                p.setFont(f_src)
                ty = it["y"] + fm_src.ascent()
                p.setPen(QColor(0, 0, 0, 150))
                p.drawText(x, ty + 1, it["text"])
                p.setPen(QColor(255, 255, 255, 205 if it["live"] else 170))
                p.drawText(x, ty, it["text"])
            elif kind == "chat_divider":
                p.setPen(QPen(QColor(255, 255, 255, 46), 1))
                p.drawLine(int(x), int(it["y"]), int(self.width() - self.PAD_X), int(it["y"]))
            elif kind == "chat":
                p.setFont(f_dst)
                for i, text in enumerate(it["rows"]):
                    ty = it["y"] + i * dst_lh + fm_dst.ascent()
                    p.setPen(QColor(0, 0, 0, 165))
                    p.drawText(x, ty + 1, text)
                    # 聊天区用偏冷的浅蓝白色，和上方纯白语音字幕区分开
                    p.setPen(QColor(205, 224, 255, 238))
                    p.drawText(x, ty, text)
            elif kind == "vdst_ruby":
                p.setFont(f_dst)
                for r in it["rows"]:
                    self._paint_ruby_line(
                        p, r["line"], it["y"] + r["top"], f_dst, f_ruby_dst, fm_dst, fm_rd,
                        base_a=255 if r["live"] else 228, ruby_a=215 if r["live"] else 185)
            else:  # src：日语原文带假名注音
                p.setFont(f_src)
                self._paint_ruby_line(
                    p, it["line"], it["y"], f_src, f_ruby, fm_src, fm_r,
                    base_a=205 if it["live"] else 170, ruby_a=190 if it["live"] else 150)

    def _paint_ruby_line(self, p, line, y, f_base, f_ruby, fm_b, fm_r, base_a=205, ruby_a=190):
        """逐行绘制带假名注音的文本：假名居中挂在汉字上方，其余文字同基线。"""
        has_ruby = any(seg["ruby"] for seg in line)
        top = (fm_r.ascent() + fm_r.descent() + self.GAP_RUBY) if has_ruby else 0
        base_y = float(y) + top + fm_b.ascent()
        x = float(self.PAD_X)
        for seg in line:
            w = seg["w"]
            if seg["ruby"]:
                p.setFont(f_ruby)
                rx = x + (w - seg["rw"]) / 2.0
                ry = base_y - fm_b.ascent() - self.GAP_RUBY - fm_r.descent()
                p.setPen(QColor(0, 0, 0, 150))
                p.drawText(rx, ry + 1.0, seg["ruby"])
                p.setPen(QColor(255, 255, 255, ruby_a))
                p.drawText(rx, ry, seg["ruby"])
            p.setFont(f_base)
            bx = x + (w - seg["bw"]) / 2.0
            p.setPen(QColor(0, 0, 0, 150))
            p.drawText(bx, base_y + 1.0, seg["base"])
            p.setPen(QColor(255, 255, 255, base_a))
            p.drawText(bx, base_y, seg["base"])
            x += w

    # ---------- 拖动 ----------
    def mousePressEvent(self, e):  # noqa: N802
        if self.locked:
            return
        if e.button() == Qt.LeftButton:
            self._drag_offset = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):  # noqa: N802
        if self.locked or self._drag_offset is None:
            return
        self.move(e.globalPosition().toPoint() - self._drag_offset)

    def mouseReleaseEvent(self, e):  # noqa: N802
        if self._drag_offset is not None:
            self._drag_offset = None
            self.geometry_changed.emit(self.x(), self.y(), self._width)
