"""在真实 WKWebView 校验本地窗口边界，不调用用户服务、通知或安装器。"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('swiftc') and
                     Path('/dev/console').stat().st_uid == os.getuid(), '需要 Mac 图形登录会话和 Swift')
class MacWindowTests(unittest.TestCase):
    def test_only_main_document_can_send_commands_and_reopen_reuses_one_window(self):
        sources = Path(__file__).resolve().parents[2] / 'macos/Sources'
        with tempfile.TemporaryDirectory(prefix='墨雀 窗口 ') as temp:
            root = Path(temp)
            board = root / 'console/board'
            board.mkdir(parents=True)
            (board.parent / 'index.html').write_text('''<!doctype html><script>
const bridge = window.webkit.messageHandlers.inkfinch;
window.events = [];
addEventListener('message', event => events.push(event.data));
bridge.postMessage({action:'snapshot'}).then(data => events.push(data.result));
bridge.postMessage({action:'stop'}).catch(() => events.push('no-confirm'));
</script><iframe sandbox="allow-scripts" src="board/index.html"></iframe>''')
            (board / 'index.html').write_text('''<!doctype html><script>
function blocked(){ parent.postMessage('no-subframe','*'); }
try { window.webkit.messageHandlers.inkfinch.postMessage({action:'stop',confirm:true}).catch(blocked); }
catch (e) { blocked(); }
</script>''')
            (root / 'main.swift').write_text('''import AppKit
import WebKit
import NotificationCore
let app = NSApplication.shared
app.setActivationPolicy(.accessory)
@MainActor func checkWindow() async throws {
    var calls = [String]()
    var closed = 0
    let host = ServerWindow(handle: { command in
        calls.append(command.action.rawValue)
        return ["result": "ok"]
    }, closed: { closed += 1 })
    host.show(.board)
    guard app.activationPolicy() == .regular else { exit(9) }
    guard let win = app.windows.first(where: { $0.contentView is WKWebView }),
          let view = win.contentView as? WKWebView else { exit(1) }
    var events = [String]()
    for _ in 0..<80 {
        try await Task.sleep(nanoseconds: 100_000_000)
        events = try await view.evaluateJavaScript("window.events || []") as? [String] ?? []
        if events.count == 3 && view.url?.fragment == "board" { break }
    }
    guard events.sorted() == ["no-confirm", "no-subframe", "ok"], calls == ["snapshot"] else { exit(2) }
    guard view.url?.fragment == "board" else { exit(3) }
    host.show(.settings)
    guard app.activationPolicy() == .regular else { exit(10) }
    for _ in 0..<30 where view.url?.fragment != "settings" { try await Task.sleep(nanoseconds: 50_000_000) }
    guard view.url?.fragment == "settings", calls == ["snapshot"] else { exit(4) }
    win.performClose(nil)
    guard closed == 1, app.activationPolicy() == .accessory else { exit(5) }
    host.show(.phone)
    guard app.activationPolicy() == .regular else { exit(11) }
    let open = app.windows.filter { $0.isVisible && $0.contentView is WKWebView }
    guard open.count == 1 else { exit(6) }
    open.first?.close()
    exit(closed == 2 ? 0 : 7)
}
Task { @MainActor in
    do { try await checkWindow() }
    catch { print(error); exit(8) }
}
app.run()
''')
            # 跟随正式包的部署目标。在较新的 SDK 默认目标下，WebKit 首次导航的来源帧标志可能不同。
            compiler = ['swiftc', '-O', '-target', f'{os.uname().machine}-apple-macosx13.0']
            subprocess.run([*compiler, '-module-name', 'NotificationCore', '-emit-module', '-emit-module-path',
                            root / 'NotificationCore.swiftmodule', '-emit-library', '-static',
                            sources / 'NotificationCore/ConsoleCommand.swift', '-o', root / 'libNotificationCore.a'],
                           check=True, timeout=45)
            binary = root / 'check'
            subprocess.run([*compiler, '-I', root, '-L', root, '-lNotificationCore',
                            *(sources / 'InkFinch' / f'{file}.swift' for file in ('MenuModel', 'Worker', 'ServerWindow')),
                            root / 'main.swift', '-o', binary], check=True, timeout=60)
            subprocess.run([binary], check=True, timeout=18)
