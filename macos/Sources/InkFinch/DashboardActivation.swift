import AppKit

/// 通知响应与系统重开事件没有固定顺序。只有明确的手动打开请求可以创建或置顶管理窗口。
@MainActor
final class DashboardActivation {
    private let show: () -> Void
    private var receivedResponse = false
    private var waitingForActivation: [Task<Void, Never>] = []

    init(show: @escaping () -> Void) {
        self.show = show
    }

    func launch(_ notification: Notification, login: Bool, testing: Bool) {
        let info = notification.userInfo
        guard !login, !testing, !receivedResponse,
              info?[NSApplication.launchUserNotificationUserInfoKey] == nil,
              info?[NSApplication.launchIsDefaultUserInfoKey] as? Bool == true else { return }
        show()
    }

    func reopen(from event: NSAppleEventDescriptor?) {
        guard let event, event.eventClass == kCoreEventClass, event.eventID == kAEReopenApplication else { return }
        // Launch Services 可能代转事件。spid 是原始发起者，不能把代转进程当成用户操作。
        reopen(senderPID: event.attributeDescriptor(forKeyword: AEKeyword(keySenderPIDAttr))?.int32Value)
    }

    func reopen(senderPID: pid_t?) {
        guard let senderPID, senderPID > 0 else { return }
        if let app = NSRunningApplication(processIdentifier: senderPID) {
            switch app.bundleIdentifier {
            case "com.apple.finder", "com.apple.dock", "com.apple.Spotlight":
                show()
            default:
                // 通知中心和其他后台代理的唤醒不代表用户要求查看管理窗口。
                break
            }
            return
        }
        // 命令行 open 和系统通知服务 usernoted 都没有 NSRunningApplication。
        var path = [CChar](repeating: 0, count: Int(MAXPATHLEN))
        guard proc_pidpath(senderPID, &path, UInt32(path.count)) > 0,
              String(cString: path) == "/usr/bin/open" else { return }
        show()
    }

    func didBecomeActive() {
        for wait in waitingForActivation { wait.cancel() }
        waitingForActivation.removeAll()
    }

    func notificationClicked() async {
        receivedResponse = true
        // 先让系统完成激活，再把焦点交给目标应用。无激活事件时也要继续跳转。
        // 此处的等待只影响跳转时机，绝不触发窗口。
        guard !NSApp.isActive else { return }
        let wait = Task<Void, Never> { try? await Task.sleep(for: .milliseconds(300)) }
        waitingForActivation.append(wait)
        await wait.value
        waitingForActivation.removeAll { $0 == wait }
    }
}
