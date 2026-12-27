from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import fcntl
import logging
import os
from pathlib import Path
import time
from typing import IO

from PyQt6.QtNetwork import QLocalServer, QLocalSocket

logger = logging.getLogger(__name__)

_ACTIVE_LOCK_PATHS: set[Path] = set()


@dataclass
class SingleInstanceGuard:
    """Holds the listening local socket and open lock file for the active tray process."""

    server: QLocalServer
    lock_file: IO[str]
    socket_name: str
    lock_path: Path


def runtime_dir() -> Path:
    """Return the per-user runtime directory for locks and sockets."""
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        return Path(xdg)
    uid = os.geteuid() if hasattr(os, "geteuid") else 0
    return Path(f"/tmp/proton-tray-{uid}")


def instance_identifiers(instance_key: str | None = None) -> tuple[str, Path]:
    """Return `(socket_name, lock_path)` scoped to the current user or an explicit key."""
    uid = os.geteuid() if hasattr(os, "geteuid") else 0
    key = instance_key or str(uid)
    socket_name = f"proton-tray-{key}"
    lock_path = runtime_dir() / f"proton-tray-{key}.lock"
    return socket_name, lock_path


def _acquire_flock_with_timeout(
    fd: int,
    timeout_s: float = 5.0,
    poll_s: float = 0.02,
) -> bool:
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(poll_s)


def acquire_single_instance(
    timeout_ms: int = 1000,
    peer_message: bytes = b"raise\n",
    instance_key: str | None = None,
    lock_timeout_s: float = 5.0,
) -> SingleInstanceGuard | None:
    """Atomically acquire single-instance ownership; notify running tray if present."""
    socket_name, lock_path = instance_identifiers(instance_key=instance_key)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    resolved_lock = lock_path.resolve()

    if resolved_lock in _ACTIVE_LOCK_PATHS:
        probe = QLocalSocket()
        probe.connectToServer(socket_name)
        if probe.waitForConnected(timeout_ms):
            if peer_message:
                probe.write(peer_message)
                probe.flush()
                probe.waitForBytesWritten(timeout_ms)
            probe.disconnectFromServer()
        return None

    lock_file = open(lock_path, "a+", encoding="utf-8")
    if not _acquire_flock_with_timeout(lock_file.fileno(), timeout_s=lock_timeout_s):
        lock_file.close()
        raise TimeoutError(f"Timed out waiting for single-instance lock: {lock_path}")

    owns_lock = False
    try:
        probe = QLocalSocket()
        probe.connectToServer(socket_name)
        if probe.waitForConnected(timeout_ms):
            if peer_message:
                probe.write(peer_message)
                probe.flush()
                probe.waitForBytesWritten(timeout_ms)
            probe.disconnectFromServer()
            return None

        socket_path = Path(f"/tmp/{socket_name}")
        probe_err = probe.error()
        if socket_path.exists() and probe_err == QLocalSocket.LocalSocketError.SocketAccessError:
            logger.warning(
                "Socket %s exists with permission error (%s); refusing duplicate launch.",
                socket_path,
                probe.errorString(),
            )
            return None

        if socket_path.exists() and not socket_path.is_socket():
            socket_path.unlink()
        QLocalServer.removeServer(socket_name)

        server = QLocalServer()
        if not server.listen(socket_name):
            logger.error(
                "QLocalServer failed to listen on %s: %s",
                socket_name,
                server.errorString(),
            )
            return None

        owns_lock = True
        _ACTIVE_LOCK_PATHS.add(resolved_lock)
        return SingleInstanceGuard(
            server=server,
            lock_file=lock_file,
            socket_name=socket_name,
            lock_path=lock_path,
        )
    finally:
        if not owns_lock:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            finally:
                lock_file.close()


def release_single_instance(guard: SingleInstanceGuard | None) -> None:
    """Close the local server, unlink its socket, and release the file lock."""
    if guard is None:
        return
    _ACTIVE_LOCK_PATHS.discard(guard.lock_path.resolve())
    guard.server.close()
    QLocalServer.removeServer(guard.socket_name)
    try:
        if not guard.lock_file.closed:
            fcntl.flock(guard.lock_file.fileno(), fcntl.LOCK_UN)
    finally:
        if not guard.lock_file.closed:
            guard.lock_file.close()

def attach_peer_handler(
    guard: SingleInstanceGuard,
    on_command: Callable[[str], None],
) -> None:
    """Attach a Qt slot to handle incoming peer commands on the guard's server."""

    def _on_new_connection() -> None:
        conn = guard.server.nextPendingConnection()
        if conn is None:
            return

        def _on_ready_read(socket: QLocalSocket = conn) -> None:
            payload = bytes(socket.readAll()).decode("utf-8", errors="ignore").strip()
            socket.deleteLater()
            if payload:
                on_command(payload)

        conn.readyRead.connect(_on_ready_read)

    guard.server.newConnection.connect(_on_new_connection)