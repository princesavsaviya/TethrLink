"""Unit tests for Finding 1 (code review): a paired MutterVirtualDisplay
that fails to set up must not orphan the RemoteDesktop session it was
paired with, and cleanup_orphaned_sessions() must sweep RemoteDesktop
sessions in addition to ScreenCast ones.

No real D-Bus session is ever touched. `dbus.Interface` is monkeypatched
at the module level to an identity function — `dbus.Interface(obj, iface)`
just returns `obj` unchanged — because it is a thin (object, dbus_interface)
-> proxy wrapper with no behaviour of its own (verified against the
installed dbus-python: __init__ just stores the object and interface
name, and attribute access normally delegates to object.get_dbus_method()).
Bypassing that indirection lets the fakes below implement plain Python
methods directly instead of a get_dbus_method(member, iface) protocol,
which is not needed to exercise the logic under test here.
"""

import gc
import threading
import weakref

import pytest

from server.core import server_core
from server.core.remote_input import RemoteInput


# ── Fakes for MutterVirtualDisplay.setup()'s paired-failure path ───────────

class _FakeSCRoot:
    """Fake object at MUTTER_PATH: only CreateSession() is needed."""

    def __init__(self, session_path):
        self._session_path = session_path

    def CreateSession(self, props):
        return self._session_path


class _FakeSCSession:
    """Fake ScreenCast session object. connect_to_signal() is called
    directly on it (not through the Interface wrapper); RecordVirtual()
    is what simulates the pairing failure."""

    def __init__(self, record_virtual_exc):
        self._exc = record_virtual_exc
        self.closed_handlers = []

    def connect_to_signal(self, signal_name, handler, dbus_interface=None, **kw):
        if signal_name == "Closed":
            self.closed_handlers.append(handler)

    def RecordVirtual(self, props):
        raise self._exc

    def Start(self):
        pass  # never reached on the paired branch, but harmless if it were


class _FakeDisplayBus:
    """Routes get_object() to the ScreenCast root or its one session;
    anything else (notably RD_PATH, which cleanup_orphaned_sessions() now
    also sweeps on every MutterVirtualDisplay.__init__) gets a bare
    object with no dbus methods, so that sweep fails harmlessly and is
    swallowed — exactly like a bus with nothing listening there."""

    def __init__(self, sc_root, session_path, sc_session):
        self._sc_root = sc_root
        self._session_path = session_path
        self._sc_session = sc_session

    def get_object(self, service_name, path):
        if path == server_core.MUTTER_PATH:
            return self._sc_root
        if path == self._session_path:
            return self._sc_session
        return object()


class _NeverStartedSession:
    """Simulates Mutter's real RemoteDesktop.Session behaviour for a
    session that was created (via CreateSession) but never Start()ed:
    Stop() raises "Session not started" until Start() has actually run."""

    def __init__(self):
        self.started = False
        self.start_calls = 0
        self.stop_calls = 0

    def Start(self):
        self.start_calls += 1
        self.started = True

    def Stop(self):
        self.stop_calls += 1
        if not self.started:
            raise RuntimeError("Session not started")


def test_setup_disposes_remote_desktop_session_when_record_virtual_fails(monkeypatch):
    """The core Finding 1 scenario: CreateSession (ScreenCast) succeeds,
    the RemoteDesktop session already exists (created earlier by
    RemoteInput.create(), simulated here by binding _session directly),
    and then RecordVirtual raises. setup() must dispose the RemoteDesktop
    session itself — not merely rely on the caller remembering to."""
    monkeypatch.setattr(server_core.dbus, "Interface", lambda obj, iface: obj)

    session_path = "/org/gnome/Mutter/ScreenCast/Session/1"
    sc_session = _FakeSCSession(RuntimeError("simulated RecordVirtual failure"))
    bus = _FakeDisplayBus(_FakeSCRoot(session_path), session_path, sc_session)

    remote_input = RemoteInput(100, 100, bus=object())
    rd_session = _NeverStartedSession()
    remote_input._session = rd_session
    remote_input._stream_path = None  # bind_stream() never reached

    display = server_core.MutterVirtualDisplay(
        100, 100, bus=bus,
        remote_input=remote_input,
        remote_input_session_id="fake-session-id",
    )

    with pytest.raises(RuntimeError, match="simulated RecordVirtual failure"):
        display.setup()

    assert display._paired is True
    # Disposed right here, in setup()'s own failure path.
    assert remote_input._session is None
    # The Start()-then-Stop() fallback is what actually disposed it — a
    # bare Stop() alone (stop_calls == 1, start_calls == 0) would mean
    # the session was only forgotten about, not released, on the bus.
    assert rd_session.start_calls == 1
    assert rd_session.stop_calls == 2


def test_setup_disposal_never_raises_even_if_remote_input_stop_is_broken(monkeypatch):
    """Confirm the teardown path itself is exception-safe: if disposing
    the RemoteDesktop session somehow raised, that must not replace the
    original setup failure with a worse, unrelated one."""
    monkeypatch.setattr(server_core.dbus, "Interface", lambda obj, iface: obj)

    session_path = "/org/gnome/Mutter/ScreenCast/Session/1"
    sc_session = _FakeSCSession(RuntimeError("simulated RecordVirtual failure"))
    bus = _FakeDisplayBus(_FakeSCRoot(session_path), session_path, sc_session)

    class _BrokenRemoteInput:
        def stop(self):
            raise RuntimeError("stop() itself is broken")

    display = server_core.MutterVirtualDisplay(
        100, 100, bus=bus,
        remote_input=_BrokenRemoteInput(),
        remote_input_session_id="fake-session-id",
    )

    # The ORIGINAL RecordVirtual failure must still be what propagates —
    # not the broken stop()'s exception.
    with pytest.raises(RuntimeError, match="simulated RecordVirtual failure"):
        display.setup()


# ── Fakes for cleanup_orphaned_sessions()'s RemoteDesktop sweep ────────────

class _FakeIntrospectableRoot:
    def __init__(self, xml):
        self._xml = xml

    def Introspect(self):
        return self._xml


class _FakeSweepBus:
    """Routes get_object() across possibly several registered session
    trees; anything unregistered raises, so that tree's sweep fails
    harmlessly (matching a bus with nothing listening there) without
    disturbing sweeps of the other registered trees."""

    def __init__(self, roots):
        # roots: {base_path: (root_obj, {child_name: child_obj})}
        self._roots = roots

    def get_object(self, service_name, path):
        for base_path, (root_obj, children) in self._roots.items():
            if path == base_path:
                return root_obj
            prefix = base_path + "/"
            if path.startswith(prefix) and path[len(prefix):] in children:
                return children[path[len(prefix):]]
        raise RuntimeError(f"no such object: {path}")


class _AlwaysFailingSweepSession:
    """Every call fails — used to prove one stubborn session can't abort
    the sweep for the rest."""

    def Start(self):
        raise RuntimeError("boom")

    def Stop(self):
        raise RuntimeError("boom")


def test_cleanup_orphaned_sessions_sweeps_remote_desktop_sessions(monkeypatch):
    """Finding 1's second requirement: cleanup_orphaned_sessions() must
    also sweep RD_PATH, not just MUTTER_PATH, and must use the
    Start()-then-Stop() disposal fallback there (a bare Stop() would not
    actually release a never-started orphan)."""
    monkeypatch.setattr(server_core.dbus, "Interface", lambda obj, iface: obj)

    xml = '<node><node name="never-started"/><node name="broken"/></node>'
    never_started = _NeverStartedSession()
    broken = _AlwaysFailingSweepSession()

    bus = _FakeSweepBus({
        server_core.RD_PATH: (
            _FakeIntrospectableRoot(xml),
            {"never-started": never_started, "broken": broken},
        ),
    })

    server_core.cleanup_orphaned_sessions(bus)  # must not raise

    assert never_started.start_calls == 1
    assert never_started.stop_calls == 2
    # `broken` never disposes, but must not have aborted the sweep — the
    # assertions above for never_started already prove that, since it is
    # listed second in the XML and still got processed.


def test_cleanup_orphaned_sessions_screencast_sweep_still_uses_bare_stop(monkeypatch):
    """Regression guard: the existing, already-correct ScreenCast sweep
    must keep using a plain Stop() — no Start()-then-Stop() fallback —
    since that behaviour was not implicated in Finding 1 and must be
    preserved exactly."""
    monkeypatch.setattr(server_core.dbus, "Interface", lambda obj, iface: obj)

    class _FakeScreenCastSession:
        def __init__(self):
            self.stop_calls = 0
            self.start_calls = 0

        def Stop(self):
            self.stop_calls += 1

        def Start(self):
            self.start_calls += 1

    xml = '<node><node name="sc0"/></node>'
    sc_session = _FakeScreenCastSession()
    bus = _FakeSweepBus({
        server_core.MUTTER_PATH: (
            _FakeIntrospectableRoot(xml), {"sc0": sc_session},
        ),
    })

    server_core.cleanup_orphaned_sessions(bus)

    assert sc_session.stop_calls == 1
    assert sc_session.start_calls == 0


def test_cleanup_orphaned_sessions_never_raises_when_nothing_is_listening():
    """Baseline exception-safety: a bus with nothing at either path must
    not make cleanup itself fail (it is called from
    MutterVirtualDisplay.__init__ — a raise there would break every
    connection attempt, which is strictly worse than any orphaned
    session it exists to clean up)."""
    class _EmptyBus:
        def get_object(self, service_name, path):
            raise RuntimeError("nothing here")

    server_core.cleanup_orphaned_sessions(_EmptyBus())  # must not raise


# ── Issue #5: a session's display must not outlive its connection ──────────

class _FakeSignalMatch:
    """What `connect_to_signal` really returns.

    `ProxyObject.connect_to_signal` is a thin wrapper over
    `Bus.add_signal_receiver` (verified against the installed dbus-python),
    which files the handler in the bus connection's own recipient tables and
    hands back a `SignalMatch`. The bus outlives every session, so until that
    match is removed the handler — and everything it closes over — stays
    reachable from the bus. `SignalMatch.remove()` takes it back out of those
    tables and the bus then holds nothing (also verified against the installed
    dbus-python). Both halves are modelled here, because the handlers in
    question close over the display.
    """

    def __init__(self, bus, signal_name):
        self._bus = bus
        self._signal_name = signal_name

    def remove(self):
        self._bus.handlers_by_signal.pop(self._signal_name, None)


class _RetainedProxy:
    """A fake proxy object that files its signal handlers on the bus."""

    def __init__(self, bus, methods=None):
        self._bus = bus
        self._methods = methods or {}

    def connect_to_signal(self, signal_name, handler, dbus_interface=None, **kw):
        self._bus.handlers_by_signal[signal_name] = handler
        return _FakeSignalMatch(self._bus, signal_name)

    def __getattr__(self, name):
        try:
            return self._methods[name]
        except KeyError:
            raise AttributeError(name)


class _RetainingBus:
    """Routes the three paths a successful setup() touches, and keeps every
    registered handler reachable until its match is removed."""

    def __init__(self, session_path, stream_path):
        self.handlers_by_signal = {}
        self._session_path = session_path
        self._stream_path = stream_path
        self._display_context = None

    @property
    def retained_handlers(self):
        return list(self.handlers_by_signal)

    def deliver_stream_to(self, display):
        """Mutter's PipeWireStreamAdded arrives while setup() is blocked in
        `self._loop.run()`. In the app that dispatch is done by the GTK main
        loop on the default context; here the signal is attached to the
        display's own context so it lands mid-run() the same way."""
        self._display_context = display._context

    def _on_start(self):
        if self._display_context is None:
            # A Mutter that accepts Start() and then never emits the stream
            # signal: the session exists, the handler is registered, nothing
            # ever arrives. setup()'s timeout guard is the only way out.
            return
        handler = self.handlers_by_signal["PipeWireStreamAdded"]
        source = server_core.GLib.idle_source_new()

        def _dispatch(*_):
            handler(42)
            return False

        source.set_callback(_dispatch)
        source.attach(self._display_context)

    def get_object(self, service_name, path):
        if path == server_core.MUTTER_PATH:
            return _RetainedProxy(self, {
                "CreateSession": lambda props: self._session_path,
            })
        if path == self._session_path:
            return _RetainedProxy(self, {
                "RecordVirtual": lambda props: self._stream_path,
                "Start": self._on_start,
            })
        if path == self._stream_path:
            return _RetainedProxy(self)
        return object()


def test_close_releases_a_display_that_completed_setup(monkeypatch):
    """Issue #5: setup() registers `Closed` and `PipeWireStreamAdded`
    handlers that close over the display, and arms a 10 s timeout whose
    callback does the same. None of them were ever taken down, so the bus
    and the default main context went on holding every display the process
    had ever built — and with each one, the private GLib.MainContext it
    allocated in __init__, which is an eventfd apiece. On a USB-tethered
    tablet that is one stranded display per unplug.
    """
    monkeypatch.setattr(server_core.dbus, "Interface", lambda obj, iface: obj)

    session_path = "/org/gnome/Mutter/ScreenCast/Session/1"
    stream_path = "/org/gnome/Mutter/ScreenCast/Stream/1"
    bus = _RetainingBus(session_path, stream_path)

    display = server_core.MutterVirtualDisplay(100, 100, bus=bus)
    bus.deliver_stream_to(display)

    assert display.setup() == 42, "fake stream never reached setup()"
    assert bus.retained_handlers, "setup() registered no signal handlers"

    gone = weakref.ref(display)
    display.close()
    del display
    for _ in range(3):
        gc.collect()

    assert gone() is None, (
        "the display survived close() — something it registered during "
        "setup() is still holding it"
    )


def test_setup_times_out_when_the_stream_never_arrives(monkeypatch):
    """setup() waits on a MainLoop running its own private GLib context, but
    armed its timeout guard with `GLib.timeout_add`, which attaches to the
    *default* context. A private-context loop never dispatches default-context
    sources, so the guard could not fire on the loop it was meant to
    interrupt. In the app that was survivable only because the GTK main loop
    drives the default context from another thread and the handler calls
    quit() across threads; with nothing driving it, setup() blocks forever
    instead of failing — measured directly, a standalone harness hung until
    it was killed.

    A display whose PipeWire stream never shows up has to fail, not hang.
    """
    monkeypatch.setattr(server_core, "MUTTER_SETUP_TIMEOUT_MS", 200)
    monkeypatch.setattr(server_core.dbus, "Interface", lambda obj, iface: obj)

    session_path = "/org/gnome/Mutter/ScreenCast/Session/1"
    stream_path = "/org/gnome/Mutter/ScreenCast/Stream/1"
    # deliver_stream_to() is deliberately not called: nothing will ever
    # dispatch the stream signal, and nothing drives the default context.
    bus = _RetainingBus(session_path, stream_path)
    display = server_core.MutterVirtualDisplay(100, 100, bus=bus)

    outcome = {}

    def run_setup():
        try:
            outcome["node"] = display.setup()
        except BaseException as exc:
            outcome["raised"] = exc

    # Run off-thread so a regression fails the suite instead of hanging it.
    worker = threading.Thread(target=run_setup, daemon=True)
    worker.start()
    worker.join(timeout=10.0)

    assert not worker.is_alive(), (
        "setup() never returned — the timeout guard cannot reach the loop "
        "it is supposed to interrupt"
    )
    assert isinstance(outcome.get("raised"), RuntimeError), outcome
    assert "Timeout" in str(outcome["raised"])

    display.close()
