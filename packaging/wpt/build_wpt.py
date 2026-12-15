import os
import shutil
import subprocess
import sys


def build_pms_package() -> None:
    # 1. Paths Setup
    script_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.abspath(os.path.join(script_dir, '..', '..'))

    wpt_source_dir = os.path.join(script_dir, 'migasfree-agent-source')
    data_dir = os.path.join(wpt_source_dir, 'data')
    build_dir = os.path.join(project_root, 'build')

    print(f'[*] Project root identified: {project_root}')

    # 2. Clean previous cx_Freeze output and stale .tar.gz archives before building
    if os.path.exists(build_dir):
        shutil.rmtree(build_dir)
    for entry in os.listdir(script_dir):
        if entry.endswith('.tar.gz'):
            os.remove(os.path.join(script_dir, entry))

    print('[*] Compiling migasfree-agent via cx_Freeze...')
    try:
        subprocess.run([sys.executable, 'setup_msi.py', 'build_exe'], cwd=project_root, check=True)
    except subprocess.CalledProcessError as e:
        print(f'[!] cx_Freeze compilation failed: {e}', file=sys.stderr)
        sys.exit(1)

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

    # 3. Structure the WPT package folder and build cleanly
    if os.path.exists(wpt_source_dir):
        shutil.rmtree(wpt_source_dir)

    try:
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
