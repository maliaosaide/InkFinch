"""常驻事件管道安静时，菜单短请求仍必须立即返回。"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('swiftc'), '需要 Mac 的 Swift 工具链')
class WorkerTests(unittest.TestCase):
    def test_probe_finishes_before_idle_listener_exits(self):
        source = Path(__file__).resolve().parents[2] / 'macos/Sources/InkFinch/Worker.swift'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'server').mkdir()
            (root / 'server/__main__.py').write_text('''
import sys, time
if len(sys.argv) == 1:
    print('ready', flush=True)
    time.sleep(4)
else:
    print('online')
''')
            (root / 'main.swift').write_text('''
import Foundation
_ = Task { @MainActor in
    var listener: Process?
    try await Worker.run([], started: { listener = $0 }) { _ in
        _ = Task { @MainActor in
            try await Task.sleep(nanoseconds: 100_000_000)
            var online = false
            try await Worker.run(["--service", "probe"]) { line in
                online = String(decoding: line, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines) == "online"
            }
            guard online, let listener, listener.isRunning else { exit(2) }
            listener.terminate()
            exit(0)
        }
    }
    exit(1)
}
dispatchMain()
''')
            binary = root / 'check'
            subprocess.run(['swiftc', str(source), str(root / 'main.swift'), '-o', str(binary)],
                           timeout=45, check=True)
            subprocess.run([str(binary)], timeout=10, check=True)
