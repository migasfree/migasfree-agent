# Feature 02: Relay Registration & Discovery

> **Path:** `migasfree_agent/config.py` (`load_migasfree_cid()`), `migasfree_agent/agent.py` (`MultiProtocolAgent._fetch_relay_assignment()`, `_register()`, `_heartbeat_loop()`, `connect()`)
> **Type:** Integration & Handshake Protocol
> **Last Updated:** 2026-12-15

## 1. Overview

Before establishing any reverse TCP tunnels, the Migasfree Agent obtains its local Computer ID (`CID`) via `migasfree --quiet info id` and contacts the Migasfree Manager to discover its assigned Relay WebSocket URL.

```mermaid
sequenceDiagram
    participant Agent as Migasfree Agent
    participant Manager as Migasfree Manager (REST)
    participant Relay as Migasfree Relay (WS)

    Note over Agent: Obtain CID via `migasfree --quiet info id`
    Agent->>Manager: POST /manager/v1/private/tunnel/register (TLS/mTLS)
    Manager-->>Agent: 200 OK {"relay": "wss://..."}

    rect rgb(220, 240, 255)
        Note over Agent, Relay: WebSocket Connection & Heartbeat
        Agent->>Relay: WSS Connect (Header X-Agent-ID: <cid>)
        Agent->>Relay: JSON {"type": "register_agent", "id": ..., "mode": "tcp_tunnel", ...}
        loop Every 60s while WS open
            Agent->>Relay: JSON {"type": "register_agent", ...}
        end
    end
```

---

## 2. API Handshake Specifications

### 2.1 The Tunnel Registration Request

* **Endpoint**: `{manager_url}/register` (where `manager_url` is `{protocol}://{host_part}{port_str}/manager/v1/private/tunnel`)
* **HTTP Method**: `POST`
* **Timeout**: `5` seconds
* **Authentication**: Client certificate (`cert.pem`, `key.pem`) when `client_cert_enabled` is `True`; server verification per `ca_file` / `verify_hostname`.

#### Request Payload

```json
{
  "id": 123,
  "name": "workstation-01",
  "services": ["ssh", "vnc"]
}
```

* **`id`**: Integer Computer ID (`CID`) retrieved by `load_migasfree_cid()` (`migasfree --quiet info id`, with `sudo -n` fallback on non-root POSIX), or a UUID string if `MultiProtocolAgent` is instantiated directly with `agent_id=None`.
* **`name`**: Local hostname (`socket.gethostname()`).
* **`services`**: Active local TCP services detected by probing `127.0.0.1:<port>` (`PORT_CHECK_TIMEOUT = 0.5`).

---

## 3. Manager Response & Relay Connection

The Manager returns a JSON object containing the Relay WebSocket URL:

```json
{
  "relay": "wss://relay.example.org/ws/agent"
}
```

Upon receiving `relay`:

1. **WebSocket Handshake**: Connects to `server_url` passing HTTP header `{'X-Agent-ID': str(self.agent_id)}` (`additional_headers` on `websockets` v14+ or `extra_headers` on older versions, detected via `inspect.signature` with version `>= 14` fallback) and `WEBSOCKET_CONFIG` (`ping_interval=20`, `ping_timeout=60`, `close_timeout=10`, `max_size=10**7`).
2. **Registration Frame**: Calls `_register()`, sending:

   ```json
   {
     "type": "register_agent",
     "id": 123,
     "name": "workstation-01 [CID-123]",
     "services": ["ssh"],
     "mode": "tcp_tunnel"
   }
   ```

---

## 4. Reconnection & Lifecycle Cleanup

To survive temporary network outages without spinning tightly against the Manager/Relay:

* **Exponential Backoff with Jitter**: Initial `RECONNECT_DELAY = 5` seconds, doubling on consecutive failed cycles up to `MAX_RECONNECT_DELAY = 60` seconds, plus `random.uniform(0, 1)` seconds of jitter. Even after a clean WebSocket close, the loop sleeps `delay + jitter` before re-registering.
* **Session Teardown**: On WebSocket disconnect (`connect()` `finally` block), `_cleanup_session_resources()` clears `self.websocket = None`, closes all active entries in `self.tcp_tunnels`, and cancels/awaits all pending `self.background_tasks` (including active command subprocesses).

---

## 5. Heartbeat & Redis TTL Expiration

* **Active Connection Heartbeat**: Once connected, `_heartbeat_loop()` wakes every **60 seconds** while `_ws_is_open()` is `True` (checking `.closed` on `websockets` v10–v13 or `.state is State.OPEN` on v14+) and calls `await self._register()`.
* This refreshes agent presence and active local service availability on the Relay.
