# Feature 03: WebSocket Tunneling Protocol

> **Path:** `migasfree_agent/tunnels.py` (`TunnelManager.open_tunnel`, `forward_service_to_ws`, `forward_ws_to_service`, `write_tunnel`, `close_tunnel`) & `migasfree_agent/agent.py` (`MultiProtocolAgent._handle_messages`, `_cleanup_session_resources`)
> **Type:** Networking & Stream Encapsulation
> **Last Updated:** 2026-12-15

## 1. Overview

The core function of the Migasfree Agent is reverse TCP tunneling. It multiplexes multiple concurrent local TCP connections over a single persistent WebSocket using JSON text frames with **hex-encoded** binary payloads.

```mermaid
graph LR
    subgraph Remote Administrator
        Browser[Web Browser / Console]
    end
    subgraph Migasfree Relay
        RelayWS[Relay Server]
    end
    subgraph Client Machine
        Agent[Migasfree Agent]
        LocalPort["Local Service (127.0.0.1:22 / 5900 / 3389)"]
    end

    Browser -- Raw TCP --> RelayWS
    RelayWS -- "JSON Text Frames (hex data)" --> Agent
    Agent -- Raw TCP --> LocalPort
```

---

## 2. Multi-Protocol Service Port Matrix

`DEFAULT_SERVICES` maps supported TCP tunnel service names to local loopback ports:

| Service Name | Default Port | Target Local Service | Purpose |
|--------------|--------------|----------------------|---------|
| `ssh` | `22` | OpenSSH (`sshd`) | Secure remote shell access & file transfers |
| `vnc` | `5900` | Local VNC Server | Desktop screen-sharing |
| `rdp` | `3389` | Remote Desktop Service | Native Windows desktop sharing |

Non-TCP capabilities (such as remote execution via `execute_command`) do not appear in `DEFAULT_SERVICES`; `TunnelManager.open_tunnel()` rejects unknown services or ports `<= 0`.

---

## 3. Tunnel Packet Protocol (JSON Frame Schemas)

All tunnel operations use the `"type"` discriminator over JSON WebSocket messages.

### 3.1 `start_tcp_tunnel` (Inbound: Relay -> Agent)

```json
{
  "type": "start_tcp_tunnel",
  "tunnel_id": "c1f7b88e-4a6c-482a-bc96-189fdf2ab765",
  "service": "ssh",
  "client_cn": "admin@migasfree.org"
}
```

* **`tunnel_id`**: Non-empty string uniquely identifying the tunnel session. Duplicate or empty IDs are ignored/rejected.
* **`service`**: Target service key in `self.services` (defaults to `'ssh'`).
* **`client_cn`**: Optional administrator certificate Common Name for audit logging.

### 3.2 `tunnel_data` (Bi-directional Data Payload)

Binary TCP chunks (`BUFFER_SIZE = 8192`) are hex-encoded (`data.hex()` / `bytes.fromhex(data_hex)`).

* **Outbound (Agent -> Relay)**:

```json
{
  "type": "tunnel_data",
  "tunnel_id": "c1f7b88e-4a6c-482a-bc96-189fdf2ab765",
  "origin": "agent",
  "data": "5353482d322e30"
}
```

* **Inbound (Relay -> Agent)**:

```json
{
  "type": "tunnel_data",
  "tunnel_id": "c1f7b88e-4a6c-482a-bc96-189fdf2ab765",
  "data": "5353482d322e30"
}
```

### 3.3 `close_tcp_tunnel` / `tunnel_closed` (Closure)

* **Inbound (`close_tcp_tunnel`)**: Instructs the agent to close the local socket for `tunnel_id`.
* **Outbound (`tunnel_closed`)**: Sent when the local socket closes, fails to connect (`OSError` / timeout), exceeds capacity, or hits backpressure overflow:

```json
{
  "type": "tunnel_closed",
  "tunnel_id": "c1f7b88e-4a6c-482a-bc96-189fdf2ab765"
}
```

---

## 4. Concurrency, Backpressure & Lifecycle Controls

* **Bounded Concurrency**: `MAX_CONCURRENT_TUNNELS = 50`; `asyncio.open_connection('127.0.0.1', port)` is bounded by `TUNNEL_CONNECT_TIMEOUT = 5.0` seconds.
* **No Head-of-Line Blocking**: Each tunnel maintains a bounded `asyncio.Queue(maxsize=TUNNEL_WRITE_QUEUE_SIZE)` (`256` chunks) and byte limit (`TUNNEL_WRITE_QUEUE_MAX_BYTES = 4 MiB`) drained asynchronously by `TunnelManager.forward_ws_to_service()`. If a slow local service overflows either limit, the agent closes that tunnel without stalling `_handle_messages()` or other tunnels.
* **Malformed Frame Isolation**: `_handle_messages()` catches per-message `json.JSONDecodeError` / schema errors and ignores invalid frames without dropping the WebSocket session.
* **Disconnect Cleanup**: `_cleanup_session_resources()` closes all open `tcp_tunnels` and cancels all background forwarding tasks on WebSocket disconnect.
* **WebSocket Frame Limit**: `WEBSOCKET_CONFIG['max_size'] = 10**7` (10 MB).
