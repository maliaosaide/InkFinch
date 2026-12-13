# InkFinch Terminal Focus（VS Code 扩展）

点击墨雀的 Mac 通知，按进程号定位并显示本地 VS Code 窗口里的 Claude Code、pi 或 AGY 集成终端。扩展不读取终端标题或内容，不向终端输入文字。

## 安装

在 VS Code 的扩展面板选择「从 VSIX 安装」，打开 [inkfinch.terminal-focus-0.0.1.vsix](https://github.com/maliaosaide/InkFinch/releases/download/v0.5.1/inkfinch.terminal-focus-0.0.1.vsix)。当前清单要求 VS Code `^1.150.0`。还需要运行[墨雀 Mac App](../../macos/README.md#通知定位)，并按工具类型配置 Claude Hook 或 pi 扩展。AGY 无需安装自己的插件。

## 协议

每个非远程窗口在 `~/.agentdesk/vscode/`（0700）下监听一个 Unix 套接字 `<扩展宿主 PID>-<16 位十六进制>.sock`，消费方是 `server/app/terminal_focus.py`。

- 请求：一条连接只发一行，UTF-8 JSON `{"pids":[正整数,...]}`，不超过 4096 字节，800 毫秒内回答。
- 应答：一行 JSON，随后关闭连接。
  - 没有匹配或匹配不唯一：`{}`
  - 恰好一个终端的 `processId` 在列表里：`{"pid":100,"uri":"vscode://inkfinch.terminal-focus/focus/<32 位 nonce>?windowId=<窗口号>"}`

`uri` 来自 `vscode.env.asExternalUri`，其中 `windowId` 由 VS Code 1.150 写入，用来把回调交回签发的窗口。nonce 每次请求单独生成，只能用一次，60 秒过期。回调到达时终端必须仍然存在且进程号不变，才会 `terminal.show(false)`。

## 测试

    npm test

即 `node --test test/*.test.js`，只需要 Node，不依赖 VS Code。

## 限制

- 远程窗口（SSH、WSL、容器）不监听套接字：本地扩展宿主拿到的终端列表混有远程终端，公开 API 分不出哪一个。
- 扩展宿主被强杀时套接字文件会留下，消费方按连接被拒跳过。
