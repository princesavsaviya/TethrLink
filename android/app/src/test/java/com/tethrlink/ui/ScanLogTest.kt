package com.tethrlink.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Issue #2's actual failure mode was not that nothing was known about the
 * error — it was that nothing reached the user. startDiscoveryListener()
 * clears the panel on every entry, and the teardown of a failed session calls
 * it, so a line written when the session failed was erased milliseconds
 * later. These pin the carry-over down.
 */
class ScanLogTest {

    @Test
    fun `a fresh scan opens with the tethering and discovery lines`() {
        val lines = ScanLog.opening(discoveryPort = 8765, carriedFailure = null)
        assertEquals(
            listOf(
                "USB tethering active...",
                "Listening on UDP port 8765...",
                "Waiting for TethrLink broadcast...",
            ),
            lines,
        )
    }

    @Test
    fun `a carried failure survives the restart and lands last`() {
        val failure = "Connect to 192.168.42.129:51137 timed out — try a different USB cable"
        val lines = ScanLog.opening(discoveryPort = 8765, carriedFailure = failure)

        assertTrue("carried failure must appear", lines.contains(failure))
        // The panel renders its final line highlighted and the rest dimmed, so
        // last place is the one the user actually reads.
        assertEquals(failure, lines.last())
    }

    @Test
    fun `the standard lines are still present alongside a carried failure`() {
        val lines = ScanLog.opening(discoveryPort = 8765, carriedFailure = "boom")
        assertEquals(4, lines.size)
        assertEquals("USB tethering active...", lines.first())
    }

    @Test
    fun `a blank carried failure is not shown as an empty line`() {
        assertEquals(3, ScanLog.opening(discoveryPort = 8765, carriedFailure = "   ").size)
    }
}
