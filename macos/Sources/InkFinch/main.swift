import AppKit
import NotificationCore
import OSLog
import UserNotifications

private let log = Logger(subsystem: "com.agentdesk.notify", category: "lifecycle")

private struct Status: Decodable {
    let status: String
}

@MainActor
final class Notifier: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    private let center = UNUserNotificationCenter.current()
    @MainActor private lazy var dashboard = DashboardController()
    private lazy var activation = DashboardActivation { [weak self] in self?.dashboard.reopen() }
    private var worker: Process?
    private var priorPID: pid_t?
    @MainActor private lazy var dshAttempts = DshAttempts()

    func applicationWillFinishLaunching(_ notification: Notification) {
        center.delegate = self
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        dashboard.refresh()
        let login = NSAppleEventManager.shared().currentAppleEvent?
            .paramDescriptor(forKeyword: AEKeyword(keyAEPropData))?.enumCodeValue == keyAELaunchedAsLogInItem
        activation.launch(notification, login: login, testing: CommandLine.arguments.contains("--test-latest"))
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(previousExited(_:)),
            name: NSWorkspace.didTerminateApplicationNotification, object: nil)
        startNotifications()
    }

    @objc private func previousExited(_ notification: Notification) {
        guard let priorPID, let other = notification.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication,
              other.processIdentifier == priorPID else { return }
        startNotifications()
    }

    private func startNotifications() {
        // 由最早的实例监听。只保存进程号，不给短暂的 NSRunningApplication 包装对象挂观察器。
        let exited = priorPID
        priorPID = nil
        if let id = Bundle.main.bundleIdentifier {
            let instances = NSRunningApplication.runningApplications(withBundleIdentifier: id)
                .filter { !$0.isTerminated && $0.processIdentifier != exited }
                .sorted { ($0.launchDate ?? .distantPast, $0.processIdentifier) < ($1.launchDate ?? .distantPast, $1.processIdentifier) }
            if let first = instances.first, first.processIdentifier != ProcessInfo.processInfo.processIdentifier {
                priorPID = first.processIdentifier
                dashboard.showNote("已有墨雀实例负责桌面通知")
                return
            }
        }
        NSWorkspace.shared.notificationCenter.removeObserver(self, name: NSWorkspace.didTerminateApplicationNotification, object: nil)
        Task { @MainActor in
            // 首次横幅可能过期；从系统设置手动打开通知也应生效，无需重启或重复弹请求。
            var permissions = await center.notificationSettings()
            if permissions.authorizationStatus == .notDetermined {
                Task {
                    do { _ = try await center.requestAuthorization(options: [.alert, .sound]) }
                    catch { log.error("Notification authorization request failed") }
                }
            }
            if permissions.authorizationStatus != .authorized {
                log.notice("Waiting for notification permission")
                dashboard.showNote("在系统设置中允许墨雀通知")
            }
            while permissions.authorizationStatus != .authorized {
                try? await Task.sleep(nanoseconds: 5_000_000_000)
                permissions = await center.notificationSettings()
            }
            log.notice("Notification permission granted")
            dashboard.showNote(nil)
            dashboard.refresh()
            if CommandLine.arguments.contains("--test-latest") { await readEvents(["--test-latest"]) }
            await readEvents([])
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        activation.reopen(from: NSAppleEventManager.shared().currentAppleEvent)
        return false
    }

    func applicationDidBecomeActive(_ notification: Notification) {
        activation.didBecomeActive()
    }

    @MainActor private func readEvents(_ arguments: [String], attempt: Int? = nil) async {
        let decoder = JSONDecoder()
        defer { if let attempt { dshAttempts.finish(attempt) } }
        do {
            try await Worker.run(arguments, started: { process in
                if arguments.isEmpty { self.worker = process }
                if let attempt { self.dshAttempts.keep(process, for: attempt) }
            }) { data in
                // 已有更新的 DSH 点击时，旧 helper 的任何结果都不再展示。
                if let attempt, !dshAttempts.isCurrent(attempt) { return }
                if let message = try? decoder.decode(Status.self, from: data) {
                    dashboard.showNote(message.status.isEmpty ? nil : message.status)
                    return
                }
                guard let event = try? decoder.decode(Notice.self, from: data),
                      Destination(event.target) != nil else { return }
                let content = UNMutableNotificationContent()
                content.title = event.title
                content.body = event.body
                content.sound = .default
                content.userInfo = ["target": event.target]
                do {
                    try await center.add(UNNotificationRequest(identifier: event.id, content: content, trigger: nil))
                    if event.id == "codex:test" {
                        log.notice("Test notification accepted by macOS")
                        dashboard.showNote("已提交通知，点击横幅测试跳转")
                    }
                } catch {
                    dashboard.showNote("通知发送失败，请检查系统通知权限")
                }
            }
            if arguments.isEmpty { dashboard.showNote("监听已停止，请重开墨雀") }
        } catch {
            // 被更新的点击终止的 DSH helper 读不到输出，这不算读取故障。
            if let attempt, !dshAttempts.isCurrent(attempt) { return }
            dashboard.showNote("无法读取事件，请检查 Python 3 并重开墨雀")
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        if let worker, worker.isRunning { worker.terminate() }
        dshAttempts.stop()
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        done([.banner, .list, .sound])
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler done: @escaping () -> Void) {
        guard response.actionIdentifier == UNNotificationDefaultActionIdentifier else { done(); return }
        let target = response.notification.request.content.userInfo["target"] as? String
        Task { @MainActor in
            defer { done() }
            await activation.notificationClicked()
            guard let target, let destination = Destination(target) else { return }
            switch destination {
            case .terminal(let source, let key):
                await readEvents(["--focus-terminal", source, key])
            case .codex(let url):
                let workspace = NSWorkspace.shared
                guard let app = workspace.urlForApplication(withBundleIdentifier: "com.openai.codex") else {
                    dashboard.showNote("未找到 Codex 桌面版")
                    return
                }
                do {
                    _ = try await workspace.open([url], withApplicationAt: app, configuration: .init())
                    log.notice("Codex accepted a notification link")
                    dashboard.showNote("已将会话链接交给 Codex")
                } catch {
                    dashboard.showNote("无法打开会话，请检查 Codex 桌面版")
                }
            case .dsh(let sessionId):
                // DSH 只提供激活应用的地址；具体会话由随包 helper 经本机套接字请求，通知里不携带跳转地址。
                // 冷启动较慢，连续点击时只认最后一次，更早的打开与 helper 全部作废。
                let attempt = dshAttempts.begin()
                let workspace = NSWorkspace.shared
                guard let app = workspace.urlForApplication(withBundleIdentifier: "com.deepseek.dsh"),
                      let link = URL(string: "dsh://open") else {
                    dashboard.showNote("未找到 DSH 桌面版")
                    return
                }
                do {
                    _ = try await workspace.open([link], withApplicationAt: app, configuration: .init())
                    guard dshAttempts.isCurrent(attempt) else { return }
                    log.notice("DSH accepted an activation link")
                    await readEvents(["--focus-dsh", sessionId], attempt: attempt)
                } catch {
                    guard dshAttempts.isCurrent(attempt) else { return }
                    dashboard.showNote("无法打开 DSH 桌面版，请检查应用是否可用")
                }
            }
        }
    }
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    // 登录自启或暂时没有窗口时只驻留菜单栏；主窗口显示时再切换为 regular。
    app.setActivationPolicy(.accessory)
    let delegate = Notifier()
    app.delegate = delegate
    withExtendedLifetime(delegate) { app.run() }
}
