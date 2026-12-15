# Feature 01: Mutual TLS (mTLS) & TLS Verification

> **Path:** `migasfree_agent/ssl_config.py` (`SSLConfig`, `StrictSSLCompatAdapter`, `build_tls_context()`), `migasfree_agent/compat.py` (`to_bool()`, `disable_strict_x509_flags()`), `migasfree_agent/config.py` (`load_migasfree_config()`), `migasfree_agent/agent.py` (`_async_main()`)
> **Type:** System Security Requirements
> **Last Updated:** 2026-12-15

## 1. Overview

The Migasfree Agent establishes TLS 1.2+ transport channels with the Migasfree Manager (HTTP REST) and Relay (WebSocket) servers. Rather than generating or managing keys on its own or importing `migasfree_client` Python modules, the agent discovers TLS paths and verification settings via the `migasfree` CLI (`migasfree --quiet conf --json`).

---

## 2. CLI Configuration & Hostname Isolation

At startup, `load_migasfree_config()` executes `migasfree --quiet conf --json` (with `universal_newlines=True` and `SUBPROCESS_TIMEOUT = 15`) and `_async_main()` extracts:

* `server` & `api_protocol`: If `server` lacks a scheme, `{api_protocol}://` (default `https`) is prepended before parsing with `urllib.parse.urlparse`. IPv6 hostnames are bracketed (`[{fqdn}]`) when constructing `manager_url`.
* `ca_file`: Path to the Migasfree CA certificate. When present, `cert.pem` and `key.pem` are resolved inside `os.path.dirname(ca_file)`.
* `verify_hostname`: Boolean (parsed via `to_bool()`, default `True`), matching `Verify_Hostname` in `migasfree-client`.

---

## 3. Verification Policy (`Verify_Hostname` & CA/Client Decoupling)

`SSLConfig` decouples server CA trust (`ca_enabled`) from client certificate authentication (`client_cert_enabled`):

1. **Default (`verify_hostname=True`)**:
   * Sets `ctx.check_hostname = True` and `ctx.verify_mode = ssl.CERT_REQUIRED`.
   * Loads OS default CA certificates (`ctx.load_default_certs(ssl.Purpose.SERVER_AUTH)`) so public/commercial certificates (e.g., Let's Encrypt, GEANT) validate alongside `ca_file` (when `ca_enabled` is `True`).
   * For Manager REST calls (`_fetch_relay_assignment`), uses `verify=self.ssl_config.ca_file` if `ca_enabled`, otherwise `verify=True`.
2. **Trusted Internal Environments (`verify_hostname=False`)**:
   * Logs an explicit MITM warning.
   * Requires a valid `ca_file` on disk (**fails closed** with `ValueError` if missing).
   * Sets `ctx.check_hostname = False`.
   * **Does not** load OS public CAs into `SSLContext` (for both WebSocket `SSLConfig` and HTTP `StrictSSLCompatAdapter`): pins trust strictly to `self.ca_file` (`ctx.verify_mode = ssl.CERT_REQUIRED`).
3. **Client Certificate Authentication (mTLS) & Fail-Closed Boundaries**:
   * When both `cert.pem` and `key.pem` exist (`client_cert_enabled=True`), `ctx.load_cert_chain(...)` and `requests` `cert=(cert_file, key_file)` are attached.
   * When `verify_hostname=True` and a configured `ca_file` does not exist on disk (`ca_enabled=False`), `SSLConfig` falls back to OS default CA certificates (`ssl.CERT_REQUIRED`).
   * If `verify_hostname=False` lacks a valid `ca_file`, if `cert.pem`/`key.pem` are incomplete, or if an existing CA/client cert/key file fails to parse, loading **fails closed** immediately.

---

## 4. Python 3.13+ Strict X.509 Compatibility & Python 3.6+ TLS Floor

* `disable_strict_x509_flags(context)` (`compat.py`) clears `ssl.VERIFY_X509_STRICT` and `ssl.VERIFY_X509_PARTIAL_CHAIN` when present (Python 3.13+) so internal/legacy CAs lacking modern RFC 5280 Key Usage extensions validate cleanly.
* `StrictSSLCompatAdapter(requests.adapters.HTTPAdapter)` delegates `SSLContext` construction to `build_tls_context()`, ensuring identical pinning, X.509 flags, and TLS 1.2+ floor on `https://`.
* `build_tls_context()` enforces TLS 1.2+ using `ssl.TLSVersion.TLSv1_2` on Python 3.7+ or `ssl.OP_NO_SSLv2 | ssl.OP_NO_SSLv3 | ssl.OP_NO_TLSv1 | ssl.OP_NO_TLSv1_1` on Python 3.6.

---

## 5. Key Security Controls & Mappings

| File Type | Resolution Mechanism | Default Linux Path | Default Windows Path |
|-----------|----------------------|--------------------|----------------------|
| **CA Certificate** | `ca_file` from `migasfree --quiet conf --json` | `/var/migasfree-client/mtls/{fqdn}/ca.pem` | `%PROGRAMDATA%\migasfree-client\mtls\{fqdn}\ca.pem` |
| **Client Certificate** | `os.path.join(os.path.dirname(ca_file), 'cert.pem')` | `/var/migasfree-client/mtls/{fqdn}/cert.pem` | `%PROGRAMDATA%\migasfree-client\mtls\{fqdn}\cert.pem` |
| **Client Private Key** | `os.path.join(os.path.dirname(ca_file), 'key.pem')` | `/var/migasfree-client/mtls/{fqdn}/key.pem` | `%PROGRAMDATA%\migasfree-client\mtls\{fqdn}\key.pem` |
