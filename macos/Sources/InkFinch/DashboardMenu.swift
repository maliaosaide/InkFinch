import AppKit

/// 原生菜单只负责呈现状态和转发动作。
@MainActor
final class DashboardMenu: NSObject, NSMenuDelegate {
    private let refresh: () -> Void
    private let navigate: (ConsolePage) -> Void
    private let statusItem: NSStatusItem
    private let menu = NSMenu()

    private let headerItem = NSMenuItem()
    private let headerView = DashboardHeaderView(width: 236)
    private let noteItem = NSMenuItem()
    private let noteView = DashboardNoteView(width: 236)
    init(refresh: @escaping () -> Void, navigate: @escaping (ConsolePage) -> Void) {
        self.refresh = refresh
        self.navigate = navigate
        self.statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        super.init()
        configure()
        configureMainMenu()
        update(MenuModel())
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
        } else {
            noteItem.isHidden = true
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
        addPage(.overview, to: menu, title: "打开墨雀")
        addPage(.board, to: menu, title: "打开看板")
        addPage(.maintenance, to: menu, title: "服务控制台")
        addPage(.settings, to: menu, title: "设置…")
        menu.addItem(noteItem)
        menu.addItem(.separator())
        menu.addItem(withTitle: "退出墨雀", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        statusItem.menu = menu
    }

    private func addPage(_ page: ConsolePage, to menu: NSMenu, title: String? = nil, key: String = "") {
        let item = menu.addItem(withTitle: title ?? page.title, action: #selector(activate(_:)), keyEquivalent: key)
        item.target = self
        item.representedObject = page
    }

    private func configureMainMenu() {
        let bar = NSMenu()
        func submenu(_ title: String) -> NSMenu {
            let group = NSMenu(title: title)
            bar.addItem(withTitle: title, action: nil, keyEquivalent: "").submenu = group
            return group
        }
        let app = submenu("墨雀")
        app.addItem(withTitle: "关于墨雀", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        app.addItem(.separator())
        addPage(.settings, to: app, title: "设置…", key: ",")
        app.addItem(.separator())
        app.addItem(withTitle: "隐藏墨雀", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        app.addItem(withTitle: "退出墨雀", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")

        let edit = submenu("编辑")
        edit.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "Z")
        edit.addItem(.separator())
        edit.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "复制", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        let go = submenu("前往")
        for (i, page) in ConsolePage.allCases.enumerated() where page != .settings {
            addPage(page, to: go, key: String(i + 1))
        }
        let window = submenu("窗口")
        window.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        window.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        window.addItem(withTitle: "缩放", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        NSApp.mainMenu = bar
        NSApp.windowsMenu = window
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
        guard let page = sender.representedObject as? ConsolePage else { return }
        navigate(page)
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
