"""Issue #5: every reconnect leaked a whole GStreamer pipeline.

`PipeWireCapture` built a pipeline per connection and tore down only half
of it: `_release_pipeline()` called `set_state(Gst.State.NULL)`, which stops
the pipeline but frees nothing, because two C-side references still pointed
back at the capture object:

* the appsink's `new-sample` handler holds the bound method `_on_sample`, and
* `Gst.Bus.add_signal_watch()` registers a GSource holding the bus, whose
  `message::error` / `message::eos` handlers hold bound methods too.

Both are C -> Python references, so neither refcounting nor the cycle
collector can reclaim the graph — measured at ~155 MB RSS and 19 fds per
reconnect on a 1080p NVENC session, and reproduced here as capture objects
that simply never die. Each one individually pins the capture, so the tests
below assert the object is actually released, not that any one handler was
disconnected.

The pipelines here are the real ones built by the real `__init__`, with
`pipewiresrc` swapped for `videotestsrc` so no Mutter session and no
PipeWire node are needed. Everything downstream of the source — the
compositor, the encoder, the appsink, the bus watch, the GLib loop thread —
is exactly what a real session runs.
"""

import gc
import time
import weakref

import pytest

gi = pytest.importorskip("gi")  # server_core needs GStreamer bindings to import

from server.core import server_core  # noqa: E402
from server.core.server_core import CODEC_H264, CODEC_JPEG  # noqa: E402

Gst = server_core.Gst
Gst.init(None)


def _require(*elements):
    missing = [e for e in elements if Gst.ElementFactory.find(e) is None]
    if missing:
        pytest.skip(f"GStreamer element(s) not installed: {', '.join(missing)}")


@pytest.fixture
def testsrc_pipelines(monkeypatch):
    """Swap pipewiresrc for videotestsrc, leaving the rest of the graph alone."""
    real_parse = Gst.parse_launch

    def parse_with_test_source(desc):
        assert desc.startswith("pipewiresrc "), desc
        return real_parse("videotestsrc is-live=true " + desc[desc.index("!"):])

    monkeypatch.setattr(Gst, "parse_launch", parse_with_test_source)


def _build_capture(codec):
    return server_core.PipeWireCapture(
        node_id=0, width=640, height=360, codec=codec,
        fps=30, bitrate=4000, h264_width=640, quality=90,
    )


@pytest.mark.parametrize("codec, elements", [
    pytest.param(CODEC_H264, ("videotestsrc", "compositor", "x264enc", "h264parse"),
                 id="h264"),
    pytest.param(CODEC_JPEG, ("videotestsrc", "videoflip", "jpegenc"),
                 id="jpeg"),
])
def test_close_releases_the_capture(testsrc_pipelines, codec, elements):
    """close() must leave the capture collectable — both codecs share
    `_release_pipeline()`, so a fix for one that misses the other is a
    half fix."""
    _require(*elements)

    capture = _build_capture(codec)
    dead = weakref.ref(capture)

    capture.close()
    del capture
    for _ in range(3):
        gc.collect()

    assert dead() is None, (
        "capture survived close() — a GStreamer handler is still holding it"
    )


def test_repeated_sessions_do_not_accumulate_captures(testsrc_pipelines):
    """The reported symptom: it is per connection, not per frame. Eight
    reconnects took a fresh server from 40 MB to 1.21 GB."""
    _require("videotestsrc", "compositor", "x264enc", "h264parse")

    alive = weakref.WeakSet()
    for _ in range(3):
        capture = _build_capture(CODEC_H264)
        alive.add(capture)
        capture.close()
        del capture
        for _ in range(3):
            gc.collect()

    assert len(alive) == 0, f"{len(alive)} closed captures still resident"


def test_release_pipeline_stops_the_glib_loop(testsrc_pipelines):
    """`_release_pipeline()` is also reached from the bus error/EOS path
    (`_release_and_notify`), which never calls close(). It must stop the
    GLib loop it started rather than leaving a live thread behind for
    ServerCore to clean up on its way out."""
    _require("videotestsrc", "compositor", "x264enc", "h264parse")

    capture = _build_capture(CODEC_H264)
    loop = capture._loop
    # __init__ starts the loop on its own thread, so wait for it to actually
    # enter run() rather than racing it.
    deadline = time.monotonic() + 5.0
    while not loop.is_running() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert loop.is_running(), "pipeline loop never started"

    capture._release_pipeline()

    assert not loop.is_running(), (
        "the GLib loop thread outlived the pipeline it was serving"
    )


def test_keyframe_request_after_release_is_a_quiet_no_op(testsrc_pipelines, caplog):
    """`_request_keyframe` is the frame queue's overflow callback, so it can
    fire after the pipeline is gone. With nothing left to push the event
    into there is nothing to do and nothing to report — it must not log a
    failure for a pipeline that was released on purpose."""
    _require("videotestsrc", "compositor", "x264enc", "h264parse")

    capture = _build_capture(CODEC_H264)
    capture.close()

    with caplog.at_level("DEBUG", logger=server_core.log.name):
        capture._request_keyframe()

    assert caplog.records == [], (
        f"released capture complained: {[r.getMessage() for r in caplog.records]}"
    )
