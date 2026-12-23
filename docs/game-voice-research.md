# 其他游戏的「只抓队友麦」逻辑调研（视频选题用）

> 调研时间：2026-12-23。游戏版本更新频繁，菜单名与进程名以发版时实机为准。

## 一句话结论

只抓「队麦」有三个层级，能不能做到只看游戏把语音放在哪：

1. **进程隔离（最干净）**：语音由独立进程播放，可以用 Windows Application Loopback（进程回环）只抓它。代表：**Discord、Steam 好友语音**（音效在游戏进程、语音在语音软件进程）。
2. **游戏里能单独选语音输出设备（可拆）**：把「语音输出设备」指到虚拟声卡（VB-CABLE 等），游戏音效仍走耳机，KOEVRA 只监听这个虚拟回环。代表：**无畏契约、守望先锋 2、堡垒之夜、英雄联盟、三角洲行动（待实机确认）**。
3. **语音和音效在同一进程里混好（拆不开）**：进程回环拿到的是整款游戏的混音，只能整段抓；想只要队麦得改用 Discord / KOOK / Steam 好友语音等外部语音。代表：**无畏契约（当前版本实测）、CS2、Apex 英雄、PUBG、彩虹六号、Dota 2 的内置语音**。

关键原理：**进程回环按「进程」切，不按「声道/音轨」切**；Windows 音量混合器也一样按应用分配，不能把一个游戏的队麦和枪声分开。所以层级 3 的游戏没有纯软件办法只取队麦。

**2026-12-23 实机复核（无畏契约）**：游戏运行时 `RiotClientServices.exe` 和 5 个 `Riot Client.exe`（Electron）进程均无任何音频会话；只有 `VALORANT-Win64-Shipping.exe` 在默认输出设备（扬声器 EDIFIER W820NB）上有一条活动会话，游戏音效能和队麦混在同一条流里；`VALORANT.exe` 只是启动器。此前“RiotClientServices 播放队麦”的假设已过时，原先的 `[游戏语音] 仅队友麦` 进程回环来源已从 KOEVRA 移除。

---

## 各游戏对照表

| 游戏 | 游戏进程 | 内置语音走哪 | 能单独选语音输出设备？ | 只抓队麦的方案 |
| --- | --- | --- | --- | --- |
| **无畏契约 VALORANT** | `VALORANT-Win64-Shipping.exe` | **游戏进程内混合**（实测见上） | 有（设置 → 音频 → 语音聊天 → 输出设备） | **VB-CABLE**：语音聊天输出设备 → `CABLE Input`，KOEVRA 选 `[电脑声音] CABLE Input`；进程回环对当前版本无效 |
| **守望先锋 2** | `Overwatch.exe` | 游戏进程内；语音聊天设备可与主输出分开 | 有（选项 → 声音 → 语音聊天设备 / 播放设备） | 语音聊天设备选 `CABLE Input`，KOEVRA 选 `[电脑声音] CABLE Input`；游戏播放设备保持耳机（详见下方监听问题） |
| **堡垒之夜 Fortnite** | `FortniteClient-Win64-Shipping.exe` | 游戏进程内 | 有（Settings → Audio → Voice Chat Output Device，与 Game Sound Output Device 分开） | 同上：Voice Chat Output Device → `CABLE Input` |
| **英雄联盟 LoL** | `League of Legends.exe`（客户端 `LeagueClientUx.exe`） | 客户端 / 游戏内 League Voice | 客户端语音设置里可单独选输出设备（以当前客户端为准） | 语音输出 → `CABLE Input`（优先，稳妥） |
| **三角洲行动** | `DeltaForceClient-Win64-Shipping.exe` | 游戏进程内 | 社区教程称「音频 → 局内语音」有输入/输出设备可选（**需实机确认**） | 若有输出设备：`CABLE Input`；否则只能整游戏抓 |
| **CS2** | `cs2.exe` | 游戏进程内，与音效混合 | **没有**（只有 Voice Input Audio Device，没有语音输出设备） | 拆不开；只能抓整个 `cs2.exe`，或让队友改用 Discord / KOOK / Steam 语音 |
| **Apex 英雄** | `r5apex.exe` | 游戏进程内，与音效混合 | **没有**（只有 Voice Chat Input Device） | 拆不开；外部语音软件分开路由 |
| **PUBG** | `TslGame.exe` | 游戏进程内 | 未发现独立语音输出设备选项 | 拆不开；整游戏抓或外部语音 |
| **彩虹六号：围攻** | `RainbowSix.exe` / `RainbowSix_Vulkan.exe` | 游戏进程内 | 未见独立输出设备（只有输入模式、语音音量） | 拆不开；外部语音 |
| **Dota 2** | `dota2.exe` | 好友语音走 Steam 语音（`steamwebhelper.exe` 等 Steam 客户端进程） | Steam 设置 → 语音 → 语音输出设备 | Steam 语音输出 → `CABLE Input`，或对 Steam 进程做进程回环（需实测） |
| **Marvel Rivals** | 以任务管理器为准 | 游戏进程内 | 可能有输入/输出设备选项（资料不一致，**需实机确认**） | 有输出设备走 CABLE；否则外部语音 |

外部语音软件（任何游戏通用）：

| 软件 | 进程/设置 | 只抓语音的做法 |
| --- | --- | --- |
| Discord | 用户设置 → 语音与视频 → 输出设备 | 输出设备选 `CABLE Input`；或对 `Discord.exe` 做进程回环 |
| KOOK / TeamSpeak / YY | 各自语音设置 → 输出设备 | 输出设备选 `CABLE Input` |
| Steam 好友语音 | Steam 设置 → 语音 → 语音输出设备；音频由 `steamwebhelper.exe` 等播放 | 输出设备选 `CABLE Input`；或进程回环（待实测） |

> 进程名基于常见安装（Steam / 官方启动器），不同平台或反作弊版本可能略有差异，实机用任务管理器确认。

---

## 两个方案各自的代价

### A. 进程回环（KOEVRA 已内置，仅无畏契约）

- 优点：不改任何音频输出、不用虚拟声卡、不影响耳机听队友、延迟最低、一键切换。
- 条件：语音在独立进程中播放；Windows 10 2004+ / Windows 11。
- 适用扩展：Discord、Steam 语音、以及其他把语音独立进程的游戏（需要逐个确认）。
- 不能做：同一进程里混好的语音和音效（CS2、Apex 等）。

### B. 游戏内「语音输出设备」→ VB-CABLE

- 操作：装 VB-CABLE → 游戏里只改「语音聊天输出设备」为 `CABLE Input` → KOEVRA 选 `[电脑声音] CABLE Input`。
- 代价：该设备的声音不会自动到耳机，需要「侦听此设备 → 耳机」或 VoiceMeeter 低延迟监听（通常几十毫秒延迟）；部分游戏要重启才生效。
- 适合：守望先锋 2、堡垒之夜、英雄联盟、三角洲（若确认有输出选项）、Discord / KOOK / Steam 语音。

### C. 拆不开的游戏（CS2 / Apex / PUBG / R6 等）

- 只能：① 接受整款游戏混音一起翻（靠 KOEVRA 的「收音阈值」压底噪，但枪声大仍会进字幕）；② 队友改用 Discord / KOOK / Steam 语音，再按上面 B 或进程回环分离；③ OBS 的「应用程序音频捕获」也只能抓整个进程，不能只抓队麦。

---

## 视频脚本提纲（建议 60–90 秒短视频 + 3–5 分钟详解）

**短视频版（60–90s）**

1. **痛点开场（5s）**：队友英文报点听不懂；开了翻译，枪声脚步全被翻成乱七八糟的字。
2. **一句话原理（10s）**：字幕软件听的是「谁在出声」——无畏契约的队麦由单独进程放，所以能只抓它；大部分游戏队麦和枪声混在一起，只能整段听。
3. **实机演示（20s）**：VB-CABLE 分流后 KOEVRA 音频来源选 `[电脑声音] CABLE Input`；画面左开枪、右说话：电平条只有说话才跳，字幕只出队友语音（注意：无畏契约当前版本队麦在游戏进程内混合，不能用进程回环，必须走语音输出设备分流）。字幕悬浮窗 + 中翻外按住 F8 复制到剪贴板顺带展示。
4. **其他游戏怎么办（20s）**：给出三档表——守望/堡垒/LOL/三角洲（语音输出选 CABLE）｜CS2/Apex/PUBG/R6（拆不开，用 Discord 等）｜Discord/Steam（直接输出选 CABLE）。
5. **结尾（5s）**：下载链接 / GitHub 仓库 / 提醒「仅读取音频输出，不注入不读内存」。

**详解版可加段落**

- Windows 三种录音方式对比动画：系统回环（整个设备）→ 应用音量混合器（整个应用）→ Application Loopback（整个进程树）→ 虚拟声卡分流（游戏内单独语音输出）。
- 现场演示 VB-CABLE + 守望先锋 2 的「语音聊天设备」设置，并展示「侦听此设备」带来的延迟/双路由方案。
- 演示为什么 CS2 / Apex 用进程回环还是会把枪声翻出来（电平条、字幕实录对比），引出「外部语音软件」。
- 顺带提到：KOEVRA 按 `F8` 按住说话、松开自动复制外语到剪贴板，适合游戏里只回一两句报点。

---

## 参考来源

- Riot 官方《无畏契约语音聊天疑难排解》：设置 → 音频 → 语音聊天，独立 Output Device / Input Device —— <https://support-valorant.riotgames.com/hc/en-us/articles/360045494694>
- 暴雪社区（守望先锋）语音聊天与播放设备分开设置说明 —— <https://tw.forums.blizzard.com/zh/overwatch/t/語音聊天/2729>
- 守望先锋 2 语音聊天设备与 Windows 默认通信设备关系讨论 —— <https://steamcommunity.com/app/1240440/discussions/0/3198114142284694344>
- Fortnite 语音聊天输出设备说明（Voice Chat Output Device 独立于 Game Sound Output Device） —— <https://m.wikihow.tech/Use-Voice-Chat-in-Fortnite>
- EA 官方《Apex 英雄语音聊天》（只有 Voice Chat Input Device，无输出设备选项） —— <https://help.ea.com/en/help/apex-legends/apex-legends/voice-chat/>
- Counter-Strike Wiki：CS2「Audio Device」「Voice Input Audio Device」设置项 —— <https://counterstrikewiki.com/Audio_Device>
- Ubisoft 支持：Rainbow Six Siege 语音聊天只有输入模式与音量设置 —— <https://www.ubisoft.com/it-it/help/rainbow-six-siege/article/using-open-mic-and-push-to-talk-features-in-rainbow-six-siege/000062510>
- Steam 聊天更新：Steam 语音支持选择独立音频输出设备；Steam 支持文档提到语音由 `steamwebhelper.exe` 承担 —— <https://steamcommunity.com/updates/chatupdate>、<https://support.steampowered.com/kb_article.php?ref=2598-RTZB-6114>
- 三角洲行动语音设置（社区教程，输入/输出设备） —— <https://598959950@game.sohu.com/a/1049636105_122647651>
- Windows Application Loopback（按进程树抓取，Windows 10 build 20348+）说明 —— <https://github.com/peilinok/winaudio/blob/main/README.zh-CN.md>
- 微软 WASAPI 环回录制文档 —— <https://learn.microsoft.com/zh-cn/Windows/Win32/coreaudio/loopback-recording>
- KOEVRA 当前实现：已移除进程级 `[游戏语音] 仅队友麦` 来源与 `capture-system-or-process-audio` 依赖；改为**零驱动的队麦模式**——自动把 Steam Streaming Speakers / CABLE Input / VoiceMeeter 标成 `[队麦]` 来源（复用已有虚拟输出设备，不必自己写驱动），采集其回环做字幕，并在软件内把队友原声回放到默认耳机（02 页回放音量，替代 Windows「侦听此设备」）。