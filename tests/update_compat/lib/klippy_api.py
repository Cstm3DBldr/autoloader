"""Minimal client for Klipper's API socket (klippy.py -a <uds>).

Messages are JSON terminated by 0x03. Notifications (gcode output we subscribe
to) arrive interleaved with responses, so every read sorts them.
"""
import json
import socket
import time


class KlippyAPI:
    def __init__(self, path, timeout=60.):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.connect(path)
                break
            except OSError as e:
                last = e
                self.sock.close()
                time.sleep(0.25)
        else:
            raise RuntimeError("API socket %s never came up: %s" % (path, last))
        self.buf = b""
        self.next_id = 1
        self.output = []          # gcode responses, in order

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def _read_messages(self, timeout):
        self.sock.settimeout(timeout)
        try:
            data = self.sock.recv(65536)
        except socket.timeout:
            return []
        if not data:
            raise RuntimeError("API socket closed")
        self.buf += data
        msgs = []
        while b"\x03" in self.buf:
            raw, self.buf = self.buf.split(b"\x03", 1)
            if raw:
                msgs.append(json.loads(raw))
        return msgs

    def call(self, method, params=None, timeout=60.):
        """Return ('ok', result) | ('error', message) | ('timeout', None)."""
        mid = self.next_id
        self.next_id += 1
        req = {"id": mid, "method": method, "params": params or {}}
        self.sock.sendall(json.dumps(req).encode() + b"\x03")
        deadline = time.time() + timeout
        while time.time() < deadline:
            for m in self._read_messages(min(1., max(0.05, deadline - time.time()))):
                if m.get("key") == "sa_test_output":
                    self.output.append(m.get("params", {}).get("response", ""))
                    continue
                if m.get("id") != mid:
                    continue
                if "error" in m:
                    err = m["error"]
                    return "error", err.get("message", str(err))
                return "ok", m.get("result")
        return "timeout", None

    def drain(self, seconds):
        deadline = time.time() + seconds
        while time.time() < deadline:
            for m in self._read_messages(0.2):
                if m.get("key") == "sa_test_output":
                    self.output.append(m.get("params", {}).get("response", ""))

    def subscribe_output(self):
        return self.call("gcode/subscribe_output",
                         {"response_template": {"key": "sa_test_output"}})

    def gcode(self, script, timeout=60.):
        return self.call("gcode/script", {"script": script}, timeout)

    def query(self, objects, timeout=10.):
        st, res = self.call("objects/query", {"objects": objects}, timeout)
        return (res or {}).get("status", {}) if st == "ok" else {}

    def info(self, timeout=10.):
        st, res = self.call("info", {}, timeout)
        return res if st == "ok" else {}
