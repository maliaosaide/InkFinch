# DeepSeek Harness 桌面版 · dsh-inkfinch

点击墨雀发出的 Mac 通知，DSH 打开产生该通知的会话。即使两个会话同名或在同一项目里，也按会话 ID 区分。目标是**原会话**，不是滚动到历史中的某条消息。手机通知和看板继续走原有采集逻辑，不依赖此插件。

## 安装或更新

1. 在 Mac 上至少启动一次 DeepSeek Harness，让它创建 `desktop` 配置，然后用 `⌘Q` 完全退出。已在 DSH 桌面版 `0.2.3-alpha.2` 实测：点击系统横幅能从未启动状态打开目标会话，也能在已打开的窗口里切换到另一会话。
2. [构建并安装本版墨雀](../../macos/README.md#构建与安装)到 `~/Applications/InkFinch.app`，打开并允许 macOS 通知。
3. 下载 [DSH 插件压缩包](https://github.com/maliaosaide/InkFinch/releases/download/v0.5.0/dsh-inkfinch-0.1.0.zip)，解压后进入 `dsh-inkfinch/` 运行 `node install.mjs`。如果使用源码，在仓库根目录运行 `node tools/dsh/install.mjs` 即可。安装完成后启动 DSH。更新插件时重新执行第 1、3 步。CLI 不管理 `desktop` 配置，不要把插件装到 `web` 或其他配置里。

安装脚本只复制 `package.json` 和清单声明的运行文件到 `~/.local/share/inkfinch/plugins/dsh-inkfinch/`，在 `~/.dsh/profiles/desktop/` 的 `node_modules` 下建立本地链接，并在该配置的 `package.json` 注册依赖和组合包。若使用 `DSH_HOME`，请确保命令行与桌面版指向同一目录。安装前的清单和旧版插件备份在脚本打印的 `~/.local/share/inkfinch/backups/dsh-…/`。安装过程不联网，不改写用户的 `cordis.patch.yml` 或 DSH 应用包。

## 验证与排查

让两个会话分别结束一轮任务，切到别处，再逆序点击两条**墨雀**通知。核对 DSH 左栏实际选中的对话；点菜单栏小鸟可以查看定位结果。完成、出错和达到输出上限会提醒；子代理、主动取消和中断不提醒。墨雀未运行时不补发。DSH 自带的通知或其他插件发出的通知不会被墨雀接管。

- **只有窗口被唤起**：检查墨雀是否为本版、DSH 是否完全重启并启用 `dsh-inkfinch`。桌面端启动较慢时，等列表加载完再试。应用被唤起不等于会话切换成功。
- **找不到会话或已归档**：不打开同名会话，也不自动恢复归档。多个已加载该插件的宿主同时在线时，墨雀不会猜测要控制哪一个。
- **停用或卸载**：在 DSH 的插件管理中停用或卸载 `dsh-inkfinch`，按提示重启。手动回退时先退出 DSH，仅移除 `desktop/package.json` 的对应依赖、`dsh.profile.bundles` 中的对应条目和 `desktop/node_modules/dsh-inkfinch` 链接。若安装后还改过其他插件，不要直接用备份覆盖整个配置。

## 本机协议与测试

宿主监听实时 `session/event`，只将会话 ID、回合号、结束原因和项目目录名交给墨雀的 `--dsh-hook`，不传聊天内容。点击时墨雀用 `dsh://open` 唤起桌面版，由 `--focus-dsh` 向当前用户私有目录 `~/.agentdesk/dsh/` 内唯一在线的 Unix 套接字提交会话 ID。插件复用 DSH 的 owner 路由，不新增网络监听端口。前台工作区就绪后领取仍有效的请求，调用 `openSession`，以该 ID 的 `retainedBy.mainView` 确认结果。不模拟键盘、不发送消息，也不改写会话文件。

```bash
node --test tools/dsh/test/*.test.js
```

测试使用临时目录和本地套接字，不触发系统横幅。涉及 DSH 宿主或客户端升级时，还应在目标版本复测回合事件、冷启动、同名会话和连续点击。
