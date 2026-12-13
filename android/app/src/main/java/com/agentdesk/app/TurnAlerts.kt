package com.agentdesk.app

internal class TurnAlerts {
    private data class Turn(val id: String, val running: Boolean)
    private val previous = HashMap<String, Turn>()
    private data class State(val running: Boolean, val error: String)
    private val states = HashMap<String, State>()
    private val prompts = mutableSetOf<String>()

    // 问题是仍待处理的请求，不是回合结束。即使首次轮询也提醒，但同一请求只响一次。
    fun observePrompt(id: String): Boolean = prompts.add(id)

    fun resolvedPrompts(active: Set<String>): Set<String> {
        val resolved = prompts - active
        prompts.retainAll(active)
        return resolved
    }

    // 无回合 ID 时按会话判断，一次结束只发一条通知，失败优先。
    fun recordState(sessionId: String, running: Boolean, error: String): Boolean {
        val before = states.put(sessionId, State(running, error))
        return !running && (before?.running == true || (error.isNotEmpty() && before?.error != error))
    }

    fun record(sessionId: String, turnId: String, running: Boolean, finishedAt: Long, lastPoll: Long): Boolean {
        val before = previous.put(sessionId, Turn(turnId, running))
        if (running || finishedAt <= 0 || lastPoll <= 0) return false
        if (before?.id == turnId) return before.running
        // Codex 的完成时间只精确到秒；同秒内的不同回合靠 ID 区分。
        return finishedAt / 1000 >= lastPoll / 1000
    }
}
