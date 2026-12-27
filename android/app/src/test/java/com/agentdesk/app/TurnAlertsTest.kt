package com.agentdesk.app

import org.json.JSONObject
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class TurnAlertsTest {
    private val alerts = TurnAlerts()

    private fun finishAt(time: Long, vararg active: String) {
        alerts.finishPoll(active.toSet(), JSONObject().put("serverTime", time))
    }

    @Test fun oneFailurePerRunEvenWhenTheSameErrorRepeats() {
        assertFalse(alerts.recordState("a", true, ""))
        assertTrue(alerts.recordState("a", false, "failed"))
        assertFalse(alerts.recordState("a", false, "failed"))
        assertFalse(alerts.recordState("a", true, "failed"))
        assertTrue(alerts.recordState("a", false, "failed"))
    }

    @Test fun sessionsWithTheSameTitleHaveIndependentTransitions() {
        assertFalse(alerts.recordState("a", true, ""))
        assertFalse(alerts.recordState("b", false, ""))
        assertTrue(alerts.recordState("a", false, ""))
        assertFalse(alerts.recordState("a", false, ""))
    }

    @Test fun activeQuestionAlertsOnceAndCanBeReplacedOrCleared() {
        val snapshot = JSONObject().put("serverTime", 1000).put("collectError", JSONObject.NULL)
        assertTrue(alerts.observePrompt("question-1"))
        assertFalse(alerts.observePrompt("question-1"))
        assertTrue(alerts.observePrompt("question-2"))
        assertTrue(alerts.observePrompt("parallel"))
        assertTrue(alerts.finishPoll(setOf("question-2", "parallel"), snapshot) == setOf("question-1"))
        assertFalse(alerts.observePrompt("question-2"))
        assertTrue(alerts.finishPoll(emptySet(), snapshot) == setOf("question-2", "parallel"))
        assertTrue(alerts.finishPoll(emptySet(), snapshot).isEmpty())
    }

    @Test fun incompleteScanDoesNotResolveQuestionsOrSkipCompletionsDuringRecovery() {
        val snapshot = JSONObject().put("serverTime", 10000)
        assertTrue(alerts.observePrompt("question"))
        alerts.finishPoll(setOf("question"), snapshot)
        snapshot.put("serverTime", 30000).put("collectError", "Codex 索引忙，正在重试")
        assertTrue(alerts.finishPoll(emptySet(), snapshot).isEmpty())
        assertFalse(alerts.observePrompt("question"))
        assertTrue(alerts.record("a", "one", false, 20000))
        snapshot.put("serverTime", 50000).put("collectError", JSONObject.NULL)
        assertTrue(alerts.finishPoll(emptySet(), snapshot) == setOf("question"))
        assertFalse(alerts.record("a", "one", false, 20000))
    }

    @Test fun choiceDoesNotCountAsCompletionOrSuppressTheLaterAnswer() {
        assertFalse(alerts.record("a", "one", true, 0))
        assertTrue(alerts.observePrompt("select"))
        finishAt(1000, "select")
        assertFalse(alerts.record("a", "one", true, 0))
        assertFalse(alerts.observePrompt("select"))
        finishAt(1100, "select")
        assertTrue(alerts.record("a", "one", false, 1200))
        finishAt(1300)
        assertFalse(alerts.record("a", "one", false, 1200))
    }

    @Test fun firstPollAndOldHistoryStaySilent() {
        assertFalse(alerts.record("a", "old", false, 9000))
        finishAt(9500)
        assertFalse(alerts.record("a", "old", false, 9000))
        finishAt(20000)
        assertFalse(alerts.record("b", "old", false, 9000))
    }

    @Test fun completionBetweenPollsIsDeliveredOncePerThreadAndTurn() {
        finishAt(10500)
        assertTrue(alerts.record("a", "one", false, 12000))
        finishAt(12500)
        assertFalse(alerts.record("a", "one", false, 12000))
        assertTrue(alerts.record("a", "two", false, 12000))
        assertTrue(alerts.record("b", "one", false, 12000))
    }

    @Test fun observedRunningTurnCanFinishLateButInterruptionIsNotCompletion() {
        assertFalse(alerts.record("a", "one", true, 0))
        finishAt(18000)
        assertTrue(alerts.record("a", "one", false, 17000))
        finishAt(33000)
        assertFalse(alerts.record("a", "one", false, 17000))
        assertFalse(alerts.record("a", "two", true, 0))
        finishAt(48000)
        assertFalse(alerts.record("a", "two", false, 0))
    }
}
