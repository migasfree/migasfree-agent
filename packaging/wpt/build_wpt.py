import json
import os
import re
import shutil
import subprocess
import sys


def _verify_versions(project_root: str, script_dir: str) -> None:
    pyproject_path = os.path.join(project_root, 'pyproject.toml')
    metadata_path = os.path.join(script_dir, 'pms', 'metadata.json')
    with open(pyproject_path, encoding='utf-8') as f:
        match = re.search(r'^version\s*=\s*"([^"]+)"', f.read(), re.MULTILINE)
    if not match:
        raise RuntimeError('Could not determine version from pyproject.toml')
    pyproject_ver = match.group(1)
    with open(metadata_path, encoding='utf-8') as f:
        metadata_ver = json.load(f)['version']
    if pyproject_ver != metadata_ver:
        raise RuntimeError(f'Version mismatch: pyproject.toml={pyproject_ver} != metadata.json={metadata_ver}')


def build_pms_package() -> None:
    # 1. Paths Setup
    script_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.abspath(os.path.join(script_dir, '..', '..'))

    wpt_source_dir = os.path.join(script_dir, 'migasfree-agent-source')
    data_dir = os.path.join(wpt_source_dir, 'data')
    build_dir = os.path.join(project_root, 'build')

    print(f'[*] Project root identified: {project_root}')
    _verify_versions(project_root, script_dir)

    # 2. Clean previous cx_Freeze output and stale .tar.gz archives before building
    if os.path.exists(build_dir):
        shutil.rmtree(build_dir)
    if os.path.exists(wpt_source_dir):
        shutil.rmtree(wpt_source_dir)
    for entry in os.listdir(script_dir):
        if entry.endswith('.tar.gz'):
            os.remove(os.path.join(script_dir, entry))

    try:
        print('[*] Compiling migasfree-agent via cx_Freeze...')
        subprocess.run([sys.executable, 'setup_msi.py', 'build_exe'], cwd=project_root, check=True)

        compiled_folders = [
            os.path.join(build_dir, entry)
            for entry in os.listdir(build_dir)
            if entry.startswith('exe.win') and os.path.isdir(os.path.join(build_dir, entry))
        ]
        if len(compiled_folders) != 1:
            print(f'[!] Expected 1 cx_Freeze output directory, found: {compiled_folders}', file=sys.stderr)
            sys.exit(1)

        compiled_folder = compiled_folders[0]
        print(f'[*] Found compiled binary directory: {compiled_folder}')

        os.makedirs(wpt_source_dir)
        shutil.copytree(os.path.join(script_dir, 'pms'), os.path.join(wpt_source_dir, 'pms'))
        shutil.copytree(compiled_folder, data_dir)
        print('[*] Structured WPT package directory.')

        print('[*] Invoking WPT to build the final package...')
        subprocess.run(['wpt', 'build', wpt_source_dir], cwd=script_dir, check=True)
        print('[+] WPT package built successfully.')
    except (subprocess.CalledProcessError, OSError) as e:
        print(f'[!] Error building WPT package: {e}', file=sys.stderr)
        sys.exit(1)
    finally:
        if os.path.exists(wpt_source_dir):
            shutil.rmtree(wpt_source_dir, ignore_errors=True)
        if os.path.exists(build_dir):
            shutil.rmtree(build_dir, ignore_errors=True)


if __name__ == '__main__':
    build_pms_package()
