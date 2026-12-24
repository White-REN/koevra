# -*- coding: utf-8 -*-
"""跨线程通信用 Qt 信号。工作线程 emit，主线程槽函数接收（Qt 自动排队）。"""
from PySide6.QtCore import QObject, Signal


class AppSignals(QObject):
    source = Signal(str)    # 日语原文片段（增量）
    target = Signal(str)    # 中文译文片段（增量）
    status = Signal(str)    # connecting / ready / reconnecting
    info = Signal(str)      # 普通提示
    error = Signal(str)     # 错误提示
    level = Signal(int)     # 0-100 音量
    latency = Signal(int)   # 到 Gemini 服务器的网络往返延迟（ms）
    audio = Signal(bytes)   # 语音输入方向：模型返回的外语语音（24k 单声道 s16）
    turn_complete = Signal()  # 语音输入方向：本轮译文说完
    asr_final = Signal(str)           # 外翻中整句层：专用转写模型的 FINAL 原文句
    final_ready = Signal(int, str, str)  # 整句重译成功：(seq, 译文, 原文)
    final_failed = Signal(int, str)      # 整句重译失败/被限流：(seq, 原文) → 回退实时译文
