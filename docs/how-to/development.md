# How-To: Development & Testing

Guide for developers who want to modify, test, or audit the Migasfree Agent.

## 🛠️ Environment Setup

1. **Clone and Create Venv**:

    ```bash
    git clone https://github.com/migasfree/migasfree-agent.git
    cd migasfree-agent
    python -m venv .venv
    source .venv/bin/activate
    ```

2. **Install Dev Dependencies**:

    ```bash
    pip install -e ".[dev]"
    ```

---

## 🧪 Validating Changes

### Running Tests

The project uses `pytest` for unit and integration testing.

```bash
# Run all tests
pytest

# Run with coverage report
pytest --cov=migasfree_agent
```

### Static Analysis (Linting)

We enforce strict style and type guidelines using `ruff` and `mypy`.

```bash
# Lint check
ruff check migasfree_agent/

# Type check
mypy migasfree_agent/
```

---

## 🏗️ Build System

### Centralized Versioning

The project version is centrally defined in `pyproject.toml`. This is the single source of truth for:

- Python packaging (`pip`).
- Linux packages (`.deb`, `.rpm`).
- Windows WPT executable (`setup_msi.py` / `cx_Freeze`).

To update the version, modify the version in `pyproject.toml`, `packaging/wpt/pms/metadata.json`, `packaging/deb/DEBIAN/control`, and `packaging/rpm/SPECS/migasfree-agent.spec` (`%define version`).

### Generating Packages

The build scripts automate the creation of distributable packages by extracting the version directly from `pyproject.toml`.

#### Linux (Debian & RPM)

```bash
./build.sh [OVERRIDE_VERSION]
```

This generates:

- `dist/migasfree-agent_VERSION_all.deb`
- `dist/migasfree-agent-VERSION-1.noarch.rpm`

#### Windows (WPT Bundle)

```powershell
python packaging/wpt/build_wpt.py
```

This freezes `migasfree-agent.exe` via `cx_Freeze` and generates:

- `packaging/wpt/migasfree-agent-*.tar.gz`

---

## 🖋️ Style & Conventions

### Python Code Style

We follow [PEP 8](https://www.python.org/dev/peps/pep-0008/) with these preferences:

- **Python 3.6+ Compatibility (Mandatory)**: `migasfree-agent` is deployed alongside `migasfree-client` on legacy managed systems, so all runtime code MUST remain strictly compatible with **Python 3.6+**. Because `ruff` (`target-version = "py37"`) and `mypy` (`python_version = "3.10"`) do not catch all 3.7+ APIs automatically, avoid features introduced in Python 3.7+:
  - Use `asyncio.ensure_future()` instead of `asyncio.create_task()`.
  - Use `subprocess.run(..., universal_newlines=True)` instead of `text=True`.
  - Provide an `asyncio.get_event_loop().run_until_complete()` fallback for `asyncio.run()`.
  - Avoid `@dataclass` (stdlib only since Python 3.7) so runtime requires no `dataclasses` backport on legacy RPM/Python 3.6 hosts.
- **Max line length**: 120 characters.
- **Quotes**: Single quotes preferred.
- **Async**: Use `async/await` syntax; handle `asyncio.CancelledError`.

### Type Hints & Docstrings

All public functions must include type hints and Google-style docstrings.

```python
def example(param: int) -> str:
    """Example docstring.
    Args:
        param: Description.
    Returns:
        Description.
    """
```

---

## 📝 Commit Messages

We use [Conventional Commits](https://www.conventionalcommits.org/):
`<type>(<scope>): <subject>`

| Type | Description |
| :--- | :--- |
| `feat` | New feature |
| `fix` | Bug fix |
| `docs` | Documentation updates |
| `style` | Formatting/Style |
| `refactor` | Code refactoring |
| `test` | Adding tests |

---

## 🚀 Pull Request Process

1. **Update branch** with the latest upstream changes.
2. **Run all tests & linters** (`pytest`, `ruff`, `mypy`).
3. **Update documentation** if functionality changed.
4. **Add tests** for new functionality.
5. **Squash and merge** is preferred for clean history.

---

## 🛡️ Security Auditing (Mandatory)

When modifying the tunnel or command execution logic, you MUST:

1. **Audit `asyncio.create_subprocess_exec`**: Do not use `shell=True`. Ensure arguments are sanitized and never passed through a shell interpreter.
2. **Verify mTLS context**: Ensure the systemic CA from `migasfree-client` is used; NEVER bypass certificate verification.
3. **Trace Buffer Sizes**: Monitor `BUFFER_SIZE` impacts on memory during high-load binary transfers.
