# -*- coding: utf-8 -*-
"""自绘基础控件（Card / Btn / Bar / Dot / NavItem / Badge / Segmented / AnimatedStack），
版式与动效参数对齐 Onkoku：页面切换 300ms 上滑、导航条 300ms、分段胶囊 160ms、
按钮悬停 160ms、状态点呼吸、滚轮平滑滚动。配色沿用本项目。"""
import os

from PySide6.QtCore import (
    Property, QAbstractAnimation, QEasingCurve, QEvent, QPoint, QPropertyAnimation,
    QRectF, QSize, Qt, Signal,
)
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QPushButton, QScrollArea, QStackedWidget, QWidget

from theme import (
    ACCENT, ACCENT_DISABLED, ACCENT_HOVER, ACCENT_PRESSED, BG, LAYER, LAYER_ALT,
    RADIUS, RADIUS_CTRL, STROKE, TEXT, TEXT_2, TEXT_3, TRACK, WARN, font_mono, font_ui,
)


# ---------- 动效小工具 ----------
def _lerp_color(c1, c2, t: float) -> QColor:
    t = max(0.0, min(1.0, float(t)))
    a = c1 if isinstance(c1, QColor) else QColor(c1)
    b = c2 if isinstance(c2, QColor) else QColor(c2)
    return QColor(
        int(round(a.red() + (b.red() - a.red()) * t)),
        int(round(a.green() + (b.green() - a.green()) * t)),
        int(round(a.blue() + (b.blue() - a.blue()) * t)),
        int(round(a.alpha() + (b.alpha() - a.alpha()) * t)),
    )


def _anim(target, prop: bytes, duration: int, curve=QEasingCurve.Type.OutCubic) -> QPropertyAnimation:
    a = QPropertyAnimation(target, prop, target)
    a.setDuration(duration)
    a.setEasingCurve(curve)
    return a


def _slide(anim: QPropertyAnimation, cur: float, target: float) -> None:
    """从当前值平滑过渡到目标值（可被中途打断，从半路接着走）。"""
    anim.stop()
    anim.setStartValue(float(cur))
    anim.setEndValue(float(target))
    anim.start()


class Card(QWidget):
    """圆角深色卡片容器，无描边。"""

    def __init__(self, parent: QWidget | None = None, radius: int = RADIUS, color: str | None = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._radius = radius
        self._color = QColor(color or LAYER)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._color)
        p.drawRoundedRect(QRectF(self.rect()), self._radius, self._radius)


class Btn(QPushButton):
    """三种样式自绘按钮：accent（强调）/ standard（常规，可 checkable）/ subtle（弱化）。
    悬停 / 按下 / 勾选 / 展开箭头 / 禁用切换都带短过渡。"""

    def __init__(self, text: str, kind: str = "standard", height: int = 32, padx: int = 14,
                 parent: QWidget | None = None):
        super().__init__(text, parent)
        self._kind = kind
        self._padx = padx
        self._hovered = False
        self._pressed = False
        self._open = False
        self._hover_t = 0.0
        self._press_t = 0.0
        self._check_t = 1.0 if self.isChecked() else 0.0
        self._open_t = 0.0
        self._enabled_t = 1.0 if self.isEnabled() else 0.0
        self.setFixedHeight(height)
        self.setFont(font_ui(9))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFlat(True)
        self._sync_min_width()

        self._hover_anim = _anim(self, b"hover_t", 160)
        self._press_anim = _anim(self, b"press_t", 90)
        self._check_anim = _anim(self, b"check_t", 160)
        self._open_anim = _anim(self, b"open_t", 160)
        self._enabled_anim = _anim(self, b"enabled_t", 160)
        self.toggled.connect(self._on_toggled_anim)

    # ----- 动画属性 -----
    def _get_hover_t(self) -> float:
        return self._hover_t

    def _set_hover_t(self, v: float) -> None:
        self._hover_t = float(v)
        self.update()

    hover_t = Property(float, _get_hover_t, _set_hover_t)

    def _get_press_t(self) -> float:
        return self._press_t

    def _set_press_t(self, v: float) -> None:
        self._press_t = float(v)
        self.update()

    press_t = Property(float, _get_press_t, _set_press_t)

    def _get_check_t(self) -> float:
        return self._check_t

    def _set_check_t(self, v: float) -> None:
        self._check_t = float(v)
        self.update()

    check_t = Property(float, _get_check_t, _set_check_t)

    def _get_open_t(self) -> float:
        return self._open_t

    def _set_open_t(self, v: float) -> None:
        self._open_t = float(v)
        self.update()

    open_t = Property(float, _get_open_t, _set_open_t)

    def _get_enabled_t(self) -> float:
        return self._enabled_t

    def _set_enabled_t(self, v: float) -> None:
        self._enabled_t = float(v)
        self.update()

    enabled_t = Property(float, _get_enabled_t, _set_enabled_t)

    def _on_toggled_anim(self, on: bool) -> None:
        target = 1.0 if on else 0.0
        if self.isVisible():
            _slide(self._check_anim, self._check_t, target)
        else:
            self._check_anim.stop()
            self._check_t = target
            self.update()

    def set_open(self, on: bool) -> None:
        """下拉列表展开状态：箭头翻转并高亮，收起时还原。"""
        on = bool(on)
        if on != self._open:
            self._open = on
            if self.isVisible():
                _slide(self._open_anim, self._open_t, 1.0 if on else 0.0)
            else:
                self._open_anim.stop()
                self._open_t = 1.0 if on else 0.0
                self.update()

    def changeEvent(self, e):  # noqa: N802
        super().changeEvent(e)
        if e.type() == QEvent.Type.EnabledChange and hasattr(self, "_enabled_anim"):
            target = 1.0 if self.isEnabled() else 0.0
            if self.isVisible():
                _slide(self._enabled_anim, self._enabled_t, target)
            else:
                self._enabled_anim.stop()
                self._enabled_t = target
                self.update()

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        w = fm.horizontalAdvance(self.text()) + self._padx * 2 + 10
        return QSize(max(self.height(), w), self.height())

    def _sync_min_width(self) -> None:
        fm = self.fontMetrics()
        self.setMinimumWidth(max(self.height(), fm.horizontalAdvance(self.text()) + self._padx * 2 + 6))

    def setText(self, text: str) -> None:  # noqa: N802
        super().setText(text)
        self._sync_min_width()
        self.update()

    def enterEvent(self, e):  # noqa: N802
        self._hovered = True
        _slide(self._hover_anim, self._hover_t, 1.0)
        super().enterEvent(e)

    def leaveEvent(self, e):  # noqa: N802
        self._hovered = False
        self._pressed = False
        _slide(self._hover_anim, self._hover_t, 0.0)
        _slide(self._press_anim, self._press_t, 0.0)
        super().leaveEvent(e)

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._pressed = True
            _slide(self._press_anim, self._press_t, 1.0)
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        if self._pressed:
            self._pressed = False
            _slide(self._press_anim, self._press_t, 0.0)
        super().mouseReleaseEvent(e)

    def _colors(self):
        """按当前动画进度算出 (背景色, 文字色, 边框色或 None)。"""
        kind = "standard" if self._kind == "drop" else self._kind
        if self._kind == "drop":
            ct = self._open_t
        elif self.isCheckable():
            ct = self._check_t
        else:
            ct = 0.0
        h, pr, et = self._hover_t, self._press_t, self._enabled_t

        if kind == "accent":
            bg = _lerp_color(ACCENT, ACCENT_HOVER, h)
            bg = _lerp_color(bg, ACCENT_PRESSED, pr)
            fg = QColor("#ffffff")
            bg_dis, fg_dis, border = QColor(ACCENT_DISABLED), QColor(TEXT_3), None
        elif self._kind == "subtle":
            base = QColor(LAYER_ALT)
            base.setAlpha(0)
            bg = _lerp_color(base, QColor(LAYER_ALT), max(h, pr))
            fg = _lerp_color(TEXT_2, TEXT, max(h, pr))
            bg = _lerp_color(bg, QColor("#223250"), ct)
            fg = _lerp_color(fg, QColor("#cfe0ff"), ct)
            bg_dis = QColor(LAYER_ALT)
            bg_dis.setAlpha(0)
            fg_dis, border = QColor(TEXT_3), None
        else:  # standard
            bg = _lerp_color(LAYER_ALT, QColor("#262b38"), h * (1.0 - pr))
            bg = _lerp_color(bg, QColor("#2b3040"), pr)
            bg = _lerp_color(bg, QColor("#223250"), ct)
            fg = _lerp_color(TEXT, QColor("#cfe0ff"), ct)
            border = _lerp_color(STROKE, ACCENT, ct)
            bg_dis, fg_dis = QColor(LAYER), QColor(TEXT_3)

        if et < 1.0:
            bg = _lerp_color(bg_dis, bg, et)
            fg = _lerp_color(fg_dis, fg, et)
            if border is not None and kind == "standard":
                bd = _lerp_color(STROKE, ACCENT, ct)
                border = _lerp_color(bd, border, et)
        return bg, fg, border

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        bg, fg, border = self._colors()

        rect = QRectF(self.rect())
        if border is not None:
            rect = rect.adjusted(0.5, 0.5, -0.5, -0.5)
            p.setPen(QPen(border, 1.0))
        else:
            p.setPen(Qt.PenStyle.NoPen)
        if bg is not None and bg.alpha() > 0:
            p.setBrush(bg)
            p.drawRoundedRect(rect, RADIUS_CTRL, RADIUS_CTRL)
        elif border is not None:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(rect, RADIUS_CTRL, RADIUS_CTRL)

        if self._kind == "drop":
            # 自绘下箭头，展开时旋转 180° 朝上（带 160ms 过渡）
            cx, cy = self.width() / 2.0, self.height() / 2.0
            pen = QPen(fg, 1.7)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.save()
            p.translate(cx, cy)
            p.rotate(180.0 * self._open_t)
            path = QPainterPath()
            path.moveTo(-4.5, -2.0)
            path.lineTo(0.0, 2.5)
            path.lineTo(4.5, -2.0)
            p.drawPath(path)
            p.restore()
            return

        p.setFont(self.font())
        p.setPen(fg)
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())


class Check(QWidget):
    """自绘复选框：16px 圆角方框 + 勾，深色主题下不突兀；勾选与悬停带过渡。"""

    toggled = Signal(bool)

    def __init__(self, text: str, checked: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self._text = text
        self._checked = bool(checked)
        self._hover = False
        self._hover_t = 0.0
        self._check_t = 1.0 if checked else 0.0
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        fm = QFontMetrics(font_ui(9))
        self.setFixedHeight(24)
        self.setFixedWidth(16 + 8 + fm.horizontalAdvance(text) + 6)
        self._hover_anim = _anim(self, b"hover_t", 160)
        self._check_anim = _anim(self, b"check_t", 160)

    def _get_hover_t(self) -> float:
        return self._hover_t

    def _set_hover_t(self, v: float) -> None:
        self._hover_t = float(v)
        self.update()

    hover_t = Property(float, _get_hover_t, _set_hover_t)

    def _get_check_t(self) -> float:
        return self._check_t

    def _set_check_t(self, v: float) -> None:
        self._check_t = float(v)
        self.update()

    check_t = Property(float, _get_check_t, _set_check_t)

    def isChecked(self) -> bool:  # noqa: N802
        return self._checked

    def setChecked(self, on: bool) -> None:  # noqa: N802
        on = bool(on)
        if on != self._checked:
            self._checked = on
            target = 1.0 if on else 0.0
            if self.isVisible():
                _slide(self._check_anim, self._check_t, target)
            else:
                self._check_anim.stop()
                self._check_t = target
                self.update()

    def enterEvent(self, e):  # noqa: N802
        self._hover = True
        _slide(self._hover_anim, self._hover_t, 1.0)
        super().enterEvent(e)

    def leaveEvent(self, e):  # noqa: N802
        self._hover = False
        _slide(self._hover_anim, self._hover_t, 0.0)
        super().leaveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        if not self.isEnabled():
            return
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self._checked = not self._checked
            _slide(self._check_anim, self._check_t, 1.0 if self._checked else 0.0)
            self.toggled.emit(self._checked)
        super().mouseReleaseEvent(e)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        box = QRectF(0.5, (self.height() - 16) / 2.0 + 0.5, 16, 16)
        if not self.isEnabled():
            p.setPen(QPen(QColor(STROKE), 1.0))
            p.setBrush(QColor(LAYER))
            p.drawRoundedRect(box, 4, 4)
            p.setFont(font_ui(9))
            p.setPen(QColor(TEXT_3))
            p.drawText(QRectF(24, 0, self.width() - 24, self.height()),
                       int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), self._text)
            return

        ct, ht = self._check_t, self._hover_t
        border = _lerp_color(STROKE, ACCENT, ht * (1.0 - ct))
        border = _lerp_color(border, ACCENT, ct)
        p.setPen(QPen(border, 1.0))
        p.setBrush(_lerp_color(LAYER_ALT, ACCENT, ct))
        p.drawRoundedRect(box, 4, 4)
        if ct > 0.02:
            pen = QPen(QColor(255, 255, 255, int(255 * ct)), 1.9)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            path = QPainterPath()
            path.moveTo(box.left() + 3.6, box.top() + 8.2)
            path.lineTo(box.left() + 6.8, box.top() + 11.4)
            path.lineTo(box.left() + 12.4, box.top() + 5.0)
            p.drawPath(path)

        p.setFont(font_ui(9))
        p.setPen(_lerp_color(TEXT_2, TEXT, max(ct, ht)))
        p.drawText(QRectF(24, 0, self.width() - 24, self.height()),
                   int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), self._text)


class Bar(QWidget):
    """圆头平滑补间条，0~100（线性 160ms 追赶电平，不拖沓）。"""

    def __init__(self, height: int = 4, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedHeight(height)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._progress = 0.0
        self._target = 0.0      # 上一次动画目标值（相同/接近时不重复启动动画）
        self._threshold = 0.0   # 阈值刻度（0~100，0=不显示）
        self._anim = QPropertyAnimation(self, b"progress", self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.Type.Linear)

    def _get_progress(self) -> float:
        return self._progress

    def _set_progress(self, val: float) -> None:
        self._progress = max(0.0, min(100.0, float(val)))
        self.update()

    progress = Property(float, _get_progress, _set_progress)

    def set(self, value: float) -> None:  # noqa: A003
        target = max(0.0, min(100.0, float(value)))
        # 电平以 10Hz 回调，稳定时目标几乎不变；避免每次都重启 160ms 动画
        if abs(target - self._target) < 0.5:
            return
        self._target = target
        self._anim.stop()
        self._anim.setStartValue(self._progress)
        self._anim.setEndValue(target)
        self._anim.start()

    def set_threshold(self, value: float) -> None:
        """在条上画一条竖直刻度标记（0 表示不画）；用于显示噪声门限位置。"""
        self._threshold = max(0.0, min(100.0, float(value or 0)))
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        w, h = float(self.width()), float(self.height())
        r = h / 2.0
        p.setBrush(QColor(TRACK))
        p.drawRoundedRect(QRectF(0.0, 0.0, w, h), r, r)
        if self._progress > 0.0 and w > 0.0:
            fill_w = max(h, w * (self._progress / 100.0))
            if fill_w < h:
                fill_w = h
            path = QPainterPath()
            path.addRoundedRect(QRectF(0.0, 0.0, w, h), r, r)
            p.save()
            p.setClipPath(path)
            p.setBrush(QColor(ACCENT))
            p.drawRect(QRectF(0.0, 0.0, min(fill_w, w), h))
            p.restore()
        if self._threshold > 0.0 and w > 0.0:
            x = w * (self._threshold / 100.0)
            x = max(1.0, min(w - 1.0, x))
            p.setBrush(QColor(WARN))
            p.drawRoundedRect(QRectF(x - 1.0, 0.0, 2.0, h), 1.0, 1.0)


class Dot(QWidget):
    """8px 状态圆点；set_pulse(True) 时做呼吸闪烁（连接中 / 已连接）。"""

    def __init__(self, color: str = TEXT_3, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(8, 8)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._color = QColor(color)
        self._pulse = 0.0
        self._pulsing = False
        self._pulse_anim = QPropertyAnimation(self, b"pulse", self)
        self._pulse_anim.setDuration(1600)
        self._pulse_anim.setLoopCount(-1)
        self._pulse_anim.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._pulse_anim.setKeyValues([(0.0, 0.0), (0.5, 1.0), (1.0, 0.0)])

    def _get_pulse(self) -> float:
        return self._pulse

    def _set_pulse(self, v: float) -> None:
        self._pulse = max(0.0, min(1.0, float(v)))
        self.update()

    pulse = Property(float, _get_pulse, _set_pulse)

    def set_color(self, color: str) -> None:
        c = QColor(color)
        if c != self._color:
            self._color = c
            self.update()

    def set_pulse(self, on: bool) -> None:
        on = bool(on)
        if on == self._pulsing:
            return
        self._pulsing = on
        if on:
            if self.isVisible():
                self._pulse_anim.start()
        else:
            self._pulse_anim.stop()
            self._pulse = 0.0
            self.update()

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        if self._pulsing and self._pulse_anim.state() != QAbstractAnimation.State.Running:
            self._pulse_anim.start()

    def hideEvent(self, e):  # noqa: N802
        super().hideEvent(e)
        if self._pulse_anim.state() == QAbstractAnimation.State.Running:
            self._pulse_anim.stop()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        c = QColor(self._color)
        c.setAlphaF(max(0.22, 1.0 - 0.72 * self._pulse))
        p.setBrush(c)
        p.drawEllipse(QRectF(0, 0, 8, 8))


class Badge(QWidget):
    """卡片角标：小圆角方块 + 等宽字（KEY / AUD / 01）。"""

    def __init__(self, text: str, size: int = 30, parent: QWidget | None = None):
        super().__init__(parent)
        self._text = text
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(LAYER_ALT))
        p.drawRoundedRect(QRectF(self.rect()), 7, 7)
        p.setFont(font_mono(7, bold=True, letter_spacing=0.5))
        p.setPen(QColor(ACCENT))
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._text)


class BrandMark(QWidget):
    """左上角品牌图标：优先画 assets/KOEVRA.png，缺失时退回蓝底「译」字。"""

    _pixmap = None
    _tried = False

    def __init__(self, size: int = 28, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    @classmethod
    def _load(cls):
        if not cls._tried:
            cls._tried = True
            try:
                from PySide6.QtGui import QPixmap

                from config import resource_dir
                path = os.path.join(resource_dir(), "assets", "KOEVRA.png")
                pm = QPixmap(path)
                cls._pixmap = pm if not pm.isNull() else None
            except Exception:
                cls._pixmap = None
        return cls._pixmap

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pm = self._load()
        if pm is not None:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            p.drawPixmap(self.rect(), pm)
            return
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(ACCENT))
        p.drawRoundedRect(QRectF(self.rect()), 8, 8)
        p.setPen(QColor("#ffffff"))
        p.setFont(font_ui(12, bold=True))
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "译")


class NavItem(QWidget):
    """侧边栏导航项：编号 + 标题；选中态左侧强调条升起、底色与文字色 300ms 过渡，悬停 200ms。"""

    clicked = Signal(int)

    def __init__(self, index: int, num: str, label: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._index = index
        self._num = num
        self._label = label
        self._active = False
        self._hover = False
        self._bar_h = 0.0
        self._select_t = 0.0
        self._hover_t = 0.0
        self.setFixedHeight(40)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._bar_anim = _anim(self, b"bar_height", 300)
        self._select_anim = _anim(self, b"select_progress", 300)
        self._hover_anim = _anim(self, b"hover_progress", 200)

    def _get_bar_h(self) -> float:
        return self._bar_h

    def _set_bar_h(self, v: float) -> None:
        self._bar_h = float(v)
        self.update()

    bar_height = Property(float, _get_bar_h, _set_bar_h)

    def _get_select_t(self) -> float:
        return self._select_t

    def _set_select_t(self, v: float) -> None:
        self._select_t = float(v)
        self.update()

    select_progress = Property(float, _get_select_t, _set_select_t)

    def _get_hover_t(self) -> float:
        return self._hover_t

    def _set_hover_t(self, v: float) -> None:
        self._hover_t = float(v)
        self.update()

    hover_progress = Property(float, _get_hover_t, _set_hover_t)

    def set_active(self, active: bool) -> None:
        if active == self._active:
            return
        self._active = active
        target_bar = float(max(0.0, self.height() - 20)) if active else 0.0
        target_sel = 1.0 if active else 0.0
        if self.isVisible():
            _slide(self._bar_anim, self._bar_h, target_bar)
            _slide(self._select_anim, self._select_t, target_sel)
        else:
            self._bar_anim.stop()
            self._select_anim.stop()
            self._bar_h = target_bar
            self._select_t = target_sel
            self.update()

    def enterEvent(self, e):  # noqa: N802
        self._hover = True
        _slide(self._hover_anim, self._hover_t, 1.0)
        super().enterEvent(e)

    def leaveEvent(self, e):  # noqa: N802
        self._hover = False
        _slide(self._hover_anim, self._hover_t, 0.0)
        super().leaveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit(self._index)
        super().mouseReleaseEvent(e)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        sel, hov, bh = self._select_t, self._hover_t, self._bar_h

        p.setPen(Qt.PenStyle.NoPen)
        hov_a = hov * (1.0 - 0.6 * sel)
        if hov_a > 0.01:
            c = QColor("#151821")
            c.setAlphaF(max(0.0, min(1.0, hov_a)))
            p.setBrush(c)
            p.drawRoundedRect(QRectF(0.0, 0.0, w, h), 8, 8)
        if sel > 0.01:
            c = QColor(LAYER)
            c.setAlphaF(sel)
            p.setBrush(c)
            p.drawRoundedRect(QRectF(0.0, 0.0, w, h), 8, 8)
        if bh > 0.2:
            p.setBrush(QColor(ACCENT))
            p.drawRoundedRect(QRectF(0.0, (h - bh) / 2.0, 3.0, bh), 1.5, 1.5)

        p.setFont(font_mono(8, letter_spacing=1.0))
        p.setPen(_lerp_color(TEXT_3, ACCENT, sel))
        p.drawText(QRectF(14, 0, 26, h), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), self._num)

        p.setFont(font_ui(10, bold=self._active))
        p.setPen(_lerp_color(TEXT_2, TEXT, sel))
        p.drawText(QRectF(42, 0, self.width() - 48, h),
                   int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), self._label)


class Segmented(QWidget):
    """分段选择器：圆角容器内并排若干选项，选中胶囊 160ms 平滑滑动。"""

    changed = Signal(int)

    def __init__(self, items, index: int = 0, height: int = 30, parent: QWidget | None = None):
        super().__init__(parent)
        self._items = list(items)
        self._index = max(0, min(len(self._items) - 1, int(index)))
        self._pos = float(self._index)
        self._hover = -1
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        fm = QFontMetrics(font_ui(9))
        self._widths = [float(fm.horizontalAdvance(t) + 26) for t in self._items]
        self._xs = []
        x = 3.0
        for w in self._widths:
            self._xs.append(x)
            x += w
        self.setFixedSize(int(sum(self._widths)) + 6, height)
        self._anim = _anim(self, b"slider_pos", 160)

    def _get_slider_pos(self) -> float:
        return self._pos

    def _set_slider_pos(self, v: float) -> None:
        self._pos = float(v)
        self.update()

    slider_pos = Property(float, _get_slider_pos, _set_slider_pos)

    def currentIndex(self) -> int:  # noqa: N802
        return self._index

    def _move_pill_to(self, i: int) -> None:
        if self.isVisible():
            _slide(self._anim, self._pos, float(i))
        else:
            self._anim.stop()
            self._pos = float(i)
            self.update()

    def setCurrentIndex(self, i: int) -> None:  # noqa: N802
        if 0 <= i < len(self._items) and i != self._index:
            self._index = i
            self._move_pill_to(i)

    def _index_at(self, x: float) -> int:
        for i, (sx, w) in enumerate(zip(self._xs, self._widths)):
            if sx <= x < sx + w:
                return i
        return -1

    def mouseMoveEvent(self, e):  # noqa: N802
        if not self.isEnabled():
            return
        i = self._index_at(e.position().x())
        if i != self._hover:
            self._hover = i
            self.update()
        super().mouseMoveEvent(e)

    def leaveEvent(self, e):  # noqa: N802
        self._hover = -1
        self.update()
        super().leaveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        if not self.isEnabled():
            return
        if e.button() == Qt.MouseButton.LeftButton:
            i = self._index_at(e.position().x())
            if i >= 0 and i != self._index:
                self._index = i
                self._move_pill_to(i)
                self.changed.emit(i)
        super().mouseReleaseEvent(e)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        enabled = self.isEnabled()
        r = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        p.setPen(QPen(QColor(STROKE), 1.0))
        p.setBrush(QColor(LAYER_ALT if enabled else LAYER))
        p.drawRoundedRect(r, 8, 8)

        n = len(self._items)
        pos = max(0.0, min(float(n - 1), self._pos))
        i0 = int(pos)
        i1 = min(n - 1, i0 + 1)
        frac = pos - i0
        pill_x = self._xs[i0] + (self._xs[i1] - self._xs[i0]) * frac
        pill_w = self._widths[i0] + (self._widths[i1] - self._widths[i0]) * frac
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#263a5e" if enabled else "#1c2029"))
        p.drawRoundedRect(QRectF(pill_x, 3.0, pill_w, self.height() - 6.0), 6, 6)

        for i, (t, w, x) in enumerate(zip(self._items, self._widths, self._xs)):
            sel = i == self._index
            p.setFont(font_ui(9, bold=sel))
            if not enabled:
                col = QColor(TEXT_3)
            elif sel:
                col = QColor("#cfe0ff")
            else:
                col = QColor(TEXT if i == self._hover else TEXT_2)
            p.setPen(col)
            p.drawText(QRectF(x, 0.0, w, self.height()), Qt.AlignmentFlag.AlignCenter, t)


class _SlideVeil(QWidget):
    """切页动画的轻量图层：只贴旧页/新页各一张截图，每帧只做位图拷贝，
    不再移动真实页面触发整页重绘（翻译中主窗口持续刷新时也不会掉帧）。"""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self._old = None
        self._new = None
        self._offset = 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

    def set_frames(self, old_pix, new_pix) -> None:
        self._old = old_pix
        self._new = new_pix

    def _get_offset(self) -> float:
        return self._offset

    def _set_offset(self, v) -> None:
        self._offset = float(v)
        self.update()

    offset = Property(float, _get_offset, _set_offset)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(BG))
        if self._old is not None and not self._old.isNull():
            p.drawPixmap(0, 0, self._old)
        if self._new is not None and not self._new.isNull():
            p.drawPixmap(0, int(round(self._offset)), self._new)


class AnimatedStack(QStackedWidget):
    """带进场动画的页面栈（照 Onkoku anim.py）：新页从下方 88px 上滑归位，
    300ms OutCubic；不加淡入（自绘控件套透明度会发虚）。接口与 QStackedWidget 一致。

    动画期间用 `_SlideVeil` 贴两张截图滑动、并暂停真实新页的更新，
    所以页面再复杂、后台刷新再频繁，切页也只是位图合成。"""

    SLIDE_OFFSET = 88
    SLIDE_DURATION = 300

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._animation: QPropertyAnimation | None = None
        self._anim_target: QWidget | None = None
        self._veil: _SlideVeil | None = None

    def _grab(self, widget):
        if widget is None:
            return None
        try:
            pm = widget.grab()
            return None if pm.isNull() else pm
        except Exception:  # noqa: BLE001
            return None

    def slide_to(self, index: int, animate: bool = True) -> None:
        if index < 0 or index >= self.count():
            return
        if index == self.currentIndex() and self._animation is None:
            return
        self._stop_animation()
        w, h = self.width(), self.height()
        old = self.currentWidget()
        if not animate or w < 4 or h < 4:
            super().setCurrentIndex(index)
            widget = self.currentWidget()
            if widget is not None:
                widget.move(0, 0)
            return
        # 切页前抓旧页（切走后旧页会被隐藏）
        old_pix = self._grab(old)
        super().setCurrentIndex(index)
        target = self.currentWidget()
        if target is None:
            return
        target.setGeometry(0, 0, w, h)
        try:
            target.ensurePolished()
            lay = target.layout()
            if lay is not None:
                lay.activate()
        except Exception:  # noqa: BLE001
            pass
        new_pix = self._grab(target)
        if old_pix is None and new_pix is None:
            target.move(0, 0)
            return
        veil = self._veil
        if veil is None:
            veil = _SlideVeil(self)
            self._veil = veil
        veil.setGeometry(0, 0, w, h)
        veil.set_frames(old_pix, new_pix)
        veil.offset = float(self.SLIDE_OFFSET)
        veil.show()
        veil.raise_()
        # 动画期间真实新页被不透明截图盖住，暂停它的重绘（内容有变化会在结束后补画）
        target.setUpdatesEnabled(False)
        self._anim_target = target
        anim = QPropertyAnimation(veil, b"offset", self)
        anim.setDuration(self.SLIDE_DURATION)
        anim.setStartValue(float(self.SLIDE_OFFSET))
        anim.setEndValue(0.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(self._finish_animation)
        self._animation = anim
        anim.start()

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802
        """外部直接调用时不带动画，保持 Qt 原有语义。"""
        self._stop_animation()
        super().setCurrentIndex(index)
        widget = self.currentWidget()
        if widget is not None:
            widget.move(0, 0)
            if not widget.updatesEnabled():
                widget.setUpdatesEnabled(True)
            widget.update()

    def _finish_animation(self) -> None:
        self._animation = None
        veil = self._veil
        if veil is not None:
            veil.hide()
        target = self._anim_target
        self._anim_target = None
        if target is not None:
            try:
                target.move(0, 0)
                target.setUpdatesEnabled(True)
                target.update()
            except RuntimeError:
                pass

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._animation is not None:
            self._stop_animation()

    def _stop_animation(self) -> None:
        anim = self._animation
        if anim is None:
            return
        try:
            anim.stop()
        except RuntimeError:
            pass
        self._finish_animation()


class SmoothScrollArea(QScrollArea):
    """滚轮平滑滚动：把滚动条值做成 180ms OutCubic 补间，长页面滚起来不生硬。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._anim = QPropertyAnimation(self.verticalScrollBar(), b"value", self)
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def wheelEvent(self, e):  # noqa: N802
        dy = e.angleDelta().y()
        sb = self.verticalScrollBar()
        if dy == 0 or sb.maximum() <= 0:
            return super().wheelEvent(e)
        base = sb.value()
        if self._anim.state() == QAbstractAnimation.State.Running:
            try:
                base = int(self._anim.endValue())
            except (TypeError, ValueError):
                base = sb.value()
        step = max(60, int(sb.pageStep() * 0.14))
        target = max(sb.minimum(), min(sb.maximum(), base - int(dy / 120.0 * step)))
        self._anim.stop()
        self._anim.setStartValue(sb.value())
        self._anim.setEndValue(target)
        self._anim.start()
        e.accept()
