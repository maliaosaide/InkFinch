# 墨雀的 Claude Code Mod

让墨雀手机看板把语音回复作为一条普通用户消息，投递到发出这条回复的 Claude Code 交互会话，并把回合的开始、等待、结束和结果即时报给 Mac 上的墨雀服务。

适配 Claude Code 2.1.346，只用宿主公开的 Mod 接口，不模拟按键，不读写会话文件，不调用模型。

## 安装

**一次安装，之后照常启动 `claude`。** Claude Code 会自动加载用户目录 `~/.claude/skills/inkfinch/` 下的 Mod，所有项目的交互式终端都生效，包括 VS Code 集成终端。不要再用别名、`--plugin-dir` 或 `CLAUDE_CODE_PLUGIN_DIRS` 重复加载同一个 Mod。Mac 的通知 Hook 不能代替它。

首次从源码安装时，在仓库根目录执行以下命令。目标已存在时先核对来源，更新前备份旧版，不要叠装。

```bash
(
  set -e
  dest="$HOME/.claude/skills/inkfinch"
  mkdir -p "$HOME/.claude/skills"
  mkdir -m 700 "$dest"
  mkdir -m 700 "$dest/.claude-plugin" "$dest/hooks"
  cp tools/claude/.claude-plugin/plugin.json "$dest/.claude-plugin/"
  cp tools/claude/hooks/{hooks.json,register.ts} "$dest/hooks/"
)
claude plugin list --json
```

列表里应只有一个启用的 `inkfinch@skills-dir`，范围为 `user`。服务端需要 0.7.0 或更新版，且 `~/.agentdesk/reply/reply.sock` 正在监听。服务未启动时，Claude Code 照常工作；服务恢复后插件自动重新登记。

```bash
claude plugin validate tools/claude
claude plugin test tools/claude
```

`validate` 会连同 TypeScript 类型一起检查，0 个错误才算通过。`test` 在 Claude Code 自带的测试环境里运行 `tests/register.test.ts`，不需要网络、模型或真实会话。

## 怎样工作

- **登记。** 进入交互式会话后，Mod 每秒读取一次 `$.session.id()`，经 `~/.agentdesk/reply/reply.sock` 向本机服务登记。非交互的 `-p` 和 SDK 会话不登记。
- **状态。** 回合开始、结束、等待用户、输入框变化时立即上报。状态字段每次轮询都带上，所以等待类型和回合结果不会丢。
- **投递。** 服务只在会话空闲、输入框为空、没有待处理弹窗时交出一条消息。Mod 收到后重新读取会话身份、状态和输入框，全部没变才调用 `$.prompt.submit({ text, asUser: true })`。文字按用户的原话提交，不展开 `@文件` 和命令，不排队到正在运行的回合。
- **回执。** 提交返回 `{ text }` 只说明文字进入了会话。只有主会话随后以**完全相同的文字**开始新一轮，才回报 `confirmed`。宿主返回 `{ drop }` 回报 `rejected`。回合由别的输入抢先开始、25 秒内没有新回合、或在途时会话结束，都回报 `unknown`，由手机显示「送达待确认」。任何情况都不会自动重发。

## 身份变化

`/clear`、恢复会话、切换会话都会改变真实会话 ID，并且不再触发 `session.start`。Mod 在每次轮询前重新读取 `$.session.id()`，发现变化就丢弃旧实例，以新身份重新登记并换新的回合标识。旧实例的租约到期前，服务会对同一会话的第二个实例返回 409，Mod 会等一个租约周期（约 32 秒）再登记，不猜测投给谁。

同一个会话 ID 被两个进程使用时（例如用同一个记录启动两个终端），服务同样返回 409，两边都保持只读。

## 隐私

发往本机服务的请求只有会话标识、回合标识、状态和待投递的文字。Mod 自己不写任何文件，不记录日志，不保存消息。投递记录由服务保存在墨雀自己的数据库里，只有标识和摘要。

## 许可

AGPL-3.0-only，与仓库一致。本 Mod 没有复制第三方代码。
