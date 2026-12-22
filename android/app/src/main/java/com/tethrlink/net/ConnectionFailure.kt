package com.tethrlink.net

import java.io.EOFException
import java.net.ConnectException
import java.net.SocketTimeoutException

/** Which leg of bringing a session up was in progress when it failed. */
enum class SessionPhase { CONNECTING, HANDSHAKING, STARTING, STREAMING }

/**
 * Turns a failed session into a line for the on-screen log.
 *
 * Issue #2: discovery is a UDP beacon and the session is a sustained TCP
 * connection, and a tether link can be good enough for the first and not the
 * second. When the second failed, nothing was reported and discovery
 * restarted, so the screen fell back to "Scanning" — the same thing it shows
 * when no server was ever found. The reporter reinstalled both apps and
 * rebooted both machines before discovering it was the cable.
 */
object ConnectionFailure {

    /**
     * A log line the user needs to see, or null to stay quiet.
     *
     * Null is returned for a failure after the stream is already up: that is
     * the silent-timeout recovery path startStreaming is built around, and
     * it reconnects on its own.
     */
    fun describe(phase: SessionPhase, error: Throwable, address: String): String? =
        when (phase) {
            SessionPhase.STREAMING -> null

            // Handshake done, first frame not drawn yet: the surface and the
            // decoder still have to come up, and a failure there is neither a
            // handshake fault nor something recovery will fix on its own.
            SessionPhase.STARTING ->
                "Could not start playback: ${reason(error)}"

            SessionPhase.CONNECTING -> when (error) {
                // The beacon arrived over the same link, so the server is
                // running and the address is right; what failed is carrying a
                // TCP connection over the tether. That is the cable.
                is SocketTimeoutException ->
                    "Connect to $address timed out — try a different USB cable"
                is ConnectException ->
                    "$address refused the connection — is the PC app still running?"
                else ->
                    "Connect to $address failed: ${reason(error)}"
            }

            SessionPhase.HANDSHAKING -> when (error) {
                is EOFException ->
                    "Server closed the connection during handshake"
                is SocketTimeoutException ->
                    "Handshake with $address timed out"
                else ->
                    "Handshake failed: ${reason(error)}"
            }
        }

    /** Never blank: the whole defect was a failure that said nothing. */
    private fun reason(error: Throwable): String =
        error.message?.takeIf { it.isNotBlank() } ?: (error::class.simpleName ?: "unknown error")
}
