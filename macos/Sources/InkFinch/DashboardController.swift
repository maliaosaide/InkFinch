import AppKit
import NotificationCore
import ServiceManagement
import UserNotifications

@MainActor
final class DashboardController {
    private struct Summary: Decodable {
        let service: ServiceState
        let counts: [String: Int]?
        let phoneAge: Int?
        let note: String?
    }

    private var model = MenuModel()
    private let voice = VoiceSettings()
    private var refreshing = false
    private var changing = false
    private lazy var menu = DashboardMenu(refresh: { [weak self] in self?.refresh() },
                                         navigate: { [weak self] in self?.window.show($0) })
    private lazy var window = ServerWindow(handle: { [weak self] command in
        guard let self else { throw ConsoleFailure(message: "窗口已关闭") }
        return try await self.perform(command)
    }, closed: { [weak self] in self?.voice.close() })

    func reopen() {
        window.show()
    }

    func showNote(_ note: String?) {
        model.note = note
        menu.update(model)
    }

    // 只在启动和展开菜单时取轻量摘要，主窗口由自身的快照驱动。
    func refresh() {
        menu.update(model)
        guard !refreshing, !changing else { return }
        refreshing = true
        Task {
            defer { refreshing = false }
            let permissions = await UNUserNotificationCenter.current().notificationSettings()
            model.notifications = permissions.authorizationStatus == .authorized
            do {
                var summary: Summary?
                try await Worker.run(["--service", "status"]) { data in
                    summary = try? JSONDecoder().decode(Summary.self, from: data)
                }
                model.service = summary?.service ?? .unavailable
                model.counts = summary?.counts
                model.phoneAge = summary?.phoneAge
                if let note = summary?.note { model.note = note }
            } catch {
                model.service = .unavailable
                model.note = "无法获取服务状态，请检查 Python 3"
            }
            menu.update(model)
        }
    }

    private func settings() async -> [String: Bool] {
        let login = SMAppService.mainApp.status
        let permission = await UNUserNotificationCenter.current().notificationSettings()
        return ["login": login == .enabled, "approvalRequired": login == .requiresApproval,
                "notifications": permission.authorizationStatus == .authorized]
    }

    private func perform(_ command: ConsoleCommand) async throws -> [String: Any] {
        if command.changesState {
            guard !changing else { throw ConsoleFailure(message: "另一项操作尚未完成") }
            changing = true
        }
        defer {
            if command.changesState {
                changing = false
                refresh()
            }
        }
        switch command.action {
        case .notifications:
            guard let url = URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension?id=com.agentdesk.notify"),
                  NSWorkspace.shared.open(url) else { throw ConsoleFailure(message: "无法打开系统通知设置") }
            return ["ok": true]
        case .login:
            let login = SMAppService.mainApp
            do {
                if command.value == "true" {
                    if login.status != .enabled && login.status != .requiresApproval { try login.register() }
                    if login.status == .requiresApproval { SMAppService.openSystemSettingsLoginItems() }
                } else if login.status == .enabled || login.status == .requiresApproval {
                    try await login.unregister()
                }
            } catch {
                throw ConsoleFailure(message: "登录项未更改，请检查系统设置里的登录项权限。")
            }
            return ["settings": await settings()]
        case .snapshot:
            var snapshot = try await voice.perform(command)
            snapshot["settings"] = await settings()
            return snapshot
        case .pair, .cancelPair, .revoke, .provider, .installModel:
            return try await voice.perform(command)
        default:
            return try await Worker.console(command.action.rawValue, value: command.value)
        }
    }
}
