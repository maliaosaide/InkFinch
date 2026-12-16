# OMP 扩展

把 [inkfinch.ts](inkfinch.ts) 装到 OMP 的扩展目录，墨雀就能看到 OMP 交互主会话的真实状态、最终回复和待处理阻塞，并在会话空闲时接收语音回复。适配 **OMP 19.7.0**；OMP 与 pi 同源但扩展事件已经分化，两者使用独立文件，不要互相改名替换。

## 安装

推荐用 Mac 应用「集成」里的 **OMP（Oh My Pi）** 一项安装或修复。也可以从仓库根目录手动把 [扩展文件](inkfinch.ts) 复制为用户级原生扩展：

```bash
mkdir -p ~/.omp/agent/extensions
cp tools/omp/inkfinch.ts ~/.omp/agent/extensions/inkfinch.ts
chmod 600 ~/.omp/agent/extensions/inkfinch.ts
```

重启 `omp` 后自动加载，不需要 `-e`。默认安装只作用于默认 profile；`omp --profile work` 使用独立目录 `~/.omp/profiles/work/agent/extensions/inkfinch.ts`，要用时单独复制。临时试用也可 `omp -e /绝对路径/tools/omp/inkfinch.ts`。安装后首次启动可能需要先完成 OMP 自身的初始化；已配置好的机器可以用 `OMP_SKIP_SETUP=1 omp` 跳过当次向导。扩展不修改 OMP 配置或模型凭据。

## 墨雀里能看见什么

- **回合与工具**：区分运行、等待、空闲和失败；工具调用结束时更新计数与当前工具。后台任务等待、自动重试、上下文压缩续跑仍算同一回合，不会在中间 `agent_end` 误报完成。
- **等待提醒**：工具审批（`approval`）、内置 `ask` 表单（输入）和计划审阅（选择）都会进入等待状态。OMP 的 `ask` 没有独立扩展事件，用该工具调用的开始和结束判断；普通回答末尾的提问是回合结束，不算等待。扩展只观察和登记，绝不替你批准或提交答案。
- **最终回复**：扩展登记中只保存会话、回合、工具名和持久化消息 ID，不保存聊天正文。采集器核对进程启动时间和会话头后，再读取最终助手消息。
- **语音回复**：只有主会话空闲、输入框为空、无排队消息、无阻塞、无运行中的工具或后台任务时才领取。OMP 程序化发送不会触发 `input` 事件；以 `before_agent_start` 和用户消息 `message_end` 两条证据确认送达，拿不齐按待核实处理，绝不重发。领取期间不等待 `sendUserMessage` 的 Promise，它在回合结束后才完成。
- **通知点击**：完成或失败时通过本机通知入口回到原终端，复用墨雀已有的 TTY、tmux 与 VS Code 终端定位。

只对 `ctx.mode === "tui"` 且 `ctx.agent.kind === "main"` 的会话生效。print、JSON、RPC、ACP、子代理和未加载扩展的 `omp` 进程不会出现在看板。默认会话文件位于 `~/.omp/agent/sessions`（命名 profile 在其 agent 目录）；自定义 `--session-dir` 不在回复读取范围内，但状态仍可显示。

## 测试与限制

```bash
node --test tools/omp/inkfinch.test.mjs
```

测试需要直接加载 TypeScript 的 Node.js。它覆盖多阻塞、成功/失败/中止、后台任务暂停与唤醒、登记不含正文、领取条件、送达证据、会话切换、服务缺席和 409 退避。服务端对应的采集、回复和定位回归在 `server/tests/test_omp.py`。真实 OMP 验证针对 19.7.0；升级 OMP 后先重新跑事件回归。

已知范围：其他扩展自己弹的选择框没有统一的公开事件，不纳入等待判断；OMP 的本地 MCP 个别服务器离线只影响该服务器，不阻塞墨雀接入。扩展不执行审批、不修改会话、不删除 OMP 文件；卸载只需删除 `~/.omp/agent/extensions/inkfinch.ts` 并重启 OMP。
