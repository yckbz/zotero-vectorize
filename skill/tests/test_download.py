"""Model downloads: a transfer cut short must fail over to the next host instead of passing as complete."""

from __future__ import annotations

import socket
import tempfile
import threading
import unittest
from pathlib import Path

import _support  # noqa: F401 - makes zvlib importable

from zvlib.embedding import _download_first


def serve_once(body: bytes, declared_length: int) -> str:
    """A one-request HTTP server that declares ``declared_length`` bytes and sends ``body``."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def answer() -> None:
        connection, _ = server.accept()
        connection.recv(65536)
        connection.sendall(f"HTTP/1.1 200 OK\r\nContent-Length: {declared_length}\r\n\r\n".encode() + body)
        connection.close()
        server.close()

    threading.Thread(target=answer, daemon=True).start()
    return f"http://127.0.0.1:{server.getsockname()[1]}/model.onnx"


class DownloadTest(unittest.TestCase):
    def test_truncated_transfer_falls_back_to_the_next_host(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "model.onnx"
            truncated = serve_once(b"x" * 17, 5_000_000)
            complete = serve_once(b"y" * 32, 32)
            messages: list[str] = []
            used = _download_first([truncated, complete], destination, "model", messages.append)
            self.assertEqual(used, complete)
            self.assertEqual(destination.read_bytes(), b"y" * 32)
            self.assertTrue(any("Incomplete download" in message for message in messages))


if __name__ == "__main__":
    unittest.main()
