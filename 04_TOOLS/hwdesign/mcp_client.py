"""A small Model Context Protocol client over a child process's stdio.

It lets a script call the tools of any MCP server that runs as a local
command, with nothing but the standard library. Messages are JSON-RPC 2.0,
one per line. Only what a tool-calling script needs is implemented:
``initialize``, ``tools/list`` and ``tools/call``.
"""

from __future__ import annotations

import json
import queue
import subprocess
import threading
from collections import deque
from typing import Any, Dict, List, Optional, Sequence

PROTOCOL_VERSION = "2025-06-18"
CLIENT_NAME = "hwdesign"


class McpError(RuntimeError):
    """An MCP request failed, timed out, or the server went away."""


def parse_tool_result(result: Dict[str, Any]) -> Dict[str, Any]:
    """Reduce a ``tools/call`` result to its text and, where it is JSON, its data.

    A server may return one JSON document, or a list as one JSON document per
    content item; both come back as ``data``.
    """
    texts = [item.get("text", "") for item in result.get("content", []) if item.get("type") == "text"]
    joined = "\n".join(texts)
    data = None
    try:
        data = json.loads(joined)
    except ValueError:
        parsed = []
        for text in texts:
            for line in text.splitlines():
                if not line.strip():
                    continue
                try:
                    parsed.append(json.loads(line))
                except ValueError:
                    parsed = None
                    break
            if parsed is None:
                break
        data = parsed if parsed else None
    if data is None and isinstance(result.get("structuredContent"), dict):
        structured = result["structuredContent"]
        data = structured.get("result", structured) if set(structured) == {"result"} else structured
    return {"is_error": bool(result.get("isError")), "text": joined, "data": data}


class McpStdioClient:
    """A running MCP server process and the conversation with it."""

    def __init__(self, command: Sequence[str], env: Optional[Dict[str, str]] = None, cwd: Optional[str] = None) -> None:
        self.command = list(command)
        self.env = env
        self.cwd = cwd
        self.process: Optional[subprocess.Popen] = None
        self.server: Dict[str, Any] = {}
        self.notifications: deque = deque(maxlen=200)
        self.stderr_lines: deque = deque(maxlen=400)
        self._next_id = 0
        self._pending: Dict[int, "queue.Queue"] = {}
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()

    # --------------------------------------------------------------- lifecycle

    def start(self, timeout: float = 90.0) -> Dict[str, Any]:
        """Start the server and complete the MCP handshake."""
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self.process = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=self.env,
                cwd=self.cwd,
                creationflags=flags,
            )
        except OSError as error:
            raise McpError(f"could not start {self.command[0]!r}: {error}") from error
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()
        self.server = self.request(
            "initialize",
            {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": {"name": CLIENT_NAME, "version": "1"}},
            timeout=timeout,
        )
        self.notify("notifications/initialized")
        return self.server

    def close(self, timeout: float = 10.0) -> None:
        """Close the server's input and wait for it to exit; stop it if it does not."""
        process, self.process = self.process, None
        if process is None:
            return
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        for stream in (process.stdout, process.stderr):
            try:
                stream.close()
            except OSError:
                pass

    def __enter__(self) -> "McpStdioClient":
        self.start()
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def alive(self) -> bool:
        return self.process is not None and self.process.poll() is None

    # --------------------------------------------------------------- transport

    def _send(self, message: Dict[str, Any]) -> None:
        data = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        with self._write_lock:
            if not self.alive():
                raise McpError("the MCP server process is not running")
            try:
                self.process.stdin.write(data)
                self.process.stdin.flush()
            except OSError as error:
                raise McpError(f"the MCP server closed its input: {error}") from error

    def _read_stdout(self) -> None:
        process = self.process
        for raw in iter(process.stdout.readline, b""):
            line = raw.strip()
            if not line:
                continue
            try:
                message = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self.stderr_lines.append("not JSON on stdout: " + line[:200].decode("utf-8", "replace"))
                continue
            if not isinstance(message, dict):
                continue
            if "method" in message and "id" in message:
                self._answer_server_request(message)
            elif "id" in message:
                with self._lock:
                    waiter = self._pending.pop(message["id"], None)
                if waiter is not None:
                    waiter.put(message)
            else:
                self.notifications.append(message)
        # The server has gone: nobody will answer what is still waiting.
        with self._lock:
            waiters = list(self._pending.values())
            self._pending.clear()
        for waiter in waiters:
            waiter.put(None)

    def _read_stderr(self) -> None:
        process = self.process
        for raw in iter(process.stderr.readline, b""):
            self.stderr_lines.append(raw.decode("utf-8", "replace").rstrip())

    def _answer_server_request(self, message: Dict[str, Any]) -> None:
        method = message.get("method")
        reply: Dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
        if method == "ping":
            reply["result"] = {}
        elif method == "roots/list":
            reply["result"] = {"roots": []}
        else:
            reply["error"] = {"code": -32601, "message": f"not supported by this client: {method}"}
        try:
            self._send(reply)
        except McpError:
            pass

    # ---------------------------------------------------------------- requests

    def notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        message: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self._send(message)

    def request(self, method: str, params: Optional[Dict[str, Any]] = None, timeout: float = 60.0) -> Dict[str, Any]:
        with self._lock:
            self._next_id += 1
            identifier = self._next_id
            waiter: "queue.Queue" = queue.Queue(maxsize=1)
            self._pending[identifier] = waiter
        message: Dict[str, Any] = {"jsonrpc": "2.0", "id": identifier, "method": method}
        if params is not None:
            message["params"] = params
        try:
            self._send(message)
        except McpError:
            with self._lock:
                self._pending.pop(identifier, None)
            raise
        try:
            reply = waiter.get(timeout=timeout)
        except queue.Empty:
            with self._lock:
                self._pending.pop(identifier, None)
            raise McpError(f"no reply to {method} within {timeout:g} s") from None
        if reply is None:
            tail = " | ".join(list(self.stderr_lines)[-3:])
            raise McpError(f"the MCP server exited while {method} was waiting. Its last output: {tail or '(none)'}")
        if "error" in reply:
            error = reply["error"]
            raise McpError(f"{method} failed: {error.get('message')} (code {error.get('code')})")
        return reply.get("result") or {}

    def list_tools(self, timeout: float = 120.0) -> List[Dict[str, Any]]:
        tools: List[Dict[str, Any]] = []
        cursor = None
        while True:
            result = self.request("tools/list", {"cursor": cursor} if cursor else None, timeout=timeout)
            tools.extend(result.get("tools", []))
            cursor = result.get("nextCursor")
            if not cursor:
                return tools

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None, timeout: float = 120.0) -> Dict[str, Any]:
        """Call one tool; returns ``{"is_error", "text", "data"}``."""
        result = self.request("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)
        return parse_tool_result(result)
