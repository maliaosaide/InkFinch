// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "InkFinch",
    platforms: [.macOS(.v13)],
    targets: [
        .target(name: "NotificationCore"),
        .executableTarget(name: "InkFinch", dependencies: ["NotificationCore"]),
        .executableTarget(name: "CheckRoutes", dependencies: ["NotificationCore"], path: "Tests"),
    ]
)
