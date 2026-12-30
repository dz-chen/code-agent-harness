"""bash 动作工具: 受信任环境下的进程组执行与输出截断."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import IO

from harness.protocol import JSONDict, ToolResult, ToolSchema


class _StreamCapture:
    """后台读取单条输出流, 只保留截断边界内的字节."""

    stream: IO[bytes]
    """待读取的输出流."""
    limit: int
    """允许保留的最大字节数."""
    data: bytearray
    """截断边界内已读取的字节."""
    total: int
    """已读取的原始总字节数."""
    truncated: bool
    """读取期间是否发生截断."""
    _thread: threading.Thread
    """后台读取线程."""

    def __init__(self, stream: IO[bytes], limit: int) -> None:
        self.stream = stream
        self.limit = limit
        self.data = bytearray()
        self.total = 0
        self.truncated = False
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        """启动后台读者, 防止管道写满阻塞子进程."""
        self._thread.start()

    def join(self) -> None:
        """等待流读完."""
        self._thread.join()

    def _run(self) -> None:
        while True:
            chunk = self.stream.read(65536)
            if not chunk:
                break
            self.total += len(chunk)
            room = self.limit - len(self.data)
            if room > 0:
                self.data.extend(chunk[:room])
            if len(chunk) > max(room, 0):
                self.truncated = True

    def text(self) -> str:
        """按 UTF-8 replace 解码截断后的字节."""
        return bytes(self.data).decode("utf-8", errors="replace")


def _terminate_group(process: subprocess.Popen[bytes]) -> int:
    """先 SIGTERM 再 SIGKILL 终止进程组, 返回最终信号编号."""
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return signal.SIGTERM.value
    try:
        process.wait(timeout=0.5)
        return signal.SIGTERM.value
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
        return signal.SIGKILL.value


class BashTool:
    """在 workspace_root 下执行 shell 命令的唯一动作工具."""

    name = "bash"
    """工具名."""
    schema: ToolSchema = {
        "name": "bash",
        "type": "object",
        "required": ["command"],
        "properties": {"command": {"type": "string"}},
        "description": "Run a shell command in the workspace.",
    }
    """参数 JSON Schema 与工具说明."""
    workspace_root: Path
    """命令执行的工作目录."""
    timeout: float
    """命令超时秒数."""
    stdout_limit_bytes: int
    """stdout 截断字节上限."""
    stderr_limit_bytes: int
    """stderr 截断字节上限."""

    def __init__(
        self,
        workspace_root: Path,
        *,
        timeout: float,
        stdout_limit_bytes: int,
        stderr_limit_bytes: int,
    ) -> None:
        self.workspace_root = workspace_root
        self.timeout = timeout
        self.stdout_limit_bytes = stdout_limit_bytes
        self.stderr_limit_bytes = stderr_limit_bytes

    def execute(self, arguments: JSONDict) -> ToolResult:
        """执行 bash 命令并返回统一 ToolResult."""
        command = arguments.get("command")
        if not isinstance(command, str):
            return self._error("command must be string", "invalid_arguments")
        started = time.monotonic()
        try:
            process = subprocess.Popen(
                command,
                shell=True,
                cwd=self.workspace_root,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as exc:
            return self._error(f"{type(exc).__name__}: {exc}", "tool_exception")
        assert process.stdout is not None and process.stderr is not None
        out = _StreamCapture(process.stdout, self.stdout_limit_bytes)
        err = _StreamCapture(process.stderr, self.stderr_limit_bytes)
        out.start()
        err.start()
        timed_out = False
        sent_signal: int | None = None
        try:
            process.wait(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            sent_signal = _terminate_group(process)
        out.join()
        err.join()
        duration = time.monotonic() - started
        return self._result(process, out, err, duration, timed_out, sent_signal)

    def _result(
        self,
        process: subprocess.Popen[bytes],
        out: _StreamCapture,
        err: _StreamCapture,
        duration: float,
        timed_out: bool,
        sent_signal: int | None,
    ) -> ToolResult:
        exit_code: int | None = None
        tool_signal = sent_signal
        if timed_out:
            ok = False
            error_code: str | None = "tool_timeout"
            error: str | None = f"command timed out after {self.timeout}s"
        else:
            returncode = process.returncode
            assert returncode is not None
            if returncode >= 0:
                exit_code = returncode
                ok = returncode == 0
            else:
                tool_signal = -returncode
                ok = False
            error_code = None if ok else "nonzero_exit"
            error = None if ok else f"command exited with code {returncode}"
        return ToolResult(
            ok=ok,
            output=out.text(),
            error=error,
            error_code=error_code,
            stderr=err.text(),
            exit_code=exit_code,
            timed_out=timed_out,
            signal=tool_signal,
            truncated=out.truncated or err.truncated,
            duration=duration,
            bytes_count=out.total + err.total,
        )

    @staticmethod
    def _error(message: str, code: str) -> ToolResult:
        return ToolResult(
            ok=False,
            output="",
            error=message,
            error_code=code,
            stderr="",
            exit_code=None,
            timed_out=False,
            signal=None,
            truncated=False,
            duration=0.0,
            bytes_count=0,
        )
