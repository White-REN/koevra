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

## 7. 两段式实测结果（2026-12-24，5 条 TTS 音频，真实推流）

模拟「实时预览 + flash-lite 整句重译替换」，跑了两个版本，结果不理想：

### v1：按 `inputTranscription` 停顿（1.2 s）/ 标点切原文句

| 音频 | 实时层（现用） | 整句层 flash-lite 最终稿 | 结论 |
|---|---|---|---|
| ja_garden | A点不只一个敌人，有三个。小心 | A点只有一个敌人。 / 不是，有3个人。 / 小心。 | 被拆碎，"不只"变"只" |
| ja_correct | 敌人从B主道过来了。不对，是A大道。 | 从B主道过来。 / 敌人来了。 / 不，是在A大道。 | 被拆碎，语义丢主语 |
| ja_neg | 中路的爆能器还没被 | 中路爆能器还在。 / 正在拆包。 | 错（"还没被拆"变"还在/正在拆"） |
| en_self | 有一个敌人在A点。不对，等等，B点 | A点有一个敌人。 / 不。 / 等等，A点有两个。 | 地点 B→A 翻错 |
| ja_tactical | A点有两个敌人。正在下包。从B主道绕过来，掩护我。 | A点有两个敌人。 / 正在下包。 / 从B主道过来。 / 绕后掩护我。 | 可用，但句子碎 |

### v2：用实时译文的句号作为触发时钟（每次整句替换）

| 音频 | 整句层最终稿 | 问题 |
|---|---|---|
| ja_garden | A点不止一个人，有三个。 / **有人。** / 小心。 | 原文转写滞后，拆成 "…3" + "人いる。"，出现"有人。"垃圾句 |
| ja_correct | B主道来人了。 / 不，是在A大道。 | 正常 |
| ja_neg | 中路的爆能器还没开始拆。 | 转写缺「ないよ」，否定方向翻反（"还没开始拆"） |
| en_self | A点有一个敌人。 / **不对，等等，有两个人在**（缺 B；还有一句跳过） | 转写缺「B!」，地点丢失 |
| ja_tactical | A点有两个敌人，正在下包。 / 从B主道绕过来掩护我。 | 正常（触发→最终稿 0.69 s / 0.70 s） |

- 延迟：flash-lite 预热后一般 **0.68–1.25 s**，偶发 1.5–1.8 s；网络抖动时出现过 4.5–5 s。
- **根因**：`gemini-4-live-translate` 自带的 `inputTranscription` 不可靠——会被服务端按停顿切碎，片段间隔偶尔 >1.4 s，且句尾词经常缺失（`ないよ`、`B!`）。拿它当"完整原文"喂给文本模型，就会切出半句、翻反否定或猜错地点，反而比实时层更差。简单加一层用同一个流的转写来做整句，不可行。

### 专用转写模型 `gemini-3.5-transcribe-live` 的可行性

单独测了专用流式转写（`responseModalities:["TEXT"]`、`inputAudioTranscription:{}`，`silenceDurationMs=500`、首尾灵敏度 HIGH）：

- 有 `interimInputTranscription`（累积更新）和 `inputTranscription`（定稿 FINAL）两级，跟 `gemini-4-live-translate` 不同；
- 实测句子说完后约 **0.5 s** 出完整的 FINAL：
  - `ミットのスパイク、まだ解除されてないよ。`（4.46 s 定稿，尾词 `ないよ。` 完整，虽然「ミッド」被听成「ミット」）
  - `A サイトに敵が 1 人だけじゃなくて 3 人いる。`（4.99 s 定稿）
- 因此如果要做稳，需要**三路**：live-translate 做实时预览 + `gemini-3.5-transcribe-live` 提供可靠的定稿原文 + flash-lite 整句重译替换。预计最终稿在句末后约 **1.2–1.5 s** 落地，期间实时预览仍在，不会空屏。
- 代价：多一条 Live 会话（音频要同时推给两路，流量/配额翻倍）、多一路重连/会话恢复逻辑；免费层并发会话配额更紧（字幕方向 + 语音输入方向 + 转写路）。三路完整原型因测试时本机代理断流未能整段跑完，但各环节分别验证过。

**当前建议**：轻量两层（只靠 live-translate 的 inputTranscription）不要上；如果想要，就按三路版做，先确认免费配额够不够。

## 8. 其他替换方案实测（2026-12-24）

### A. 纯两段式：`gemini-3.5-transcribe-live`（定稿）+ `gemini-3.1-flash-lite`（文本翻译）

不跑 live-translate，只用 1 条转写 Live 会话 + 文本模型：

| 音频 | 转写 FINAL（相对说话开始） | flash-lite 中文最终稿（相对说话开始） | 结果 |
|---|---|---|---|
| ja_garden | +4.64s `Aサイトに敵が 1人だけじゃなくて 3人いる。`（之后 `気をつけて。` +6.38s） | +7.03s `A点不止一个人，有三个敌人。` / +8.71s `小心。`（该轮 LLM 2.3s，网络偏慢） | 正确完整 |
| ja_neg | +4.84s `ミットのスパイク、まだ解除されてないよ。`（尾词完整） | 整句重译 `中路的爆能器还没拆。` | 正确（「ミッド」听成「ミット」的小误差） |
| en_self | +2.94s `There's one enemy at A.` / +5.37s `Oh wait, there are two at B.` | +4.10s `A点有一个敌人。` / +9.91s `等等，B点有两个。`（LLM 抖动 1.16s / 4.55s） | 正确，B 点没丢 |
| ja_tactical | +7.98s（语音结束 6.50s，+1.48s）整段两句 | +8.93s（语音结束 +2.43s，LLM 0.96s）`A点有两个敌人，正在下包。从B主道绕过来掩护我。` | 完整准确，优于 live 的「绕过去」 |

- 质量：四句全部正确完整，转写不再切碎/漏尾词。
- 延迟：FINAL 约在句末后 **0.5–1.5 s**；flash-lite 正常 **0.7–1.2 s**（网络抖动时 2.3 / 4.5 s）→ 中文整句通常落在句末后 **1.5–2.5 s**。短句（2 s 报点）大约说话开始后 3.5 s 出；长句（7.3 s）约 8.9 s 出完，比 live 完整句只慢 ~0.6 s。
- 代价：没有中文实时预览（只有原文 interim 可显示）；用 1 条 Live 会话 + 文本模型，比三路省 1 条 live-translate 会话与带宽，免费 TPM 很宽裕；flash-lite 的免费 RPM/RPD 仍是唯一瓶颈。
- 无法从 live-translate 中途切回：两套是独立流水线，换成 A 就等于去掉实时翻译、改成「原文 interim + 句末整句中译」。

### B. 轮次式对话模型：`gemini-4-live` + 翻译提示词（VAD silence 500ms）

| 音频 | 输出转写 | 问题 |
|---|---|---|
| ja_garden | `A点不只一个敌人，小心点。` | 漏翻「三个人」 |
| ja_neg | （空） | 没有输出译文 |
| en_self | `A点有一个敌人。不对，B点有两个敌人。` | 正常，句末后 1.5–2.5 s |
| ja_tactical | `A点有两个敌人，从B主道绕后掩护我。` | 漏翻「正在下包」 |

`gemini-4-live` 是助手型模型不是同传流水线，会擅自省略/概括，不能用来做忠实字幕翻译

### C. 外部竞品（仅参考）

Google 官方评测 PDF 里的对手：Qwen 3.8 LiveTranslate 翻译质量略高（AutoMQM 0.66 vs 0.64）但起始延迟 3.41s / YAAL 6.96s，明显慢于 Gemini 4 Live Translate 的 1.83s / 4.81s；OpenAI GPT-Realtime-Translate 质量 0.53、起始 2.72s；GPT-Live-1 起始 6.23s。属于别家 API，需要另接 Key/网络，这里未实测。
