"""Tiny localhost JSON-line protocol between the Stop hook and the assistant."""

from __future__ import annotations

import json
import socket


def send(host: str, port: int, token: str, action: str, timeout: float = 3.0, **payload) -> dict | None:
    """Send a request to a running assistant. Returns None if none is listening."""
    message = json.dumps({"token": token, "action": action, **payload}, ensure_ascii=False) + "\n"
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.sendall(message.encode("utf-8"))
            sock.shutdown(socket.SHUT_WR)
            data = b""
            while chunk := sock.recv(65536):
                data += chunk
    except OSError:
        return None
    try:
        return json.loads(data.decode("utf-8") or "null")
    except json.JSONDecodeError:
        return None
