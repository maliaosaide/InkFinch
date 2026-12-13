package com.agentdesk.app

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class TurnAlertsTest {
    private val alerts = TurnAlerts()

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
        assertTrue(alerts.observePrompt("question-1"))
        assertFalse(alerts.observePrompt("question-1"))
        assertTrue(alerts.observePrompt("question-2"))
        assertTrue(alerts.observePrompt("parallel"))
        assertTrue(alerts.resolvedPrompts(setOf("question-2", "parallel")) == setOf("question-1"))
        assertFalse(alerts.observePrompt("question-2"))
        assertTrue(alerts.resolvedPrompts(emptySet()) == setOf("question-2", "parallel"))
        assertTrue(alerts.resolvedPrompts(emptySet()).isEmpty())
    }

    @Test fun choiceDoesNotCountAsCompletionOrSuppressTheLaterAnswer() {
        assertFalse(alerts.record("a", "one", true, 0, 0))
        assertTrue(alerts.observePrompt("select"))
        assertFalse(alerts.record("a", "one", true, 0, 1000))
        assertFalse(alerts.observePrompt("select"))
        assertTrue(alerts.record("a", "one", false, 1200, 1100))
        assertFalse(alerts.record("a", "one", false, 1200, 1300))
    }

    @Test fun firstPollAndOldHistoryStaySilent() {
        assertFalse(alerts.record("a", "old", false, 9000, 0))
        assertFalse(alerts.record("a", "old", false, 9000, 9500))
        assertFalse(alerts.record("b", "old", false, 9000, 20000))
    }

    @Test fun completionBetweenPollsIsDeliveredOncePerThreadAndTurn() {
        assertTrue(alerts.record("a", "one", false, 12000, 10500))
        assertFalse(alerts.record("a", "one", false, 12000, 12500))
        assertTrue(alerts.record("a", "two", false, 12000, 12500))
        assertTrue(alerts.record("b", "one", false, 12000, 12500))
    }

    @Test fun observedRunningTurnCanFinishLateButInterruptionIsNotCompletion() {
        assertFalse(alerts.record("a", "one", true, 0, 0))
        assertTrue(alerts.record("a", "one", false, 17000, 18000))
        assertFalse(alerts.record("a", "one", false, 17000, 33000))
        assertFalse(alerts.record("a", "two", true, 0, 33000))
        assertFalse(alerts.record("a", "two", false, 0, 48000))
    }
}
