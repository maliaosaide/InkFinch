enum ServiceState: String, Decodable {
    case checking, online, stopped, missing, unavailable
}

enum MenuAction {
    case board, console, pair, notificationSettings
    case start, restart, stop, install, toggleLogin, quit
}

struct MenuModel {
    var service: ServiceState = .checking
    var phoneAge: Int?
    var counts: [String: Int]?
    var notifications: Bool?
    var login = false
    var approvalRequired = false
    var busy = false
    var note: String?
}
