# gemini-4-live-translate 抢译 / 歧义问题调研

> 2026-12-23 · 问题：翻译太急，一句话还没说完就出字，半句译文可能有歧义（如把「一人だけじゃなくて三人」先译成「只有一个敌人」）。

## 1. 结论

1. **这是同传模型的固有工作方式**：`gemini-4-live-translate` 是 Gemini Live API 的连续流式语音翻译（interpreter / simultaneous interpretation），官方明确说它 **"continuous stream processing, translates as the speaker talks without waiting for turns"**，不依赖停顿/轮次/VAD。
2. **模型侧可调的旋钮很少**：官方配置只有 `translationConfig.targetLanguageCode`、`echoTargetLanguage`、可选 `speechConfig`（音色）和 `systemInstruction`。`systemInstruction` 只支持术语表、正式度/语气、说话人上下文这类"翻译行为"指导；**不支持改输出格式、改时序、或要求非翻译任务**，可能被忽略或反而降低质量。
3. **写提示词让它"等整句再翻"无效**：实测中文"等整句再输出"提示词没有变慢，反而更早出字且译文变差；英文版本延迟不变。与官方限制一致。
4. **"抢译"的体感一半来自模型、一半来自我们自己的显示策略**：模型确实在句子结束前 1–2 秒就开始吐增量译文；同时我们 `overlay.py` 直接把未收尾的 `dst_cur` 实时画出来，导致屏幕上先出现「A点不只」这类半句。**不动模型，只把显示改成"整句/收尾后再提交"就能消掉大部分歧义观感**。
5. **模型对"否定/转折"句式本身也会翻错**：TTS 音频「Aサイトに敵が一人だけじゃなくて、三人いる！気をつけて！」的输入转写完全正确（`...1人 だけじゃ なく て 3人 いる`），但约 20 次对照里多数输出「A点只有一个敌人，有3个 / 有三个人」（把"不只"丢掉，前后自相矛盾），只有少数几次输出「A点不只/不仅…而是…」。加"注意否定转折"提示词、整句一次性喂入都没有稳定改善。

## 2. 官方资料要点

来源：
- https://ai.google.dev/gemini-api/docs/live-translate
- https://docs.cloud.google.com/gemini/platform/models/gemini/4-live-translate

| 项目 | 说明 |
|---|---|
| 模型定位 | Live Agent vs Live Translation：同传是 interpreter pipeline，持续流处理，不等轮次、不做 intent detection |
| 输入 / 输出 | 16 kHz 16-bit mono PCM 输入；24 kHz PCM 语音输出；可选同步 `inputAudioTranscription` / `outputAudioTranscription`（我们用的文本来源） |
| 配置字段 | `setup.generationConfig.translationConfig{targetLanguageCode, echoTargetLanguage}`；可选 `speechConfig.voiceConfig.prebuiltVoiceConfig.voiceName`；`systemInstruction`；`inputAudioTranscription` / `outputAudioTranscription` |
| systemInstruction 限制 | 只能写在初始 `setup`；只支持术语表、正式度/语气、说话人/听众上下文；与目标语言冲突、改输出格式、非翻译任务会被忽略或降低质量；会话中不能更新 |
| 官方延迟指标 | Gemini 4 Live Translate 评估：start offset 1.83 s、S2S YAAL 4.81 s（对比 3.5：3.20 s / 4.00 s） |
| 其他 | 支持 70+ 语言（简中代码表里是 `zh-Hans`，我们一直用 `zh-CN` 也能工作）；单会话最长 60 分钟；输出的是增量转写，没有"回滚/重译"事件 |

## 3. 实测方法与结果

**方法**：用 edge-tts 合成 4 段测试语音（16 kHz PCM），按 100 ms 分块实时（或 burst 一次性）喂给 `gemini-4-live-translate`（raw WebSocket，与 `gemini_live.py` 相同的 setup 字段），记录每个下行 `inputTranscription` / `outputTranscription` / 音频分片的时间戳。

测试句：
- ja_garden：「Aサイトに敵が一人だけじゃなくて、三人いる！気をつけて！」（5.88 s，否定在句中后段才出现）
- ja_correct：「Bメインから敵が来てる、いや、Aメインだった！」（4.20 s，自纠）
- ja_neg：「ミッドのスパイク、まだ解除されてないよ。」（4.06 s，句末否定）
- en_self：「There's one enemy at A. No wait, there are two at B!」（4.90 s）

### 3.1 时间线（当前游戏提示词，实时推流，节选）

```
+1.64s [in ] 'A サイト に'
+3.08s [in ] '敵 が 1人 だけ'
+3.08s [out] 'A点不只'          ← 句子才说到「だけ」，中文已出「不只」
+3.59s [in ] 'じゃ なく て 3'
+3.76s [out] '一个敌人，'
+5.23s [in ] '人 いる 。'
+5.23s [out] '有三个人。'        ← 整句到 5.23 s 才完整
+5.84s [in ] '気 を つけ'
+6.06s [out] '小心'
```

- 首个 output 分片通常在说话开始后 **1.7–4.5 s**（与网络/代理抖动有关），此时原句往往还没说完；
- 完整的句末部分通常在**说话人说完后 0–1 s 左右**补齐；
- 自纠句输出「从B主干道有敌人过来。不，是A主干道。」——模型把说话人的纠正也原样翻出；前一句在屏幕上停留期间就是歧义/错误内容。

### 3.2 提示词实验

| 提示词 | 结果 |
|---|---|
| 无 systemInstruction | 输出 `A点不仅有一个敌人，而是有三个。`（语义对，偶尔把 Aサイト 直译成「A网站上」）；首字 3.8 s / 另一轮 4.5 s |
| 当前游戏提示词 | 多轮对照：约一半输出正确「A点不只/不仅…有三个人」，另一半输出「A点只有一个敌人，有3个」（丢否定）；首字 1.9–3.1 s |
| 中文"等整句再译、不要抢" | **首字反而提前到 1.9 s**，译文 `A点只有一个敌人，有三个`（错）；无效 |
| 英文"wait until complete sentence" | 延迟不变，输出 `A点不仅有一个敌人，而是有三个`；没有等待效果 |
| 当前提示词 + "注意否定/转折/纠正…" | 3/3 仍输出 `A点只有一个敌人，有3个`；没看到改善 |

### 3.3 整句一次性喂入（burst）对照

把整段 5.88 s 音频在 0.24 s 内全部发完：首字 1.3–2.7 s，完整译文约 3–3.5 s（即说完后约 2 s 能拿到完整结果）。
但否定句仍时对时错：burst 无提示词 3 次里 2 次得到「不仅…而是…」；burst + 否定提示词 3 次里 2 次错。说明**整句喂入不能稳定解决模型对否定句的翻译错误**，还会牺牲实时性。

### 3.4 其他配置探测

- `realtimeInputConfig.automaticActivityDetection`（silenceDurationMs=1200、灵敏度等）写进 setup **不会被拒绝**，但输出时机/行为没有可见变化——同传模型不走对话轮次 VAD。
- `inputAudioTranscription: {mode: "SMART", customVocabulary: [...]}` 能正常 setup（SMART 去口水词、customVocabulary 给专有名词加权）；对延迟无影响，词表可能小幅改善报点专有名词识别。
- 中途发 `realtimeInput.audioStreamEnd` 不会把半句译文"补完整"，实测反而把输出截得更短；它不适合作为逐句冲刷手段（PTT 松开时的用途保持不变）。
- `audioStreamEnd` / 长停顿后模型输出仍可能出现尾部缺失或慢半拍（本次 TTS 的 ja_neg 输入转写少了末尾「ないよ」，输出停在「中单的尖刺还没」），说明显示层还需要保留 idle 收尾兜底。

## 4. 可选的优化路线

| 方案 | 做法 | 收益 | 代价 |
|---|---|---|---|
| **A. 显示层整句提交（推荐先做）** | 悬浮窗不再实时画 `dst_cur`；只显示已收尾的译文（句末标点 / 足够长的逗号分句 / 停顿超时）；原文小字可选继续实时或同样整句。可加开关「整句出现（防歧义）/ 实时逐字（更快）」。顺带把收尾 idle 从 2.2 s 调到 ~1.2 s，让短句/尾句更快出现 | 碎片与半句歧义观感消失；对上面 5.9 s 的句子，整句在 5.2 s 出现（基本是话音刚落），**几乎不增加相对句子结束的延迟**；不需要改模型、不增加费用 | 长句期间屏幕暂时没新译文（原文字幕可补位）；模型本身翻错否定句时仍会显示错误整句 |
| B. 提示词维护 | **不要**加"等整句/慢点说"类时序要求；保留现有术语表、场景提示词；可加 `customVocabulary` 给识别加权；否定/转折提示词可以留但预期收益有限 | 成本为零，稳赚的是不劣化 | 无法改变抢译 |
| C. 客户端整句缓冲再推模型 | VAD 检测停顿，整段 buffer 一次性/加速推给模型 | 模型看到完整句，理论上少猜 | 实测否定句仍时对时错；5.9 s 长句要等说完后 ~2–3 s 才出整句，游戏报点太慢；需要重做采集推流节奏 |
| D. 换两段式架构 | 流式转写模型（`gemini-3.5-transcribe-live` / `gemini-transcribe-live-1`，有 interim/final 句级结果、自定义词表）+ 文本大模型翻译已定稿句子（带术语表和上下文） | 真·整句翻译，质量/一致性上限最高，可纠错 | 两路模型（成本、配额、复杂度翻倍），句子说完后仍要 1–2 s 文译延迟；游戏快速报点体验未必更好 |

**建议**：先做 A（改动集中在 `overlay.py` 显示 + `SubtitleBuffer` 收尾策略，加一个节奏开关即可），保留 B 的提示词现状（不写等待指令）。C/D 作为后续可选项。

## 5. 复现脚本要点

- 用 edge-tts 合成：`ja-JP-NanamiNeural` / `ja-JP-KeitaNeural` / `en-US-AriaNeural`，再 `ffmpeg -ac 1 -ar 16000 -f s16le`。
- WebSocket 同 `gemini_live.py` 的 URL/setup（本机测试需走系统代理 `http://127.0.0.1:7890`，沙箱内默认代理 6670 会 502）。
- 每 100 ms 发 3200 字节 `realtimeInput.audio`，记录每个 `serverContent.inputTranscription` / `outputTranscription` 的到达时间戳；`outputTranscription` 是增量片段，需要拼接后看整句。
- 测完记得不把 API Key 写进脚本或日志。

## 6. 补充（2026-12-24）：实时预览 + 整句重译替换（两段式轻量版）

用户提出：**先像现在一样实时显示，等整句出来后再叠一层整句翻译并替换掉实时版**。实测这条路可行，关键在第二层用文本模型做整句重译：

- 实时层继续用 `gemini-4-live-translate`（首字快，负责"边听边看"的临时字幕）。
- 整句层用 `gemini-3.1-flash-lite`（`generateContent`：`systemInstruction`=术语/风格提示词，输入=完整原文句，`thinkingBudget: 0`、`temperature: 0.2`、`maxOutputTokens: 256`），只输出译文。
- 在同一个 API Key 下实测（走本机 7890 代理）：

| 整句原文（来自 inputTranscription） | gemini-3.1-flash-lite 输出 | 耗时（预热后） |
|---|---|---|
| Aサイトに敵が一人だけじゃなくて、三人いる！気をつけて！ | A点不止一个人，有三个！小心！ | 717 ms（冷启动 3273 ms） |
| Bメインから敵が来てる、いや、Aメインだった！ | B主道有敌人，不对，是A大道！ | 692 ms |
| ミッドのスパイク、まだ解除されてないよ。 | 中路的爆能器还没拆。 | 927 ms |

三句都翻对，包括实时层经常翻错的否定句（「不止…有三个」）和实时层被截断的尾句（「还没拆」）。`gemini-3.5-flash-lite` 该参数组合返回 400，`gemini-3.8-flash` 单次超时，不合适。

**拟定实现**（仅外翻中字幕）：
1. `inputTranscription` 按句末标点 / 停顿（约 1.0–1.2 s）/ 超长切出完整原文句，立即异步请求 flash-lite 整句重译（可在会话开始时预热 TLS/连接，避开冷启动 3 s）。
2. 实时层碎片继续像现在一样显示（可弱化为"临时"）；整句结果回来后**原地替换**该句的临时文本并记为正式稿（写字幕记录）。
3. 整句层超时/失败/配额问题时保留实时文本并正常收尾，不阻塞主流程；用请求序号防乱序。
4. 成本：每句一个几十 token 的短文本请求，flash-lite 免费额度下基本可忽略；延迟约 0.7–1.0 s，因为实时预览仍在，体感不会变慢。
