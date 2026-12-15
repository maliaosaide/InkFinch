import AppKit
import NotificationCore
import WebKit

/// 窗口和看板都从应用包加载。即使后台未安装或已停止，仍能使用恢复入口。
@MainActor
final class ServerWindow: NSObject, NSWindowDelegate, WKNavigationDelegate, WKScriptMessageHandlerWithReply {
    typealias Handler = (ConsoleCommand) async throws -> [String: Any]
    private let handle: Handler
    private let closed: () -> Void
    private let entry = Bundle.main.url(forResource: "index", withExtension: "html", subdirectory: "console")
    private var window: NSWindow?
    private var web: WKWebView?
    private var pending: ConsolePage?
    private var openingDocument = false

    init(handle: @escaping Handler, closed: @escaping () -> Void) {
        self.handle = handle
        self.closed = closed
    }

    func show(_ page: ConsolePage? = nil) {
        guard entry != nil else {
            let alert = NSAlert()
            alert.messageText = "未找到墨雀主窗口资源"
            alert.informativeText = "请重新构建或安装完整的 InkFinch.app。"
            alert.runModal()
            return
        }
        if window == nil {
            let configuration = WKWebViewConfiguration()
            configuration.websiteDataStore = .nonPersistent()
            configuration.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "inkfinch")
            let view = WKWebView(frame: .zero, configuration: configuration)
            view.navigationDelegate = self
            let panel = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1120, height: 740),
                                 styleMask: [.titled, .closable, .miniaturizable, .resizable],
                                 backing: .buffered, defer: false)
            panel.title = "墨雀 · 服务管理"
            panel.contentMinSize = NSSize(width: 760, height: 480)
            panel.contentView = view
            panel.isReleasedWhenClosed = false
            panel.isRestorable = false
            panel.delegate = self
            panel.center()
            panel.setFrameAutosaveName("InkFinchServer")
            web = view
            window = panel
            pending = page
            loadEntry()
        } else if let page {
            pending = page
            if web?.isLoading == false { navigate() }
        }
        if window?.isMiniaturized == true { window?.deminiaturize(nil) }
        NSApp.setActivationPolicy(.regular)
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc private func loadEntry() {
        guard let entry, let web else { return }
        window?.contentView = web
        openingDocument = true
        web.loadFileURL(entry, allowingReadAccessTo: entry.deletingLastPathComponent())
    }

    private func showLoadError(_ view: WKWebView) {
        guard view === web, let window else { return }
        openingDocument = false
        let message = NSTextField(labelWithString: "无法加载墨雀主窗口，请重试或检查应用包是否完整。")
        let retry = NSButton(title: "重新加载", target: self, action: #selector(loadEntry))
        let stack = NSStackView(views: [message, retry])
        stack.orientation = .vertical
        stack.spacing = 14
        stack.translatesAutoresizingMaskIntoConstraints = false
        let container = NSView()
        container.addSubview(stack)
        NSLayoutConstraint.activate([stack.centerXAnchor.constraint(equalTo: container.centerXAnchor),
                                     stack.centerYAnchor.constraint(equalTo: container.centerYAnchor)])
        window.contentView = container
        window.makeFirstResponder(retry)
    }

    private func navigate() {
        guard let page = pending else { return }
        pending = nil
        web?.callAsyncJavaScript("location.hash = route", arguments: ["route": page.rawValue],
                                 in: nil, in: .page, completionHandler: nil)
    }

    private func allowed(_ url: URL?, main: Bool) -> Bool {
        guard let entry, let url, url.isFileURL, url.host?.isEmpty != false, url.query == nil else { return false }
        let expected = main ? entry : entry.deletingLastPathComponent().appendingPathComponent("board/index.html")
        return url.standardizedFileURL.path == expected.standardizedFileURL.path
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard webView === web, let frame = action.targetFrame,
              allowed(action.request.url, main: frame.isMainFrame) else {
            decisionHandler(.cancel)
            if openingDocument && action.targetFrame?.isMainFrame == true { showLoadError(webView) }
            return
        }
        if frame.isMainFrame {
            // 正式包首次 loadFileURL 尚无来源主文档。只给原生主动打开的精确入口一次例外，
            // 后续跳转仍必须来自主框架；子框架的消息权限另行独立校验。
            let initial = openingDocument
            openingDocument = false
            guard (initial && action.navigationType == .other) || action.sourceFrame.isMainFrame else {
                decisionHandler(.cancel)
                if initial { showLoadError(webView) }
                return
            }
        }
        decisionHandler(.allow)
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage,
                               replyHandler: @escaping (Any?, String?) -> Void) {
        // 看板会展示宿主输出，子框架即便构造合法请求也没有管理权限。
        guard let web, message.webView === web, message.frameInfo.isMainFrame,
              allowed(message.frameInfo.request.url, main: true), allowed(web.url, main: true),
              let command = ConsoleCommand(message.body) else {
            replyHandler(nil, "不允许的管理请求")
            return
        }
        Task {
            do {
                let result = try await handle(command)
                guard self.web === web else { replyHandler(nil, "窗口已关闭"); return }
                replyHandler(result, nil)
            } catch {
                replyHandler(nil, (error as? ConsoleFailure)?.message ?? "本机请求未完成，请检查服务和 Python 环境。")
            }
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) { navigate() }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        if (error as? URLError)?.code != .cancelled { showLoadError(webView) }
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        if (error as? URLError)?.code != .cancelled { showLoadError(webView) }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        guard webView === web else { return }
        closed()
        loadEntry()
    }

    func windowWillClose(_ notification: Notification) {
        web?.configuration.userContentController.removeScriptMessageHandler(forName: "inkfinch", contentWorld: .page)
        web?.stopLoading()
        web = nil
        window = nil
        pending = nil
        // 窗口关闭后只保留菜单栏入口；下次从菜单打开窗口时再恢复 Dock 图标。
        NSApp.setActivationPolicy(.accessory)
        closed()
    }
}
