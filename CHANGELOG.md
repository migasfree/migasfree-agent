# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.5.0] - 2026-12-15

### Added

- **TLS Hostname Verification (`Verify_Hostname`)**: Reads `verify_hostname` from `migasfree --quiet conf --json` (default `True`), propagating it to both `SSLConfig` and `StrictSSLCompatAdapter`. When `Verify_Hostname=False`, OS public CAs are omitted and trust is pinned strictly to `ca_file`.
- **Resilience & Backpressure**: Exponential backoff with jitter (`5s`–`60s`), per-tunnel bounded `asyncio.Queue` (`256`) eliminating head-of-line blocking, concurrency caps (`MAX_CONCURRENT_TUNNELS=50`, `MAX_CONCURRENT_COMMANDS=10`), and timeouts for tunnel connects, startup CLI calls, and remote commands.
- **Module Execution Entrypoint**: Added `migasfree_agent/__main__.py` (`python -m migasfree_agent`) and synchronous `main()` wrapper for `[project.scripts]`.
- **WPT Packaging Tests**: Added unit test suite (`tests/test_wpt_packaging.py`) covering WPT `install.py`/`remove.py` and expanded agent tests (`tests/test_agent.py`) without global `sys.modules` mocks.

### Changed

- **Modular Package Structure**: Split `migasfree_agent/agent.py` into `compat.py`, `config.py`, `ssl_config.py`, `tunnels.py`, and `executor.py` while keeping backward-compatible re-exports.
- **Packaging & CI**: Packaged the full `migasfree_agent/` directory under `/usr/share/migasfree-agent` in DEB/RPM builds with clean `mktemp -d` staging, removed unused `migasfree-client` Python dependency from `pyproject.toml`/CI, and standardized Windows distribution on WPT (`cx_Freeze`).
- **Documentation & Tooling**: Aligned `prd/`, `docs/`, and `AGENTS.md` with the implementation, documented strict Python 3.6+ compatibility alongside `migasfree-client`, and updated `.pre-commit-config.yaml` Ruff hook to `v0.15.9`.

### Fixed

- **Security Hardening**: Decoupled server CA verification from client certificates, failed closed on unreadable/corrupt CA or certificate files, rejected `.cmd`/`.bat` wrappers during remote command execution on Windows, and fixed `os.environ` override ordering.
- **Python 3.6+ Compatibility**: Replaced `asyncio.create_task()`, `subprocess.run(..., text=True)`, and external `dataclasses` dependency with `asyncio.ensure_future()`, `universal_newlines=True`, and stdlib-only data classes across all modules (verified by AST tests).
- **Lifecycle & Protocol Edge Cases**: Cleaned up open tunnels, background tasks, and subprocesses on WebSocket disconnect; used incremental UTF-8 decoding across chunked subprocess streams, prevented pre-start command slot leaks, prevented zero-delay reconnect spin loops, malformed-JSON session drops, duplicate `tunnel_id` collisions, and `sudo` password-prompt hangs (`sudo -n`).
- **WPT Installer Safety**: Removed `shell=True` and `PATH`-first binary lookups in WPT `install.py`/`remove.py`, restricted trusted OS roots to `System32`/`SysWOW64`, secured NSSM logs in `%PROGRAMDATA%\migasfree-agent\logs` with symlink checks, ownership reassignment, and strict ACLs, stopped scheduled tasks/services cleanly on upgrade/removal, and added atomic file relocation with failure rollback.

### Removed

- Legacy Windows ZIP/batch installer (`build.bat`, `packaging/windows/install.bat`, `packaging/windows/uninstall.bat`) and the `build-windows` CI job in favor of the unified `build-wpt` job in `.github/workflows/build.yml`.

## [1.4.1] - 2026-08-10

### Fixed

- Fixed systemd service activation (`systemctl enable`) in DEB and RPM packaging scripts upon installation.

## [1.4.0] - 2026-06-02

### Added

- **Windows Deployment Architecture**: Full packaging infrastructure for Windows deployment via WPT (`packaging/wpt/pms/`), including automatic registration in App Paths and global `.cmd` shims.
- **Service Integration**: Native background execution management on Windows utilizing NSSM as a primary Windows Service, falling back seamlessly to `schtasks`.

### Fixed

- **Executable Resolution**: Fixed `FileNotFoundError [WinError 2]` in Windows environments when invoking Migasfree configuration commands via `subprocess`. The agent now transparently resolves the local client executable by dynamically checking for `.cmd` shims or classic `.exe` files across the system `PATH`.

## [1.3.0] - 2026-05-30

### Added

- Support for conditional mTLS mode, enabling dynamic fallback to standard TLS when mTLS client certificates/keys are not present on the filesystem.
- Startup warning indicating when the agent runs in standard TLS mode due to missing certificates.

## [1.2.0] - 2026-05-29

### Fixed

- Resolved `'ClientConnection' object has no attribute 'closed'` error in the heartbeat loop when running with `websockets` v14+, which removed the legacy `.closed` attribute.
- Added version-compatible `_ws_is_open()` helper that detects connection state via `.closed` (v10-v13) or `.state == State.OPEN` (v14+), preventing premature disconnection cycles.

## [1.1.0] - 2026-05-28

### Added

- Implemented periodic heartbeat registration (`_heartbeat_loop`) that runs asynchronously every 60 seconds once connected to the Relay.
- Introduced dynamic local service port detection during heartbeats to keep central service availability up-to-date.
- Added a robust unit test suite (`TestAgentHeartbeat`) to verify heartbeat loops, message registration, and task cancellation.

### Changed

- Enhanced connection lifecycle management to safely launch and clean up the background heartbeat task, avoiding resource leaks.

## [1.0.13] - 2026-05-27

### Changed

- Decoupled the agent completely from `migasfree-client` Python packages and modules, eliminating all library-level imports.
- Replaced direct internal config and mTLS path lookups with synchronous CLI execution of `migasfree --quiet conf --json`.
- Dynamically resolved client certificate and key paths (`cert.pem`, `key.pem`) relative to the directory containing the retrieved `ca.pem` (`ca_file`).
- Replaced internal cache traits file parser with synchronous execution of `migasfree --quiet info id` (falling back to `sudo` execution if required) to securely retrieve the local Computer ID (`CID`).

## [1.0.12] - 2026-05-24

### Added

- Added Windows-specific troubleshooting notes regarding execution and privilege management.

### Changed

- Harmonized post-installation scripts for Debian (`.deb`) and RedHat (`.rpm`) packages, improving systemd configuration behavior in containerized environments.

### Fixed

- **Critical**: Resolved an issue where configuring a scheme (like `https://`) in the `Server` parameter caused mTLS CA/certificate lookup paths to point to invalid directories (such as `https:/migasfree.es`) and led to double-scheme API URLs (`https://https://...`). The agent now parses the server URL cleanly using `urllib.parse.urlparse`.
- Explicitly imported `requests.adapters` to satisfy static analysis and updated unit tests to mock the adapters submodule in `sys.modules`.

## [1.0.11] - 2026-05-08

### Added

- Integrated `pre-commit` hooks for Ruff and Mypy.

### Fixed

- Resolved multiple static analysis and type safety warnings, including proper type annotations for `init_poolmanager` and `proxy_manager_for` in `StrictSSLCompatAdapter`.
- Resolved CI deprecation warning by upgrading the mypy target python_version to 3.10.

### Style

- Standardized Ruff formatting for the `init_poolmanager` function signature in `agent.py`.

## [1.0.10] - 2026-04-13

### Fixed

- **Critical**: Refactored SSL context in WebSocket connections to improve mTLS compatibility with HAProxy, forcing TLSv1.2+ and refining certificate verification to prevent handshake failures in zero-trust environments.
- Improved connection resilience by optimizing internal routing handled by the agent during tunnel establishment.

## [1.0.9] - 2026-04-06

### Security

- **Critical**: Improved security in remote command execution by replacing shell execution with strict `asyncio.create_subprocess_exec` and argument sanitization to prevent command injection.

### Added

- Comprehensive automated test suite with unit tests for agent logic and security.
- Major CI/CD pipeline overhaul using GitHub Actions with matrix testing (Python 3.6 - 3.13), linting, and type checking.
- Synchronized build system for Linux and Windows with automatic version extraction from `pyproject.toml`.
- Standardized `.vscode/settings.json` to resolve python interpreter issues across environments.

### Fixed

- Resolved multiple Mypy type-checking errors and improved overall type safety with explicit type guards.
- Fixed CI runner compatibility for legacy Python 3.6 environments.

### Changed

- Comprehensive documentation refactoring following the Diátaxis framework.
- Aligned project internal structure with `pyproject.toml` naming standards.
- Improved build consistency for DEB, RPM, and Windows distributions.

## [1.0.8] - 2026-01-20

### Fixed

- WebSocket connection compatibility and async/await usage improvements.

## [1.0.7] - 2025-12-19

### Added

- Forced color output support for remote command execution.

## [1.0.6] - 2025-12-19

### Added

- Remote command execution support via authenticated tunnels.

## [1.0.5] - 2025-12-18

### Changed

- Refactored agent ID types and simplified registration payload.

## [1.0.4] - 2025-12-16

### Fixed

- Resolved agent crashes and improved Python 3.13 compatibility.

## [1.0.3] - 2025-12-16

### Added

- Windows platform packaging support.
- Added `pyproject.toml` for modern build toolchain.

### Changed

- Adjusted code for strict Python 3.6+ compatibility.

## [1.0.2] - 2025-12-15

### Fixed

- DEB and RPM package build directory structure.
- Refactored mTLS certificate loading logic.

## [1.0.1] - 2025-12-14

### Changed

- Improved logging by removing redundant timestamps.

## [1.0.0] - 2025-12-14

### Added

- Initial release of Migasfree Agent.
- Multi-protocol TCP tunnel support (SSH, VNC, RDP).
- mTLS authentication and WebSocket-based encryption.
- Multi-platform support (Linux and Windows).

---

[1.5.0]: https://github.com/migasfree/migasfree-agent/compare/1.4.1...1.5.0
[1.4.1]: https://github.com/migasfree/migasfree-agent/compare/1.4.0...1.4.1
[1.4.0]: https://github.com/migasfree/migasfree-agent/compare/1.3.0...1.4.0
[1.3.0]: https://github.com/migasfree/migasfree-agent/compare/1.2.0...1.3.0
[1.2.0]: https://github.com/migasfree/migasfree-agent/compare/1.1.0...1.2.0
[1.1.0]: https://github.com/migasfree/migasfree-agent/compare/1.0.13...1.1.0
[1.0.13]: https://github.com/migasfree/migasfree-agent/compare/1.0.12...1.0.13
[1.0.12]: https://github.com/migasfree/migasfree-agent/compare/1.0.11...1.0.12
[1.0.11]: https://github.com/migasfree/migasfree-agent/compare/1.0.10...1.0.11
[1.0.10]: https://github.com/migasfree/migasfree-agent/compare/1.0.9...1.0.10
[1.0.9]: https://github.com/migasfree/migasfree-agent/compare/1.0.8...1.0.9
[1.0.8]: https://github.com/migasfree/migasfree-agent/compare/1.0.7...1.0.8
[1.0.7]: https://github.com/migasfree/migasfree-agent/compare/1.0.6...1.0.7
[1.0.6]: https://github.com/migasfree/migasfree-agent/compare/1.0.5...1.0.6
[1.0.5]: https://github.com/migasfree/migasfree-agent/compare/1.0.4...1.0.5
[1.0.4]: https://github.com/migasfree/migasfree-agent/compare/1.0.3...1.0.4
[1.0.3]: https://github.com/migasfree/migasfree-agent/compare/1.0.2...1.0.3
[1.0.2]: https://github.com/migasfree/migasfree-agent/compare/1.0.1...1.0.2
[1.0.1]: https://github.com/migasfree/migasfree-agent/compare/1.0.0...1.0.1
[1.0.0]: https://github.com/migasfree/migasfree-agent/releases/tag/1.0.0
