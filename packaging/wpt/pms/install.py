import os
import shutil
import stat
import subprocess
import sys
import time
from contextlib import suppress
from typing import List, Optional

# Windows HKLM App Paths key location
APP_PATHS_BASE = r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths'
EXE_NAME = 'migasfree-agent.exe'
SHIM_NAME = 'migasfree-agent.cmd'
SERVICE_NAME = 'migasfree-agent'


def _trusted_system_roots() -> list:
    roots = []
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


def _is_under_trusted_root(candidate_dir: str) -> bool:
    abs_candidate = os.path.abspath(candidate_dir)
    for root in _trusted_system_roots():
        try:
            if os.path.commonpath([os.path.normcase(root), os.path.normcase(abs_candidate)]) == os.path.normcase(root):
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


def _find_trusted_tool(exe_name: str, extra_candidates: Optional[List[str]] = None) -> Optional[str]:
    """Resolves a system or Program Files executable without trusting arbitrary PATH directories."""
    for candidate in extra_candidates or []:
        if candidate and os.path.isfile(candidate):
            return candidate

    system_root = os.environ.get('SYSTEMROOT') or os.environ.get('WINDIR') or r'C:\Windows'
    system32_candidate = os.path.join(system_root, 'System32', exe_name)
    if os.path.isfile(system32_candidate):
        return system32_candidate

    found = _which_no_cwd(exe_name)
    if found and _is_under_trusted_root(os.path.dirname(found)):
        return found
    return None


def _get_nssm_exe() -> Optional[str]:
    program_files = os.environ.get('PROGRAMFILES', r'C:\Program Files')
    program_files_x86 = os.environ.get('PROGRAMFILES(X86)', r'C:\Program Files (x86)')
    candidates = [
        os.path.join(program_files, 'nssm', 'win64', 'nssm.exe'),
        os.path.join(program_files, 'nssm', 'nssm.exe'),
        os.path.join(program_files_x86, 'nssm', 'win32', 'nssm.exe'),
        os.path.join(program_files_x86, 'nssm', 'nssm.exe'),
    ]
    return _find_trusted_tool('nssm.exe', candidates)


def register_in_app_paths(exe_path: str, install_dir: str) -> bool:
    """Registers the executable in Windows App Paths for global shell execution."""
    if sys.platform != 'win32':
        return True

    import winreg

    app_paths_key = f'{APP_PATHS_BASE}\\{EXE_NAME}'
    try:
        with winreg.CreateKey(winreg.HKEY_LOCAL_MACHINE, app_paths_key) as key:
            winreg.SetValueEx(key, '', 0, winreg.REG_SZ, exe_path)
            winreg.SetValueEx(key, 'Path', 0, winreg.REG_SZ, install_dir)
        print(f"Successfully registered '{EXE_NAME}' in Windows App Paths.")
    except Exception as e:
        print(f'Error writing Registry App Paths: {e}', file=sys.stderr)
        return False
    return True


def get_wpt_bin_dir() -> str:
    """Finds the trusted directory where wpt is installed."""
    program_files = os.environ.get('PROGRAMFILES', r'C:\Program Files')
    wpt_default = os.path.join(program_files, 'wpt')
    if os.path.isfile(os.path.join(wpt_default, 'wpt.exe')) or os.path.isdir(wpt_default):
        return wpt_default

    path_dirs = os.environ.get('PATH', '').split(os.pathsep)
    for d in path_dirs:
        if d and _is_under_trusted_root(d) and os.path.isfile(os.path.join(d, 'wpt.exe')):
            return d

    return ''


def create_shim(exe_path: str) -> bool:
    """Creates a .cmd shim in the wpt bin directory if possible."""
    wpt_dir = get_wpt_bin_dir()
    if not wpt_dir:
        print('Warning: Could not locate wpt installation directory. Shim was not created.')
        return True

    shim_path = os.path.join(wpt_dir, SHIM_NAME)
    tmp_shim_path = f'{shim_path}.tmp.{os.getpid()}'
    try:
        shim_content = f'@echo off\n"{exe_path}" %*\n'
        with open(tmp_shim_path, 'w', encoding='utf-8') as f:
            f.write(shim_content)
        os.replace(tmp_shim_path, shim_path)
        print(f"Successfully created shim '{SHIM_NAME}' at {shim_path}.")
        return True
    except Exception as e:
        if os.path.exists(tmp_shim_path):
            with suppress(OSError):
                os.remove(tmp_shim_path)
        print(f'Error: Failed to create shim at {shim_path}: {e}', file=sys.stderr)
        return False


def update_pkg_list(target_dir: str) -> None:
    """Regenerate the WPT .list manifest with actual installed paths."""
    pkg_list = os.environ.get('WPT_PKG_LIST')
    if not pkg_list:
        return

    files = []
    for root, _, archives in os.walk(target_dir):
        for item in archives:
            files.append(os.path.join(root, item))

    tmp_pkg_list = f'{pkg_list}.tmp.{os.getpid()}'
    try:
        with open(tmp_pkg_list, 'w', encoding='utf-8') as f:
            for path in sorted(files):
                f.write(f'{path}\n')
        os.replace(tmp_pkg_list, pkg_list)
    except Exception:
        if os.path.exists(tmp_pkg_list):
            with suppress(OSError):
                os.remove(tmp_pkg_list)
        raise


def _is_reparse_or_link(path: str) -> bool:
    """Detects symlinks and Windows NTFS directory junctions/reparse points safely."""
    if os.path.islink(path):
        return True
    is_junction = getattr(os.path, 'isjunction', None)
    if callable(is_junction) and is_junction(path):
        return True
    if sys.platform == 'win32':
        with suppress(OSError):
            st = os.lstat(path)
            attrs = getattr(st, 'st_file_attributes', 0)
            return bool(attrs & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))
    return False


def _assert_no_reparse_descendants(base_dir: str) -> None:
    if _is_reparse_or_link(base_dir):
        raise RuntimeError(f"Refusing symlink/reparse directory: '{base_dir}'")
    for root, dirs, files in os.walk(base_dir, followlinks=False):
        for name in dirs + files:
            candidate = os.path.join(root, name)
            if _is_reparse_or_link(candidate):
                raise RuntimeError(f"Refusing symlink/reparse path: '{candidate}'")


def _get_log_dir() -> str:
    program_data = os.environ.get('PROGRAMDATA') or r'C:\ProgramData'
    base_dir = os.path.join(program_data, 'migasfree-agent')
    log_dir = os.path.join(base_dir, 'logs')
    for d in (base_dir, log_dir):
        if _is_reparse_or_link(d):
            raise RuntimeError(f"Refusing symlink/reparse log directory: '{d}'")
    os.makedirs(log_dir, mode=0o700, exist_ok=True)
    _assert_no_reparse_descendants(base_dir)

    if sys.platform == 'win32':
        icacls_exe = _find_trusted_tool('icacls.exe')
        if not icacls_exe:
            raise RuntimeError('Could not locate trusted icacls.exe to secure log directory permissions.')
        try:
            # Reassign ownership to Builtin Administrators first without following reparse points (/l)
            subprocess.run(
                [icacls_exe, base_dir, '/setowner', '*S-1-5-32-544', '/t', '/c', '/l'],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                universal_newlines=True,
            )
            subprocess.run(
                [
                    icacls_exe,
                    base_dir,
                    '/inheritance:r',
                    '/grant:r',
                    '*S-1-5-18:(OI)(CI)F',
                    '*S-1-5-32-544:(OI)(CI)F',
                    '/t',
                    '/l',
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                universal_newlines=True,
            )
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"Failed to lock owner/ACLs on '{base_dir}': {e.stderr or e}") from e
    return log_dir


def _wait_service_deleted(sc_exe: Optional[str]) -> None:
    if sys.platform != 'win32' or not sc_exe:
        return
    for _ in range(10):
        res = subprocess.run(
            [sc_exe, 'query', SERVICE_NAME],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if res.returncode != 0:
            return
        time.sleep(0.5)


def configure_service(exe_path: str, install_dir: str) -> bool:
    """Configures the agent to run as a Windows service using NSSM or schtasks."""
    nssm_exe = _get_nssm_exe()
    if nssm_exe:
        print('Using NSSM to configure the service...')
        sc_exe = _find_trusted_tool('sc.exe')
        subprocess.run([nssm_exe, 'stop', SERVICE_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(
            [nssm_exe, 'remove', SERVICE_NAME, 'confirm'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        _wait_service_deleted(sc_exe)

        try:
            log_file = os.path.join(_get_log_dir(), 'agent.log')
            subprocess.run([nssm_exe, 'install', SERVICE_NAME, exe_path], check=True)
            subprocess.run([nssm_exe, 'set', SERVICE_NAME, 'AppDirectory', install_dir], check=True)
            subprocess.run([nssm_exe, 'set', SERVICE_NAME, 'DisplayName', 'Migasfree Agent'], check=True)
            subprocess.run(
                [nssm_exe, 'set', SERVICE_NAME, 'Description', 'Multi-protocol TCP tunnel agent for remote access'],
                check=True,
            )
            subprocess.run([nssm_exe, 'set', SERVICE_NAME, 'Start', 'SERVICE_AUTO_START'], check=True)
            subprocess.run([nssm_exe, 'set', SERVICE_NAME, 'AppStdout', log_file], check=True)
            subprocess.run([nssm_exe, 'set', SERVICE_NAME, 'AppStderr', log_file], check=True)
            subprocess.run([nssm_exe, 'set', SERVICE_NAME, 'AppRotateFiles', '1'], check=True)
            subprocess.run([nssm_exe, 'set', SERVICE_NAME, 'AppRotateBytes', '1048576'], check=True)

            print('Starting Migasfree Agent service...')
            subprocess.run([nssm_exe, 'start', SERVICE_NAME], check=True)
            schtasks_exe = _find_trusted_tool('schtasks.exe')
            if schtasks_exe:
                subprocess.run(
                    [schtasks_exe, '/delete', '/tn', SERVICE_NAME, '/f'],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            print('Service created and started successfully.')
            return True
        except (OSError, RuntimeError, subprocess.CalledProcessError) as e:
            print(f'Error configuring NSSM service: {e}', file=sys.stderr)
            return False

    print('NSSM not found. Creating scheduled task instead...')
    schtasks_exe = _find_trusted_tool('schtasks.exe')
    if not schtasks_exe:
        print('Error: Could not locate trusted schtasks.exe in Windows system directories.', file=sys.stderr)
        return False
    try:
        subprocess.run(
            [
                schtasks_exe,
                '/create',
                '/tn',
                SERVICE_NAME,
                '/tr',
                f'"{exe_path}"',
                '/sc',
                'onstart',
                '/ru',
                'SYSTEM',
                '/f',
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        )
        subprocess.run(
            [schtasks_exe, '/run', '/tn', SERVICE_NAME],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        )
        print('Scheduled task created and started successfully.')
        return True
    except subprocess.CalledProcessError as e:
        print(f'Error configuring scheduled task: {e.stderr or e}', file=sys.stderr)
        return False


def _wait_for_process_exit() -> None:
    if sys.platform != 'win32':
        return
    tasklist_exe = _find_trusted_tool('tasklist.exe')
    if not tasklist_exe:
        time.sleep(1.0)
        return
    for _ in range(10):
        res = subprocess.run(
            [tasklist_exe, '/FI', f'IMAGENAME eq {EXE_NAME}', '/NH'],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            universal_newlines=True,
        )
        if EXE_NAME.lower() not in res.stdout.lower():
            return
        time.sleep(0.5)


def stop_service() -> None:
    """Stops any running service or scheduled task and waits for process exit before relocation."""
    if sys.platform != 'win32':
        return

    nssm_exe = _get_nssm_exe()
    sc_exe = _find_trusted_tool('sc.exe')
    if nssm_exe:
        subprocess.run([nssm_exe, 'stop', SERVICE_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif sc_exe:
        subprocess.run([sc_exe, 'stop', SERVICE_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    if sc_exe:
        for _ in range(10):
            res = subprocess.run(
                [sc_exe, 'query', SERVICE_NAME],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                universal_newlines=True,
            )
            if res.returncode != 0 or 'STOPPED' in res.stdout:
                break
            time.sleep(0.5)

    schtasks_exe = _find_trusted_tool('schtasks.exe')
    if schtasks_exe:
        end_res = subprocess.run(
            [schtasks_exe, '/end', '/tn', SERVICE_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        if end_res.returncode == 0:
            _wait_for_process_exit()


def _relocate_files(wpt_install_dir: str, target_install_dir: str) -> Optional[str]:
    """Atomically swaps files from wpt_install_dir into target_install_dir with rollback."""
    if not os.path.isdir(wpt_install_dir):
        raise RuntimeError(f"WPT_INSTALL_DIR does not exist: '{wpt_install_dir}'")

    staging_dir = f'{target_install_dir}.staging'
    backup_dir = f'{target_install_dir}.backup'

    for tmp in (staging_dir, backup_dir):
        if os.path.exists(tmp):
            shutil.rmtree(tmp)

    shutil.copytree(wpt_install_dir, staging_dir)

    had_existing = os.path.exists(target_install_dir)
    try:
        if had_existing:
            os.replace(target_install_dir, backup_dir)
        os.replace(staging_dir, target_install_dir)
    except Exception:
        if had_existing and os.path.exists(backup_dir) and not os.path.exists(target_install_dir):
            os.replace(backup_dir, target_install_dir)
        if os.path.exists(staging_dir):
            shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    return backup_dir if had_existing and os.path.exists(backup_dir) else None


def _finalize_relocate(wpt_install_dir: str, target_install_dir: str, backup_dir: Optional[str]) -> None:
    if backup_dir and os.path.exists(backup_dir):
        shutil.rmtree(backup_dir, ignore_errors=True)
    if os.path.abspath(wpt_install_dir) != os.path.abspath(target_install_dir):
        for item in os.listdir(wpt_install_dir):
            item_path = os.path.join(wpt_install_dir, item)
            if os.path.isfile(item_path) or os.path.islink(item_path):
                os.remove(item_path)
            elif os.path.isdir(item_path):
                shutil.rmtree(item_path)


def _rollback_relocate(target_install_dir: str, backup_dir: Optional[str]) -> None:
    if os.path.exists(target_install_dir):
        shutil.rmtree(target_install_dir, ignore_errors=True)
    if backup_dir and os.path.exists(backup_dir):
        os.replace(backup_dir, target_install_dir)


def main() -> None:
    # 1. Paths resolution (validate before stopping running service)
    wpt_install_dir = os.environ.get('WPT_INSTALL_DIR')
    if not wpt_install_dir or not os.path.isdir(wpt_install_dir):
        print(f"Error: WPT_INSTALL_DIR is missing or does not exist: '{wpt_install_dir}'", file=sys.stderr)
        sys.exit(1)

    # Stop the running service (if any) to prevent file locks
    stop_service()

    program_files = os.environ.get('PROGRAMFILES') or r'C:\Program Files'
    target_install_dir = os.path.join(program_files, 'migasfree-agent')
    target_exe_path = os.path.join(target_install_dir, EXE_NAME)

    print(f"[*] Relocating migasfree-agent files to '{target_install_dir}'...")

    backup_dir: Optional[str] = None
    try:
        backup_dir = _relocate_files(wpt_install_dir, target_install_dir)
        print('[+] Files successfully relocated.')
    except Exception as e:
        print(f'Error relocating files: {e}', file=sys.stderr)
        sys.exit(1)

    # 2. Register in App Paths, create CLI shim, configure service; rollback on failure
    if not (
        register_in_app_paths(target_exe_path, target_install_dir)
        and create_shim(target_exe_path)
        and configure_service(target_exe_path, target_install_dir)
    ):
        _rollback_relocate(target_install_dir, backup_dir)
        sys.exit(1)

    _finalize_relocate(wpt_install_dir, target_install_dir, backup_dir)

    # Update the WPT .list manifest with the actual installed paths
    update_pkg_list(target_install_dir)

    print('migasfree-agent installation completed successfully.')
    sys.exit(0)


if __name__ == '__main__':
    main()
