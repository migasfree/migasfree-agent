import importlib.util
import os
import stat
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

    def test_get_log_dir_uses_programdata_and_secures_owner_and_symlinks(self, tmp_path):
        with patch.dict(os.environ, {'PROGRAMDATA': str(tmp_path)}, clear=False):
            log_dir = wpt_install._get_log_dir()
        assert log_dir == str(tmp_path / 'migasfree-agent' / 'logs')
        assert os.path.isdir(log_dir)

        sym_pd = tmp_path / 'sym_pd'
        sym_pd.mkdir()
        target_dir = tmp_path / 'target'
        target_dir.mkdir()
        os.symlink(str(target_dir), str(sym_pd / 'migasfree-agent'))
        with patch.dict(os.environ, {'PROGRAMDATA': str(sym_pd)}, clear=False), pytest.raises(RuntimeError):
            wpt_install._get_log_dir()

        win_pd = tmp_path / 'win_pd'
        with patch.dict(os.environ, {'PROGRAMDATA': str(win_pd)}, clear=False), patch.object(
            wpt_install.sys, 'platform', 'win32'
        ), patch.object(wpt_install, '_find_trusted_tool', return_value=r'C:\Windows\System32\icacls.exe'), patch(
            'subprocess.run'
        ) as mock_run:
            wpt_install._get_log_dir()
        assert mock_run.call_count == 2
        cmds = [c[0][0] for c in mock_run.call_args_list]
        assert any('/setowner' in cmd and '*S-1-5-32-544' in cmd and '/l' in cmd for cmd in cmds)
        assert any('*S-1-5-18:(OI)(CI)F' in cmd and '*S-1-5-32-544:(OI)(CI)F' in cmd and '/l' in cmd for cmd in cmds)

        # Rejects NTFS reparse points (junctions) even when os.path.islink is False
        reparse_pd = tmp_path / 'reparse_pd'
        (reparse_pd / 'migasfree-agent').mkdir(parents=True)
        fake_stat = MagicMock(st_mode=stat.S_IFDIR | 0o755, st_file_attributes=0x400)
        with patch.dict(os.environ, {'PROGRAMDATA': str(reparse_pd)}, clear=False), patch.object(
            wpt_install.sys, 'platform', 'win32'
        ), patch('os.lstat', return_value=fake_stat), pytest.raises(RuntimeError):
            wpt_install._get_log_dir()

        # Fails closed on win32 when icacls.exe is missing
        with patch.dict(os.environ, {'PROGRAMDATA': str(win_pd)}, clear=False), patch.object(
            wpt_install.sys, 'platform', 'win32'
        ), patch.object(wpt_install, '_find_trusted_tool', return_value=None), pytest.raises(RuntimeError):
            wpt_install._get_log_dir()

    def test_trusted_roots_excludes_bare_windows_temp(self, tmp_path):
        win_root = tmp_path / 'Windows'
        win_temp = win_root / 'Temp'
        win_temp.mkdir(parents=True)
        (win_temp / 'nssm.exe').write_text('evil', encoding='utf-8')
        (win_root / 'System32').mkdir()

        with patch.dict(
            os.environ,
            {
                'PROGRAMFILES': '',
                'PROGRAMFILES(X86)': '',
                'SYSTEMROOT': str(win_root),
                'WINDIR': str(win_root),
                'PATH': str(win_temp),
            },
            clear=False,
        ):
            assert wpt_install._find_trusted_tool('nssm.exe') is None
            assert wpt_remove._find_trusted_tool('nssm.exe') is None

    def test_main_rolls_back_on_post_relocate_failure(self, tmp_path):
        src_dir = tmp_path / 'src'
        src_dir.mkdir()
        (src_dir / 'migasfree-agent.exe').write_text('new', encoding='utf-8')
        pf_dir = tmp_path / 'pf'
        target_dir = pf_dir / 'migasfree-agent'
        target_dir.mkdir(parents=True)
        (target_dir / 'migasfree-agent.exe').write_text('old', encoding='utf-8')

        with patch.dict(
            os.environ, {'WPT_INSTALL_DIR': str(src_dir), 'PROGRAMFILES': str(pf_dir)}, clear=False
        ), patch.object(wpt_install, 'stop_service'), patch.object(
            wpt_install, 'register_in_app_paths', return_value=True
        ), patch.object(wpt_install, 'create_shim', return_value=True), patch.object(
            wpt_install, 'configure_service', return_value=False
        ), pytest.raises(SystemExit) as exc:
            wpt_install.main()
        assert exc.value.code == 1
        assert (target_dir / 'migasfree-agent.exe').read_text(encoding='utf-8') == 'old'
        assert not (pf_dir / 'migasfree-agent.backup').exists()

        # Fresh install failure cleans up newly created target_dir instead of leaving orphans
        fresh_pf = tmp_path / 'fresh_pf'
        fresh_target = fresh_pf / 'migasfree-agent'
        with patch.dict(
            os.environ, {'WPT_INSTALL_DIR': str(src_dir), 'PROGRAMFILES': str(fresh_pf)}, clear=False
        ), patch.object(wpt_install, 'stop_service'), patch.object(
            wpt_install, 'register_in_app_paths', return_value=True
        ), patch.object(wpt_install, 'create_shim', return_value=True), patch.object(
            wpt_install, 'configure_service', return_value=False
        ), pytest.raises(SystemExit) as exc:
            wpt_install.main()
        assert exc.value.code == 1
        assert not fresh_target.exists()

    def test_wait_service_deleted_polls_until_absent(self):
        results = [MagicMock(returncode=0), MagicMock(returncode=1060)]
        with patch.object(wpt_install.sys, 'platform', 'win32'), patch('time.sleep') as mock_sleep, patch(
            'subprocess.run', side_effect=results
        ) as mock_run:
            wpt_install._wait_service_deleted(r'C:\Windows\System32\sc.exe')
        assert mock_run.call_count == 2
        mock_sleep.assert_called_once_with(0.5)

    def test_create_shim_and_update_pkg_list(self, tmp_path):
        pf_dir = tmp_path / 'pf'
        wpt_dir = pf_dir / 'wpt'
        wpt_dir.mkdir(parents=True)
        with patch.dict(os.environ, {'PROGRAMFILES': str(pf_dir)}, clear=False):
            assert wpt_install.create_shim(r'C:\pf\migasfree-agent.exe') is True
        assert 'migasfree-agent.exe' in (wpt_dir / wpt_install.SHIM_NAME).read_text(encoding='utf-8')

        target = tmp_path / 'installed'
        target.mkdir()
        (target / 'a.exe').write_text('a', encoding='utf-8')
        pkg_list = tmp_path / 'pkg.list'
        with patch.dict(os.environ, {'WPT_PKG_LIST': str(pkg_list)}, clear=False):
            wpt_install.update_pkg_list(str(target))
        assert str(target / 'a.exe') in pkg_list.read_text(encoding='utf-8')

    def test_stop_service_ends_scheduled_task_on_upgrade(self):
        with patch.object(wpt_install.sys, 'platform', 'win32'), patch.object(
            wpt_install, '_get_nssm_exe', return_value=None
        ), patch.object(
            wpt_install,
            '_find_trusted_tool',
            side_effect=lambda name: (
                r'C:\Windows\System32\schtasks.exe'
                if name == 'schtasks.exe'
                else (r'C:\Windows\System32\tasklist.exe' if name == 'tasklist.exe' else None)
            ),
        ), patch('subprocess.run', return_value=MagicMock(returncode=0, stdout='INFO: No tasks')) as mock_run:
            wpt_install.stop_service()

        cmds = [c[0][0] for c in mock_run.call_args_list]
        assert [r'C:\Windows\System32\schtasks.exe', '/end', '/tn', wpt_install.SERVICE_NAME] in cmds
        assert any('tasklist.exe' in cmd[0] for cmd in cmds)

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

        # Successful atomic swap + finalize clears src_dir
        backup = wpt_install._relocate_files(str(src_dir), str(dst_dir))
        wpt_install._finalize_relocate(str(src_dir), str(dst_dir), backup)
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

    def test_configure_service_nssm_logs_in_programdata(self, tmp_path):
        with patch.object(wpt_install, '_get_nssm_exe', return_value=r'C:\Program Files\nssm\nssm.exe'), patch.dict(
            os.environ, {'PROGRAMDATA': str(tmp_path)}, clear=False
        ), patch('subprocess.run') as mock_run:
            ok = wpt_install.configure_service(r'C:\Program Files\migasfree-agent\migasfree-agent.exe', str(tmp_path))

        assert ok is True
        cmds = [c[0][0] for c in mock_run.call_args_list]
        stdout_cmds = [cmd for cmd in cmds if 'AppStdout' in cmd]
        assert len(stdout_cmds) == 1
        assert str(tmp_path / 'migasfree-agent' / 'logs' / 'agent.log') in stdout_cmds[0]


class TestWPTRemoveScript:
    def test_remove_service_schtasks_no_shell_true(self):
        with patch.object(wpt_remove, '_get_nssm_exe', return_value=None), patch.object(
            wpt_remove,
            '_find_trusted_tool',
            side_effect=lambda name: r'C:\Windows\System32\schtasks.exe' if name == 'schtasks.exe' else None,
        ), patch('subprocess.run', return_value=MagicMock(returncode=0)) as mock_run:
            assert wpt_remove.remove_service() is True

        assert mock_run.call_count == 3
        for call in mock_run.call_args_list:
            assert isinstance(call[0][0], list)
            assert call[1].get('shell', False) is False
        assert any('/delete' in call[0][0] for call in mock_run.call_args_list)

    def test_remove_service_sc_fallback_when_nssm_missing(self):
        with patch.object(wpt_remove, '_get_nssm_exe', return_value=None), patch.object(
            wpt_remove,
            '_find_trusted_tool',
            side_effect=lambda name: r'C:\Windows\System32\sc.exe' if name == 'sc.exe' else None,
        ), patch.object(wpt_remove, '_wait_for_service_stop'), patch(
            'subprocess.run', return_value=MagicMock(returncode=0)
        ) as mock_run:
            assert wpt_remove.remove_service() is True
        cmds = [c[0][0] for c in mock_run.call_args_list]
        assert any('delete' in cmd for cmd in cmds)

    def test_remove_service_nssm_waits_for_stop(self):
        stopped_res = MagicMock(returncode=0, stdout='STATE : 1 STOPPED\n')
        deleted_res = MagicMock(returncode=1060, stdout='')
        with patch.object(wpt_remove, '_get_nssm_exe', return_value=r'C:\Program Files\nssm\nssm.exe'), patch.object(
            wpt_remove.sys, 'platform', 'win32'
        ), patch.object(
            wpt_remove,
            '_find_trusted_tool',
            side_effect=lambda name: r'C:\Windows\System32\sc.exe' if name == 'sc.exe' else None,
        ), patch.object(wpt_remove, '_wait_service_deleted'), patch(
            'subprocess.run', side_effect=[stopped_res, stopped_res, MagicMock(returncode=0), deleted_res]
        ) as mock_run:
            assert wpt_remove.remove_service() is True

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
