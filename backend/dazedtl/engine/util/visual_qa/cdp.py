"""Stdlib-only loopback Chrome DevTools Protocol client for NW.js / Electron / TyranoScript."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

_INSPECT_JS = r"""
(() => {
  const sw = window.innerWidth || document.documentElement.clientWidth || 0;
  const sh = window.innerHeight || document.documentElement.clientHeight || 0;
  const out = [];
  const walker = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_ELEMENT);
  let node;
  while ((node = walker.nextNode())) {
    const style = window.getComputedStyle(node);
    if (!style || style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') continue;
    let directText = '';
    for (const child of node.childNodes) {
      if (child.nodeType === Node.TEXT_NODE) directText += child.textContent;
    }
    const text = directText.trim();
    if (!text) continue;
    const rect = node.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) continue;
    out.push({
      box: node.id || node.className || node.tagName.toLowerCase(),
      text: text.slice(0, 300),
      x: Math.round(rect.left),
      y: Math.round(rect.top),
      width: Math.round(rect.width),
      height: Math.round(rect.height),
      scrollWidth: Math.round(node.scrollWidth || rect.width),
      scrollHeight: Math.round(node.scrollHeight || rect.height),
      clientWidth: Math.round(node.clientWidth || rect.width),
      clientHeight: Math.round(node.clientHeight || rect.height),
      screen_width: sw,
      screen_height: sh
    });
  }
  return out;
})()
"""


def allocate_loopback_port() -> int:
    """Bind an ephemeral loopback port on 127.0.0.1 and return its number."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _tsv_escape(value: Any) -> str:
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace("\t", "\\t")
        .replace("\r", "")
        .replace("\n", "\\n")
    )


class CdpClient:
    """Minimal RFC 6455 WebSocket + HTTP ``/json`` CDP client over loopback."""

    def __init__(self, port: int, timeout: float = 5.0) -> None:
        self.port = port
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._msg_id = 0
        self.labels: list[dict[str, Any]] = []
        self.boxes: dict[str, dict[str, Any]] = {}

    def connect(self, wait_seconds: float = 15.0) -> bool:
        deadline = time.monotonic() + wait_seconds
        ws_url = ""
        while time.monotonic() < deadline:
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{self.port}/json")
                with urllib.request.urlopen(req, timeout=1.5) as resp:  # noqa: S310 - loopback 127.0.0.1 only
                    targets = json.loads(resp.read().decode("utf-8"))
                page = next((t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")), None)
                if page is None and targets:
                    page = next((t for t in targets if t.get("webSocketDebuggerUrl")), None)
                if page:
                    ws_url = str(page["webSocketDebuggerUrl"])
                    break
            except (OSError, urllib.error.URLError, ValueError):
                time.sleep(0.25)
        if not ws_url:
            return False

        # Parse ws://127.0.0.1:<port><path>
        without_scheme = ws_url.split("://", 1)[1]
        host_port, _, path = without_scheme.partition("/")
        path = "/" + path
        host, _, port_str = host_port.partition(":")
        sock = socket.create_connection((host, int(port_str or self.port)), timeout=self.timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        handshake = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host_port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(handshake.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                sock.close()
                return False
            buf += chunk
        header = buf.split(b"\r\n\r\n", 1)[0].decode("latin-1")
        expected_accept = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
        if "101" not in header.splitlines()[0] or expected_accept not in header:
            sock.close()
            return False
        self._sock = sock
        return True

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _send_frame(self, text: str) -> None:
        assert self._sock is not None
        payload = text.encode("utf-8")
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x81])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def _recv_exact(self, n: int) -> bytes:
        assert self._sock is not None
        chunks = bytearray()
        while len(chunks) < n:
            part = self._sock.recv(n - len(chunks))
            if not part:
                raise ConnectionError("CDP WebSocket closed")
            chunks.extend(part)
        return bytes(chunks)

    def _recv_frame(self) -> str:
        first, second = self._recv_exact(2)
        length = second & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(8))[0]
        if second & 0x80:
            mask = self._recv_exact(4)
            data = self._recv_exact(length)
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        else:
            payload = self._recv_exact(length)
        if (first & 0x0F) == 0x8:
            raise ConnectionError("CDP WebSocket closed by peer")
        return payload.decode("utf-8", errors="replace")

    def evaluate(self, expression: str) -> Any:
        if self._sock is None:
            return None
        self._msg_id += 1
        cid = self._msg_id
        self._send_frame(
            json.dumps(
                {
                    "id": cid,
                    "method": "Runtime.evaluate",
                    "params": {"expression": expression, "returnByValue": True},
                }
            )
        )
        while True:
            msg = json.loads(self._recv_frame())
            if msg.get("id") == cid:
                return msg.get("result", {}).get("result", {}).get("value")

    def collect_screen(self, screen_id: str) -> list[dict[str, Any]]:
        rows = self.evaluate(_INSPECT_JS)
        if not isinstance(rows, list):
            return []
        for row in rows:
            if not isinstance(row, dict):
                continue
            self.labels.append({"screen": screen_id, **row})
            bname = str(row.get("box") or "dom")
            self.boxes.setdefault(
                bname,
                {
                    "box": bname,
                    "font": "DOM",
                    "scale": "1",
                    "width": row.get("clientWidth", row.get("width", 0)),
                    "rows": 1,
                    "line": row.get("text", ""),
                    "line_width": row.get("scrollWidth", row.get("width", 0)),
                    "pictured": "yes",
                    "why": "",
                },
            )
        return rows

    def write_tsv(self, output_dir: Path) -> None:
        output_dir.mkdir(parents=True, exist_ok=True)
        labels_cols = ("screen", "box", "text", "x", "y", "width", "height", "screen_width", "screen_height")
        lines = ["\t".join(labels_cols)]
        for row in self.labels:
            lines.append("\t".join(_tsv_escape(row.get(c, "")) for c in labels_cols))
        (output_dir / "labels.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8")

        boxes_cols = ("box", "font", "scale", "width", "rows", "line", "line_width", "pictured", "why")
        blines = ["\t".join(boxes_cols)]
        for row in self.boxes.values():
            blines.append("\t".join(_tsv_escape(row.get(c, "")) for c in boxes_cols))
        (output_dir / "boxes.tsv").write_text("\n".join(blines) + "\n", encoding="utf-8")
