# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Windows media control: system media sessions (GlobalSystemMediaTransportControls) via winrt.

All winrt calls run on one background thread with its own asyncio loop (winrt is only
imported there). media_action() controls the current session; PlaybackFollower reports
whether any session is playing (polled, which also covers players that come and go).
Without winrt, or with no media session, the media keys are simulated instead.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import ctypes
import logging
import threading
from typing import Callable

log = logging.getLogger(__name__)

POLL_SECONDS = 0.5
# config.MEDIA_ARGS -> (session method, virtual key for the fallback)
ACTIONS = {
    "play-pause": ("try_toggle_play_pause_async", 0xB3),  # VK_MEDIA_PLAY_PAUSE
    "next": ("try_skip_next_async", 0xB0),                # VK_MEDIA_NEXT_TRACK
    "previous": ("try_skip_previous_async", 0xB1),        # VK_MEDIA_PREV_TRACK
    "stop": ("try_stop_async", 0xB2),                     # VK_MEDIA_STOP
    "play": ("try_play_async", 0xB3),
    "pause": ("try_pause_async", 0xB3),
}
PLAYING = 4  # GlobalSystemMediaTransportControlsSessionPlaybackStatus.PLAYING


def press_media_key(vk: int):
    KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x1, 0x2
    user32 = ctypes.windll.user32
    user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY, 0)
    user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)


class _WinrtThread:
    """One asyncio loop on a daemon thread, shared by media_action and PlaybackFollower."""

    def __init__(self):
        self.loop: asyncio.AbstractEventLoop | None = None
        self.manager = None
        self.available = True
        self._ready = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def ensure(self) -> bool:
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="winrt-media", daemon=True)
                self._thread.start()
        self._ready.wait(5)
        return self.loop is not None

    def submit(self, coro) -> concurrent.futures.Future | None:
        if not self.ensure():
            coro.close()
            return None
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def _run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self.loop = loop
        self._ready.set()
        loop.run_forever()

    async def get_manager(self):
        if self.manager is None and self.available:
            try:
                from winrt.windows.media.control import (
                    GlobalSystemMediaTransportControlsSessionManager as Manager,
                )

                self.manager = await Manager.request_async()
            except Exception as e:
                log.warning("Media sessions unavailable (%s); using media keys", e)
                self.available = False
        return self.manager


_winrt = _WinrtThread()


async def _do_action(action: str):
    method, vk = ACTIONS.get(action, ACTIONS["play-pause"])
    manager = await _winrt.get_manager()
    session = manager.get_current_session() if manager is not None else None
    if session is None:
        press_media_key(vk)
        return
    try:
        await getattr(session, method)()
    except Exception as e:
        log.debug("Media session %s failed (%s); using media keys", action, e)
        press_media_key(vk)


def media_action(action: str):
    if _winrt.submit(_do_action(action)) is None:
        press_media_key(ACTIONS.get(action, ACTIONS["play-pause"])[1])


def any_playing(sessions) -> bool:
    for s in sessions:
        try:
            if int(s.get_playback_info().playback_status) == PLAYING:
                return True
        except Exception:
            continue
    return False


class PlaybackFollower:
    """Reports whether any media session is playing (for the play LED)."""

    def __init__(self, on_change: Callable[[bool], None]):
        self._on_change = on_change
        self._stop = threading.Event()
        self._future = None
        self.playing = False

    def start(self):
        self._future = _winrt.submit(self._follow())

    def stop(self):
        self._stop.set()

    async def _follow(self):
        manager = await _winrt.get_manager()
        if manager is None:
            return
        while not self._stop.is_set():
            try:
                playing = any_playing(manager.get_sessions())
            except Exception as e:
                log.debug("Media sessions: %s", e)
                playing = False
            if playing != self.playing:
                self.playing = playing
                self._on_change(playing)
            await asyncio.sleep(POLL_SECONDS)
