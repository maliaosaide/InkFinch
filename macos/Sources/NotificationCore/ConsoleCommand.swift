import CoreFoundation
import Foundation

/// 管理窗口只传递固定动作；命令行、文件路径、URL 和访问凭据都不是页面参数。
public struct ConsoleCommand {
    public enum Action: String {
        case snapshot, board, logs, notifications
        case start, stop, restart, install, login, poll
        case integration, pair, cancelPair, revoke, provider, installModel
    }

    public let action: Action
    public let value: String?
    public let changesState: Bool

    public init?(_ body: Any) {
        guard let input = body as? [String: Any], input.keys.allSatisfy({ ["action", "confirm", "value"].contains($0) }),
              let name = input["action"] as? String, let action = Action(rawValue: name) else { return nil }
        self.action = action
        changesState = ![.snapshot, .board, .logs, .notifications].contains(action)
        if changesState {
            guard let confirmed = input["confirm"] as? NSNumber,
                  CFGetTypeID(confirmed) == CFBooleanGetTypeID(), confirmed.boolValue else { return nil }
        }
        switch action {
        case .login:
            guard let enabled = input["value"] as? NSNumber,
                  CFGetTypeID(enabled) == CFBooleanGetTypeID() else { return nil }
            value = enabled.boolValue ? "true" : "false"
        case .poll:
            guard let seconds = input["value"] as? Int, (5...120).contains(seconds) else { return nil }
            value = String(seconds)
        case .integration:
            guard let host = input["value"] as? String, ["claude", "pi", "omp", "dsh", "codex"].contains(host) else { return nil }
            value = host
        case .provider:
            guard let provider = input["value"] as? String, ["qwen", "deepseek"].contains(provider) else { return nil }
            value = provider
        case .revoke:
            guard let id = input["value"] as? String, id.hasPrefix("dev_"), id.utf8.count == 20,
                  id.dropFirst(4).allSatisfy({ $0.isASCII && $0.isHexDigit }) else { return nil }
            value = id
        default:
            guard input["value"] == nil else { return nil }
            value = nil
        }
    }
}
