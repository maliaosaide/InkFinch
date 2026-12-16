import Foundation

public struct Notice: Decodable {
    public let id: String
    public let target: String
    public let title: String
    public let body: String
}

// 只接受已知会话标识。通知里没有可执行命令或任意跳转地址。
public enum Destination: Equatable {
    case codex(URL)
    case terminal(source: String, key: String)
    case dsh(sessionId: String)

    public init?(_ target: String) {
        let parts = target.split(separator: ":", maxSplits: 1, omittingEmptySubsequences: false)
        guard parts.count == 2 else { return nil }
        let id = String(parts[1])
        switch parts[0] {
        case "codex":
            guard let uuid = UUID(uuidString: id), uuid.uuidString.lowercased() == id.lowercased(),
                  let url = URL(string: "codex://threads/\(uuid.uuidString.lowercased())") else { return nil }
            self = .codex(url)
        case "dsh":
            // DSH 没有会话地址，只保存 session-<小写 UUID> 标识，与宿主和 Python 侧的约定一致。
            guard let uuid = UUID(uuidString: String(id.dropFirst(8))),
                  id == "session-" + uuid.uuidString.lowercased() else { return nil }
            self = .dsh(sessionId: id)
        case "claude", "pi", "omp", "agy":
            guard id.utf8.count == 64, id.allSatisfy({ $0.isASCII && $0.isHexDigit }) else { return nil }
            self = .terminal(source: String(parts[0]), key: id)
        default: return nil
        }
    }
}
