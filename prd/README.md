# Migasfree Agent — Product Requirements Document (PRD)

> **Source of Truth:** [`migasfree_agent/agent.py`](../migasfree_agent/agent.py) (`1.4.1`)

## 1. System Overview

**Migasfree Agent** is the secure remote-access component of the Migasfree Systems Management ecosystem. It enables system administrators to manage and access remote devices (Linux and Windows) securely even when they are behind NATs or strict firewalls. The agent achieves this by establishing a persistent WebSocket connection to a central Relay server and multiplexing local system services (such as SSH, VNC, and RDP) as hex-encoded JSON payloads through reverse TCP tunnels.

```mermaid
graph TD
    subgraph Client Machine
        Agent[Migasfree Agent]
        ClientCLI[migasfree CLI]
        SSH[Local SSH:22]
        VNC[Local VNC:5900]
        RDP[Local RDP:3389]
    end
    subgraph Migasfree Infrastructure
        Manager[Migasfree Manager]
        Relay[Migasfree Relay]
    end

    Agent -- "0. conf --json / info id" --> ClientCLI
    Agent -- "1. POST /register (TLS/mTLS)" --> Manager
    Manager -- "2. Relay WS URL" --> Agent
    Agent -- "3. WebSocket Tunnel (TLS/mTLS)" --> Relay
    Relay -- "4. start_tcp_tunnel / execute_command" --> Agent
    Agent -. "5. Local Loopback Forwarding" .-> SSH
    Agent -. "5. Local Loopback Forwarding" .-> VNC
    Agent -. "5. Local Loopback Forwarding" .-> RDP
```

### 1.1 Business Context & Value Proposition

In corporate and public sector fleets, client devices are frequently located behind restrictive networks (NAT, firewalls, custom proxies) making direct inbound administration impossible.

* **TLS / mTLS Security**: Connections use TLS 1.2+ with `Verify_Hostname` support and mutual TLS (mTLS) client certificates provisioned by `migasfree-client`.
* **Zero Firewall Configuration**: Outbound WebSocket reverse tunneling eliminates the need to modify router configurations or open inbound ports.
* **Strict Python 3.6+ Compatibility**: `migasfree-agent` ships alongside `migasfree-client` on legacy managed systems and maintains strict Python 3.6+ runtime compatibility.
* **Decoupled Integration**: Configuration and Computer ID (CID) are retrieved via `migasfree` CLI subprocess calls without importing `migasfree_client` Python modules.

---

## 2. Feature & Architecture Inventory

| # | Feature / Component | Description | Doc Link |
|---|---------------------|-------------|----------|
| 1 | **Mutual TLS (mTLS) & TLS Verification** | Server/client TLS configuration via `migasfree --quiet conf --json`, `Verify_Hostname`, and `StrictSSLCompatAdapter`. | [→](./features/01-mtls-authentication.md) |
| 2 | **Relay Registration & Discovery** | Contacting the Manager (`/manager/v1/private/tunnel/register`) and maintaining Relay WebSocket presence via heartbeats. | [→](./features/02-relay-registration.md) |
| 3 | **WebSocket Tunneling Protocol** | Multiplexing TCP connections (`ssh`, `vnc`, `rdp`) into hex-encoded JSON WebSocket frames with bounded per-tunnel queues. | [→](./features/03-websocket-tunneling.md) |
| 4 | **Secure Remote Command Execution** | Whitelisted execution of `migasfree` commands via `asyncio.create_subprocess_exec` with real-time output streaming. | [→](./features/04-remote-execution.md) |

---

## 3. Appendix Reference Index

* **[Relay & Manager API Inventory](./appendix/api-inventory.md)**: REST API endpoint and WebSocket message schemas.
* **[Troubleshooting & Privilege Matrix](./appendix/troubleshooting-matrix.md)**: Permissions, environment flags, and platform-specific behaviors (Linux vs. Windows).
