# AGENTS.md

> **Context for AI Agents working on `migasfree-agent`**
> This file provides the essential context, commands, and conventions for AI agents to work effectively on this project.

## 1. Project Overview

**migasfree-agent** is a multi-protocol TCP tunnel agent designed for secure remote access (SSH, VNC, RDP) via WebSocket tunnels. It uses mTLS for mutual authentication with Migasfree Manager and Relay servers.

- **Language**: Python 3.6+
- **Network Stack**: `asyncio`, `websockets`, `requests`.
- **Security**: mTLS (Mutual TLS) using `migasfree-client` certificate infrastructure.
- **Packaging**: Debian (.deb), RPM (.rpm), and Windows WPT (`migasfree-agent.exe` / NSSM service).

## 2. Setup & Commands

Always use a virtual environment (e.g., `.venv`).

- **Install Dependencies**: `pip install -e .[dev]`
- **Run Agent (Local)**: `python -m migasfree_agent`
- **Build Packages (Linux)**: `./build.sh`
- **Build Package (Windows WPT)**: `python packaging/wpt/build_wpt.py`
- **Lint Code**: `ruff check migasfree_agent/`
- **Type Check**: `mypy migasfree_agent/`
- **Format Code**: `ruff format migasfree_agent/`

## 3. Code Style & Conventions

- **Compatibility**: Code MUST be strictly compatible with **Python 3.6+** because `migasfree-agent` accompanies `migasfree-client` on legacy managed systems. Avoid `@dataclass` (stdlib only since 3.7), `subprocess.run(..., universal_newlines=True)` (never `text=True`), and handle `asyncio` loop differences carefully.
- **Linter/Formatter**: Ruff is authoritative.
- **Quote Style**: Single quotes (`'`) are preferred.
- **Async Patterns**: Use modern `asyncio` features but maintain fallback for Python 3.6 (e.g., `asyncio.get_event_loop().run_until_complete()` instead of `asyncio.run()`). For background tasks, use `asyncio.ensure_future()` instead of `asyncio.create_task()`, and always handle clean cancellation in `finally` blocks and `suppress(asyncio.CancelledError)`.
- **Dependency Management**: Rely on `migasfree-client` for mTLS configuration and certificate paths.

## 4. Architecture Standards

- **`migasfree_agent/`**: Contains the main agent package:
  - `agent.py`: `MultiProtocolAgent` orchestrator, WebSocket loop, and CLI `main()` entrypoint.
  - `ssl_config.py`: `SSLConfig` and `StrictSSLCompatAdapter` (TLS/mTLS and `Verify_Hostname`).
  - `tunnels.py`: `TunnelInfo` and `TunnelManager` (reverse TCP tunneling and bounded queues).
  - `executor.py`: `CommandExecutor` (`ALLOWED_COMMANDS` remote execution and streaming).
  - `config.py`: `migasfree` CLI discovery (`conf --json`, `info id`, Windows `migasfree.exe`).
  - `compat.py`: Python 3.6+ compatibility helpers.
  - `__main__.py`: Module execution entrypoint (`python -m migasfree_agent`).
- **`packaging/`**: Contains platform-specific service descriptors and installer scripts.
- **`docs/`**: Architecture and API documentation.

## 5. Available Skills & Specialized Constraints

Apply the following generalist skills when needed:

- **Python Language**: Pythonic patterns, quality, and Python 3.6+ compatibility.
- **Security**: AppSec, mTLS, encryption, and secure subprocess execution.
- **Bash & Scripting**: Build automation and integration scripts.
- **Documentation**: Diátaxis-structured docs.

## 6. Critical Rules

1. **Security (Command Injection)**: NEVER use `asyncio.create_subprocess_shell` with unvalidated user input. ALWAYS tokenize safely (`shlex.split(..., posix=True)` on POSIX / `_split_windows_command()` on Windows) and execute via `asyncio.create_subprocess_exec` to prevent shell injection.
2. **mTLS Integrity**: Verify server certificates via `ca_file` / OS trust store (`Verify_Hostname=True` by default); when `Verify_Hostname=False`, pin trust strictly to `ca_file` without trusting OS public CAs. Fail closed on unreadable/corrupt certificate files.
3. **Python 3.6 Support**: Maintain strict Python 3.6+ compatibility because `migasfree-agent` goes hand-in-hand with `migasfree-client` on legacy systems managed by Migasfree.
4. **Whitelist Enforcement**: The `ALLOWED_COMMANDS` list must be the only source of truth for remote execution.
5. **No Placeholders**: Avoid hardcoded credentials or mock certificates; use the system's `migasfree.conf` discovery mechanism.
