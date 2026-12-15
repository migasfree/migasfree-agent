# Architecture: Deep Dive

This document explains the internal design and lifecycle of the Migasfree Agent (`migasfree_agent/` package, orchestrated via `migasfree_agent/agent.py`). It's intended for developers and maintainers who want to understand how the agent bridges network boundaries using WebSocket tunneling while preserving strict Python 3.6+ compatibility alongside `migasfree-client`.

## 🏗️ High-Level Component Model

The Migasfree Agent is an asynchronous Python application designed to create secure TCP tunnels through persistent WebSocket connections. It operates within a three-tier architecture comprising the **Manager** (for discovery), the **Relay** (for traffic routing), and the **Agent** itself.

### System Context

```mermaid
graph TD
    subgraph "External Control Plane"
        Manager[Migasfree Manager<br/>REST API]
        Relay[Relay Server<br/>WebSocket]
    end

    subgraph "Local Corporate Network"
        subgraph "Endpoint with Agent"
            Agent[Migasfree Agent]
            ClientCLI[migasfree CLI]
        end

        subgraph "Local Services"
            SSH[SSH :22]
            VNC[VNC :5900]
            RDP[RDP :3389]
        end
    end

    Agent -- "0. conf --json / info id" --> ClientCLI
    Agent -- "1. POST /manager/v1/private/tunnel/register" --> Manager
    Manager -- "2. Relay Assignment" --> Agent
    Agent -- "3. WSS Connect (TLS/mTLS)" --> Relay
    Relay -- "4. Tunnel / Exec Frames" --> Agent
    Agent -- "5. TCP Forwarding" --> SSH
    Agent -- "5. TCP Forwarding" --> VNC
    Agent -- "5. TCP Forwarding" --> RDP
```

---

## 🔄 Lifecycle and Flows

### 🎢 Tunnel Establishment Flow

```mermaid
sequenceDiagram
    participant A as Migasfree Agent
    participant M as Manager (REST)
    participant R as Relay (WebSocket)
    participant S as Local Service (SSH/VNC/RDP)

    Note over A, S: Phase 1: Registration
    A->>M: POST /manager/v1/private/tunnel/register
    M-->>A: 200 OK {"relay": "wss://..."}

    Note over A, S: Phase 2: Connection
    A->>R: WSS Connect (Header X-Agent-ID)
    A->>R: JSON type: "register_agent"

    Note over A, S: Phase 3: Tunneling
    R->>A: JSON type: "start_tcp_tunnel"
    A->>S: TCP connect (127.0.0.1:port)
    S-->>A: Raw Binary
    A->>R: JSON type: "tunnel_data" (hex)
    R-->>A: JSON type: "tunnel_data" (hex)
    A->>S: Enqueued Raw Binary (via asyncio.Queue)
```

---

## 📊 Data & State Model

### Entity-Relationship: Agent State

```mermaid
erDiagram
    MultiProtocolAgent ||--o{ TunnelInfo : "manages (keyed by tunnel_id)"
    MultiProtocolAgent ||--|| SSLConfig : configures

    TunnelInfo {
        StreamReader reader
        StreamWriter writer
        string service
        int port
        float start_time
        string client_cn
        Queue write_queue
        Task writer_task
        int queued_bytes
    }

    SSLConfig {
        string fqdn
        string key_file
        string cert_file
        string ca_file
        bool verify_hostname
        bool ca_enabled
        bool client_cert_enabled
        bool mtls_enabled
        SSLContext context
    }
```

---

## 🛡️ Security Posture

### TLS & mTLS Verification (`Verify_Hostname` & Fail-Closed Loading)

1. **Configuration Discovery**: `load_migasfree_config()` executes `migasfree --quiet conf --json` (`universal_newlines=True`) to obtain `server`, `api_protocol`, `ca_file`, and `verify_hostname` (matching `Verify_Hostname` in `migasfree-client`, defaulting to `True`). Client `cert.pem` and `key.pem` are resolved from `os.path.dirname(ca_file)`.
2. **Hostname & CA Verification**:
   - When `verify_hostname=True` (default), `ctx.check_hostname = True` and `ctx.verify_mode = ssl.CERT_REQUIRED`, trusting OS default CAs plus `ca_file` (if present).
   - When `verify_hostname=False`, `ctx.check_hostname = False` and the agent logs a warning; a valid `ca_file` is mandatory (fail closed otherwise), and both `SSLConfig` and `StrictSSLCompatAdapter` build contexts via `build_tls_context()` without loading OS public CAs so trust is pinned strictly to `ca_file`.
3. **Client Certificate Decoupling & Fail-Closed**: Missing client certificates (`cert.pem`/`key.pem` both absent) do not disable server CA verification. If `ca_file` is invalid, `Verify_Hostname=False` has no `ca_file`, or only one of `cert.pem`/`key.pem` exists, `SSLConfig` fails closed immediately.
4. **Python 3.13+ Compatibility**: `disable_strict_x509_flags()` (`compat.py`) clears `VERIFY_X509_STRICT` and `VERIFY_X509_PARTIAL_CHAIN` inside `build_tls_context()` (`ssl_config.py`) for legacy internal CAs.

### Command Execution

Remote commands are strictly restricted:

- **Whitelist Enforcement**: `ALLOWED_COMMANDS = ['migasfree']` is the single source of truth.
- **No-Shell Execution**: Arguments are split with `shlex.split()` and invoked via `asyncio.create_subprocess_exec` (`stdin=DEVNULL`).
- **Windows Wrapper Defense**: `get_migasfree_executable()` (`config.py`) resolves `migasfree.exe` starting from trusted install locations (`App Paths`, `%PROGRAMFILES%\migasfree-client\`, `%PROGRAMFILES(X86)%\migasfree-client\`) before filtered `PATH` lookup. `CommandExecutor.execute()` (`executor.py`) refuses `.cmd`/`.bat` wrappers so `cmd.exe /c` is never invoked.

---

## 🚦 Error Handling & Resilience

### Reconnection Strategy

```mermaid
stateDiagram-v2
    [*] --> Registering
    Registering --> Connecting : Relay URL obtained
    Registering --> Registering : Failure (Backoff 5s..60s + jitter)

    Connecting --> Operational : WS Open
    Connecting --> Registering : Failure (Cleanup + Backoff)

    Operational --> Operational : Handling Tunnels & Commands
    Operational --> Registering : WS Close / Error (Cleanup + Delay)
```

- **Backoff with Jitter**: Starts at `RECONNECT_DELAY = 5` seconds and doubles up to `MAX_RECONNECT_DELAY = 60` seconds with `random.uniform(0, 1)` jitter. Even after a normal WebSocket close, the loop sleeps before re-registering to prevent spin loops.

### Connection Health & Heartbeat

1. **Periodic WS Heartbeats**: While `_ws_is_open()` is `True`, `_heartbeat_loop()` sends `register_agent` every **60 seconds** to keep presence and active local TCP services updated on the Relay.
2. **Per-Message Isolation**: `_handle_messages()` handles malformed JSON or non-dict payloads per frame without dropping the WebSocket session.

### Resource Cleanup & Backpressure

- **Disconnect Teardown**: On WebSocket disconnect, `_cleanup_session_resources()` clears `self.websocket = None`, closes every active tunnel in `self.tcp_tunnels`, cancels pending `self.background_tasks`, and terminates/kills any running `execute_command` subprocesses.
- **No Head-of-Line Blocking**: Inbound `tunnel_data` is pushed via `put_nowait` onto a bounded per-tunnel `asyncio.Queue` (`TUNNEL_WRITE_QUEUE_SIZE = 256`, `TUNNEL_WRITE_QUEUE_MAX_BYTES = 4 MiB`) drained by `TunnelManager.forward_ws_to_service()` (`tunnels.py`); slow tunnels that overflow the queue are closed cleanly without stalling other tunnels.
- **Shutdown**: `main()` catches `KeyboardInterrupt` and `_async_main()` closes `agent.session` in a `finally` block.

### Unregistered Client Behavior

If the local machine is not yet registered with Migasfree (or `migasfree` CLI fails):

1. `load_migasfree_config()` or `load_migasfree_cid()` raises `RuntimeError` during startup.
2. Under `systemd` (`Restart=always`, `RestartSec=5`), the service exits and restarts periodically until the computer is registered (e.g., after `migasfree sync`). Missing client mTLS certificates alone log a warning and run in standard TLS mode (still verifying the server per `ca_file` / `Verify_Hostname`).
