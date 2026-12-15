import Foundation
import NotificationCore

/// 配对码只显示在发起操作的主窗口中。窗口关闭时结束该窗口打开的配对，
/// 不把只读状态中看到的、其他入口发起的配对当成自己的，也不保存配对码。
@MainActor
final class VoiceSettings {
    private var expires: TimeInterval?
    private var generation = 0

    func perform(_ command: ConsoleCommand) async throws -> [String: Any] {
        let openedIn = generation
        let result = try await Worker.console(command.action.rawValue, value: command.value)
        switch command.action {
        case .pair:
            expires = result["expires"] as? TimeInterval
            if openedIn != generation { close() }
        case .cancelPair:
            expires = nil
        case .snapshot:
            if let voice = result["voice"] as? [String: Any], voice["pairing"] as? Bool == false {
                expires = nil
            }
        default:
            break
        }
        return result
    }

    func close() {
        generation += 1
        guard let expires, expires > Date().timeIntervalSince1970 else { return }
        self.expires = nil
        Task { try? await Worker.run(["--console", "cancelPair"]) { _ in } }
    }
}
