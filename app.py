# -*- coding: utf-8 -*-
"""入口：python app.py（打包后为 KOEVRA.exe）"""
import json
import logging
import os
import sys
from logging.handlers import RotatingFileHandler

if not getattr(sys, "frozen", False):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

from config import APP_DIR, load_config, resource_dir
from main_window import MainWindow
from overlay import SubtitleOverlay
from signals import AppSignals
from theme import apply_theme


def setup_logging():
    """运行日志写到数据目录 valo.log（最多 2 个 512KB 文件），排查「翻译没反应」时看这里。"""
    try:
        path = os.path.join(APP_DIR, "valo.log")
        h = RotatingFileHandler(path, maxBytes=512 * 1024, backupCount=1, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        root = logging.getLogger()
        root.setLevel(logging.INFO)
        root.addHandler(h)
    except Exception:
        pass


def make_icon():
    """窗口/托盘图标：用 assets/KOEVRA.png，读不到时退回蓝底「译」字。"""
    path = os.path.join(resource_dir(), "assets", "KOEVRA.png")
    if os.path.isfile(path):
        pm = QPixmap(path)
        if not pm.isNull():
            return QIcon(pm)
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(76, 141, 255))
    p.drawRoundedRect(4, 4, 56, 56, 14, 14)
    p.setPen(QColor(255, 255, 255))
    f = QFont("Microsoft YaHei UI", 26)
    f.setBold(True)
    p.setFont(f)
    p.drawText(pm.rect(), int(Qt.AlignCenter), "译")
    p.end()
    return QIcon(pm)


def run_selftest():
    """隐藏自检：KOEVRA.exe --selftest → 结果写到数据目录 selftest.json 并退出。
    用来验证打包后的程序：界面、音频设备、假名注音、配置读写是否都正常。"""
    result = {"ok": False, "checks": {}}
    try:
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
        app = QApplication(sys.argv)
        apply_theme(app)
        icon = make_icon()
        cfg = load_config()
        result["checks"]["frozen"] = bool(getattr(sys, "frozen", False))
        result["checks"]["data_dir"] = APP_DIR
        result["checks"]["scenario"] = cfg.get("scenario")
        overlay = SubtitleOverlay(cfg)
        win = MainWindow(cfg, overlay, AppSignals(), icon)
        result["checks"]["window"] = [win.windowTitle(), win.width(), win.height()]
        result["checks"]["scene_items"] = list(getattr(win.scene_seg, "_items", []))
        result["checks"]["chat_ocr_card"] = bool(
            hasattr(win, "chk_chat_ocr") and hasattr(win, "btn_chat_region")
            and not hasattr(win, "btn_chat_key"))
        from audio_capture import list_devices
        devices = list_devices()
        result["checks"]["audio_devices"] = len(devices)
        result["checks"]["default_device"] = devices[0]["label"] if devices else ""
        from furigana import available, segments
        segs = segments("敵一人、残りわずか。")
        result["checks"]["furigana_available"] = bool(available())
        result["checks"]["furigana_sample"] = "".join(b if not r else f"{b}[{r}]" for b, r in segs)
        overlay.set_preview({"lines": ["测试字幕"], "dst": "测试", "src": "敵一人、残りわずか。"})
        app.processEvents()
        result["checks"]["overlay_size"] = [overlay.width(), overlay.height()]
        result["ok"] = True
    except Exception as e:  # noqa: BLE001
        result["error"] = f"{type(e).__name__}: {e}"
    try:
        with open(os.path.join(APP_DIR, "selftest.json"), "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    return 0 if result["ok"] else 1


def main():
    if "--selftest" in sys.argv:
        sys.exit(run_selftest())
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    setup_logging()
    app = QApplication(sys.argv)
    app.setApplicationName("KOEVRA")
    app.setQuitOnLastWindowClosed(True)
    apply_theme(app)

    icon = make_icon()
    app.setWindowIcon(icon)

    cfg = load_config()
    # 后台预热到 Gemini 的代理长连接（中翻外按住说话首次也能直接复用 TLS）
    try:
        import threading
        from ptt_translator import warmup_connection
        threading.Thread(target=warmup_connection, args=(cfg.get("proxy", ""),),
                         daemon=True, name="koevra-warm").start()
    except Exception:
        pass
    signals = AppSignals()
    overlay = SubtitleOverlay(cfg)
    win = MainWindow(cfg, overlay, signals, icon)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
