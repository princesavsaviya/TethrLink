package com.tethrlink.ui

/**
 * The lines the log panel opens with when a scan starts.
 *
 * startDiscoveryListener() clears the panel on every entry, and the teardown
 * of a failed session calls it — so the reason a session failed has to be
 * handed to the fresh panel rather than appended to the one being discarded
 * (issue #2).
 */
object ScanLog {

    /**
     * @param carriedFailure why the previous session failed, if it did and if
     *   the user needs to know. It goes last: the panel highlights its final
     *   line and dims the rest, and the standard lines above are the same on
     *   every scan.
     */
    fun opening(discoveryPort: Int, carriedFailure: String?): List<String> = buildList {
        add("USB tethering active...")
        add("Listening on UDP port $discoveryPort...")
        add("Waiting for TethrLink broadcast...")
        carriedFailure?.takeIf { it.isNotBlank() }?.let { add(it) }
    }
}
