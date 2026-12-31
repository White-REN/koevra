# KOEVRA 交接文档（Handoff）

> 最后更新：2026-12-28 17:40 · 当前版本 **v1.2.0** · 项目目录 `C:/Users/r6952/Desktop/Project/valo-translator` · 功能最新提交 `8e5e9c8`（文档更新见 git log；已打 tag `v1.2.0` 并发布 GitHub Release）

---

## 0. 当前交接摘要（2026-12-28 17:40 更新）

**最新交付与仓库状态**
- 安装包：`installer\output\KOEVRA-1.2.0-Setup.exe`，**97,861,100 字节**（93.3 MB），SHA-256 `6b7052fee969bdeab9ade77f7c63d0863b5e8c5213d3549030d7764801d2d2ea`，2026-12-31 21:58 构建（PyInstaller 约 60s + ISCC 103s，日志 `Successful compile`）；包含聊天 OCR 失灵修复（长连接/三模型/失败重试/空结果容忍）+ 外翻中转写无词表 + 整句带上一句上下文、整句层长连接复用 + 对冲/双 worker + VAD 350ms、聊天 OCR 去昵称/频道归一化、外翻中按句末标点严格一句一行。打包版 `--selftest` 通过（`ok:true`、`frozen:true`、`chat_ocr_card:true`、`overlay_size:[594,105]`）。本次 12-30 重建未上传 GitHub Release；Release `v1.2.0` 仍是 12-28 的旧资产（digest `sha256:4d320574…ea620c0f`），分发以本地 `installer\output\KOEVRA-1.2.0-Setup.exe` 为准（如需同步 Release：`gh release upload v1.2.0 installer/output/KOEVRA-1.2.0-Setup.exe --clobber`）。
- 功能最新提交 `8e5e9c8`（本文档更新提交见 `git log`）。最近提交链：`9678605`（文档）→ `79252ef`（聊天 OCR 兼容顶层数组 + invalid 同模型重试 1 次）→ `8c332e1`（文档）→ `43c6b7b`（移除聊天框框选热键）→ `8132255`（聊天框设置移 02 页 + 系统/广播过滤）→ `4d695a6`（聊天区镜像可见消息）→ `f6c8a5d`（悬浮窗上下分区）→ `db627b3`（聊天框 OCR）→ `4bdc6c9`（字幕连续排版铺满固定框）。
- 打包环境注意：12-26 夜间曾有两个残留的 `KOEVRA-1.2.0-Setup.exe` / `.tmp` 进程占用 `installer\output` 输出文件（用户安装窗口/残留，不要随意结束）；12-28 17:38 重打前已确认无 KOEVRA / ISCC / Setup 残留进程，直接覆盖成功。若 ISCC 报文件占用，等用户关闭或用 `/O<dir>` `/F<filename>` 输出新文件并告知新路径。当前 `installer\output` 只有 12-28 17:39 重打的安装包。

**当前外翻中（字幕）关键行为**
- 整句重译模型链：`gemini-3.1-flash-lite`（thinkingBudget 0）→ `3.5-flash-lite`（thinkingLevel MINIMAL）→ `3.1-flash-lite-preview` → `3-flash-preview`；原文用 `<原文>...</原文>` 包裹并明确只翻译不回应；`sanitize_translation()` 清标签/引号/代码块/多行解释、拒绝助手口吻与假名/韩文残留（invalid 只本轮跳过不冷却）；提示词强调字面翻译、不脑补游戏信息。
- 字幕框：`styles[kind].overlay_width` 为**固定预设框宽**（480–1200 滑块）；**外翻中（`sub`）一句一行**（2026-12-27 改回 `8e5e9c8`；2026-12-30 加严）：`_layout()` 对 `dst_kind == "dst"` 先用 `_split_sentences()` 按 `。！？!?…` 与英文句点拆句，再对每句单独 `_wrap_plain`，保证一条里含多句也各占一行、长句在框宽内自动换行，正在增长的当前句独立起行（`live=True`）；**中翻外（`voice`：`vdst`/`vdst_ruby`）仍保留 `_flow_text()` 连续排版**（多句接成一段，句间缺标点补「。」+ 两个空格，整段按框宽换行铺满）；`max_lines` 只限制译文视觉行，淘汰最旧行保留最新；原文小字仍独立 1 行。旧的盒宽自适应/auto_width 已彻底移除（旧配置键加载时忽略）。
- 聊天 OCR 识别优化（2026-12-30）：`CHAT_PROMPT` 改为只保留频道前缀 + 消息正文，明确不要输出玩家昵称/ID/括号特工名、频道统一 `[队伍]/[全体]`；`_parse_messages` 解析后调 `_clean_chat_line()`：解析频道（`[チーム]/[Team]`→`[队伍]`、`[All]`→`[全体]`），并剥离频道后、冒号前纯 ASCII/数字昵称（如 `[队伍] 123: 下包了` → `[队伍] 下包了`；中文“注意：”等正文不误剥）。实测模拟聊天图 4 行全部输出无昵称且译文正确。外翻中字幕也改为按句末标点拆句，同一条多句各占一行。新安装包 97,854,265 字节 SHA-256 `d5879dbf…ad219b`，`--selftest` 通过。
- 外翻中速度优化（2026-12-30 22:36，用户“先做第一个”）：`transcribe-live` VAD 停顿 500→350ms；`sub_finalizer.SentenceFinalizer` 改为 2 个 worker 并发、每句总 deadline 6.5s、单请求 3.5s、主模型 1.5s 未回就对冲备选模型；所有文本模型请求复用 `ptt_translator.HTTP_POOL` 长连接（不再 urllib 新建 TLS）。`HttpPool` 增 `retries` 参数（新建连接 `TimeoutError` 不重试避免双倍等待）、复用旧连接给 1.5s 短超时并在取用时用 `select` 检测空闲过期/可读失效连接。单测：VAD 350、正常解析、对冲先返备用、429 快速切换并冷却、invalid 不冷却、2 worker 约 0.36s 并行完成、停止 0.16s 退出、连接池超时/旧连接重试/失效检测均通过；源码 `app.py --selftest` 通过。
- 聊天 OCR 失灵修复（2026-12-31 21:58）：`chat_ocr.recognize_chat` 改走 `ptt_translator.HTTP_POOL` 长连接（`_http_post` 返回 `(payload, err)`，不再 urllib 每图新建 TLS），模型链补第三档 `gemini-3.1-flash-lite-preview`，整次总超时 12s/单模型 6.5s，成功日志 `chat ocr ok: model=...`；`main_window` 基线只在成功时提交（失败不消费基线、自动重试），空结果容忍一次（`_chat_empty_streak` 连续两次空才清聊天区）。实测同图 2.88s 成功；单测覆盖 503 回退、invalid 重试、失败后重试、空结果保留/清空与基线提交；源码/打包 selftest 均通过。
- 外翻中质量第二组（2026-12-31，用户要求“不用词表，有时候有日常对话”）：不加日语/游戏词表，并移除外翻中转写原有的 `BASE_ASR_VOCAB` 27 词（`TranscribeLiveClient` 改 `inputAudioTranscription: {}`，保持干净输入）；整句重译新增上一句上下文：`main_window._sub_context_for_next()` 取紧邻且 8 秒内的上一句（已定稿 final 优先、未定稿用 live 预览，各截 160 字），`_on_asr_final` 调 `SentenceFinalizer.submit(seq, text, context=...)`；`_build_body` 加 `<上文>` 段与说明（只理解指代/省略、不重复翻译；日常闲聊按口语自然翻译、不硬套游戏术语）。单测上下文提示词、工作线程传参、主窗口上下文提取/传入与无词表配置均通过。
- 悬浮窗上下分区：`overlay.set_content()` 上方语音字幕（+原文小字）；`overlay.set_chat(lines)` 下方聊天区（同 QWidget 内 `chat_divider`+`chat` item，细分隔线、聊天文字偏冷浅蓝 `QColor(205,224,255,238)`，最多 `min(CHAT_MAX_LINES=3, max_lines)` 视觉行、没聊天自动收起、预览隐藏聊天）；整个窗口一起拖动/宽度/字号/背景/清空/显隐，高度变化底边固定向上长。
- 聊天框识别（`chat_ocr.py`）：02 页独立卡片（**无热键**：`btn_chat_region` 点一下 → 全屏半透明遮罩 → 拖动鼠标 → 松开鼠标保存，Esc/右键取消；仅主屏，游戏需无边框/窗口化全屏）。`CHAT_PROMPT` 只取玩家聊天并明确忽略系统/自动广播；`_parse_messages` 再经 `_is_system_or_broadcast` 按前缀（システム/系统/系統/ブロードキャスト/广播/播報/播报/System/Broadcast）与内容特征（が…敵を…発見、投票、投降、发现了敌人 等）二次过滤，含广播前缀被模型错翻成 `[队伍]` 的兜底。解析（2026-12-26 23:13 加固）：兼容 `{"messages":[...]}`、**顶层数组** `[{"src","dst"}]`、元素 `[src, dst]` 对、单条 `{"src","dst"}`、字段别名（`original/text/source/message/msg/content` → src，`translation/zh/target/zh_cn/cn/trans/result` → dst）、列表别名（`data/items/results/chats/list`）、markdown 代码块/带解释文字截取；合法空结果（`[]`、`{"messages":[]}`）返回 `[]`（清空聊天区），只有真正不认的结构（如 `[1,2]`、非 JSON）返回 `None`；`recognize_chat` 解析失败时**同模型重试 1 次**（再占 1 次配额、记 1 次聊天用量），HTTP 4xx/5xx/网络错误不重试直接回退下一模型。
- 触发机制：仅 `running && chat_ocr_enabled && chat_region && 非框选` 时 `_chat_poll_timer` 每 **400ms** 抓框选区域（QScreen.grabWindow 整屏裁剪、DPI 换算）→ 64×32 灰度签名与基线对比（|Δ|≥18 的格数 ≥4 才算变化，忽略光标闪烁）→ 变化后需稳定 **0.45s** 且距上次请求 **≥4s** 才发请求；同一时刻仅一个请求（busy 跳过轮询）；抓裁剪图放大/缩到最长边 ≤1600 编码 PNG → `ChatOcrThread` 调文本视觉模型（2026-12-31 起：复用共享 `HTTP_POOL` 长连接，模型链 `3.5-flash-lite → 3.1-flash-lite → 3.1-flash-lite-preview`，整次调用总 deadline 约 12s、单模型最多 6.5s）；`_chat_seq` 丢弃过期结果。**2026-12-31 修复“聊天框经常失灵”**：原来 `_fire_chat_ocr` 一发出请求就把 `_chat_baseline` 更新为当前帧，导致超时/503/限流/解析失败后同一画面不再变化，永远不会重试；现在基线改为 `_chat_fired_sig`，只有识别成功（或空结果容忍后确认清空）才提交为基线，失败保留旧基线，图片没变时下一轮（至少隔 4s）自动重试；模型偶发返回空列表时，若聊天区已有旧译文则先保留并重试一次（`_chat_empty_streak`），连续两次为空才清空收起，避免消息一闪而过。实测同一聊天截图 2.88s 成功（旧 urllib 路径同图 8.57s）。
- 配额：`model_quota.py` 每模型 **13 RPM / 480 次滚动 24h**（整句重译与聊天识别共用；`SentenceFinalizer._translate` 请求前 `acquire(timeout=1.5)`）；聊天识别另有 **8 RPM / 250 次滚动 24h** 软上限；429 冷却 60s（或更长）、503 冷却 20s；`chat_ocr` 解析失败会回退下一个模型。
- 聊天区显示：`_on_chat_ocr_done` 把本次 OCR 结果当作**当前聊天框可见玩家消息的镜像**，生成 `[聊天] {dst}` 列表（最多 8 条）整体替换 `_chat_lines`（不再 append-only）：消息滚出/聊天框清空/测试消息消失时对应译文立即消失；合法空结果清空聊天区并收起下半区；`_chat_seen` 只用于日志去重、不拦再次显示；`_refresh_overlay` 调 `overlay.set_chat()`；`_clear_overlay_displays` 清两窗聊天区；`_chat_reset_track` 在 `_start_sub/_stop_sub` 清空并 `_chat_seq += 1`。
- 界面：02 页改为页头固定 + 下方 `SmoothScrollArea`（`scrollBody02`），聊天卡片位于配置卡与电平/会话卡之间；05 设置页已移除聊天识别卡；`app.py --selftest` 校验 `chk_chat_ocr` / `btn_chat_region` 存在且无 `btn_chat_key`。其余保留：03/PTT 流式转写+离线回退、中翻外术语特化（外翻中干净输入）、显式代理、04 记录渲染、01/04/05 页面。

**当前安装版实机配置快照（`%LOCALAPPDATA%\KOEVRA\config.json`，23:05 读取，不含 Key 明文）**
- `chat_ocr_enabled=true`，`chat_region=[5, 1070, 575, 356]`；`scenario=game`；`device_key=loopback:扬声器 (Steam Streaming Speakers) [Loopback]`；`voice_input_mode=ptt`，`ptt_key=5`（鼠标侧键 1）；`sub_finalizer=true`，`valorant_terms=true`；`proxy=""`（自动探测）。
- `styles.sub={font_size:15, max_lines:3, bg_opacity:36, overlay_width:594, show_source:true, furigana:true}`；`styles.voice={font_size:20, max_lines:2, bg_opacity:32, overlay_width:647, show_source:true, furigana:true}`（用户实机调过的值；测试/截图前先备份 config.json / history.jsonl，不要拿默认值覆盖）。
- 当天实机：16:17–17:02 有运行（最后日志 17:02 已停止）；聊天 OCR 累计 93 次请求；`history.jsonl` 12-26 共 143 条。

**最近验证**
- 聊天 OCR API 实测（模拟 640×220 聊天图，4 行中·日·英混合）：2.9s 返回 4 条原文+中文译文全对；`_parse_messages`/系统广播过滤单测：6 条日志原例系统/广播全过滤、5 条玩家聊天全保留。
- 2026-12-26 23:13 聊天 OCR 解析/重试单测（临时脚本，已删）：顶层数组、空数组 `[]`、`{"messages":[]}`、`[src,dst]` 对、字段别名、单条对象、代码块/带前缀解释截取、系统广播过滤、重复 src 去重、助手口吻丢弃、`[1,2]`/非 JSON/`{}`/`{"messages":"x"}` 判 invalid 全通过；桩 `_http_post`：模型 0 首次 invalid → 同模型第 2 次成功（调用序列 `[3.5-lite, 3.5-lite]`）；模型 0 连续两次 invalid → 回退 3.1 成功（`[3.5-lite, 3.5-lite, 3.1-lite]`）；模型 0 HTTP 503 → 不重试直接换 3.1 成功。`py_compile chat_ocr.py` 通过。
- 2026-12-27 15:31 外翻中一句一行离屏单测（临时脚本，已删）：外翻中两句各自独占一行不拼接；当前增长句单独起行且仅它为 `live=True`；长句在 480px 框内自动折成多行、下一句另起新行；3 句 + `max_lines=2` 只留后两句（最旧裁掉）；原文小字独立 1 行不占译文行；中翻外两组仍按连续排版拼成 `Hi.  Yo.` / `第一句。  第二句`；语音字幕 + 聊天区 items 仍为 `dst, chat_divider, chat`；预览同样一句一行。`py_compile overlay.py main_window.py config.py` 通过；离屏 `app.py --selftest` 返回 `ok:true`（`chat_ocr_card:true`、`overlay_size:[591,124]`，`selftest.json` 已删）。
- 离屏测试：悬浮窗上下分区 items 顺序 `dst,src,chat_divider,chat`、语音行不含聊天、聊天行 `[聊天]` 前缀、`max_lines=1` 聊天 1 行、无语音只有聊天不画分隔线、预览隐藏聊天、清空还原高度底边不变；聊天镜像 A/B→只 B→空 清空/收起生效；RegionSelector 无热键拖框坐标与 Esc/右键取消；02 页滚动区域与控件归属；真实屏幕抓图/灰度签名/PNG 编码；`py_compile *.py`；打包版 `--selftest` 通过。

**已知问题 / 建议下一步**
1. ~~`gemini-3.5-flash-lite` 偶尔返回顶层 JSON 数组（日志 `invalid json: [`）导致 `_parse_messages` 判 invalid 回退~~ **已修（2026-12-26 23:13，提交 `79252ef`）**：`_parse_messages` 兼容顶层 list / `[src,dst]` / 别名 / 空数组，`_decode_json_container` + `_extract_items` 拆分；invalid 时同模型重试 1 次再回退（重试会再占 1 次 model_quota 与聊天软上限额度）。待实机跑一局确认日志里 `invalid json` 与 `chat ocr failed` 减少；若重试仍频繁 invalid 可检查模型输出是否被 maxOutputTokens 截断（当前 1536）。
2. 聊天 OCR 偶发 HTTP 500/503（日志 1 次 503），现有冷却+回退可自愈；若频繁可检查代理/配额，勿把聊天请求并发化。
3. 系统/广播过滤发生在 OCR 结果层：聊天框出现系统/广播时像素变化仍可能先花 1 次请求（无法在请求前知道文字）；结果过滤后不会显示，只有系统/广播时聊天区会清空收起。若要求零请求需本地图标/颜色识别，暂未做。
4. 夜间日志（16:50–17:02）仍有 PTT 流式连接 `1011 Deadline expired` 3 次自动重连、`capture stalled` 1 次自动重启，均自愈；关注后续频率。
5. 仍未做：本地声纹区分说话人；聊天识别只支持主屏、不写 04 字幕记录、不复制剪贴板；游戏热键（PTT）权限问题仍需用户点「管理员重启」；`valorant_terms` 表未跟 2026 新特工/枪械更新；安装包静默覆盖流程未自动化验证。
6. 次要 UI 文案：`README` 里“02/03/04/05”与 `HANDOFF` 第 9 节旧的“设置页序号 04”描述已历史遗留，最新以第 0 节为准。

## 1. 这是什么

基于 Gemini Live API（`gemini-4-live-translate`）的实时语音翻译工具，PySide6 桌面程序（Windows）：

- **方向 A · 外语 → 中文（字幕）**：采集电脑声音（WASAPI 回环，可选 VB-CABLE 只听人声），自动识别语种（日/英/韩等），把译文以半透明悬浮字幕叠在屏幕最上层（鼠标穿透）；原文小字在下，日语汉字上方带假名注音（SudachiPy）。
- **方向 B · 中文 → 外语（语音输入）**：麦克风与连接常驻，把说的中文实时翻成 日语/英语/韩语，**只显示文字**（外语大字在上、中文小字在下），不合成语音；默认「按住说话」——按住全局触发键（默认 F8，可自定义）才发送音频，松开等译文收尾后把这段外语写入剪贴板；可在 03 页切「常开翻译」连续显示。
- 两个方向可**独立启停**（02 / 03 页），首页「一键开翻」同时启停两者。
- 04 页「字幕记录」：自动保存最近 7 天（可改 1/3/7/14/30 天）的字幕记录；05 页「设置」。
- 使用场景（游戏 / 直播 / 视频）各一套提示词；术语替换；API Key 多把可切换；字幕样式按两路方向各一套。

## 2. 快速开始

```bat
:: 源码运行（Python 3.13，依赖见 requirements.txt）
启动.bat
:: 或
C:\Users\r6952\AppData\Local\Programs\Python\Python313\python.exe app.py
```

- 源码版配置：项目目录 `config.json`；日志：项目目录 `valo.log`
- 安装版：`installer\output\KOEVRA-1.2.0-Setup.exe`（93.3 MB，97,852,801 字节，SHA-256 `4d320574…ea620c0f`；GitHub Release `v1.2.0` 同资产）→ 装到 `%LOCALAPPDATA%\Programs\KOEVRA`；配置/日志在 **`%LOCALAPPDATA%\KOEVRA\`**（与源码版分开，覆盖安装不丢配置）
- 隐藏自检：`KOEVRA.exe --selftest` → 写 `<数据目录>\selftest.json`（窗口标题、数据目录、场景项、音频设备数、假名注音、overlay 尺寸）

## 3. 打包

```bash
python build.py              # PyInstaller onedir + Inno Setup 6 → installer/output/KOEVRA-<ver>-Setup.exe
python build.py --app-only   # 只出 dist/KOEVRA
```

需要：`pyinstaller`（已装）、Inno Setup 6（`%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe`）。

**改版本号要同步 4 处**：`build.py` 的 `APP_VERSION`、`installer/valo_translator.iss` 的 `AppVersion`、`main_window.py` 侧栏 `vX.Y.Z · GEMINI LIVE`、README 安装包文件名。（1.0.0 已解冻；1.1.0 首个 GitHub Release；当前版本 1.2.0，2026-12-28 已发布 Release `v1.2.0`。）

**打包踩过的坑（务必注意）**：

1. **不要用后台任务跑 `build.py`**：会话压缩/中断会杀掉 ISCC，留下**截断的安装包**（用户端报 “The setup files are corrupted”）。要前台跑完（约 2–4 分钟，PyInstaller ~1min + ISCC ~78s），并核对最终文件大小（1.2.0 = 97,861,100 字节，2026-12-31 21:58 重打，含 聊天框识别（无热键按钮框选 02 页 + 变化检测 + 视觉 OCR/翻译 + 共享配额 + 系统/广播过滤 + 顶层数组解析/同模型重试）+ 悬浮窗上下分区（上语音/下聊天）+ 外翻中一句一行（中翻外连续排版）+ 固定预设框宽 + 无热键框选 + Raw Input 触发键 + 字幕行数只限译文/原文独立开关 + 外翻中整句重译层及输出清洗/不串句 + Gemini 连接显式代理 + 中翻外术语特化（外翻中干净输入）+ 字幕记录渲染优化/原文定稿校正 + 按住说话流式转写（gemini-transcribe-live-1 常驻）+ 离线兜底 + keep-alive 连接池 + 对冲翻译 + 扩展识别词表 + 切页截图动画；SHA-256 `6b7052fe…2d2ea`）和日志里的 `Successful compile`。若旧 Setup 进程占用输出文件，ISCC 的 `/O`/`/F` 可输出新文件名。
2. 校验安装包完整性：文件末尾附近应能找到 `Inno Setup Setup Data` 标识（`data.rfind(...)` 在 size-1.5MB 左右，> 0 即完整）。
3. 沙箱**禁止**运行安装包做静默安装测试（`/VERYSILENT` 会被安全策略拦截），只能靠 ISCC 成功 + 结构检查 + 打包版 `--selftest`；最终“双击下一步装完启动”需要用户确认。
4. `build.py` 清理 `build/` 和 `dist/KOEVRA`，不会自动删旧安装包——打完手动删上一版 `installer/output/KOEVRA-*.exe`。

## 4. 代码地图

| 文件 | 职责 |
|---|---|
| `app.py` | 入口：`setup_logging()`（RotatingFileHandler → `APP_DIR/valo.log`）、`make_icon()`（读 `assets/KOEVRA.png`）、`--selftest`、建窗口 |
| `config.py` | 默认配置 / 加载归一化 / 保存；`APP_DIR`（冻结态 `%LOCALAPPDATA%\KOEVRA`）、`resource_dir()`（冻结态 `sys._MEIPASS`）；`DEFAULT_PROMPTS`（game/live/video）、`SCENES`、`VOICE_LANGS`、`DEFAULT_VOICE_PROMPTS`（ja/en/ko，按目标语言）；`STYLE_KEYS`/`STYLE_DEFAULTS`/`STYLE_TARGETS`（字幕样式：`sub` 外翻中 / `voice` 中翻外 各一套，`_norm_style()` 归一化） |
| `main_window.py`（~4386 行） | 全部界面与业务：侧边栏 5 页、控件、状态机、启停、设备列表、配置回调、字幕记录、托盘 |
| `overlay.py` | 字幕悬浮窗 `SubtitleOverlay(cfg, kind="sub"|"voice")`：**每个方向一个独立窗口**（`MainWindow` 持有 `overlay`=外翻中、`overlay_v`=中翻外）。内容接口 `set_content(lines, dst_cur, src_tail)`（`set_voice_content` 是兼容别名）；样式只取 `cfg["styles"][kind]`（`_style()`，旧平铺配置回退顶层）；**行数硬约束（只限译文）**：`max_lines` = 译文最多显示的视觉行数（自动换行计入，假名附在同一行内不另计），`_wrap_plain()` 用 `QTextLayout(WrapAtWordBoundaryOrAnywhere)` 精确拆视觉行，译文行超出从最旧的行丢、保留最新（`dst_rows[-dst_budget:]`，`dst_budget = max_lines`）；原文小字由 `show_source` 开关单独控制、最多 1 行、不占 `max_lines` 额度，超出保留末尾并加 `…`（`_ellipsis_tail` / `_ellipsis_ruby_row`）；纯文本与假名行都按算好的视觉行逐行绘制（不再用 `drawText` 自己换行），窗口高度因此有上限：`_fonts()` 按本窗口字号，`_layout()` 按 kind 出 `dst/src`（外翻中，src 支持 ruby）或 `vdst_ruby/vdst/vsrc`（中翻外：译文是日语且 voice 样式 `furigana` 开、`cfg["voice_target"]=="ja-JP"` 时走 `vdst_ruby`——`_voice_ruby()` 判断，用按 dst 字号缩放的 `f_ruby_dst`，`_paint_ruby` 通用化支持 base/ruby 透明度参数；否则纯文本 `vdst`，vsrc 中文原话纯文本），`_recalc()` 用本窗口宽度/透明度；`set_preview(preview)` 只接受 `kind` 为空或等于自己 kind 的预览；位置 `overlay_x/y`（sub）与 `voice_overlay_x/y`（voice），首次默认水平居中、离屏底 130px（voice 再高 170px，避免两窗口重叠），拖动松手发 `geometry_changed(x, y, w)`；`apply_style()` 重排；`set_placeholder(text)` 待命占位（如「待命」）：`_placeholder` 非空且无实录条目/预览时窗口显示居中呼吸小字（`placeholder_t` 1500ms 循环），`_sync_visibility()` 把 `_placeholder` 也算作可见条件，有实录内容自动让位，传空清除；2026-12-26 增 `_flow_text()` 连续排版（句间「。」+两空格铺满固定框宽，现仅中翻外 `vdst`/`vdst_ruby` 使用）；2026-12-27 外翻中 `dst` 改回一句一行（逐 block `_wrap_plain`，长句仍框内自动换行，`dst_rows[-max_lines:]` 裁旧留新）；`_chat_lines/set_chat()` 下方聊天分区（`chat_divider`+`chat`，上限 `min(3,max_lines)` 行，与语音同窗整体移动） |
| `furigana.py` | SudachiPy 分词取读音 → `(base, ruby)` 片段；不可用时退化纯文本 |
| `subtitle.py` | `SubtitleBuffer`：流式片段拼接、断句（`SENT_END` 含 `。！？!?….`）、`max_lines`、`tidy`（仅日语去空格，非日语保留空格）、`total_dst`、`src_tail()`；`on_final(text)` 回调：每收尾一句译文触发（字幕记录用；空回调异常被吞掉不影响字幕） |
| `gemini_live.py` | Live WebSocket 客户端线程：setup（`translationConfig.targetLanguageCode`、`inputAudioTranscription`（字幕方向 `{}` 自动识别；语音方向 `{"languageCodes":["zh-CN"]}`）、`outputAudioTranscription`）、`_sender/_receiver/_pinger`（`PING_INTERVAL = 1.0` 秒 ping 一次上报 `sig.latency`）、自动重连+指数退避、`sessionResumption` 句柄续接、`voice_mode=True` 时把 `modelTurn` 的 inlineData 音频通过 `sig.audio` 发出（当前 UI 不用）、`send_audio_end()` |
| `audio_capture.py` | `shared_pyaudio()` / `reset_shared_pyaudio()`（**全进程单例** PyAudio，活动流计数）、`list_devices()`（回环+输入，`loopback:`/`input:` key；虚拟输出设备 Steam Streaming Speakers / CABLE Input / VoiceMeeter 等经 `is_team_voice_device_name()` 识别为 `team: True`，标签 `[队麦] …` 并排最前；默认回环带 ★）、`base_device_name()` / `is_team_voice_device_name()` / `is_team_voice_key()`、`list_inputs()`（仅麦克风，默认输入带 ★）、`TeamMonitor(source_name, volume, on_error)`（队麦回放线程：`feed(x, ch, rate)` 在采集线程内做立体声/重采样/增益后入队（满则丢最旧），独立线程写默认输出（约 40ms 缓冲，float32/2ch，按默认输出采样率）；`set_volume` / `volume` 实时生效（0=静音丢弃）；默认输出与队麦源同名时报错防成环；`start/stop/alive`）、`AudioCapture(device_key, queue, on_level, on_error, gate, fallback_kind, mute_below=0, monitor=None)`（16k 单声道 s16 分块 100ms，`last_data_at` 心跳；每读一块原始 float32 先 `monitor.feed(x, ch, rate)` 再降混做 ASR；`_Resampler` 重采样）、`_level_percent(x)`（-60~0dB → 0~100 电平百分比）、`_NoiseGate(threshold, hold=0.30)`：`apply(chunk, now)` 低于阈值且超出 0.3s hangover → 返回等长全 0 静音块（保持 100ms 节拍），超过阈值放行并续 0.3s；`mute_below` 属性可在运行中直接改，下一块立即生效 |
| `hotkey.py` | 全局触发键：`DEFAULT_PTT_VK=0x77`（F8）、`MOUSE_BACK_VK=0x05` / `MOUSE_FWD_VK=0x06`、`normalize_vk(v)`（1–254 非法回 F8）、`vk_name(vk)`（常用键/鼠标侧键/Windows `GetKeyNameTextW`）；**Raw Input 后台监听**：`start_listener()` / `stop_listener()` / `listener_ready()` 启动独立线程隐藏窗口，`RegisterRawInputDevices(RIDEV_INPUTSINK)` 同时收键盘与鼠标（含侧键 XBUTTON1/2）的 `WM_INPUT`，`_decode_raw_buffer()` 解析（键盘包 40 字节/鼠标包 48 字节，按 `hdr_sz + sizeof(struct)` 校验，不能按 `sizeof(RAWINPUT)` 判断）；`is_down(vk)` = Raw 状态（`raw_is_down`，线程安全 set）+ `GetAsyncKeyState` 轮询兜底；`is_elevated()`（`shell32.IsUserAnAdmin`）、`relaunch_as_admin()`（`ShellExecuteW runas` 重启用，取消 UAC 返回 False） |
| `sub_finalizer.py` | 外翻中整句重译层：`AudioFanout`（把采集 PCM 同时投给 live-translate 与转写两路有界队列）；`TranscribeLiveClient`（`gemini-3.5-transcribe-live`，`responseModalities:["TEXT"]`、`realtimeInputConfig.automaticActivityDetection` 停顿 350ms/首尾灵敏度 HIGH、**`inputAudioTranscription: {}` 不带任何词表**（日常闲聊与报点通用）；只认 `inputTranscription` 的 FINAL，自动重连、单连接约 10 分钟重连）；`SentenceFinalizer`（1 个调度线程 + **2 个 worker** + 文本模型链 `FINALIZER_MODELS`：3.1-flash-lite(budget0) → 3.5-flash-lite(MINIMAL) → 3.1-flash-lite-preview(budget0) → 3-flash-preview(budget0)；限流 12 次/60s（超 2.5s 等待直接回退），429/4xx/5xx 冷却 60s、超时/网络错误冷却 20s；`_translate(text, context=None)` 用**对冲**：主模型发出后 1.5s 未回就并行下一个模型，谁先返回有效译文用谁；`submit(seq, text, context=None)` 可带上一句 `(原文, 译文)`，`_build_body` 用 `<上文>` 包裹并说明只用于理解指代/省略、不重复翻译，且提示日常闲聊按口语自然翻译、不硬套游戏术语；单请求 timeout 3.5s、单句 deadline 6.5s；HTTP 请求复用 `ptt_translator.HTTP_POOL` 经代理长连接（`retries=1`，新建连接超时不重试、旧连接超时最多 1.5s 就换新），不再用 urllib 每句新建 TLS） |
| `ptt_translator.py` | 中翻外「按住说话」流式转写 + 离线兜底混合管线：`PttStreamTranscriber`（`gemini-transcribe-live-1` 常驻 WebSocket，VAD silence 300ms/prefix 100/首尾 HIGH，`inputAudioTranscription` languageCodes zh-CN + 189 词 `valorant_terms.asr_vocab_zh()`；`_sender` 实时发音频队列、空闲每 10s 发 100ms 静音心跳、断线自动重连且不丢弃队列；`_receiver` 分发 `interimInputTranscription`/`inputTranscription` 给回调）；`AudioTee`（`AudioCapture` 的 `put_nowait` 同时写本地录音队列 rec_q 与流式队列 stream_q，`get_nowait` 只读 rec_q 供离线兜底）；`HttpPool`/`HTTP_POOL` keep-alive 连接池（warm/drop_all/自动重试）；`PttTranslator(seq, api_key, pcm, target_lang, system_prompt, on_result, proxy, terms_enabled, timeout, src_text=None)` 线程：`src_text` 非空时跳过转写直接翻译（流式路径），否则 `_transcribe` 调 `gemini-transcribe-1`（回退 `gemini-3.5-transcribe`，2.6s）+ `clean_asr_zh`；`_translate` 对冲请求（3.1-flash-lite 主模型 0.45s 后并行 3.5-flash-lite、再 0.45s preview；单请求 2.6s，总预算 4.5s），输出 `valorant_terms.normalize_for_target`；任务 deadline 7.5s；`cancel()` 取消旧任务，结果回调 `(seq, src, dst, ok, err)` |
| `valorant_terms.py` | 无畏契约术语特化（**仅中翻外**）：静态三语表 `AGENTS`（30 名特工 en/zh/ja）、`WEAPONS`（20 把枪械）、`TACTICAL`（28 条常用技能/报点 zh/ja/en，官方名取自 valorant-api.com 多语言数据）；`prompt_block_ja/en(target)` 生成紧凑术语表提示词（`prompt_block_zh` 现在不再用于外翻中）；`normalize_ja/en` 做英文单词边界替换 + 中文/片假名残留替换；`normalize_zh` 保留但外翻中不再调用；`asr_vocab_zh()` 返回 96 个中文词给中翻外识别，`asr_vocab()` 保留但外翻中转写不再使用。开关 `cfg["valorant_terms"]` 默认 True、仅 `scenario=="game"` 且目标语言非 `zh-CN` 时生效（`_terms_enabled(target)`） |
| `chat_ocr.py` | 聊天框识别：`CHAT_MODELS`（3.5-flash-lite thinkingLevel MINIMAL 主 → 3.1-flash-lite thinkingBudget 0 备 → 3.1-flash-lite-preview thinkingBudget 0 三档），`recognize_chat` 走共享 `HTTP_POOL` 长连接、总 deadline 12s/单模型 6.5s、invalid 同模型重试 1 次；`CHAT_PROMPT` 只取玩家聊天并忽略系统/广播；`_parse_messages` 经由 `_decode_json_container`（整段/方括号/花括号截取、去代码块）+ `_extract_items`（`messages`/`data`/`items`/`results`/`chats`/`list` 列表或顶层数组或单条对象）解析，字段 `_SRC_KEYS`/`_DST_KEYS` 别名与 `[src,dst]` 对，过滤 `_META_RE`/`_is_system_or_broadcast()`（前缀+内容双规则），空结果返回 `[]`、不认结构返回 `None`；`_extract_text` 取候选文本；`recognize_chat(png, key, proxy)` 同步请求，invalid 时同模型重试 1 次（再 acquire+record）再回退，HTTP 错误不重试；`ChatOcrThread` 后台线程；`RegionSelector` 全屏拖框遮罩（无参、无热键；松开鼠标确认、Esc/右键取消）；`_chat_has_room/_chat_record` 聊天软上限 8 RPM/250 次滚动 24h；导出 `_HAS_QT`/`chat_usage` |
| `model_quota.py` | 全局限流闸门：按模型 `acquire(model, rpm=13, rpd=480, timeout)` 原子占位（滑动 60s / 滚动 24h）、`mark_rate_limited(model, seconds)`、`cooldown_left`、`usage`、`reset`；被 `sub_finalizer.SentenceFinalizer._translate` 与 `chat_ocr.recognize_chat` 共用；429 冷却 60s、5xx 冷却 20s（子类另设） |
| `netproxy.py` | Gemini 统一出口选择：`resolve_proxy(configured)` 优先级 = 手动 `proxy`（`direct` 强制直连）→ 环境变量 HTTPS_PROXY/ALL_PROXY/HTTP_PROXY → Windows Internet Settings（ProxyEnable+ProxyServer，支持 `http=...;https=...` 形式）→ 本机常见代理端口 7890/7897/10809/10808/1080/2080/7891/8889；每个候选都用 HTTP `CONNECT generativelanguage.googleapis.com:443` 验证（`check_proxy`，超时 0.8s），取第一个 200；结果缓存 8s，失败探测过的代理冷却 10s，连接失败调用 `invalidate()` 重探；`websockets.connect(..., proxy=proxy)` 与整句层 urllib 的 `ProxyHandler` 都显式传入，不再依赖默认路由/系统代理开关；解决开游戏加速器（虚拟网卡接管默认路由）时 Gemini 直连 SYN_SENT/握手超时导致频繁重连 |
| `signals.py` | `AppSignals`：`source/target/status/info/error/level/latency/audio/turn_complete` |
| `theme.py` | 调色板常量、`font_ui/font_mono`、`apply_theme(app)` 全局 QSS |
| `ui_widgets.py` | 自绘控件 + 动效（参数对齐 Onkoku qtui/anim.py 与 widgets.py）：`Card / Btn(accent|standard|subtle|drop) / Bar / Dot / Badge / BrandMark / NavItem / Check / Segmented / AnimatedStack / SmoothScrollArea`。动画都走 `Property(float)` + `QPropertyAnimation`（16ms 级短过渡，可中途打断重定向）：Btn `hover_t` 160ms / `press_t` 90ms / `check_t` 160ms / `open_t` 160ms（箭头旋转 180°）/ `enabled_t` 160ms（可见时才动画，隐藏时直接落位）；NavItem `bar_height`/`select_progress` 300ms、`hover_progress` 200ms；Segmented `slider_pos` 160ms（胶囊在不等宽选项间插值滑动）；Check `check_t`/`hover_t` 160ms；Dot `pulse` 1600ms 循环（`set_pulse(bool)` 呼吸，最低 22% 透明度）；Bar 仍是 160ms 线性追赶，`set_threshold(v)` 在条上画黄色竖线刻度（0=不画，用于阈值位置）。`AnimatedStack.slide_to(index)` 新页从 +88px 上滑归位 300ms OutCubic：切页前后各 `grab()` 一张整页截图，用子控件 `_SlideVeil` 画纯色底 + 旧页截图 + 新页截图（动画只改 `offset`，每帧仅两次位图拷贝），期间 `target.setUpdatesEnabled(False)`、结束恢复重绘；`setCurrentIndex` 不带动画，`resizeEvent`/快速连切调用 `_stop_animation()` 清理遮罩并恢复新页；`Bar.set` 目标变化 <0.5 不重启动画；`Dot` 加 `showEvent/hideEvent`（隐藏时停呼吸，显示时按 `_pulsing` 恢复）；`SmoothScrollArea` 滚轮 180ms OutCubic 推滚动条 |
| `assets/` | `KOEVRA.png`（品牌图/窗口图标）、`app.ico`（由 logo 生成，多尺寸） |
| `build.py` / `valo_translator.spec` / `installer/valo_translator.iss` | 打包三件套（spec 收集 sudachidict_core/sudachipy 数据、hiddenimports `_portaudiowpatch`、排除 tkinter/google 等） |
| `README.md` | 面向用户的使用说明（已同步到 1.2.0） |

## 5. 核心状态机（main_window.py）

两个独立运行标志：

- `self.running` — 字幕方向（外语→中文）
- `self.voice_running` — 语音输入方向（中文→外语）

方法：

- `_start_sub()` / `_stop_sub()`：字幕方向。`_sess_sig` 为本次会话专用 `AppSignals` 桥；`_is_current()`（`self.sender() is self._sess_sig`）忽略旧会话迟到事件。停止时调 `_clear_overlay_displays(placeholders=False, keep_totals=("voice",))`：**两路悬浮窗上的旧字幕一起清空隐藏**（`overlay_v` 里的旧字幕不再残留），`voice_buf` 的显示内容清空但保留 `total_dst` 会话计数，语音方向会话本身继续运行；随后清会话统计、延迟、电平。
- `_start_voice()` / `_stop_voice()`：语音输入方向。`_voice_sig` 桥同理；`voice_buf` 存「译文=外语 / 原文=中文」；停止时调 `_clear_overlay_displays(placeholders=False, keep_totals=("sub",))`：两窗旧字幕一起清空隐藏，`buf` 保留 `total_dst` 计数，字幕方向会话继续运行；随后清 03 页统计。
- `_start()` / `_stop()`：主页一键——`_start` 先 `_ensure_key()` 再按需启动两个方向；`_stop` 调 `_stop_sub()` + `_stop_voice()`。
- 状态：`_sub_state=(kind,text)`、`_voice_state=(kind,text)`；`_set_status` 写字幕方向（02 页 + 存状态），`_set_voice_status` 写语音方向（03 页 + 存状态），两者最后都调 `_apply_home_status()` 刷新主页状态行 + 侧栏状态点（双开时主页显示 `字幕状态 · 语音输入就绪`；只开语音时显示 `语音输入：…`；都停显示 `已停止/未开始`）。
- `_set_running_ui()`：按两个标志分别禁用控件——Key 控件两方向任一运行就禁用；设备/场景/字幕刷新仅 `running` 时禁用；译成/麦克风控件（首页+03 页两套）仅 `voice_running` 时禁用；`btn_start` 仅双开时禁用，`btn_stop` 任一运行即启用。
- `timer`（120ms `_tick`）：任一方向运行即启动，都停才 `stop()`。负责：断句 tick、电平回落、字幕采集心跳（4s 无数据/线程死 → `_restart_capture`，60s 内 >5 次报错）、语音麦克风心跳（`_restart_voice_capture`）、两方向会话统计。
- 语音方向没有 `turnComplete` 依赖（翻译模型不回该事件）：只靠 `outputTranscription` / `inputTranscription` 流式文本。

## 6. 页面与控件

侧边栏 `NAV = [("01","实时翻译"),("02","外语→中文"),("03","中文→外语"),("04","字幕记录"),("05","设置")]`；stack 顺序同 NAV，常量 `PAGE_HISTORY=3`、`PAGE_SETTINGS=4`（`_goto_style` 用 `PAGE_SETTINGS`）。

- **01 实时翻译**：一键开翻（`btn_start/btn_stop` + `status_dot/status_label/latency_label/state_tag`）；左卡「音频来源」（`scene_seg` 游戏/直播/视频 + `device_combo` + `btn_device_drop` + `btn_refresh` + 提示 + `device_note`）；右卡「语音输入」（`voice_lang_seg` + `voice_mic_combo` + `btn_voice_mic_drop` + `btn_voice_mic_refresh` + 提示 `voice_hint`（随触发方式/按键动态更新）+ `voice_mic_note`）；底部「音频电平」`level_bar/level_pct/level_caption`、「本次会话」`session_label/session_num`。
- **02 外语→中文**：`btn_sub_start/btn_sub_stop`、`sub_dot/sub_label/sub_latency/sub_tag`；配置卡（同 03 页样式，可直接操作，与首页同步）：行序为「使用场景 `scene_seg2` → 音频来源 `device_combo2/btn_device_drop2/btn_refresh2` + 说明小字 `device_note2` → 输出位置 `sub_info_out`（「独立悬浮窗 · 中文字幕」）+ `btn_sub_style`（跳设置→字幕样式·外翻中）」；`device_note2` 与说明同行右侧有队麦回放控件 `team_monitor_label / team_monitor_slider(0-100) / team_monitor_val`（`_team_monitor_widgets`，只有选中 `[队麦]` 虚拟设备时才显示，运行中仍可调，`_on_team_monitor_volume` 写 `team_monitor_volume` 并实时改 `TeamMonitor.volume`）；`device_note2`：队麦源显示 ACCENT 色「队麦模式：只翻队友语音；游戏「语音聊天 → 输出设备」也要选它，原声会自动回放到默认耳机。」，普通回环显示「字幕翻译会用这个音频来源采集电脑里播放的声音。」，选中麦克风输入时变 WARN 色「当前是麦克风输入：听不到电脑里播放的声音，请切回带 ★ 的 [电脑声音]。」；底部 `sub_level_*`（含阈值滑块 `sub_threshold_slider` / 数值 `sub_threshold_val`）、`sub_session_*`（与主页同步更新）。
- **03 中文→外语**：`btn_voice_start/btn_voice_stop`、`v_dot/v_label/v_latency/v_tag`；配置卡：`voice_lang_seg2`、`voice_mic_combo2/btn_voice_mic_drop2/btn_voice_mic_refresh2`、`voice_mic_note2`、`voice_mode_seg2`（按住说话/常开翻译）+ `btn_ptt_key`（显示当前触发键，点击进入按键捕获）、`voice_info_out`（「独立悬浮窗 · 外语文字」）+ `btn_voice_style`（跳设置→字幕样式·中翻外）；底部 `v_level_*`（麦克风电平，`_on_voice_level` 更新，`_tick` 回落；含阈值滑块 `v_threshold_slider` / 数值 `v_threshold_val`）、`v_session_*`。**「最近输出」卡已删除**（`v_view` / `_update_voice_view()` 已移除），页面结构：启停卡 → 配置卡 → 音频电平 | 本次会话。
- **04 字幕记录**：`_page_history()`；控制卡两行——第一行方向分段 `hist_dir_seg`（外翻中 / 中翻外，内存状态 `_hist_dir`） + 计数 `hist_count`（`外翻中 · 共 N 条 · 保留 X 天`）；第二行「保留天数」`hist_days_combo`（QComboBox，1/3/7/14/30 天）+ 箭头 `btn_hist_days_drop`（`_wire_drop(..., "histdays")`，同样吞点击、支持滚轮）+「确定」`btn_hist_days_apply`（`_apply_history_days()` 才写 `history_days`、清理、落盘），右侧 `btn_hist_export`（`_on_history_export()` → `QFileDialog` 导出当前方向：CSV utf-8-sig `时间,方向,译文,原文` / TXT；空记录不弹框；取消无副作用）、`btn_hist_refresh`、`btn_hist_clear`（只清当前方向，确认框写明方向）。列表 `hist_scroll / hist_body / hist_body_v`，`_refresh_history_view()` 重建（只取当前方向 `recs`，按天分组：今天/昨天/日期，新→旧，最多显示 `HISTORY_DISPLAY_LIMIT=300` 条，超出有提示；移除旧条目前 `setParent(None)` 再 `deleteLater()`，否则测试的 `findChildren` 会拿到待销毁旧条目）。每条 `_history_row()` = 时间 + 方向标签（外→中 蓝 / 中→外 绿）+ 译文（可选中复制）+ 原文。数据方法：`_history_load()`（启动读 `history.jsonl` + 清理过期）、`_history_prune(save)`、`_history_save()`（原子写）、`_record_history(dir,dst,src)`（追加内存 + 追加写文件；当前在 04 页时 400ms 合并刷新 `_hist_refresh_timer`）、`_hist_dir_of(rec)` / `_hist_label(dir)`、`_on_history_dir_changed(index)`、`_sync_hist_days_combo()`。记录来源：`SubtitleBuffer.on_final` → `_on_sub_line_final`（译文套术语替换后记录，原文取 `buf.src_tail()`）/ `_on_voice_line_final`（`voice_buf.src_tail()` 中文原话）。操作反馈写本页 `hist_msg`（`_hist_notify(msg, tip)`，**不要用 `_set_status`**，运行中用它会把字幕状态覆成 idle）；实时追加刷新 `_refresh_history_view(keep_scroll=True)` 保持滚动位置（`_restore_hist_scroll` 带 RuntimeError 保护），切方向/手动刷新/改天数回顶部；`_on_nav` 进 04 页先 `_sync_hist_days_combo()` 丢弃未点「确定」的下拉选择。
- **05 设置**：可滚动长页（`_settings_scroll`，字幕样式板块 `_sec_style`），大标题分板块：API 密钥（`key_combo` 可编辑 + `btn_key_drop` + `btn_save_key` + `show_key`）、字幕样式（`style_seg` 外翻中/中翻外 + 4 滑块 `sl_font/sl_lines/sl_alpha/sl_width` 及对应值标签 `lab_font/lab_lines/lab_alpha/lab_width`、`chk_src`、`chk_furigana`、`btn_move/btn_preview/btn_clear`）、术语替换 `gloss_edit`、翻译提示词 `prompt_edit`、`btn_save`、使用帮助。样式方法：`_style(key=None)` 取当前方向样式、`_sync_style_seg()`、`_load_style_controls()` 回填控件（blockSignals）、`_on_style_target_changed(index)`、`_goto_style("sub"|"voice")`（切方向 + 跳到设置页并滚到 `_sec_style`）。

**双控件同步**：`_voice_lang_segs`（首页+03 页两个 Segmented）、`_voice_mic_combos`（两个 QComboBox）、`_voice_mic_notes`；`_scene_segs`（首页+02 页两个 Segmented）、`_device_combos`（首页+02 页两个 QComboBox，`_update_device_note()` 同时更新首页 `device_note` 与 02 页 `device_note2`：首页回环文案仍是「当前在听这个输出设备的声音（回环采集）。」，02 页是「字幕翻译会用这个音频来源采集电脑里播放的声音。」）。改一处：`_sync_voice_lang()` / `_set_voice_mic_key(key)` / `_set_device_key(key)` / `_on_scene_changed()`（写配置 + 同步全部控件 + 刷新提示）。`_reload_devices()` 会填充所有设备 combo 和麦克风 combo。02/03 页底部「音频电平」「本次会话」卡由 `_level_card(tag, threshold_title, threshold, on_threshold)` / `_session_card()` 统一生成（返回 `(card, bar, pct, cap, slider, val_label)` / `(card, label, num)`）；`_level_caption(v, threshold)` 决定说明文字（阈值>0 时低于阈值→「低于阈值 · 已忽略」，达到→「收音中」；阈值=0 沿用 v>6 为「收音中」）；阈值 getter `_sub_threshold()/_voice_threshold()`（0–80），回调 `_on_sub_threshold(v)/_on_voice_threshold(v)` 写配置、立即改正在跑的 `capture.mute_below` / `_voice_capture.mute_below` 并 `save_config`；`_make_capture()` 与 `_make_voice_capture(bridge)`（从 `_start_voice_session`/`_restart_voice_capture` 抽出）创建 `AudioCapture` 时带入对应阈值；`_start()` 直接调用 `_start_sub()`。

**下拉交互约定（五个 combo 都适用：`device_combo`、`device_combo2`、`voice_mic_combo`、`voice_mic_combo2`、`hist_days_combo`）**：
- 框体本身不响应鼠标点击（`eventFilter` 吞掉 Press/Release/DblClick），只能点右侧箭头（`Btn(kind="drop")`）或滚轮（`_wheel_combo` 循环切换）。
- `_wire_drop(combo, btn, kind)` 把 `combo.view()` 登记到 `_popup_map`；`_toggle_popup` 带 0.45s 防重开守卫（`_popup_seen`），解决“再按一次收不起来”；`_sync_popup_state` 每 100ms 轮询实际可见性同步箭头 `_open`。
- 新加 combo 要：`installEventFilter(self)`、`_wire_drop(...)`、在 `eventFilter` 的 `combos` 映射里登记、在 `_wheel_combo` 处理其 kind（`histdays` 滚轮只改待选项，点「确定」才落盘）。

## 7. 配置（config.json）

```jsonc
{
  "api_key": "...",                 // 当前生效 key（与 api_keys[key_index] 同步）
  "api_keys": [{"name": "AI Studio", "key": "..."}],
  "key_index": 0,
  "model": "gemini-4-live-translate",
  "target_lang": "zh-CN",
  "scenario": "game",               // game / live / video
  "device_key": "loopback:...",     // 字幕音频来源
  "voice_target": "ja-JP",          // 语音输入译成：ja-JP / en-US / ko-KR
  "voice_mic_key": "input:...",     // 语音输入麦克风（空 = 默认输入）
  "voice_input_mode": "ptt",        // 语音输入触发方式：ptt 按住说话（松开复制剪贴板）/ continuous 常开翻译
  "ptt_key": 119,                   // 按住说话的全局触发键（Windows 虚拟键码，默认 0x77=F8）
  "ptt_stream": true,               // 按住说话：按住期间流式转写（gemini-transcribe-live-1），失败/超时回退离线管线
  "prompts": {"game": "...", "live": "...", "video": "..."},
  "voice_prompts": {"ja-JP": "...", "en-US": "...", "ko-KR": "..."},
  "sub_threshold": 0,               // 02 页收音阈值（电平百分比 0-80，0=关闭）
  "team_monitor_volume": 80,        // 队麦模式回放音量（0-100，0=不回放）
  "voice_threshold": 0,             // 03 页麦克风阈值（0-80，0=关闭）
  "system_prompt": "...",           // = prompts[scenario]
  "glossary": "原文=译文\n...",
  "styles": {                       // 两路字幕样式各一套（外翻中 sub / 中翻外 voice）
    "sub":   {"font_size": 22, "max_lines": 3, "bg_opacity": 55, "overlay_width": 760, "show_source": true, "furigana": true},
    "voice": {"font_size": 22, "max_lines": 3, "bg_opacity": 55, "overlay_width": 760, "show_source": true, "furigana": true}
  },
  "style_target": "sub",            // 设置页字幕样式当前调整的方向：sub / voice
  "history_days": 7,                // 字幕记录保留最近多少天（默认 7，04 页可选 1/3/7/14/30）
  "sub_finalizer": true,            // 外翻中：实时预览 + 整句重译替换（false = 老的单路实时）
  "finalizer_prompt": "",           // 整句重译层提示词（空 = 按场景用内置 FINALIZER_PROMPTS 精简版）
  "proxy": "",                      // Gemini 连接代理：空=自动（系统代理/环境变量/探测本机常见端口）；direct=强制直连；如 http://127.0.0.1:7890
  "chat_ocr_enabled": true,         // 聊天框识别开关
  "chat_region": null,              // 聊天框区域 [x,y,w,h]（主屏逻辑坐标）；null=未框选（02 页按钮框选；chat_hotkey 已移除，旧键忽略）
  "valorant_terms": true,           // 无畏契约术语特化（仅中翻外：游戏场景生效；外翻中始终使用干净输入）
  "font_size": 22, "max_lines": 3, "bg_opacity": 55, "overlay_width": 760,   // 旧版平铺键，保存时自动镜像 styles.sub
  "show_source": true, "furigana": true,
  "overlay_x": null, "overlay_y": null,               // 外翻中悬浮窗位置
  "voice_overlay_x": null, "voice_overlay_y": null     // 中翻外悬浮窗位置（独立窗口）
}
```

- `load_config()` 会归一化：聊天配置 `chat_ocr_enabled`(bool)、`chat_region`(4 整数且 w≥40/h≥24，否则 None)，旧 `chat_hotkey` 自动忽略；`sub_threshold` / `voice_threshold` 收敛到 0–80（非法值回 0）；`team_monitor_volume` 收敛到 0–100（默认 80）；旧 `api_key` 迁移成 `api_keys`；`prompts` 缺失/写死「（日语、英语或韩语）」的旧默认自动升级为「（自动识别语种，不限语言）」；`voice_prompts` 里旧版“直接说出译文 / say the translation directly”的口播提示词自动换文本版；`source_lang` 已废弃（不再使用）。**样式迁移**：旧配置没有 `styles` 时，把顶层 `font_size/max_lines/bg_opacity/overlay_width/show_source/furigana` 同时作为 `styles.sub` 和 `styles.voice` 的初始值；`styles` 缺项/越界由 `_norm_style()` 补齐收敛；`save_config()` 写盘前把 `styles.sub` 镜像回顶层旧键（兼容旧版读取）。
- 设备/样式以实际 `config.json` 为准：最新安装版快照见第 0 节（2026-12-26 23:05：`device_key=loopback:扬声器 (Steam Streaming Speakers) [Loopback]`，聊天区域 `[5,1070,575,356]`）。源码版配置是独立文件（项目目录 `config.json`），测试前务必先备份。
- API Key 明文存 `config.json`；不要外发该文件。
- **字幕记录文件**：`<数据目录>\history.jsonl`（源码版=项目目录，安装版=`%LOCALAPPDATA%\KOEVRA`），每行一条 `{"ts": 1798..., "dir": "sub"|"voice", "dst": "译文", "src": "原文"}`；启动时 `_history_load()` 读入并按 `history_days` 清理过期记录；`load_config()` 把 `history_days` 收敛到 1–90（非法值回 7）。清空记录只清这个文件，不动 `config.json`。

## 8. 已完成的功能（按时间）

- Key 可切换列表（`api_keys` + 下拉 + 保存 + 显示明文）；音频来源下拉箭头/滚轮/刷新；Onkoku 风格 UI（侧边栏+卡片、自绘控件、`theme.py`/`ui_widgets.py`）
- 设置页合并 + 大标题板块
- 假名注音（`furigana.py` + overlay ruby 排版）+ 独立开关；停止即清空字幕
- 停止任一路时两路悬浮窗上的旧字幕一起收起（另一路会话/计数不受影响，新字幕到来会重新显示）；客户端 error / stopped 回调也会清掉该路旧字幕，不再残留
- 自动识别语种（不传 `languageCodes`；`languageAuto:true` 会 1007 报错）
- 使用场景提示词（游戏/直播/视频，`prompts`）
- 网络往返延迟（WebSocket ping，主页/02/03 页）
- 采集自愈（心跳重启）、每会话独立信号桥、运行日志 `valo.log`
- 中文→外语语音输入（第一版）：文本显示、不播音；首页右卡 + 03 页双份控件同步
- 02/03 独立页面独立启停；主页一键不变
- 02/03 页统一骨架：配置卡可直接操作（02 音频来源/使用场景与首页双向同步；03 译成/麦克风）+ 底部「音频电平 | 本次会话」（03 新增麦克风电平表 `v_level_*`）；03 的会话计数从「最近输出」移到独立「本次会话」卡
- 02 配置卡行序调整为 使用场景 → 音频来源 → 输出位置；02/03 的输出位置行加「调整字幕样式」按钮（`_goto_style` 跳到设置页字幕样式板块并自动切到对应方向）
- 字幕样式按方向分开：设置页「字幕样式」加 外翻中/中翻外 切换（`styles.sub` / `styles.voice` 各存 字号/行数/透明度/宽度/显示原文/假名），overlay 按区块方向分别取字号与原文开关；预览按所选方向显示对应示例（`PREVIEW` / `PREVIEW_VOICE`）
- 02 页音频来源下方加提示小字 `device_note2`（与 03 页麦克风提示同款，输入设备时橙色警告）；03 页砍掉「最近输出」；新增 04 页「字幕记录」（最近 7 天默认，按天分组，落盘 `history.jsonl`），设置页顺延为 05
- 04 页外翻中/中翻外分开查看（分段切换 + 各自计数/空态/清空）；保留天数改为下拉框 + 「确定」键才生效；新增导出（CSV utf-8-sig / TXT，导出当前方向全部记录）
- 修 bug：运行中导出/清空/改天数/切样式方向/刷新麦克风/保存设置不再把字幕状态与侧栏 LIVE 打回 idle；历史页实时追加保持滚动位置；未确认的保留天数在切页后自动复位；导出反馈缩短为一行小字（完整路径进 tooltip），避免撑宽控制条
- 动效（参考 Onkoku）：侧栏切页上滑进场 300ms、导航项选中条/底色/文字 300ms + 悬停 200ms、分段胶囊 160ms 滑动、按钮悬停/按下/勾选/展开箭头/禁用过渡、复选框勾选过渡、连接中/已连接的三个状态点呼吸闪烁、设置页与字幕记录页滚轮平滑滚动
- 两路字幕拆成两个独立悬浮窗（`overlay` 外翻中 / `overlay_v` 中翻外）：各自宽度/透明度/字号/原文开关/位置，拖动互不影响（各记 `overlay_x/y`、`voice_overlay_x/y`）；「移动字幕」只作用于当前样式方向；修掉锁定后「按住这里拖动字幕框」提示残留在屏幕上的老问题
- 中翻外译成日语时译文汉字上方也标假名注音（`vdst_ruby` 块，跟随 voice 样式的 `furigana` 开关；设置页中翻外方向不再禁用假名开关）
- 02/03 页收音阈值：电平卡内加滑块（0–80%，最左「关闭」）+ 黄色刻度标记；低于阈值的音频块在 `AudioCapture` 里替换为等长静音（`_NoiseGate`，0.3s hangover 防切句尾），两路阈值独立保存、运行中拖动立即生效；电平说明低于阈值时显示「低于阈值 · 已忽略」
- 队麦模式（零驱动、复用已有虚拟输出设备）：`list_devices()` 自动把 Steam Streaming Speakers / CABLE Input / VoiceMeeter 等标成 `[队麦] …` 并排最前；选中后字幕方向启动时 `_ensure_team_monitor()` 创建 `TeamMonitor` 并挂到 `AudioCapture.monitor`，由它把队友原声回放到系统默认输出（音量滑块 `team_monitor_volume`，0 不创建/静音，运行中可调；`_stop_sub` / `_on_error` / 状态 error/stopped 都会 `_stop_team_monitor()`）；系统默认输出与队麦源同名时 TeamMonitor 报错防成环。
- ~~进程级「[游戏语音] 仅队友麦」~~（**已移除**）：2026-12-23 实机复核，当前无畏契约的队麦混在 `VALORANT-Win64-Shipping.exe` 单条音频会话里，`RiotClientServices.exe`/`Riot Client.exe` 均无音频会话；进程回环拿不到纯队麦。已删除 `GameVoiceCapture`、`gamevoice:riot` 来源与 `capture-system-or-process-audio` 依赖（`requirements.txt`、spec、`THIRD_PARTY_NOTICES.md` 同步移除）；旧配置 `device_key == "gamevoice:riot"` 在 `load_config()` 自动回退为空。只翻队麦统一走「VB-CABLE + 游戏语音聊天输出设备」方案（帮助页/README 已重写）
- 中翻外「按住说话」：`voice_input_mode="ptt"`（默认，旧配置自动补）+ `ptt_key`（默认 F8）；连接/麦克风常驻，`_make_voice_capture` 在 PTT 模式给 `AudioCapture(gate=lambda: self._ptt_sending)`，不按键时音频块不入队；`_ptt_timer`（35ms 轮询 `hotkey.is_down`）→ `_ptt_press/_ptt_release`；按下清 `voice_buf.clear_visible()`（保留 `total_dst`）、悬浮窗显示「正在听…」；松开置 `_ptt_pending` 并调 `_voice_client.send_audio_end()`，`_ptt_finish_timer` 每 80ms 检查输出静默（目标译文静默 0.65s 或最多 6s）→ `_finish_ptt_copy()`：`voice_buf.finalize()` 收尾、把外语行写 `QApplication.clipboard()`、状态显示「已复制到剪贴板（N 字）」1.8s 后恢复；无内容不动剪贴板；再次按下先把未收尾的上一段复制掉；03 页 `voice_mode_seg2` / `btn_ptt_key`，按键捕获在 `eventFilter` 顶部（捕获时用 app 级 eventFilter，`nativeVirtualKey` 存键码，支持鼠标侧键 XButton，Esc 取消），运行中禁用；状态/错误/停止清 PTT 状态与定时器；常开模式 gate=None 行为不变。
- 按键翻译在游戏前台无效的修复：`hotkey.py` 改为 Raw Input（`RIDEV_INPUTSINK`，独立线程隐藏窗口，不抢焦点/不装钩子，键盘 + 鼠标侧键）后台监听，`GetAsyncKeyState` 保留兜底；03 页触发方式行新增「管理员重启」按钮（`btn_admin`，仅非管理员时显示；确认框→`_stop()`→`hotkey.relaunch_as_admin()` 成功后退出当前实例，UAC 取消则提示并继续运行）；帮助「常见问题」与 README 同步；`_quit`/`closeEvent` 调 `hotkey.stop_listener()`。
- 字幕行数硬约束：`overlay.py` 重写 `_layout`/绘制（`_wrap_plain` 视觉行拆分、译文保留最新 `dst_budget` 行、原文最多 1 行且 `…` 截断、假名按行绘制 `_paint_ruby_line`、`max_lines=1` 不显示原文）；设置页「显示行数」提示改为“译文最多显示几行（自动换行也计入，超出从最旧的行丢弃）；原文小字另算，最多 1 行，由「显示原文」开关单独控制”；后按用户要求把原文行独立出来（`show_source` 控制，不占 `max_lines`，`max_lines=1` 时也能显示 1 行译文 + 1 行原文），`_on_lines` 同时 `_apply_overlay_style()` 让预览即时重排。
- 外翻中「实时预览 + 整句重译替换」三路方案：live-translate 实时照旧；同一路音频经 `AudioFanout` 另推 `gemini-3.5-transcribe-live` 取可靠 FINAL 原文句（修复 live-translate `inputTranscription` 被停顿切碎/漏句尾词导致整句层翻歪的问题）；`SentenceFinalizer` 用整句文本模型重译（模型链+冷却+限流+超时回退）后，结果回来原地替换该句实时译文并写入字幕记录。主窗口句槽 `_sub_entries`（seq/src/live/final/status/t0）+ `_sub_live_cur`，显示由 `_sub_display()` 组装（`lines + cur` 仍受 overlay 行数硬上限约束）；`_on_asr_final` 建槽并提交、`_on_sub_final_ready` 提交最终稿、`_on_sub_final_failed`/pending 超 15s 用实时译文回退收尾、`_tick` 句数改用 `_sub_done_count`；`_start_sub` 创建 fanout/转写/整句线程并接 `bridge.asr_final/final_ready/final_failed`；`_stop_sub`/错误/清空都会清理句槽并停线程；`sub_finalizer=false` 时完全走原来的 `SubtitleBuffer` 路径。
- Gemini 连接代理（加速器 / 代理共存）：新增 `netproxy.py`，`GeminiLiveClient` / `TranscribeLiveClient` 构造接收 `proxy` 并在 `websockets.connect(..., proxy=...)` 显式指定（不再让 websockets 自动读环境变量或被默认路由带走），`SentenceFinalizer._call_model` 用 `urllib.request.ProxyHandler` 显式指定同一代理；三个连接失败都会 `netproxy.invalidate()` 重新探测。`config.py` 新增 `proxy` 默认 `""`；05 设置页新增「网络代理」输入框（`proxy_edit`，editingFinished 自动保存并 invalidate，`_save_all` 同步写入；提示留空自动、`direct` 直连、手动 url）。
- PTT 识别修复（实测发现三处逻辑问题）：① `gemini_live.py` **不再发送 `realtimeInput.audioStreamEnd`**（实测会立刻截断译文：`市場はどう？いける？` 只剩 `市場はどう？`），删除 `send_audio_end()` 及调用；同一会话连续多次按键靠尾部静音自然分句，实测两次都完整。② `_ptt_release` 不立刻关采集门：`_ptt_tail_until = now+0.35`，`AudioCapture` gate 为 `_ptt_sending or time.time() < _ptt_tail_until`，把松开时未成块的 ≤100ms 尾音和静音一起送完，`_poll_ptt_key` 到点只关 `_ptt_sending`；`_ptt_reset_state/_ptt_abort_pending/_finish_ptt_copy` 清零 `_ptt_tail_until`。③ `_check_ptt_finish` 改为：有译文时 since≥1.8s 且安静≥1.6s，仅原文时 since≥2.2s 且安静≥1.6s，无输出 5.5s 才放弃，硬上限 8s（模型译文分片间隔实测 0.7–1.5s，旧 0.65s 会只复制前半句）。④ `GeminiLiveClient._sender` 空闲每 10s 补 100ms 静音心跳（`IDLE_SILENCE_INTERVAL`/`SILENCE_CHUNK`），实测 135s 不被 1008 client inactivity 踢掉；voice_mode 重连后不再 drain 队列（保住按住期间的话）。
- 无畏契约术语特化：新增 `valorant_terms.py`（官方三语特工/枪械 + 通用技能/报点表 + 输出校正 + ASR 词表）；`main_window.py` 加 `_terms_enabled()/_prompt_with_terms()/_apply_voice_terms()`，外翻中 Live 提示词、`_sub_finalizer_prompt()` 与中翻外提示词在游戏场景自动追加术语表；`_apply_glossary()` 先 `normalize_zh` 再套用户术语；`_refresh_overlay` 中翻外显示、`_finish_ptt_copy` 剪贴板、`_on_voice_line_final` 记录都经过 `_apply_voice_terms`；05 设置页翻译提示词卡片新增「启用无畏契约术语特化」`chk_terms`（`_on_terms_changed` 自动保存并刷新）；`sub_finalizer.py` `BASE_ASR_VOCAB` + `valorant_terms.asr_vocab()` → `ASR_CUSTOM_VOCAB`（154 词），`gemini_live.py` voice 模式 `inputAudioTranscription` 加 `customVocabulary`（96 个中文词，terms_enabled 控制）。
- 字幕记录页性能优化：原先每行一个 QLabel+布局，300 条首次/刷新实测 850–1300ms（翻译中每来一句就卡主线程），进 04 页 400ms。改为单个 `QTextBrowser` 渲染整份 HTML（`_history_html()`/`_hist_text()`），同一数据 43–50ms、切页 20ms 左右；`hist_scroll/hist_body/hist_body_v/history_row` 已移除，滚动条与滚动恢复改用 `hist_view.verticalScrollBar()`；保留方向切换、记录天数、导出 CSV/TXT、清空、仅显示最近 300 条提示。
- 外翻中原文字幕校正：新增 `_sub_src_tail()`；整句层开启时底部原文小字优先显示 `_sub_entries[-1]["src"]`（专用转写定稿、经 tidy_japanese 与术语校正的完整原文），不再是 Live 实时 inputTranscription 的旧/截断文本；无句槽时退回 `buf.src_tail()`。`_refresh_overlay()` 的 finalizer 分支改用 `_sub_src_tail()`；整句重译结果原地替换译文 + 原文同步为定稿。
- 按住说话（中翻外）重构为离线两段式：不再为 PTT 建立 Live 会话（`_start_ptt_session` 只建 Capture+AppSignals error/level + `voice_q` maxsize 300；`_start_voice` 按模式分支，常开模式仍走 Live `_start_voice_session`）。按住时 `AudioCapture` gate 只把音频入队；松开 `_ptt_release` 保留 0.35s 尾音，`_poll_ptt_key` 到点后等 `_ptt_collect_timer` 120ms 收齐，再 `_ptt_send_recorded` 取队列整段 PCM：时长 <0.35s → `_ptt_fail("说话太短，再按久一点")`，峰值<60 → `_ptt_fail("没有听到声音（检查麦克风）")`，否则起 `PttTranslator` 线程，结果经 `MainWindow.ptt_done` Signal(int,str,str,bool,str) 回主线程 `_on_ptt_result`；`_ptt_seq` 防旧结果/取消旧任务，`_ptt_press` 清空残留队列、`_check_ptt_finish` 只做 22s 兜底超时；成功后填 `voice_buf` 原文+译文、`_finish_ptt_copy` 复制剪贴板并记历史；`_ptt_fail` 清状态提示。`_on_voice_lang_changed` PTT 下只重置不重启会话；`_voice_ready_text` 改为“按住 X 说话 · 松开翻译并复制”。
- 翻译中切换页面卡顿修复（上次只优化了字幕记录页，其他页切页仍卡）：根因是切页动画移动真实页面导致整页反复重绘，叠加翻译期间常驻动画/10Hz 刷新（透明置顶 overlay 占位呼吸 QPropertyAnimation 出字后也没停、Bar 每次电平都重启动画、session/latency 标签每 120ms 无条件 setText/setStyleSheet）在主线程和 DWM 合成上抢资源。本次：① `AnimatedStack` 改截图位图滑动（见 ui_widgets 行）；② `overlay.py` 待命呼吸只在「无内容、无预览、窗口可见」时运行（`_sync_ph_anim/_ph_should_run`，`set_content` 有字即停、清空恢复、`showEvent/hideEvent` 控制），`_set_ph_t` 仅显示占位时 update，`_recalc` 宽高不变时不 `setFixedSize/move`；③ `main_window.py` 加 `_set_text_if_changed`，`_on_level` 文案/颜色不变时不 setStyleSheet/setText，`_on_latency` 文本相同跳过，`_tick` 的会话统计与电平回落只在变化时设文本；`_on_nav` 先刷新字幕记录页再切页（截图取到最新内容）。真实 Windows 窗口实测：模拟翻译（10Hz 电平 + 字幕流 + 状态计时）下切页事件循环最大间隔 9–12ms、无 >30ms 掉帧（改前偶发 41ms）；切页同步耗时首次 11–40ms（记录页首次含刷新约 117ms，之后 11ms）。
- 外翻中恢复干净模型输入（用户反馈加术语特化后外翻中效果差）：术语特化收窄为**仅中翻外**——`_terms_enabled(target)` 对 `zh-CN/zh` 恒返回 False，`_start_sub` 的 `GeminiLiveClient` 直接传 `cfg["system_prompt"]`、`_sub_finalizer_prompt()` 只返回自定义/场景 `FINALIZER_PROMPTS`（不再 `_prompt_with_terms` 追加 1250 字术语表）、`_apply_glossary()` 删除 `normalize_zh` 只保留用户手动 glossary、`TranscribeLiveClient` 去掉 `terms_enabled` 与 `ASR_CUSTOM_VOCAB`，固定只带 27 个 `BASE_ASR_VOCAB` 基础报点词（不再注入 154 词特化表）；外层 `_prompt_with_terms/`_terms_prompt` 传 `zh-CN` 时返回原文；中翻外（PTT/常开）的术语表提示词、96 词识别、译文校正与开关保持不变；设置页开关改名为「启用无畏契约术语特化（中翻外）」并更新说明。
- 中翻外按住说话提速与识别增强（用户反馈速度太慢、中文识别一般）：日志分析旧版转写 2–5s + 翻译常 4s 超时后才回退（总 3.9–8.7s），根因是每次请求都新建 TLS 连接（每句两次）且翻译串行等待超时；`ptt_translator.py` 新增 `HttpPool` keep-alive 连接池（预热/复用/自动重连），`_translate` 改为对冲请求（主模型 0.45s 后并行备模型，先到先用），超时与总预算收紧（ASR 2.6s、翻译单请求 2.6s/预算 3.8s、job 7.5s）；`app.py` 启动与 `_start_ptt_session` 后台 warm 连接，`_on_proxy_changed` 清空连接池；`valorant_terms.py` 中文 ASR 词表扩到 189 词并新增 `clean_asr_zh()` 纠正明显同音误听；PTT 尾音 0.35→0.30s、收齐定时 120→70ms、轮询 35→25ms。实测端到端松开→剪贴板 2.9–4.4s（预热后），TTS 6 句识别/翻译基本全对。
- 中翻外按住说话接入流式转写：新增 `PttStreamTranscriber`（`gemini-transcribe-live-1` 常驻会话、VAD 300ms、189 词中文词表、10s 静音心跳、断线重连不清队列、`interimInputTranscription`/`inputTranscription` 回调）与 `AudioTee`（音频块同时进本地录音与流式队列）；`main_window.py` 新增 `ptt_stream_final/interim` 信号、`_ptt_silence_timer`（100ms 补静音块）、`_on_ptt_stream_*`、`_ptt_stream_finish/_fallback`，`_check_ptt_finish` 在松开后按“收到 FINAL + 活跃静止 0.15s”或 1.35s 超时回退/累计片段完成；`_ptt_press/_ptt_release/_ptt_reset_state/_ptt_abort_pending/_ptt_fail/_finish_ptt_copy` 同步清理流式状态；`_stop_voice_session` 停止流式线程；`config.py` 加 `ptt_stream` 默认 true；`PttTranslator` 加 `src_text` 直译模式、翻译总预算放宽至 4.5s。实测 4 条 TTS 端到端 1.02–2.53s，识别/译文全对；单测覆盖流式成功、超时回退、无原文回退、松开前已 FINAL、关闭开关五条路径；打包版 --selftest 通过。
- 字幕连续排版铺满预设框（修正上一版误解：不是框随文字伸缩，而是框宽度固定为 `overlay_width`，里面的**字幕文字**连续排版铺满框宽）：`overlay.py` 新增 `_flow_text(parts)`，把当前显示的所有句子（已定稿行 + 正在增长的当前译文）接成一段：前句没有句末标点则补「。」（句末逗号/顿号改「。」），句子间用 `SENT_GAP="  "`（两个空格）隔开；普通文本用 `_wrap_plain` 对整段统一换行，假名译文（`vdst_ruby`）用 `_ruby_lines` 对整段统一换行；`dst_rows` 仍按 `max_lines` 从最旧行裁到最新行；原文小字仍单独 1 行不参与流动。上一版的 `auto_width` / `overlay_cx` / 自适应盒宽代码与设置页“自适应”勾选已全部移除（旧配置里的 `auto_width` 键在 `_norm_style` 时被丢弃）。离屏单测：3 句短句从 3 行变 1 行 `A点。  转点。  小心背后`；29 句超长只保留最新 3 行；原文行独立；日语 ruby 多句合并 1 行。（2026-12-27 变更，`8e5e9c8`：用户要求外翻中字幕改回「一句一行」，`dst` 走逐句分行；`_flow_text()` 保留给中翻外 `vdst`/`vdst_ruby`，中翻外实测仍拼成 `Hi.  Yo.` / `第一句。  第二句`。）
- 聊天框识别设置移到 02 页 + 过滤系统/广播：`_page_to_zh` 改为「页头固定 + 下方 SmoothScrollArea」两段（`body` objectName `scrollBody02`，页高不够可滚动），`_chat_card()` 插在配置卡与电平/会话卡之间；05 设置页移除「聊天框识别 CHAT OCR」板块；`_chat_card` 文案更新（显示在下方聊天区、过滤系统广播、仍与整句重译共享配额）。`chat_ocr.CHAT_PROMPT` 改为只提取玩家聊天并明确忽略系统/广播；新增 `_is_system_or_broadcast(src,dst)` + `_SYS_PREFIX_RE`（システム/系统/系統/ブロードキャスト/广播/播報/播报/System/Broadcast 前缀）、`_SYS_DST_RE`（译文前缀系统/广播/播报）、`_SYS_TEXT_RE`（あなたのチームが降参/投票開始/が…敵を…発見/“(xx)が…発見”/重新连接/投票/投降/发现了敌人 等），`_parse_messages` 逐条过滤；即使模型把广播前缀错翻成 [队伍]，只要 src 含 `(ブロードキャスト) …が…発見` 也会丢。单测覆盖 6 条系统/广播（含日志原例）全过滤、5 条玩家聊天全保留。
- 取消聊天框框选热键：删除 `chat_hotkey` 配置/归一化、`_chat_vk/_chat_key_name`、`_chat_key_timer` 与 `_poll_chat_hotkey`、`_start/_cancel/_finish_chat_key_capture`、`eventFilter` 的 `_capturing_chat_key` 分支、02 页 `btn_chat_key` 按钮及 `_capturing_chat_key/_chat_key_down` 状态；`RegionSelector` 改为无参、只支持按钮启动后「拖动鼠标→松开鼠标确认」（Esc/右键取消）；`_start_chat_region_select` 不再区分 manual；`app.py --selftest` 的 `chat_ocr_card` 改为检查 `btn_chat_region` 存在且无 `btn_chat_key`。
- 悬浮窗上下分区（语音/聊天不混排）：`overlay.py` 新增 `_chat_lines`、`set_chat(lines)`（内容变化才 `_recalc(keep_bottom=True)/_sync_visibility/_update`）；`_layout()` 在原文行之后若聊天区有内容则加 `GAP_CHAT_TOP=9` + `chat_divider`(1px) + `GAP_CHAT_BOTTOM=7` + `chat` item（`f_dst` 字体、最多 `min(CHAT_MAX_LINES=3, max_lines)` 个视觉行，超出留最新；每行 `_wrap_plain` 独立换行；没有语音只有聊天时不画分隔线；预览时不计聊天行）；`paintEvent` 画细分隔线（白色 alpha 46）与偏冷浅蓝白 `QColor(205,224,255,238)` 聊天文字 + 黑色阴影；因为同一个 QWidget，整体拖动/宽度/字号/背景/清空/显隐天然一起，高度变化仍 `keep_bottom` 底部固定、向上长。`main_window._refresh_overlay` 不再把 `_chat_lines` 拼进语音 `lines`，改为 `overlay.set_chat(...)`；`_clear_overlay_displays` 调两窗 `set_chat([])`。离屏单测：语音+聊天 items 顺序 `dst,src,chat_divider,chat`，语音 rows 不含「聊天」，聊天 rows 以 `[聊天]` 开头且最多 3 行（max_lines=1 时 1 行），只有聊天时无分隔线，预览隐藏聊天，清空后高度还原、底部位置不变；主窗口集成分类显示与清空通过。
- 聊天框识别（Chat OCR）：新增 `chat_ocr.py`（`CHAT_MODELS` = `gemini-3.5-flash-lite` + `{"thinkingLevel":"MINIMAL"}` 主、`gemini-3.1-flash-lite` + `{"thinkingBudget":0}` 备；`CHAT_PROMPT` 要求忽略输入框/光标，保留/翻译频道前缀与玩家名，只输出 `{"messages":[{"src","dst"}]}`；`_parse_messages` 去代码块/引号/重复/助手口吻；`ChatOcrThread` 后台线程；`RegionSelector` 全屏半透明框选遮罩（无热键：02 页按钮触发后拖动鼠标、松开鼠标确认，Esc/右键取消；坐标按主屏逻辑坐标存 `[x,y,w,h]`））。新增 `model_quota.py` 共享配额闸门（每模型 13 RPM / 480 次滚动24h，`acquire(timeout)` 原子占位，429 冷却 60s/503 20s），`sub_finalizer.SentenceFinalizer._translate` 调用前 `acquire(timeout=1.5)`，429/5xx 同步冷却；`chat_ocr` 另加 8 RPM / 250 次滚动24h 软上限。`main_window.py`：新增 `chat_ocr_done` 信号与状态（`_chat_selector/_chat_busy/_chat_seq/_chat_baseline/_chat_dirty_sig/_chat_dirty_since/_chat_last_call/_chat_seen/_chat_lines`）、`_chat_poll_timer` 400ms 轮询：`_grab_chat_pixmap`（QScreen.grabWindow 整屏抓图按区域裁剪、自动按 DPI 换算）、`_chat_signature`（64×32 灰度缩略字节，变化需 ≥4 格差值≥18，忽略光标闪烁）、稳定 0.45s 且距上次 ≥4s 才 `_fire_chat_ocr`（裁剪图放大/缩到最长边 ≤1600 转 PNG，起 `ChatOcrThread`，`_chat_seq` 防旧结果）；`_on_chat_ocr_done` 把识别结果当作**当前聊天框可见消息的镜像**：按本次返回顺序生成 `[聊天] {dst}` 列表（最多 8 条）替换 `_chat_lines`（不再 append-only，因此测试时输入的旧消息/滚出聊天框的消息/聊天框清空后的内容会自动消失，空列表清空聊天区并收起下半区；`_chat_seen` 仅用于日志去重，不阻止再次显示），有变化才 `_refresh_overlay`；`_refresh_overlay` 调 `overlay.set_chat(self._chat_lines)` 显示在悬浮窗下方聊天区（不再拼进语音字幕）；`_chat_reset_track` 在 _start_sub/_stop_sub 清空，`_clear_overlay_displays` 清 `_chat_lines` 并调两窗 `set_chat([])`；`_chat_sync_timer` 仅在 running+enabled+有区域+非框选时运行。02 页独立「聊天框识别」卡片：`chk_chat_ocr`、`btn_chat_region`（点击框选）、`chat_region_label`（自 12-26 16:58 起取消 chat_hotkey 热键及相关捕获/轮询代码）；`app.py --selftest` 增加 `chat_ocr_card` 检查。实测：`recognize_chat` 对 4 行中日英混合模拟聊天图 2.9s 返回 4 条原文+中文译文全对；离屏测试框选坐标、变化防抖/最小间隔/忽略细小变化、字幕流展示与去重、真实屏幕抓图/灰度签名/PNG 编码全部通过。
- 外翻中整句重译“洗干净”：历史记录发现两类脏输出——① `Okay.` / `了解。` 这类短回答被模型当成对助手说的话，回“好的，请发送你需要翻译的原文。”；② 噪声/短词被脑补成游戏信息（`PC`→“中路有人”、`寝ている`→“死了”）。`sub_finalizer.py` 的 `_build_body` 改为把原文包在 `<原文>…</原文>` 里并明确只翻译不要回应；`FINALIZER_SUFFIX` 与 `config.py` 的 `FINALIZER_PROMPTS` 增加“原文只是待翻译内容、不要回话/解释/加引号标签原文、按字面译不脑补、只有明确报点才用报点说法”；新增 `sanitize_translation()` 剥标签/引号/代码块/多行解释、清连续标点和行首标点，拒绝助手口吻（`_META_RE`）与残留假名/韩文输出，`_translate` 对 invalid 只把该模型加入本轮跳过（不冷却），换链上下一个。`main_window.py`：`_sub_on_live_target` 不再把实时片段并入 pending 句槽（避免下一句预览混进上一句）；`_on_asr_final` 2.5s 内同文 FINAL 去重；`_sub_commit_entry/_sub_fallback_commit` 也走 `sanitize_translation`。实测 3.1/3.5-flash-lite：`了解。→收到。`、`Okay.→好的。`、`寝ている。→在睡觉。`、`ザック→扎克`，不再回话/脑补。
- 悬浮窗清空/停止辅助：`_clear_overlay_displays(placeholders=False, keep_totals=())` 清两路 `buf/voice_buf`（`keep_totals` 指定的方向保留 `total_dst`）、清内容和预览并隐藏两窗；`_clear()` 调它时传 `placeholders=True`（运行中的方向回到「待命」），`_stop_*` 传 `placeholders=False`（两窗直接收起）。
- 悬浮窗待命提示：`_start_sub/_start_voice` 时给对应窗口 `set_placeholder("待命")`，第一句字幕出来自动替换；`_stop_*`、状态/错误回调里清空（`set_placeholder("")`）；`_clear()` 清掉两路缓冲/内容/预览后，按运行标志把正在翻译的方向重新设为 `set_placeholder("待命")`（`self.running` → `overlay`，`self.voice_running` → `overlay_v`），已停止的方向传 `""` 保持隐藏
- 发布前 debug 修复：托盘「显示/隐藏字幕」再显示时把待命窗口也考虑进去（`_items or _placeholder or not locked`）；字幕记录页改为首次进入 04 页时才建列表（`_load_to_ui` 不再预渲染，启动更快、`_history_dirty` 初始 True 进页即刷新）
- 品牌更名 KOEVRA + logo（`assets/KOEVRA.png`、`app.ico`）
- 安装包（PyInstaller onedir + Inno Setup 6，中文安装界面，`%LOCALAPPDATA%` 安装，卸载询问保留配置）

## 9. 已知限制 / 可继续做

- 语音输入方向目前**只显示文字**，不合成语音、不写虚拟麦克风（播放/语音输出相关 `voice_out.py` 未保留；`hotkey.py` 已按新的按住说话+剪贴板方案重建）。
- 语音输入默认**按住说话**（`voice_input_mode=ptt`），但为了按下即说，麦克风采集线程和 Gemini 连接保持常驻，不按键时不发送音频——仍会占用所选麦克风；需要完全空闲可点停止或切回常开（常开模式下持续上行）。松开后要等译文收尾（通常 0.5–1.5s）才写剪贴板；没有内容不改剪贴板。触发键走 Raw Input 后台监听 + `GetAsyncKeyState` 轮询兜底；若游戏/反作弊以管理员权限运行导致普通权限读不到按键，点 03 页「管理员重启」（`hotkey.relaunch_as_admin()`，弹 UAC）以管理员身份重启。
- 字幕「显示行数」只限制译文行数（自动换行计入）：超出从最旧的行丢；原文小字由「在译文下方显示」开关单独控制、最多 1 行、不计入行数，所以 `max_lines=1` + 开原文 = 1 行译文 + 1 行原文。
- 聊天框识别限制：只支持主屏框选、游戏需无边框/窗口化全屏；无热键（用 02 页「框选区域」按钮）；聊天区最多 `min(3, max_lines)` 视觉行、没有玩家消息自动收起；不写入 `history.jsonl`、不复制剪贴板；系统/广播在 OCR 结果层过滤（出现时仍可能耗一次请求）。
- 聊天 OCR 已知问题：3.5-flash-lite 偶发返回顶层 JSON 数组/HTTP 500/503——2026-12-26 23:13 已加固解析（顶层数组/别名/空数组）并加同模型 invalid 重试 1 次（`79252ef`，尚未重打安装包），数据见日志确认效果；聊天请求与整句重译共用 `model_quota`（13 RPM/480 次每 24h），聊天另有 8 RPM/250 次软上限（invalid 重试会多占 1 次），重度整句重译+长时间游戏可能触顶，届时可加付费/换项目。
- 游戏内置语音如果和音效在同一进程内混音（无畏契约当前版本、CS2、Apex、PUBG 等），系统层面拆不开队麦；只能靠游戏内「语音聊天 → 输出设备」单独选虚拟设备（Steam Streaming Speakers / VB-CABLE / VoiceMeeter）分流（无畏契约、守望先锋 2、堡垒之夜、英雄联盟支持），或让队友改用 Discord / KOOK / Steam 语音。
- 队麦模式回放走系统默认输出（约 40ms 缓冲 + 输出设备延迟，通常几十到一百多毫秒）；默认输出不能是那个队麦虚拟设备（否则会成环，TeamMonitor 报错不打开）；没装 Steam / VB-CABLE / VoiceMeeter 时列表里不会有 `[队麦]` 项。
- 术语替换（`glossary`）只作用于字幕方向（`_refresh_overlay` 里对 `buf` 生效），语音方向未套用。
- 中翻外假名注音只作用于**译成日语**时的译文汉字（`voice_target == "ja-JP"`）；译成英语/韩语不标；中文原话小字（`vsrc`）是中文，不注音。设置页「汉字上方标假名」两个方向都可开，各存各的 `furigana`。
- 02/03 页结构：启停卡 → 配置卡（可直接改）；02 页配置卡后还有独立「聊天框识别」卡，且 02 页整页可上下滚动（`_page_to_zh` 页头固定 + `SmoothScrollArea`）；底部都是「音频电平 | 本次会话」（03 页的「最近输出」已砍掉，记录统一在 04 页看）。
- 整句层限额与成本：免费档下 `gemini-3.1-flash-lite` / `gemini-3.5-flash-lite` 约 15 RPM / 500 RPD（官方不再固定公开，以 AI Studio 限速页为准），整句层限流 12 次/分钟会主动跳过超出的句子；3.5-flash-lite 需 `thinkingLevel: MINIMAL`（`thinkingBudget:0` 会 400），3.1-flash-lite 用 `thinkingBudget:0`；3.8-flash/3.5-flash 实测超时/503 不放进模型链；转写 `gemini-3.5-transcribe-live` 单连接约 10 分钟，断开会自动重连，重连瞬间可能漏极短音频。
- 代理说明：WSS Live 与整句层 HTTP 都走 `netproxy.resolve_proxy()` 选出的出口；启动/每次重连会做一次代理探测（手动/环境/系统代理都不可用时最多约 1 秒后命中本机 7890，之后缓存 8s）；环境变量里若残留不可用代理（如 WorkBuddy 自身的 2575）会在验证失败后被跳过。代理全部不可用才直连；直连被加速器接管时会表现为握手超时后按退避重试。手动指定 `http://127.0.0.1:7890` 时始终只走该代理。
- 中翻外 PTT：松开后等待模型把译文分片吐完（安静约 1.6s; 通常松开后 1.8–3s 写剪贴板），不再用 `audioStreamEnd`；PTT 待机靠 10s 静音心跳保活。模型对极短中文口语句子的翻译本身仍可能偏意译（如「疾风站一下」→「疾風、ちょっと」），这是 `gemini-4-live-translate` 的模型能力问题，不是按键识别；日志里原文转写是正确的。
- 按住说话管线延迟（2026-12-25 流式转写版）：语音方向启动时建立常驻 `gemini-transcribe-live-1`（冷启动连接+setup 约 1.5s，后台进行；10s 静音心跳保活）；按住期间音频实时推流、松开后补 100ms 静音块直到 FINAL，实测松开→FINAL 约 0.1–0.65s；随后整句翻译（连接池 + 对冲）约 0.6–2.0s；端到端实测松开→剪贴板 1.0–2.5s（旧离线版 2.9–4.4s）。若释放后 1.35s 内没拿到 FINAL（断线/无语音/异常），自动回退离线整段录音→`gemini-transcribe-1` 管线；`ptt_stream=false` 可关闭流式路径。常开模式与字幕仍走 Live。
- **状态提示约定**：普通操作提示（04 页操作、样式方向切换、刷新设备、设置页保存、弹窗空列表等）统一走 `_notify_idle(text)`——只在字幕方向没在跑时才写 02 页状态行，运行中只记日志；直接 `_set_status("idle", ...)` 会把「已连接 · 正在翻译」与侧栏 `LIVE` 覆盖成 idle。
- 字幕记录只记**已收尾**的句子（半句/被停止清掉的不记）；页面最多渲染当前方向最近 300 条（全部仍保存在 `history.jsonl`）；超过保留天数的记录在加载/刷新/点「确定」改天数时自动清理，按方向清空后不可恢复（清空不影响另一方向）。导出的是当前方向在保留期内的全部记录（不受 300 条显示上限限制），按时间从旧到新。
- 两路字幕已是两个独立悬浮窗（位置/宽度/透明度/字号各自独立）；「移动字幕」只解锁当前样式方向（外翻中 / 中翻外）的窗口，切方向会自动锁回；`_end_preview` / `_clear` 同时清两个窗口的预览。
- 页面序号：01 实时翻译 / 02 外语→中文 / 03 中文→外语 / 04 字幕记录 / 05 设置；`_page_settings` 里若还有写死“02”的文案注意排查。
- `requirements.txt` 里 `google-genai` 实际未使用（可删）；`requirements` 里也无 pyinstaller（仅打包需要）。
- 语音输入方向 `gemini_live.py` 仍保留 `voice_mode` 的音频解析（`sig.audio`/`turn_complete`/`send_audio_end`），当前 UI 未接，留着以后做语音输出可用。
- 静默安装/覆盖安装流程未自动化验证（沙箱限制）。
- 代理环境下延迟常年 300–900ms（用户走阿姆斯特丹代理），延迟颜色阈值（150/350ms）偏严格，可按需调。

## 10. 测试与调试注意（踩坑记录）

- **动效约定（对齐 Onkoku）**：页面切换只做位移不做透明度淡入（自绘控件套 `QGraphicsOpacityEffect` 会整页栅格化、文字发虚）；动画属性用 `Property(float)`，隐藏控件（`not isVisible()`）时直接落位不启动动画（避免初始化/后台页出现半截状态）；测试/截图若断言视觉状态需等动画结束（导航 300ms、胶囊 160ms，截图脚本一般等 500ms）；`main_window` 切页走 `self.stack.slide_to(index)`，测试里 `stack.setCurrentIndex(...)` 不带动画。
- **不要用 `QTest.qWait` 等长时后台线程**：`qWait` 会饿死客户端线程导致连接迟迟不 ready；联调要用 `QTimer.singleShot` + `app.exec()`。
- 测试脚本里点「开始翻译」会把当前 combo 选择写回 `config.json`（`_save_controls`）；测试 `SubtitleBuffer.on_final` / 04 页会写 `history.jsonl`、点「确定」改 `history_days` 会写 `config.json`、导出会弹 `QFileDialog`（测试里把 `QFileDialog.getSaveFileName` 换成桩函数返回临时路径）——测试前备份 `config.json` / `history.jsonl`，测完还原；最后删除 `valo.log`、`__pycache__`、临时目录 `_t`。
- 多线程音频必须用 `audio_capture.shared_pyaudio()`，不能各自 `pyaudio.PyAudio()` + `terminate()`（会互相杀流导致进程崩溃）；`reset_shared_pyaudio()` 只在无活动流时重建（刷新设备用）。
- 翻译模型会持续回传静音音频块（语音输出模式），判断“说完”要忽略全 0 块——现在文本模式已不依赖音频。
- `gemini-4-live-translate` 单连接 13 分钟长跑稳定，未收到 goAway；断线用 `sessionResumption` handle 可续接（已单独验证）。
- 后台 `build.py` 会被会话压缩打断产生坏安装包（见第 3 节）。
- 用户运行中的实例会占用 `valo.log`，删不掉时跳过即可。
- 源码版与安装版数据目录不同：`%LOCALAPPDATA%\KOEVRA\config.json`（安装版）vs 项目目录 `config.json`（源码版）。
- 聊天框识别离屏测试要点（offscreen 无真实屏幕，抓图/PNG 需真实平台）：`RegionSelector()` 无参，用假鼠标事件 `mousePressEvent/mouseMoveEvent/mouseReleaseEvent`（`QPointF` + `LeftButton`）验证拖框坐标（QRect 右上/右下含端点，宽高为 +1）与 Esc/右键取消；`_chat_reset_track()` 后设 `_chat_seq=N,_chat_busy=True` 调 `_on_chat_ocr_done(N, msgs, err)` 可测聊天区镜像/清空；`_chat_poll` 用桩 `_chat_signature`/`_fire_chat_ocr` 可测防抖（0.45s）与最小间隔（4s）；测试真实抓图用默认 Windows 平台（不设 `QT_QPA_PLATFORM=offscreen`），`QScreen.grabWindow(0)` 在 2560×1440 DPR=1.0 实测可用。

## 11. 关键命令

```bash
PY="/c/Users/r6952/AppData/Local/Programs/Python/Python313/python.exe"
"$PY" -m py_compile *.py                    # 编译检查
"$PY" build.py                               # 打包（前台等完）
./dist/KOEVRA/KOEVRA.exe --selftest          # 打包版自检
"$PY" app.py                                 # 源码运行
```

测试素材可用 `edge-tts`（`python -m edge_tts --voice zh-CN-XiaoxiaoNeural --text "..." --write-media x.mp3`）+ `ffmpeg -i x.mp3 -ac 1 -ar 16000 -f s16le x.pcm` 生成，直接 `win.voice_q.put(...)` 喂给语音方向；字幕方向用 `winsound.PlaySound(x.wav, SND_ASYNC)` 播到回环设备。
