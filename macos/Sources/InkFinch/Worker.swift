import Foundation

struct ConsoleFailure: Error {
    let message: String
}

// 超时和正常读完可能同时到达。只把首个结果交回窗口，迟到的结果不能重复结算。
private final class CommandReply: @unchecked Sendable {
    private let lock = NSLock()
    private var continuation: CheckedContinuation<Data, Error>?

    init(_ continuation: CheckedContinuation<Data, Error>) { self.continuation = continuation }

    func finish(_ result: Result<Data, Error>) {
        lock.lock()
        let waiting = continuation
        continuation = nil
        lock.unlock()
        waiting?.resume(with: result)
    }
}

// 常驻通知监听和单次服务控制共用同一个随包 Python 入口和 JSON 行协议。
@MainActor
enum Worker {
    static func console(_ action: String, value: String? = nil) async throws -> [String: Any] {
        var arguments = ["--console", action]
        if let value { arguments.append(value) }
        var response: [String: Any]?
        try await run(arguments) { data in
            response = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        }
        guard let response else { throw CocoaError(.fileReadCorruptFile) }
        if let error = response["error"] as? String { throw ConsoleFailure(message: error) }
        return response
    }

    static func run(_ arguments: [String], started: (Process) -> Void = { _ in },
                    receive: (Data) async -> Void) async throws {
        guard let source = Bundle.main.url(forResource: "server", withExtension: nil) else {
            throw CocoaError(.fileNoSuchFile)
        }
        let process = Process()
        let pipe = Pipe()
        // 仅做本机控制请求和通知转发；设备、配对和模型安装都由运行中的服务处理。
        process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        process.arguments = ["-I", "-B", "-u", source.path] + arguments
        process.standardOutput = pipe
        try process.run()
        started(process)
        let reader = pipe.fileHandleForReading
        if arguments.isEmpty {
            for try await line in reader.bytes.lines { await receive(Data(line.utf8)) }
        } else {
            // FileHandle.bytes 共用串行队列。短命令只返回一份 JSON，不能排在常驻监听后面。
            let data: Data = try await withCheckedThrowingContinuation { continuation in
                let reply = CommandReply(continuation)
                let queue = DispatchQueue.global(qos: .userInitiated)
                let readOnly = ["snapshot", "board", "logs", "status", "probe"].contains(arguments.last ?? "")
                let seconds = arguments.last == "install" ? 900 : (readOnly ? 30 : 90)
                queue.asyncAfter(deadline: .now() + .seconds(seconds)) { [weak reply, weak process] in
                    // 写操作不重放，也不能在升级切换或回滚中途杀掉安装器。
                    guard let reply else { return }
                    reply.finish(.failure(ConsoleFailure(message: "等待后台超时，结果尚未确认。请稍后刷新状态。")))
                    if readOnly, let process, process.isRunning { process.terminate() }
                }
                queue.async {
                    reply.finish(Result {
                        let bytes = try reader.readToEnd() ?? Data()
                        process.waitUntilExit()
                        guard process.terminationStatus == 0 else { throw CocoaError(.executableLoad) }
                        return bytes
                    })
                }
            }
            guard !data.isEmpty else { throw CocoaError(.fileReadCorruptFile) }
            await receive(data)
        }
    }
}
