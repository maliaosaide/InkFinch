# 墨雀｜墨水屏看板与语音回复实现方案

- **设计基线**　2026-12-15 · HNR667N · Android 16（SDK 36）· 横屏 1648 × 824
- **工程基线**　`main` 的 `3c77b51` · Android 0.5.1 · 后台服务 0.6.0
- **开发进度**　当前工作区已实现双栏状态、统一设备配对、两种转写引擎和四种原会话投递。使用步骤见 [Mac 端](../macos/README.md#语音回复) 和 [手机端](../android/README.md#语音回复)。

用户在墨水屏读完回复，点右下角麦克风，说出下一步要求，再点原位停止。文字出现在右栏底部。用户可以拉高草稿框核对整段话，必要时修改，点「发送」后由 Mac 上的原会话接收。收到明确回执后，草稿收起，右上角显示「已送达」，随后跟随真实会话状态更新。

**回复范围**　Claude Code、pi、DSH 分别通过宿主插件接收，Codex 桌面版需要使用本机共享 App Server。看板、通知、转写与回复共用同一份设备授权。只有能核对原会话和当前回合时才开放发送。

## 1. 已确认的交互

### 1.1 布局和操作尺寸

实机密度为 320 dpi。按截图测得应用可用区域约为 824 × 360 dp，分隔线在横向约 379 dp 处。实现时读取实际 WebView 可视区域和系统边距，避免把整块面板的像素尺寸写死。以 Android 默认缩放为尺寸基准。

| 位置 | 规格 | 行为 |
| --- | --- | --- |
| 左栏 | 宽 46%，沿用汇总、设置、会话行、选中箭头 | 状态变化只更新相关项。重排按会话身份保留选中项和视口锚点 |
| 右栏 | 宽 54%，标题左对齐，状态右对齐，下一行保留工具、终端和目录 | 长标题优先换行。正文保留 Markdown、代码块和可折叠终端画面 |
| 录音入口 | 右下角白底细描边圆形，直径 38 dp，麦克风图标约 21 dp，触控区 48 × 48 dp | 仅显示图标。图标随包提供，提供读屏名称「开始语音回复」。正文底部预留可滚过按钮的空间 |
| 录音中 | 同一落点变为空心停止方块，向左展开约 38 dp 高的白底细线条 | 从左到右为「取消」、静态声纹图标和「录音中」、停止。录音真正启动后才显示此状态 |
| 核稿栏 | 右栏底部覆盖层，默认总高约 162 dp | 第一行放小号回复对象、收起箭头、取消、重录、发送。收件人常规字 13，操作字 14，发送用约 56 × 28 dp 描边，实际触控高 48 dp |
| 草稿正文 | 默认 4 行，字约 17，行高 1.4，可上下滚动 | 转写后保留阅读焦点，点文字才弹键盘。回车用于换行，发送只认按钮 |
| 收起与恢复 | 点回复对象旁的向下箭头收起 | 悬浮入口换成铅笔图标，点开恢复该会话草稿。收起和丢弃是两个动作 |

看板沿用黑白配色。语音控件和发送按钮使用白底、深色轮廓。麦克风、停止、重录等图标从本地资源加载，断网时保留图形。录音期间不显示时长、闪烁圆点、动态音量条或滚动字幕。

### 1.2 上下拖动核稿框

1. 默认只画一条细分隔线。把整条上沿做成纵向拖动热区，按下时捕获单个指针，记住初始高度、纵坐标及触点横向位置。热区避开工具栏的有效点击范围。
2. 按住时，在落点显示约 54 × 19 dp 的白底细边椭圆，内含两条短横线。靠近两端时把椭圆限制在右栏内。松手、取消触摸、失去指针捕获或切换会话时立即隐藏。视觉提示只在操作期间存在。
3. 以实际行高计算变化量，`目标行数 = 起始行数 + round((起始 Y − 当前 Y) / 行高)`。小于约 6 dp 的手抖按轻点处理，越过阈值后本次手势只能调整高度。仅在跨过整行时更新高度。
4. HNR667N 横屏默认允许 2～8 行。轻点分隔线切到当前最大高度，再点恢复上次高度。方向键上下各调一行。记住用户选择的行数，收起再打开沿用。
5. 键盘弹出后，按可视高度扣除工具栏、边距和必要的上下文空间，临时限制行数。极矮时优先保留收件人、编辑行和发送入口。键盘退出恢复原行数。拖动过程中复用同一个编辑节点，保留输入法组合文字、光标、选区和草稿滚动位置。
6. 手指在正文里滚动、在编辑框里选字、在分隔线上拖动，各自只控制所在区域。音量键和蓝牙旋钮继续翻右栏正文，每次翻可见正文高度的约 85%，扣除覆盖层与固定提示所占高度。

### 1.3 右上角状态与异常

右上角回答「当前选中的会话正在做什么」。去掉原有大进度框。标题行常驻信息只放短状态，工具调用数、活跃子任务和原因按需展开。上下文占用率不进入这一版。

| 可核实的状态 | 标题右侧 | 点开后的内容与行为 |
| --- | --- | --- |
| 正在运行 | 普通字「正在执行命令」「正在修改文件」「正在生成回复」，缺少明确信号时显示「正在处理任务」 | 展示已确认的工具调用数和活跃子任务。正文暂时保留上一轮时标「上次回复」 |
| 请求用户操作 | 双线描边「需要你确认」「需要你选择」「需要你输入」 | 展示操作类型，引导回原工具处理。普通语音回复不能批准权限 |
| 当前回合明确失败 | **小块黑底白字「错误」** | 立即置顶提示，读长回复时持续可见。点开显示脱敏原因，缺少原因时提示回原会话查看。收到有效恢复或新回合事件后撤下 |
| 明确完成 | 普通字「已完成」 | 恢复可用的回复入口。只有进程存活或空闲信息时显示「等你」或「状态待确认」 |
| 语音消息获确认 | 普通字「已送达」 | 仅代表消息已进入原会话，下一条有效工作状态接管显示 |

左栏按「错误 → 待处理 → 在跑 → 等你」排序。同级保持稳定，左栏错误徽标与右上角统一写「错误」。其他会话出错时，更新对应行和汇总，沿用通知去重，保留正在读的会话。点那条会话或它的通知，再展示对应原因。

**异常要归到正确的位置。** 网络中断在左栏汇总提示，转写失败和发送未确认在草稿旁提示。单次工具调用失败、自动重试、主动中断、记录短时不可读都不能触发终态「错误」。旧回合的迟到事件不能覆盖新回合。

## 2. 墨水屏刷新与操作响应

手机看板通过 `/v1/board` 长轮询接收快照。Mac 本机网页每 5 秒读取一次 `/api/board`。渲染时排除只随时间变化的字段，数据相同就保留原页面。[看板渲染](../server/web/board.js) · [子任务采集](../server/app/collect.py#L393)

### 2.1 显示更新规则

| 触发 | 更新范围 | 调度方式 |
| --- | --- | --- |
| 轮询结果一致、心跳、时间变化、重复事件 | 无 | 不写 DOM，不改变正文或列表滚动位置 |
| 点击录音、停止、取消、重录、发送 | 右下控件或核稿区 | 触摸后立即反馈。采音、联网、识别均在主线程外执行 |
| 拖动核稿框 | 分隔线、编辑区高度 | 跨行才改尺寸，合并同一帧的手势事件，松手立即落实最终高度 |
| 普通工具连续切换 | 当前状态短句；展开时再改计数 | 连续事件可合并约 200～300 ms，短句相同直接跳过 |
| 错误、待处理、恢复、明确回执 | 对应行、汇总、当前会话状态或草稿 | 收到后优先应用，并丢弃过期的普通状态更新 |
| 新回复 | 目标会话正文 | 阅读到一半先缓存新版本，回到顶部或重新选择再替换；错误提示独立更新 |

将当前的 `render()` 拆成按会话 ID 更新列表、更新标题状态、更新正文、更新回复控件四处。复用已有 Markdown 解析、折叠状态、通知定位和 `positions`。列表只增删、移动或修改变化的节点。右栏状态和编辑器放在正文替换范围之外，避免 `innerHTML` 重建编辑器。错误提示使用可吸顶的标题区，正文滚动时仍可点开。

移除看板相对时间、用时、开始时间、离线秒数和录音计时。保留 `serverTime`、`finishedAt`、`since` 等协议字段用于去重和排序。比较显示数据时排除时间戳、心跳、未展开的计数和不可见窗格内容。后台通知继续按现有规则判定。[通知判定](../android/app/src/main/java/com/agentdesk/app/TurnAlerts.kt) · [物理翻页](../android/app/src/main/res/raw/page_detail.js)

### 2.2 状态怎样及时到达

- Mac `/api/board`、手机 `/v1/board` 和接入管理共用同一份 [BoardState](../server/app/board.py)。插件状态与对应回合一起合并，服务重启后使用新的版本前缀。Mac 只读看板不接收投递引用，管理接口只取各宿主可见、已注册和可回复的数量。仅能扫描本地记录的工具，其发现延迟取决于扫描周期与采集耗时。
- 首批插件把会话开始、结束、等待、错误和回执直接报告给 Mac 服务。前台 Android 用一条带版本号的 HTTPS 长轮询接收变化。服务收到关键事件就唤醒请求，空响应只续接，页面保持静止。
- 同一时刻只保留一个前台订阅。首次进入、版本断档或服务重启时取完整快照；平时只更新变化会话。用服务实例标识和递增版本处理旧响应。插件即时事件优先于同回合的旧扫描结果。
- 旧来源继续按需扫描。多个前台请求合并同一轮采集，避免每个长轮询都执行一次 `scan()`。新 Android 前台由原生层提供快照后，关闭该页面自带的重复定时请求。
- 后台沿用 `PollService` 和 `TurnAlerts` 的通知策略，默认 20 秒，可配置 5～120 秒。前台事件和后台轮询共用设备、会话、回合或请求标识去重。断网保留最后一次有效视图，恢复后重新同步。[后台轮询](../android/app/src/main/java/com/agentdesk/app/PollService.kt#L111)

## 3. 各端职责与代码落点

| 模块 | 现有入口 | 计划改动 |
| --- | --- | --- |
| 看板 | [index.html](../server/web/index.html)、[app.css](../server/web/app.css)、[board.js](../server/web/board.js) | 保留现有双栏与正文容器，增加独立的状态区域、右下浮层和草稿编辑器。把手势及草稿绑定集中到新增 `reply.js` |
| Android | [MainActivity.kt](../android/app/src/main/java/com/agentdesk/app/MainActivity.kt)、[AndroidManifest.xml](../android/app/src/main/AndroidManifest.xml) | 申请麦克风权限，管理前后台、键盘、通知跳转。新增录音控制器和受限的消息桥，录音字节只在原生层处理 |
| 设备通信 | [PairingActivity.kt](../android/app/src/main/java/com/agentdesk/app/PairingActivity.kt)、[Net.kt](../android/app/src/main/java/com/agentdesk/app/Net.kt)、[Prefs.kt](../android/app/src/main/java/com/agentdesk/app/Prefs.kt) | 统一处理设备身份、证书绑定、请求取消、结构化错误和回执查询 |
| Mac 后台 | [main.py](../server/app/main.py)、[config.py](../server/app/config.py)、[collect.py](../server/app/collect.py)、[progress.py](../server/app/progress.py) | 沿用 FastAPI 和现有 LaunchAgent。补充会话身份、设备授权、事件快照、本地转写和投递记录；把新路由与采集器分开 |
| Mac 独立应用与安装 | [主窗口](../macos/Console/index.html)、[DashboardController.swift](../macos/Sources/InkFinch/DashboardController.swift)、[安装脚本](../scripts/install-server.sh)、[Mac 打包脚本](../scripts/build-mac-app.sh) | 主窗口随 App 加载，不依赖后台在线。只有主文档可请求白名单内的本机操作；看板在隔离框架内只接收会话快照。菜单栏与 Dock 共用同一窗口，后台独立运行 |
| 会话插件 | [pi 扩展](../tools/pi/inkfinch.ts)、[本地通知 Hook](../server/app/mac_hooks.py)、[插件约定](../tools/README.md) | 新增 `tools/claude/` 的 Mod，扩展 pi 已有生命周期处理。消息接收与通知各自可用，退出 Mac 应用仍能通过后台服务回复 |

数据路径分为两次明确操作。停止录音只触发转写，点击发送才产生一次投递。

```text
录音    Android AudioRecord → 加密上传 → Mac 本地 Qwen3-ASR 或已授权的 DeepSeek → 手机可编辑草稿
发送    手机确认 → Mac 校验设备与目标 → 目标会话插件领取 → 宿主接收 → 手机显示回执
状态    本地采集器或插件 → Mac 合并状态 → 前台增量更新 / 后台通知
```

### 3.1 页面与原生层的边界

构建脚本将 `server/web` 的看板资产打入 APK。WebView 在应用专属 HTTPS 来源加载白名单资源，Kotlin 负责所有网络请求。更新看板界面时需要同步更新 APK。

- 使用 `WebViewCompat.addWebMessageListener`，仅接受应用自有来源和主框架消息。桥只支持选择目标、开始录音、停止录音并转写、取消、确认发送、查询状态等有限动作。外部页面和设置页都无法调用这座桥。
- Kotlin 保存配对身份、当前受信快照、录音任务、草稿键和待确认请求。JavaScript 管理排版、编辑与手势。原生层根据自己的快照核对目标，再发网络请求。WebView 缺少受限消息桥时，客户端提示更新。
- 用 `captureId` 关联一次录音，用 `draftRevision` 区分编辑版本。页面切换或任务取消后，迟到的识别结果只能回到原草稿且必须版本匹配。录音、模型回包及用户输入都按数据处理，使用文本节点或输入框的 `value`。

### 3.2 设备授权和传输

手机通过 HTTPS `8100` 完成配对和日常通信。Mac 菜单和本地网页使用仅绑定 `127.0.0.1` 的管理端口 `8099`。[设备 API](../server/app/voice.py) · [Android 网络层](../android/app/src/main/java/com/agentdesk/app/SecureApi.kt)

1. UDP `9999` 上的 `INKFINCH?` 查询只用于发现候选地址。客户端使用本地 HTTPS 接口拉取看板、轮询通知、转写和发送。
2. Mac 首次启动时生成自签名证书。菜单「配对手机」和 `--pair` 使用相同的五分钟一次性配对窗口。先核对两端显示的叶子证书 DER 的 SHA-256 前 16 位十六进制字符，再输入六位码。手机为后续连接保存完整 DER，校验证书内容与有效期。地址变更时，证书一致且原设备签名仍有效即可恢复。
3. Android 在 Keystore 中创建不可导出的设备密钥。Mac 登记公钥与允许的能力。使用标准 TLS 和带挑战值的设备签名换取短期会话授权，授权只在内存中使用。配对私钥交给系统密钥存储。证书变化、换 Mac 或撤销设备时停止写入，等待重新确认。
4. 写入能力分为转写与发送。服务端逐请求校验设备、权限和目标。Mac 仅在本机提供设备管理操作；局域网页面无权自行给手机开放发送。录音和消息放请求体，认证放请求头，访问日志与异常信息都不记录敏感内容。
5. 本机插件通过当前用户私有目录中的 Unix Socket 注册、领取和回报。目录权限 0700，套接字仅当前用户访问。使用独立的本地接口，避免把内部领取路由挂到局域网。复用现有私有目录与属主检查思路，投递需要双向回执。

## 4. 先解决原会话投递

### 4.1 区分看板行、真实会话和一次发送

当前 Claude 看板行 ID 包含工具、PID 和进程启动时间。同一进程执行 `/clear` 或恢复另一段会话时，这个 ID 可能复用。现有采集器也已读取 Claude 的真实 `sessionId`，应以它参与第二次核验。[会话登记](../server/app/collect.py#L76) · [行 ID 生成](../server/app/collect.py#L456) · [终端定位校验](../server/app/terminal_focus.py#L53)

| 标识 | 生成与用途 | 何时失效 |
| --- | --- | --- |
| `row.id` | 沿用列表、滚动与通知定位 | 行被移除或现有工具身份变化 |
| `conversationKey` | Mac 为真实会话生成的不透明标识。与配对 Mac、工具一起作为草稿键 | 新会话、清空或切换到另一真实会话 |
| `replyRef` | 后台绑定当前插件实例、真实会话、进程及启动时间的临时引用 | 插件重载、进程退出、身份冲突、服务重启或授权撤销 |
| `turnRevision` | 记录用户阅读和开始录音时对应的回合版本 | 新一轮出现、回退、切换分支或会话内容被重置 |
| `messageId` | Android 每次明确发送生成的 UUID，发送前先记录 | 同一次投递始终沿用。正文或目标改变后，须重新核对并生成新 ID |

录音前锁定目标，麦克风授权返回后再次核对。切换会话、锁屏或退后台时立即停止采音，取消本次未完成录音，已存在的文字草稿继续属于原会话。转写过程中可以浏览其他会话，返回后在原处查看结果。同名会话显示终端或短标识。身份变化时保存原草稿并提示重新核对，禁止静默改投。

若当前展示的是「上次回复」，或用户正在阅读被冻结的旧正文，而宿主已经进入新回合，必须提示用户先查看最新回复。旧草稿可以继续编辑，只有核对新的目标与回合后才重新启用发送。

### 4.2 各工具如何接收

**Claude Code。** 在当前交互式主会话内加载墨雀 Mod。通过 `$.session.id()`、`$.session.info()`、`$.prompt.read()` 获取身份、工作状态与已有草稿。利用 `$.http.fetch(..., { socketPath })` 从本机领取只属于这个实例的待投递消息，调用 `$.prompt.submit({ text, asUser: true })`，处理拒绝结果，并关联主会话的 `turn.start`。同一终端清空或恢复时重新读取真实 ID，不能只靠启动事件。运行前提和接口按本机 Claude Code 2.1.346 核对。[官方提交接口](https://code.claude.com/docs/en/plugins/mods/api#start-a-turn-from-a-background-job) · [对应版本类型定义](https://github.com/anthropics/claude-code/blob/v2.1.346/mods/types/claude-code.d.ts#L4183-L4235)

这里有两个必须实测的边界。缺少输入框时 `prompt.read()` 也可能返回空字符串；`prompt.submit()` 默认可能等待空闲，而 `wait: false` 会进入运行中的回合。仅对已确认的交互式终端开放，领取后和调用前分别核对实例、回合、空闲、弹窗与本地未提交输入。做一次「校验后 Mac 恰好开始输入或启动新回合」的并发测试。若该版本不能可靠阻止延迟误投，该适配器只开放录音核稿，并记录原因。

**pi。** 在现有扩展里复用 `session_start`、`agent_start`、`ui_prompt_start/end`、`agent_settled` 和 `session_shutdown`。发送前读真实会话 ID，检查 `ctx.isIdle()`、`ctx.hasPendingMessages()` 和 `ctx.ui.getEditorText()`。通过 `pi.sendUserMessage(text)` 发普通用户文本，保留默认关闭的命令与模板展开。用扩展来源的输入、实际用户消息和新一轮事件交叉确认，处理其他扩展拦截、改写和自动重试。[pi 1.5.0 文档](https://github.com/earendil-works/pi/blob/v1.5.0/packages/coding-agent/docs/extensions.md#L1649) · [示例](https://github.com/earendil-works/pi/blob/v1.5.0/packages/coding-agent/examples/extensions/send-user-message.ts)

**DSH 桌面版。** 插件使用 `ctx.agents.list()` 获取宿主已加载的会话，按完整的 `session-<uuid>` 与日志目录匹配，使用 `turnBoundaryOf(session).lastTurn` 比较回合。领取消息后重读 Agent 实例、归档状态、活动回合和队列，再通过 `sessionController.prompt` 提交文本。以 `messageId` 作为 `requestId`，宿主明确接受且新增的入队或用户事件中 `source.rpcId` 和正文都匹配，才回报已送达。[插件实现](../tools/dsh/replies.js)

**Codex 桌面版。** `thread/loaded/list` 只说明共享 App Server 仍把这些线程保留在内存中，不等于当前活跃、当前选中或仍有未完成任务。墨雀把 loaded 严格限定为投递资格，不再据此给看板补行：每次连接用 `thread/read` 读取已加载线程的运行时状态，只有 `status.type = active` 的线程（正在运行或等待输入）才作为进行中的主会话；其余可见行必须来自只读索引中近 30 分钟有真实回合活动的本地用户会话。两条路径都核对来源、归档状态，排除子任务，公开正文只认本地索引。原始线程与回合 ID 只在 Mac 内传递。

当前版本的 App Server 没有“桌面端当前选中线程”字段。墨雀不把焦点、窗口标题或最近更新时间当作选中身份，因此在桌面端打开一个空闲历史线程、但没有任何新回合超过 30 分钟时，它不会出现在看板；一旦有新的真实回合或运行时变为 active，就会重新出现。可由[后台配置登录项](../macos/README.md#宿主接入与更新保护)，或用[启动脚本](../scripts/open-codex.sh)让桌面端直连共享服务的 Unix 套接字。首次发现套接字或套接字重建时，墨雀先等桌面日志中出现本次本地 WebSocket 初始化成功的记录，避免抢先 `initialize` 改变进程级 `originator`，导致新桌面会话从索引筛选结果中消失。[上游对进程身份的说明](https://github.com/openai/codex/commit/fb7cfc813a4fa09a3fe479a33ca071c4c4f97fc3)

日志不作为投递授权。墨雀通过共享连接调用 `thread/loaded/list`、`thread/read` 与 `thread/turns/list`，最后一项仅取一轮元数据。领取后再次确认宿主仍持有该线程、状态为空闲且最新回合一致，调用 `turn/start` 并携带 `clientUserMessageId`。收到新回合 ID 才确认送达。断线后不自动重投。独立模式、未加载的线程和 Codex CLI 均只读。[适配器](../server/app/codex_reply.py) · [启动条件](../macos/README.md#codex-桌面版语音回复)

### 4.3 消息去重、回执与重启恢复

- Android 在提交前把 `messageId`、目标引用、当前草稿版本与待核实状态关联，第一次点击后立即锁定发送。Mac 在墨雀自己的 SQLite 数据库中，以设备 ID 和消息 ID 建唯一约束，保存目标、请求摘要、阶段和可核实的回执标识。正文和音频不进投递表。
- 使用同一事务认领请求。相同 ID、相同目标及正文返回已有状态；相同 ID 对应不同内容返回冲突。每个会话最多一个在途请求。插件只领取一次，领取前校验票据是否仍有效，避免旧请求在稍后空闲时悄悄执行。
- 投递阶段为 `accepted → claimed → confirmed`，另有 `rejected` 和 `unknown`。服务收到请求、插件拿到内容、宿主接收消息分别记账。只有最后一步显示「已送达」。宿主没有原样传回消息 ID 时，需用当前实例、提交来源、内容摘要与唯一的新回合事件建立关联；任何歧义都进入待核实。
- 明确拒绝时展示原因并保留草稿。已领取后连接断开、回执丢失或进程崩溃时显示「送达待确认」，只允许查询原请求。补到可靠回执再更新。服务重启后未确认的记录进入核实流程，禁止自动再次调用宿主接口。
- 手机侧在进程内按会话保留草稿。需要跨进程恢复的未确认请求，保存最小元数据与 Keystore 保护的加密草稿，确认成功或用户明确丢弃后清理。凭据撤销或更换 Mac 后隔离旧草稿。

## 5. Android 采音与 Mac 本地识别

**采音。** 仅在前台点麦克风后申请 `RECORD_AUDIO`。使用 `AudioRecord` 采集 16 kHz、单声道、16 位 PCM，由 Kotlin 在内存中封装 WAV。目标格式不可用时尝试设备支持的采样率，统一转换后再上传。建议单段上限 60 秒，原始音频约 1.92 MB。上限只作资源保护，达到上限进入核稿流程。权限拒绝、麦克风占用、来电打断和空录音均提供明确恢复入口。

**转写。** 默认在 Mac 上用 `mlx-audio==0.6.5` 加载 `mlx-community/Qwen3-ASR-1.7B-8bit`，模型常驻单线程执行器。首次安装用 `bash scripts/setup-asr.sh --download`，已有模型可用 `--model 目录`。选择 DeepSeek 后，Mac 在手机端单独同意的前提下，把完整 WAV 作为 multipart 的唯一 `file` 字段发给 `POST https://api.deepseek.com/v1/tools/asr`，从 `text` 读取结果。模型由 Mac 显式选择，本地失败不转云端。[官方接口](https://api-docs.deepseek.com/zh-cn/guides/asr/)

**处理边界。** 接收 16 kHz、单声道 PCM16 WAV，最多 60 秒。识别前检查格式、时长及静音。音频在内存处理。取消后不回填结果；已进入本地推理的任务可能执行至结束。

**草稿保护。** 点击重录后保留旧文字，取消或识别失败时恢复。新结果只在该次录音仍有效且草稿没有被更新时替换。转写为空时不给出可发送的空白回复。任何网络或模型结果都不能触发自动发送。默认在 Mac 识别，使用 DeepSeek 云端转写需要手机另行同意。

## 6. 设备接口

设备通过 `POST /v1/pair` 登记公钥，用 `POST /v1/challenge` 和 `POST /v1/auth` 完成签名认证。以下接口使用同一设备会话。

| 接口 | 输入 | 结果 |
| --- | --- | --- |
| `GET /v1/board` | 已授权设备，可带上次快照版本 | 初始快照或增量。每行可含结果状态、可见阶段、真实会话引用、回合版本及可回复能力 |
| `POST /v1/transcriptions` | `audio/wav` 请求体，随机 `captureId` 放请求头 | 只返回该录音 ID 和草稿文本，或可恢复的错误码 |
| `DELETE /v1/transcriptions/{captureId}` | 当前设备创建的录音 ID | 取消处理并清理临时数据，重复取消安全 |
| `POST /v1/replies` | `messageId`、`conversationKey`、`replyRef`、`turnRevision`、`text` | 已确认、处理中、明确拒绝或待核实，附同一消息 ID |
| `GET /v1/replies/{messageId}` | 当前设备自己的请求 ID | 返回原请求的最新状态；查询没有再次发送的副作用 |

新快照示意。示例标识均为虚构值。

```json
{
  "epoch": "service-example",
  "revision": 42,
  "rows": [{
    "id": "row-example",
    "kind": "CC",
    "title": "InkFinch",
    "state": "idle",
    "err": "",
    "outcome": "completed",
    "conversationKey": "conversation-example",
    "turnRevision": "turn-example",
    "reply": {
      "canRecord": true,
      "canSend": true,
      "replyRef": "binding-example"
    }
  }]
}
```

- `state` 继续表达运行、等待、空闲；`outcome` 补充完成、失败、中断或未知。先核对同一回合，再确定错误提示。采集到的明确 `err` 可映射为「错误」。采集异常独立报告，避免误判任务失败。
- `replyRef` 负责定位，服务端仍要验证设备与当前会话。拒绝码至少覆盖无授权、目标失效、会话忙、等待输入、本地已有草稿、回合变化和重复 ID 冲突。错误码由客户端映射为简短中文，禁止把原始堆栈或终端输出放到状态栏。
- 兼容旧手机时，时间戳保留在协议内。已安装服务通过安装脚本复制源码运行，Mac App 也打包自己的服务文件。验收需分别核对后台、菜单栏、插件和 APK 的实际版本。

## 7. 可复用的上游代码

| 来源 | 具体借鉴点 | 墨雀的落点 |
| --- | --- | --- |
| Collie，MIT | [草稿分键与空草稿保护](https://github.com/AltanS/collie/blob/main/web/src/lib/drafts.ts#L109)、[发送条件](https://github.com/AltanS/collie/blob/main/web/src/lib/send-slot.ts#L65)、[本地转写清理](https://github.com/AltanS/collie/blob/main/bridge/stt/local-cli.ts#L222) | 将窗格键换成 Mac 和真实会话身份；对未知输入状态关闭发送 |
| Speech Studio Voice，MIT | [Claude Mod 在当前会话提交文字](https://github.com/timoncool/speech-studio-voice/blob/main/hooks/register.tsx#L105-L121) | 复用宿主内投递方式，增加按目标领取、手动确认和回执 |
| Agent Mobile Control，MIT | [消息 ID 去重](https://github.com/Coolkidlab-Yin/agent-mobile-control/blob/main/claude_chat/api.py#L1189-L1220)、[重复请求测试](https://github.com/Coolkidlab-Yin/agent-mobile-control/blob/main/tests/test_pending.py#L87) | FastAPI 的请求认领和冲突处理，增加设备隔离与重启恢复 |
| OpenWhispr，Apache-2.0 | [Android 采音](https://github.com/lishine/OpenWhispr/blob/codex/cohere-mac/app/src/main/kotlin/com/edib/openwhispr/WhisperAccessibilityService.kt#L527)、[WAV 封装](https://github.com/lishine/OpenWhispr/blob/codex/cohere-mac/app/src/main/kotlin/com/edib/openwhispr/WavWriter.kt) | 提取音频处理思路，用墨雀自己的前台权限与编辑区 |
| DSH Mobile，MIT | [上行确认与断线恢复](https://github.com/jayantTang/DSH_Mobile/blob/main/ios/DSHMobile/DSHKit/Sources/DSHKit/MessagePipeline%2BSend.swift#L66) | 查询宿主记录、保守处理未知结果 |
| Remodex，Apache-2.0 | [桌面会话写入方判定](https://github.com/Emanuele-web04/remodex/blob/main/phodex-bridge/src/desktop-ipc-action-follower.js#L1405) | 参考写入方校验思路。当前实现使用共享 App Server 的 v2 接口 |

取用上游源码时记录具体提交、原文件、版权和许可，保留适用声明并标注改动。上游的远程中继、通用终端控制、唤醒词和自动发送都超出本次范围。

## 8. 开发顺序与验收门槛

| 阶段 | 开发内容 | 通过条件 |
| --- | --- | --- |
| A · 低刷新看板 | 状态移至右上角，统一「错误」，拆开列表、状态、正文，移除计时重绘 | 同一快照反复输入无可见 DOM 写入。长文中途能看到错误，处理后撤下，阅读位置保留 |
| B · 原会话文字验证 | Claude Mod、pi 扩展、本地投递接口、单实例认领与事件回执 | 两个同名测试会话交叉发消息，宿主记录能确认各自只收到一次。每个适配器单独决定能否开放 |
| C · 加密连接与投递记录 | 安全配对、设备撤销、权限分离、HTTPS、消息记录与结果查询 | 旧凭据写入被拒绝。并发、超时、重启和回执丢失均可核实，未知结果无自动重投 |
| D · 本地识别 | Android 录音、WAV、Mac 多语言模型、取消与清理 | 非敏感中文和中英混合样本能生成可编辑草稿；记录模型、冷启动与热启动耗时、术语错误和清理结果 |
| E · 接入已确认界面 | 浮动按钮、静态录音条、拖动核稿、键盘、通知跳转与旋钮 | 实机完整走通「读回复 → 说话 → 核稿 → 发送 → 原会话收到 → 看到新进度」 |
| F · 升级回归 | 安装包、插件缺失、后台重启、设备撤销与证书变化 | 保留有效的 HTTPS 配对，拒绝已撤销设备和变更证书。插件缺失时仍能阅读会话 |

### 8.1 必测场景

| 场景 | 操作和判定 |
| --- | --- |
| 同名与复用 | 同一目录开两条 Claude 会话，另开 pi；分别测试普通 VS Code 终端、tmux、有无插件。录音后执行清空、恢复、重启、复用窗格，旧草稿绝不能进入新会话 |
| 竞争与拒绝 | 在点击发送前后分别触发 Mac 本地输入、工具开始、确认弹窗及主动中断。确保既有输入完整、没有普通文本误作批准、没有延迟误投 |
| 内容完整性 | 中文、英文标识符、引号、多行、斜杠开头和代码片段作为普通文本测试。核对宿主记录为同一条用户消息 |
| 丢包与崩溃 | 模拟双击、相同 ID 并发、请求到达后断网、插件领取后退出、宿主收到后回执丢失。比较手机状态、投递表和真实宿主消息数 |
| UI 与生命周期 | 拒绝权限、空录音、来电、切后台、锁屏、重录取消、转写迟到、通知切换、键盘展开。检查草稿、焦点、收件人和选择范围 |
| 墨水屏 | 从分隔线左侧、中间、右侧各拖一次；实测 2、4、8 行与单击恢复。检查按钮遮挡、笔画清晰度、残影、连续翻页、反向旋钮和错误置顶 |
| 隐私与权限 | 旧看板链接、其他设备的消息 ID、已撤销设备和变更证书不能读取或提交内容。核对正常、失败、取消后的临时目录与日志均无录音、正文和密钥 |

### 8.2 响应与刷新怎么测

以下为首轮工程目标，实测值在联调时记录。

- 固定数据观察 60 秒。看板业务区域由计时或重复快照引起的 DOM 写入目标为 0。录音期间静态保持，系统状态栏由 Android 管理。
- 触控到本地状态提交的 P95 目标在 100 ms 内。记录 UI 线程更新与面板实际可见两个时间点，后者需实机目视或外部拍摄。
- 插件上报错误到前台状态提交，在稳定局域网中先以 P95 1 秒内为目标。采集型来源单独统计检测延迟，禁止用模拟点击耗时代替端到端结果。
- 选用 5、15、30 秒的中文与混合指令，覆盖 FastAPI、pytest、Codex、tmux、会话 ID 等术语。分别记录停录到草稿可编辑的中位数和 P95，以及数字、否定词、文件名和技术词的识别错误。由这些结果决定默认模型和是否常驻。

### 8.3 复用现有验证入口

在仓库根目录按改动范围运行。新增测试优先覆盖旧测试缺少的身份变化、重复发送、时间字段单独变化、触摸取消、静态录音和迟到回执。

```bash
# 复用已安装后台的 Python 环境，测试导入当前仓库的源码。
# 也可把解释器换为安装了 server/requirements.txt 的 Python 3.12。
PYTHONPATH="$PWD/server" "$HOME/.local/share/inkfinch/venv/bin/python" -B -m unittest discover -s server/tests
node --test server/tests/board.test.js android/app/src/test/js/*.test.js
node --test tools/pi/inkfinch.test.mjs tools/vscode/test/*.test.js tools/dsh/test/*.test.js

# Android 使用项目构建脚本指定的 JDK 21、Gradle 8.9 和 SDK 34
JAVA_HOME="$HOME/.local/jdk/jdk-21.0.13.1+2/Contents/Home" "$HOME/.local/gradle-8.9/bin/gradle" -p android :app:testDebugUnitTest
bash scripts/build-apk.sh
swift run --package-path macos CheckRoutes
bash scripts/build-mac-app.sh
```

真机验收使用 HNR667N 的 USB ADB 序列号。每一条设备命令都带 `-s`。先核对型号与 SDK，再进行已授权的安装、操作与截图。截图适合核对布局，物理刷屏、残影和响应必须在面板上另验。

```bash
# INKFINCH_USB_SERIAL 取自 adb devices -l 中指定的 USB 设备
adb -s "${INKFINCH_USB_SERIAL:?请先指定 USB 设备}" get-state
adb -s "$INKFINCH_USB_SERIAL" shell getprop ro.product.model
adb -s "$INKFINCH_USB_SERIAL" shell getprop ro.build.version.sdk
```

## 9. 当前证据与下一步

已核对 HNR667N 上原版看板的无线 ADB 截图、现有仓库代码、Claude Code 2.1.346 和 pi 1.5.0 的接口资料、本机 whisper.cpp 工具以及 Android 构建工具路径。交互样稿已做浏览器模拟触摸、同名会话切换、草稿保留、录音静态显示、错误置顶及窄屏布局检查。

本轮验收覆盖了 Android 16 模拟器、合成中文语音、真实 Qwen3-ASR 推理，以及连接本地模拟模型的 Claude Code 和 pi 交互进程。DeepSeek 使用本机替身核对请求与响应。

HNR667N（Android 16，SDK 36）已通过 USB 覆盖安装 0.7.0 并完成局域网配对。连接中替换测试证书时，APK 在握手阶段阻止传输，测试端收到 0 字节应用数据。用同一证书切换测试地址再回到局域网，设备 ID 保持一致，未开启新的配对窗口。Mac 服务重启后，手机在原授权下恢复连接。此前已用真机实测录音、取消、转写、草稿调节和键盘编辑，两次发送分别命中 DSH 和 Codex 隔离测试会话，服务账本均为 `confirmed`。

DSH 0.3.0-rc.2 使用桌面包随附的会话控制器、命令处理器和收件队列，在隔离宿主中核对了目标选择和确认事件。Codex CLI 0.174.0-alpha.17 使用独立 App Server、临时索引和本机模拟模型，核对了原线程新增一轮、正文与编辑后相符、重复提交只写入一次。真机测试中，合成语音的「墨雀」被识别为「墨趣」，另一段拾音混入了环境声。前者在核稿时删去了误识别的开头，后者替换为测试数字再发送。使用本地热词后，单独输入的测试音频能将 DSH 识别为连续的三个字母。

ChatGPT.app 26.1212.21740 与内置 Codex 0.178.0-alpha.5 的隔离验证：仅设置 `CODEX_APP_SERVER_USE_LOCAL_DAEMON=1` 时，桌面端本地连接仍走 `stdio`；通过 `CODEX_APP_SERVER_WS_URL` 指定 Unix 套接字后，真实桌面进程完成 WebSocket 初始化，墨雀识别到该次连接。另用协议客户端模拟桌面创建两条测试线程，真实 App Server 配本机模拟模型，验证桌面端先初始化、两条线程均保留 `Codex Desktop` 来源、重复提交只在目标线程新增一轮。未在用户会话中试发。

剩余实测项包括实体面板的刷新与残影、日常登录环境中从启动脚本到手机回复 Codex 的完整流程，以及使用自有密钥的 DeepSeek 实际转写。
