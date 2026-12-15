# Appendix B: Platform-Specific Compatibility & Privilege Matrix

> **Type:** Administration & Operations Guide
> **Last Updated:** 2026-12-15

This reference matrix summarizes operational privileges, platform differences (Linux vs. Windows), and troubleshooting strategies.

---

## 1. Cross-Platform Operational Matrix

The agent runs on both Linux and Windows (Python 3.6+ runtime compatibility aligned with `migasfree-client`), utilizing platform-specific service wrappers and loopback routing.

| Operational Aspect | Linux Platform | Windows Platform |
|--------------------|----------------|------------------|
| **Executable/Service** | `systemd` daemon (`migasfree-agent.service`) | Frozen `migasfree-agent.exe` via NSSM / `schtasks` (WPT) or Python service |
| **Configuration Discovery** | `migasfree --quiet conf --json` (reads `/etc/migasfree-client/migasfree.conf`) | `migasfree --quiet conf --json` (resolves `migasfree.exe` via `App Paths` / `%PROGRAMFILES%\migasfree-client\` or `%PROGRAMFILES(X86)%\migasfree-client\` / trusted-root `PATH`) |
| **Client SSL Certificate Path** | Derived from `ca_file` (`/var/migasfree-client/mtls/{fqdn}/`) | Derived from `ca_file` (`%PROGRAMDATA%\migasfree-client\mtls\{fqdn}\`) |
| **Default SSH Port Forward** | `22` (routes to `sshd`) | `22` (routes to OpenSSH Server service) |
| **Desktop screen-sharing** | `5900` (VNC server) | `3389` (Remote Desktop / RDP) |
| **System Privileges Required** | `root` user (falls back to `sudo -n` for `info id`) | `SYSTEM` / Administrator |

---

## 2. Security Privilege Constraints

Remote command executions (`execute_command`) and local socket tunneling require elevated system privileges:

> [!CAUTION]
> **Privilege Escalation Defenses**:
>
> * **Linux**: The agent daemon runs as `root` to execute `migasfree` administrative commands. Execution is strictly restricted to `ALLOWED_COMMANDS = ['migasfree']` via `asyncio.create_subprocess_exec` (`shlex.split`, no shell).
> * **Windows**: The agent service runs under `LocalSystem`. It parses arguments via `_split_windows_command()`, resolves `migasfree.exe` directly from trusted paths, and explicitly **refuses** `.cmd`/`.bat` wrappers during `execute_command` so `cmd.exe /c` is never invoked.

---

## 3. Active Troubleshooting Scenarios

### 3.1 Scenario A: SSL Path Handshake Failure (`https:/migasfree.es` Invalid Path)

* **Symptom**: Certificate lookup fails or URLs have duplicate schemes when `Server` in `migasfree.conf` includes a protocol prefix (`https://migasfree.es`).
* **Root Cause**: Raw string concatenation without `urlparse`.
* **Resolution**: Fixed since `1.0.12` using `urllib.parse.urlparse` (with bracketed IPv6 host handling in `1.5.0+`). Ensure the agent is up to date.

### 3.2 Scenario B: Port Unavailable (`start_tcp_tunnel` Refused / Timeout)

* **Symptom**: The agent logs `Error connecting to local service <service>` and sends `tunnel_closed` when a `start_tcp_tunnel` command arrives.
* **Root Cause**: The local service (`22`, `5900`, `3389`) is not listening on `127.0.0.1`, or connection timed out after `TUNNEL_CONNECT_TIMEOUT` (`5.0`s).
* **Resolution**: Verify the local service daemon is running and accepting connections on `127.0.0.1`.

### 3.3 Scenario C: Internal Self-Signed Certificate Hostname Mismatch

* **Symptom**: TLS verification fails with hostname mismatch against an internal server/relay.
* **Resolution**: Configure `Verify_Hostname = False` in `migasfree-client` (`migasfree conf --verify-hostname false`). The agent reads `verify_hostname` from `migasfree --quiet conf --json` and pins validation strictly to `ca_file` (without trusting OS public CAs).
