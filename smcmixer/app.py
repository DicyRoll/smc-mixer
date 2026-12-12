# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Entry point: single-instance guard, logging, Qt application."""

from __future__ import annotations

import argparse
import importlib
import logging
import os
import signal
import sys

from PyQt6.QtCore import QTimer
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication

from . import __version__, osplatform
from . import config as cfgmod

SOCKET_NAME = osplatform.instance_name()

# Everything --check imports: the platform backends and the GUI (catches files missing from a frozen build).
CHECK_MODULES = ["smcmixer.audio", "smcmixer.meter", "smcmixer.focus", "smcmixer.media", "smcmixer.midi",
                 "smcmixer.engine", "smcmixer.gui"]


def _send_to_running(command: bytes) -> bool:
    """Send b"show" or b"quit" to a running instance; False if none runs."""
    sock = QLocalSocket()
    sock.connectToServer(SOCKET_NAME)
    if sock.waitForConnected(300):
        sock.write(command)
        sock.waitForBytesWritten(300)
        sock.disconnectFromServer()
        return True
    return False


def check() -> int:
    """Import every backend and exit 0 (smoke test for the frozen Windows exe, which has no stdout)."""
    failed = []
    for name in CHECK_MODULES:
        try:
            importlib.import_module(name)
        except Exception:
            logging.exception("--check: cannot import %s", name)
            failed.append(name)
    if sys.platform == "win32":  # optional parts, loaded lazily at run time
        for name in ("smcmixer.win_policy", "winrt.windows.media.control", "rtmidi"):
            try:
                importlib.import_module(name)
            except Exception:
                logging.exception("--check: cannot import %s", name)
                failed.append(name)
    logging.info("--check: %s", f"FAILED: {', '.join(failed)}" if failed else "all modules import")
    return 1 if failed else 0


def main() -> int:
    console = sys.stderr is not None
    for stream in ("stdout", "stderr"):  # windowed Windows exe: none; keep argparse/print working
        if getattr(sys, stream) is None:
            setattr(sys, stream, open(os.devnull, "w"))
    ap = argparse.ArgumentParser(prog="smc-mixer", description="Per-app volume control with the M-Vave SMC-Mixer")
    ap.add_argument("--hidden", action="store_true", help="start minimised to the tray")
    ap.add_argument("--debug", action="store_true", help="verbose logging")
    ap.add_argument("--version", action="version", version=__version__)
    ap.add_argument("--check", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--quit", action="store_true", help="ask a running instance to quit (used by the installer)")
    args = ap.parse_args()

    osplatform.setup_logging(args.debug, console)
    if args.check:
        return check()

    app = QApplication(sys.argv)
    app.setApplicationName("SMC Mixer Control")
    app.setDesktopFileName("smc-mixer")
    app.setQuitOnLastWindowClosed(False)

    if args.quit:
        sent = _send_to_running(b"quit")
        logging.info("Asked the running instance to quit" if sent else "Not running")
        return 0
    if _send_to_running(b"show"):
        logging.info("Already running; asked the existing instance to show itself")
        return 0
    osplatform.init_process()  # Windows: mutex for the installer, taskbar identity
    QLocalServer.removeServer(SOCKET_NAME)
    server = QLocalServer()
    server.listen(SOCKET_NAME)

    from .engine import Engine
    from .gui import MainWindow

    cfg, first_run = cfgmod.load()
    if first_run:
        cfgmod.save(cfg)
    engine = Engine(cfg)
    win = MainWindow(engine)

    def on_command(conn):
        if b"quit" in bytes(conn.readAll()):
            logging.info("Quit requested by another process")
            win.quit()
        else:
            win.show_and_raise()

    def on_connection():
        conn = server.nextPendingConnection()
        if conn:
            conn.readyRead.connect(lambda: on_command(conn))

    server.newConnection.connect(on_connection)
    app.aboutToQuit.connect(engine.shutdown)

    # Let Ctrl+C / SIGTERM quit cleanly (LEDs off, config saved).
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    signal.signal(signal.SIGTERM, lambda *_: app.quit())
    tick = QTimer()
    tick.start(250)
    tick.timeout.connect(lambda: None)

    engine.start()
    if not (args.hidden or cfg["settings"].get("start_hidden")) or win.tray is None:
        win.show()
    return app.exec()
