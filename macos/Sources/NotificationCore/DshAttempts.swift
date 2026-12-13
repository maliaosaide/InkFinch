import Foundation

// 连续点击 DSH 通知时只认最后一次：冷启动期间更早的打开不再启动 helper，运行中的旧 helper
// 被终止（套接字随进程关闭，宿主据此取消待办），它的任何结果也不再展示。
@MainActor
public final class DshAttempts {
    private var latest = 0
    private var helper: Process?

    public init() {}

    // 开始一次新的定位并作废之前的尝试，返回本次尝试的编号。
    @discardableResult public func begin() -> Int {
        latest += 1
        stop()
        return latest
    }

    public func isCurrent(_ attempt: Int) -> Bool {
        attempt == latest
    }

    // 只为仍然有效的尝试保留 helper，过期的进程立即结束。
    public func keep(_ process: Process, for attempt: Int) {
        guard isCurrent(attempt) else {
            if process.isRunning { process.terminate() }
            return
        }
        helper = process
    }

    // helper 结束后释放引用；过期的尝试不影响当前 helper。
    public func finish(_ attempt: Int) {
        if isCurrent(attempt) { helper = nil }
    }

    public func stop() {
        if let helper, helper.isRunning { helper.terminate() }
        helper = nil
    }
}
