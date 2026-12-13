import AppKit
import WebKit

// 直接复用已有看板和控制台。使用非持久 WebView，带凭据的 URL 不进入浏览器历史。
@MainActor
final class ServerWindow: NSObject, NSWindowDelegate, WKNavigationDelegate {
    private var window: NSWindow?
    private var web: WKWebView?
    private var port: Int?

    private struct Connection: Decodable {
        let port: Int
        let token: String
    }

    func show(_ action: MenuAction, port: Int) throws {
        let file = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".agentdesk/config.json")
        let config = try JSONDecoder().decode(Connection.self, from: Data(contentsOf: file))
        guard port == config.port, !config.token.isEmpty else { throw URLError(.userAuthenticationRequired) }
        var address = URLComponents()
        address.scheme = "http"
        address.host = "127.0.0.1"
        address.port = port
        address.path = action == .board ? "/" : "/server"
        address.queryItems = [URLQueryItem(name: "token", value: config.token)]
        if action == .pair { address.fragment = "pairing" }
        guard let url = address.url else { throw URLError(.badURL) }

        if window == nil {
            let settings = WKWebViewConfiguration()
            settings.websiteDataStore = .nonPersistent()
            settings.applicationNameForUserAgent = "InkFinchMac"
            let view = WKWebView(frame: .zero, configuration: settings)
            view.navigationDelegate = self
            let panel = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1050, height: 700),
                                 styleMask: [.titled, .closable, .miniaturizable, .resizable],
                                 backing: .buffered, defer: false)
            panel.minSize = NSSize(width: 660, height: 420)
            panel.contentView = view
            panel.isReleasedWhenClosed = false
            panel.delegate = self
            panel.center()
            web = view
            window = panel
        }
        self.port = port
        if action != .board || web?.url != url {
            web?.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData))
        }
        window?.title = action == .board ? "墨雀 · 看板" : "墨雀 · 服务端"
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        let url = navigationAction.request.url
        let local = url?.scheme == "http" && url?.host == "127.0.0.1" && url?.port == port
        decisionHandler(local ? .allow : .cancel)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        window?.title = webView.title ?? "墨雀"
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
                 withError error: Error) {
        guard (error as? URLError)?.code != .cancelled else { return }
        window?.title = "墨雀 · 连接中断，请从菜单栏重新打开"
    }

    func close() { window?.close() }

    func windowWillClose(_ notification: Notification) {
        web?.stopLoading()
        web = nil
        window = nil
    }
}
