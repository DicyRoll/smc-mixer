# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Level-meter worker process.

Keeps one persistent PEAK_DETECT record stream per target, like pavucontrol does,
using pulsectl's libpulse ctypes bindings.

Why not pulsectl.Pulse.get_peak_sample(): it creates a stream per call and lets the
ctypes read callback be garbage-collected right after disconnecting, while libpulse can
still invoke it -> segfault; the stream churn also ends in BADSTATE errors after a few
hundred samples. Here callbacks are cleared before disconnecting and kept alive afterwards.
It still runs in its own process, so any native crash only kills this worker.

Protocol (JSON lines):
  stdin : [[key, source_name, stream_index_or_null], ...]   (replaces the target list)
  stdout: [[key, peak], ...]                                (about 10 lines per second)
Exits when stdin closes (i.e. when the parent goes away).
"""

from __future__ import annotations

import collections
import ctypes
import json
import os
import sys
import threading
import time

import pulsectl
from pulsectl import _pulsectl as c

POLL_SECONDS = 0.1
RETRY_SECONDS = 5.0
STATE_FAILED, STATE_TERMINATED = 3, 4
FLAGS = c.PA_STREAM_DONT_MOVE | c.PA_STREAM_PEAK_DETECT | c.PA_STREAM_ADJUST_LATENCY
# Output monitors must not keep idle outputs awake. Inputs (microphones) are suspended
# whenever no app records, so their meter streams do keep them awake, otherwise there
# would be nothing to measure. KDE treats these pavucontrol-tagged streams as "virtual",
# so they don't trigger the microphone-in-use indicator.
MONITOR_FLAGS = FLAGS | c.PA_STREAM_DONT_INHIBIT_AUTO_SUSPEND

_libpulse = ctypes.CDLL("libpulse.so.0")
_stream_get_state = _libpulse.pa_stream_get_state
_stream_get_state.argtypes = [ctypes.POINTER(c.PA_STREAM)]
_stream_get_state.restype = ctypes.c_int

_targets: list = []
_lock = threading.Lock()


def _read_stdin():
    global _targets
    for line in sys.stdin:
        try:
            new = json.loads(line)
        except ValueError:
            continue
        with _lock:
            _targets = new
    os._exit(0)


class PeakStreams:
    def __init__(self, pulse: pulsectl.Pulse):
        self.pulse = pulse
        self.streams: dict[tuple, list] = {}   # (source, idx) -> [stream, callback, [peak]]
        self.retry_at: dict[tuple, float] = {}
        self.retired = collections.deque(maxlen=1024)  # callbacks kept alive after close

    def _open(self, source: str, idx: int | None) -> list:
        holder = [0.0]
        proplist = c.pa.proplist_from_string("application.id=org.PulseAudio.pavucontrol")
        spec = c.PA_SAMPLE_SPEC(format=c.PA_SAMPLE_FLOAT32NE, rate=25, channels=1)
        stream = c.pa.stream_new_with_proplist(self.pulse._ctx, "smc-mixer peak", c.byref(spec), None, proplist)
        c.pa.proplist_free(proplist)

        def on_read(s, nbytes, _userdata):
            buf, size = c.c_void_p(), c.c_int(nbytes)
            c.pa.stream_peek(s, buf, c.byref(size))
            try:
                if buf and size.value >= 4:
                    floats = c.cast(buf, c.POINTER(c.c_float))
                    peak = max(abs(floats[i]) for i in range(size.value // 4))
                    holder[0] = max(holder[0], peak)
            finally:
                if size.value:
                    c.pa.stream_drop(s)

        callback = c.PA_STREAM_REQUEST_CB_T(on_read)
        if idx is not None:
            c.pa.stream_set_monitor_stream(stream, idx)
        c.pa.stream_set_read_callback(stream, callback, None)
        try:
            is_input = idx is None and not source.endswith(".monitor")
            c.pa.stream_connect_record(stream, source.encode(), c.PA_BUFFER_ATTR(fragsize=4, maxlength=2**32 - 1),
                                       FLAGS if is_input else MONITOR_FLAGS)
        except c.pa.CallError:
            c.pa.stream_set_read_callback(stream, c.PA_STREAM_REQUEST_CB_T(), None)
            c.pa.stream_unref(stream)
            self.retired.append(callback)
            raise
        return [stream, callback, holder]

    def _close(self, entry: list):
        stream, callback, _ = entry
        c.pa.stream_set_read_callback(stream, c.PA_STREAM_REQUEST_CB_T(), None)  # NULL: no more calls
        try:
            c.pa.stream_disconnect(stream)
        except c.pa.CallError:
            pass
        c.pa.stream_unref(stream)
        self.retired.append(callback)

    def sync(self, wanted: set[tuple]):
        now = time.monotonic()
        for key in list(self.streams):
            entry = self.streams[key]
            dead = _stream_get_state(entry[0]) in (STATE_FAILED, STATE_TERMINATED)
            if key not in wanted or dead:
                self._close(self.streams.pop(key))
                if dead:
                    self.retry_at[key] = now + RETRY_SECONDS
        for key in wanted:
            if key in self.streams or self.retry_at.get(key, 0) > now:
                continue
            try:
                self.streams[key] = self._open(*key)
            except c.pa.CallError as e:
                print(f"meter worker: cannot monitor {key}: {e}", file=sys.stderr, flush=True)
                self.retry_at[key] = now + RETRY_SECONDS

    def take(self) -> dict[tuple, float]:
        out = {}
        for key, (_s, _cb, holder) in self.streams.items():
            out[key] = min(1.0, holder[0])
            holder[0] = 0.0
        return out

    def close_all(self):
        for key in list(self.streams):
            self._close(self.streams.pop(key))


def main():
    threading.Thread(target=_read_stdin, daemon=True).start()
    while True:
        try:
            with pulsectl.Pulse("smc-mixer-meter") as pulse:
                peaks = PeakStreams(pulse)
                try:
                    while True:
                        with _lock:
                            targets = list(_targets)
                        peaks.sync({(src, idx) for _key, src, idx in targets})
                        pulse._pulse_poll(POLL_SECONDS)
                        values = peaks.take()
                        out: dict[str, float] = {}
                        for key, src, idx in targets:
                            k = json.dumps(key)
                            out[k] = max(out.get(k, 0.0), values.get((src, idx), 0.0))
                        print(json.dumps([[json.loads(k), v] for k, v in out.items()]), flush=True)
                finally:
                    peaks.close_all()
        except Exception as e:
            print(f"meter worker: {e}", file=sys.stderr, flush=True)
            time.sleep(1.0)


if __name__ == "__main__":
    main()
