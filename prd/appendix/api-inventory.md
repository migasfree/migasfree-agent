# Appendix A: API & WebSocket Message Inventory

> **Type:** API Reference Specs
> **Last Updated:** 2026-12-15

This reference catalog defines the REST API endpoint and WebSocket JSON messages implemented by the `migasfree_agent` package (`agent.py`, `ssl_config.py`, `tunnels.py`, `executor.py`).

---

## 1. REST API Catalog

### 1.1 `POST /manager/v1/private/tunnel/register`

Called by `_fetch_relay_assignment()` against `{manager_url}/register` to request a Relay server assignment.

* **Security**: TLS/mTLS (`cert=(cert_file, key_file)` when `client_cert_enabled`; `verify=ca_file` when `ca_enabled`, omitting OS public CAs in `StrictSSLCompatAdapter` when `verify_hostname=False`; `verify=True` with OS trust fallback when `verify_hostname=True`). Fails closed on HTTP redirects (`allow_redirects=False`) or when `verify_hostname=False` lacks a valid `ca_file`.
* **Timeout**: `5` seconds.

#### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `id` | Integer \| String | Yes | Computer ID (`CID` from `migasfree --quiet info id`, or UUID fallback if `agent_id=None`). |
| `name` | String | Yes | Local system hostname (`socket.gethostname()`). |
| `services` | Array[String] | Yes | Active local TCP services detected on `127.0.0.1` (subset of `["ssh", "vnc", "rdp"]`). |

#### Response Schema (`200 OK`)

```json
{
  "relay": "wss://relay.example.org/ws/agent"
}
```

---

## 2. WebSocket Message Registry

WebSocket handshake includes header `X-Agent-ID: <str(agent_id)>`. All frames are JSON-encoded text strings using `"type"` as the message discriminator.

### 2.1 Agent to Relay (Outbound)

#### 2.1.1 `register_agent`

Sent upon WebSocket connect and every 60 seconds via `_heartbeat_loop()`.

```json
{
  "type": "register_agent",
  "id": 123,
  "name": "workstation-01 [CID-123]",
  "services": ["ssh"],
  "mode": "tcp_tunnel"
}
```

#### 2.1.2 `tunnel_data`

Sends hex-encoded TCP bytes read from a local service socket.

```json
{
  "type": "tunnel_data",
  "tunnel_id": "c1f7b88e-4a6c-482a-bc96-189fdf2ab765",
  "origin": "agent",
  "data": "5353482d322e30"
}
```

#### 2.1.3 `tunnel_closed`

Notifies the Relay that a tunnel was closed or failed to open.

```json
{
  "type": "tunnel_closed",
  "tunnel_id": "c1f7b88e-4a6c-482a-bc96-189fdf2ab765"
}
```

#### 2.1.4 `exec_output`

Streams incrementally decoded UTF-8 output chunks from `stdout` or `stderr` (`STREAM_READ_SIZE = 8192`).

```json
{
  "type": "exec_output",
  "exec_id": "e2f7b88e-4a6c-482a-bc96-189fdf2ab765",
  "stream": "stdout",
  "data": "Synchronizing...\n"
}
```

#### 2.1.5 `exec_complete`

```json
{
  "type": "exec_complete",
  "exec_id": "e2f7b88e-4a6c-482a-bc96-189fdf2ab765",
  "exit_code": 0
}
```

#### 2.1.6 `exec_error`

```json
{
  "type": "exec_error",
  "exec_id": "e2f7b88e-4a6c-482a-bc96-189fdf2ab765",
  "error": "Command \"rm\" not allowed. Allowed: migasfree"
}
```

---

### 2.2 Relay to Agent (Inbound)

#### 2.2.1 `start_tcp_tunnel`

```json
{
  "type": "start_tcp_tunnel",
  "tunnel_id": "c1f7b88e-4a6c-482a-bc96-189fdf2ab765",
  "service": "ssh",
  "client_cn": "admin@migasfree.org"
}
```

#### 2.2.2 `tunnel_data`

```json
{
  "type": "tunnel_data",
  "tunnel_id": "c1f7b88e-4a6c-482a-bc96-189fdf2ab765",
  "data": "5353482d322e30"
}
```

#### 2.2.3 `close_tcp_tunnel`

```json
{
  "type": "close_tcp_tunnel",
  "tunnel_id": "c1f7b88e-4a6c-482a-bc96-189fdf2ab765"
}
```

#### 2.2.4 `execute_command`

```json
{
  "type": "execute_command",
  "exec_id": "e2f7b88e-4a6c-482a-bc96-189fdf2ab765",
  "command": "migasfree sync",
  "client_cn": "admin@migasfree.org"
}
```
