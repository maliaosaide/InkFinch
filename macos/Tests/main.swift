import Foundation
import NotificationCore

let thread = "0195f0aa-1111-7111-8111-00000000000a"
let key = String(repeating: "a", count: 64)
precondition(Destination("codex:" + thread) == .codex(URL(string: "codex://threads/" + thread)!))
for source in ["claude", "pi", "omp", "agy"] {
    precondition(Destination(source + ":" + key) == .terminal(source: source, key: key))
}
let dsh = "session-" + thread
precondition(Destination("dsh:" + dsh) == .dsh(sessionId: dsh))
precondition(Destination("dsh:" + key) == nil && Destination("claude:" + dsh) == nil && Destination("codex:" + dsh) == nil)
for invalid in ["", "codex:new", "codex:\(thread)?prompt=test", "codex:\(thread)/other",
                "file:///tmp/file", "claude:abc", "claude:\(key)/", "claude:\(key)\n",
                "agy:", "agy:123", "agy:\(key)/extra", "agy:\(key)\n", "agy:\(thread)",
                "dsh:", "dsh:session-", "dsh:\(thread)", "dsh:Session-\(thread)", "dsh:session-\(thread.uppercased())",
                "dsh:session-\(thread.replacingOccurrences(of: "-", with: ""))", "dsh:session-\(thread)/other",
                "dsh:session-\(thread)?prompt=test", "dsh:session-\(thread)\n", "dsh:\(dsh):extra"] {
    precondition(Destination(invalid) == nil)
}
if CommandLine.arguments.contains("--check-input") {
    let event = try JSONDecoder().decode(Notice.self, from: FileHandle.standardInput.readDataToEndOfFile())
    precondition(Destination(event.target) != nil)
}

// 冷启动期间连续点击：新的尝试终止仍在等待的旧 helper，过期尝试留下的进程立即结束，结果一律作废。
@MainActor func checkAttempts() {
    func sleeper() -> Process {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/sleep")
        process.arguments = ["30"]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        do { try process.run() } catch { preconditionFailure("cannot start sleep") }
        return process
    }
    let attempts = DshAttempts()
    let first = attempts.begin()
    let old = sleeper()
    attempts.keep(old, for: first)
    precondition(attempts.isCurrent(first) && old.isRunning)
    let second = attempts.begin()
    precondition(!attempts.isCurrent(first) && attempts.isCurrent(second))
    old.waitUntilExit()
    precondition(old.terminationReason == .uncaughtSignal)
    let stale = sleeper()
    attempts.keep(stale, for: first)
    stale.waitUntilExit()
    precondition(stale.terminationReason == .uncaughtSignal)
    let current = sleeper()
    attempts.keep(current, for: second)
    attempts.finish(first)
    precondition(current.isRunning)
    attempts.stop()
    current.waitUntilExit()
    precondition(current.terminationReason == .uncaughtSignal)
    let third = attempts.begin()
    let done = sleeper()
    attempts.keep(done, for: third)
    attempts.finish(third)
    attempts.stop()
    precondition(done.isRunning)
    done.terminate()
    done.waitUntilExit()
}
MainActor.assumeIsolated { checkAttempts() }
print("DSH attempts passed")
print("Notification routes passed")

// 与 WKWebView 一样走 JSON 布尔值和数字桥接，不能把 1 当作确认。
func command(_ input: String) throws -> ConsoleCommand? {
    ConsoleCommand(try JSONSerialization.jsonObject(with: Data(input.utf8)))
}
for request in [#"{"action":"stop"}"#, #"{"action":"install","confirm":1}"#,
                #"{"action":"installModel","confirm":true,"path":"/tmp"}"#,
                #"{"action":"integration","confirm":true,"value":"--help"}"#,
                #"{"action":"integration","confirm":true,"value":"vscode"}"#,
                #"{"action":"revoke","confirm":true,"value":"dev_abc"}"#,
                #"{"action":"login","confirm":true,"value":1}"#,
                #"{"action":"poll","confirm":true,"value":120.5}"#,
                #"{"action":"poll","confirm":true,"value":4}"#,
                #"{"action":"board","value":"http://localhost"}"#,
                #"{"action":"other"}"#] {
    let result = try command(request)
    precondition(result == nil, "Unexpected console command")
}
for request in [#"{"action":"snapshot"}"#, #"{"action":"pair","confirm":true}"#,
                #"{"action":"login","confirm":true,"value":false}"#,
                #"{"action":"integration","confirm":true,"value":"dsh"}"#,
                #"{"action":"poll","confirm":true,"value":120}"#,
                #"{"action":"provider","confirm":true,"value":"qwen"}"#,
                #"{"action":"revoke","confirm":true,"value":"dev_0123456789abcdef"}"#] {
    let result = try command(request)
    precondition(result != nil, "Expected console command")
}
print("Console command checks passed")
