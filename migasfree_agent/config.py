"""Migasfree CLI configuration, CID discovery, and executable resolution."""

import json
import logging
import os
import shutil
import subprocess
import sys
from contextlib import suppress
from typing import Optional

logger = logging.getLogger(__name__)

SUBPROCESS_TIMEOUT = 15


def find_windows_migasfree_exe() -> Optional[str]:
    """Resolves migasfree.exe directly on Windows without falling back to .cmd shims."""
    exe_in_path = shutil.which('migasfree.exe')
    if exe_in_path:
        return exe_in_path

    if sys.platform == 'win32':
        with suppress(OSError, ImportError):
            import winreg

            app_paths_key = r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\migasfree.exe'
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, app_paths_key) as key:
                value, _ = winreg.QueryValueEx(key, '')
                if isinstance(value, str) and os.path.isfile(value):
                    return value

    for env_key in ('PROGRAMFILES', 'PROGRAMFILES(X86)'):
        base_dir = os.environ.get(env_key)
        if base_dir:
            candidate = os.path.join(base_dir, 'migasfree-client', 'migasfree.exe')
            if os.path.isfile(candidate):
                return candidate

    return None


def get_migasfree_executable() -> str:
    """Returns the executable path/name for migasfree CLI, preferring direct binaries over .cmd shims."""
    if sys.platform != 'win32':
        return 'migasfree'

    exe_path = find_windows_migasfree_exe()
    if exe_path:
        return exe_path

    fallback = shutil.which('migasfree')
    return fallback or 'migasfree'


def load_migasfree_config() -> dict:
    """Invokes migasfree CLI to obtain configuration in JSON format without importing client modules."""
    try:
        executable = get_migasfree_executable()
        result = subprocess.run(
            [executable, '--quiet', 'conf', '--json'],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=SUBPROCESS_TIMEOUT,
            check=True,
        )
        config = json.loads(result.stdout)
        if isinstance(config, dict):
            return config
        raise ValueError('Invalid JSON structure returned by migasfree conf.')
    except Exception as e:
        logger.error(f'Failed to get configuration from migasfree: {e}')
        raise RuntimeError('migasfree command is not available or failed to execute.') from e


def load_migasfree_cid() -> int:
    """Invokes migasfree CLI to obtain the local computer ID (CID)."""
    executable = get_migasfree_executable()
    commands = [
        [executable, '--quiet', 'info', 'id'],
    ]
    is_root = hasattr(os, 'geteuid') and os.geteuid() == 0
    if sys.platform != 'win32' and not is_root:
        commands.append(['sudo', '-n', executable, '--quiet', 'info', 'id'])

    for cmd in commands:
        try:
            result = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                timeout=SUBPROCESS_TIMEOUT,
                check=True,
            )
            return int(result.stdout.strip())
        except Exception as e:
            logger.debug(f'Failed to obtain CID via {cmd}: {e}')

    raise RuntimeError('Failed to obtain CID via migasfree info id.')
