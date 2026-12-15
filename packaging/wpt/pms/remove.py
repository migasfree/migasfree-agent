import os
import shutil
import subprocess
import sys
import time
from typing import List, Optional

# Windows HKLM App Paths key location
APP_PATHS_KEY = r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths'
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
    program_files = os.environ.get('PROGRAMFILES') or r'C:\Program Files'
    program_files_x86 = os.environ.get('PROGRAMFILES(X86)', r'C:\Program Files (x86)')
    candidates = [
        os.path.join(program_files, 'nssm', 'win64', 'nssm.exe'),
        os.path.join(program_files, 'nssm', 'nssm.exe'),
        os.path.join(program_files_x86, 'nssm', 'win32', 'nssm.exe'),
        os.path.join(program_files_x86, 'nssm', 'nssm.exe'),
    ]
    return _find_trusted_tool('nssm.exe', candidates)


def remove_from_registry(exe_name: str) -> bool:
    """Removes the specified executable from the Windows App Paths registry."""
    if sys.platform != 'win32':
        return True

    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, APP_PATHS_KEY, 0, winreg.KEY_ALL_ACCESS) as key:
            try:
                winreg.DeleteKey(key, exe_name)
                print(f"Successfully removed '{exe_name}' from Windows App Paths.")
            except FileNotFoundError:
                print(f"'{exe_name}' was not found in App Paths (or already removed).")
            except PermissionError:
                print(
                    f"Permission denied: Unable to delete '{exe_name}' from App Paths. Run as Administrator.",
                    file=sys.stderr,
                )
                return False
    except Exception as e:
        print(f'Error opening Registry App Paths: {e}', file=sys.stderr)
        return False
    return True


def get_wpt_bin_dir() -> str:
    """Finds the trusted directory where wpt is installed."""
    program_files = os.environ.get('PROGRAMFILES') or r'C:\Program Files'
    wpt_default = os.path.join(program_files, 'wpt')
    if os.path.isfile(os.path.join(wpt_default, 'wpt.exe')) or os.path.isdir(wpt_default):
        return wpt_default

    path_dirs = os.environ.get('PATH', '').split(os.pathsep)
    for d in path_dirs:
        if d and _is_under_trusted_root(d) and os.path.isfile(os.path.join(d, 'wpt.exe')):
            return d

    return ''


def remove_shim() -> bool:
    """Deletes the .cmd shim from the wpt bin directory."""
    wpt_dir = get_wpt_bin_dir()
    if not wpt_dir:
        return True

    shim_path = os.path.join(wpt_dir, SHIM_NAME)
    if os.path.exists(shim_path):
        try:
            os.remove(shim_path)
            print(f"Successfully removed shim '{SHIM_NAME}' from {wpt_dir}.")
        except Exception as e:
            print(f'Warning: Failed to delete shim at {shim_path}: {e}', file=sys.stderr)
            return False
    return True


def _wait_for_service_stop() -> None:
    if sys.platform != 'win32':
        return
    sc_exe = _find_trusted_tool('sc.exe')
    if not sc_exe:
        time.sleep(1.0)
        return
    for _ in range(10):
        res = subprocess.run(
            [sc_exe, 'query', SERVICE_NAME],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            universal_newlines=True,
        )
        if res.returncode != 0 or 'STOPPED' in res.stdout:
            return
        time.sleep(0.5)


def _wait_for_process_exit() -> None:
    if sys.platform != 'win32':
        return
    tasklist_exe = _find_trusted_tool('tasklist.exe')
    if not tasklist_exe:
        time.sleep(0.5)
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


def _wait_service_deleted(sc_exe: Optional[str]) -> None:
    if sys.platform != 'win32' or not sc_exe:
        return
    for _ in range(10):
        res = subprocess.run([sc_exe, 'query', SERVICE_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if res.returncode != 0:
            return
        time.sleep(0.5)


def remove_service() -> bool:
    """Stops and removes any NSSM/Windows service or scheduled task."""
    nssm_exe = _get_nssm_exe()
    sc_exe = _find_trusted_tool('sc.exe')
    schtasks_exe = _find_trusted_tool('schtasks.exe')
    success = True

    if nssm_exe:
        print('Using NSSM to remove the service...')
        subprocess.run([nssm_exe, 'stop', SERVICE_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _wait_for_service_stop()
        _wait_for_process_exit()
        nssm_res = subprocess.run(
            [nssm_exe, 'remove', SERVICE_NAME, 'confirm'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        if sc_exe:
            _wait_service_deleted(sc_exe)
            still_present = subprocess.run(
                [sc_exe, 'query', SERVICE_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            if still_present.returncode == 0:
                del_res = subprocess.run(
                    [sc_exe, 'delete', SERVICE_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
                if del_res.returncode != 0:
                    print(f"Error: Failed to remove service '{SERVICE_NAME}'.", file=sys.stderr)
                    success = False
        elif nssm_res.returncode != 0:
            print(f"Error: NSSM failed to remove service '{SERVICE_NAME}'.", file=sys.stderr)
            success = False
    elif sc_exe:
        query_res = subprocess.run(
            [sc_exe, 'query', SERVICE_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        if query_res.returncode == 0:
            subprocess.run([sc_exe, 'stop', SERVICE_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            _wait_for_service_stop()
            _wait_for_process_exit()
            del_res = subprocess.run(
                [sc_exe, 'delete', SERVICE_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            if del_res.returncode != 0:
                print(f"Error: Failed to delete service '{SERVICE_NAME}' via sc.exe.", file=sys.stderr)
                success = False

    if schtasks_exe:
        query_task = subprocess.run(
            [schtasks_exe, '/query', '/tn', SERVICE_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        if query_task.returncode == 0:
            print('Removing scheduled task...')
            end_res = subprocess.run(
                [schtasks_exe, '/end', '/tn', SERVICE_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            if end_res.returncode == 0:
                _wait_for_process_exit()
            del_task = subprocess.run(
                [schtasks_exe, '/delete', '/tn', SERVICE_NAME, '/f'],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if del_task.returncode != 0:
                print(f"Error: Failed to delete scheduled task '{SERVICE_NAME}'.", file=sys.stderr)
                success = False
    elif not nssm_exe and not sc_exe:
        print('Error: Could not locate trusted service or schtasks management tools.', file=sys.stderr)
        return False

    return success


def main() -> None:
    # 1. Remove Service
    success = remove_service()

    # 2. Remove registry keys
    if not remove_from_registry(EXE_NAME):
        success = False

    # 3. Remove CLI shim
    if not remove_shim():
        success = False

    # 4. Clean up Program Files directory and any interrupted upgrade dirs
    program_files = os.environ.get('PROGRAMFILES') or r'C:\Program Files'
    target_install_dir = os.path.join(program_files, 'migasfree-agent')
    for cleanup_dir in (target_install_dir, f'{target_install_dir}.staging', f'{target_install_dir}.backup'):
        if os.path.isdir(cleanup_dir):
            try:
                shutil.rmtree(cleanup_dir)
                print(f"Successfully removed '{cleanup_dir}'.")
            except Exception as e:
                print(f'Warning: Failed to delete directory {cleanup_dir}: {e}', file=sys.stderr)
                success = False

    sys.exit(0 if success else 1)


if __name__ == '__main__':
    main()
