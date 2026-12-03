# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 SMC Mixer Control contributors
"""Entry point: single-instance guard, logging, Qt application."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys

from PyQt6.QtCore import QTimer
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication

from . import __version__
from . import config as cfgmod

SOCKET_NAME = f"smc-mixer-control-{os.getuid()}"


def _already_running() -> bool:
    sock = QLocalSocket()
    sock.connectToServer(SOCKET_NAME)
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.waitForBytesWritten(300)
        sock.disconnectFromServer()
        return True
    return False


def main() -> int:
    ap = argparse.ArgumentParser(prog="smc-mixer", description="M-Vave SMC-Mixer control for PipeWire")
    ap.add_argument("--hidden", action="store_true", help="start minimised to the tray")
    ap.add_argument("--debug", action="store_true", help="verbose logging")
    ap.add_argument("--version", action="version", version=__version__)
    args = ap.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    app = QApplication(sys.argv)
    app.setApplicationName("SMC Mixer Control")
    app.setDesktopFileName("smc-mixer")
    app.setQuitOnLastWindowClosed(False)

    if _already_running():
        logging.info("Already running; asked the existing instance to show itself")
        return 0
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

    def on_connection():
        conn = server.nextPendingConnection()
        if conn:
            conn.readyRead.connect(lambda: (conn.readAll(), win.show_and_raise()))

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
