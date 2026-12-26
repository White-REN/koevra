# -*- coding: utf-8 -*-
"""主控制窗口：Onkoku 风格的侧边栏 + 工作台布局，配色沿用原方案。"""
import collections
import csv
import html
import json
import logging
import os
import queue
import time
from datetime import datetime, timedelta

from PySide6.QtCore import QBuffer, QEvent, QIODevice, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QGuiApplication, QImage
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QSlider,
    QSystemTrayIcon, QTextBrowser, QVBoxLayout, QWidget,
)

from audio_capture import AudioCapture, TeamMonitor, is_team_voice_key, list_devices, list_inputs, reset_shared_pyaudio
import chat_ocr
from chat_ocr import ChatOcrThread, RegionSelector
from config import (
    APP_DIR, DEFAULT_PROMPTS, FINALIZER_PROMPTS, SCENES, STYLE_DEFAULTS, STYLE_TARGETS,
    VOICE_LANGS, save_config,
)
import hotkey
from gemini_live import GeminiLiveClient
from overlay import SubtitleOverlay
from ptt_translator import PttTranslator
from signals import AppSignals
from subtitle import SubtitleBuffer, tidy_japanese
from sub_finalizer import (FINALIZER_SUFFIX, AudioFanout, SentenceFinalizer, TranscribeLiveClient,
                           sanitize_translation)
from theme import (
    ACCENT, DANGER, OK, PAGE_PAD, SIDEBAR_W, STROKE_SOFT, TEXT,
    TEXT_2, TEXT_3, WARN, font_mono, font_ui,
)
from ui_widgets import (
    AnimatedStack, Badge, Bar, BrandMark, Btn, Card, Check, Dot, NavItem, Segmented, SmoothScrollArea,
)
import valorant_terms

log = logging.getLogger("valo")

PREVIEW = {
    "kind": "sub",
    "lines": ["A点有两个敌人，正在下包。", "我从B主道绕过去，掩护我。"],
    "dst": "一个敌人，残血。",
    "src": "敵一人、残りわずか。",
}
PREVIEW_VOICE = {
    "kind": "voice",
    "lines": ["Aサイトに敵が二人、スパイク設置中。", "Bメインから回り込む、援護して。"],
    "dst": "敵一人、残りわずか。",
    "src": "一个敌人，残血。",
}

NAV = [("01", "实时翻译"), ("02", "外语→中文"), ("03", "中文→外语"), ("04", "字幕记录"), ("05", "设置")]
PAGE_HISTORY = 3
PAGE_SETTINGS = 4

HISTORY_PATH = os.path.join(APP_DIR, "history.jsonl")   # 字幕记录存档（JSON Lines）
HISTORY_DAYS_OPTIONS = [1, 3, 7, 14, 30]                # 保留天数可选档位（默认 7）
HISTORY_DISPLAY_LIMIT = 300                             # 页面最多渲染最近多少条

_STATUS = {
    # kind: (圆点色, 状态标签, 侧栏状态字, 侧栏状态色)
    "idle": (TEXT_3, "IDLE", "READY", TEXT_2),
    "connecting": (WARN, "CONNECTING", "SYNC", WARN),
    "ready": (OK, "LIVE", "LIVE", OK),
    "reconnecting": (WARN, "RECONNECTING", "SYNC", WARN),
    "error": (DANGER, "ERROR", "ERROR", DANGER),
    "stopped": (TEXT_3, "IDLE", "READY", TEXT_2),
}


class MainWindow(QMainWindow):
    ptt_done = Signal(int, str, str, bool, str)   # 按住说话：seq、中文原文、译文、是否成功、错误
    ptt_stream_final = Signal(str)                # 按住说话：流式转写 FINAL 原文片段
    ptt_stream_interim = Signal(str)              # 按住说话：流式转写临时结果（只更新活跃时间）
    chat_ocr_done = Signal(int, object, str)      # 聊天框识别：seq、messages 或 None、错误

    def __init__(self, cfg, overlay, signals, icon):
        super().__init__()
        self.ptt_done.connect(self._on_ptt_result)
        self.ptt_stream_final.connect(self._on_ptt_stream_final)
        self.ptt_stream_interim.connect(self._on_ptt_stream_interim)
        self.chat_ocr_done.connect(self._on_chat_ocr_done)
        self.cfg = cfg
        self.overlay = overlay                      # 外翻中悬浮窗（中文字幕）
        self.overlay_v = SubtitleOverlay(cfg, "voice")   # 中翻外悬浮窗（外语译文），独立窗口
        self._preview_overlay = None
        self.sig = signals
        self.icon = icon

        self.audio_q = None
        self.capture = None
        self._team_monitor = None   # 队麦模式：把虚拟设备里的队友原声回放到默认耳机
        # 外翻中「整句重译」层（三路：实时预览 + 专用转写定稿 + 文本模型整句重译替换）
        self._asr_client = None
        self._finalizer = None
        self._asr_q = None
        self._audio_fanout = None
        self._finalizer_active = False
        self._sub_entries = []      # [{seq, src, live, final, status, t0}]，供悬浮窗显示
        self._sub_live_cur = ""     # 还没被 ASR FINAL 收编的实时译文（显示为临时行）
        self._sub_final_seq = 0
        self._sub_done_count = 0    # 本次会话已出最终稿（含失败回退）的句数
        # 聊天框识别：区域变化检测 + 视觉 OCR/翻译，结果显示在字幕流里（前缀 [聊天]）
        self._chat_selector = None
        self._chat_key_down = False
        self._capturing_chat_key = False
        self._chat_busy = False
        self._chat_seq = 0
        self._chat_baseline = None
        self._chat_dirty_sig = None
        self._chat_dirty_since = 0.0
        self._chat_last_call = 0.0
        self._chat_seen = collections.deque(maxlen=100)
        self._chat_lines = []
        self.client = None
        self.running = False          # 字幕方向（外语 → 中文）是否在跑
        self.voice_running = False    # 语音输入方向（中文 → 外语）是否在跑
        self._sub_state = ("idle", "未开始")
        self._voice_state = ("idle", "未开始")
        styles = cfg.get("styles") if isinstance(cfg.get("styles"), dict) else {}
        self.buf = SubtitleBuffer((styles.get("sub") or {}).get("max_lines", cfg.get("max_lines", 3)))
        self.voice_buf = SubtitleBuffer((styles.get("voice") or {}).get("max_lines", cfg.get("max_lines", 3)))   # 语音输入方向：译文=外语（大字），原文=中文（小字）
        self._previewing = False
        self._last_level = 0.0
        self._glossary_cache = None
        self._glossary_src = None
        self._session_t0 = None
        self._popup_map = {}   # popup view -> (combo, btn, kind)
        self._popup_seen = {}  # kind -> 最近一次看到列表处于展开状态的时间
        self._sess_sig = None  # 本次会话专用的信号桥，旧会话的迟到事件会被忽略
        self._last_capture_restart = 0.0
        self._capture_restart_times = []
        # 语音输入（说中文 → 外语译文显示在屏幕上）
        self._voice_client = None
        self._voice_sig = None
        self._voice_capture = None
        self.voice_q = None
        self._voice_t0 = None
        self._last_voice_capture_restart = 0.0
        self._voice_capture_restart_times = []
        self._voice_lang_segs = []    # 首页与 03 页的「译成」分段控件（同步）
        self._voice_mic_combos = []   # 首页与 03 页的麦克风下拉框（同步）
        self._voice_mic_notes = []
        self._scene_segs = []         # 首页与 02 页的「使用场景」分段控件（同步）
        self._device_combos = []      # 首页与 02 页的音频来源下拉框（同步）
        self._last_voice_level = 0.0
        # 中文→外语 按住说话（PTT）：连接/麦克风常驻，按住触发键才发送音频，松开复制外语到剪贴板
        self._ptt_down = False
        self._ptt_sending = False
        self._ptt_tail_until = 0.0   # 松开后继续采集/发送尾音的截止时间，避免吞掉最后一个音节
        self._ptt_was_down = False
        self._ptt_pending = False
        self._ptt_got_output = False
        self._ptt_got_target = False
        self._ptt_release_at = 0.0
        self._ptt_last_output_at = 0.0
        self._ptt_last_target_at = 0.0
        self._ptt_seq = 0              # 每次按下递增；旧请求回调按 seq 丢弃
        self._ptt_job = None           # 当前 PttTranslator 线程
        self._capturing_ptt = False
        # 按住期间流式转写（gemini-transcribe-live-1）；超时/失败回退离线整段管线
        self._ptt_stream = None        # PttStreamTranscriber
        self._ptt_stream_q = None      # 音频块 → 流式转写
        self._ptt_rec_q = None         # 音频块 → 本地录音（离线兜底）
        self._ptt_stream_finals = []   # 本次按下累计的 FINAL 片段
        self._ptt_stream_last_final_at = 0.0
        self._ptt_stream_last_activity_at = 0.0
        self._ptt_stream_final_after_release = False
        self._ptt_stream_release_at = 0.0
        self._ptt_stream_done = False
        # 字幕记录（04 页）：内存里保存最近的记录，同时追加写 history.jsonl
        self._history = []
        self._history_dirty = True
        self._hist_dir = "sub"        # 04 页当前查看的方向：sub 外翻中 / voice 中翻外
        self._history_load()
        self.buf.on_final = self._on_sub_line_final
        self.voice_buf.on_final = self._on_voice_line_final

        self.setWindowTitle("KOEVRA")
        self.setWindowIcon(icon)
        self.resize(1000, 720)
        self.setMinimumSize(940, 680)

        self._build_ui()
        self._load_to_ui()
        self._connect_signals()

        self.timer = QTimer(self)
        self.timer.setInterval(120)
        self.timer.timeout.connect(self._tick)

        # 按住说话：Raw Input 后台监听 + 轮询兜底，松开后等译文收尾再写剪贴板
        self._ptt_timer = QTimer(self)
        self._ptt_timer.setInterval(25)
        self._ptt_timer.timeout.connect(self._poll_ptt_key)
        self._ptt_finish_timer = QTimer(self)
        self._ptt_finish_timer.setInterval(80)
        self._ptt_finish_timer.timeout.connect(self._check_ptt_finish)
        # 松开尾音窗口结束后再等 120ms 收齐采集线程最后一块音频，再提交转写
        self._ptt_collect_timer = QTimer(self)
        self._ptt_collect_timer.setSingleShot(True)
        self._ptt_collect_timer.setInterval(70)
        self._ptt_collect_timer.timeout.connect(self._ptt_send_recorded)
        self._ptt_status_timer = QTimer(self)
        self._ptt_status_timer.setSingleShot(True)
        self._ptt_status_timer.setInterval(1800)
        self._ptt_status_timer.timeout.connect(self._restore_voice_status)
        # 流式转写：松开尾音结束后每 100ms 补一块静音，让 VAD 在 300ms 后收句
        self._ptt_silence_timer = QTimer(self)
        self._ptt_silence_timer.setInterval(100)
        self._ptt_silence_timer.timeout.connect(self._ptt_silence_tick)

        # 字幕记录页在显示时收到新记录：合并 400ms 再刷新列表，避免每句都重建
        self._hist_refresh_timer = QTimer(self)
        self._hist_refresh_timer.setSingleShot(True)
        self._hist_refresh_timer.setInterval(400)
        self._hist_refresh_timer.timeout.connect(self._refresh_history_if_visible)

        # 轮询下拉列表实际可见性：箭头方向与真实展开状态保持一致
        self._popup_timer = QTimer(self)
        self._popup_timer.setInterval(100)
        self._popup_timer.timeout.connect(self._sync_popup_state)
        self._popup_timer.start()

        # 聊天框识别：常驻热键轮询（按住热键 → 出现遮罩开始框选）+ 运行期区域变化轮询
        self._chat_key_timer = QTimer(self)
        self._chat_key_timer.setInterval(45)
        self._chat_key_timer.timeout.connect(self._poll_chat_hotkey)
        self._chat_key_timer.start()
        self._chat_poll_timer = QTimer(self)
        self._chat_poll_timer.setInterval(400)
        self._chat_poll_timer.timeout.connect(self._chat_poll)

        # 全局触发键：Raw Input 后台监听（游戏在前台也能收到按下/松开），GetAsyncKeyState 轮询兜底
        self._raw_input_ok = hotkey.start_listener()
        log.info("hotkey listener: raw_input=%s elevated=%s", self._raw_input_ok, hotkey.is_elevated())

        self._build_tray()
        self._set_status("idle", "未开始")
        self._set_running_ui(False)

    # ================= 顶部：侧边栏 / 页面骨架 =================
    def _build_ui(self):
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)

        h.addWidget(self._build_sidebar())

        content = QWidget()
        content.setObjectName("content")
        cv = QVBoxLayout(content)
        cv.setContentsMargins(PAGE_PAD, 22, PAGE_PAD, 12)
        cv.setSpacing(12)

        self.stack = AnimatedStack()
        self.stack.addWidget(self._page_live())
        self.stack.addWidget(self._page_to_zh())
        self.stack.addWidget(self._page_to_foreign())
        self.stack.addWidget(self._page_history())
        self.stack.addWidget(self._page_settings())
        cv.addWidget(self.stack, 1)
        cv.addWidget(self._build_footer())
        h.addWidget(content, 1)

    def _build_sidebar(self):
        side = QWidget()
        side.setObjectName("sidebar")
        side.setFixedWidth(SIDEBAR_W)
        v = QVBoxLayout(side)
        v.setContentsMargins(14, 18, 14, 14)
        v.setSpacing(4)

        brand = QHBoxLayout()
        brand.setSpacing(10)
        brand.addWidget(BrandMark(28))
        bcol = QVBoxLayout()
        bcol.setSpacing(0)
        name = QLabel("KOEVRA")
        name.setFont(font_ui(12, bold=True))
        name.setStyleSheet(f"color: {TEXT};")
        sub = QLabel("LIVE TRANSLATE")
        sub.setFont(font_mono(7, letter_spacing=1.0))
        sub.setStyleSheet(f"color: {TEXT_3};")
        bcol.addWidget(name)
        bcol.addWidget(sub)
        brand.addLayout(bcol)
        brand.addStretch(1)
        v.addLayout(brand)
        v.addSpacing(22)

        self.nav_items = []
        for i, (num, label) in enumerate(NAV):
            item = NavItem(i, num, label)
            item.clicked.connect(self._on_nav)
            self.nav_items.append(item)
            v.addWidget(item)
        self.nav_items[0].set_active(True)

        v.addStretch(1)

        srow = QHBoxLayout()
        srow.setSpacing(7)
        self.side_dot = Dot(TEXT_3)
        self.side_state = QLabel("READY")
        self.side_state.setFont(font_mono(8, letter_spacing=1.0))
        self.side_state.setStyleSheet(f"color: {TEXT_2};")
        srow.addWidget(self.side_dot)
        srow.addWidget(self.side_state)
        srow.addStretch(1)
        v.addLayout(srow)
        ver = QLabel("v1.2.0 · GEMINI LIVE")
        ver.setFont(font_mono(7, letter_spacing=0.5))
        ver.setStyleSheet(f"color: {TEXT_3};")
        v.addWidget(ver)
        return side

    def _build_footer(self):
        foot = QWidget()
        h = QHBoxLayout(foot)
        h.setContentsMargins(0, 0, 0, 0)
        left = QLabel("© 2026 REN · DeepSeek-V4.1-Flash")
        left.setFont(font_mono(7, letter_spacing=0.5))
        left.setStyleSheet(f"color: {TEXT_3};")
        right = QLabel("CONFIG · config.json")
        right.setFont(font_mono(7, letter_spacing=0.5))
        right.setStyleSheet(f"color: {TEXT_3};")
        h.addWidget(left)
        h.addStretch(1)
        h.addWidget(right)
        return foot

    def _page_header(self, eyebrow, title, sub):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(3)
        eb = QLabel(eyebrow)
        eb.setFont(font_mono(8, letter_spacing=1.2))
        eb.setStyleSheet(f"color: {TEXT_3};")
        t = QLabel(title)
        t.setFont(font_ui(17, bold=True))
        t.setStyleSheet(f"color: {TEXT};")
        s = QLabel(sub)
        s.setFont(font_ui(9))
        s.setStyleSheet(f"color: {TEXT_2};")
        v.addWidget(eb)
        v.addWidget(t)
        v.addWidget(s)
        return w

    def _divider(self):
        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {STROKE_SOFT}; border: none;")
        return line

    def _row(self, title, hint="", widgets=None):
        w = QWidget()
        w.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 9, 0, 9)
        h.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(2)
        t = QLabel(title)
        t.setFont(font_ui(10))
        t.setStyleSheet(f"color: {TEXT};")
        left.addWidget(t)
        if hint:
            hl = QLabel(hint)
            hl.setFont(font_ui(9))
            hl.setStyleSheet(f"color: {TEXT_2};")
            hl.setWordWrap(True)
            left.addWidget(hl)
        h.addLayout(left, 1)
        for wd in (widgets or []):
            h.addWidget(wd, 0, Qt.AlignmentFlag.AlignVCenter)
        return w

    # ================= 页面 01：实时翻译 =================
    def _page_live(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(16)
        v.addWidget(self._page_header(
            "WORKBENCH / 01", "实时翻译",
            "语音实时翻成中文字幕，自动识别语种；游戏报点、直播、视频字幕三种场景可切。"))

        # ---- 一键开翻 ----
        hero = Card()
        hv = QVBoxLayout(hero)
        hv.setContentsMargins(20, 18, 20, 14)
        hv.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(12)
        left = QVBoxLayout()
        left.setSpacing(3)
        t = QLabel("一键开翻")
        t.setFont(font_ui(13, bold=True))
        t.setStyleSheet(f"color: {TEXT};")
        d = QLabel("选好音频来源和 API Key，点右边按钮开始；翻译中可随时停止。")
        d.setFont(font_ui(9))
        d.setStyleSheet(f"color: {TEXT_2};")
        left.addWidget(t)
        left.addWidget(d)
        top.addLayout(left, 1)
        self.btn_stop = Btn("停止", "standard", height=36, padx=16)
        self.btn_start = Btn("开始翻译", "accent", height=36, padx=20)
        top.addWidget(self.btn_stop)
        top.addWidget(self.btn_start)
        hv.addLayout(top)
        hv.addWidget(self._divider())

        bot = QHBoxLayout()
        bot.setSpacing(8)
        self.status_dot = Dot(TEXT_3)
        self.status_label = QLabel("未开始")
        self.status_label.setFont(font_ui(9))
        self.status_label.setStyleSheet(f"color: {TEXT_2};")
        self.state_tag = QLabel("IDLE")
        self.state_tag.setFont(font_mono(8, letter_spacing=1.0))
        self.state_tag.setStyleSheet(f"color: {TEXT_3};")
        self.latency_label = QLabel("")
        self.latency_label.setFont(font_mono(8))
        self.latency_label.setStyleSheet(f"color: {TEXT_2};")
        self.latency_label.setToolTip("到 Gemini 服务器的网络往返延迟（WebSocket ping）")
        self.latency_label.setVisible(False)
        bot.addWidget(self.status_dot)
        bot.addWidget(self.status_label, 1)
        bot.addWidget(self.latency_label)
        bot.addSpacing(4)
        bot.addWidget(self.state_tag)
        hv.addLayout(bot)
        v.addWidget(hero)

        # ---- 两张并排卡片：音频来源（左）/ 语音输入（右，留给 中文→日语 译音）----
        grid = QHBoxLayout()
        grid.setSpacing(16)
        grid.addWidget(self._card_device(), 1)
        grid.addWidget(self._card_voice(), 1)
        v.addLayout(grid)

        # ---- 底部两张状态卡 ----
        grid2 = QHBoxLayout()
        grid2.setSpacing(16)
        grid2.addWidget(self._card_level(), 1)
        grid2.addWidget(self._card_session(), 1)
        v.addLayout(grid2)
        v.addStretch(1)
        return page

    def _card_head(self, badge_text, title, sub):
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(Badge(badge_text))
        col = QVBoxLayout()
        col.setSpacing(1)
        t = QLabel(title)
        t.setFont(font_ui(12, bold=True))
        t.setStyleSheet(f"color: {TEXT};")
        s = QLabel(sub)
        s.setFont(font_mono(7, letter_spacing=1.0))
        s.setStyleSheet(f"color: {TEXT_3};")
        col.addWidget(t)
        col.addWidget(s)
        head.addLayout(col)
        head.addStretch(1)
        return head

    def _card_key(self):
        card = Card()
        v = QVBoxLayout(card)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(10)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.key_combo = QComboBox()
        self.key_combo.setEditable(True)
        self.key_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.key_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.key_combo.setMinimumContentsLength(10)
        self.key_combo.setMinimumWidth(110)
        self.key_combo.lineEdit().setPlaceholderText("粘贴新 Key → 点保存")
        row.addWidget(self.key_combo, 1)
        self.btn_key_drop = Btn("", "drop", height=32, padx=8)
        self.btn_key_drop.setToolTip("展开已保存的 Key 列表")
        row.addWidget(self.btn_key_drop)
        self._wire_drop(self.key_combo, self.btn_key_drop, "key")
        self.btn_save_key = Btn("保存", "standard", height=32, padx=12)
        row.addWidget(self.btn_save_key)
        v.addLayout(row)

        self.show_key = Check("显示明文")
        v.addWidget(self.show_key)
        hint = QLabel("「保存」把输入框里的 Key 存成一条，之后点右侧箭头切换；Key 明文保存在 config.json。")
        hint.setFont(font_ui(9))
        hint.setStyleSheet(f"color: {TEXT_2};")
        hint.setWordWrap(True)
        v.addWidget(hint)
        v.addStretch(1)
        return card

    def _card_device(self):
        card = Card()
        v = QVBoxLayout(card)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(10)
        v.addLayout(self._card_head("AUD", "音频来源", "WASAPI LOOPBACK"))

        srow = QHBoxLayout()
        srow.setSpacing(8)
        slab = QLabel("使用场景")
        slab.setFont(font_ui(9))
        slab.setStyleSheet(f"color: {TEXT_2};")
        self.scene_seg = Segmented([label for _, label in SCENES], index=self._scene_index())
        self.scene_seg.setToolTip("切换翻译风格：游戏（报点术语）/ 直播（口语自然）/ 视频（完整易读）")
        self._scene_segs.append(self.scene_seg)
        srow.addWidget(slab)
        srow.addStretch(1)
        srow.addWidget(self.scene_seg)
        v.addLayout(srow)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.device_combo = QComboBox()
        self.device_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.device_combo.setMinimumContentsLength(10)
        self.device_combo.setMinimumWidth(110)
        row.addWidget(self.device_combo, 1)
        self.btn_device_drop = Btn("", "drop", height=32, padx=8)
        self.btn_device_drop.setToolTip("展开音频设备列表")
        row.addWidget(self.btn_device_drop)
        self._wire_drop(self.device_combo, self.btn_device_drop, "device")
        self.device_combo.installEventFilter(self)
        self._device_combos.append(self.device_combo)
        self.btn_refresh = Btn("刷新", "standard", height=32, padx=12)
        row.addWidget(self.btn_refresh)
        v.addLayout(row)

        hint = QLabel("只翻队友麦：把游戏「语音聊天 → 输出设备」设为 Steam Streaming Speakers / CABLE Input 等虚拟设备，这里选带 [队麦] 的选项（会自动回放到耳机）。")
        hint.setFont(font_ui(9))
        hint.setStyleSheet(f"color: {TEXT_2};")
        hint.setWordWrap(True)
        v.addWidget(hint)
        self.device_note = QLabel("")
        self.device_note.setFont(font_ui(9))
        self.device_note.setStyleSheet(f"color: {TEXT_3};")
        self.device_note.setWordWrap(True)
        v.addWidget(self.device_note)
        v.addStretch(1)
        return card

    def _card_voice(self):
        """主页右卡：语音输入——说中文，翻成外语显示在屏幕上；选译成的语言和说话用的麦克风。"""
        card = Card()
        v = QVBoxLayout(card)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(10)
        v.addLayout(self._card_head("VOX", "语音输入", "ZH → JA / EN / KO"))

        row = QHBoxLayout()
        row.setSpacing(8)
        lab = QLabel("译成")
        lab.setFont(font_ui(9))
        lab.setStyleSheet(f"color: {TEXT_2};")
        self.voice_lang_seg = Segmented([label for _, label in VOICE_LANGS], index=self._voice_lang_index())
        self.voice_lang_seg.setToolTip("把你说的中文译成哪种语言显示在屏幕上（外语大字在上、中文小字在下）")
        row.addWidget(lab)
        row.addStretch(1)
        row.addWidget(self.voice_lang_seg)
        v.addLayout(row)

        mrow = QHBoxLayout()
        mrow.setSpacing(6)
        self.voice_mic_combo = QComboBox()
        self.voice_mic_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.voice_mic_combo.setMinimumContentsLength(10)
        self.voice_mic_combo.setMinimumWidth(110)
        self.voice_mic_combo.installEventFilter(self)
        mrow.addWidget(self.voice_mic_combo, 1)
        self.btn_voice_mic_drop = Btn("", "drop", height=32, padx=8)
        self.btn_voice_mic_drop.setToolTip("展开麦克风列表")
        mrow.addWidget(self.btn_voice_mic_drop)
        self._wire_drop(self.voice_mic_combo, self.btn_voice_mic_drop, "voicemic")
        self.btn_voice_mic_refresh = Btn("刷新", "standard", height=32, padx=12)
        mrow.addWidget(self.btn_voice_mic_refresh)
        v.addLayout(mrow)

        self.voice_hint = QLabel("麦克风（★ 为系统默认）。开始后按住 F8 说话，松开自动复制外语。")
        self.voice_hint.setFont(font_ui(9))
        self.voice_hint.setStyleSheet(f"color: {TEXT_2};")
        self.voice_hint.setWordWrap(True)
        v.addWidget(self.voice_hint)
        self.voice_mic_note = QLabel("")
        self.voice_mic_note.setFont(font_ui(9))
        self.voice_mic_note.setStyleSheet(f"color: {TEXT_3};")
        self.voice_mic_note.setWordWrap(True)
        v.addWidget(self.voice_mic_note)
        self._voice_lang_segs.append(self.voice_lang_seg)
        self._voice_mic_combos.append(self.voice_mic_combo)
        self._voice_mic_notes.append(self.voice_mic_note)
        v.addStretch(1)
        return card

    def _level_card(self, tag="WASAPI · 16K", threshold_title="阈值", threshold=0, on_threshold=None):
        """「音频电平」卡（02 / 03 页共用）：返回 (卡片, 进度条, 百分比, 说明, 阈值滑块, 阈值数值)。"""
        card = Card()
        v = QVBoxLayout(card)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(9)
        head = QHBoxLayout()
        t = QLabel("音频电平")
        t.setFont(font_ui(10, bold=True))
        t.setStyleSheet(f"color: {TEXT};")
        s = QLabel(tag)
        s.setFont(font_mono(7, letter_spacing=1.0))
        s.setStyleSheet(f"color: {TEXT_3};")
        head.addWidget(t)
        head.addStretch(1)
        head.addWidget(s)
        v.addLayout(head)

        row = QHBoxLayout()
        row.setSpacing(10)
        bar = Bar(4)
        row.addWidget(bar, 1)
        pct = QLabel("0%")
        pct.setFont(font_mono(8))
        pct.setStyleSheet(f"color: {ACCENT};")
        pct.setFixedWidth(38)
        pct.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(pct)
        v.addLayout(row)

        cap = QLabel("等待声音")
        cap.setFont(font_ui(9))
        cap.setStyleSheet(f"color: {TEXT_3};")
        v.addWidget(cap)

        # 阈值（噪声门限）：低于这个电平的声音会被替换成静音，不送去翻译；0 = 关闭
        trow = QHBoxLayout()
        trow.setSpacing(8)
        tl = QLabel(threshold_title)
        tl.setFont(font_ui(9))
        tl.setStyleSheet(f"color: {TEXT_2};")
        sl = QSlider(Qt.Orientation.Horizontal)
        sl.setRange(0, 80)
        sl.setSingleStep(1)
        sl.setPageStep(5)
        sl.setValue(int(threshold or 0))
        sl.setToolTip("低于这个电平的声音不送去翻译（压掉底噪）；拖到最左 = 关闭。电平条上的黄色竖线是阈值位置")
        val = QLabel("")
        val.setFont(font_mono(8))
        val.setFixedWidth(34)
        val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        def _show_val(x):
            x = int(x)
            if x <= 0:
                val.setText("关闭")
                val.setStyleSheet(f"color: {TEXT_3};")
            else:
                val.setText(f"{x}%")
                val.setStyleSheet(f"color: {WARN};")

        def _changed(x):
            x = int(x)
            bar.set_threshold(x)
            _show_val(x)
            if on_threshold is not None:
                on_threshold(x)

        sl.valueChanged.connect(_changed)
        bar.set_threshold(int(threshold or 0))
        _show_val(int(threshold or 0))
        trow.addWidget(tl)
        trow.addWidget(sl, 1)
        trow.addWidget(val)
        v.addLayout(trow)
        return card, bar, pct, cap, sl, val

    def _session_card(self):
        """「本次会话」卡（02 / 03 页共用）：返回 (卡片, 统计标签, 句数)。"""
        card = Card()
        v = QVBoxLayout(card)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(9)
        head = QHBoxLayout()
        t = QLabel("本次会话")
        t.setFont(font_ui(10, bold=True))
        t.setStyleSheet(f"color: {TEXT};")
        s = QLabel("SESSION")
        s.setFont(font_mono(7, letter_spacing=1.0))
        s.setStyleSheet(f"color: {TEXT_3};")
        head.addWidget(t)
        head.addStretch(1)
        head.addWidget(s)
        v.addLayout(head)

        row = QHBoxLayout()
        row.setSpacing(10)
        label = QLabel("已翻译 0 句 · 00:00")
        label.setFont(font_ui(9))
        label.setStyleSheet(f"color: {TEXT_2};")
        num = QLabel("00")
        num.setFont(font_mono(11, bold=True))
        num.setStyleSheet(f"color: {ACCENT};")
        row.addWidget(label, 1)
        row.addWidget(num)
        v.addLayout(row)

        cap = QLabel("停止后清零，重新开始计数")
        cap.setFont(font_ui(9))
        cap.setStyleSheet(f"color: {TEXT_3};")
        v.addWidget(cap)
        return card, label, num

    def _card_level(self):
        card = Card()
        v = QVBoxLayout(card)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(9)
        head = QHBoxLayout()
        t = QLabel("音频电平")
        t.setFont(font_ui(10, bold=True))
        t.setStyleSheet(f"color: {TEXT};")
        s = QLabel("WASAPI · 16K")
        s.setFont(font_mono(7, letter_spacing=1.0))
        s.setStyleSheet(f"color: {TEXT_3};")
        head.addWidget(t)
        head.addStretch(1)
        head.addWidget(s)
        v.addLayout(head)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.level_bar = Bar(4)
        row.addWidget(self.level_bar, 1)
        self.level_pct = QLabel("0%")
        self.level_pct.setFont(font_mono(8))
        self.level_pct.setStyleSheet(f"color: {ACCENT};")
        self.level_pct.setFixedWidth(38)
        self.level_pct.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.level_pct)
        v.addLayout(row)

        self.level_caption = QLabel("等待声音")
        self.level_caption.setFont(font_ui(9))
        self.level_caption.setStyleSheet(f"color: {TEXT_3};")
        v.addWidget(self.level_caption)
        return card

    def _card_session(self):
        card = Card()
        v = QVBoxLayout(card)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(9)
        head = QHBoxLayout()
        t = QLabel("本次会话")
        t.setFont(font_ui(10, bold=True))
        t.setStyleSheet(f"color: {TEXT};")
        s = QLabel("SESSION")
        s.setFont(font_mono(7, letter_spacing=1.0))
        s.setStyleSheet(f"color: {TEXT_3};")
        head.addWidget(t)
        head.addStretch(1)
        head.addWidget(s)
        v.addLayout(head)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.session_label = QLabel("已翻译 0 句 · 00:00")
        self.session_label.setFont(font_ui(9))
        self.session_label.setStyleSheet(f"color: {TEXT_2};")
        self.session_num = QLabel("00")
        self.session_num.setFont(font_mono(11, bold=True))
        self.session_num.setStyleSheet(f"color: {ACCENT};")
        row.addWidget(self.session_label, 1)
        row.addWidget(self.session_num)
        v.addLayout(row)

        cap = QLabel("停止后清零，重新开始计数")
        cap.setFont(font_ui(9))
        cap.setStyleSheet(f"color: {TEXT_3};")
        v.addWidget(cap)
        return card

    # ================= 页面 02：外语 → 中文 =================
    def _page_to_zh(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(12)
        outer.addWidget(self._page_header(
            "WORKBENCH / 02", "外语 → 中文",
            "采集电脑里播放的声音实时翻成中文字幕显示在悬浮窗上方；聊天框文字识别与框选也在这里设置，显示在下方聊天区，上下分区互不混淆。"))

        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        scroll.viewport().setStyleSheet("background: transparent;")
        body = QWidget()
        body.setObjectName("scrollBody02")
        body.setStyleSheet("QWidget#scrollBody02 { background: transparent; }")
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 0, 8, 12)
        v.setSpacing(16)

        hero = Card()
        hv = QVBoxLayout(hero)
        hv.setContentsMargins(20, 18, 20, 14)
        hv.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(12)
        left = QVBoxLayout()
        left.setSpacing(3)
        t = QLabel("字幕翻译")
        t.setFont(font_ui(13, bold=True))
        t.setStyleSheet(f"color: {TEXT};")
        d = QLabel("只翻电脑里播放的声音，中文字幕显示在悬浮窗下方；点右边按钮单独启停，不影响语音输入。")
        d.setFont(font_ui(9))
        d.setStyleSheet(f"color: {TEXT_2};")
        d.setWordWrap(True)
        left.addWidget(t)
        left.addWidget(d)
        top.addLayout(left, 1)
        self.btn_sub_stop = Btn("停止", "standard", height=36, padx=16)
        self.btn_sub_start = Btn("开始翻译", "accent", height=36, padx=20)
        top.addWidget(self.btn_sub_stop)
        top.addWidget(self.btn_sub_start)
        hv.addLayout(top)
        hv.addWidget(self._divider())

        bot = QHBoxLayout()
        bot.setSpacing(8)
        self.sub_dot = Dot(TEXT_3)
        self.sub_label = QLabel("未开始")
        self.sub_label.setFont(font_ui(9))
        self.sub_label.setStyleSheet(f"color: {TEXT_2};")
        self.sub_tag = QLabel("IDLE")
        self.sub_tag.setFont(font_mono(8, letter_spacing=1.0))
        self.sub_tag.setStyleSheet(f"color: {TEXT_3};")
        self.sub_latency = QLabel("")
        self.sub_latency.setFont(font_mono(8))
        self.sub_latency.setStyleSheet(f"color: {TEXT_2};")
        self.sub_latency.setToolTip("到 Gemini 服务器的网络往返延迟（WebSocket ping）")
        self.sub_latency.setVisible(False)
        bot.addWidget(self.sub_dot)
        bot.addWidget(self.sub_label, 1)
        bot.addWidget(self.sub_latency)
        bot.addSpacing(4)
        bot.addWidget(self.sub_tag)
        hv.addLayout(bot)
        v.addWidget(hero)

        # ---- 配置卡（与 03 页同款：每行左侧说明 + 右侧可直接操作的控件）----
        cfgcard = Card()
        cv = QVBoxLayout(cfgcard)
        cv.setContentsMargins(20, 8, 20, 8)
        cv.setSpacing(0)

        self.scene_seg2 = Segmented([label for _, label in SCENES], index=self._scene_index())
        self.scene_seg2.setToolTip("切换翻译风格：游戏（报点术语）/ 直播（口语自然）/ 视频（完整易读）")
        self._scene_segs.append(self.scene_seg2)
        cv.addWidget(self._row("使用场景", "游戏（报点术语）/ 直播（口语自然）/ 视频（完整易读），各有一套提示词",
                               [self.scene_seg2]))
        cv.addWidget(self._divider())

        self.device_combo2 = QComboBox()
        self.device_combo2.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.device_combo2.setMinimumContentsLength(14)
        self.device_combo2.setMinimumWidth(240)
        self.device_combo2.installEventFilter(self)
        self._device_combos.append(self.device_combo2)
        self.btn_device_drop2 = Btn("", "drop", height=32, padx=8)
        self.btn_device_drop2.setToolTip("展开音频设备列表")
        self._wire_drop(self.device_combo2, self.btn_device_drop2, "device")
        self.btn_refresh2 = Btn("刷新", "standard", height=32, padx=12)
        cv.addWidget(self._row("音频来源", "点箭头展开列表，滚轮切换；★ 是系统默认输出",
                               [self.device_combo2, self.btn_device_drop2, self.btn_refresh2]))
        self.device_note2 = QLabel("")
        self.device_note2.setFont(font_ui(9))
        self.device_note2.setStyleSheet(f"color: {TEXT_3};")
        self.device_note2.setWordWrap(True)
        nrow = QHBoxLayout()
        nrow.setContentsMargins(0, 2, 0, 8)
        nrow.setSpacing(8)
        nrow.addWidget(self.device_note2, 1)
        self.team_monitor_label = QLabel("回放音量")
        self.team_monitor_label.setFont(font_ui(9))
        self.team_monitor_label.setStyleSheet(f"color: {TEXT_2};")
        self.team_monitor_slider = QSlider(Qt.Orientation.Horizontal)
        self.team_monitor_slider.setRange(0, 100)
        self.team_monitor_slider.setSingleStep(1)
        self.team_monitor_slider.setPageStep(5)
        self.team_monitor_slider.setFixedWidth(110)
        self.team_monitor_slider.setToolTip("队麦模式下把队友原声回放到系统默认输出（耳机）的音量；拖到最左 = 不回放")
        self.team_monitor_val = QLabel("80%")
        self.team_monitor_val.setFont(font_mono(8))
        self.team_monitor_val.setFixedWidth(34)
        self.team_monitor_val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._team_monitor_widgets = [self.team_monitor_label, self.team_monitor_slider, self.team_monitor_val]
        for w in self._team_monitor_widgets:
            nrow.addWidget(w)
        cv.addLayout(nrow)
        cv.addWidget(self._divider())

        self.sub_info_out = QLabel("独立悬浮窗 · 中文字幕")
        self.sub_info_out.setFont(font_ui(9))
        self.sub_info_out.setStyleSheet(f"color: {TEXT};")
        self.btn_sub_style = Btn("调整字幕样式", "standard", height=30, padx=12)
        self.btn_sub_style.setToolTip("跳到「设置 → 字幕样式」，调整外翻中字幕的字号、行数、宽度等")
        cv.addWidget(self._row("输出位置", "独立悬浮窗，位置可单独拖动；上方语音字幕、下方聊天框识别结果分区显示；样式、假名注音在「设置」里调整",
                               [self.sub_info_out, self.btn_sub_style]))
        v.addWidget(cfgcard)
        # ---- 聊天框识别（独立区域，放在 02 页）----
        v.addWidget(self._chat_card())

        grid = QHBoxLayout()
        grid.setSpacing(16)
        (lvl, self.sub_level_bar, self.sub_level_pct, self.sub_level_caption,
         self.sub_threshold_slider, self.sub_threshold_val) = self._level_card(
            "WASAPI · 16K", "收音阈值", self._sub_threshold(), self._on_sub_threshold)
        ses, self.sub_session_label, self.sub_session_num = self._session_card()
        grid.addWidget(lvl, 1)
        grid.addWidget(ses, 1)

        v.addLayout(grid)
        v.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        return page

    # ================= 页面 03：中文 → 外语 =================
    def _page_to_foreign(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(16)
        v.addWidget(self._page_header(
            "WORKBENCH / 03", "中文 → 外语",
            "采集麦克风里你说的中文，实时翻成日语 / 英语 / 韩语显示在悬浮窗上方；可单独启停。"))

        hero = Card()
        hv = QVBoxLayout(hero)
        hv.setContentsMargins(20, 18, 20, 14)
        hv.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(12)
        left = QVBoxLayout()
        left.setSpacing(3)
        t = QLabel("语音输入")
        t.setFont(font_ui(13, bold=True))
        t.setStyleSheet(f"color: {TEXT};")
        d = QLabel("只采集麦克风，外语译文显示在悬浮窗上方；点右边按钮单独启停，不影响字幕翻译。")
        d.setFont(font_ui(9))
        d.setStyleSheet(f"color: {TEXT_2};")
        d.setWordWrap(True)
        left.addWidget(t)
        left.addWidget(d)
        top.addLayout(left, 1)
        self.btn_voice_stop = Btn("停止", "standard", height=36, padx=16)
        self.btn_voice_start = Btn("开始翻译", "accent", height=36, padx=20)
        top.addWidget(self.btn_voice_stop)
        top.addWidget(self.btn_voice_start)
        hv.addLayout(top)
        hv.addWidget(self._divider())

        bot = QHBoxLayout()
        bot.setSpacing(8)
        self.v_dot = Dot(TEXT_3)
        self.v_label = QLabel("未开始")
        self.v_label.setFont(font_ui(9))
        self.v_label.setStyleSheet(f"color: {TEXT_2};")
        self.v_tag = QLabel("IDLE")
        self.v_tag.setFont(font_mono(8, letter_spacing=1.0))
        self.v_tag.setStyleSheet(f"color: {TEXT_3};")
        self.v_latency = QLabel("")
        self.v_latency.setFont(font_mono(8))
        self.v_latency.setStyleSheet(f"color: {TEXT_2};")
        self.v_latency.setToolTip("到 Gemini 服务器的网络往返延迟（WebSocket ping）")
        self.v_latency.setVisible(False)
        bot.addWidget(self.v_dot)
        bot.addWidget(self.v_label, 1)
        bot.addWidget(self.v_latency)
        bot.addSpacing(4)
        bot.addWidget(self.v_tag)
        hv.addLayout(bot)
        v.addWidget(hero)

        cfgcard = Card()
        cv = QVBoxLayout(cfgcard)
        cv.setContentsMargins(20, 8, 20, 8)
        cv.setSpacing(0)
        self.voice_lang_seg2 = Segmented([label for _, label in VOICE_LANGS], index=self._voice_lang_index())
        self.voice_lang_seg2.setToolTip("把你说的中文译成哪种语言显示在屏幕上（外语大字在上、中文小字在下）")
        self._voice_lang_segs.append(self.voice_lang_seg2)
        cv.addWidget(self._row("译成语言", "你说的中文要翻成哪种语言显示在悬浮窗上方", [self.voice_lang_seg2]))
        cv.addWidget(self._divider())
        self.voice_mic_combo2 = QComboBox()
        self.voice_mic_combo2.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.voice_mic_combo2.setMinimumContentsLength(14)
        self.voice_mic_combo2.setMinimumWidth(240)
        self.voice_mic_combo2.installEventFilter(self)
        self.btn_voice_mic_drop2 = Btn("", "drop", height=32, padx=8)
        self.btn_voice_mic_drop2.setToolTip("展开麦克风列表")
        self._wire_drop(self.voice_mic_combo2, self.btn_voice_mic_drop2, "voicemic")
        self.btn_voice_mic_refresh2 = Btn("刷新", "standard", height=32, padx=12)
        cv.addWidget(self._row("麦克风", "点箭头展开列表，滚轮切换；★ 是系统默认输入",
                               [self.voice_mic_combo2, self.btn_voice_mic_drop2, self.btn_voice_mic_refresh2]))
        self._voice_mic_combos.append(self.voice_mic_combo2)
        self.voice_mic_note2 = QLabel("")
        self.voice_mic_note2.setFont(font_ui(9))
        self.voice_mic_note2.setStyleSheet(f"color: {TEXT_3};")
        self.voice_mic_note2.setWordWrap(True)
        self._voice_mic_notes.append(self.voice_mic_note2)
        nv = QVBoxLayout()
        nv.setContentsMargins(0, 4, 0, 10)
        nv.addWidget(self.voice_mic_note2)
        cv.addLayout(nv)
        cv.addWidget(self._divider())
        self.voice_mode_seg2 = Segmented(["按住说话", "常开翻译"], index=0 if self._voice_input_mode() == "ptt" else 1)
        self.voice_mode_seg2.setToolTip("按住说话：连接常驻，按住触发键才发送音频，松开把这段外语复制到剪贴板；常开：一直采集并翻译")
        self.btn_ptt_key = Btn(self._ptt_key_name(), "standard", height=30, padx=12)
        self.btn_ptt_key.setToolTip("点击后按下新的触发键（Esc 取消）；Raw Input 后台监听，游戏窗口在前台也能用")
        ptt_row = [self.btn_ptt_key, self.voice_mode_seg2]
        self.btn_admin = None
        if not hotkey.is_elevated():
            # 游戏/反作弊以管理员权限运行时，普通权限进程可能读不到按键：给一个一键提权重启
            self.btn_admin = Btn("管理员重启", "subtle", height=30, padx=10)
            self.btn_admin.setToolTip("游戏在前台时按住说话无效？点此以管理员身份重启 KOEVRA（会弹 UAC 确认）")
            ptt_row.append(self.btn_admin)
        cv.addWidget(self._row("触发方式", "按住说话：按住触发键才翻译，松开复制外语；常开：一直翻译", ptt_row))
        cv.addWidget(self._divider())
        self.voice_info_out = QLabel("独立悬浮窗 · 外语文字")
        self.voice_info_out.setFont(font_ui(9))
        self.voice_info_out.setStyleSheet(f"color: {TEXT};")
        self.btn_voice_style = Btn("调整字幕样式", "standard", height=30, padx=12)
        self.btn_voice_style.setToolTip("跳到「设置 → 字幕样式」，调整中翻外字幕的字号、行数、宽度等")
        cv.addWidget(self._row("输出位置", "独立悬浮窗，位置可单独拖动；样式、原文显示在「设置」里调整",
                               [self.voice_info_out, self.btn_voice_style]))
        v.addWidget(cfgcard)

        grid = QHBoxLayout()
        grid.setSpacing(16)
        (lvl, self.v_level_bar, self.v_level_pct, self.v_level_caption,
         self.v_threshold_slider, self.v_threshold_val) = self._level_card(
            "MIC · 16K", "麦克风阈值", self._voice_threshold(), self._on_voice_threshold)
        ses, self.v_session_label, self.v_session_num = self._session_card()
        grid.addWidget(lvl, 1)
        grid.addWidget(ses, 1)
        v.addLayout(grid)
        v.addStretch(1)
        return page

    # ================= 页面 04：字幕记录（最近 7 天，可改） =================
    def _page_history(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(16)
        v.addWidget(self._page_header(
            "HISTORY / 04", "字幕记录",
            "自动保存最近 7 天的字幕：外翻中（中文字幕）与中翻外（你说的外语文字）分开查看，保留天数可改，可导出。"))

        ctrl = Card()
        cc = QVBoxLayout(ctrl)
        cc.setContentsMargins(20, 10, 20, 10)
        cc.setSpacing(8)

        # 第一行：方向切换 + 计数
        r1 = QHBoxLayout()
        r1.setSpacing(10)
        self.hist_dir_seg = Segmented(["外翻中", "中翻外"], index=self._hist_dir_index())
        self.hist_dir_seg.setToolTip("外翻中 = 对方语音翻成中文字幕的记录；中翻外 = 你说的中文翻成外语的记录")
        r1.addWidget(self.hist_dir_seg)
        self.hist_msg = QLabel("")
        self.hist_msg.setFont(font_ui(9))
        self.hist_msg.setStyleSheet(f"color: {TEXT_3};")
        r1.addSpacing(4)
        r1.addWidget(self.hist_msg)
        r1.addStretch(1)
        self.hist_count = QLabel("共 0 条")
        self.hist_count.setFont(font_mono(8))
        self.hist_count.setStyleSheet(f"color: {TEXT_3};")
        r1.addWidget(self.hist_count)
        cc.addLayout(r1)

        # 第二行：保留天数（下拉 + 确定）+ 导出 / 刷新 / 清空
        r2 = QHBoxLayout()
        r2.setSpacing(8)
        lab = QLabel("保留天数")
        lab.setFont(font_ui(10))
        lab.setStyleSheet(f"color: {TEXT};")
        self.hist_days_combo = QComboBox()
        self.hist_days_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.hist_days_combo.setMinimumContentsLength(3)
        self.hist_days_combo.setFixedWidth(92)
        for d in HISTORY_DAYS_OPTIONS:
            self.hist_days_combo.addItem(f"{d} 天", d)
        self.hist_days_combo.setCurrentIndex(self._history_days_index())
        self.hist_days_combo.installEventFilter(self)
        self.hist_days_combo.setToolTip("选择保留天数后点「确定」才生效；更早的记录会被清理")
        self.btn_hist_days_drop = Btn("", "drop", height=30, padx=8)
        self.btn_hist_days_drop.setToolTip("展开保留天数列表")
        self._wire_drop(self.hist_days_combo, self.btn_hist_days_drop, "histdays")
        self.btn_hist_days_apply = Btn("确定", "standard", height=30, padx=14)
        self.btn_hist_days_apply.setToolTip("按所选天数清理旧记录并保存")
        r2.addWidget(lab)
        r2.addWidget(self.hist_days_combo)
        r2.addWidget(self.btn_hist_days_drop)
        r2.addWidget(self.btn_hist_days_apply)
        r2.addStretch(1)
        self.btn_hist_export = Btn("导出", "standard", height=30, padx=12)
        self.btn_hist_export.setToolTip("把当前方向的记录导出为 CSV（Excel 可打开）或 TXT 文本")
        self.btn_hist_refresh = Btn("刷新", "standard", height=30, padx=12)
        self.btn_hist_refresh.setToolTip("重新按保留天数清理并刷新列表")
        self.btn_hist_clear = Btn("清空记录", "subtle", height=30, padx=12)
        self.btn_hist_clear.setToolTip("清空当前方向的全部记录")
        r2.addWidget(self.btn_hist_export)
        r2.addWidget(self.btn_hist_refresh)
        r2.addWidget(self.btn_hist_clear)
        cc.addLayout(r2)
        v.addWidget(ctrl)

        listcard = Card()
        lv = QVBoxLayout(listcard)
        lv.setContentsMargins(10, 8, 10, 8)
        lv.setSpacing(0)
        # 整份记录用单个 QTextBrowser 渲染 HTML：300 条列表从 ~1s 的 QLabel 布局降到 ~70ms，
        # 翻译过程中切页 / 新记录刷新不再卡主线程
        self.hist_view = QTextBrowser()
        self.hist_view.setOpenExternalLinks(False)
        self.hist_view.setFrameShape(QFrame.Shape.NoFrame)
        self.hist_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.hist_view.setStyleSheet("QTextBrowser { background: transparent; border: none; }")
        self.hist_view.viewport().setStyleSheet("background: transparent;")
        self.hist_view.document().setDocumentMargin(8)
        lv.addWidget(self.hist_view)
        v.addWidget(listcard, 1)
        return page

    # ---------- 字幕记录：读写 / 清理 / 展示 ----------
    def _history_days(self):
        try:
            return max(1, min(90, int(self.cfg.get("history_days", 7))))
        except (TypeError, ValueError):
            return 7

    def _history_days_index(self):
        days = self._history_days()
        best = 0
        for i, d in enumerate(HISTORY_DAYS_OPTIONS):
            if abs(d - days) < abs(HISTORY_DAYS_OPTIONS[best] - days):
                best = i
        return best

    def _history_load(self):
        """启动时读入 history.jsonl，并顺手清掉超过保留天数的旧记录。"""
        self._history = []
        if os.path.exists(HISTORY_PATH):
            try:
                with open(HISTORY_PATH, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except Exception:  # noqa: BLE001  跳过坏行
                            continue
                        if not isinstance(rec, dict):
                            continue
                        dst = str(rec.get("dst", "")).strip()
                        try:
                            ts = float(rec.get("ts", 0))
                        except (TypeError, ValueError):
                            continue
                        if not dst or ts <= 0:
                            continue
                        self._history.append({
                            "ts": ts,
                            "dir": "voice" if rec.get("dir") == "voice" else "sub",
                            "dst": dst,
                            "src": str(rec.get("src", "")).strip(),
                        })
            except Exception as e:  # noqa: BLE001
                log.warning("history load failed: %s", e)
        self._history.sort(key=lambda r: r["ts"])
        self._history_prune(save=False)

    def _history_prune(self, save=True):
        days = self._history_days()
        cutoff = time.time() - days * 86400
        before = len(self._history)
        self._history = [r for r in self._history if r["ts"] >= cutoff]
        if save and len(self._history) != before:
            self._history_save()

    def _history_save(self):
        try:
            tmp = HISTORY_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                for r in self._history:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
            os.replace(tmp, HISTORY_PATH)
        except Exception as e:  # noqa: BLE001
            log.warning("history save failed: %s", e)

    def _record_history(self, direction, dst, src):
        """收尾一句译文时记一条（同时追加到 history.jsonl）。"""
        dst = (dst or "").strip()
        if not dst:
            return
        rec = {"ts": time.time(), "dir": "voice" if direction == "voice" else "sub",
               "dst": dst, "src": (src or "").strip()}
        self._history.append(rec)
        try:
            with open(HISTORY_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception as e:  # noqa: BLE001
            log.warning("history append failed: %s", e)
        if len(self._history) % 100 == 0:
            self._history_prune(save=True)
        self._history_dirty = True
        if self.stack.currentIndex() == PAGE_HISTORY and not self._hist_refresh_timer.isActive():
            self._hist_refresh_timer.start()

    def _on_sub_line_final(self, text):
        self._record_history("sub", self._apply_glossary(text, self._glossary()), self.buf.src_tail())

    def _on_voice_line_final(self, text):
        self._record_history("voice", self._apply_voice_terms(text), self.voice_buf.src_tail())

    @staticmethod
    def _hist_dir_of(rec):
        return "voice" if rec.get("dir") == "voice" else "sub"

    @staticmethod
    def _hist_label(direction):
        return "中翻外" if direction == "voice" else "外翻中"

    def _hist_dir_index(self):
        return 1 if getattr(self, "_hist_dir", "sub") == "voice" else 0

    def _on_history_dir_changed(self, index):
        self.hist_dir_seg.setCurrentIndex(index)
        direction = "voice" if index == 1 else "sub"
        if direction == self._hist_dir:
            return
        self._hist_dir = direction
        if hasattr(self, "hist_msg"):
            self.hist_msg.setText("")
        self._refresh_history_view()

    def _hist_notify(self, msg, tip=None):
        """04 页操作反馈：只写在本页的小字上，不去覆盖 02 页/首页的运行状态。"""
        log.info("history: %s%s", msg, f" ({tip})" if tip else "")
        if hasattr(self, "hist_msg"):
            self.hist_msg.setText(msg)
            self.hist_msg.setToolTip(tip or msg)

    def _sync_hist_days_combo(self):
        if hasattr(self, "hist_days_combo"):
            self.hist_days_combo.blockSignals(True)
            self.hist_days_combo.setCurrentIndex(self._history_days_index())
            self.hist_days_combo.blockSignals(False)

    def _apply_history_days(self):
        """点「确定」后把下拉框选中的保留天数落盘，并按新天数清理。"""
        if not hasattr(self, "hist_days_combo"):
            return
        idx = self.hist_days_combo.currentIndex()
        if idx < 0 or idx >= len(HISTORY_DAYS_OPTIONS):
            return
        days = HISTORY_DAYS_OPTIONS[idx]
        if days == self._history_days():
            self._sync_hist_days_combo()
            self._refresh_history_view()
            self._hist_notify(f"保留天数仍为 {days} 天")
            return
        self.cfg["history_days"] = days
        save_config(self.cfg)
        log.info("history_days -> %d", days)
        self._history_prune()
        self._refresh_history_view()
        self._hist_notify(f"保留天数已改为 {days} 天", tip=f"保留最近 {days} 天，更早的记录已清理")

    def _on_history_clear(self):
        direction = self._hist_dir
        label = self._hist_label(direction)
        targets = [r for r in self._history if self._hist_dir_of(r) == direction]
        if not targets:
            self._hist_notify(f"没有可清空的{label}记录")
            self._refresh_history_view()
            return
        ret = QMessageBox.question(
            self, f"清空{label}记录",
            f"确定清空「{label}」的全部 {len(targets)} 条字幕记录？此操作不可恢复。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if ret != QMessageBox.StandardButton.Yes:
            return
        self._history = [r for r in self._history if self._hist_dir_of(r) != direction]
        self._history_save()
        self._history_dirty = True
        self._refresh_history_view()
        self._hist_notify(f"{label}记录已清空")

    def _on_history_export(self):
        """把当前方向（外翻中 / 中翻外）的记录导出成 CSV 或 TXT。"""
        direction = self._hist_dir
        label = self._hist_label(direction)
        recs = [r for r in self._history if self._hist_dir_of(r) == direction]
        if not recs:
            self._hist_notify(f"没有可导出的{label}记录")
            return
        default_name = f"KOEVRA_{label}_字幕记录_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
        start_dir = os.path.join(os.path.expanduser("~"), "Desktop")
        if not os.path.isdir(start_dir):
            start_dir = os.path.expanduser("~")
        path, selected = QFileDialog.getSaveFileName(
            self, f"导出{label}字幕记录", os.path.join(start_dir, default_name),
            "CSV 表格 (*.csv);;文本文件 (*.txt)")
        if not path:
            return
        ext = os.path.splitext(path)[1].lower()
        if not ext:
            ext = ".txt" if "txt" in (selected or "").lower() else ".csv"
            path += ext
        try:
            if ext == ".txt":
                self._write_history_txt(path, recs, label)
            else:
                self._write_history_csv(path, recs)
        except Exception as e:  # noqa: BLE001
            log.warning("history export failed: %s", e)
            QMessageBox.warning(self, "导出失败", f"导出字幕记录失败：\n{e}")
            return
        log.info("history exported: %s (%d)", path, len(recs))
        self._hist_notify(f"已导出 {len(recs)} 条{label}记录", tip=f"已保存到：{path}")

    def _write_history_csv(self, path, recs):
        # utf-8-sig：带 BOM，Excel 直接打开中文不乱码
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["时间", "方向", "译文", "原文"])
            for r in recs:
                w.writerow([
                    datetime.fromtimestamp(r["ts"]).strftime("%Y-%m-%d %H:%M:%S"),
                    "中→外" if self._hist_dir_of(r) == "voice" else "外→中",
                    r.get("dst", ""),
                    r.get("src", ""),
                ])

    def _write_history_txt(self, path, recs, label):
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"KOEVRA 字幕记录 · {label} · 共 {len(recs)} 条\n")
            f.write(f"导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n")
            for r in recs:
                ts = datetime.fromtimestamp(r["ts"]).strftime("%Y-%m-%d %H:%M:%S")
                f.write(f"[{ts}] {r.get('dst', '')}\n")
                src = (r.get("src") or "").strip()
                if src:
                    f.write(f"        {src}\n")
                f.write("\n")

    @staticmethod
    def _history_day_label(d, today, yesterday):
        wd = "一二三四五六日"[d.weekday()]
        if d == today:
            return f"今天 · {d.month}月{d.day}日 周{wd}"
        if d == yesterday:
            return f"昨天 · {d.month}月{d.day}日 周{wd}"
        return f"{d.month}月{d.day}日 周{wd}"

    @staticmethod
    def _hist_text(text):
        """转义后把换行变 <br>，供 QTextBrowser 的 HTML 使用。"""
        return html.escape(str(text or "")).replace("\n", "<br>")

    def _history_html(self, recs, direction, today, yesterday):
        label = self._hist_label(direction)
        tag = "中→外" if direction == "voice" else "外→中"
        tag_color = OK if direction == "voice" else ACCENT
        parts = [
            '<html><body style="margin:0; font-family:\'Microsoft YaHei UI\'; '
            f'font-size:14px; color:{TEXT};">'
        ]
        last_date = None
        shown = 0
        for rec in reversed(recs):
            if shown >= HISTORY_DISPLAY_LIMIT:
                break
            ts = datetime.fromtimestamp(rec["ts"])
            d = ts.date()
            if d != last_date:
                if last_date is not None:
                    parts.append('<p style="margin:0; height:6px;"></p>')
                head = self._history_day_label(d, today, yesterday)
                parts.append(
                    '<table width="100%%" cellspacing="0" cellpadding="0" style="margin-top:8px;">'
                    '<tr><td style="color:%s; font-weight:600; font-size:13px; '
                    'padding-bottom:4px;">%s</td></tr>'
                    '<tr><td style="border-bottom:1px solid #262b38;"></td></tr></table>'
                    % (TEXT_2, html.escape(head)))
                last_date = d
            dst = self._hist_text(rec.get("dst", ""))
            src = (rec.get("src") or "").strip()
            src_html = ('<br><span style="color:%s; font-size:12px;">%s</span>'
                        % (TEXT_3, self._hist_text(src))) if src else ""
            parts.append(
                '<table width="100%%" cellspacing="0" cellpadding="0" style="margin-top:6px; margin-bottom:6px;">'
                '<tr>'
                '<td width="58" valign="top" style="color:%s; font-family:Consolas; font-size:12px;">%s</td>'
                '<td width="44" valign="top" style="color:%s; font-weight:600; font-size:12px;">%s</td>'
                '<td valign="top" style="color:%s; font-size:14px;">%s%s</td>'
                '</tr></table>'
                % (TEXT_3, ts.strftime("%H:%M:%S"), tag_color, tag, TEXT, dst, src_html))
            shown += 1
        if len(recs) > shown:
            total = len(recs)
            parts.append(
                '<p style="color:%s; font-size:12px; margin-top:10px;">'
                '仅显示最近 %d 条（%s共 %d 条）；更早的仍在 history.jsonl 里，可缩短保留天数自动清理。</p>'
                % (TEXT_3, shown, label, total))
        parts.append("</body></html>")
        return "".join(parts)

    def _refresh_history_if_visible(self):
        if self.stack.currentIndex() == PAGE_HISTORY and self._history_dirty:
            # 实时追加时保持当前滚动位置，免得正在翻旧记录时被拉回顶部
            self._refresh_history_view(keep_scroll=True)

    def _refresh_history_view(self, keep_scroll=False):
        if not hasattr(self, "hist_view"):
            return
        sb = self.hist_view.verticalScrollBar()
        old_scroll = sb.value()
        self._history_prune(save=True)
        self._history_dirty = False
        direction = self._hist_dir
        label = self._hist_label(direction)
        recs = [r for r in self._history if self._hist_dir_of(r) == direction]
        total = len(recs)
        self.hist_count.setText(f"{label} · 共 {total} 条 · 保留 {self._history_days()} 天")
        if not total:
            self.hist_view.setHtml(
                '<html><body style="margin:0; font-family:\'Microsoft YaHei UI\'; font-size:13px; '
                f'color:{TEXT_3};"><p style="margin-top:18px;">还没有「{html.escape(label)}」记录：'
                "点「开始翻译」后，收尾的字幕会自动记到这里。</p></body></html>")
            sb.setValue(0)
            return
        today = datetime.now().date()
        yesterday = today - timedelta(days=1)
        self.hist_view.setHtml(self._history_html(recs, direction, today, yesterday))
        if keep_scroll:
            QTimer.singleShot(0, lambda v=old_scroll: self._restore_hist_scroll(v))
        else:
            sb.setValue(0)

    def _restore_hist_scroll(self, value):
        try:
            sb = self.hist_view.verticalScrollBar()
            sb.setValue(min(value, sb.maximum()))
        except RuntimeError:
            pass

    # ================= 页面 05：设置（密钥 / 样式 / 术语提示词 / 帮助） =================
    def _slider_row(self, title, hint, minimum, maximum, value, fmt, on_change):
        s = QSlider(Qt.Orientation.Horizontal)
        s.setRange(minimum, maximum)
        s.setValue(int(value))
        s.setFixedWidth(220)
        val = QLabel(fmt(int(value)))
        val.setFont(font_mono(9))
        val.setStyleSheet(f"color: {ACCENT};")
        val.setFixedWidth(46)
        val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        s.valueChanged.connect(lambda x, l=val, f=fmt, cb=on_change: (l.setText(f(int(x))), cb(int(x))))
        return s, self._row(title, hint, [s, val]), val

    def _style_card(self):
        card = Card()
        cv = QVBoxLayout(card)
        cv.setContentsMargins(20, 8, 20, 8)
        cv.setSpacing(0)

        self.style_seg = Segmented([label for _, label in STYLE_TARGETS], index=self._style_target_index())
        self.style_seg.setToolTip("选择要调整哪一路字幕的样式：外翻中 = 悬浮窗下半部分的中文字幕；中翻外 = 悬浮窗上半部分的外语文字")
        cv.addWidget(self._row("调整方向", "两路字幕的样式分开保存，切换后下面各项只作用于所选方向",
                               [self.style_seg]))
        cv.addWidget(self._divider())

        st = self._style("sub")
        self.sl_font, row, self.lab_font = self._slider_row("字号", "主体字号（像素），原文小字和假名按比例自动缩放", 14, 34,
                                                            st["font_size"], lambda x: f"{x}px", self._on_font)
        cv.addWidget(row)
        cv.addWidget(self._divider())
        self.sl_lines, row, self.lab_lines = self._slider_row("显示行数", "译文最多显示几行（自动换行也计入，超出从最旧的行丢弃）；原文小字另算，最多 1 行，由「显示原文」开关单独控制", 1, 5,
                                                              st["max_lines"], lambda x: f"{x} 行", self._on_lines)
        cv.addWidget(row)
        cv.addWidget(self._divider())
        self.sl_alpha, row, self.lab_alpha = self._slider_row("背景不透明度", "数值越小越透明，越不挡画面", 10, 90,
                                                              st["bg_opacity"], lambda x: f"{x}%", self._on_alpha)
        cv.addWidget(row)
        cv.addWidget(self._divider())
        self.sl_width, row, self.lab_width = self._slider_row(
            "字幕框宽度", "预设的悬浮窗宽度（像素）；框宽度固定，里面的字幕文字会连续排版、自动换行铺满整行，句子之间用空格和句号稍微隔开",
            480, 1200, st["overlay_width"], lambda x: f"{x}px", self._on_width)
        cv.addWidget(row)
        cv.addWidget(self._divider())

        self.chk_src = Check("在译文下方显示")
        self.chk_furigana = Check("汉字上方标假名")
        cv.addWidget(self._row("显示原文", "显示原文小字方便对照；假名注音对外翻中的日语原文、以及中翻外译成日语时的译文汉字生效",
                               [self.chk_src, self.chk_furigana]))
        cv.addWidget(self._divider())

        self.btn_move = Btn("移动字幕", "standard", height=30, padx=12)
        self.btn_move.setCheckable(True)
        self.btn_preview = Btn("预览", "standard", height=30, padx=12)
        self.btn_clear = Btn("清空", "subtle", height=30, padx=10)
        cv.addWidget(self._row("位置与预览", "两路字幕各是一个独立悬浮窗、可分别拖动；点亮「移动字幕」后拖动当前方向（外翻中 / 中翻外）的悬浮窗，拖好再点一次锁定；「预览」按所选方向显示示例",
                               [self.btn_move, self.btn_preview, self.btn_clear]))
        return card

    def _section(self, title, mono, card):
        """设置页板块：大标题（左侧蓝色竖条 + 等宽小字注释）+ 下方卡片。"""
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(9)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(9)
        bar = QFrame()
        bar.setFixedSize(3, 16)
        bar.setStyleSheet(f"background: {ACCENT}; border: none; border-radius: 1.5px;")
        t = QLabel(title)
        t.setFont(font_ui(13, bold=True))
        t.setStyleSheet(f"color: {TEXT};")
        s = QLabel(mono)
        s.setFont(font_mono(7, letter_spacing=1.2))
        s.setStyleSheet(f"color: {TEXT_3};")
        head.addWidget(bar)
        head.addWidget(t)
        head.addSpacing(2)
        head.addWidget(s, 0, Qt.AlignmentFlag.AlignBottom)
        head.addStretch(1)
        v.addLayout(head)
        v.addWidget(card)
        return w

    def _glossary_card(self):
        card = Card()
        cv = QVBoxLayout(card)
        cv.setContentsMargins(18, 14, 18, 16)
        cv.setSpacing(8)
        hint = QLabel("每行一条：原文=译文，例如 A网站=A点")
        hint.setFont(font_ui(9))
        hint.setStyleSheet(f"color: {TEXT_2};")
        cv.addWidget(hint)
        self.gloss_edit = QPlainTextEdit()
        self.gloss_edit.setFixedHeight(88)
        self.gloss_edit.setPlaceholderText("A网站=A点\nB网站=B点")
        cv.addWidget(self.gloss_edit)
        return card

    def _prompt_card(self):
        card = Card()
        cv = QVBoxLayout(card)
        cv.setContentsMargins(18, 14, 18, 16)
        cv.setSpacing(8)
        hint = QLabel("按场景分别保存：游戏 / 直播 / 视频各一套，在主页「使用场景」切换。改动在下一次开始时生效。")
        hint.setFont(font_ui(9))
        hint.setStyleSheet(f"color: {TEXT_2};")
        hint.setWordWrap(True)
        cv.addWidget(hint)
        self.chk_terms = Check("启用无畏契约术语特化（中翻外）")
        cv.addWidget(self._row(
            "术语特化",
            "仅中翻外生效：内置特工 / 技能 / 枪械官方中·日·英名称，加入中翻外提示词、识别词表并校正输出；外翻中始终使用干净的原始提示词，不加术语表、不做替换；仅「使用场景：游戏」时生效",
            [self.chk_terms]))
        self.prompt_edit = QPlainTextEdit()
        self.prompt_edit.setFixedHeight(140)
        cv.addWidget(self.prompt_edit)
        return card

    def _proxy_card(self):
        card = Card()
        cv = QVBoxLayout(card)
        cv.setContentsMargins(18, 14, 18, 16)
        cv.setSpacing(8)
        hint = QLabel(
            "访问 Gemini 的代理。留空 = 自动（读系统代理 / 环境变量，并自动探测本机 7890、7897、"
            "10808、10809、1080 等常见代理端口，优先选能连通 Gemini 的）；也可手动填 "
            "http://127.0.0.1:7890，填 direct 强制直连。开游戏加速器时会自动绕过被加速器接管的直连路由。"
            "改动在下一次开始翻译 / 重连时生效。")
        hint.setFont(font_ui(9))
        hint.setStyleSheet(f"color: {TEXT_2};")
        hint.setWordWrap(True)
        cv.addWidget(hint)
        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText("自动（推荐）")
        self.proxy_edit.setClearButtonEnabled(True)
        cv.addWidget(self.proxy_edit)
        return card

    def _chat_card(self):
        card = Card()
        cv = QVBoxLayout(card)
        cv.setContentsMargins(20, 8, 20, 8)
        cv.setSpacing(0)

        self.chk_chat_ocr = Check("启用聊天框识别")
        cv.addWidget(self._row(
            "聊天框识别",
            "字幕翻译运行时自动识别游戏文字聊天框，玩家消息翻成简体中文后显示在悬浮窗下方聊天区（[聊天] 前缀）；"
            "系统消息与自动广播（システム/系统、ブロードキャスト/广播/播报等）会直接过滤。"
            "只在框选区域内容稳定变化后才发一次请求（用 gemini-3.5-flash-lite，失败回退 3.1-flash-lite；"
            "与整句重译共用每模型 13 次/分钟、480 次/24 小时的本地限流）",
            [self.chk_chat_ocr]))
        cv.addWidget(self._divider())
        self.btn_chat_key = Btn("F9", "standard", height=30, padx=12)
        self.btn_chat_key.setToolTip("聊天框框选热键（点击后按下新按键完成设置）")
        self.btn_chat_region = Btn("框选区域", "standard", height=30, padx=12)
        self.btn_chat_region.setToolTip("点击后在主屏拖动鼠标框选聊天消息区域；也可以随时按住框选热键直接框选")
        self.chat_region_label = QLabel("未框选")
        self.chat_region_label.setFont(font_mono(8))
        self.chat_region_label.setStyleSheet(f"color: {TEXT_3};")
        self.chat_region_label.setMinimumWidth(150)
        cv.addWidget(self._row(
            "框选聊天区域",
            "按住右侧热键出现全屏遮罩 → 拖动鼠标框出聊天消息区域 → 松开热键保存（Esc / 右键取消）；只想框选时，可随时长按热键重框。"
            "只在主屏生效，游戏请用无边框/窗口化全屏，否则遮罩可能被游戏盖住",
            [self.btn_chat_key, self.btn_chat_region, self.chat_region_label]))
        return card

    def _help_block(self, title, body):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(5)
        t = QLabel(title)
        t.setFont(font_ui(10, bold=True))
        t.setStyleSheet(f"color: {TEXT};")
        b = QLabel(body)
        b.setFont(font_ui(9))
        b.setWordWrap(True)
        b.setTextFormat(Qt.TextFormat.RichText)
        b.setStyleSheet(f"color: {TEXT_2};")
        v.addWidget(t)
        v.addWidget(b)
        return w

    def _help_card(self):
        card = Card()
        cv = QVBoxLayout(card)
        cv.setContentsMargins(20, 16, 20, 16)
        cv.setSpacing(0)
        cv.addWidget(self._help_block(
            "快速开始",
            "1. 在「实时翻译」页选好使用场景（游戏/直播/视频），确认音频来源和麦克风<br>"
            "2. 在「设置」页粘贴 Gemini API Key，点「保存」<br>"
            "3. 点「开始翻译」（或到 02 / 03 页单独启停对应方向），有人开口屏幕底部就出中文字幕<br>"
            "4. 外翻中字幕会先实时逐字出现，一句说完后再用整句重译结果替换（默认开启；config.json 里 sub_finalizer 改为 false 可关闭）"))
        cv.addSpacing(10)
        cv.addWidget(self._divider())
        cv.addSpacing(10)
        cv.addWidget(self._help_block(
            "只翻队友语音、不翻枪声（队麦模式）",
            "1. 准备一个虚拟输出设备：Steam 自带的 <b>Steam Streaming Speakers</b> 即可（不用装其它东西），"
            "也可以用 VB-CABLE 的 <b>CABLE Input</b> 或 VoiceMeeter；本软件会自动把它识别成 <b>[队麦] …</b> 来源；<br>"
            "2. 游戏内「设置 → 音频 → 语音聊天 → 输出设备」选这个虚拟设备（游戏主输出/耳机保持不变）；"
            "无畏契约、守望先锋 2、堡垒之夜、英雄联盟、Discord 等支持单独选语音输出设备的都适用；<br>"
            "3. 本软件音频来源选对应的 <b>[队麦] …</b>；队友原声会自动回放到你的默认耳机（不用再开 Windows 的侦听），"
            "音量在 02 页「回放音量」滑块调节（0 = 不回放）；<br>"
            "4. 系统默认输出请保持是耳机，不要设成那个虚拟设备。<br>"
            "CS2 / Apex / PUBG 等语音与音效混在同一进程的游戏系统无法拆分，只能整段翻译或改用 Discord 语音。"))
        cv.addSpacing(10)
        cv.addWidget(self._divider())
        cv.addSpacing(10)
        cv.addWidget(self._help_block(
            "常见问题",
            "反复「重连中…」：检查到 generativelanguage.googleapis.com 的网络<br>"
            "字幕不出现：看「音频电平」条是否随声音跳动，确认音频来源选对<br>"
            "游戏里按住说话没反应：先点 03 页「管理员重启」以管理员身份运行（游戏/反作弊权限更高时 Windows 会屏蔽普通权限读键）；仍不行再换触发键<br>"
            "字幕跑出屏幕：删掉 config.json 里的 overlay_x、overlay_y（中翻外为 voice_overlay_x、voice_overlay_y）后重启<br>"
            "会话到期：程序会自动续接，无需操作"))
        cv.addSpacing(10)
        cv.addWidget(self._divider())
        cv.addSpacing(10)
        cv.addWidget(self._help_block(
            "费用与隐私",
            "免费层 gemini-4-live-translate 约 20,000 TPM、未设每日次数，单路实时流用不满，可长期用。<br>"
            "免费层的音频会被 Google 用于改进产品且可能被人工审阅；介意隐私或商用请切付费层。"))
        return card

    def _page_settings(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        v.addWidget(self._page_header(
            "SETTINGS / 05", "设置",
            "API 密钥、字幕样式、术语与提示词、使用帮助都集中在这里。"))

        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        scroll.viewport().setStyleSheet("background: transparent;")

        body = QWidget()
        body.setObjectName("scrollBody")
        body.setStyleSheet("QWidget#scrollBody { background: transparent; }")
        bv = QVBoxLayout(body)
        bv.setContentsMargins(0, 0, 8, 12)
        bv.setSpacing(20)

        bv.addWidget(self._section("API 密钥", "GEMINI · AI STUDIO", self._card_key()))
        bv.addWidget(self._section("网络代理", "NETWORK PROXY", self._proxy_card()))
        self._sec_style = self._section("字幕样式", "SUBTITLE STYLE", self._style_card())
        bv.addWidget(self._sec_style)
        bv.addWidget(self._section("术语替换", "GLOSSARY", self._glossary_card()))
        bv.addWidget(self._section("翻译提示词", "SYSTEM INSTRUCTION", self._prompt_card()))

        row = QHBoxLayout()
        row.setSpacing(10)
        self.btn_save = Btn("保存设置", "accent", height=34, padx=18)
        row.addWidget(self.btn_save)
        row.addStretch(1)
        note = QLabel("所有改动自动写入 config.json")
        note.setFont(font_mono(7, letter_spacing=0.5))
        note.setStyleSheet(f"color: {TEXT_3};")
        row.addWidget(note)
        bv.addLayout(row)

        bv.addWidget(self._section("使用帮助", "GUIDE", self._help_card()))
        bv.addStretch(1)

        scroll.setWidget(body)
        self._settings_scroll = scroll
        v.addWidget(scroll, 1)
        return page

    # ================= 载入配置到界面 =================
    def _load_to_ui(self):
        self._reload_keys()
        self.gloss_edit.setPlainText(self.cfg.get("glossary", ""))
        self.prompt_edit.setPlainText(self.cfg.get("system_prompt", ""))
        self.proxy_edit.setText(self.cfg.get("proxy", ""))
        self.chk_terms.blockSignals(True)
        self.chk_terms.setChecked(bool(self.cfg.get("valorant_terms", True)))
        self.chk_terms.blockSignals(False)
        self._sync_style_seg()
        self._load_style_controls()
        self._sync_chat_ui()
        for seg in self._scene_segs:
            seg.setCurrentIndex(self._scene_index())
        self._sync_voice_lang()
        self._reload_devices()
        self._sync_voice_mode()
        # 字幕记录页首次进入时再建列表（_history_dirty 初始 True，进 04 页会刷新），
        # 避免启动时在隐藏页上渲染几百个条目拖慢启动

    def _on_nav(self, index):
        if index == PAGE_HISTORY:
            # 离开再回来时，未点「确定」的下拉选择作废，显示回已生效的天数
            self._sync_hist_days_combo()
            if self._history_dirty:
                self._refresh_history_view()
        # 先刷新目标页再切：截图滑动动画抓到的就是最新内容
        self.stack.slide_to(index)   # 新页从下方 88px 上滑归位（300ms）
        for i, item in enumerate(self.nav_items):
            item.set_active(i == index)

    # ---------- API Key 列表 ----------
    @staticmethod
    def _mask_key(k):
        k = (k or "").strip()
        if len(k) <= 8:
            return "…"
        return k[:7] + "…" + k[-4:]

    def _key_label(self, name, key):
        return f"{name} · {self._mask_key(key)}"

    def _reload_keys(self, select_index=None):
        self.key_combo.blockSignals(True)
        self.key_combo.clear()
        keys = self.cfg.get("api_keys", [])
        for item in keys:
            self.key_combo.addItem(self._key_label(item.get("name", "Key"), item["key"]), item["key"])
        idx = self.cfg.get("key_index", 0) if select_index is None else select_index
        if keys and 0 <= idx < len(keys):
            self.key_combo.setCurrentIndex(idx)
        else:
            self.key_combo.setCurrentIndex(-1)
            self.key_combo.setEditText("")
            # 环境变量 GEMINI_API_KEY 提供的 key：先放在输入框里，点保存才入库
            if not keys and self.cfg.get("api_key"):
                self.key_combo.setEditText(self.cfg["api_key"])
        self.key_combo.blockSignals(False)
        self._apply_key_echo()

    def _apply_key_echo(self):
        le = self.key_combo.lineEdit()
        if le is None:
            return
        if self.show_key.isChecked():
            le.setEchoMode(QLineEdit.EchoMode.Normal)
            return
        text = self.key_combo.currentText().strip()
        known = any(self.key_combo.itemText(i) == text for i in range(self.key_combo.count()))
        le.setEchoMode(QLineEdit.EchoMode.Normal if known else QLineEdit.EchoMode.Password)

    def _current_key(self):
        text = self.key_combo.currentText().strip()
        for i in range(self.key_combo.count()):
            if self.key_combo.itemText(i) == text:
                return (self.key_combo.itemData(i) or "").strip()
        return text

    def _add_or_select_key(self, text):
        """把 text 存成一条（已存在则选中），返回名称。"""
        text = (text or "").strip()
        keys = self.cfg.setdefault("api_keys", [])
        for i, item in enumerate(keys):
            if item["key"] == text or self._key_label(item.get("name", "Key"), item["key"]) == text:
                self.cfg["key_index"] = i
                self.cfg["api_key"] = item["key"]
                save_config(self.cfg)
                self._reload_keys(i)
                return item.get("name", "Key")
        names = {k.get("name", "") for k in keys}
        if not keys:
            name = "AI Studio"
        else:
            n = len(keys) + 1
            while f"Key {n}" in names:
                n += 1
            name = f"Key {n}"
        keys.append({"name": name, "key": text})
        self.cfg["key_index"] = len(keys) - 1
        self.cfg["api_key"] = text
        save_config(self.cfg)
        self._reload_keys(len(keys) - 1)
        return name

    def _save_key(self):
        text = self.key_combo.currentText().strip()
        if not text:
            QMessageBox.warning(self, "没有内容", "请先在输入框里粘贴 Gemini API Key。")
            return
        existed = any(k["key"] == self._current_key() for k in self.cfg.get("api_keys", []))
        name = self._add_or_select_key(text)
        self._notify_idle(f"已选择「{name}」" if existed else f"已保存「{name}」")

    def _wire_drop(self, combo, btn, kind):
        """把下拉按钮和列表绑定：列表收起时箭头自动复位。"""
        self._popup_map[combo.view()] = (combo, btn, kind)

    def _toggle_popup(self, combo, btn, kind):
        if combo.count() == 0:
            if kind == "key":
                msg = "还没有保存的 Key：粘贴后点「保存」"
            elif kind == "voicemic":
                msg = "没有找到可用的麦克风"
            elif kind == "histdays":
                msg = "没有可选的保留天数"
            else:
                msg = "没有找到可用的音频设备"
            self._notify_idle(msg)
            return
        if combo.view().isVisible():
            combo.hidePopup()
            btn.set_open(False)
            self._popup_seen[kind] = 0.0
            return
        # 列表刚被这一次点击关掉时不要再弹开（否则第二次按按钮会「关不掉」）
        if time.time() - self._popup_seen.get(kind, 0.0) < 0.45:
            return
        combo.showPopup()
        visible = combo.view().isVisible()
        btn.set_open(visible)
        if visible:
            self._popup_seen[kind] = time.time()

    def _sync_popup_state(self):
        now = time.time()
        for view, (combo, btn, kind) in self._popup_map.items():
            vis = view.isVisible()
            if vis:
                self._popup_seen[kind] = now
            if btn._open != vis:
                btn.set_open(vis)

    def _toggle_key_popup(self):
        self._toggle_popup(self.key_combo, self.btn_key_drop, "key")

    def eventFilter(self, obj, event):  # noqa: N802
        et = event.type()
        if self._capturing_chat_key:
            if et == QEvent.Type.KeyPress:
                if event.isAutoRepeat():
                    return True
                if event.key() == Qt.Key.Key_Escape:
                    self._cancel_chat_key_capture()
                else:
                    vk = int(event.nativeVirtualKey() or 0)
                    if vk:
                        self._finish_chat_key_capture(vk)
                    else:
                        self._cancel_chat_key_capture()
                return True
            if et == QEvent.Type.KeyRelease:
                return True
            if et == QEvent.Type.MouseButtonPress:
                btn = event.button()
                if btn == Qt.MouseButton.BackButton:
                    self._finish_chat_key_capture(hotkey.MOUSE_BACK_VK)
                elif btn == Qt.MouseButton.ForwardButton:
                    self._finish_chat_key_capture(hotkey.MOUSE_FWD_VK)
                elif btn == Qt.MouseButton.LeftButton:
                    self._cancel_chat_key_capture()
                return True
        if self._capturing_ptt:
            if et == QEvent.Type.KeyPress:
                if event.isAutoRepeat():
                    return True
                if event.key() == Qt.Key.Key_Escape:
                    self._cancel_ptt_key_capture()
                else:
                    vk = int(event.nativeVirtualKey() or 0)
                    if vk:
                        self._finish_ptt_key_capture(vk)
                    else:
                        self._cancel_ptt_key_capture()
                return True
            if et == QEvent.Type.KeyRelease:
                return True
            if et == QEvent.Type.MouseButtonPress:
                btn = event.button()
                if btn == Qt.MouseButton.BackButton:
                    self._finish_ptt_key_capture(hotkey.MOUSE_BACK_VK)
                elif btn == Qt.MouseButton.ForwardButton:
                    self._finish_ptt_key_capture(hotkey.MOUSE_FWD_VK)
                elif btn == Qt.MouseButton.LeftButton:
                    self._cancel_ptt_key_capture()
                return True
        combos = {getattr(self, "device_combo", None): "device",
                  getattr(self, "device_combo2", None): "device",
                  getattr(self, "voice_mic_combo", None): "voicemic",
                  getattr(self, "voice_mic_combo2", None): "voicemic",
                  getattr(self, "hist_days_combo", None): "histdays"}
        kind = combos.get(obj)
        if kind is not None:
            if et in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                      QEvent.Type.MouseButtonDblClick):
                # 这些下拉框本身不响应鼠标点击（只能点右侧箭头或滚轮切换）
                return True
            if et == QEvent.Type.Wheel and not obj.view().isVisible():
                dy = event.angleDelta().y()
                if dy != 0:
                    self._wheel_combo(obj, kind, -1 if dy > 0 else 1)
                return True
        return super().eventFilter(obj, event)

    def _on_key_activated(self, index):
        keys = self.cfg.get("api_keys", [])
        if index < 0 or index >= len(keys):
            return
        if self.key_combo.currentIndex() != index:
            self.key_combo.setCurrentIndex(index)
        self.cfg["key_index"] = index
        self.cfg["api_key"] = keys[index]["key"]
        save_config(self.cfg)
        self._apply_key_echo()
        self._notify_idle(f"已切换到「{keys[index].get('name', 'Key')}」")

    # ---------- 音频设备列表 ----------
    def _reload_devices(self, announce=False):
        if not self.running:
            reset_shared_pyaudio()   # 没在跑时重建 PortAudio 实例，重新枚举（热插拔）设备
        cur = (self._device_combos[0].currentData() if self._device_combos else "") or ""
        saved = self.cfg.get("device_key", "")
        devices = list_devices()
        keys = [d["key"] for d in devices]
        sel = 0
        for pref in (cur, saved):
            if pref and pref in keys:
                sel = keys.index(pref)
                break
        for combo in self._device_combos:
            combo.blockSignals(True)
            combo.clear()
            for d in devices:
                combo.addItem(d["label"], d["key"])
            if devices:
                combo.setCurrentIndex(sel)
            combo.blockSignals(False)
        self._update_device_note()
        self._reload_voice_mics()
        if announce:
            self._notify_idle(f"已刷新音频设备 · 共 {len(devices)} 个 / 麦克风 {self.voice_mic_combo.count()} 个")

    def _toggle_device_popup(self):
        self._toggle_popup(self.device_combo, self.btn_device_drop, "device")

    def _update_device_note(self):
        if not self._device_combos:
            return
        key = self._device_combos[0].currentData() or ""
        home = getattr(self, "device_note", None)
        page2 = getattr(self, "device_note2", None)
        if is_team_voice_key(key):
            if home is not None:
                home.setText("队麦模式：只采集这个虚拟设备里的队友语音，并自动回放到默认耳机（02 页可调回放音量）。")
                home.setStyleSheet(f"color: {ACCENT};")
            if page2 is not None:
                page2.setText("队麦模式：只翻队友语音；游戏「语音聊天 → 输出设备」也要选它，原声会自动回放到默认耳机。")
                page2.setStyleSheet(f"color: {ACCENT};")
        elif key.startswith("input:"):
            text, color = "当前是麦克风输入：听不到电脑里播放的声音，请切回带 ★ 的 [电脑声音]。", WARN
            for note in (home, page2):
                if note is not None:
                    note.setText(text)
                    note.setStyleSheet(f"color: {color};")
        elif key.startswith("loopback:"):
            if home is not None:
                home.setText("当前在听这个输出设备的声音（回环采集）。")
                home.setStyleSheet(f"color: {TEXT_3};")
            if page2 is not None:
                page2.setText("字幕翻译会用这个音频来源采集电脑里播放的声音。")
                page2.setStyleSheet(f"color: {TEXT_3};")
        else:
            for note in (home, page2):
                if note is not None:
                    note.setText("")
                    note.setStyleSheet(f"color: {TEXT_3};")
        self._sync_team_monitor_ui()

    def _on_device_activated(self, index):
        combo = self.sender()
        if combo not in self._device_combos:
            combo = self._device_combos[0]
        if index < 0:
            return
        self._set_device_key(combo.itemData(index) or "")

    def _set_device_key(self, key):
        """切换音频来源：写配置、同步首页与 02 页的下拉框、刷新提示。"""
        self.cfg["device_key"] = key
        save_config(self.cfg)
        for combo in self._device_combos:
            idx = combo.findData(key)
            if idx >= 0:
                combo.blockSignals(True)
                combo.setCurrentIndex(idx)
                combo.blockSignals(False)
        self._update_device_note()
        log.info("device_key -> %s", key)
        label = self._device_combos[0].currentText() if self._device_combos else ""
        if key.startswith("input:"):
            self._notify_idle("音频来源：麦克风输入（听不到电脑声音）")
        else:
            self._notify_idle(f"音频来源：{(label or '未选择')[:26]}")

    # ---------- 语音输入：麦克风列表 ----------

    def _reload_voice_mics(self):
        cur = ""
        if self._voice_mic_combos:
            cur = self._voice_mic_combos[0].currentData() or ""
        saved = self.cfg.get("voice_mic_key", "")
        mics = list_inputs()
        keys = [m["key"] for m in mics]
        sel = 0
        for pref in (cur, saved):
            if pref and pref in keys:
                sel = keys.index(pref)
                break
        for combo in self._voice_mic_combos:
            combo.blockSignals(True)
            combo.clear()
            for m in mics:
                combo.addItem(m["label"], m["key"])
            if mics:
                combo.setCurrentIndex(sel)
            combo.blockSignals(False)
        self._update_voice_mic_note()

    def _toggle_voice_mic_popup(self):
        self._toggle_popup(self.voice_mic_combo, self.btn_voice_mic_drop, "voicemic")

    def _sync_voice_mic_combos(self, key):
        for combo in self._voice_mic_combos:
            idx = combo.findData(key)
            if idx >= 0:
                combo.blockSignals(True)
                combo.setCurrentIndex(idx)
                combo.blockSignals(False)

    def _update_voice_mic_note(self):
        no_mic = (not self._voice_mic_combos) or self._voice_mic_combos[0].count() == 0
        for note in self._voice_mic_notes:
            if no_mic:
                note.setText("没有找到麦克风：请检查系统录音设备，或点「刷新」重新扫描。")
                note.setStyleSheet(f"color: {WARN};")
            elif self._voice_input_mode() == "ptt":
                note.setText(f"语音输入会用这个麦克风；按住 {self._ptt_key_name()} 说话，松开即把这段外语复制到剪贴板。")
                note.setStyleSheet(f"color: {TEXT_3};")
            else:
                note.setText("语音输入会用这个麦克风采集你说的中文。")
                note.setStyleSheet(f"color: {TEXT_3};")

    def _set_voice_mic_key(self, key):
        self.cfg["voice_mic_key"] = key
        save_config(self.cfg)
        self._sync_voice_mic_combos(key)
        self._update_voice_mic_note()
        log.info("voice_mic_key -> %s", key)
        if not self.running and not self.voice_running:
            label = self.voice_mic_combo.currentText() if self._voice_mic_combos else ""
            self._set_status("idle", f"语音输入麦克风：{(label or '默认输入')[:26]}")

    def _on_voice_mic_activated(self, index):
        combo = self.sender()
        if combo not in self._voice_mic_combos:
            combo = self._voice_mic_combos[0]
        if index < 0:
            return
        self._set_voice_mic_key(combo.itemData(index) or "")

    def _wheel_combo(self, combo, kind, steps):
        """滚轮切换下拉框选项（循环）。"""
        n = combo.count()
        if n == 0 or not combo.isEnabled():
            return
        combo.setCurrentIndex((combo.currentIndex() + steps) % n)
        if kind == "device":
            self._set_device_key(combo.currentData() or "")
        elif kind == "voicemic":
            self._set_voice_mic_key(combo.currentData() or "")

    # ================= 托盘 =================
    def _build_tray(self):
        self.tray = QSystemTrayIcon(self.icon, self)
        self.tray.setToolTip("KOEVRA")
        menu = QMenu()
        self.act_show_win = QAction("显示主窗口", self)
        self.act_toggle_overlay = QAction("显示/隐藏字幕", self)
        self.act_quit = QAction("退出", self)
        menu.addAction(self.act_show_win)
        menu.addAction(self.act_toggle_overlay)
        menu.addSeparator()
        menu.addAction(self.act_quit)
        self.tray.setContextMenu(menu)
        self.act_show_win.triggered.connect(self._show_from_tray)
        self.act_toggle_overlay.triggered.connect(self._toggle_overlay_visible)
        self.act_quit.triggered.connect(self._quit)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    # ================= 信号连接 =================
    def _connect_signals(self):
        self.btn_start.clicked.connect(self._start)
        self.btn_stop.clicked.connect(self._stop)
        self.btn_refresh.clicked.connect(lambda: self._reload_devices(announce=True))
        self.device_combo.activated.connect(self._on_device_activated)
        self.btn_device_drop.clicked.connect(self._toggle_device_popup)
        self.btn_device_drop2.clicked.connect(
            lambda: self._toggle_popup(self.device_combo2, self.btn_device_drop2, "device"))
        self.btn_refresh2.clicked.connect(lambda: self._reload_devices(announce=True))
        self.device_combo2.activated.connect(self._on_device_activated)
        self.btn_save_key.clicked.connect(self._save_key)
        self.btn_key_drop.clicked.connect(self._toggle_key_popup)
        self.key_combo.activated.connect(self._on_key_activated)
        self.key_combo.editTextChanged.connect(lambda _t: self._apply_key_echo())
        self.btn_clear.clicked.connect(self._clear)
        self.btn_preview.clicked.connect(self._preview)
        self.btn_save.clicked.connect(self._save_all)
        self.btn_move.toggled.connect(self._on_move_toggled)
        self.show_key.toggled.connect(lambda _on: self._apply_key_echo())
        self.chk_src.toggled.connect(self._on_show_src)
        self.chk_furigana.toggled.connect(self._on_furigana)
        self.chk_terms.toggled.connect(self._on_terms_changed)
        self.chk_chat_ocr.toggled.connect(self._on_chat_enabled)
        self.btn_chat_key.clicked.connect(self._start_chat_key_capture)
        self.btn_chat_region.clicked.connect(lambda: self._start_chat_region_select(manual=True))
        self.scene_seg.changed.connect(self._on_scene_changed)
        self.team_monitor_slider.valueChanged.connect(self._on_team_monitor_volume)
        self.scene_seg2.changed.connect(self._on_scene_changed)
        self.style_seg.changed.connect(self._on_style_target_changed)
        self.btn_sub_style.clicked.connect(lambda: self._goto_style("sub"))
        self.btn_voice_style.clicked.connect(lambda: self._goto_style("voice"))
        self.hist_dir_seg.changed.connect(self._on_history_dir_changed)
        self.btn_hist_days_drop.clicked.connect(
            lambda: self._toggle_popup(self.hist_days_combo, self.btn_hist_days_drop, "histdays"))
        self.btn_hist_days_apply.clicked.connect(self._apply_history_days)
        self.btn_hist_export.clicked.connect(self._on_history_export)
        self.btn_hist_refresh.clicked.connect(self._refresh_history_view)
        self.btn_hist_clear.clicked.connect(self._on_history_clear)
        for seg in self._voice_lang_segs:
            seg.changed.connect(self._on_voice_lang_changed)
        self.btn_voice_mic_drop.clicked.connect(self._toggle_voice_mic_popup)
        self.btn_voice_mic_refresh.clicked.connect(lambda: self._reload_devices(announce=True))
        self.voice_mic_combo.activated.connect(self._on_voice_mic_activated)
        self.btn_voice_mic_drop2.clicked.connect(
            lambda: self._toggle_popup(self.voice_mic_combo2, self.btn_voice_mic_drop2, "voicemic"))
        self.btn_voice_mic_refresh2.clicked.connect(lambda: self._reload_devices(announce=True))
        self.voice_mic_combo2.activated.connect(self._on_voice_mic_activated)
        self.voice_mode_seg2.changed.connect(self._on_voice_mode_changed)
        self.btn_ptt_key.clicked.connect(self._start_ptt_key_capture)
        if self.btn_admin is not None:
            self.btn_admin.clicked.connect(self._on_admin_restart)
        self.btn_sub_start.clicked.connect(self._start_sub)
        self.btn_sub_stop.clicked.connect(self._stop_sub)
        self.btn_voice_start.clicked.connect(self._start_voice)
        self.btn_voice_stop.clicked.connect(self._stop_voice)
        self.gloss_edit.textChanged.connect(self._on_glossary_changed)
        self.prompt_edit.textChanged.connect(self._on_prompt_changed)
        self.proxy_edit.editingFinished.connect(self._on_proxy_changed)
        self.overlay.geometry_changed.connect(lambda x, y, w: self._on_overlay_moved("sub", x, y, w))
        self.overlay_v.geometry_changed.connect(lambda x, y, w: self._on_overlay_moved("voice", x, y, w))

    # ================= 配置回调 =================
    # ---------- 字幕样式：外翻中（sub）/ 中翻外（voice）各一套 ----------
    def _style(self, key=None):
        """取某一路字幕的样式字典（不传 key 取当前设置页正在调整的那一路）。"""
        key = key or self.cfg.get("style_target", "sub")
        if key not in ("sub", "voice"):
            key = "sub"
        styles = self.cfg.setdefault("styles", {})
        st = styles.get(key)
        if not isinstance(st, dict):
            st = {k: self.cfg.get(k, d) for k, d in STYLE_DEFAULTS.items()}
            styles[key] = st
        return st

    def _style_target_index(self):
        key = self.cfg.get("style_target", "sub")
        for i, (code, _label) in enumerate(STYLE_TARGETS):
            if code == key:
                return i
        return 0

    def _sync_style_seg(self):
        if hasattr(self, "style_seg"):
            self.style_seg.setCurrentIndex(self._style_target_index())

    def _load_style_controls(self):
        """把当前选中方向的样式值灌进设置页的字幕样式控件（不触发回调）。"""
        if not hasattr(self, "sl_font"):
            return
        st = self._style()
        rows = ((self.sl_font, self.lab_font, "font_size", lambda x: f"{x}px", 14, 34),
                (self.sl_lines, self.lab_lines, "max_lines", lambda x: f"{x} 行", 1, 5),
                (self.sl_alpha, self.lab_alpha, "bg_opacity", lambda x: f"{x}%", 10, 90),
                (self.sl_width, self.lab_width, "overlay_width", lambda x: f"{x}px", 480, 1200))
        for sl, lab, key, fmt, lo, hi in rows:
            val = max(lo, min(hi, int(st.get(key, lo))))
            sl.blockSignals(True)
            sl.setValue(val)
            sl.blockSignals(False)
            lab.setText(fmt(val))
        for chk, key in ((self.chk_src, "show_source"), (self.chk_furigana, "furigana")):
            chk.blockSignals(True)
            chk.setChecked(bool(st.get(key, True)))
            chk.blockSignals(False)

    def _on_style_target_changed(self, index):
        if index < 0 or index >= len(STYLE_TARGETS):
            return
        self.style_seg.setCurrentIndex(index)
        key, label = STYLE_TARGETS[index]
        if key == self.cfg.get("style_target", "sub"):
            return
        self._release_move_mode()   # 正在拖旧方向的悬浮窗时先锁回去
        self.cfg["style_target"] = key
        save_config(self.cfg)
        self._sync_style_seg()
        self._load_style_controls()
        log.info("style_target -> %s (%s)", key, label)

    def _goto_style(self, target):
        """从 02 / 03 页跳到「设置 → 字幕样式」，并切到对应方向。"""
        if target in ("sub", "voice"):
            self._release_move_mode()
            self.cfg["style_target"] = target
            save_config(self.cfg)
        self._sync_style_seg()
        self._load_style_controls()
        self._on_nav(PAGE_SETTINGS)

        def _scroll():
            try:
                y = max(0, self._sec_style.mapTo(self._settings_scroll.widget(), self._sec_style.rect().topLeft()).y() - 6)
                self._settings_scroll.verticalScrollBar().setValue(y)
            except Exception:
                pass
        QTimer.singleShot(0, _scroll)

    def _on_font(self, v):
        self._style()["font_size"] = v
        self._apply_overlay_style()
        save_config(self.cfg)

    def _on_lines(self, v):
        self._style()["max_lines"] = v
        if self.cfg.get("style_target", "sub") == "voice":
            self.voice_buf.set_max_lines(v)
        else:
            self.buf.set_max_lines(v)
        self._apply_overlay_style()   # 预览中也能立刻按新行数重排
        self._refresh_overlay()
        save_config(self.cfg)

    def _on_alpha(self, v):
        self._style()["bg_opacity"] = v
        self._apply_overlay_style()
        save_config(self.cfg)

    def _on_width(self, v):
        self._style()["overlay_width"] = v
        self._apply_overlay_style()
        save_config(self.cfg)

    def _on_show_src(self, on):
        self._style()["show_source"] = bool(on)
        self._apply_overlay_style()
        save_config(self.cfg)

    def _on_furigana(self, on):
        self._style()["furigana"] = bool(on)
        self._apply_overlay_style()
        save_config(self.cfg)

    def _on_terms_changed(self, on):
        self.cfg["valorant_terms"] = bool(on)
        save_config(self.cfg)
        self._refresh_overlay()
        self._notify_idle("术语特化已保存（仅中翻外生效），下一次开始翻译生效")

    # ---------- 无畏契约术语特化 ----------
    def _terms_enabled(self, target=None):
        """术语特化只用于中翻外（目标语言不是中文）。
        外翻中始终让模型吃最干净的输入：原始提示词、基础报点词表，不做名称替换。"""
        if target in ("zh-CN", "zh"):
            return False
        return bool(self.cfg.get("valorant_terms", True)) and self.cfg.get("scenario", "game") == "game"

    def _terms_prompt(self, target="zh-CN"):
        """把内置术语表追加到给定提示词（仅中翻外、游戏场景且开关打开）。"""
        block = valorant_terms.prompt_block(target) if self._terms_enabled(target) else ""
        return block

    def _prompt_with_terms(self, prompt, target="zh-CN"):
        base = (prompt or "").strip()
        block = self._terms_prompt(target)
        if not block:
            return base
        return (base + "\n\n" + block) if base else block

    def _apply_voice_terms(self, text):
        target = self.cfg.get("voice_target", "ja-JP")
        if not text or not self._terms_enabled(target):
            return text
        return valorant_terms.normalize_for_target(text, target)

    def _on_glossary_changed(self):
        self.cfg["glossary"] = self.gloss_edit.toPlainText()
        self._refresh_overlay()
        save_config(self.cfg)

    def _on_prompt_changed(self):
        self.cfg["system_prompt"] = self.prompt_edit.toPlainText()
        prompts = self.cfg.setdefault("prompts", {})
        prompts[self.cfg.get("scenario", "game")] = self.cfg["system_prompt"]
        if self.running and self.client is not None:
            self.client.system_prompt = self.cfg["system_prompt"]
        save_config(self.cfg)

    def _on_proxy_changed(self):
        val = self.proxy_edit.text().strip()
        if val == (self.cfg.get("proxy") or ""):
            return
        self.cfg["proxy"] = val
        save_config(self.cfg)
        import netproxy
        netproxy.invalidate()
        try:
            from ptt_translator import HTTP_POOL
            HTTP_POOL.drop_all()
        except Exception:
            pass
        self._notify_idle("代理设置已保存，下一次开始翻译 / 重连时生效")

    # ---------- 使用场景（游戏 / 直播 / 视频） ----------
    def _scene_index(self):
        cur = self.cfg.get("scenario", "game")
        for i, (code, _label) in enumerate(SCENES):
            if code == cur:
                return i
        return 0

    def _on_scene_changed(self, index):
        if index < 0 or index >= len(SCENES):
            return
        for seg in self._scene_segs:
            seg.setCurrentIndex(index)
        old = self.cfg.get("scenario", "game")
        new = SCENES[index][0]
        if new == old:
            return
        prompts = self.cfg.setdefault("prompts", {})
        prompts[old] = self.prompt_edit.toPlainText()
        self.cfg["scenario"] = new
        if not prompts.get(new, "").strip():
            prompts[new] = DEFAULT_PROMPTS.get(new, "")
        self.prompt_edit.blockSignals(True)
        self.prompt_edit.setPlainText(prompts[new])
        self.prompt_edit.blockSignals(False)
        self.cfg["system_prompt"] = prompts[new]
        save_config(self.cfg)
        log.info("scenario -> %s", new)
        self._notify_idle(f"使用场景已切换为{SCENES[index][1]}，重新开始翻译后生效")

    def _on_overlay_moved(self, kind, x, y, w):
        kx, ky = ("voice_overlay_x", "voice_overlay_y") if kind == "voice" else ("overlay_x", "overlay_y")
        self.cfg[kx] = int(x)
        self.cfg[ky] = int(y)
        save_config(self.cfg)

    def _overlay_for(self, kind):
        return self.overlay_v if kind == "voice" else self.overlay

    # ================= 聊天框识别（热键框选 + 区域变化检测 + 视觉 OCR/翻译） =================
    def _chat_vk(self):
        try:
            v = int(self.cfg.get("chat_hotkey", 0x78))
        except (TypeError, ValueError):
            v = 0x78
        return v if 1 <= v <= 254 else 0x78

    def _chat_key_name(self):
        return hotkey.vk_name(self._chat_vk())

    def _chat_region(self):
        reg = self.cfg.get("chat_region")
        if isinstance(reg, (list, tuple)) and len(reg) == 4:
            try:
                x, y, w, h = [int(v) for v in reg]
                if w >= 40 and h >= 24:
                    return [x, y, w, h]
            except (TypeError, ValueError):
                pass
        return None

    def _chat_enabled(self):
        return bool(self.cfg.get("chat_ocr_enabled", True))

    def _sync_chat_ui(self):
        if not hasattr(self, "chk_chat_ocr"):
            return
        self.chk_chat_ocr.blockSignals(True)
        self.chk_chat_ocr.setChecked(self._chat_enabled())
        self.chk_chat_ocr.blockSignals(False)
        self.btn_chat_key.setText(self._chat_key_name())
        reg = self._chat_region()
        if reg:
            self.chat_region_label.setText(f"{reg[2]}×{reg[3]} @ {reg[0]},{reg[1]}")
            self.chat_region_label.setStyleSheet(f"color: {ACCENT};")
        else:
            self.chat_region_label.setText("未框选")
            self.chat_region_label.setStyleSheet(f"color: {TEXT_3};")

    def _on_chat_enabled(self, on):
        on = bool(on)
        self.cfg["chat_ocr_enabled"] = on
        save_config(self.cfg)
        self._chat_baseline = None
        self._chat_dirty_sig = None
        self._chat_sync_timer()
        if on and not self._chat_region():
            self._notify_idle(f"聊天框识别已开启：按住 {self._chat_key_name()} 拖动框选聊天区域")

    def _start_chat_key_capture(self):
        if self._capturing_ptt or self._capturing_chat_key:
            return
        self._capturing_chat_key = True
        self.btn_chat_key.setText("请按新按键…")
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        self.btn_chat_key.setFocus()

    def _cancel_chat_key_capture(self):
        if not self._capturing_chat_key:
            return
        self._capturing_chat_key = False
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        if hasattr(self, "btn_chat_key"):
            self.btn_chat_key.setText(self._chat_key_name())

    def _finish_chat_key_capture(self, vk):
        self._capturing_chat_key = False
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        try:
            vk = int(vk)
        except (TypeError, ValueError):
            self._sync_chat_ui()
            return
        if not (1 <= vk <= 254):
            self._sync_chat_ui()
            return
        self.cfg["chat_hotkey"] = vk
        save_config(self.cfg)
        self._chat_key_down = bool(hotkey.is_down(vk))   # 防止设置完还按着立刻弹出遮罩
        log.info("chat_hotkey -> %s (%d)", hotkey.vk_name(vk), vk)
        self._sync_chat_ui()
        self._notify_idle(f"聊天框框选热键已设为 {hotkey.vk_name(vk)}")

    def _poll_chat_hotkey(self):
        if self._capturing_ptt or self._capturing_chat_key:
            self._chat_key_down = bool(hotkey.is_down(self._chat_vk()))
            return
        down = bool(hotkey.is_down(self._chat_vk()))
        rising = down and not self._chat_key_down
        self._chat_key_down = down
        if rising and self._chat_enabled() and self._chat_selector is None:
            self._start_chat_region_select(manual=False)

    def _start_chat_region_select(self, manual=False):
        if self._chat_selector is not None or not chat_ocr._HAS_QT:
            return
        vk = self._chat_vk()
        sel = RegionSelector(vk, hotkey.vk_name(vk), require_key=not manual)
        sel.selected.connect(self._on_chat_region_selected)
        sel.cancelled.connect(self._on_chat_region_cancelled)
        self._chat_selector = sel
        self._chat_poll_timer.stop()
        sel.start()
        log.info("chat region select start (manual=%s)", bool(manual))

    def _cleanup_chat_selector(self):
        sel = self._chat_selector
        self._chat_selector = None
        if sel is not None:
            try:
                sel.close()
                sel.deleteLater()
            except Exception:
                pass
        self._chat_sync_timer()

    def _on_chat_region_selected(self, rect):
        try:
            x, y, w, h = [int(v) for v in rect]
        except (TypeError, ValueError):
            self._cleanup_chat_selector()
            return
        self.cfg["chat_region"] = [x, y, w, h]
        save_config(self.cfg)
        self._chat_baseline = None
        self._chat_dirty_sig = None
        self._chat_dirty_since = 0.0
        log.info("chat_region -> %d,%d %dx%d", x, y, w, h)
        self._cleanup_chat_selector()
        self._sync_chat_ui()
        self._notify_idle(f"聊天框区域已保存：{w}×{h}（字幕翻译运行时自动识别）")

    def _on_chat_region_cancelled(self):
        log.info("chat region select cancelled")
        self._cleanup_chat_selector()
        self._notify_idle("已取消框选聊天框区域")

    def _chat_sync_timer(self):
        if not hasattr(self, "_chat_poll_timer"):
            return
        want = bool(self.running and self._chat_enabled() and self._chat_region()
                    and self._chat_selector is None)
        if want:
            if not self._chat_poll_timer.isActive():
                self._chat_poll_timer.start()
        else:
            self._chat_poll_timer.stop()
            self._chat_baseline = None
            self._chat_dirty_sig = None
            self._chat_dirty_since = 0.0

    def _chat_reset_track(self):
        self._chat_lines = []
        self._chat_seen.clear()
        self._chat_baseline = None
        self._chat_dirty_sig = None
        self._chat_dirty_since = 0.0
        self._chat_busy = False
        self._chat_seq += 1

    def _grab_chat_pixmap(self, region):
        """截取区域坐标对应的屏幕图像（处理高 DPI 缩放）；失败返回 None。"""
        try:
            x, y, w, h = [int(v) for v in region]
        except (TypeError, ValueError):
            return None
        scr = QGuiApplication.screenAt(QPoint(x + w // 2, y + h // 2)) or QGuiApplication.primaryScreen()
        if scr is None:
            return None
        sg = scr.geometry()
        rect = QRect(x, y, w, h).intersected(sg)
        if rect.width() < 8 or rect.height() < 8:
            return None
        full = scr.grabWindow(0)
        if full.isNull() or sg.width() <= 0 or sg.height() <= 0:
            return None
        sx = full.width() / float(sg.width())
        sy = full.height() / float(sg.height())
        px = int(round((rect.x() - sg.x()) * sx))
        py = int(round((rect.y() - sg.y()) * sy))
        pw = int(round(rect.width() * sx))
        ph = int(round(rect.height() * sy))
        px = max(0, min(px, full.width() - 1))
        py = max(0, min(py, full.height() - 1))
        pw = max(1, min(pw, full.width() - px))
        ph = max(1, min(ph, full.height() - py))
        crop = full.copy(px, py, pw, ph)
        return None if crop.isNull() else crop

    def _chat_signature(self):
        region = self._chat_region()
        if not region:
            return None
        pix = self._grab_chat_pixmap(region)
        if pix is None:
            return None
        img = pix.toImage().scaled(
            64, 32, Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation).convertToFormat(QImage.Format.Format_Grayscale8)
        bpl = img.bytesPerLine()
        raw = bytes(img.constBits())
        out = bytearray()
        for row in range(32):
            start = row * bpl
            out.extend(raw[start:start + 64])
        return bytes(out)

    @staticmethod
    def _chat_changed(a, b):
        if a is None or b is None or a == b:
            return False
        diff = 0
        for x, y in zip(a, b):
            if abs(x - y) >= 18:
                diff += 1
                if diff >= 4:      # 至少 4 个缩略格变化才算内容变化（忽略光标闪烁等）
                    return True
        return False

    def _chat_poll(self):
        if not (self.running and self._chat_enabled() and self._chat_region()):
            return
        if self._chat_selector is not None or self._chat_busy or not self._current_key():
            return
        try:
            sig = self._chat_signature()
        except Exception:
            sig = None
        if sig is None:
            return
        now = time.time()
        if self._chat_baseline is None:
            self._chat_baseline = sig
            return
        if not self._chat_changed(self._chat_baseline, sig):
            self._chat_dirty_sig = None
            return
        if self._chat_dirty_sig is None or self._chat_changed(self._chat_dirty_sig, sig):
            self._chat_dirty_sig = sig
            self._chat_dirty_since = now
            return
        if now - self._chat_dirty_since < 0.45:
            return
        if now - self._chat_last_call < 4.0:
            return
        if self._fire_chat_ocr():
            self._chat_baseline = sig
            self._chat_dirty_sig = None

    def _fire_chat_ocr(self):
        region = self._chat_region()
        key = self._current_key()
        if not region or not key or self._chat_busy:
            return False
        pix = self._grab_chat_pixmap(region)
        if pix is None:
            return False
        w, h = pix.width(), pix.height()
        factor = min(2.0, 1600.0 / float(max(1, w, h)))
        if abs(factor - 1.0) > 0.05:
            pix = pix.scaled(max(1, int(round(w * factor))), max(1, int(round(h * factor))),
                             Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        buf = QBuffer()
        if not buf.open(QIODevice.OpenModeFlag.WriteOnly):
            return False
        ok = pix.save(buf, "PNG")
        png = bytes(buf.data())
        buf.close()
        if not ok or not png:
            return False
        self._chat_seq += 1
        seq = self._chat_seq
        self._chat_busy = True
        self._chat_last_call = time.time()
        log.info("chat ocr request #%d crop=%dx%d %.0fKB", seq, w, h, len(png) / 1024.0)
        worker = ChatOcrThread(
            seq, png, key, self.cfg.get("proxy", ""),
            on_done=lambda s, m, e: self.chat_ocr_done.emit(s, m, e))
        worker.start()
        return True

    def _on_chat_ocr_done(self, seq, msgs, err):
        if seq != self._chat_seq:
            return
        self._chat_busy = False
        if not self.running:
            return
        if msgs is None:
            log.warning("chat ocr failed: %s", err[:200])
            return
        # 聊天区镜像“当前聊天框里还看得见的消息”：消息被顶掉/聊天框清空后，旧行（包括测试时输入的内容）自动消失
        new_lines = []
        for m in msgs:
            if not isinstance(m, dict):
                continue
            src = " ".join(str(m.get("src") or "").split())
            dst = " ".join(str(m.get("dst") or "").split())
            if not src or not dst:
                continue
            if src not in self._chat_seen:
                self._chat_seen.append(src)
                log.info("chat msg: %s => %s", src[:70], dst[:90])
            new_lines.append(f"[聊天] {dst}")
        if len(new_lines) > 8:
            new_lines = new_lines[-8:]
        if new_lines == self._chat_lines:
            return
        if not new_lines and self._chat_lines:
            log.info("chat pane cleared (no messages visible)")
        self._chat_lines = new_lines
        self._refresh_overlay()

    def _apply_overlay_style(self):
        for ov in (self.overlay, self.overlay_v):
            ov.apply_style()

    def _release_move_mode(self):
        """切换样式方向 / 跳设置页前，先把当前可拖动的悬浮窗锁回去。"""
        if hasattr(self, "btn_move") and self.btn_move.isChecked():
            self.btn_move.setChecked(False)   # 触发 toggled -> _on_move_toggled(False)

    def _on_move_toggled(self, on):
        kind = self.cfg.get("style_target", "sub")
        ov = self._overlay_for(kind)
        if not on:
            # 锁回时撤掉「按住这里拖动字幕框」提示，恢复实际内容（没内容就自动隐藏）
            if not self._previewing and ov._preview is not None:
                ov.set_preview(None)
                self._refresh_overlay()
            ov.set_locked(True)
            self.btn_move.setText("移动字幕")
            return
        ov.set_locked(False)
        self.btn_move.setText("锁定字幕")
        running = self.voice_running if kind == "voice" else self.running
        if not running:
            ov.set_preview({"kind": kind, "lines": [], "dst": "按住这里拖动字幕框", "src": ""})

    def _on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._show_from_tray()

    def _show_from_tray(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _toggle_overlay_visible(self):
        ovs = (self.overlay, self.overlay_v)
        if self.overlay.isVisible() or self.overlay_v.isVisible():
            for ov in ovs:
                ov.hide()
        else:
            for ov in ovs:
                if ov._items or ov._placeholder or not ov.locked:
                    ov.show()

    def _save_all(self):
        key = self._current_key()
        if key:
            self._add_or_select_key(key)
        self.cfg["glossary"] = self.gloss_edit.toPlainText()
        self.cfg["system_prompt"] = self.prompt_edit.toPlainText()
        self.cfg["proxy"] = self.proxy_edit.text().strip()
        self.cfg.setdefault("prompts", {})[self.cfg.get("scenario", "game")] = self.cfg["system_prompt"]
        self.cfg["device_key"] = self.device_combo.currentData() or ""
        self.cfg["voice_mic_key"] = self.voice_mic_combo.currentData() or ""
        save_config(self.cfg)
        self._notify_idle("设置已保存")

    # ================= 启停 =================
    def _key_name(self):
        keys = self.cfg.get("api_keys", [])
        idx = self.cfg.get("key_index", 0)
        if 0 <= idx < len(keys):
            return keys[idx].get("name", "Key")
        return "Key"

    def _ensure_key(self):
        key = self._current_key()
        if not key:
            QMessageBox.warning(self, "缺少 API Key", "请先粘贴 Gemini API Key，点「保存」后再开始。")
            return None
        if not any(k["key"] == key for k in self.cfg.get("api_keys", [])):
            self._add_or_select_key(key)
        self.cfg["api_key"] = key
        return key

    def _save_controls(self):
        self.cfg["device_key"] = self.device_combo.currentData() or ""
        self.cfg["voice_mic_key"] = self.voice_mic_combo.currentData() or ""
        self.cfg["system_prompt"] = self.prompt_edit.toPlainText()
        save_config(self.cfg)

    def _make_capture(self):
        bridge = self._sess_sig
        monitor = self._ensure_team_monitor()
        out_q = self._audio_fanout if self._audio_fanout is not None else self.audio_q
        return AudioCapture(
            self.cfg.get("device_key", ""), out_q,
            on_level=lambda v, s=bridge: s.level.emit(v),
            on_error=lambda m, s=bridge: s.error.emit("音频采集失败：" + m),
            mute_below=self._sub_threshold(),
            monitor=monitor,
        )

    # ---------- 队麦模式：虚拟设备来源 + 内置回放 ----------
    def _team_voice_selected(self):
        return is_team_voice_key(self.cfg.get("device_key", "") or "")

    def _team_monitor_volume(self):
        try:
            v = int(self.cfg.get("team_monitor_volume", 80))
        except (TypeError, ValueError):
            v = 80
        return max(0, min(100, v))

    def _show_team_monitor_val(self, v):
        if not hasattr(self, "team_monitor_val"):
            return
        v = int(v)
        if v <= 0:
            self.team_monitor_val.setText("关闭")
            self.team_monitor_val.setStyleSheet(f"color: {TEXT_3};")
        else:
            self.team_monitor_val.setText(f"{v}%")
            self.team_monitor_val.setStyleSheet(f"color: {ACCENT};")

    def _sync_team_monitor_ui(self):
        if not hasattr(self, "team_monitor_slider"):
            return
        team = self._team_voice_selected()
        for w in self._team_monitor_widgets:
            w.setVisible(team)
        if team:
            v = self._team_monitor_volume()
            self.team_monitor_slider.blockSignals(True)
            self.team_monitor_slider.setValue(v)
            self.team_monitor_slider.blockSignals(False)
            self._show_team_monitor_val(v)

    def _on_team_monitor_volume(self, v):
        v = max(0, min(100, int(v)))
        self.cfg["team_monitor_volume"] = v
        save_config(self.cfg)
        self._show_team_monitor_val(v)
        log.info("team_monitor_volume -> %d", v)
        if not self.running or not self._team_voice_selected():
            return
        if v > 0:
            self._ensure_team_monitor()
        elif self._team_monitor is not None:
            self._team_monitor.set_volume(0)

    def _ensure_team_monitor(self):
        """字幕方向选了队麦虚拟设备且回放音量 > 0 时，确保回放线程已启动（采集重启用同一实例）。"""
        if not self._team_voice_selected():
            return None
        vol = self._team_monitor_volume()
        if vol <= 0:
            if self._team_monitor is not None:
                self._team_monitor.set_volume(0)
            return None
        if self._team_monitor is None:
            bridge = self._sess_sig
            name = (self.cfg.get("device_key", "") or "").partition(":")[2]
            mon = TeamMonitor(source_name=name, volume=vol,
                              on_error=lambda m, s=bridge: s.error.emit("队麦回放失败：" + m))
            self._team_monitor = mon
            mon.start()
            if self.capture is not None:
                self.capture.monitor = mon
            log.info("team monitor start: volume=%d source=%s", vol, name)
        else:
            self._team_monitor.set_volume(vol)
        return self._team_monitor

    def _stop_team_monitor(self):
        mon = self._team_monitor
        self._team_monitor = None
        if mon is not None:
            try:
                mon.stop()
            except Exception:
                pass
            log.info("team monitor stop")

    def _make_voice_capture(self, bridge):
        # 按住期间 + 松开后的短暂尾音窗口内都继续送音频（保留句尾，并给模型一点静音收尾）
        gate = (lambda: bool(self._ptt_sending or time.time() < self._ptt_tail_until)) if self._voice_input_mode() == "ptt" else None
        return AudioCapture(
            self.cfg.get("voice_mic_key", ""), self.voice_q,
            on_level=lambda v, s=bridge: s.level.emit(v),
            on_error=lambda m, s=bridge: s.error.emit("麦克风采集失败：" + m),
            gate=gate,
            fallback_kind="input",
            mute_below=self._voice_threshold(),
        )

    # ---------- 外翻中整句重译层：显示模型 + 回调 ----------
    def _sub_finalizer_enabled(self):
        return bool(self.cfg.get("sub_finalizer", True))

    def _sub_finalizer_prompt(self):
        """整句层提示词：finalizer_prompt 非空用自定义；否则按当前场景取精简版。
        外翻中不追加术语特化表，保持原始/精简提示词直接喂给模型。"""
        custom = (self.cfg.get("finalizer_prompt") or "").strip()
        if custom:
            return custom
        scene = self.cfg.get("scenario", "game")
        return FINALIZER_PROMPTS.get(scene, FINALIZER_PROMPTS["game"])

    @staticmethod
    def _make_final_result_cb(bridge):
        def _cb(seq, text, src, ok):
            if ok and text:
                bridge.final_ready.emit(int(seq), text, src or "")
            else:
                bridge.final_failed.emit(int(seq), src or "")
        return _cb

    def _reset_sub_track(self, keep_count=False):
        self._sub_entries = []
        self._sub_live_cur = ""
        self._sub_final_seq = 0
        if not keep_count:
            self._sub_done_count = 0

    def _sub_find_entry(self, seq):
        for e in reversed(self._sub_entries):
            if e.get("seq") == seq:
                return e
        return None

    def _prune_sub_entries(self):
        while len(self._sub_entries) > 24:
            if self._sub_entries[0].get("status") == "done":
                self._sub_entries.pop(0)
            else:
                break

    def _sub_on_live_target(self, frag):
        """实时译文片段：只进当前预览缓冲（下一句的临时预览），不并入已经在等待整句结果的句槽，
        避免上一句还没重译完时把下一句的实时译文混进上一句。"""
        frag = frag or ""
        if not frag:
            return
        self._sub_live_cur += frag
        if len(self._sub_live_cur) > 1200:
            self._sub_live_cur = self._sub_live_cur[-800:]

    def _sub_src_tail(self):
        """底部原文小字：整句层开启时优先用专用转写定稿的原文（会被校正、更完整），
        还没收到 ASR 定稿的新一句才退回 Live 的实时原文转写。"""
        if self._sub_entries:
            src = (self._sub_entries[-1].get("src") or "").strip()
            if src:
                return src
        return self.buf.src_tail()

    def _sub_display(self):
        """返回 (已定稿/较早的行列表, 当前临时行)；供 overlay.set_content 使用。"""
        entries = list(self._sub_entries)
        if not entries:
            return [], self._sub_live_cur

        def _disp(e):
            return e["final"] if e.get("final") is not None else (e.get("live") or "")

        lines = []
        cur = ""
        last_i = len(entries) - 1
        for i, e in enumerate(entries):
            t = _disp(e)
            if i == last_i and e.get("status") == "pending":
                cur = t
            elif t.strip():
                lines.append(t)
        if entries[-1].get("status") == "pending":
            if not cur.strip() and self._sub_live_cur.strip():
                cur = self._sub_live_cur
        elif self._sub_live_cur.strip():
            cur = self._sub_live_cur
        return lines, cur

    def _sub_commit_entry(self, entry, text):
        text = sanitize_translation(text)
        if not text or entry.get("status") != "pending":
            return False
        entry["final"] = text
        entry["status"] = "done"
        self._sub_done_count += 1
        applied = self._apply_glossary(text, self._glossary())
        self._record_history("sub", applied, entry.get("src", ""))
        log.info("sub final commit #%s (%d chars)", entry.get("seq"), len(text))
        return True

    def _sub_fallback_commit(self, entry):
        """整句层失败/超时/被限流：沿用实时译文收尾，不让这一句消失。"""
        if entry.get("status") != "pending":
            return False
        text = sanitize_translation(entry.get("live") or "")
        if not text:
            try:
                self._sub_entries.remove(entry)
            except ValueError:
                pass
            return False
        log.info("sub final fallback #%s (%d chars)", entry.get("seq"), len(text))
        return self._sub_commit_entry(entry, text)

    def _on_asr_final(self, text):
        """专用转写模型的 FINAL 原文句到达：建一个句槽并提交整句重译。"""
        if not self._is_current() or not self._finalizer_active or not self.running:
            return
        text = (text or "").strip()
        if not text or not any(ch.isalnum() for ch in text):
            return
        if any("\u3040" <= ch <= "\u30ff" or "\u4e00" <= ch <= "\u9fff" for ch in text):
            text = tidy_japanese(text)
        else:
            text = " ".join(text.split())
        if not text:
            return
        now = time.time()
        if self._sub_entries:
            last = self._sub_entries[-1]
            # 同一句被转写模型重复触发（或重复的短报点紧挨着）：短时间内的同文定稿不重复出字幕
            if last.get("src") == text and now - float(last.get("t0", 0)) < 2.5:
                return
        pre = self._sub_live_cur.strip()
        self._sub_live_cur = ""
        self._sub_final_seq += 1
        entry = {"seq": self._sub_final_seq, "src": text, "live": pre,
                 "final": None, "status": "pending", "t0": time.time()}
        self._sub_entries.append(entry)
        self._prune_sub_entries()
        if self._finalizer is not None:
            self._finalizer.submit(entry["seq"], text)
        else:
            self._sub_fallback_commit(entry)
        self._refresh_overlay()

    def _on_sub_final_ready(self, seq, text, src):
        if not self._is_current() or not self._finalizer_active:
            return
        entry = self._sub_find_entry(seq)
        if entry is None:
            return
        if not self._sub_commit_entry(entry, text):
            self._sub_fallback_commit(entry)
        self._prune_sub_entries()
        self._refresh_overlay()

    def _on_sub_final_failed(self, seq, src):
        if not self._is_current() or not self._finalizer_active:
            return
        entry = self._sub_find_entry(seq)
        if entry is not None and entry.get("status") == "pending":
            self._sub_fallback_commit(entry)
        self._prune_sub_entries()
        self._refresh_overlay()

    # ---------- 字幕方向：外语 → 中文 ----------
    def _start_sub(self):
        if self.running:
            return False
        key = self._ensure_key()
        if not key:
            return False
        self._save_controls()
        self.buf.reset()
        self._reset_sub_track()
        self._chat_reset_track()
        self._finalizer = None
        self._asr_client = None
        self._asr_q = None
        self._audio_fanout = None
        self._finalizer_active = False
        self.audio_q = queue.Queue(maxsize=40)
        self._capture_restart_times = []
        bridge = AppSignals()
        bridge.source.connect(self._on_source)
        bridge.target.connect(self._on_target)
        bridge.status.connect(self._on_status)
        bridge.info.connect(self._on_info)
        bridge.error.connect(self._on_error)
        bridge.level.connect(self._on_level)
        bridge.latency.connect(self._on_latency)
        self._sess_sig = bridge
        log.info("subtitle start: key=%s device=%s model=%s scenario=%s",
                 self._key_name(), self.cfg["device_key"], self.cfg.get("model"), self.cfg.get("scenario"))
        if self._sub_finalizer_enabled():
            # 整句重译层：同一路音频再推给专用转写模型，FINAL 原文句交给文本模型整句重译
            bridge.asr_final.connect(self._on_asr_final)
            bridge.final_ready.connect(self._on_sub_final_ready)
            bridge.final_failed.connect(self._on_sub_final_failed)
            self._asr_q = queue.Queue(maxsize=120)
            self._audio_fanout = AudioFanout([self.audio_q, self._asr_q])
            self._asr_client = TranscribeLiveClient(
                key, self._asr_q,
                on_final=lambda t, b=bridge: b.asr_final.emit(t),
                on_status=lambda s: log.info("transcribe: %s", s),
                proxy=self.cfg.get("proxy", ""),
            )
            prompt = self._sub_finalizer_prompt()
            self._finalizer = SentenceFinalizer(
                key, prompt + FINALIZER_SUFFIX,
                on_result=self._make_final_result_cb(bridge),
                proxy=self.cfg.get("proxy", ""),
            )
            self._finalizer_active = True
            log.info("sub finalizer enabled: prompt=%d chars", len(prompt))
        self.capture = self._make_capture()
        self.client = GeminiLiveClient(
            key, self.cfg.get("model", "gemini-4-live-translate"),
            "auto", self.cfg.get("target_lang", "zh-CN"),
            self.cfg.get("system_prompt", ""),   # 外翻中：原样提示词，不追加术语表
            self.audio_q, bridge,
            proxy=self.cfg.get("proxy", ""),
        )
        self.running = True
        self._session_t0 = time.time()
        for lab in (self.latency_label, self.sub_latency):
            lab.setText("—")
            lab.setStyleSheet(f"color: {TEXT_3};")
        self.latency_label.setVisible(True)
        self.sub_latency.setVisible(True)
        self._set_running_ui()
        if self._asr_client is not None:
            self._asr_client.start()
        if self._finalizer is not None:
            self._finalizer.start()
        self.capture.start()
        self.client.start()
        self.timer.start()
        self._set_status("connecting", "连接中…")
        self.overlay.set_placeholder("待命")   # 字幕框立刻出现「待命」，第一句字幕后自动替换
        self._chat_sync_timer()
        self._refresh_overlay()
        return True

    def _stop_sub(self):
        if not self.running:
            return
        self.running = False
        try:
            if self.client is not None:
                self.client.stop()
        except Exception:
            pass
        try:
            if self.capture is not None:
                self.capture.stop()
        except Exception:
            pass
        self.client = None
        self.capture = None
        for obj in (self._finalizer, self._asr_client):
            try:
                if obj is not None:
                    obj.stop()
            except Exception:
                pass
        self._finalizer = None
        self._asr_client = None
        self._finalizer_active = False
        self._audio_fanout = None
        self._asr_q = None
        self._reset_sub_track()
        self._chat_reset_track()
        self._stop_team_monitor()
        self.audio_q = None
        self._sess_sig = None
        self._session_t0 = None
        log.info("subtitle stop")
        # 停止字幕方向：清空两路悬浮窗上的字幕（另一路若仍在运行，新语音到来会重新显示）
        self._clear_overlay_displays(placeholders=False, keep_totals=("voice",))
        self.session_label.setText("已翻译 0 句 · 00:00")
        self.session_num.setText("00")
        self.sub_session_label.setText("已翻译 0 句 · 00:00")
        self.sub_session_num.setText("00")
        self.latency_label.setVisible(False)
        self.latency_label.setText("")
        self.sub_latency.setVisible(False)
        self.sub_latency.setText("")
        for bar, pct, cap in ((self.level_bar, self.level_pct, self.level_caption),
                              (self.sub_level_bar, self.sub_level_pct, self.sub_level_caption)):
            bar.set(0)
            pct.setText("0%")
            cap.setText("等待声音")
            cap.setStyleSheet(f"color: {TEXT_3};")
        self._set_status("idle", "已停止")
        if not self.voice_running:
            self.timer.stop()
        self._set_running_ui()
        self._refresh_overlay()

    # ---------- 语音输入方向：中文 → 外语 ----------
    def _start_voice(self):
        if self.voice_running:
            return False
        key = self._ensure_key()
        if not key:
            return False
        self._save_controls()
        self.voice_buf.reset()
        self.voice_running = True
        self._voice_t0 = time.time()
        self.v_latency.setText("—")
        self.v_latency.setStyleSheet(f"color: {TEXT_3};")
        self.v_latency.setVisible(True)
        if self._voice_input_mode() == "ptt":
            # 按住说话：本地录音 → 松开后整段离线转写 + 整句翻译，不再依赖常驻 Live 会话
            self._start_ptt_session()
            self._set_voice_status("ready", self._voice_ready_text())
        else:
            self._start_voice_session()
            self._set_voice_status("connecting", "连接中…")
        self._ptt_reset_state()
        self.overlay_v.set_placeholder(self._voice_placeholder_text())
        if self._voice_input_mode() == "ptt":
            self._ptt_was_down = bool(hotkey.is_down(self._ptt_vk()))
            self._ptt_timer.start()
        else:
            self._ptt_timer.stop()
        self.timer.start()
        self._set_running_ui()
        self._refresh_overlay()
        return True

    def _stop_voice(self):
        if not self.voice_running:
            return
        self.voice_running = False
        self._ptt_timer.stop()
        self._ptt_reset_state()
        self._stop_voice_session()
        self._voice_t0 = None
        log.info("voice stop")
        # 停止语音输入方向：清空两路悬浮窗上的字幕（字幕方向若仍在运行，新字幕到来会重新显示）
        self._clear_overlay_displays(placeholders=False, keep_totals=("sub",))
        self.v_latency.setVisible(False)
        self.v_latency.setText("")
        self.v_session_label.setText("已翻译 0 句 · 00:00")
        self.v_session_num.setText("00")
        self.v_level_bar.set(0)
        self.v_level_pct.setText("0%")
        self.v_level_caption.setText("等待声音")
        self.v_level_caption.setStyleSheet(f"color: {TEXT_3};")
        self._set_voice_status("idle", "已停止")
        if not self.running:
            self.timer.stop()
        self._set_running_ui()
        self._refresh_overlay()

    # ---------- 一键开翻（主页：两个方向一起启停） ----------
    def _start(self):
        if self.running and self.voice_running:
            return
        if not self._ensure_key():
            return
        if not self.running:
            self._start_sub()
        if not self.voice_running:
            self._start_voice()

    def _stop(self):
        self._stop_sub()
        self._stop_voice()
        self._set_running_ui()

    def _clear_overlay_displays(self, placeholders=False, keep_totals=()):
        """清空两路悬浮窗的字幕内容与缓冲。

        placeholders=True（设置页「清空」）：正在运行的方向显示「待命」；
        placeholders=False（停止按钮）：两窗都收起隐藏，避免另一路旧字幕留在屏幕上。
        keep_totals：要保留会话句数统计的方向（停止某一路时另一路仍在运行，不清它的计数）。
        """
        sub_total = self.buf.total_dst if "sub" in keep_totals else None
        sub_done = self._sub_done_count if "sub" in keep_totals else 0
        voice_total = self.voice_buf.total_dst if "voice" in keep_totals else None
        self.buf.reset()
        self.voice_buf.reset()
        if sub_total is not None:
            self.buf.total_dst = sub_total
        if voice_total is not None:
            self.voice_buf.total_dst = voice_total
        self._sub_entries = []
        self._sub_live_cur = ""
        self._sub_final_seq = 0
        self._sub_done_count = sub_done
        self._chat_lines = []
        for ov in (self.overlay, self.overlay_v):
            ov.set_content([], "", "")
            ov.set_chat([])
            ov.set_preview(None)
        self._preview_overlay = None
        self.overlay.set_placeholder("待命" if (placeholders and self.running) else "")
        self.overlay_v.set_placeholder("待命" if (placeholders and self.voice_running) else "")
        self._chat_sync_timer()

    def _clear(self):
        # 正在翻译的方向清空后退回「待命」；已停止的方向保持隐藏
        self._clear_overlay_displays(placeholders=True)

    def _preview(self):
        if self._previewing:
            return
        self._previewing = True
        kind = self.cfg.get("style_target", "sub")
        ov = self._overlay_for(kind)
        sample = PREVIEW_VOICE if kind == "voice" else PREVIEW
        self._preview_overlay = ov
        ov.set_preview(sample)
        QTimer.singleShot(4200, self._end_preview)

    def _end_preview(self):
        self._previewing = False
        ov = self._preview_overlay or self.overlay
        self._preview_overlay = None
        ov.set_preview(None)
        self._refresh_overlay()

    def _quit(self):
        self._stop()
        hotkey.stop_listener()
        self.tray.hide()
        QApplication.quit()

    def closeEvent(self, e):  # noqa: N802
        self._stop()
        hotkey.stop_listener()
        self.tray.hide()
        e.accept()
        QApplication.quit()

    # ================= 运行期 =================
    def _set_running_ui(self, _running=None):
        sub = self.running
        vox = self.voice_running
        any_run = sub or vox
        self.btn_start.setEnabled(not (sub and vox))
        self.btn_stop.setEnabled(any_run)
        self.btn_sub_start.setEnabled(not sub)
        self.btn_sub_stop.setEnabled(sub)
        self.btn_voice_start.setEnabled(not vox)
        self.btn_voice_stop.setEnabled(vox)
        for w in (self.key_combo, self.btn_key_drop, self.btn_save_key):
            w.setEnabled(not any_run)
        for w in (self.device_combo, self.btn_device_drop, self.btn_refresh, self.scene_seg,
                  self.device_combo2, self.btn_device_drop2, self.btn_refresh2, self.scene_seg2):
            w.setEnabled(not sub)
        for w in (self.voice_lang_seg, self.voice_lang_seg2,
                  self.voice_mic_combo, self.btn_voice_mic_drop, self.btn_voice_mic_refresh,
                  self.voice_mic_combo2, self.btn_voice_mic_drop2, self.btn_voice_mic_refresh2,
                  self.voice_mode_seg2, self.btn_ptt_key):
            w.setEnabled(not vox)

    def _is_current(self):
        return self._sess_sig is not None and self.sender() is self._sess_sig

    @staticmethod
    def _worst_kind(a, b):
        order = {"error": 4, "reconnecting": 3, "connecting": 2, "ready": 1, "idle": 0}
        return a if order.get(a, 0) >= order.get(b, 0) else b

    def _apply_home_status(self):
        """主页状态行 + 侧栏状态：字幕方向优先，只有语音输入在跑时显示语音输入状态。"""
        sub_kind, sub_text = self._sub_state
        v_kind, v_text = self._voice_state
        if self.running and self.voice_running:
            kind = self._worst_kind(sub_kind, v_kind)
            short = {"connecting": "连接中…", "ready": "就绪", "reconnecting": "重连中…",
                     "error": "出错", "idle": "未连接"}.get(v_kind, v_text)
            text = f"{sub_text} · 语音输入{short}"
        elif self.running:
            kind, text = sub_kind, sub_text
        elif self.voice_running:
            kind, text = v_kind, f"语音输入：{v_text}"
        else:
            kind = "idle"
            text = "已停止" if "已停止" in (sub_text, v_text) else "未开始"
        dot_c, tag, side_text, side_c = _STATUS.get(kind, _STATUS["idle"])
        self.status_dot.set_color(dot_c)
        self.status_label.setText(text)
        self.state_tag.setText(tag)
        self.state_tag.setStyleSheet(f"color: {dot_c};")
        self.side_dot.set_color(side_c)
        self.side_dot.set_pulse(kind in ("ready", "connecting", "reconnecting"))
        self.status_dot.set_pulse(kind in ("ready", "connecting", "reconnecting"))
        self.side_state.setText(side_text)
        self.side_state.setStyleSheet(f"color: {side_c};")

    def _notify_idle(self, text):
        """普通操作提示：只在字幕方向没在跑时写到 02 页状态行；
        运行中只记日志，否则会把「已连接 · 正在翻译」覆盖成 idle（侧栏/主页状态跟着变错）。"""
        log.info("notice: %s", text)
        if not self.running:
            self._set_status("idle", text)

    def _set_status(self, kind, text):
        """字幕方向（外语 → 中文）状态。"""
        log.info("status=%s %s", kind, text)
        self._sub_state = (kind, text)
        dot_c, tag = _STATUS.get(kind, _STATUS["idle"])[:2]
        self.sub_dot.set_color(dot_c)
        self.sub_dot.set_pulse(kind in ("ready", "connecting", "reconnecting"))
        self.sub_label.setText(text)
        self.sub_tag.setText(tag)
        self.sub_tag.setStyleSheet(f"color: {dot_c};")
        self._apply_home_status()

    def _set_voice_status(self, kind, text):
        """语音输入方向（中文 → 外语）状态。"""
        log.info("voice status=%s %s", kind, text)
        self._voice_state = (kind, text)
        dot_c, tag = _STATUS.get(kind, _STATUS["idle"])[:2]
        self.v_dot.set_color(dot_c)
        self.v_dot.set_pulse(kind in ("ready", "connecting", "reconnecting"))
        self.v_label.setText(text)
        self.v_tag.setText(tag)
        self.v_tag.setStyleSheet(f"color: {dot_c};")
        self._apply_home_status()

    def _on_status(self, s):
        if not self._is_current():
            return
        if s == "connecting":
            self._set_status("connecting", "连接中…")
        elif s == "ready":
            self._set_status("ready", "已连接 · 正在翻译")
        elif s == "reconnecting":
            self._set_status("reconnecting", "重连中…")
            for lab in (self.latency_label, self.sub_latency):
                lab.setText("—")
                lab.setStyleSheet(f"color: {TEXT_3};")
        elif s == "error":
            self._stop_team_monitor()
            self.buf.reset()
            if self._finalizer_active:
                self._reset_sub_track()
            self.overlay.set_content([], "", "")
            self.overlay.set_placeholder("")
            self._set_status("error", "连接失败")
        elif s == "stopped":
            if self.running:
                self._stop_team_monitor()
                self.buf.reset()
                if self._finalizer_active:
                    self._reset_sub_track()
                self.overlay.set_content([], "", "")
                self.overlay.set_placeholder("")
                self._set_status("idle", "已停止")

    def _on_info(self, msg):
        if not self._is_current():
            return
        log.info("info: %s", msg)
        kind, _ = self._sub_state
        self._sub_state = (kind, msg[:60])
        self.sub_label.setText(msg[:60])
        self.sub_label.setToolTip(msg)
        self.status_label.setToolTip(msg)
        self._apply_home_status()

    def _on_error(self, msg):
        if not self._is_current():
            return
        log.warning("error: %s", msg)
        self._stop_team_monitor()
        self.buf.reset()
        if self._finalizer_active:
            self._reset_sub_track()
        self.overlay.set_content([], "", "")
        self.overlay.set_placeholder("")
        self._set_status("error", msg[:60])
        self.sub_label.setToolTip(msg)
        self.status_label.setToolTip(msg)

    def _sub_threshold(self):
        try:
            v = int(self.cfg.get("sub_threshold", 0) or 0)
        except (TypeError, ValueError):
            v = 0
        return max(0, min(80, v))

    def _voice_threshold(self):
        try:
            v = int(self.cfg.get("voice_threshold", 0) or 0)
        except (TypeError, ValueError):
            v = 0
        return max(0, min(80, v))

    def _on_sub_threshold(self, v):
        """02 页「收音阈值」：写配置并立即作用到正在采集的字幕方向音频流。"""
        v = max(0, min(80, int(v)))
        self.cfg["sub_threshold"] = v
        if self.capture is not None:
            try:
                self.capture.mute_below = v
            except Exception:
                pass
        save_config(self.cfg)
        log.info("sub_threshold -> %d", v)

    def _on_voice_threshold(self, v):
        """03 页「麦克风阈值」：写配置并立即作用到正在采集的语音输入麦克风。"""
        v = max(0, min(80, int(v)))
        self.cfg["voice_threshold"] = v
        if self._voice_capture is not None:
            try:
                self._voice_capture.mute_below = v
            except Exception:
                pass
        save_config(self.cfg)
        log.info("voice_threshold -> %d", v)

    @staticmethod
    def _level_caption(v, threshold):
        """电平说明文案：阈值 > 0 时，低于阈值显示「低于阈值 · 已忽略」。"""
        v = int(v or 0)
        threshold = int(threshold or 0)
        if threshold > 0:
            if v >= threshold:
                return "收音中", TEXT_2
            if v > 1:
                return "低于阈值 · 已忽略", TEXT_3
            return "等待声音", TEXT_3
        return ("收音中", TEXT_2) if v > 6 else ("等待声音", TEXT_3)

    @staticmethod
    def _set_text_if_changed(label, text):
        if label.text() != text:
            label.setText(text)

    def _on_level(self, v):
        if not self._is_current():
            return
        self._last_level = time.time()
        text, color = self._level_caption(v, self._sub_threshold())
        pct_txt = f"{int(v)}%"
        for bar, pct, cap in ((self.level_bar, self.level_pct, self.level_caption),
                              (self.sub_level_bar, self.sub_level_pct, self.sub_level_caption)):
            bar.set(v)
            # 文案和颜色不变时跳过 setText / setStyleSheet（10Hz 回调下减少无谓样式重算）
            self._set_text_if_changed(pct, pct_txt)
            self._set_text_if_changed(cap, text)
            if getattr(cap, "_cap_color", None) != color:
                cap._cap_color = color
                cap.setStyleSheet(f"color: {color};")

    def _on_latency(self, ms):
        if not self._is_current():
            return
        ms = int(ms)
        if ms > 350:
            color = DANGER
        elif ms > 150:
            color = WARN
        else:
            color = TEXT_2
        txt = f"{ms}ms"
        for lab in (self.latency_label, self.sub_latency):
            if lab.text() == txt:
                continue
            lab.setText(txt)
            lab.setStyleSheet(f"color: {color};")
            lab.setToolTip(f"到 Gemini 服务器的网络往返延迟：{ms} ms（WebSocket ping）")

    def _on_source(self, frag):
        if not self._is_current():
            return
        if self.buf.add_source(frag):
            self._refresh_overlay()

    def _on_target(self, frag):
        if not self._is_current():
            return
        if self._finalizer_active:
            self._sub_on_live_target(frag)
            self._refresh_overlay()
            return
        if self.buf.add_target(frag):
            self._refresh_overlay()

    def _tick(self):
        changed = self.buf.tick()
        if self.voice_buf.tick():
            changed = True
        if self._finalizer_active and self.running:
            # 整句层兜底：回调迟迟不来（线程异常等）也不能让实时译文卡在 pending
            now = time.time()
            for e in list(self._sub_entries):
                if e.get("status") == "pending" and now - float(e.get("t0", now)) > 15.0:
                    if self._sub_fallback_commit(e):
                        changed = True
            if changed:
                self._prune_sub_entries()
        if changed:
            self._refresh_overlay()
        # 电平条回落
        if time.time() - self._last_level > 0.35:
            for bar, pct, cap in ((self.level_bar, self.level_pct, self.level_caption),
                                  (self.sub_level_bar, self.sub_level_pct, self.sub_level_caption)):
                if bar._progress > 0:
                    bar.set(0)
                    self._set_text_if_changed(pct, "0%")
                    self._set_text_if_changed(cap, "等待声音")
                    if getattr(cap, "_cap_color", None) != TEXT_3:
                        cap._cap_color = TEXT_3
                        cap.setStyleSheet(f"color: {TEXT_3};")
        if time.time() - self._last_voice_level > 0.35 and self.v_level_bar._progress > 0:
            self.v_level_bar.set(0)
            self._set_text_if_changed(self.v_level_pct, "0%")
            self._set_text_if_changed(self.v_level_caption, "等待声音")
            self.v_level_caption.setStyleSheet(f"color: {TEXT_3};")
        # 字幕采集心跳：线程挂掉或超过 4 秒没有数据 → 自动重启
        if self.running and self.capture is not None:
            cap = self.capture
            now = time.time()
            stalled = (not cap.is_alive()) or (cap.last_data_at and now - cap.last_data_at > 4.0)
            if stalled and now - self._last_capture_restart > 3.0:
                self._restart_capture()
        # 语音输入麦克风心跳
        if self.voice_running and self._voice_capture is not None:
            vcap = self._voice_capture
            now = time.time()
            stalled = (not vcap.is_alive()) or (vcap.last_data_at and now - vcap.last_data_at > 4.0)
            if stalled and now - self._last_voice_capture_restart > 3.0:
                self._restart_voice_capture()
        # 字幕方向会话统计
        if self.running and self._session_t0:
            n = int(self._sub_done_count if self._finalizer_active else self.buf.total_dst)
            elapsed = int(time.time() - self._session_t0)
            txt = f"已翻译 {n} 句 · {elapsed // 60:02d}:{elapsed % 60:02d}"
            num = f"{n:02d}"
            for lab in (self.session_label, self.sub_session_label):
                self._set_text_if_changed(lab, txt)
            for lab in (self.session_num, self.sub_session_num):
                self._set_text_if_changed(lab, num)
        # 语音输入方向会话统计
        if self.voice_running and self._voice_t0:
            n = int(self.voice_buf.total_dst)
            elapsed = int(time.time() - self._voice_t0)
            self._set_text_if_changed(
                self.v_session_label, f"已翻译 {n} 句 · {elapsed // 60:02d}:{elapsed % 60:02d}")
            self._set_text_if_changed(self.v_session_num, f"{n:02d}")

    def _restart_capture(self):
        now = time.time()
        self._last_capture_restart = now
        self._capture_restart_times = [t for t in self._capture_restart_times if now - t < 60]
        self._capture_restart_times.append(now)
        log.warning("capture stalled/dead -> restart #%d in 60s", len(self._capture_restart_times))
        try:
            if self.capture is not None:
                self.capture.stop()
        except Exception:
            pass
        if self._sess_sig is None:
            return
        if len(self._capture_restart_times) > 5:
            self._on_error("音频采集反复中断，请检查音频来源后点停止再开始")
            return
        self.capture = self._make_capture()
        self.capture.start()
        self._on_info("音频采集已自动重启")

    def _restart_voice_capture(self):
        now = time.time()
        self._last_voice_capture_restart = now
        self._voice_capture_restart_times = [t for t in self._voice_capture_restart_times if now - t < 60]
        self._voice_capture_restart_times.append(now)
        log.warning("voice capture stalled/dead -> restart #%d in 60s", len(self._voice_capture_restart_times))
        try:
            if self._voice_capture is not None:
                self._voice_capture.stop()
        except Exception:
            pass
        if self._voice_sig is None or not self.voice_running:
            return
        if len(self._voice_capture_restart_times) > 5:
            self._set_voice_status("error", "麦克风采集反复中断，请检查麦克风后重试")
            return
        bridge = self._voice_sig
        self._voice_capture = self._make_voice_capture(bridge)
        self._voice_capture.start()
        self._set_voice_status(self._voice_state[0], "麦克风已自动重启")

    def _glossary(self):
        src = self.cfg.get("glossary", "")
        if src != self._glossary_src:
            pairs = []
            for line in src.splitlines():
                if "=" in line:
                    a, _, b = line.partition("=")
                    a = a.strip()
                    if a:
                        pairs.append((a, b.strip()))
            self._glossary_cache = pairs
            self._glossary_src = src
        return self._glossary_cache or []

    def _apply_glossary(self, text, pairs):
        """只应用用户在设置页配置的术语替换；外翻中不再做内置术语的名称替换。"""
        if not text:
            return text
        for a, b in (pairs or []):
            if a in text:
                text = text.replace(a, b)
        return text

    def _refresh_overlay(self):
        if self._previewing:
            return
        pairs = self._glossary()
        chat_lines = list(self._chat_lines)
        if self._finalizer_active:
            lines, cur = self._sub_display()
            lines = [self._apply_glossary(x, pairs) for x in lines]
            cur = self._apply_glossary(cur, pairs)
            self.overlay.set_content(lines, cur, self._sub_src_tail())
        else:
            lines = [self._apply_glossary(d, pairs) for d in self.buf.dst_lines]
            dst_cur = self._apply_glossary(self.buf.dst_cur, pairs)
            self.overlay.set_content(lines, dst_cur, self.buf.src_tail())
        # 聊天框识别的输出单独放在悬浮窗下方聊天区（与上方语音字幕分区分开，不混排）
        self.overlay.set_chat(chat_lines)
        # 中翻外走独立悬浮窗：外语译文大字 + 中文原话小字（游戏场景做术语特化校正）
        self.overlay_v.set_content(
            [self._apply_voice_terms(x) for x in self.voice_buf.dst_lines],
            self._apply_voice_terms(self.voice_buf.dst_cur),
            self.voice_buf.src_tail())

    # ================= 语音输入：触发方式 / 按住说话 =================
    def _voice_input_mode(self):
        m = self.cfg.get("voice_input_mode", "ptt")
        return m if m in ("ptt", "continuous") else "ptt"

    def _ptt_vk(self):
        return hotkey.normalize_vk(self.cfg.get("ptt_key", hotkey.DEFAULT_PTT_VK))

    def _ptt_key_name(self):
        return hotkey.vk_name(self._ptt_vk())

    def _voice_ready_text(self):
        if self._voice_input_mode() == "ptt":
            return f"按住 {self._ptt_key_name()} 说话 · 松开翻译并复制"
        return "已连接 · 麦克风常开"

    def _voice_placeholder_text(self):
        if self._voice_input_mode() == "ptt":
            return f"按住 {self._ptt_key_name()} 说话"
        return "待命"

    def _sync_voice_mode(self):
        """把触发方式/触发键同步到 03 页控件、首页与 03 页提示小字。"""
        mode = self._voice_input_mode()
        if hasattr(self, "voice_mode_seg2"):
            self.voice_mode_seg2.blockSignals(True)
            self.voice_mode_seg2.setCurrentIndex(0 if mode == "ptt" else 1)
            self.voice_mode_seg2.blockSignals(False)
        if hasattr(self, "btn_ptt_key") and not self._capturing_ptt:
            self.btn_ptt_key.setText(self._ptt_key_name())
            self.btn_ptt_key.setVisible(mode == "ptt")
        if hasattr(self, "voice_hint"):
            if mode == "ptt":
                self.voice_hint.setText(
                    f"麦克风（★ 为系统默认）。开始后按住 {self._ptt_key_name()} 说话，松开自动复制外语。")
            else:
                self.voice_hint.setText("麦克风（★ 为系统默认）。开始后常开采集，中文实时翻成外语。")
        self._update_voice_mic_note()

    def _on_voice_mode_changed(self, index):
        if index < 0 or index >= 2 or self.voice_running:
            self._sync_voice_mode()
            return
        mode = "ptt" if index == 0 else "continuous"
        if mode == self._voice_input_mode():
            return
        self.cfg["voice_input_mode"] = mode
        save_config(self.cfg)
        log.info("voice_input_mode -> %s", mode)
        self._sync_voice_mode()

    def _on_admin_restart(self):
        """以管理员身份重新启动：用于游戏/反作弊权限更高、普通权限读不到触发键的情况。"""
        if hotkey.is_elevated():
            return
        ret = QMessageBox.question(
            self, "以管理员身份重启",
            "游戏运行时（尤其是带反作弊的游戏）可能屏蔽普通权限程序的按键读取，导致按住说话无效。\n\n"
            "将以管理员身份重新启动 KOEVRA，启动时会弹出 Windows 权限确认；当前窗口会关闭，正在进行的翻译会停止。是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if ret != QMessageBox.StandardButton.Yes:
            return
        self._stop()
        if hotkey.relaunch_as_admin():
            self.tray.hide()
            QApplication.quit()
        else:
            QMessageBox.information(
                self, "未获得管理员权限",
                "没有启动管理员实例（可能取消了 UAC 确认），KOEVRA 继续以当前权限运行。")

    def _start_ptt_key_capture(self):
        if self.voice_running or self._capturing_ptt:
            return
        self._capturing_ptt = True
        self.btn_ptt_key.setText("请按新按键…")
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        self.btn_ptt_key.setFocus()

    def _cancel_ptt_key_capture(self):
        if not self._capturing_ptt:
            return
        self._capturing_ptt = False
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        if hasattr(self, "btn_ptt_key"):
            self.btn_ptt_key.setText(self._ptt_key_name())

    def _finish_ptt_key_capture(self, vk):
        self._capturing_ptt = False
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        vk = hotkey.normalize_vk(vk)
        self.cfg["ptt_key"] = vk
        save_config(self.cfg)
        log.info("ptt_key -> %s (%d)", hotkey.vk_name(vk), vk)
        self._sync_voice_mode()

    def _cancel_ptt_job(self):
        job = self._ptt_job
        self._ptt_job = None
        if job is not None:
            try:
                job.cancel()
            except Exception:
                pass

    def _ptt_reset_stream_state(self):
        self._ptt_stream_finals = []
        self._ptt_stream_last_final_at = 0.0
        self._ptt_stream_last_activity_at = 0.0
        self._ptt_stream_final_after_release = False
        self._ptt_stream_release_at = 0.0
        self._ptt_stream_done = False
        if hasattr(self, "_ptt_silence_timer"):
            self._ptt_silence_timer.stop()

    def _ptt_reset_state(self):
        self._ptt_down = False
        self._ptt_sending = False
        self._ptt_tail_until = 0.0
        self._ptt_was_down = False
        self._ptt_pending = False
        self._ptt_got_output = False
        self._ptt_got_target = False
        self._ptt_release_at = 0.0
        self._ptt_last_output_at = 0.0
        self._ptt_last_target_at = 0.0
        self._ptt_reset_stream_state()
        self._cancel_ptt_job()
        if hasattr(self, "_ptt_finish_timer"):
            self._ptt_finish_timer.stop()
            self._ptt_status_timer.stop()
        if hasattr(self, "_ptt_collect_timer"):
            self._ptt_collect_timer.stop()

    def _ptt_abort_pending(self):
        self._ptt_down = False
        self._ptt_sending = False
        self._ptt_tail_until = 0.0
        self._ptt_was_down = False
        self._ptt_pending = False
        self._ptt_got_output = False
        self._ptt_got_target = False
        self._ptt_stream_done = True
        if hasattr(self, "_ptt_silence_timer"):
            self._ptt_silence_timer.stop()
        self._cancel_ptt_job()
        if hasattr(self, "_ptt_finish_timer"):
            self._ptt_finish_timer.stop()
            self._ptt_status_timer.stop()
        if hasattr(self, "_ptt_collect_timer"):
            self._ptt_collect_timer.stop()

    def _ptt_note_output(self, is_target=False):
        # 常开模式 Live 流使用；按住说话已改为整段离线翻译，不再需要
        if not (self._ptt_down or self._ptt_pending):
            return
        now = time.time()
        self._ptt_got_output = True
        self._ptt_last_output_at = now
        if is_target:
            self._ptt_got_target = True
            self._ptt_last_target_at = now

    def _poll_ptt_key(self):
        now = time.time()
        # 松开后的尾音窗口结束：停止往队列送音频，等采集线程最后一块落进队列后整段提交
        if self._ptt_sending and not self._ptt_down and self._ptt_tail_until and now >= self._ptt_tail_until:
            self._ptt_sending = False
            self._ptt_tail_until = 0.0
            if self._ptt_pending:
                if self._ptt_stream is not None and not self._ptt_stream_done:
                    self._ptt_silence_timer.start()   # 继续补静音让流式 VAD 收句
                else:
                    self._ptt_collect_timer.start()
        if not self.voice_running or self._voice_input_mode() != "ptt" or self._capturing_ptt:
            self._ptt_was_down = False
            return
        down = bool(hotkey.is_down(self._ptt_vk()))
        if down and not self._ptt_was_down:
            self._ptt_press()
        elif not down and self._ptt_was_down:
            self._ptt_release()
        self._ptt_was_down = down

    def _ptt_press(self):
        if not self.voice_running or self._voice_input_mode() != "ptt" or self._ptt_down:
            return
        self._cancel_ptt_job()
        self._ptt_collect_timer.stop()
        if self._ptt_pending:
            self._finish_ptt_copy(from_new_press=True)   # 上一段还没收尾先复制掉
        self._ptt_status_timer.stop()
        self._ptt_reset_stream_state()
        # 清空采集队列里上一段残留音频（含流式转写队列）
        q = self.voice_q
        if q is not None:
            while True:
                try:
                    q.get_nowait()
                except queue.Empty:
                    break
        if self._ptt_stream is not None:
            try:
                self._ptt_stream.clear_audio()
            except Exception:
                pass
        self.voice_buf.clear_visible()
        self.overlay_v.set_placeholder("正在听…")
        self._refresh_overlay()
        self._ptt_seq += 1
        self._ptt_down = True
        self._ptt_sending = True
        self._ptt_tail_until = 0.0
        self._ptt_pending = False
        self._ptt_got_output = False
        self._ptt_got_target = False
        self._ptt_release_at = 0.0
        self._ptt_last_output_at = time.time()
        self._ptt_last_target_at = 0.0
        self._ptt_finish_timer.stop()
        if self._voice_state[0] == "ready":
            self._set_voice_status("ready", "正在听…（松开复制）")
        log.info("ptt press key=%s seq=%d", self._ptt_key_name(), self._ptt_seq)

    def _ptt_release(self):
        if not self._ptt_down:
            return
        self._ptt_down = False
        now = time.time()
        # 不立刻关麦克风：再录 ~0.30s 尾音（收进句尾被切掉的半块音频 + 句末静音）
        self._ptt_tail_until = now + 0.30
        self._ptt_pending = True
        self._ptt_release_at = now
        self._ptt_stream_release_at = now
        self._ptt_stream_final_after_release = False
        self._ptt_finish_timer.start()
        if self._voice_state[0] == "ready":
            self._set_voice_status("ready", "翻译中…")
        self.overlay_v.set_placeholder("翻译中…")
        log.info("ptt release")

    def _on_ptt_stream_interim(self, text):
        if not (self._ptt_down or self._ptt_pending) or self._ptt_stream_done:
            return
        self._ptt_stream_last_activity_at = time.time()

    def _on_ptt_stream_final(self, text):
        if not (self._ptt_down or self._ptt_pending) or self._ptt_stream_done:
            return
        text = (text or "").strip()
        if not text:
            return
        now = time.time()
        self._ptt_stream_finals.append(text)
        self._ptt_stream_last_final_at = now
        self._ptt_stream_last_activity_at = now
        if self._ptt_pending and self._ptt_stream_release_at and now >= self._ptt_stream_release_at - 0.05:
            self._ptt_stream_final_after_release = True
        log.info("ptt stream fragment #%d: %r", len(self._ptt_stream_finals), text[:60])

    def _ptt_silence_tick(self):
        if not self._ptt_pending or self._ptt_stream is None or self._ptt_stream_done:
            self._ptt_silence_timer.stop()
            return
        if self._ptt_sending or time.time() < self._ptt_tail_until:
            return
        self._ptt_stream.push_silence()

    def _ptt_stream_finish(self):
        """流式转写收齐原文：直接用原文起翻译，不再等离线转写。"""
        if not self._ptt_pending or self._ptt_stream_done:
            return
        self._ptt_silence_timer.stop()
        src = "".join(self._ptt_stream_finals).strip()
        self._ptt_stream_finals = []
        if not src:
            self._ptt_stream_fallback()
            return
        self._ptt_stream_done = True
        target = self.cfg.get("voice_target", "ja-JP")
        if self._terms_enabled(target):
            src = valorant_terms.clean_asr_zh(src)
        self._ptt_sending = False
        self._ptt_tail_until = 0.0
        self._ptt_collect_timer.stop()
        prompt = self._prompt_with_terms(
            self.cfg.get("voice_prompts", {}).get(target, ""), target)
        job = PttTranslator(
            self._ptt_seq, self.cfg.get("api_key", ""), b"", target, prompt,
            on_result=self._emit_ptt_result,
            proxy=self.cfg.get("proxy", ""),
            terms_enabled=self._terms_enabled(target),
            src_text=src,
        )
        self._ptt_job = job
        job.start()
        log.info("ptt stream -> translate #%d: %r", self._ptt_seq, src[:80])

    def _ptt_stream_fallback(self):
        """流式转写没赶上（断线/超时/无原文）：用本地录音回退现在的离线整段管线。"""
        if not self._ptt_pending or self._ptt_stream_done:
            return
        self._ptt_stream_done = True
        self._ptt_silence_timer.stop()
        log.warning("ptt stream fallback to offline #%d (finals=%d)",
                    self._ptt_seq, len(self._ptt_stream_finals))
        self._ptt_stream_finals = []
        self._ptt_send_recorded()

    def _ptt_send_recorded(self):
        """尾音收齐后：取整段录音 → 本地能量/时长检查 → 提交离线转写 + 整句翻译。"""
        if not self._ptt_pending or self._ptt_down:
            return
        chunks = []
        q = self.voice_q
        if q is not None:
            while True:
                try:
                    chunks.append(q.get_nowait())
                except queue.Empty:
                    break
        pcm = b"".join(chunks)
        dur = len(pcm) / 32000.0
        peak = 0
        if pcm:
            try:
                import numpy as np
                arr = np.frombuffer(pcm, dtype="<i2")
                if arr.size:
                    peak = int(np.abs(arr.astype("int32")).max())
            except Exception:
                peak = 1
        log.info("ptt recorded #%d: %.2fs peak=%d", self._ptt_seq, dur, peak)
        if dur < 0.35:
            self._ptt_fail("说话太短，再按久一点")
            return
        if peak < 60:
            self._ptt_fail("没有听到声音（检查麦克风）")
            return
        target = self.cfg.get("voice_target", "ja-JP")
        prompt = self._prompt_with_terms(
            self.cfg.get("voice_prompts", {}).get(target, ""), target)
        job = PttTranslator(
            self._ptt_seq, self.cfg.get("api_key", ""), pcm, target, prompt,
            on_result=self._emit_ptt_result,
            proxy=self.cfg.get("proxy", ""),
            terms_enabled=self._terms_enabled(target),
        )
        self._ptt_job = job
        job.start()
        log.info("ptt submit #%d target=%s", self._ptt_seq, target)

    def _emit_ptt_result(self, seq, src, dst, ok, err):
        # 在翻译线程里调用；通过 Qt 信号切回主线程更新界面
        self.ptt_done.emit(int(seq), src or "", dst or "", bool(ok), err or "")

    def _on_ptt_result(self, seq, src, dst, ok, err):
        if seq != self._ptt_seq or not self._ptt_pending:
            return
        self._ptt_job = None
        if not ok or not dst:
            log.warning("ptt result #%s failed: %s", seq, (err or "")[:200])
            self._ptt_fail("翻译失败，请重试")
            return
        log.info("ptt result #%s: src=%r -> dst=%r", seq, src[:80], dst[:80])
        self.voice_buf.clear_visible()
        if src:
            self.voice_buf.add_source(src)
            self.voice_buf.finalize_source()
        self.voice_buf.add_target(dst)
        self._finish_ptt_copy()

    def _ptt_fail(self, msg):
        if not self._ptt_pending:
            return
        self._ptt_pending = False
        self._ptt_sending = False
        self._ptt_tail_until = 0.0
        self._ptt_stream_done = True
        self._ptt_silence_timer.stop()
        self._ptt_finish_timer.stop()
        self._ptt_collect_timer.stop()
        self._cancel_ptt_job()
        self.voice_buf.clear_visible()
        self.overlay_v.set_placeholder(self._voice_placeholder_text())
        self._refresh_overlay()
        log.info("ptt failed: %s", msg)
        if self.voice_running and self._voice_state[0] == "ready":
            self._set_voice_status("ready", msg)
            self._ptt_status_timer.start()

    def _check_ptt_finish(self):
        # 流式转写等待定稿 / 回退离线；翻译线程内部有超时，外层只做 22s 兜底
        if not self._ptt_pending:
            self._ptt_finish_timer.stop()
            return
        now = time.time()
        if self._ptt_stream is not None and not self._ptt_stream_done and not self._ptt_down:
            rel = self._ptt_stream_release_at
            if self._ptt_stream_finals:
                if self._ptt_stream_final_after_release:
                    if now - self._ptt_stream_last_activity_at >= 0.15:
                        self._ptt_stream_finish()
                        return
                elif rel and now - rel >= 0.50 and now - self._ptt_stream_last_activity_at >= 0.20:
                    self._ptt_stream_finish()
                    return
            if rel and now - rel >= 1.35:
                self._ptt_stream_fallback()
                return
        if now - self._ptt_release_at >= 22.0:
            log.warning("ptt timeout seq=%s", self._ptt_seq)
            self._ptt_fail("翻译超时，请重试")

    def _finish_ptt_copy(self, from_new_press=False):
        if not self._ptt_pending:
            return
        self._ptt_pending = False
        self._ptt_sending = False
        self._ptt_tail_until = 0.0
        self._ptt_stream_done = True
        self._ptt_silence_timer.stop()
        self._ptt_finish_timer.stop()
        self._ptt_collect_timer.stop()
        self.voice_buf.finalize()
        text = "\n".join(t for t in self.voice_buf.dst_lines if t).strip()
        text = self._apply_voice_terms(text)
        self._refresh_overlay()
        self.overlay_v.set_placeholder(self._voice_placeholder_text())
        if text:
            ok = False
            try:
                QApplication.clipboard().setText(text)
                ok = True
            except Exception:
                pass
            msg = f"已复制到剪贴板（{len(text)} 字）" if ok else "写入剪贴板失败"
        else:
            msg = "没有识别到外语译文，剪贴板未改动"
        log.info("ptt finish: %s", msg)
        if not from_new_press and self.voice_running and self._voice_state[0] == "ready":
            self._set_voice_status("ready", msg)
            self._ptt_status_timer.start()

    def _restore_voice_status(self):
        if (self.voice_running and self._voice_input_mode() == "ptt"
                and not self._ptt_down and not self._ptt_pending and self._voice_state[0] == "ready"):
            self._set_voice_status("ready", self._voice_ready_text())

    # ================= 语音输入（说中文 → 外语译文显示在屏幕上） =================
    def _voice_lang_index(self):
        cur = self.cfg.get("voice_target", "ja-JP")
        for i, (code, _label) in enumerate(VOICE_LANGS):
            if code == cur:
                return i
        return 0

    def _sync_voice_lang(self):
        idx = self._voice_lang_index()
        for seg in self._voice_lang_segs:
            seg.setCurrentIndex(idx)

    def _on_voice_lang_changed(self, index):
        if index < 0 or index >= len(VOICE_LANGS):
            return
        code = VOICE_LANGS[index][0]
        if code == self.cfg.get("voice_target", "ja-JP"):
            return
        self.cfg["voice_target"] = code
        save_config(self.cfg)
        self._sync_voice_lang()
        log.info("voice_target -> %s", code)
        if self.voice_running:
            if self._voice_input_mode() == "ptt":
                self._ptt_reset_state()
                self.voice_buf.clear_visible()
                self.overlay_v.set_placeholder(self._voice_placeholder_text())
                self._refresh_overlay()
                self._set_voice_status("ready", self._voice_ready_text())
            else:
                self._stop_voice_session()
                self.voice_buf.reset()
                self._refresh_overlay()
                self._start_voice_session()
                self._set_voice_status("connecting", "连接中…")

    def _ptt_stream_enabled(self):
        return bool(self.cfg.get("ptt_stream", True)) and self._voice_input_mode() == "ptt"

    def _stop_ptt_stream(self):
        stream = self._ptt_stream
        self._ptt_stream = None
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass

    def _start_ptt_session(self):
        """按住说话后端：麦克风采集 + 常驻流式转写会话（失败走本地录音离线兜底）。"""
        target = self.cfg.get("voice_target", "ja-JP")
        bridge = AppSignals()
        bridge.error.connect(self._on_voice_error)
        bridge.level.connect(self._on_voice_level)
        self._voice_sig = bridge
        self._voice_client = None
        self._stop_ptt_stream()
        self._ptt_rec_q = queue.Queue(maxsize=300)   # 最多缓冲约 30 秒按住音频
        self._ptt_stream_q = None
        self.voice_q = self._ptt_rec_q
        if self._ptt_stream_enabled():
            try:
                from ptt_translator import AudioTee, PttStreamTranscriber
                vocab = list(valorant_terms.asr_vocab_zh()) if self._terms_enabled(target) else []
                self._ptt_stream_q = queue.Queue(maxsize=500)
                self.voice_q = AudioTee(self._ptt_rec_q, self._ptt_stream_q)
                self._ptt_stream = PttStreamTranscriber(
                    self.cfg.get("api_key", ""), self._ptt_stream_q, vocab=vocab,
                    on_final=lambda t: self.ptt_stream_final.emit(t or ""),
                    on_interim=lambda t: self.ptt_stream_interim.emit(t or ""),
                    on_status=lambda st: log.info("ptt stream status: %s", st),
                    proxy=self.cfg.get("proxy", ""),
                )
                self._ptt_stream.start()
                log.info("voice ptt stream start: model=%s vocab=%d", self._ptt_stream.model, len(vocab))
            except Exception as e:  # noqa: BLE001
                log.warning("voice ptt stream init failed: %s", e)
                self._ptt_stream = None
                self._ptt_stream_q = None
                self.voice_q = self._ptt_rec_q
        log.info("voice ptt backend start: target=%s mic=%s stream=%s", target,
                 self.cfg.get("voice_mic_key", "") or "(默认输入)",
                 "on" if self._ptt_stream is not None else "off")
        self._voice_capture = self._make_voice_capture(bridge)
        self._voice_capture.start()
        # 后台预热到 Gemini 的代理长连接：第一次按住说话也不用等 TLS 握手
        try:
            import threading
            from ptt_translator import warmup_connection
            threading.Thread(target=warmup_connection, args=(self.cfg.get("proxy", ""),),
                             daemon=True, name="koevra-ptt-warm").start()
        except Exception:
            pass

    def _start_voice_session(self):
        """语音输入（常开）：麦克风收中文 → Live 翻成外语文本（只显示，不播放）。"""
        target = self.cfg.get("voice_target", "ja-JP")
        prompt = self._prompt_with_terms(self.cfg.get("voice_prompts", {}).get(target, ""), target)
        bridge = AppSignals()
        bridge.source.connect(self._on_voice_src)
        bridge.target.connect(self._on_voice_out)
        bridge.status.connect(self._on_voice_status)
        bridge.info.connect(self._on_voice_info)
        bridge.error.connect(self._on_voice_error)
        bridge.latency.connect(self._on_voice_latency)
        bridge.level.connect(self._on_voice_level)
        self._voice_sig = bridge
        self.voice_q = queue.Queue(maxsize=80)
        log.info("voice session start: target=%s key=%s", target, self._key_name())
        self._voice_client = GeminiLiveClient(
            self.cfg.get("api_key", ""), self.cfg.get("model", "gemini-4-live-translate"),
            "zh-CN", target, prompt, self.voice_q, bridge, voice_mode=True,
            proxy=self.cfg.get("proxy", ""), terms_enabled=self._terms_enabled(target))
        self._voice_client.start()
        mic_key = self.cfg.get("voice_mic_key", "")
        log.info("voice mic: %s", mic_key or "(默认输入)")
        self._voice_capture = self._make_voice_capture(bridge)
        self._voice_capture.start()

    def _stop_voice_session(self):
        self._cancel_ptt_job()
        self._stop_ptt_stream()
        for obj in (self._voice_client, self._voice_capture):
            try:
                if obj is not None:
                    obj.stop()
            except Exception:
                pass
        self._voice_client = None
        self._voice_capture = None
        self._voice_sig = None
        self.voice_q = None
        self._ptt_rec_q = None
        self._ptt_stream_q = None

    def _voice_is_current(self):
        return self._voice_sig is not None and self.sender() is self._voice_sig

    def _on_voice_status(self, s):
        if not self._voice_is_current():
            return
        if s == "connecting":
            self._set_voice_status("connecting", "连接中…")
        elif s == "ready":
            text = ("正在听…（松开复制）"
                    if (self._voice_input_mode() == "ptt" and self._ptt_down) else self._voice_ready_text())
            self._set_voice_status("ready", text)
        elif s == "reconnecting":
            self._set_voice_status("reconnecting", "重连中…")
            self.v_latency.setText("—")
            self.v_latency.setStyleSheet(f"color: {TEXT_3};")
        elif s == "error":
            self._ptt_abort_pending()
            self.voice_buf.reset()
            self.overlay_v.set_content([], "", "")
            self.overlay_v.set_placeholder("")
            self._set_voice_status("error", "连接失败")
        elif s == "stopped":
            if self.voice_running:
                self._ptt_abort_pending()
                self.voice_buf.reset()
                self.overlay_v.set_content([], "", "")
                self.overlay_v.set_placeholder("")
                self._set_voice_status("idle", "已停止")

    def _on_voice_info(self, msg):
        if not self._voice_is_current():
            return
        log.info("voice info: %s", msg)
        kind, _ = self._voice_state
        self._voice_state = (kind, msg[:60])
        self.v_label.setText(msg[:60])
        self.v_label.setToolTip(msg)
        self._apply_home_status()

    def _on_voice_latency(self, ms):
        if not self._voice_is_current():
            return
        ms = int(ms)
        if ms > 350:
            color = DANGER
        elif ms > 150:
            color = WARN
        else:
            color = TEXT_2
        self.v_latency.setText(f"{ms}ms")
        self.v_latency.setStyleSheet(f"color: {color};")
        self.v_latency.setToolTip(f"到 Gemini 服务器的网络往返延迟：{ms} ms（WebSocket ping）")

    def _on_voice_level(self, v):
        if not self._voice_is_current():
            return
        self._last_voice_level = time.time()
        text, color = self._level_caption(v, self._voice_threshold())
        self.v_level_bar.set(v)
        self.v_level_pct.setText(f"{int(v)}%")
        self.v_level_caption.setText(text)
        self.v_level_caption.setStyleSheet(f"color: {color};")

    def _on_voice_error(self, msg):
        if not self._voice_is_current():
            return
        log.warning("voice error: %s", msg)
        self._ptt_abort_pending()
        self.voice_buf.reset()
        self.overlay_v.set_content([], "", "")
        self.overlay_v.set_placeholder("")
        self._set_voice_status("error", msg[:60])
        self.v_label.setToolTip(msg)

    def _on_voice_src(self, frag):
        # 麦克风听到的中文原话（底部小字）
        if not self._voice_is_current():
            return
        if self.voice_buf.add_source(frag):
            self._ptt_note_output(is_target=False)
            self._refresh_overlay()

    def _on_voice_out(self, frag):
        # 译出的外语（大字在上）
        if not self._voice_is_current():
            return
        if self.voice_buf.add_target(frag):
            self._ptt_note_output(is_target=True)
            self._refresh_overlay()
