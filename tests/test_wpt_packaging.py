import importlib.util
import os
from unittest.mock import MagicMock, patch

import pytest


def _load_pms_module(name: str, filename: str):
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
    path = os.path.join(repo_root, 'packaging', 'wpt', 'pms', filename)
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wpt_install = _load_pms_module('wpt_pms_install', 'install.py')
wpt_remove = _load_pms_module('wpt_pms_remove', 'remove.py')


class TestWPTInstallScript:
    def test_get_wpt_bin_dir_prefers_program_files_and_filters_untrusted_path(self, tmp_path):
        trusted_root = tmp_path / 'Program Files'
        wpt_dir = trusted_root / 'wpt'
        wpt_dir.mkdir(parents=True)
        (wpt_dir / 'wpt.exe').write_text('', encoding='utf-8')

        untrusted_dir = tmp_path / 'Temp'
        untrusted_dir.mkdir()
        (untrusted_dir / 'wpt.exe').write_text('', encoding='utf-8')

        with patch.dict(
            os.environ,
            {'PROGRAMFILES': str(trusted_root), 'PATH': str(untrusted_dir)},
            clear=False,
        ):
            assert wpt_install.get_wpt_bin_dir() == str(wpt_dir)

        # Even if default directory doesn't exist, untrusted PATH directory is ignored
        with patch.dict(
            os.environ,
            {
                'PROGRAMFILES': str(tmp_path / 'EmptyPF'),
                'PROGRAMFILES(X86)': '',
                'SYSTEMROOT': str(tmp_path / 'Win'),
                'WINDIR': '',
                'PATH': str(untrusted_dir),
            },
            clear=False,
        ):
            assert wpt_install.get_wpt_bin_dir() == ''

    def test_get_log_dir_uses_install_dir_and_rejects_symlink_or_missing_icacls(self, tmp_path):
        install_dir = tmp_path / 'pf' / 'migasfree-agent'
        install_dir.mkdir(parents=True)
        log_dir = wpt_install._get_log_dir(str(install_dir))
        assert log_dir == str(install_dir / 'logs')
        assert os.path.isdir(log_dir)

        sym_install = tmp_path / 'sym_install'
        sym_install.mkdir()
        target_dir = tmp_path / 'target'
        target_dir.mkdir()
        os.symlink(str(target_dir), str(sym_install / 'logs'))
        with pytest.raises(RuntimeError):
            wpt_install._get_log_dir(str(sym_install))

        win_install = tmp_path / 'win_install'
        win_install.mkdir()
        with patch.object(wpt_install.sys, 'platform', 'win32'), patch.object(
            wpt_install, '_find_trusted_tool', return_value=r'C:\Windows\System32\icacls.exe'
        ), patch('subprocess.run') as mock_run:
            wpt_install._get_log_dir(str(win_install))
        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        assert '*S-1-5-18:(OI)(CI)F' in cmd
        assert '*S-1-5-32-544:(OI)(CI)F' in cmd

        # Fails closed on win32 when icacls.exe is missing
        with patch.object(wpt_install.sys, 'platform', 'win32'), patch.object(
            wpt_install, '_find_trusted_tool', return_value=None
        ), pytest.raises(RuntimeError):
            wpt_install._get_log_dir(str(win_install))

    def test_stop_service_ends_scheduled_task_on_upgrade(self):
        with patch.object(wpt_install.sys, 'platform', 'win32'), patch.object(
            wpt_install, '_get_nssm_exe', return_value=None
        ), patch.object(
            wpt_install,
            '_find_trusted_tool',
            side_effect=lambda name: r'C:\Windows\System32\schtasks.exe' if name == 'schtasks.exe' else None,
        ), patch('subprocess.run', return_value=MagicMock(returncode=1)) as mock_run, patch('time.sleep'):
            wpt_install.stop_service()

        cmds = [c[0][0] for c in mock_run.call_args_list]
        assert [r'C:\Windows\System32\schtasks.exe', '/end', '/tn', wpt_install.SERVICE_NAME] in cmds

    def test_configure_service_fails_closed_without_trusted_schtasks(self, tmp_path):
        with patch.object(wpt_install, '_get_nssm_exe', return_value=None), patch.object(
            wpt_install, '_find_trusted_tool', return_value=None
        ):
            assert wpt_install.configure_service(r'C:\pf\migasfree-agent.exe', str(tmp_path)) is False

    def test_main_validates_wpt_dir_before_stopping_service(self, tmp_path):
        with patch.dict(os.environ, {'WPT_INSTALL_DIR': str(tmp_path / 'missing')}, clear=False), patch.object(
            wpt_install, 'stop_service'
        ) as mock_stop, pytest.raises(SystemExit) as exc:
            wpt_install.main()
        assert exc.value.code == 1
        mock_stop.assert_not_called()

        src_dir = tmp_path / 'src'
        src_dir.mkdir()
        with patch.dict(
            os.environ, {'WPT_INSTALL_DIR': str(src_dir), 'PROGRAMFILES': str(tmp_path / 'pf')}, clear=False
        ), patch.object(wpt_install, 'stop_service') as mock_stop, patch.object(
            wpt_install, 'register_in_app_paths', return_value=True
        ), patch.object(wpt_install, 'create_shim', return_value=True), patch.object(
            wpt_install, 'configure_service', return_value=True
        ), pytest.raises(SystemExit) as exc:
            wpt_install.main()
        assert exc.value.code == 0
        mock_stop.assert_called_once()

    def test_relocate_files_atomic_swap_and_rollback(self, tmp_path):
        src_dir = tmp_path / 'wpt_src'
        src_dir.mkdir()
        (src_dir / 'migasfree-agent.exe').write_text('new', encoding='utf-8')

        dst_dir = tmp_path / 'target'
        dst_dir.mkdir()
        (dst_dir / 'old.txt').write_text('old', encoding='utf-8')

        # Rollback when second os.replace fails
        real_replace = os.replace
        calls = 0

        def flaky_replace(src, dst):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError('locked')
            return real_replace(src, dst)

        with patch('os.replace', side_effect=flaky_replace), pytest.raises(OSError):
            wpt_install._relocate_files(str(src_dir), str(dst_dir))

        assert (dst_dir / 'old.txt').read_text(encoding='utf-8') == 'old'
        assert not (tmp_path / 'target.staging').exists()

        # Successful atomic swap clears src_dir
        wpt_install._relocate_files(str(src_dir), str(dst_dir))
        assert (dst_dir / 'migasfree-agent.exe').read_text(encoding='utf-8') == 'new'
        assert not (dst_dir / 'old.txt').exists()
        assert os.listdir(src_dir) == []

    def test_configure_service_schtasks_without_shell_true(self, tmp_path):
        with patch.object(wpt_install, '_get_nssm_exe', return_value=None), patch.object(
            wpt_install, '_find_trusted_tool', return_value=r'C:\Windows\System32\schtasks.exe'
        ), patch('subprocess.run') as mock_run:
            ok = wpt_install.configure_service(r'C:\Program Files\migasfree-agent\migasfree-agent.exe', str(tmp_path))

        assert ok is True
        assert mock_run.call_count == 2
        for call in mock_run.call_args_list:
            assert isinstance(call[0][0], list)
            assert call[1].get('shell', False) is False
            assert call[1].get('check') is True

    def test_configure_service_nssm_logs_in_install_dir(self, tmp_path):
        install_dir = tmp_path / 'Program Files' / 'migasfree-agent'
        install_dir.mkdir(parents=True)
        with patch.object(wpt_install, '_get_nssm_exe', return_value=r'C:\Program Files\nssm\nssm.exe'), patch(
            'subprocess.run'
        ) as mock_run:
            ok = wpt_install.configure_service(str(install_dir / 'migasfree-agent.exe'), str(install_dir))

        assert ok is True
        cmds = [c[0][0] for c in mock_run.call_args_list]
        stdout_cmds = [cmd for cmd in cmds if 'AppStdout' in cmd]
        assert len(stdout_cmds) == 1
        assert str(install_dir / 'logs' / 'agent.log') in stdout_cmds[0]


class TestWPTRemoveScript:
    def test_remove_service_schtasks_no_shell_true(self):
        with patch.object(wpt_remove, '_get_nssm_exe', return_value=None), patch.object(
            wpt_remove, '_find_trusted_tool', return_value=r'C:\Windows\System32\schtasks.exe'
        ), patch('subprocess.run') as mock_run:
            wpt_remove.remove_service()

        assert mock_run.call_count == 2
        for call in mock_run.call_args_list:
            assert isinstance(call[0][0], list)
            assert call[1].get('shell', False) is False

    def test_remove_service_nssm_waits_for_stop(self):
        stopped_res = MagicMock(returncode=0, stdout='STATE : 1 STOPPED\n')
        with patch.object(wpt_remove, '_get_nssm_exe', return_value=r'C:\Program Files\nssm\nssm.exe'), patch.object(
            wpt_remove.sys, 'platform', 'win32'
        ), patch.object(wpt_remove, '_find_trusted_tool', return_value=r'C:\Windows\System32\sc.exe'), patch(
            'subprocess.run', return_value=stopped_res
        ) as mock_run:
            wpt_remove.remove_service()

        cmds = [c[0][0] for c in mock_run.call_args_list]
        assert any('query' in cmd for cmd in cmds)
        assert any('remove' in cmd for cmd in cmds)

    def test_remove_shim_handles_permission_error(self, tmp_path):
        wpt_dir = tmp_path / 'wpt'
        wpt_dir.mkdir()
        shim = wpt_dir / wpt_remove.SHIM_NAME
        shim.write_text('@echo off\n', encoding='utf-8')

        with patch.dict(os.environ, {'PROGRAMFILES': str(tmp_path)}, clear=False), patch(
            'os.remove', side_effect=PermissionError('access denied')
        ):
            assert wpt_remove.remove_shim() is False
        assert shim.exists()

        with patch.dict(os.environ, {'PROGRAMFILES': str(tmp_path)}, clear=False):
            assert wpt_remove.remove_shim() is True
        assert not shim.exists()

    def test_remove_service_fails_closed_without_trusted_schtasks_and_main(self, tmp_path):
        with patch.object(wpt_remove, '_get_nssm_exe', return_value=None), patch.object(
            wpt_remove, '_find_trusted_tool', return_value=None
        ):
            assert wpt_remove.remove_service() is False

        target = tmp_path / 'migasfree-agent'
        target.mkdir()
        (target / 'dummy.txt').write_text('x', encoding='utf-8')
        with patch.dict(os.environ, {'PROGRAMFILES': str(tmp_path)}, clear=False), patch.object(
            wpt_remove, 'remove_service', return_value=True
        ), patch.object(wpt_remove, 'remove_from_registry', return_value=True), patch.object(
            wpt_remove, 'remove_shim', return_value=True
        ), pytest.raises(SystemExit) as exc:
            wpt_remove.main()
        assert exc.value.code == 0
        assert not target.exists()
