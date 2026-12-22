package com.tethrlink.net

import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.EOFException
import java.io.IOException
import java.net.ConnectException
import java.net.SocketTimeoutException

/**
 * From issue #2: the tablet showed the PC's hostname and distro, then "it
 * tries to connect to pc but it doesn't seem to detect server". Discovery
 * (UDP) had worked and the TCP session was what failed, but startStreaming
 * swallowed that exception and the finally restarted discovery, so the UI
 * fell back to "Scanning" — indistinguishable from never having found the
 * server. The reporter reinstalled both apps and rebooted both machines
 * before it turned out to be the cable.
 *
 * These pin down what the user is told, so a failed session says which leg
 * failed instead of silently looking like a failed scan.
 */
class ConnectionFailureTest {

    private val address = "192.168.42.129:51137"

    @Test
    fun `a connect timeout points at the cable, which is what actually fixed issue 2`() {
        val line = ConnectionFailure.describe(
            SessionPhase.CONNECTING, SocketTimeoutException("timed out"), address
        )
        assertNotNull(line)
        assertTrue(line!!, line.contains(address))
        // A tether link good enough for the UDP beacon but not a sustained
        // TCP stream is exactly the reported failure, so the cable is the
        // first thing worth naming.
        assertTrue(line, line.contains("cable", ignoreCase = true))
    }

    @Test
    fun `a refused connection blames the server, not the cable`() {
        val line = ConnectionFailure.describe(
            SessionPhase.CONNECTING, ConnectException("Connection refused"), address
        )
        assertNotNull(line)
        assertTrue(line!!, line.contains(address))
        assertTrue(line, !line.contains("cable", ignoreCase = true))
    }

    @Test
    fun `a server that hangs up mid-handshake says so`() {
        val line = ConnectionFailure.describe(
            SessionPhase.HANDSHAKING, EOFException(), address
        )
        assertNotNull(line)
        assertTrue(line!!, line.contains("handshake", ignoreCase = true))
    }

    @Test
    fun `an unrecognised handshake reply is reported with its reason`() {
        val line = ConnectionFailure.describe(
            SessionPhase.HANDSHAKING, Exception("Unexpected server response"), address
        )
        assertNotNull(line)
        assertTrue(line!!, line.contains("Unexpected server response"))
    }

    @Test
    fun `an unnamed failure still produces a line rather than nothing`() {
        // The whole defect was silence. An exception with no message must
        // not degrade back into an empty or absent log line.
        val line = ConnectionFailure.describe(SessionPhase.CONNECTING, IOException(), address)
        assertNotNull(line)
        assertTrue(line!!.isNotBlank())
    }

    @Test
    fun `a decoder or surface failure is not blamed on the handshake`() {
        // Between the handshake and the first frame the client still has to
        // get a surface and configure MediaCodec. Reporting that as a
        // handshake problem sends the next person debugging it to the wrong
        // end of the connection.
        val line = ConnectionFailure.describe(
            SessionPhase.STARTING, Exception("Surface destroyed"), address
        )
        assertNotNull(line)
        assertTrue(line!!, !line.contains("handshake", ignoreCase = true))
        assertTrue(line, line.contains("Surface destroyed"))
    }

    @Test
    fun `a failure once the stream is running stays quiet, leaving recovery silent`() {
        // startStreaming's catch deliberately ignores silent timeouts during
        // recovery; a dropped frame read is not a setup problem and must not
        // start reporting one.
        assertNull(
            ConnectionFailure.describe(
                SessionPhase.STREAMING, Exception("No frames for 5s"), address
            )
        )
    }
}
