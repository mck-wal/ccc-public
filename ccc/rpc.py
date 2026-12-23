"""Small, synchronous wrapper around the official Codex app-server stdio protocol."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import base64
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import tempfile
import threading
import time
import tomllib
from typing import Any


from .catalog import configured_appointment_model, fetch as fetch_catalog

_USAGE_FIELDS = {
    "total": "totalTokens",
    "input": "inputTokens",
    "cached": "cachedInputTokens",
    "output": "outputTokens",
    "reasoning": "reasoningOutputTokens",
}


def _usage_snapshot(value: dict[str, Any]) -> dict[str, int | None]:
    return {
        name: count if type(count := value.get(wire)) is int and 0 <= count < 2**63 else None
        for name, wire in _USAGE_FIELDS.items()
    }

class RpcError(RuntimeError):
    """A sanitized local app-server or protocol failure."""


class OpeningPreflightError(RpcError):
    """A known, sanitized opening check failed before a model turn was sent."""


class OpeningWorkspaceError(OpeningPreflightError):
    """The dedicated workspace is missing, unsafe, or no longer empty."""


class OpeningConfigError(OpeningPreflightError):
    """The local isolation settings were not safely applicable."""


class OpeningInventoryError(OpeningPreflightError):
    """Runtime MCP inventory did not positively prove zero usable capabilities."""


class OpeningAccountError(OpeningPreflightError):
    """ChatGPT identity or ordinary Codex quota could not be verified."""


class OpeningThreadError(OpeningPreflightError):
    """The app-server did not confirm an isolated ephemeral thread and model."""


class OpeningPermissionError(OpeningPreflightError):
    """The app-server did not confirm read-only, approval-free isolation."""


class OpeningContextError(OpeningPreflightError):
    """The app-server could not prove that no outside context was selected."""


class OpeningAdmissionError(OpeningPreflightError):
    """No fresh admission callback was supplied or this RPC already attempted a turn."""


class ActiveWriterError(RpcError):
    """The requested thread already has an active app-server writer."""


class TransportError(RpcError):
    """An interrupted RPC. A write may already have reached the server."""


_OFFICIAL_ENGINE = re.compile(
    r"(?i)\\WindowsApps\\OpenAI\.Codex_[^\\]+\\app\\resources\\codex\.exe$"
)
_MCP_SECTION = re.compile(
    r"^\s*\[mcp_servers\.(?:\"([^\"]+)\"|'([^']+)'|([A-Za-z0-9_-]+))(?:\.|\])"
)
_INLINE_MCP = re.compile(r"^\s*mcp_servers\s*=")
_SECRET_PATTERNS = (
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer [REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"), "[REDACTED]"),
    (
        re.compile(
            r"(?i)\b(access_token|refresh_token|id_token|api[_-]?key|client_secret|password|authorization)\b\s*([=:])\s*([\"']?)[^\s,;\"']+\3"
        ),
        r"\1\2[REDACTED]",
    ),
    (
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
        "[REDACTED]",
    ),
    (re.compile(r"(?i)([?&](?:access_token|refresh_token|token|api_key)=)[^&\s]+"), r"\1[REDACTED]"),
)


def _safe_text(value: Any, limit: int = 500) -> str:
    text = str(value)
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text[:limit]


_ACTIVE_WRITER_THREAD_ID = (
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)
_ACTIVE_WRITER_MESSAGE = re.compile(
    r"(?:\A|: )(?:thread-store conflict: )?thread "
    + _ACTIVE_WRITER_THREAD_ID
    + r" already has an active writer\Z"
)
_NEGATED_ACTIVE_WRITER_PREFIX = re.compile(
    r"(?i)\b(?:not|no|without|false|denied)\b"
)


def _is_active_writer_conflict(method: str, params: Any, code: Any, message: Any) -> bool:
    if (
        method != "thread/resume"
        or code != -32600
        or not isinstance(params, dict)
        or not isinstance(message, str)
    ):
        return False
    requested_thread_id = params.get("threadId")
    if not isinstance(requested_thread_id, str) or not requested_thread_id:
        return False
    match = _ACTIVE_WRITER_MESSAGE.search(message)
    if match is None or _NEGATED_ACTIVE_WRITER_PREFIX.search(message[:match.start()]):
        return False
    return match.group(1).casefold() == requested_thread_id.casefold()


def _codex_home() -> Path:
    configured = os.environ.get("CODEX_HOME")
    return Path(configured).expanduser() if configured else Path.home() / ".codex"


def _configured_mcp_names(config_path: Path | None = None) -> list[str]:
    """Inspect TOML table keys without exposing or forwarding any configured values."""
    path = config_path or (_codex_home() / "config.toml")
    try:
        with path.open("rb") as stream:
            raw = stream.read(2_097_153)
    except FileNotFoundError:
        return []
    except OSError:
        raise OpeningConfigError("Cannot inspect local MCP settings") from None
    if len(raw) > 2_097_152:
        raise OpeningConfigError("Local MCP configuration is too large to verify")
    try:
        text = raw.decode("utf-8-sig")
        # Keep the old fail-closed behavior for inline root configuration. Use
        # TOML structure for the other legal spellings instead of silently
        # missing quoted/dotted server names or a selected profile layer.
        if any(_INLINE_MCP.match(line) for line in text.splitlines()):
            raise OpeningConfigError("Inline MCP configuration is not supported for isolated opening")
        config = tomllib.loads(text)
    except (UnicodeError, tomllib.TOMLDecodeError):
        raise OpeningConfigError("Local MCP configuration cannot be parsed") from None
    names: set[str] = set()
    profiles = config.get("profiles", {})
    if not isinstance(profiles, dict) or any(not isinstance(value, dict) for value in profiles.values()):
        raise OpeningConfigError("Local profile configuration cannot be verified")
    for section in (config, *profiles.values()):
        servers = section.get("mcp_servers", {})
        if not isinstance(servers, dict):
            raise OpeningConfigError("Local MCP server table cannot be verified")
        for name, entry in servers.items():
            if not isinstance(entry, dict) or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
                raise OpeningConfigError("A local MCP server key cannot be safely disabled")
            names.add(name)
    return sorted(names)


_OPENING_THREAD_FEATURES = (
    "apps", "browser_use", "computer_use", "image_generation",
    "memories", "multi_agent", "multi_agent_v2", "pets", "plugins",
    "shell_tool", "unified_exec", "view_image",
)
_OPENING_HOST_FEATURES = (*_OPENING_THREAD_FEATURES, "hooks")


def _background_mcp_names(config_path: Path | None = None) -> list[str]:
    """Read only MCP table headings, never config values or credentials."""
    path = config_path or (_codex_home() / "config.toml")
    if not path.exists():
        return []

    names: set[str] = set()
    try:
        with path.open("r", encoding="utf-8-sig") as stream:
            for line in stream:
                if _INLINE_MCP.match(line):
                    raise RpcError("Isolated mode cannot safely override inline MCP configuration")
                match = _MCP_SECTION.match(line)
                if match:
                    name = next((part for part in match.groups() if part is not None), "")
                    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
                        raise RpcError("Isolated mode found an MCP name that cannot be safely overridden")
                    names.add(name)
    except RpcError:
        raise
    except OSError:
        raise RpcError("Could not inspect MCP section names for isolated mode") from None
    return sorted(names)


def _command(exe: Path, isolated: bool, opening: bool=False) -> list[str]:
    command=[str(exe)]
    if isolated:
        command.extend(["-c","notify=[]","--disable","hooks","--disable","plugins","--disable","apps"])
        if opening:
            # Only a dedicated opening subprocess gets optional flags that an
            # older bundled server might reject. Regular reads/resume retain their
            # original behavior and are independent of this capability gate.
            for name in _OPENING_HOST_FEATURES:
                command.extend(["--disable",name])
            command.extend(["-c",'web_search="disabled"',"-c","skills.include_instructions=false",
                            "-c","mcp_servers={}"])
        for name in (_configured_mcp_names() if opening else _background_mcp_names()):
            command.extend(["-c",f"mcp_servers.{name}.enabled=false"])
    command.extend(["app-server","--stdio"])
    return command


def _official_candidate(value: str | Path) -> Path | None:
    text = str(value).strip().strip('"').replace("/", "\\")
    if not _OFFICIAL_ENGINE.search(text):
        return None
    candidate = Path(text)
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return resolved if resolved.is_file() else None


def _package_version(path: Path) -> tuple[int, ...]:
    try:
        package_name = path.parents[2].name
    except IndexError:
        return ()
    match = re.search(r"(?i)OpenAI\.Codex_(\d+(?:\.\d+)+)_", package_name)
    return tuple(int(part) for part in match.group(1).split(".")) if match else ()


def discover_codex_exe() -> Path:
    """Find the installed Microsoft Store Codex engine, excluding PATH shims and third-party CLIs."""
    candidates: list[str] = []
    script = (
        "$ErrorActionPreference='SilentlyContinue'; "
        "Get-AppxPackage -Name OpenAI.Codex | Sort-Object Version -Descending | "
        "ForEach-Object { Join-Path $_.InstallLocation 'app\\resources\\codex.exe' }"
    )
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            shell=False,
        )
        if result.returncode == 0:
            candidates.extend(result.stdout.lstrip("\ufeff").splitlines())
    except (OSError, subprocess.SubprocessError):
        pass

    roots = {
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "WindowsApps",
        Path(os.environ.get("ProgramW6432", r"C:\Program Files")) / "WindowsApps",
    }
    for root in roots:
        try:
            packages = sorted(
                (item for item in root.iterdir() if item.is_dir() and item.name.lower().startswith("openai.codex_")),
                key=_package_version,
                reverse=True,
            )
        except OSError:
            continue
        candidates.extend(str(item / "app" / "resources" / "codex.exe") for item in packages)

    seen: set[str] = set()
    for value in candidates:
        candidate = _official_candidate(value)
        if candidate is None:
            continue
        key = os.path.normcase(str(candidate))
        if key not in seen:
            seen.add(key)
            return candidate
    raise RpcError("Official Codex desktop engine was not found")


@dataclass
class _Pending:
    event: threading.Event = field(default_factory=threading.Event)
    message: dict[str, Any] | None = None
    failure: str | None = None


class Rpc:
    """Own one official Codex app-server process and multiplex its JSON-RPC stdio."""

    def __init__(
        self,
        *,
        isolated: bool = False,
        opening: bool = False,
        exe: str | Path | None = None,
        cwd: str | Path | None = None,
        startup_timeout: float = 30,
    ) -> None:
        self.isolated = bool(isolated)
        self.opening = bool(opening)
        if self.opening and not self.isolated:
            raise ValueError("Opening RPC must run in isolation")
        self.exe = Path(exe).expanduser() if exe is not None else None
        self._requested_cwd = Path(cwd).expanduser() if cwd is not None else None
        self.cwd: Path | None = None
        self.startup_timeout = float(startup_timeout)
        self._temporary: tempfile.TemporaryDirectory[str] | None = None
        self._process: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._stderr_reader: threading.Thread | None = None
        self._pending: dict[int, _Pending] = {}
        self._next_id = 0
        self._state_lock = threading.Lock()
        self._usage_condition = threading.Condition(self._state_lock)
        self._write_lock = threading.Lock()
        self._events: queue.Queue[dict[str, Any]] = queue.Queue()
        self._scheduler_only = False
        self._command_states = {}
        self._usage_totals = {}
        self._usage_details = {}
        self._usage_updated_at = {}
        self._quota_dirty = False
        self._recheck_turn = False
        self._failure: str | None = None
        self._closed = False
        self._started = False
        self._stderr_tail: deque[str] = deque(maxlen=12)

    def __enter__(self) -> "Rpc":
        if self._started and not self._closed:
            return self
        if self._closed:
            raise RpcError("RPC client is already closed")

        try:
            if self._requested_cwd is not None:
                cwd = self._requested_cwd.resolve()
            elif self.isolated:
                self._temporary = tempfile.TemporaryDirectory(prefix="codex-rpc-isolated-")
                cwd = Path(self._temporary.name).resolve()
            else:
                cwd = Path.cwd().resolve()
            if not cwd.is_dir():
                raise RpcError("RPC working directory does not exist")
            if self.isolated and any(cwd.iterdir()):
                raise RpcError("Isolated RPC working directory must be empty")
            self.cwd = cwd

            engine = self.exe or discover_codex_exe()
            engine = engine.resolve(strict=True)
            if not engine.is_file() or _official_candidate(engine) is None:
                raise RpcError("RPC executable must be the official Codex desktop engine")
            self.exe = engine
            self._process = subprocess.Popen(
                _command(engine, self.isolated, self.opening),
                cwd=str(cwd),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                close_fds=True,
                shell=False,
            )
            self._started = True
            self._reader = threading.Thread(target=self._read_stdout, name="codex-rpc-stdout", daemon=True)
            self._stderr_reader = threading.Thread(target=self._read_stderr, name="codex-rpc-stderr", daemon=True)
            self._reader.start()
            self._stderr_reader.start()

            initialized = self.call(
                "initialize",
                {
                    "clientInfo": {"name": "ccc-rpc", "version": "0.1.0"},
                    "capabilities": {"experimentalApi": True},
                },
                timeout=self.startup_timeout,
            )
            platform_os = initialized.get("platformOs")
            if platform_os not in (None, "windows"):
                raise RpcError("Codex app-server reported an unexpected platform")
            self._send({"method": "initialized"})
            return self
        except Exception:
            self.close()
            raise

    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        self.close()
        return False

    def _send(self, message: dict[str, Any]) -> None:
        process = self._process
        if process is None or process.stdin is None or self._closed:
            raise TransportError("RPC client is not running")
        try:
            payload = json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            with self._write_lock:
                process.stdin.write(payload + "\n")
                process.stdin.flush()
        except (OSError, ValueError, TypeError):
            raise TransportError("Could not write to Codex app-server") from None

    @staticmethod
    def _owner_queue_builds():
        return {(26, 1215, 2850, 0), (26, 1215, 5372, 0), (26, 1218, 6710, 0)}

    def supports_owner_queue(self):
        """Allow cross-process dispatch only on a verified official Windows build."""
        return (self._started and not self.isolated and not self.opening
                and self.exe is not None
                and _OFFICIAL_ENGINE.search(str(self.exe)) is not None
                and _package_version(self.exe) in self._owner_queue_builds())

    def unverified_owner_queue_build(self):
        if self.exe is None or _OFFICIAL_ENGINE.search(str(self.exe)) is None:
            return ""
        version=_package_version(self.exe)
        return ".".join(map(str,version)) if version and version not in self._owner_queue_builds() else ""

    def for_scheduler(self):
        """Only keep the two notifications used by the CCC worker."""
        if self._started:
            raise RpcError("Select notification mode before connecting")
        self._scheduler_only = True
        self._events = queue.Queue(maxsize=64)
        return self

    def command_state(self,thread,turn):
        with self._state_lock:
            return self._command_states.get((thread,turn))

    def token_total(self,thread,turn):
        with self._state_lock:
            return self._usage_totals.get((thread,turn))

    def wait_token_total(self,thread,turn,timeout=5,quiet=0.5):
        return self._wait_usage(self._usage_totals, thread, turn, timeout, quiet)

    def wait_token_usage(self, thread, turn, timeout=5, quiet=0.5) -> dict[str, int | None]:
        """Return the thread-cumulative snapshot reported for this turn, not the last response.

        For a fresh ephemeral thread with one turn this is the opening's usage.
        Wait after completion for late notifications; missing fields remain unknown.
        """
        snapshot = self._wait_usage(self._usage_details, thread, turn, timeout, quiet)
        return dict(snapshot) if snapshot is not None else dict.fromkeys(_USAGE_FIELDS)

    def _wait_usage(self, values, thread, turn, timeout, quiet):
        try:
            timeout=max(0.0,float(timeout))
            quiet=max(0.0,float(quiet))
        except (TypeError,ValueError):
            raise ValueError("timeout must be a non-negative number") from None
        key=(thread,turn)
        started=time.monotonic()
        deadline=started+timeout
        with self._usage_condition:
            while True:
                now=time.monotonic()
                remaining=deadline-now
                if key in values:
                    updated=max(started,self._usage_updated_at.get(key,started))
                    quiet_remaining=quiet-(now-updated)
                    if quiet_remaining<=0 or remaining<=0:
                        return values[key]
                    self._usage_condition.wait(min(remaining,quiet_remaining))
                elif remaining<=0:
                    return None
                else:
                    self._usage_condition.wait(remaining)

    def _notice(self, message):
        if not self._scheduler_only:
            self._events.put(message)
            return
        if isinstance(message,dict) and message.get("method")=="thread/tokenUsage/updated":
            try:
                p=message["params"]
                key=(p["threadId"],p["turnId"])
                cumulative=p["tokenUsage"]["total"]
                if isinstance(cumulative,dict) and all(isinstance(x,str) and 0<len(x)<=256 for x in key):
                    snapshot=_usage_snapshot(cumulative)
                    if all(value is None for value in snapshot.values()):
                        return
                    with self._usage_condition:
                        total=snapshot["total"]
                        if total is not None:
                            self._usage_totals[key]=total
                        self._usage_details[key]=snapshot
                        self._usage_updated_at[key]=time.monotonic()
                        if len(self._usage_details)>64:
                            oldest=next(iter(self._usage_details))
                            self._usage_details.pop(oldest)
                            self._usage_totals.pop(oldest,None)
                            self._usage_updated_at.pop(oldest,None)
                        self._usage_condition.notify_all()
            except (KeyError,TypeError):
                pass
            return
        if isinstance(message,dict) and message.get("method")=="item/completed":
            from .outcome import command_state
            p=message.get("params")
            if not isinstance(p,dict):
                return
            key=(p.get("threadId"),p.get("turnId"))
            evidence=command_state(p.get("item"))
            if evidence is not None and all(isinstance(v,str) and 0<len(v)<=256 for v in key):
                with self._state_lock:
                    self._command_states[key]=evidence
                    if len(self._command_states)>64:
                        self._command_states.pop(next(iter(self._command_states)))
            return
        from .event_filter import scheduler_event
        event=scheduler_event(message)
        if event is None:
            return
        if event["method"]=="account/rateLimits/updated":
            with self._state_lock:
                self._quota_dirty=True
            return
        try:
            self._events.put_nowait(event)
        except queue.Full:
            # Never block the reader, which also delivers RPC responses.
            with self._state_lock:
                self._recheck_turn=True
            try:
                self._events.get_nowait()
            except queue.Empty:
                pass
            self._events.put_nowait(event)

    def _read_stdout(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        try:
            for line in process.stdout:
                try:
                    message = json.loads(line)
                except (json.JSONDecodeError, RecursionError):
                    self._mark_failed("Codex app-server emitted invalid JSON")
                    return
                if not isinstance(message, dict):
                    continue
                if "id" in message and isinstance(message.get("method"), str):
                    self._reject_server_request(message)
                elif "id" in message:
                    self._deliver_response(message)
                elif isinstance(message.get("method"), str):
                    self._notice(message)
        except (OSError, ValueError):
            self._mark_failed("Codex app-server output could not be read")
            return
        if not self._closed:
            code = process.poll()
            suffix = f" (exit code {code})" if code is not None else ""
            self._mark_failed("Codex app-server closed its output stream" + suffix)

    def _read_stderr(self) -> None:
        process = self._process
        if process is None or process.stderr is None:
            return
        try:
            for line in process.stderr:
                cleaned = _safe_text(line.strip(), 300)
                if cleaned:
                    self._stderr_tail.append(cleaned)
        except (OSError, ValueError):
            pass

    def _reject_server_request(self, message: dict[str, Any]) -> None:
        """Fail closed for every server-initiated interaction, especially approvals."""
        try:
            self._send(
                {
                    "id": message.get("id"),
                    "error": {"code": -32601, "message": "Interactive actions are disabled for this RPC client"},
                }
            )
        except RpcError:
            pass

    def _deliver_response(self, message: dict[str, Any]) -> None:
        ident = message.get("id")
        if not isinstance(ident, int):
            return
        with self._state_lock:
            pending = self._pending.pop(ident, None)
            if pending is None:
                return
            pending.message = message
            pending.event.set()

    def _mark_failed(self, message: str) -> None:
        safe = _safe_text(message)
        with self._state_lock:
            if self._failure is None:
                self._failure = safe
            pending_items = list(self._pending.values())
            self._pending.clear()
            for pending in pending_items:
                pending.failure = self._failure
                pending.event.set()

    def call(self, method: str, params: Any = None, timeout: float = 30) -> dict[str, Any]:
        if not isinstance(method, str) or not method.strip():
            raise ValueError("method must be a non-empty string")
        try:
            wait_seconds = float(timeout)
        except (TypeError, ValueError):
            raise ValueError("timeout must be a non-negative number") from None
        if wait_seconds < 0:
            raise ValueError("timeout must be a non-negative number")

        with self._state_lock:
            if not self._started or self._closed or self._failure:
                raise TransportError(self._failure or "RPC client is not running")
            self._next_id += 1
            ident = self._next_id
            pending = _Pending()
            self._pending[ident] = pending
        request: dict[str, Any] = {"id": ident, "method": method}
        if params is not None:
            request["params"] = params
        try:
            self._send(request)
        except RpcError:
            with self._state_lock:
                self._pending.pop(ident, None)
            raise

        if not pending.event.wait(wait_seconds):
            with self._state_lock:
                self._pending.pop(ident, None)
            raise TransportError(f"Codex RPC {method} timed out")
        if pending.failure:
            raise TransportError(pending.failure)
        response = pending.message
        if not isinstance(response, dict):
            raise RpcError(f"Codex RPC {method} returned no response")
        if "error" in response:
            error = response.get("error")
            if isinstance(error, dict):
                code = error.get("code")
                message = error.get("message", "request failed")
                if _is_active_writer_conflict(method, params, code, message):
                    raise ActiveWriterError("Codex thread already has an active writer") from None
                detail = _safe_text(message, 300)
            else:
                code, detail = "unknown", "request failed"
            raise RpcError(f"Codex RPC {method} failed (code {code}): {detail}")
        result = response.get("result")
        if not isinstance(result, dict):
            raise RpcError(f"Codex RPC {method} returned a non-object result")
        return result

    def next_event(self, timeout: float = 1) -> dict[str, Any] | None:
        try:
            wait_seconds = float(timeout)
        except (TypeError, ValueError):
            raise ValueError("timeout must be a non-negative number") from None
        if wait_seconds < 0:
            raise ValueError("timeout must be a non-negative number")
        if self._scheduler_only:
            with self._state_lock:
                if self._recheck_turn:
                    self._recheck_turn=False
                    return {"method":"ccc/recheck","params":{}}
                if self._quota_dirty:
                    self._quota_dirty=False
                    return {"method":"account/rateLimits/updated","params":{}}
        try:
            return self._events.get(timeout=wait_seconds)
        except queue.Empty:
            return None

    def close(self) -> None:
        with self._state_lock:
            if self._closed:
                process = self._process
            else:
                self._closed = True
                process = self._process
                pending_items = list(self._pending.values())
                self._pending.clear()
                for pending in pending_items:
                    pending.failure = "RPC client closed"
                    pending.event.set()
        if process is not None:
            if process.stdin is not None:
                try:
                    process.stdin.close()
                except OSError:
                    pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    process.terminate()
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                        process.wait(timeout=3)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                except OSError:
                    pass
            except OSError:
                pass
        for worker in (self._reader, self._stderr_reader):
            if worker is not None and worker is not threading.current_thread():
                worker.join(timeout=1)
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None


def _select_low_cost_model(usage: dict[str, Any], model_response: dict[str, Any]) -> dict[str, str]:
    buckets = usage.get("rateLimitsByLimitId")
    excluded: set[str] = set()
    if isinstance(buckets, dict):
        for bucket_name, bucket in buckets.items():
            if bucket_name == "codex" or not isinstance(bucket, dict):
                continue
            slug = bucket.get("normalModelSlug")
            if isinstance(slug, str) and slug:
                excluded.add(slug)

    rows = model_response.get("data")
    if not isinstance(rows, list):
        raise RpcError("Codex model catalog response is incompatible")
    candidates: list[tuple[int, int, str, str]] = []
    for index, model_info in enumerate(rows):
        if not isinstance(model_info, dict) or model_info.get("hidden") is not False:
            continue
        model = model_info.get("model")
        display = model_info.get("displayName", "")
        model_id = model_info.get("id")
        if not isinstance(model, str) or not model or "/" in model:
            continue
        if not re.search(r"nano|mini|luna", model + " " + str(display), re.IGNORECASE):
            continue
        if model in excluded or model_id in excluded:
            continue
        efforts = model_info.get("supportedReasoningEfforts")
        effort = None
        if isinstance(efforts, list):
            available = {
                entry.get("reasoningEffort")
                for entry in efforts
                if isinstance(entry, dict) and isinstance(entry.get("reasoningEffort"), str)
            }
            effort = next((value for value in ("none", "minimal", "low") if value in available), None)
        if effort is None:
            continue
        rank = 0 if re.search(r"nano", model, re.IGNORECASE) else 1
        candidates.append((rank, index, model, effort))

    if not candidates:
        raise RpcError("No available low-cost native Codex model with a low reasoning effort was found")
    candidates.sort(key=lambda item: (item[0], item[1]))
    _, _, model, effort = candidates[0]
    return {"model": model, "effort": effort}


_OPENING_ATTEMPT_LOCK = threading.Lock()


def _verify_empty_opening_cwd(value):
    """Use only an existing, absolute directory with no files or aliases."""
    try:
        root = Path(value)
        if (
            not root.is_absolute() or root.is_symlink()
            or root.resolve(strict=True) != root
            or not root.is_dir() or any(root.iterdir())
        ):
            raise OpeningWorkspaceError("Opening requires a dedicated empty, resolved directory")
    except (OSError, TypeError, ValueError):
        raise OpeningWorkspaceError("Opening workspace could not be verified") from None
    return root


def _opening_same_path(value, cwd):
    if not isinstance(value, str) or "\x00" in value:
        return False
    if not os.path.isabs(value):
        return False
    # Compare the server's claimed path lexically. Never follow aliases or
    # inspect a different server-supplied workspace on behalf of this pulse.
    return os.path.normcase(os.path.normpath(value)) == os.path.normcase(os.fspath(cwd))


def _opening_config_preflight(rpc, cwd):
    try:
        reply = rpc.call("config/read", {"cwd": str(cwd), "includeLayers": False})
    except RpcError:
        raise OpeningConfigError("App-server does not confirm effective opening configuration") from None
    if not isinstance(reply, dict) or not isinstance(reply.get("config"), dict):
        raise OpeningConfigError("Effective opening configuration is missing")
    config = reply["config"]
    # MCP is a flattened extra in the official Config type; the official TUI
    # retrieves config.mcp_servers. Absence is not proof of no configured MCP.
    servers = config.get("mcp_servers")
    if not isinstance(servers, dict) or any(
        not isinstance(name, str) or re.fullmatch(r"[A-Za-z0-9_-]+", name) is None
        or not isinstance(server, dict) or server.get("enabled") is not False
        for name, server in servers.items()
    ):
        raise OpeningConfigError("Effective MCP endpoints are not proved disabled")
    features = config.get("features")
    if not isinstance(features, dict) or any(
        features.get(name) is not False for name in _OPENING_HOST_FEATURES
    ):
        raise OpeningConfigError("Effective opening feature disables are missing or incompatible")
    skills = config.get("skills")
    if (
        config.get("web_search") != "disabled"
        or not isinstance(skills, dict) or skills.get("include_instructions") is not False
        or config.get("notify") != []
    ):
        raise OpeningConfigError("Effective web search, skill context or notification controls are unverified")
    return frozenset(servers)


_OPENING_DISABLED_MCP_NULLS = frozenset({
    "environmentId", "pluginId", "httpOrigin", "httpUrl",
    "serverInfo", "serverCapabilities", "toolListMeta", "toolsError",
})
_OPENING_DISABLED_MCP_FIELDS = _OPENING_DISABLED_MCP_NULLS | frozenset({
    "name", "tools", "resources", "resourceTemplates", "authStatus", "runtimeStatus",
})


def _opening_disabled_mcp_name(row, disabled_names, *, thread_scoped):
    # App-server reports registration keys independently of runtime capability
    # metadata; it fills missing inventories with empty collections. Treat
    # emptiness alone (including authStatus=unsupported) as insufficient.
    if (not isinstance(row, dict) or set(row) != _OPENING_DISABLED_MCP_FIELDS
            or not isinstance(row["name"], str) or row["name"] not in disabled_names
            or row["tools"] != {} or row["resources"] != []
            or row["resourceTemplates"] != [] or row["authStatus"] != "unsupported"
            or (row["runtimeStatus"] is not None
                and not (thread_scoped and row["runtimeStatus"] == "disabled"))
            or any(row[field] is not None for field in _OPENING_DISABLED_MCP_NULLS)):
        raise OpeningInventoryError("MCP inventory contains an unknown or potentially active registration")
    return row["name"]


def _opening_mcp_preflight(rpc,disabled_names,thread_id=None):
    # The official cursor is an offset into a newly computed inventory, not a
    # stable snapshot. Require one unfiltered, terminal page per scope.
    params = {"limit": 50, "detail": "full"}
    if thread_id is not None:
        params["threadId"] = thread_id
    try:
        reply = rpc.call("mcpServerStatus/list", params)
    except RpcError:
        raise OpeningInventoryError("App-server did not provide full MCP inventory") from None
    if (not isinstance(reply, dict) or set(reply) != {"data", "nextCursor"}
            or not isinstance(reply["data"], list) or reply["nextCursor"] is not None
            or len(reply["data"]) > params["limit"]):
        raise OpeningInventoryError("MCP inventory response or pagination is incomplete")
    visited = set()
    for row in reply["data"]:
        name = _opening_disabled_mcp_name(row, disabled_names, thread_scoped=thread_id is not None)
        if name in visited:
            raise OpeningInventoryError("MCP inventory returned a duplicate registration")
        visited.add(name)


def _opening_account_preflight(rpc):
    try:
        identity = rpc.call("account/read", {"refreshToken": False})
        account = identity.get("account") if isinstance(identity, dict) else None
        if (
            not isinstance(account, dict) or account.get("type") != "chatgpt"
            or not isinstance(identity.get("userId"), str) or not identity["userId"].strip()
        ):
            raise OpeningAccountError("App-server did not confirm a signed-in ChatGPT identity")
        usage = rpc.call("account/rateLimits/read", {"excludeResetCreditDetails": True})
    except OpeningAccountError:
        raise
    except RpcError:
        raise OpeningAccountError("App-server did not confirm opening account and quota metadata") from None
    if (
        not isinstance(usage, dict) or not isinstance(usage.get("accountId"), str)
        or not usage["accountId"].strip() or usage.get("ordinaryUsageAllowed") is not True
    ):
        raise OpeningAccountError("Ordinary Codex usage is not expressly allowed for a known account")
    buckets = usage.get("rateLimitsByLimitId")
    bucket = buckets.get("codex") if isinstance(buckets, dict) else None
    if not isinstance(bucket, dict) or bucket.get("limitId") not in (None, "codex"):
        raise OpeningAccountError("App-server did not confirm the explicit Codex quota pool")
    # Account userId (a user) and usage accountId (an account/workspace) are
    # different namespaces. The engine's final two-sample gate additionally
    # checks account, idle window and persisted one-attempt reservation.
    return usage


def _verify_opening_thread(started, cwd, model):
    if not isinstance(started, dict):
        raise OpeningThreadError("App-server did not return opening thread metadata")
    thread = started.get("thread")
    if not isinstance(thread, dict):
        raise OpeningThreadError("App-server did not return opening thread metadata")
    tid = thread.get("id")
    if (
        not isinstance(tid, str) or not tid.strip() or len(tid) > 128 or any(c.isspace() for c in tid)
        or thread.get("ephemeral") is not True
        or started.get("model") != model or started.get("modelProvider") != "openai"
        or thread.get("model", model) != model or thread.get("modelProvider", "openai") != "openai"
    ):
        raise OpeningThreadError("App-server did not confirm the original ephemeral model and provider")
    if not _opening_same_path(started.get("cwd"), cwd) or (
        "cwd" in thread and not _opening_same_path(thread["cwd"], cwd)
    ):
        raise OpeningWorkspaceError("App-server returned a different opening working directory")
    roots = started.get("runtimeWorkspaceRoots")
    if not isinstance(roots, list) or (
        roots and (len(roots) != 1 or not _opening_same_path(roots[0], cwd))
    ):
        raise OpeningWorkspaceError("App-server did not confirm zero roots or the single empty workspace")
    actual = started.get("sandbox")
    if (
        not isinstance(actual, dict) or actual.get("type") != "readOnly"
        or actual.get("networkAccess") is not False
        or set(actual) - {"type", "networkAccess", "access"}
        or ("access" in actual and actual["access"] != {"type": "fullAccess"})
        or started.get("approvalPolicy") != "never"
        or "activePermissionProfile" not in started
    ):
        raise OpeningPermissionError("App-server did not confirm the requested opening permission policy")
    profile = started["activePermissionProfile"]
    if profile is not None and (
        not isinstance(profile, dict) or set(profile) - {"id", "extends"}
        or profile.get("id") != ":read-only" or profile.get("extends") is not None
    ):
        raise OpeningPermissionError("App-server selected a different permission profile")
    if thread.get("environments") != []:
        raise OpeningContextError("App-server did not confirm zero execution environments")
    sources = started.get("instructionSources")
    # The native host loads its normal global instructions even in an empty
    # ephemeral workspace. Permit only that standard origin, never a project
    # source, unreported inventory, or multiple entries. Do not read the file.
    global_instructions = Path(os.path.abspath(_codex_home() / "AGENTS.md"))
    if not isinstance(sources, list) or (
        sources and (len(sources) != 1 or not _opening_same_path(sources[0], global_instructions))
    ):
        raise OpeningContextError("App-server returned unknown or project instruction sources")
    if "turns" in thread and thread["turns"] != []:
        raise OpeningContextError("App-server returned unexpected existing turn history")
    return tid


def opening_connection():
    return Rpc(isolated=True,opening=True).for_scheduler()


def trigger(rpc: Rpc, before_send=None) -> dict[str, str]:
    """Start at most one explicitly admitted minimal turn in a verified empty workspace."""
    if getattr(rpc, "isolated", None) is not True or getattr(rpc, "opening", None) is not True:
        raise OpeningWorkspaceError("Opening requires an active isolated app-server")
    if not callable(before_send):
        raise OpeningAdmissionError("Opening requires a fresh admission check")
    with _OPENING_ATTEMPT_LOCK:
        if getattr(rpc, "_opening_turn_attempted", False):
            raise OpeningAdmissionError("Opening already attempted on this app-server")
    cwd = _verify_empty_opening_cwd(getattr(rpc, "cwd", None))

    disabled_mcp=_opening_config_preflight(rpc, cwd)
    _opening_mcp_preflight(rpc,disabled_mcp)
    usage = _opening_account_preflight(rpc)
    catalog = rpc.call("model/list", {"limit": 100, "modelProvider": "openai"})
    chosen = _select_low_cost_model(usage, catalog)
    rpc.pulse_model=chosen["model"]
    rpc.pulse_effort=chosen["effort"]
    started = rpc.call(
        "thread/start",
        {
            "model": chosen["model"],
            "modelProvider": "openai",
            "allowProviderModelFallback": False,
            "cwd": str(cwd),
            "runtimeWorkspaceRoots": [str(cwd)],
            "ephemeral": True,
            "approvalPolicy": "never",
            "sandbox": "read-only",
            "environments": [],
            "dynamicTools": [],
            # Isolation is enforced and read back on the dedicated host. Avoid
            # resending unsupported features.* overrides as thread config.
        },
    )
    thread_id = _verify_opening_thread(started, cwd, chosen["model"])
    if _opening_config_preflight(rpc,cwd) != disabled_mcp:
        raise OpeningConfigError("Effective MCP registration names changed during opening setup")
    _opening_mcp_preflight(rpc,disabled_mcp,thread_id)
    # Check emptiness again after app-server loading and admit only once. Mark
    # immediately before the request so an ambiguous transport error cannot
    # cause a second turn through this process.
    _verify_empty_opening_cwd(cwd)
    with _OPENING_ATTEMPT_LOCK:
        if getattr(rpc, "_opening_turn_attempted", False):
            raise OpeningAdmissionError("Opening already attempted on this app-server")
        before_send()
        _verify_empty_opening_cwd(cwd)
        rpc._opening_turn_attempted = True
    started_turn = rpc.call(
        "turn/start",
        {
            "threadId": thread_id,
            "model": chosen["model"],
            "effort": chosen["effort"],
            "serviceTierForTurn": "default",
            "input": [{"type": "text", "text": "Reply only with OK. Do not use tools."}],
        },
    )
    turn = started_turn.get("turn")
    turn_id = turn.get("id") if isinstance(turn, dict) else None
    if not isinstance(turn_id, str) or not turn_id:
        raise RpcError("Codex did not return a turn identifier")
    return {"thread_id": thread_id, "turn_id": turn_id}
