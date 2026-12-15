# Feature 04: Secure Remote Command Execution

> **Path:** `migasfree_agent/agent.py` (`_handle_execute_command()`, `_send_exec_error()`, `_terminate_process()`, `ALLOWED_COMMANDS`, `get_migasfree_executable()`)
> **Type:** Execution Security & Real-Time Logging
> **Last Updated:** 2026-12-15

## 1. Overview

In addition to reverse TCP tunneling, the Migasfree Agent supports asynchronous remote execution of whitelisted administrative commands (`migasfree`) with real-time `stdout`/`stderr` line streaming over WebSocket.

```mermaid
graph TD
    subgraph Execution Security Gate
        WS["execute_command JSON Frame"] --> Parse["shlex.split()"]
        Parse --> Whitelist["ALLOWED_COMMANDS Check"]
        Whitelist --> ExecResolve["Resolve Binary (Reject .cmd/.bat)"]
    end
    subgraph Execution Sandbox
        ExecResolve --> Subprocess["asyncio.create_subprocess_exec (DEVNULL stdin)"]
    end
    subgraph Output Feedback
        Subprocess --> OutStream["stdout / stderr readline()"]
        OutStream --> WSFeed["exec_output / exec_complete / exec_error"]
    end
```

---

## 2. Security Controls & Shell Injection Defenses

### 2.1 Allowed Commands Whitelist

* `ALLOWED_COMMANDS = ['migasfree']` defines the only permitted base command.
* Any other binary (or shell-chained tokens such as `migasfree; cat /etc/shadow`) fails the exact `base_command not in ALLOWED_COMMANDS` check, logs a warning with `client_cn`, and returns an `exec_error` frame.

### 2.2 No-Shell Subprocess Execution & Windows Wrapper Hardening

* Commands are parsed via `shlex.split(command)` and launched exclusively with `asyncio.create_subprocess_exec(*command_parts, stdin=asyncio.subprocess.DEVNULL, ...)` — never `create_subprocess_shell` or `shell=True`.
* **Windows `.exe` Resolution**: When `base_command == 'migasfree'`, `get_migasfree_executable()` resolves `migasfree.exe` directly via `shutil.which('migasfree.exe')`, Windows Registry `HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\migasfree.exe`, and `%PROGRAMFILES%\migasfree-client\migasfree.exe` (or `%PROGRAMFILES(X86)%\migasfree-client\migasfree.exe`). If only a `.cmd`/`.bat` wrapper is resolved, `_handle_execute_command()` refuses execution with `exec_error` so `CreateProcess` never invokes `cmd.exe /c`.

### 2.3 Concurrency, Environment & Timeout Guards

* **Concurrency Cap**: `_handle_messages()` enforces `MAX_CONCURRENT_COMMANDS = 10`, returning `exec_error` when exceeded.
* **Environment Precedence**: Inherits `os.environ` first, then applies forced `'TERM': 'xterm-256color'`, `'FORCE_COLOR': '1'`, `'CLICOLOR_FORCE': '1'`, and `'PYTHONUNBUFFERED': '1'` overrides so parent environment variables cannot disable color or unbuffered output.
* **Timeout & Cancellation**: Execution is bounded by `COMMAND_EXEC_TIMEOUT = 1800` seconds. On timeout, WebSocket disconnect (`asyncio.CancelledError`), or failure, `_terminate_process()` sends `SIGTERM`/terminate and escalates to kill after 3 seconds.

---

## 3. Real-Time Output Streaming Protocol

### 3.1 Inbound `execute_command`

```json
{
  "type": "execute_command",
  "exec_id": "e2f7b88e-4a6c-482a-bc96-189fdf2ab765",
  "command": "migasfree sync",
  "client_cn": "admin@migasfree.org"
}
```

### 3.2 Outbound `exec_output`

Sent per line read from `stdout` or `stderr` (`utf-8` with `errors='replace'`):

```json
{
  "type": "exec_output",
  "exec_id": "e2f7b88e-4a6c-482a-bc96-189fdf2ab765",
  "stream": "stdout",
  "data": "Synchronizing...\n"
}
```

### 3.3 Outbound `exec_complete`

```json
{
  "type": "exec_complete",
  "exec_id": "e2f7b88e-4a6c-482a-bc96-189fdf2ab765",
  "exit_code": 0
}
```

### 3.4 Outbound `exec_error`

Sent on syntax error, whitelist rejection, `.cmd`/`.bat` rejection, concurrency cap, timeout, or execution exception:

```json
{
  "type": "exec_error",
  "exec_id": "e2f7b88e-4a6c-482a-bc96-189fdf2ab765",
  "error": "Command \"rm\" not allowed. Allowed: migasfree"
}
```
