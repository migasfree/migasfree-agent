# How-To Guides: Support & Deployment

Practical guides for deploying the Migasfree Agent across different platforms and environments.

## 🛠️ Deploying the Agent

### Linux (Systemd)

1. **Install the package**:

   ```bash
   sudo dpkg -i migasfree-agent_*.deb   # Debian/Ubuntu
   sudo rpm -ivh migasfree-agent-*.rpm  # RHEL/Fedora
   ```

2. **Enable and start the service**:

   ```bash
   sudo systemctl enable migasfree-agent
   sudo systemctl start migasfree-agent
   ```

3. **Verify the status**:

   ```bash
   sudo systemctl status migasfree-agent
   sudo journalctl -u migasfree-agent -f
   ```

### Windows (WPT & NSSM Service)

The agent on Windows is distributed as a frozen standalone executable (`migasfree-agent.exe`) via **WPT** (`windows-package-tool`), which automatically registers the executable in Windows App Paths and configures the service via **NSSM** (falling back to `schtasks` if NSSM is not installed).

#### Automatic Install (WPT)

Run as **Administrator**:

```cmd
wpt install migasfree-agent
```

#### Manual Configuration

If you prefer manual setup:

1. **Copy the agent package and create a launcher**:

    ```cmd
    mkdir "%PROGRAMDATA%\migasfree-agent\migasfree_agent"
    copy migasfree_agent\*.py "%PROGRAMDATA%\migasfree-agent\migasfree_agent\"
    echo from migasfree_agent.agent import main > "%PROGRAMDATA%\migasfree-agent\migasfree-agent"
    echo main() >> "%PROGRAMDATA%\migasfree-agent\migasfree-agent"
    ```

2. **Configure NSSM**:

    ```cmd
    nssm install migasfree-agent python "%PROGRAMDATA%\migasfree-agent\migasfree-agent"
    nssm set migasfree-agent AppDirectory "%PROGRAMDATA%\migasfree-agent"
    nssm set migasfree-agent DisplayName "Migasfree Agent"
    nssm start migasfree-agent
    ```

---

## 🔧 Configuring the Agent

The agent is designed to be **Zero-Config** for most environments, inheriting its settings from the `migasfree-client` ecosystem.

### Centralized Configuration

- **Linux**: `/etc/migasfree-client/migasfree.conf`
- **Windows**: `%PROGRAMDATA%\migasfree-client\migasfree.conf`

The agent automatically discovers:

- The **Manager Server URL**.
- **mTLS certificates** (Client cert, Private key, and CA).
- The **Computer ID (CID)**.

---

## 🏗️ Building from Source

### Building Linux Packages (.deb / .rpm)

Requires `dpkg-deb` and `rpmbuild`.

```bash
chmod +x build.sh
./build.sh 1.5.0  # Optional: specify version
```

The resulting packages will be in the `dist/` directory.

### Building Windows WPT Package

Run on a Windows machine with Python 3.12+, `cx_Freeze`, and `wpt` installed:

```cmd
python packaging\wpt\build_wpt.py
```

The resulting WPT package archive will be generated in `packaging\wpt\`.

---

## 🔬 Troubleshooting common issues

| Issue | Check | Solution |
| :--- | :--- | :--- |
| **"Manager error: 401"** | Client certs | Check if `migasfree-client` is registered. |
| **"Manager error: ..."** | Manager / client certs | Verify Manager reachability and check if `migasfree-client` is registered. |
| **"Error connecting to local service vnc: ..."** | Local service | Ensure `vnc-server` is running and listening on `127.0.0.1:5900`. |
| **"Trusted migasfree.exe executable not found on Windows"** | Trusted install path | Ensure `migasfree.exe` is installed under `%PROGRAMFILES%\migasfree-client\migasfree.exe` or registered in `App Paths`. |
| **"TLS hostname verification failed"** | Internal self-signed cert | Set `Verify_Hostname = False` in `migasfree-client` (`migasfree conf --verify-hostname false`) so the agent pins strictly to `ca_file`. |
| **"Refusing to execute batch wrapper"** | Windows `migasfree.cmd` | Ensure `migasfree.exe` is installed (`%PROGRAMFILES%\migasfree-client\migasfree.exe` or `App Paths`). |
| **"Command completed with exit code 1: migasfree sync"** | Administrator privileges | Run manual commands from an **Elevated Command Prompt** or deploy as an **NSSM Windows Service**. |
