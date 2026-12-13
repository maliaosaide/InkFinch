import AppKit

/// 原生菜单只负责呈现状态和转发动作。
@MainActor
final class DashboardMenu: NSObject, NSMenuDelegate {
    private let refresh: () -> Void
    private let perform: (MenuAction) -> Void
    private let statusItem: NSStatusItem
    private let menu = NSMenu()

    private let headerItem = NSMenuItem()
    private let headerView = DashboardHeaderView(width: 236)
    private let noteItem = NSMenuItem()
    private let noteView = DashboardNoteView(width: 236)
    private var items: [MenuAction: NSMenuItem] = [:]
    private let serviceSeparator = NSMenuItem.separator()

    init(refresh: @escaping () -> Void, perform: @escaping (MenuAction) -> Void) {
        self.refresh = refresh
        self.perform = perform
        self.statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        super.init()
        configure()
        update(MenuModel())
    }

    func show() {
        statusItem.button?.performClick(nil)
    }

    /// 菜单打开时原地更新，保留原有动作目标。
    func update(_ state: MenuModel) {
        let service = servicePresentation(state.service)
        let phone = phoneSummary(state.phoneAge)
        let notification = notificationSummary(state.notifications)
        let counts = countsSummary(state.counts)

        headerView.update(
            service: state.service,
            label: service.label,
            context: "\(phone) · \(notification)",
            counts: counts
        )
        headerItem.title = "墨雀 InkFinch，\(service.label)，\(phone)，\(notification)，\(counts)"

        if let note = state.note?.trimmingCharacters(in: .whitespacesAndNewlines), !note.isEmpty {
            setNote(note)
        } else if state.busy {
            setNote("正在处理…")
        } else {
            noteItem.isHidden = true
        }

        let busy = state.busy
        let online = state.service == .online
        let loaded = online || state.service == .unavailable
        let missing = state.service == .missing
        let stopped = state.service == .stopped

        for action in [MenuAction.board, .console, .pair] {
            items[action]?.isEnabled = online && !busy
        }
        items[.notificationSettings]?.isEnabled = true
        items[.toggleLogin]?.isEnabled = !busy
        items[.toggleLogin]?.state = state.login ? .on : .off
        items[.toggleLogin]?.title = state.approvalRequired ? "登录时启动（需系统批准）" : "登录时启动"
        items[.toggleLogin]?.toolTip = state.approvalRequired
            ? "在系统设置 › 通用 › 登录项 中允许墨雀。"
            : "登录 Mac 时自动启动墨雀。"
        items[.quit]?.isEnabled = true

        items[.install]?.isHidden = !missing
        items[.start]?.isHidden = !stopped
        items[.stop]?.isHidden = !loaded
        items[.restart]?.isHidden = !loaded
        serviceSeparator.isHidden = !(missing || stopped || loaded)
        for action in [MenuAction.install, .start, .stop, .restart] {
            items[action]?.isEnabled = !busy
        }

        statusItem.button?.toolTip = "墨雀 · \(service.tooltip)"
    }

    func menuWillOpen(_ menu: NSMenu) {
        refresh()
    }

    private func configure() {
        menu.autoenablesItems = false
        menu.delegate = self

        if let button = statusItem.button {
            let image = NSImage(systemSymbolName: "bird.fill", accessibilityDescription: "墨雀")
            image?.isTemplate = true
            button.image = image
            button.imagePosition = .imageOnly
            button.toolTip = "墨雀"
        }

        headerItem.view = headerView
        headerItem.isEnabled = false
        noteItem.view = noteView
        noteItem.isEnabled = false
        noteItem.isHidden = true

        menu.addItem(headerItem)
        menu.addItem(.separator())
        addAction("打开看板", .board, to: menu)
        addAction("打开控制台", .console, to: menu)
        menu.addItem(.separator())
        addAction("配对手机", .pair, to: menu, toolTip: "在手机上输入墨雀显示的六位配对码。")
        addAction("通知设置", .notificationSettings, to: menu)
        addAction("登录时启动", .toggleLogin, to: menu, toolTip: "登录 Mac 时自动启动墨雀。")
        menu.addItem(serviceSeparator)
        addAction("安装后台服务", .install, to: menu)
        addAction("启动服务", .start, to: menu)
        addAction("停止服务", .stop, to: menu)
        addAction("重启服务", .restart, to: menu)
        menu.addItem(noteItem)
        menu.addItem(.separator())
        addAction("退出墨雀", .quit, to: menu, key: "q")

        statusItem.menu = menu
    }

    private func addAction(_ title: String, _ action: MenuAction, to menu: NSMenu, key: String = "", toolTip: String? = nil) {
        let item = NSMenuItem(title: title, action: #selector(activate(_:)), keyEquivalent: key)
        item.target = self
        item.representedObject = action
        item.toolTip = toolTip
        if !key.isEmpty {
            item.keyEquivalentModifierMask = [.command]
        }
        menu.addItem(item)
        items[action] = item
    }

    private func setNote(_ text: String) {
        noteView.update(text)
        noteItem.title = text
        noteItem.isHidden = false
    }

    private func servicePresentation(_ service: ServiceState) -> (label: String, tooltip: String) {
        switch service {
        case .checking:
            return ("正在检查后台服务…", "正在检查后台服务")
        case .online:
            return ("后台服务运行中", "服务运行中")
        case .stopped:
            return ("后台服务已停止", "服务已停止")
        case .missing:
            return ("后台服务未安装", "服务未安装")
        case .unavailable:
            return ("后台服务不可用", "服务不可用")
        }
    }

    private func phoneSummary(_ age: Int?) -> String {
        guard let age = age else { return "手机 暂无访问" }
        let seconds = max(0, age)
        if seconds < 10 { return "手机 刚刚访问" }
        if seconds < 60 { return "手机 最近访问：\(seconds) 秒前" }
        if seconds < 3600 { return "手机 最近访问：\(seconds / 60) 分钟前" }
        if seconds < 86400 { return "手机 最近访问：\(seconds / 3600) 小时前" }
        return "手机 最近访问：\(seconds / 86400) 天前"
    }

    private func notificationSummary(_ allowed: Bool?) -> String {
        guard let allowed = allowed else { return "通知 检查中" }
        return allowed ? "通知 已允许" : "通知 未允许"
    }

    private func countsSummary(_ counts: [String: Int]?) -> String {
        guard let counts = counts else { return "会话 未知" }
        let order = ["CC", "CODEX", "PI", "DSH", "AGY"]
        let positive = counts.filter { $0.value > 0 }
        guard !positive.isEmpty else { return "会话 无活动" }

        var keys = order.filter { positive[$0] != nil }
        keys += positive.keys.filter { !order.contains($0) }.sorted()
        let total = keys.reduce(0) { $0 + (counts[$1] ?? 0) }
        return "会话 \(total) · " + keys.map { "\($0)\(counts[$0] ?? 0)" }.joined(separator: " ")
    }

    @objc private func activate(_ sender: NSMenuItem) {
        guard let action = sender.representedObject as? MenuAction else { return }
        perform(action)
    }
}

/// 让只读状态保留正常文字对比度，不套用禁用项的灰色。
private final class DashboardHeaderView: NSView {
    private let brandLabel = NSTextField(labelWithString: "")
    private let birdView = NSImageView()
    private let serviceDot = NSImageView()
    private let serviceLabel = NSTextField(labelWithString: "")
    private let contextLabel = NSTextField(labelWithString: "")
    private let countsLabel = NSTextField(labelWithString: "")

    init(width: CGFloat) {
        super.init(frame: NSRect(x: 0, y: 0, width: width, height: 96))

        brandLabel.attributedStringValue = brandText()
        brandLabel.lineBreakMode = .byTruncatingTail
        brandLabel.frame = NSRect(x: 34, y: 68, width: 188, height: 18)

        birdView.image = NSImage(systemSymbolName: "bird.fill", accessibilityDescription: nil)
        birdView.contentTintColor = .secondaryLabelColor
        birdView.imageScaling = .scaleProportionallyDown
        birdView.frame = NSRect(x: 14, y: 70, width: 14, height: 14)

        serviceDot.imageScaling = .scaleProportionallyDown
        serviceDot.frame = NSRect(x: 14, y: 49, width: 12, height: 12)

        serviceLabel.font = .systemFont(ofSize: 12, weight: .medium)
        serviceLabel.textColor = .labelColor
        serviceLabel.lineBreakMode = .byTruncatingTail
        serviceLabel.frame = NSRect(x: 32, y: 47, width: 190, height: 17)

        contextLabel.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
        contextLabel.textColor = .secondaryLabelColor
        contextLabel.lineBreakMode = .byTruncatingTail
        contextLabel.frame = NSRect(x: 14, y: 29, width: 208, height: 15)
        contextLabel.toolTip = "手机访问指最近一次通过验证的请求，不代表持续连接。"

        countsLabel.font = .monospacedDigitSystemFont(ofSize: NSFont.smallSystemFontSize, weight: .regular)
        countsLabel.textColor = .secondaryLabelColor
        countsLabel.lineBreakMode = .byTruncatingTail
        countsLabel.frame = NSRect(x: 14, y: 11, width: 208, height: 15)
        countsLabel.toolTip = "会话总数与各来源数量；未知表示服务尚未返回统计。"

        for view in [brandLabel, birdView, serviceDot, serviceLabel, contextLabel, countsLabel] {
            addSubview(view)
        }
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func hitTest(_ point: NSPoint) -> NSView? {
        nil
    }

    func update(service: ServiceState, label: String, context: String, counts: String) {
        serviceLabel.stringValue = label
        contextLabel.stringValue = context
        countsLabel.stringValue = counts

        let symbol: String
        let color: NSColor
        switch service {
        case .checking:
            symbol = "circle"
            color = .secondaryLabelColor
        case .online:
            symbol = "circle.fill"
            color = .systemGreen
        case .stopped, .missing:
            symbol = "circle.fill"
            color = .systemOrange
        case .unavailable:
            symbol = "circle.fill"
            color = .systemRed
        }
        let configuration = NSImage.SymbolConfiguration(pointSize: 9, weight: .semibold)
        serviceDot.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)?
            .withSymbolConfiguration(configuration)
        serviceDot.contentTintColor = color
    }

    private func brandText() -> NSAttributedString {
        let title = NSMutableAttributedString(
            string: "墨雀",
            attributes: [
                .font: NSFont.systemFont(ofSize: 13, weight: .semibold),
                .foregroundColor: NSColor.labelColor
            ]
        )
        title.append(NSAttributedString(
            string: "  InkFinch",
            attributes: [
                .font: NSFont.systemFont(ofSize: NSFont.smallSystemFontSize),
                .foregroundColor: NSColor.secondaryLabelColor
            ]
        ))
        return title
    }
}

private final class DashboardNoteView: NSView {
    private let label = NSTextField(labelWithString: "")

    init(width: CGFloat) {
        super.init(frame: NSRect(x: 0, y: 0, width: width, height: 20))
        label.font = .systemFont(ofSize: NSFont.smallSystemFontSize)
        label.textColor = .secondaryLabelColor
        label.lineBreakMode = .byTruncatingTail
        label.frame = NSRect(x: 14, y: 3, width: width - 28, height: 15)
        addSubview(label)
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func hitTest(_ point: NSPoint) -> NSView? {
        nil
    }

    func update(_ text: String) {
        label.stringValue = text
    }
}
