enum ServiceState: String, Decodable {
    case checking, online, stopped, missing, unavailable
}

/// 状态栏、Dock 重开和「前往」菜单都路由到同一个窗口。
enum ConsolePage: String, CaseIterable {
    case overview, board, integrations, phone, voice, maintenance, settings

    var title: String {
        switch self {
        case .overview: return "服务概览"
        case .board: return "会话看板"
        case .integrations: return "集成"
        case .phone: return "手机与设备"
        case .voice: return "语音识别"
        case .maintenance: return "维护"
        case .settings: return "设置"
        }
    }
}

struct MenuModel {
    var service: ServiceState = .checking
    var phoneAge: Int?
    var counts: [String: Int]?
    var notifications: Bool?
    var note: String?
}
