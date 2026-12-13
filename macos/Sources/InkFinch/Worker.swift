import Foundation

// 常驻通知监听和单次服务控制共用同一个随包 Python 入口和 JSON 行协议。
@MainActor
enum Worker {
    static func run(_ arguments: [String], started: (Process) -> Void = { _ in },
                    receive: (Data) async -> Void) async throws {
        guard let source = Bundle.main.url(forResource: "server", withExtension: nil) else {
            throw CocoaError(.fileNoSuchFile)
        }
        let process = Process()
        let pipe = Pipe()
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
                DispatchQueue.global(qos: .userInitiated).async {
                    continuation.resume(with: Result { try reader.readToEnd() ?? Data() })
                }
            }
            guard !data.isEmpty else { throw CocoaError(.fileReadCorruptFile) }
            await receive(data)
        }
    }
}
