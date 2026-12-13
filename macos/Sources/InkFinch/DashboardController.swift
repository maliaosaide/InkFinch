import AppKit
import ServiceManagement
import UserNotifications

@MainActor
final class DashboardController {
    private struct Snapshot: Decodable {
        let service: ServiceState
        let counts: [String: Int]?
        let phoneAge: Int?
        let port: Int?
        let note: String?
    }

    private var model = MenuModel()
    private let window = ServerWindow()
    private var refreshing = false
    private var revision = 0
    private lazy var menu = DashboardMenu(refresh: { [weak self] in self?.refresh() },
                                          perform: { [weak self] in self?.perform($0) })

    func reopen() {
        menu.show()
    }

    func showNote(_ note: String?) {
        model.note = note
        menu.update(model)
    }

    func refresh() {
        let login = SMAppService.mainApp.status
        model.login = login == .enabled
        model.approvalRequired = login == .requiresApproval
        menu.update(model)
        guard !model.busy, !refreshing else { return }
        refreshing = true
        let request = revision
        Task {
            defer { refreshing = false }
            let permissions = await UNUserNotificationCenter.current().notificationSettings()
            model.notifications = permissions.authorizationStatus == .authorized
            let result = await service("status")
            if request == revision { apply(result) }
        }
    }

    private func service(_ action: String) async -> Snapshot? {
        var snapshot: Snapshot?
        do {
            try await Worker.run(["--service", action]) { line in
                snapshot = try? JSONDecoder().decode(Snapshot.self, from: line)
            }
        } catch { return nil }
        return snapshot
    }

    private func apply(_ result: Snapshot?) {
        model.service = result?.service ?? .unavailable
        model.counts = result?.counts
        model.phoneAge = result?.phoneAge
        if result == nil { model.note = "无法获取服务状态，请检查 Python 3" }
        else if let note = result?.note { model.note = note }
        menu.update(model)
    }

    private func perform(_ action: MenuAction) {
        switch action {
        case .notificationSettings:
            if let url = URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension?id=com.agentdesk.notify") {
                NSWorkspace.shared.open(url)
            }
        case .quit: NSApp.terminate(nil)
        case .toggleLogin:
            if model.approvalRequired { SMAppService.openSystemSettingsLoginItems(); return }
            do {
                if SMAppService.mainApp.status == .enabled { try SMAppService.mainApp.unregister() }
                else { try SMAppService.mainApp.register() }
                refresh()
                if model.approvalRequired { SMAppService.openSystemSettingsLoginItems() }
            } catch { showNote("登录项未更改，请检查系统设置") }
        case .board, .console, .pair:
            Task {
                guard let result = await service("probe"), result.service == .online, let port = result.port else {
                    showNote("服务不可用，请检查服务状态")
                    refresh()
                    return
                }
                do { try window.show(action, port: port) }
                catch { showNote("无法读取本机连接配置") }
            }
        case .install: control("install", prompt: "安装并启动墨雀服务？", detail: "复用随包安装脚本，创建独立 Python 环境，按需联网安装依赖，并注册当前用户的后台服务。")
        case .start: control("start")
        case .restart: control("restart", prompt: "重启墨雀服务？", detail: "手机看板会短暂断开，配对保持不变。")
        case .stop: control("stop", prompt: "停止墨雀服务？", detail: "看板和手机提醒将离线，Mac 通知继续工作。可从菜单重新启动服务。")
        }
    }

    private func control(_ action: String, prompt: String? = nil, detail: String = "") {
        guard !model.busy else { return }
        if let prompt {
            let alert = NSAlert()
            alert.messageText = prompt
            alert.informativeText = detail
            alert.addButton(withTitle: "取消")
            alert.addButton(withTitle: "确认")
            NSApp.activate(ignoringOtherApps: true)
            guard alert.runModal() == .alertSecondButtonReturn else { return }
        }
        revision += 1
        model.busy = true
        showNote("正在处理服务请求…")
        Task {
            let result = await service(action)
            model.busy = false
            model.note = nil
            if result?.service == .stopped { window.close() }
            apply(result)
        }
    }
}
