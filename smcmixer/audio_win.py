# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Windows audio backend: Core Audio (WASAPI) through pycaw/comtypes on one worker thread.

Same public API as audio_pulse.AudioBackend. Mapping to the shared model:
- render endpoints -> Snapshot.sinks (name = endpoint ID, monitor = endpoint ID so the
  level meter can find it), capture endpoints -> Snapshot.sources;
- audio sessions -> Stream (stable int index per session instance, sink = index of the
  endpoint the session plays on, binary = exe name without ".exe", corked = not active).

Device and session notifications wake the loop; a short poll catches volume/mute changes
made elsewhere (a Snapshot is only published when something changed). COM objects never
leave this module's threads (all MTA). The pure helpers at the top are COM-free so they can
be tested on any OS.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable

from . import win32util
from .audio import Device, Snapshot, Stream, balanced

log = logging.getLogger(__name__)

POLL_INTERVAL = 0.25  # catch changes made by other apps
SNAPSHOT_MIN_INTERVAL = 0.05
E_RENDER, E_CAPTURE = 0, 1
E_CONSOLE = 0
DEVICE_STATE_ACTIVE = 0x1
SESSION_ACTIVE, SESSION_EXPIRED = 1, 2
SYSTEM_SOUNDS = "System sounds"

# Peak meters of the current sessions/endpoints, for meter_win (replaced, never mutated).
SESSION_METERS: dict = {}   # stream index -> IAudioMeterInformation
ENDPOINTS: dict = {}        # endpoint ID -> (IMMDevice, flow, IAudioMeterInformation)


# ============================================================ COM-free helpers

@dataclass
class SessionInfo:
    """What one audio session reported (plain data, see make_stream)."""
    instance_id: str
    pid: int
    display_name: str = ""
    exe: str = ""            # full path of the process's executable
    description: str = ""    # FileDescription of the exe ("Google Chrome")
    state: int = 0           # AudioSessionState: 0 inactive, 1 active, 2 expired
    master: float = 1.0      # ISimpleAudioVolume
    channels: list[float] = field(default_factory=list)  # IChannelAudioVolume, relative to master
    muted: bool = False
    system: bool = False     # the "System sounds" session


class IndexMap:
    """Stable small ints for string keys (endpoint / session instance IDs)."""

    def __init__(self, start: int = 1):
        self._ids: dict[str, int] = {}
        self._next = start

    def get(self, key: str) -> int:
        if key not in self._ids:
            self._ids[key] = self._next
            self._next += 1
        return self._ids[key]

    def retain(self, keys) -> None:
        keep = set(keys)
        for k in [k for k in self._ids if k not in keep]:
            del self._ids[k]


def session_volumes(master: float, channels: list[float]) -> list[float]:
    """Effective per-channel volumes of a session (Windows multiplies master and channel)."""
    return [master * c for c in channels] if channels else [master]


def split_volumes(values: list[float]) -> tuple[float, list[float]]:
    """Per-channel volumes -> (master, channel scalars relative to it), the inverse of session_volumes."""
    master = max(values) if values else 0.0
    return master, [v / master if master > 0 else 1.0 for v in values]


def session_name(info: SessionInfo) -> str:
    if info.system:
        return SYSTEM_SOUNDS
    dn = info.display_name.strip()
    if dn and not dn.startswith("@"):  # "@%SystemRoot%\\...dll,-202" = unresolved resource string
        return dn
    return info.description or win32util.exe_stem(info.exe) or (f"PID {info.pid}" if info.pid else "Unknown")


def make_stream(info: SessionInfo, index: int, sink_index: int) -> Stream:
    return Stream(
        index=index, name=session_name(info),
        binary="" if info.system else win32util.exe_stem(info.exe),
        pid=info.pid, media=info.exe, icon=info.exe, sink=sink_index,
        volumes=session_volumes(info.master, info.channels), muted=info.muted,
        corked=info.state != SESSION_ACTIVE, role="event" if info.system else "",
    )


def make_device(index: int, endpoint_id: str, name: str, volumes: list[float], muted: bool,
                render: bool) -> Device:
    return Device(index, endpoint_id, name or endpoint_id, list(volumes), muted, endpoint_id if render else "")


# ============================================================ COM side

PKEY_FRIENDLY_NAME = ("{a45c254e-df1c-4efd-8020-67d146a850e0}", 14)
PKEY_DEVICE_DESC = ("{a45c254e-df1c-4efd-8020-67d146a850e0}", 2)


def _friendly_name(dev) -> str:
    from comtypes import GUID
    from pycaw.api.mmdeviceapi.depend.structures import PROPERTYKEY

    try:
        store = dev.OpenPropertyStore(0)  # STGM_READ
    except Exception:
        return ""
    for fmtid, pid in (PKEY_FRIENDLY_NAME, PKEY_DEVICE_DESC):
        try:
            key = PROPERTYKEY()
            key.fmtid, key.pid = GUID(fmtid), pid
            value = store.GetValue(key)
            text = value.GetValue()
            value.clear()
            if isinstance(text, str) and text:
                return text
        except Exception:
            continue
    return ""


def _callback_classes(wake: Callable[[], None], devices_changed: Callable[[], None]):
    """COMObject classes for notifications (defined lazily: comtypes only exists on Windows)."""
    from comtypes import COMObject
    from pycaw.api.audiopolicy import IAudioSessionNotification
    from pycaw.api.mmdeviceapi import IMMNotificationClient

    class DeviceEvents(COMObject):
        _com_interfaces_ = (IMMNotificationClient,)

        def OnDeviceStateChanged(self, device_id, new_state):  # noqa: N802 (COM names)
            devices_changed()

        def OnDeviceAdded(self, device_id):  # noqa: N802
            devices_changed()

        def OnDeviceRemoved(self, device_id):  # noqa: N802
            devices_changed()

        def OnDefaultDeviceChanged(self, flow, role, device_id):  # noqa: N802
            wake()

        def OnPropertyValueChanged(self, device_id, key):  # noqa: N802
            wake()  # some drivers send these constantly: don't rebuild the endpoints for them

    class SessionEvents(COMObject):
        _com_interfaces_ = (IAudioSessionNotification,)

        def OnSessionCreated(self, new_session):  # noqa: N802
            wake()

    return DeviceEvents, SessionEvents


class _Endpoint:
    def __init__(self, dev, endpoint_id: str, flow: int, session_events_cls):
        import comtypes
        from pycaw.api.audiopolicy import IAudioSessionManager2
        from pycaw.api.endpointvolume import IAudioEndpointVolume, IAudioMeterInformation

        self.dev, self.id, self.flow = dev, endpoint_id, flow
        self.name = _friendly_name(dev)
        self.volume = dev.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None) \
            .QueryInterface(IAudioEndpointVolume)
        self.meter = dev.Activate(IAudioMeterInformation._iid_, comtypes.CLSCTX_ALL, None) \
            .QueryInterface(IAudioMeterInformation)
        self.manager = None
        self.notify = None
        if flow == E_RENDER:
            self.manager = dev.Activate(IAudioSessionManager2._iid_, comtypes.CLSCTX_ALL, None) \
                .QueryInterface(IAudioSessionManager2)
            self.manager.GetSessionEnumerator()  # required before session notifications fire
            try:
                self.notify = session_events_cls()
                self.manager.RegisterSessionNotification(self.notify)
            except Exception as e:
                log.debug("Session notifications unavailable on %s: %s", self.name, e)
                self.notify = None

    def channel_volumes(self) -> list[float]:
        n = self.volume.GetChannelCount()
        if n <= 0:
            return [float(self.volume.GetMasterVolumeLevelScalar())]
        return [float(self.volume.GetChannelVolumeLevelScalar(c)) for c in range(n)]

    def close(self):
        if self.manager is not None and self.notify is not None:
            try:
                self.manager.UnregisterSessionNotification(self.notify)
            except Exception:
                pass
        self.notify = None


class _Session:
    def __init__(self, ctl2):
        from pycaw.api.audioclient import IChannelAudioVolume, ISimpleAudioVolume
        from pycaw.api.endpointvolume import IAudioMeterInformation

        self.ctl = ctl2
        self.pid = int(ctl2.GetProcessId())
        try:
            self.system = ctl2.IsSystemSoundsSession() == 0  # S_OK = yes, S_FALSE = no
        except Exception:
            self.system = self.pid == 0
        self.exe = "" if self.system else win32util.exe_path(self.pid)
        self.description = win32util.file_description(self.exe)
        self.simple = ctl2.QueryInterface(ISimpleAudioVolume)
        try:
            self.channel = ctl2.QueryInterface(IChannelAudioVolume)
        except Exception:
            self.channel = None
        try:
            self.meter = ctl2.QueryInterface(IAudioMeterInformation)
        except Exception:
            self.meter = None

    def info(self, instance_id: str, state: int) -> SessionInfo:
        try:
            display = self.ctl.GetDisplayName() or ""
        except Exception:
            display = ""
        channels = []
        if self.channel is not None:
            channels = [float(self.channel.GetChannelVolume(c)) for c in range(self.channel.GetChannelCount())]
        return SessionInfo(instance_id=instance_id, pid=self.pid, display_name=display, exe=self.exe,
                           description=self.description, state=state,
                           master=float(self.simple.GetMasterVolume()), channels=channels,
                           muted=bool(self.simple.GetMute()), system=self.system)


class AudioBackend:
    def __init__(self, on_snapshot: Callable[[Snapshot], None], on_status: Callable[[str, bool], None]):
        self._on_snapshot = on_snapshot
        self._on_status = on_status
        self._pending: OrderedDict[tuple, Callable] = OrderedDict()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake_event = threading.Event()
        self._devices_dirty = True
        self._dev_ids = IndexMap(1)
        self._stream_ids = IndexMap(1)
        self._endpoints: dict[str, _Endpoint] = {}
        self._sessions: dict[str, _Session] = {}        # by session instance ID
        self._by_index: dict[int, _Session] = {}        # by stream index (current snapshot)
        self._default_sink = ""
        self._session_events_cls = None
        self._thread = threading.Thread(target=self._run, name="audio", daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake()
        self._thread.join(timeout=3)

    # -- public commands (thread-safe) -------------------------------------

    def set_stream_volume(self, index: int, volume: float, balance: float = 0.0):
        def fn():
            s = self._by_index.get(index)
            if s is None:
                return
            n = s.channel.GetChannelCount() if s.channel is not None else 0
            master, scalars = split_volumes(balanced(volume, balance, n or 1))
            s.simple.SetMasterVolume(master, None)
            if n == 2:
                for c, v in enumerate(scalars):
                    s.channel.SetChannelVolume(c, v, None)
        self._submit(("svol", index), fn)

    def set_stream_mute(self, index: int, mute: bool):
        def fn():
            s = self._by_index.get(index)
            if s is not None:
                s.simple.SetMute(bool(mute), None)
        self._submit(("smute", index), fn)

    def move_stream(self, index: int, sink_name: str):
        def fn():
            from . import win_policy

            s = self._by_index.get(index)
            if s is None or s.pid <= 0 or s.pid == os.getpid():
                return
            # Moving to the default output clears the app's own choice, so it follows the default again.
            target = None if sink_name == self._default_sink else sink_name
            try:
                win_policy.set_app_endpoint(s.pid, target)
            except win_policy.PerAppUnavailable:
                pass  # logged once by win_policy
        self._submit(("move", index), fn)

    def set_device_volume(self, kind: str, name: str, volume: float, balance: float = 0.0):
        def fn():
            ep = self._endpoints.get(name)
            if ep is None:
                return
            n = ep.volume.GetChannelCount()
            if n == 2:
                for c, v in enumerate(balanced(volume, balance, 2)):
                    ep.volume.SetChannelVolumeLevelScalar(c, v, None)
            else:
                ep.volume.SetMasterVolumeLevelScalar(max(0.0, min(1.0, volume)), None)
        self._submit(("dvol", kind, name), fn)

    def set_device_mute(self, kind: str, name: str, mute: bool):
        def fn():
            ep = self._endpoints.get(name)
            if ep is not None:
                ep.volume.SetMute(bool(mute), None)
        self._submit(("dmute", kind, name), fn)

    def set_default(self, kind: str, name: str):
        def fn():
            from . import win_policy

            win_policy.set_default_endpoint(name)
        self._submit(("default", kind), fn)

    # -- internals ---------------------------------------------------------

    def _submit(self, key: tuple, fn: Callable):
        with self._lock:
            self._pending.pop(key, None)
            self._pending[key] = fn
        self._wake()

    def _wake(self):
        self._wake_event.set()

    def _mark_devices(self):
        self._devices_dirty = True
        self._wake_event.set()

    def _drain(self):
        while True:
            with self._lock:
                if not self._pending:
                    return
                key, fn = self._pending.popitem(last=False)
            try:
                fn()
            except Exception as e:  # COMError: session/device vanished, access denied, ...
                log.debug("Audio command %s failed: %s", key, e)

    def _endpoint_list(self, enum) -> list[_Endpoint]:
        """Active endpoints (render first), reusing cached interfaces unless devices changed."""
        if self._devices_dirty:
            self._devices_dirty = False
            for ep in self._endpoints.values():
                ep.close()
            self._endpoints = {}
        found = []
        for flow in (E_RENDER, E_CAPTURE):
            coll = enum.EnumAudioEndpoints(flow, DEVICE_STATE_ACTIVE)
            for i in range(coll.GetCount()):
                dev = coll.Item(i)
                eid = dev.GetId()
                ep = self._endpoints.get(eid)
                if ep is None:
                    try:
                        ep = _Endpoint(dev, eid, flow, self._session_events_cls)
                    except Exception as e:
                        log.debug("Skipping endpoint %s: %s", eid, e)
                        continue
                    self._endpoints[eid] = ep
                found.append(ep)
        live = {ep.id for ep in found}
        for eid in [k for k in self._endpoints if k not in live]:
            self._endpoints.pop(eid).close()
        return found

    @staticmethod
    def _default_id(enum, flow: int) -> str:
        try:
            return enum.GetDefaultAudioEndpoint(flow, E_CONSOLE).GetId()
        except Exception:  # no device of that kind
            return ""

    def _snapshot(self, enum) -> Snapshot:
        global SESSION_METERS, ENDPOINTS
        from pycaw.api.audiopolicy import IAudioSessionControl2

        snap = Snapshot(default_sink=self._default_id(enum, E_RENDER),
                        default_source=self._default_id(enum, E_CAPTURE))
        self._default_sink = snap.default_sink
        sessions: dict[str, _Session] = {}
        by_index: dict[int, _Session] = {}
        for ep in self._endpoint_list(enum):
            index = self._dev_ids.get(ep.id)
            dev = make_device(index, ep.id, ep.name, ep.channel_volumes(), bool(ep.volume.GetMute()),
                              ep.flow == E_RENDER)
            (snap.sinks if ep.flow == E_RENDER else snap.sources).append(dev)
            if ep.manager is None:
                continue
            sess_enum = ep.manager.GetSessionEnumerator()
            for j in range(sess_enum.GetCount()):
                try:
                    ctl2 = sess_enum.GetSession(j).QueryInterface(IAudioSessionControl2)
                    state = int(ctl2.GetState())
                    if state == SESSION_EXPIRED:
                        continue
                    iid = ctl2.GetSessionInstanceIdentifier()
                    s = self._sessions.get(iid) or _Session(ctl2)
                    info = s.info(iid, state)
                except Exception as e:
                    log.debug("Skipping audio session: %s", e)
                    continue
                sessions[iid] = s
                stream_index = self._stream_ids.get(iid)
                by_index[stream_index] = s
                snap.streams.append(make_stream(info, stream_index, index))
        self._sessions, self._by_index = sessions, by_index
        self._stream_ids.retain(sessions)
        self._dev_ids.retain(self._endpoints)
        SESSION_METERS = {i: s.meter for i, s in by_index.items() if s.meter is not None}
        ENDPOINTS = {ep.id: (ep.dev, ep.flow, ep.meter) for ep in self._endpoints.values()}
        return snap

    def _session_loop(self):
        import comtypes
        from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
        from pycaw.constants import CLSID_MMDeviceEnumerator

        enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator,
                                         comtypes.CLSCTX_INPROC_SERVER)
        device_events_cls, self._session_events_cls = _callback_classes(self._wake, self._mark_devices)
        device_events = device_events_cls()
        enum.RegisterEndpointNotificationCallback(device_events)
        self._devices_dirty = True
        self._on_status("Windows audio connected", True)
        try:
            last_snap: Snapshot | None = None
            last = 0.0
            pending = True  # something happened: snapshot soon (rate-limited), else poll
            while not self._stop.is_set():
                self._drain()
                now = time.monotonic()
                due = last + (SNAPSHOT_MIN_INTERVAL if pending else POLL_INTERVAL)
                if now >= due:
                    snap = self._snapshot(enum)
                    last, pending = time.monotonic(), False
                    if snap != last_snap:
                        last_snap = snap
                        self._on_snapshot(snap)
                    due = last + POLL_INTERVAL
                if self._wake_event.wait(max(0.005, due - time.monotonic())):
                    self._wake_event.clear()
                    pending = True
            self._drain()  # apply last commands (e.g. un-solo) before exiting
        finally:
            try:
                enum.UnregisterEndpointNotificationCallback(device_events)
            except Exception:
                pass
            for ep in self._endpoints.values():
                ep.close()

    def _run(self):
        import comtypes

        # MTA, so the COM objects can also be used from the meter thread. Never uninitialised:
        # comtypes releases interface pointers when they are garbage-collected, possibly later.
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        while not self._stop.is_set():
            try:
                self._session_loop()
            except Exception as e:
                log.warning("Audio backend error: %s", e)
                self._on_status(f"Windows audio unavailable: {e}", False)
                self._endpoints, self._sessions, self._by_index = {}, {}, {}
                self._devices_dirty = True
                self._stop.wait(2.0)
