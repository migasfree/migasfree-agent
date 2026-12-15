# Reference: Python API & Protocol

Detailed technical reference for the Migasfree Agent's internal APIs and WebSocket communication protocol (`migasfree_agent/` package: `agent.py`, `ssl_config.py`, `tunnels.py`, `executor.py`, `config.py`, `compat.py`, re-exported from `migasfree_agent.agent`).

## 🐍 Python Logic (Agent Core)

### `MultiProtocolAgent`

The central class managing connections, tunnels, and command execution.

#### Initialization

```python
class MultiProtocolAgent:
    def __init__(
        self,
        manager_url: str,
        ssl_config: SSLConfig,
        agent_id: Optional[Union[int, str]] = None,
        project: Optional[str] = None,
        services: Optional[Dict[str, int]] = None,
    ):
```

| Parameter | Type | Required | Description |
| :--- | :--- | :--- | :--- |
| `manager_url` | `str` | Yes | Migasfree Manager tunnel base URL (e.g. `https://server/manager/v1/private/tunnel`) |
| `ssl_config` | `SSLConfig` | Yes | Security context (`Verify_Hostname`, CA, and optional mTLS client certs) |
| `agent_id` | `Optional[Union[int, str]]` | No | Computer ID (`CID`), defaulting to `str(uuid.uuid4())` if omitted |
| `project` | `Optional[str]` | No | Project name from `migasfree` config (defaults to `'Unknown'`) |
| `services` | `Optional[Dict[str, int]]` | No | Map of TCP service names to ports (defaults to `DEFAULT_SERVICES`) |

#### Key Methods & Entrypoints

| Symbol | Return Type | Description |
| :--- | :--- | :--- |
| `connect()` | `None` | Main connection loop with exponential backoff + jitter, WebSocket handshake (`X-Agent-ID`), `_heartbeat_loop()`, `_handle_messages()`, and `_cleanup_session_resources()`. |
| `close()` | `None` | Closes the persistent `requests.Session`. |
| `_heartbeat_loop()` | `None` | Sends `register_agent` frames every 60 seconds while `_ws_is_open()` is `True`. |

### Module Entrypoints & Helpers (`config.py`, `agent.py`)

| Symbol | Return Type | Description |
| :--- | :--- | :--- |
| `get_migasfree_executable()` | `str` | Resolves `migasfree` on POSIX or trusted `migasfree.exe` on Windows (`App Paths`, `%PROGRAMFILES%\migasfree-client\`, `%PROGRAMFILES(X86)%\migasfree-client\`, trusted `PATH` fallback). |
| `load_migasfree_config()` | `dict` | Runs `migasfree --quiet conf --json` (`universal_newlines=True`, `timeout=SUBPROCESS_TIMEOUT`). |
| `load_migasfree_cid()` | `int` | Runs `migasfree --quiet info id` (with `sudo -n` fallback on non-root POSIX). |
| `main()` | `None` | Synchronous CLI entrypoint (`[project.scripts]`) configuring `ProactorEventLoop` on Windows `< 3.8` or dispatching `_async_main()` via `asyncio.run()` (Python 3.7+) / `run_until_complete()` (Python 3.6). |

---

### Data Models (Internal State)

The agent uses plain Python classes (`__init__`) compatible with **Python 3.6+** stdlib (no external `dataclasses` dependency) to track state.

#### `TunnelInfo`

Information for an active, persistent TCP-to-WebSocket bridge (`migasfree_agent/tunnels.py`):

```python
class TunnelInfo:
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    service: str
    port: int
    start_time: float
    client_cn: Optional[str] = None
    write_queue: Optional[asyncio.Queue] = None
    writer_task: Optional[asyncio.Task] = None
    queued_bytes: int = 0
```

#### `SSLConfig`

Security context and TLS/mTLS credential management (`migasfree_agent/ssl_config.py`):

```python
class SSLConfig:
    fqdn: str
    key_file: str
    cert_file: str
    ca_file: str
    verify_hostname: bool = True
    ca_enabled: bool
    client_cert_enabled: bool
    mtls_enabled: bool
    context: ssl.SSLContext
```

---

## 🌐 WebSocket Protocol Reference

All messages are JSON-encoded text strings using `"type"` as the discriminator. Binary TCP payloads are hex-encoded (`data.hex()` / `bytes.fromhex()`).

### Agent -> Relay (Outgoing)

| Type | Description | Mandatory Fields |
| :--- | :--- | :--- |
| `register_agent` | Hello / heartbeat frame | `id`, `name`, `services`, `mode` (`"tcp_tunnel"`) |
| `tunnel_data` | Forwarded binary data | `tunnel_id`, `origin` (`"agent"`), `data` (hex) |
| `tunnel_closed` | Bridge closed or rejected | `tunnel_id` |
| `exec_output` | CLI `stdout`/`stderr` UTF-8 chunk | `exec_id`, `stream`, `data` |
| `exec_complete` | Process finished | `exec_id`, `exit_code` |
| `exec_error` | Execution validation/runtime error | `exec_id`, `error` |

### Relay -> Agent (Incoming)

| Type | Description | Resulting Action |
| :--- | :--- | :--- |
| `start_tcp_tunnel` | Controller request | Open loopback TCP connection and spawn reader/writer tasks |
| `tunnel_data` | Controller traffic | Enqueue decoded bytes into per-tunnel `asyncio.Queue` |
| `close_tcp_tunnel` | Controller disconnect | Close TCP socket, cancel writer task, and send `tunnel_closed` |
| `execute_command` | Remote CLI request | Parse via `shlex.split(..., posix=True)` (POSIX) / `_split_windows_command()` (Windows), check `ALLOWED_COMMANDS`, execute `migasfree` without shell |

---

## 📍 Network Endpoints

### Manager API

The discovery endpoint that assigns agents to relays (`_fetch_relay_assignment()`):

- **URL**: `/manager/v1/private/tunnel/register` (`{manager_url}/register`)
- **Method**: `POST`
- **Payload**: `{"id": <agent_id>, "name": <hostname>, "services": [...]}`
- **Response**: `{"relay": "wss://..."}`
- **Auth / TLS**: Sends `cert=(cert_file, key_file)` when `client_cert_enabled` is `True`; verifies server with `ca_file` when `ca_enabled` (omitting OS public CAs in `StrictSSLCompatAdapter` when `verify_hostname=False`), or the OS trust store when `verify_hostname=True`. Fails closed on HTTP redirects (`allow_redirects=False`) or when `verify_hostname=False` lacks a valid `ca_file`.

---

## ⚙️ Static Configuration (Constants)

| Constant | Default | Description |
| :--- | :--- | :--- |
| `DEFAULT_SERVICES` | `{'ssh': 22, 'vnc': 5900, 'rdp': 3389}` | Supported TCP tunnel services |
| `RECONNECT_DELAY` | `5` | Initial reconnect delay (seconds) |
| `MAX_RECONNECT_DELAY` | `60` | Maximum exponential backoff delay (seconds) |
| `ALLOWED_COMMANDS` | `['migasfree']` | Whitelist for remote execution |
| `PORT_CHECK_TIMEOUT` | `0.5` | Timeout to probe local TCP service ports (seconds) |
| `TUNNEL_CONNECT_TIMEOUT` | `5.0` | Timeout for `asyncio.open_connection` (seconds) |
| `TUNNEL_CLOSE_TIMEOUT` | `2.0` | Timeout for `writer.wait_closed()` teardown (seconds) |
| `SUBPROCESS_TIMEOUT` | `15` | Timeout for `migasfree conf` / `info id` startup calls (seconds) |
| `COMMAND_EXEC_TIMEOUT` | `1800` | Maximum runtime for remote `execute_command` (seconds) |
| `MAX_CONCURRENT_TUNNELS` | `50` | Maximum simultaneous active TCP tunnels |
| `MAX_CONCURRENT_COMMANDS` | `10` | Maximum simultaneous background commands |
| `TUNNEL_WRITE_QUEUE_SIZE` | `256` | Bounded per-tunnel write queue capacity (messages) |
| `TUNNEL_WRITE_QUEUE_MAX_BYTES` | `4194304` (`4 MiB`) | Bounded per-tunnel write queue memory limit (bytes) |
| `STREAM_READ_SIZE` | `8192` | Remote command `stdout`/`stderr` incremental read size (bytes) |
| `BUFFER_SIZE` | `8192` | TCP read chunk size (bytes) |
| `WEBSOCKET_CONFIG` | `ping_interval=20, ping_timeout=60, close_timeout=10, max_size=10**7` | Default kwargs passed to `websockets.connect()` |
