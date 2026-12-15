"""Migasfree CLI configuration, CID discovery, and executable resolution."""

import json
import logging
import os
import shutil
import subprocess
import sys
from contextlib import suppress
from typing import List, Optional

logger = logging.getLogger(__name__)

SUBPROCESS_TIMEOUT = 15


def _trusted_system_roots() -> List[str]:
    roots: List[str] = []
    for env_key in ('PROGRAMFILES', 'PROGRAMFILES(X86)'):
        val = os.environ.get(env_key)
        if val:
            roots.append(os.path.abspath(val))
    for env_key in ('SYSTEMROOT', 'WINDIR'):
        val = os.environ.get(env_key)
        if val:
            base = os.path.abspath(val)
            roots.append(os.path.join(base, 'System32'))
            roots.append(os.path.join(base, 'SysWOW64'))
    return roots


def _is_under_trusted_root(candidate_path: str) -> bool:
    abs_dir = os.path.abspath(os.path.dirname(candidate_path))
    for root in _trusted_system_roots():
        try:
            if os.path.commonpath([os.path.normcase(root), os.path.normcase(abs_dir)]) == os.path.normcase(root):
                return True
        except ValueError:
            continue
    return False


def _which_no_cwd(exe_name: str) -> Optional[str]:
    raw_path = os.environ.get('PATH', '')
    clean_entries = []
    for raw_entry in raw_path.split(os.pathsep):
        entry = raw_entry.strip().strip('"')
        if entry and os.path.isabs(entry):
            clean_entries.append(entry)
    if not clean_entries:
        return None
    if sys.platform == 'win32':
        for entry in clean_entries:
            candidate = os.path.join(entry, exe_name)
            if os.path.isfile(candidate):
                return candidate
        return None
    return shutil.which(exe_name, path=os.pathsep.join(clean_entries))


def find_windows_migasfree_exe() -> Optional[str]:
    """Resolves migasfree.exe directly from trusted locations on Windows without .cmd shims."""
    if sys.platform == 'win32':
        with suppress(OSError, ImportError):
            import winreg

            app_paths_key = r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\migasfree.exe'
            access = winreg.KEY_READ | getattr(winreg, 'KEY_WOW64_64KEY', 0)
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, app_paths_key, 0, access) as key:
                value, _ = winreg.QueryValueEx(key, '')
                if isinstance(value, str):
                    candidate_reg = os.path.expandvars(value.strip().strip('"'))
                    if candidate_reg and candidate_reg.lower().endswith('.exe') and os.path.isfile(candidate_reg):
                        return candidate_reg

    for env_key in ('PROGRAMFILES', 'PROGRAMFILES(X86)'):
        base_dir = os.environ.get(env_key)
        if base_dir:
            candidate = os.path.join(base_dir, 'migasfree-client', 'migasfree.exe')
            if os.path.isfile(candidate):
                return candidate

    roots = _trusted_system_roots()
    exe_in_path = _which_no_cwd('migasfree.exe')
    if exe_in_path and roots and _is_under_trusted_root(exe_in_path):
        return exe_in_path

    return None


def get_migasfree_executable() -> str:
    """Returns the executable path/name for migasfree CLI, preferring trusted direct binaries."""
    if sys.platform != 'win32':
        for candidate in ('/usr/bin/migasfree', '/usr/local/bin/migasfree'):
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        return _which_no_cwd('migasfree') or 'migasfree'

    exe_path = find_windows_migasfree_exe()
    if exe_path:
        return exe_path

    raise FileNotFoundError('Trusted migasfree.exe executable not found on Windows.')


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
            encoding='utf-8',
            errors='replace',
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
    try:
        executable = get_migasfree_executable()
    except Exception as e:
        raise RuntimeError(f'Failed to locate migasfree executable for CID discovery: {e}') from e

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
                encoding='utf-8',
                errors='replace',
                timeout=SUBPROCESS_TIMEOUT,
                check=True,
            )
            return int(result.stdout.strip())
        except Exception as e:
            logger.debug(f'Failed to obtain CID via {cmd}: {e}')

    raise RuntimeError('Failed to obtain CID via migasfree info id.')
