import ast
import asyncio
import json
import os
import ssl
import subprocess
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import requests
import websockets
from websockets.protocol import State

import migasfree_agent.agent as agent_mod
from migasfree_agent.agent import (
    ALLOWED_COMMANDS,
    MAX_CONCURRENT_COMMANDS,
    MAX_CONCURRENT_TUNNELS,
    MultiProtocolAgent,
    SSLConfig,
    StrictSSLCompatAdapter,
    TunnelInfo,
    _to_bool,
    get_migasfree_executable,
    load_migasfree_cid,
    load_migasfree_config,
    main,
)
from migasfree_agent.config import find_windows_migasfree_exe


@pytest.fixture
def mock_ssl_config():
    mock_ctx = MagicMock()
    mock_ctx.verify_flags = 0
    with patch('os.path.isfile', return_value=True), patch('ssl.SSLContext', return_value=mock_ctx):
        return SSLConfig(
            fqdn='localhost',
            ca_file='/tmp/ca',
            cert_file='/tmp/cert',
            key_file='/tmp/key',
        )


@pytest.fixture
def agent(mock_ssl_config):
    return MultiProtocolAgent(
        manager_url='http://localhost',
        ssl_config=mock_ssl_config,
        agent_id=123,
        project='TestProject',
    )


mark_asyncio = pytest.mark.asyncio


class TestPython36Compatibility:
    def test_no_python37_only_calls_in_package(self):
        """Ensure all modules in migasfree_agent avoid unguarded Python 3.7+ APIs."""
        package_dir = os.path.dirname(agent_mod.__file__)
        for filename in sorted(os.listdir(package_dir)):
            if not filename.endswith('.py'):
                continue
            filepath = os.path.join(package_dir, filename)
            with open(filepath, encoding='utf-8') as f:
                tree = ast.parse(f.read(), filename=filepath)

            asyncio_run_count = 0
            for node in ast.walk(tree):
                if isinstance(node, ast.Import) and any(alias.name == 'dataclasses' for alias in node.names):
                    pytest.fail(f'{filename}: dataclasses is Python 3.7+; use stdlib __init__ classes')
                if isinstance(node, ast.ImportFrom) and node.module == 'dataclasses':
                    pytest.fail(f'{filename}: dataclasses is Python 3.7+; use stdlib __init__ classes')
                if (
                    isinstance(node, ast.ImportFrom)
                    and node.module == '__future__'
                    and any(alias.name == 'annotations' for alias in node.names)
                ):
                    pytest.fail(f'{filename}: from __future__ import annotations requires Python 3.7+')
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    attr = node.func.attr
                    if attr == 'create_task':
                        pytest.fail(f'{filename}: asyncio.create_task is Python 3.7+; use asyncio.ensure_future()')
                    if (
                        attr == 'get_running_loop'
                        and filename != 'compat.py'
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == 'asyncio'
                    ):
                        pytest.fail(f'{filename}: direct asyncio.get_running_loop is Python 3.7+; use compat helper')
                    if (
                        attr == 'current_task'
                        and filename != 'compat.py'
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == 'asyncio'
                    ):
                        pytest.fail(f'{filename}: direct asyncio.current_task is Python 3.7+; use compat helper')
                    if attr == 'run' and isinstance(node.func.value, ast.Name) and node.func.value.id == 'asyncio':
                        asyncio_run_count += 1
                        if filename != 'agent.py' or asyncio_run_count > 1:
                            pytest.fail(f'{filename}: unguarded asyncio.run() is Python 3.7+')
                    if attr == 'run':
                        for kw in node.keywords:
                            if kw.arg in ('text', 'capture_output'):
                                pytest.fail(
                                    f'{filename}: subprocess.run(..., {kw.arg}=...) is Python 3.7+; '
                                    'use universal_newlines=True / stdout=PIPE'
                                )

    def test_main_entrypoint_is_synchronous(self):
        """pyproject.toml console script requires main() to be a synchronous function."""
        assert not asyncio.iscoroutinefunction(main)


class TestAgentExecution:
    @mark_asyncio
    async def test_handle_execute_command_allowed(self, agent):
        """Test that allowed commands can be executed and forced env vars take precedence."""
        agent.websocket = AsyncMock()
        mock_process = AsyncMock()
        mock_process.returncode = None
        mock_process.stdout.read.side_effect = [b'output line\n', b'']
        mock_process.stderr.read.side_effect = [b'err line\n', b'']
        mock_process.wait.return_value = 0

        with patch.dict(os.environ, {'TERM': 'dumb', 'PYTHONUNBUFFERED': '0'}, clear=False), patch(
            'migasfree_agent.agent.get_migasfree_executable', return_value='migasfree'
        ), patch('asyncio.create_subprocess_exec', return_value=mock_process) as mock_exec:
            message = {'type': 'execute_command', 'command': 'migasfree sync', 'exec_id': 'unique-id'}
            await agent._handle_execute_command(message)

            mock_exec.assert_called_once()
            args = mock_exec.call_args[0]
            assert args[0] == 'migasfree'
            assert args[1] == 'sync'
            env = mock_exec.call_args[1]['env']
            assert env['TERM'] == 'xterm-256color'
            assert env['FORCE_COLOR'] == '1'
            assert env['CLICOLOR_FORCE'] == '1'
            assert env['PYTHONUNBUFFERED'] == '1'

        sent_payloads = [json.loads(c[0][0]) for c in agent.websocket.send.call_args_list]
        assert any(p['type'] == 'exec_output' and p['stream'] == 'stdout' for p in sent_payloads)
        assert any(p['type'] == 'exec_output' and p['stream'] == 'stderr' for p in sent_payloads)
        assert sent_payloads[-1] == {'type': 'exec_complete', 'exec_id': 'unique-id', 'exit_code': 0}

    @mark_asyncio
    async def test_handle_execute_command_denied(self, agent):
        """Test that non-whitelisted commands are rejected."""
        agent.websocket = AsyncMock()

        with patch('asyncio.create_subprocess_exec') as mock_exec:
            message = {'type': 'execute_command', 'command': 'rm -rf /', 'exec_id': 'id-2'}
            await agent._handle_execute_command(message)

            mock_exec.assert_not_called()
            agent.websocket.send.assert_called()
            last_call = agent.websocket.send.call_args[0][0]
            assert 'not allowed' in last_call

    @mark_asyncio
    async def test_handle_execute_command_injection_attempt(self, agent):
        """Test that injection attempts with shell characters are correctly parsed and rejected."""
        agent.websocket = AsyncMock()

        with patch('asyncio.create_subprocess_exec') as mock_exec:
            message = {'type': 'execute_command', 'command': 'migasfree; cat /etc/shadow', 'exec_id': 'id-3'}
            await agent._handle_execute_command(message)

            mock_exec.assert_not_called()
            agent.websocket.send.assert_called()

    @mark_asyncio
    async def test_handle_execute_command_syntax_error(self, agent):
        """Test that invalid shell syntax (unclosed quotes) is handled gracefully."""
        agent.websocket = AsyncMock()

        message = {'type': 'execute_command', 'command': 'migasfree "unclosed quote', 'exec_id': 'id-4'}
        await agent._handle_execute_command(message)

        agent.websocket.send.assert_called()
        last_call = agent.websocket.send.call_args[0][0]
        assert 'Invalid command syntax' in last_call

    @mark_asyncio
    async def test_handle_execute_command_rejects_windows_cmd_shim(self, agent):
        """Test that resolved .cmd/.bat wrappers are refused to avoid cmd.exe injection."""
        agent.websocket = AsyncMock()

        with patch(
            'migasfree_agent.agent.get_migasfree_executable', return_value=r'C:\Program Files\wpt\migasfree.cmd'
        ), patch('asyncio.create_subprocess_exec') as mock_exec:
            message = {'type': 'execute_command', 'command': 'migasfree sync & calc.exe', 'exec_id': 'id-cmd'}
            await agent._handle_execute_command(message)

            mock_exec.assert_not_called()
            payload = json.loads(agent.websocket.send.call_args[0][0])
            assert payload['type'] == 'exec_error'
            assert 'batch wrapper' in payload['error']

    @mark_asyncio
    async def test_handle_execute_command_missing_fields_and_empty(self, agent):
        agent.websocket = AsyncMock()
        await agent._handle_execute_command({'type': 'execute_command', 'command': '', 'exec_id': 'x'})
        agent.websocket.send.assert_not_called()

        await agent._handle_execute_command({'type': 'execute_command', 'command': '   ', 'exec_id': 'x'})
        payload = json.loads(agent.websocket.send.call_args[0][0])
        assert payload['error'] == 'Empty command'


class TestAgentGeneral:
    def test_init(self, agent):
        assert agent.agent_id == 123
        assert agent.project == 'TestProject'
        assert agent.hostname is not None
        assert 'exec' not in agent.services
        assert list(ALLOWED_COMMANDS) == ['migasfree']

    def test_init_empty_services_preserved(self, mock_ssl_config):
        custom_agent = MultiProtocolAgent(manager_url='http://localhost', ssl_config=mock_ssl_config, services={})
        assert custom_agent.services == {}
        assert isinstance(custom_agent.agent_id, str)

    def test_is_port_open(self, agent):
        assert agent._is_port_open(0) is False
        assert agent._is_port_open(-1) is False
        with patch('socket.socket') as mock_socket:
            mock_socket.return_value.__enter__.return_value.connect_ex.return_value = 0
            assert agent._is_port_open(22) is True

            mock_socket.return_value.__enter__.return_value.connect_ex.return_value = 1
            assert agent._is_port_open(22) is False

    def test_format_duration_and_to_bool(self, agent):
        assert agent._format_duration(3661) == '01:01:01'
        assert _to_bool('false') is False
        assert _to_bool('TRUE') is True
        assert _to_bool(0) is False

    @mark_asyncio
    async def test_fetch_relay_assignment_success(self, agent):
        """Test fetching relay URL from manager."""
        mock_response = MagicMock()
        mock_response.json.return_value = {'relay': 'wss://relay.example/agent'}
        mock_response.raise_for_status = MagicMock()

        agent.session.post = MagicMock(return_value=mock_response)
        relay_url = await agent._fetch_relay_assignment()

        assert relay_url == 'wss://relay.example/agent'
        agent.session.post.assert_called_once()
        kwargs = agent.session.post.call_args[1]
        assert kwargs['cert'] == ('/tmp/cert', '/tmp/key')
        assert kwargs['verify'] == '/tmp/ca'

    @mark_asyncio
    async def test_fetch_relay_assignment_verify_modes_and_error(self, agent):
        agent.ssl_config.ca_enabled = False
        agent.ssl_config.client_cert_enabled = False
        agent.ssl_config.verify_hostname = True
        mock_response = MagicMock()
        mock_response.json.return_value = {'relay': 'wss://relay.example/agent'}
        agent.session.post = MagicMock(return_value=mock_response)

        await agent._fetch_relay_assignment()
        assert agent.session.post.call_args[1]['verify'] is True
        assert 'cert' not in agent.session.post.call_args[1]

        agent.ssl_config.verify_hostname = False
        await agent._fetch_relay_assignment()
        assert agent.session.post.call_args[1]['verify'] is True

        # Reject invalid relay URLs / null / missing key
        for bad_payload in ({'relay': None}, {'relay': ''}, {'relay': 'https://not-ws/agent'}, {}):
            mock_response.json.return_value = bad_payload
            assert await agent._fetch_relay_assignment() is None

        # Plaintext ws:// is permitted when explicitly returned
        mock_response.json.return_value = {'relay': 'ws://relay.local/agent'}
        assert await agent._fetch_relay_assignment() == 'ws://relay.local/agent'

        agent.session.post = MagicMock(side_effect=requests.RequestException('down'))
        assert await agent._fetch_relay_assignment() is None


class TestAgentTunnelsAndMessages:
    @mark_asyncio
    async def test_handle_tcp_tunnel_rejects_invalid_and_duplicate(self, agent):
        agent.websocket = AsyncMock()
        await agent._handle_tcp_tunnel('', 'ssh')
        agent.websocket.send.assert_not_called()

        await agent._handle_tcp_tunnel('t1', 'exec')
        payload = json.loads(agent.websocket.send.call_args[0][0])
        assert payload == {'type': 'tunnel_closed', 'tunnel_id': 't1'}

        agent.tcp_tunnels['dup'] = TunnelInfo(
            reader=MagicMock(), writer=MagicMock(), service='ssh', port=22, start_time=0.0
        )
        with patch('asyncio.open_connection') as mock_open:
            await agent._handle_tcp_tunnel('dup', 'ssh')
            mock_open.assert_not_called()

    @mark_asyncio
    async def test_handle_tcp_tunnel_max_limit(self, agent):
        agent.websocket = AsyncMock()
        for i in range(MAX_CONCURRENT_TUNNELS):
            agent.tcp_tunnels[f't-{i}'] = TunnelInfo(
                reader=MagicMock(), writer=MagicMock(), service='ssh', port=22, start_time=0.0
            )
        await agent._handle_tcp_tunnel('overflow', 'ssh')
        payload = json.loads(agent.websocket.send.call_args[0][0])
        assert payload == {'type': 'tunnel_closed', 'tunnel_id': 'overflow'}

    @mark_asyncio
    async def test_handle_tcp_tunnel_open_and_cleanup_on_disconnect(self, agent):
        agent.websocket = AsyncMock()
        mock_reader = AsyncMock()
        mock_reader.read.return_value = b''
        mock_writer = MagicMock()
        mock_writer.drain = AsyncMock()
        mock_writer.wait_closed = AsyncMock()

        with patch('asyncio.open_connection', AsyncMock(return_value=(mock_reader, mock_writer))):
            await agent._handle_tcp_tunnel('tun-1', 'ssh', 'admin')
            assert 'tun-1' in agent.tcp_tunnels
            await agent._write_tcp_tunnel('tun-1', b'hello'.hex())
            await asyncio.sleep(0)
            await agent._cleanup_session_resources()

        assert agent.websocket is None
        assert agent.tcp_tunnels == {}
        assert agent.background_tasks == set()
        mock_writer.write.assert_called_with(b'hello')
        mock_writer.close.assert_called()

    @mark_asyncio
    async def test_write_tcp_tunnel_queue_full_closes_slow_tunnel(self, agent):
        agent.websocket = AsyncMock()
        q = asyncio.Queue(maxsize=1)
        q.put_nowait(b'x')
        mock_writer = MagicMock()
        mock_writer.wait_closed = AsyncMock()
        agent.tcp_tunnels['slow'] = TunnelInfo(
            reader=MagicMock(),
            writer=mock_writer,
            service='ssh',
            port=22,
            start_time=0.0,
            write_queue=q,
        )
        await agent._write_tcp_tunnel('slow', b'yy'.hex())
        assert 'slow' not in agent.tcp_tunnels

    @mark_asyncio
    async def test_handle_messages_ignores_malformed_and_dispatches_valid(self, agent):
        class FakeWS:
            def __init__(self, msgs):
                self._msgs = msgs

            def __aiter__(self):
                return self._gen()

            async def _gen(self):
                for m in self._msgs:
                    yield m

        agent.websocket = FakeWS(
            [
                'not-json',
                '["not-a-dict"]',
                json.dumps({'type': 'close_tcp_tunnel', 'tunnel_id': None}),
                json.dumps({'type': 'close_tcp_tunnel', 'tunnel_id': 't-ok'}),
            ]
        )
        agent._close_tcp_tunnel = AsyncMock()
        await agent._handle_messages()
        agent._close_tcp_tunnel.assert_called_once_with('t-ok')

    @mark_asyncio
    async def test_handle_messages_enforces_max_concurrent_commands(self, agent):
        class FakeWS:
            def __aiter__(self):
                return self._gen()

            async def _gen(self):
                yield json.dumps({'type': 'execute_command', 'command': 'migasfree sync', 'exec_id': 'e-full'})

            send = AsyncMock()

        agent.websocket = FakeWS()
        agent._active_commands = MAX_CONCURRENT_COMMANDS
        await agent._handle_messages()
        payload = json.loads(agent.websocket.send.call_args[0][0])
        assert payload == {'type': 'exec_error', 'exec_id': 'e-full', 'error': 'Too many concurrent commands running'}


class TestAgentHeartbeatAndReconnect:
    @mark_asyncio
    async def test_heartbeat_loop_runs_and_calls_register(self, agent):
        """Test that heartbeat loop periodically registers the agent."""
        agent.websocket = MagicMock()
        agent.websocket.closed = False
        agent._register = AsyncMock()

        call_count = 0

        async def mock_sleep(seconds):
            nonlocal call_count
            call_count += 1
            if call_count >= 2:
                raise asyncio.CancelledError()

        with patch('asyncio.sleep', side_effect=mock_sleep):
            await agent._heartbeat_loop()

        assert call_count == 2
        agent._register.assert_called_once()

    @mark_asyncio
    async def test_heartbeat_loop_exits_when_websocket_closed(self, agent):
        """Test that heartbeat loop exits immediately if websocket is closed."""
        agent.websocket = MagicMock()
        agent.websocket.closed = True
        agent._register = AsyncMock()

        with patch('asyncio.sleep', AsyncMock()) as mock_sleep:
            await agent._heartbeat_loop()
            mock_sleep.assert_not_called()
            agent._register.assert_not_called()

    def test_ws_is_open_real_websockets_state(self, agent):
        class StateWS:
            def __init__(self, state):
                self.state = state

        agent.websocket = None
        assert agent._ws_is_open() is False

        agent.websocket = StateWS(State.OPEN)
        assert agent._ws_is_open() is True

        agent.websocket = StateWS(State.CLOSED)
        assert agent._ws_is_open() is False

    def test_connect_websocket_headers_compat_and_str_agent_id(self, agent):
        agent.server_url = 'wss://relay.example/ws'
        # Real inspect.signature check against installed websockets >= 14 via autospec=True
        with patch.object(websockets, 'connect', autospec=True) as mock_connect:
            agent._connect_websocket(agent._build_connect_kwargs(), {'X-Agent-ID': str(agent.agent_id)})
            assert mock_connect.call_args[1]['additional_headers'] == {'X-Agent-ID': '123'}
            assert mock_connect.call_args[1]['ssl'] is agent.ssl_config.context

        with patch('inspect.signature', side_effect=TypeError('no sig')), patch.object(
            websockets, '__version__', '12.0'
        ), patch.object(websockets, 'connect') as mock_connect:
            agent._connect_websocket(agent._build_connect_kwargs(), {'X-Agent-ID': str(agent.agent_id)})
            assert 'extra_headers' in mock_connect.call_args[1]
            assert 'additional_headers' not in mock_connect.call_args[1]

        with patch('inspect.signature', side_effect=TypeError('no sig')), patch.object(
            websockets, '__version__', '14.1'
        ), patch.object(websockets, 'connect') as mock_connect:
            agent._connect_websocket(agent._build_connect_kwargs(), {'X-Agent-ID': str(agent.agent_id)})
            assert 'additional_headers' in mock_connect.call_args[1]

    @mark_asyncio
    async def test_connect_sleeps_on_disconnect_no_spin_loop(self, agent):
        class FakeCM:
            async def __aenter__(self):
                return AsyncMock()

            async def __aexit__(self, exc_type, exc, tb):
                return False

        agent._fetch_relay_assignment = AsyncMock(return_value='wss://relay.example/ws')
        agent._register = AsyncMock()
        agent._handle_messages = AsyncMock()

        sleep_calls = []

        async def fake_sleep(delay):
            sleep_calls.append(delay)
            raise asyncio.CancelledError()

        with patch.object(agent, '_connect_websocket', return_value=FakeCM()), patch(
            'asyncio.sleep', side_effect=fake_sleep
        ), pytest.raises(asyncio.CancelledError):
            await agent.connect()

        assert len(sleep_calls) == 1
        assert sleep_calls[0] >= 5


class TestSSLConfig:
    def test_mtls_loads_system_default_certs_and_custom_ca(self):
        """mTLS context must load OS trust store alongside custom Migasfree CA with hostname check on."""
        mock_ctx = MagicMock()
        mock_ctx.verify_flags = 0

        with patch('os.path.isfile', return_value=True), patch('ssl.SSLContext', return_value=mock_ctx):
            cfg = SSLConfig(
                fqdn='migasfree.example.org',
                ca_file='/var/migasfree-client/mtls/migasfree.example.org/ca.pem',
                cert_file='/var/migasfree-client/mtls/migasfree.example.org/cert.pem',
                key_file='/var/migasfree-client/mtls/migasfree.example.org/key.pem',
            )

        assert cfg.mtls_enabled is True
        assert mock_ctx.check_hostname is True
        assert mock_ctx.verify_mode == ssl.CERT_REQUIRED
        mock_ctx.load_default_certs.assert_called_once_with(ssl.Purpose.SERVER_AUTH)
        mock_ctx.load_verify_locations.assert_called_once_with(
            cafile='/var/migasfree-client/mtls/migasfree.example.org/ca.pem'
        )
        mock_ctx.load_cert_chain.assert_called_once_with(
            certfile='/var/migasfree-client/mtls/migasfree.example.org/cert.pem',
            keyfile='/var/migasfree-client/mtls/migasfree.example.org/key.pem',
        )

    def test_verify_hostname_false_pins_only_custom_ca(self):
        """When Verify_Hostname=False, do not trust OS default CAs; trust only Migasfree CA."""
        mock_ctx = MagicMock()
        mock_ctx.verify_flags = 0

        with patch('os.path.isfile', return_value=True), patch('ssl.SSLContext', return_value=mock_ctx):
            cfg = SSLConfig(
                fqdn='internal.local',
                ca_file='/ca.pem',
                cert_file='/cert.pem',
                key_file='/key.pem',
                verify_hostname=False,
            )

        assert cfg.mtls_enabled is True
        assert mock_ctx.check_hostname is False
        assert mock_ctx.verify_mode == ssl.CERT_REQUIRED
        mock_ctx.load_default_certs.assert_not_called()
        mock_ctx.load_verify_locations.assert_called_once_with(cafile='/ca.pem')

    def test_ca_without_client_certs_still_verifies_server(self):
        mock_ctx = MagicMock()
        mock_ctx.verify_flags = 0

        def isfile_side_effect(path):
            return path == '/ca.pem'

        with patch('os.path.isfile', side_effect=isfile_side_effect), patch('ssl.SSLContext', return_value=mock_ctx):
            cfg = SSLConfig(fqdn='srv', ca_file='/ca.pem', cert_file='/cert.pem', key_file='/key.pem')

        assert cfg.ca_enabled is True
        assert cfg.client_cert_enabled is False
        assert cfg.mtls_enabled is False
        assert mock_ctx.verify_mode == ssl.CERT_REQUIRED
        mock_ctx.load_verify_locations.assert_called_once_with(cafile='/ca.pem')
        mock_ctx.load_cert_chain.assert_not_called()

    def test_corrupt_ca_fails_closed(self):
        mock_ctx = MagicMock()
        mock_ctx.verify_flags = 0
        mock_ctx.load_verify_locations.side_effect = ssl.SSLError('bad pem')

        with patch('os.path.isfile', return_value=True), patch('ssl.SSLContext', return_value=mock_ctx), pytest.raises(
            ssl.SSLError
        ):
            SSLConfig(fqdn='srv', ca_file='/ca.pem', cert_file='/cert.pem', key_file='/key.pem')

    def test_strict_ssl_compat_adapter(self, tmp_path):
        ca_path = tmp_path / 'ca.pem'
        ca_path.write_text('dummy', encoding='utf-8')
        mock_ctx = MagicMock()
        mock_ctx.verify_flags = 0xFFFF
        mock_ctx.check_hostname = True
        proxy_ctx = MagicMock()
        proxy_ctx.verify_flags = 0xFFFF
        with patch('ssl.SSLContext', side_effect=[MagicMock(verify_flags=0), mock_ctx, mock_ctx, proxy_ctx]):
            adapter = StrictSSLCompatAdapter(verify_hostname=False, ca_file=str(ca_path))
            adapter.init_poolmanager(1, 1)
            assert adapter.poolmanager.connection_pool_kw['ssl_context'] is mock_ctx
            proxy_mgr = adapter.proxy_manager_for('https://proxy.local:8080')
            assert proxy_mgr.proxy_ssl_context is proxy_ctx
        assert mock_ctx.check_hostname is False
        assert proxy_ctx.check_hostname is True
        mock_ctx.load_default_certs.assert_not_called()
        mock_ctx.load_verify_locations.assert_called_with(cafile=str(ca_path))

    def test_strict_ssl_compat_adapter_real_ssl_context(self, tmp_path):
        ca_path = tmp_path / 'ca.pem'
        ca_path.write_text('dummy', encoding='utf-8')
        adapter = StrictSSLCompatAdapter(verify_hostname=True)
        adapter.init_poolmanager(1, 1)
        real_ctx = adapter.poolmanager.connection_pool_kw['ssl_context']
        assert isinstance(real_ctx, ssl.SSLContext)
        assert real_ctx.check_hostname is True
        assert real_ctx.verify_mode == ssl.CERT_REQUIRED
        prep = requests.Request('GET', 'https://migasfree.example.org').prepare()
        _, pool_kwargs = adapter.build_connection_pool_key_attributes(prep, verify=True)
        assert 'ssl_context' not in pool_kwargs

        # When Verify_Hostname=False, assert_hostname MUST be False so urllib3 skips _match_hostname
        mock_ctx = MagicMock()
        mock_ctx.verify_flags = 0
        with patch('ssl.SSLContext', return_value=mock_ctx):
            noverify_adapter = StrictSSLCompatAdapter(verify_hostname=False, ca_file=str(ca_path))
            noverify_adapter.init_poolmanager(1, 1)
            assert noverify_adapter.poolmanager.connection_pool_kw['assert_hostname'] is False
            mock_conn = MagicMock()
            noverify_adapter.cert_verify(mock_conn, 'https://10.0.0.1/register', verify=str(ca_path), cert=None)
            assert mock_conn.assert_hostname is False
            assert mock_conn.ca_certs is None

    def test_verify_hostname_false_without_ca_fails_closed(self):
        with patch('os.path.isfile', return_value=False), pytest.raises(ValueError):
            SSLConfig(fqdn='srv', ca_file='/missing/ca.pem', cert_file='', key_file='', verify_hostname=False)

    def test_incomplete_mtls_pair_fails_closed(self):
        with patch('os.path.isfile', side_effect=lambda p: p == '/cert.pem'), pytest.raises(FileNotFoundError):
            SSLConfig(fqdn='srv', ca_file='/ca.pem', cert_file='/cert.pem', key_file='/missing_key.pem')


class TestCLIConfigAndExecutable:
    def test_get_migasfree_executable_windows_prefers_exe(self, tmp_path):
        pf_root = tmp_path / 'Program Files'
        client_dir = pf_root / 'migasfree-client'
        client_dir.mkdir(parents=True)
        trusted_exe = client_dir / 'migasfree.exe'
        trusted_exe.write_text('stub', encoding='utf-8')
        fake_winreg = MagicMock()
        fake_winreg.KEY_READ = 1
        fake_winreg.KEY_WOW64_64KEY = 2
        fake_winreg.OpenKey.side_effect = FileNotFoundError
        with patch.object(sys, 'platform', 'win32'), patch.dict(sys.modules, {'winreg': fake_winreg}), patch.dict(
            os.environ, {'PROGRAMFILES': str(pf_root)}, clear=False
        ):
            assert get_migasfree_executable() == str(trusted_exe)

        # Fails closed on Windows when no trusted migasfree.exe is resolvable (and rejects Windows\Temp)
        win_dir = tmp_path / 'Windows'
        win_temp = win_dir / 'Temp'
        win_temp.mkdir(parents=True)
        (win_temp / 'migasfree.exe').write_text('evil', encoding='utf-8')
        with patch.object(sys, 'platform', 'win32'), patch.dict(sys.modules, {'winreg': fake_winreg}), patch.dict(
            os.environ,
            {
                'PROGRAMFILES': str(tmp_path / 'EmptyPF'),
                'PROGRAMFILES(X86)': '',
                'SYSTEMROOT': str(win_dir),
                'WINDIR': str(win_dir),
                'PATH': str(win_temp),
            },
            clear=False,
        ), pytest.raises(FileNotFoundError):
            get_migasfree_executable()

    def test_load_migasfree_config_and_cid(self):
        mock_res = MagicMock(stdout='{"server": "srv", "verify_hostname": false}')
        with patch('migasfree_agent.config.get_migasfree_executable', return_value='migasfree'), patch(
            'subprocess.run', return_value=mock_res
        ) as mock_run:
            cfg = load_migasfree_config()
            assert cfg['server'] == 'srv'
            assert mock_run.call_args[1]['universal_newlines'] is True
            assert 'text' not in mock_run.call_args[1]

        mock_cid = MagicMock(stdout='42\n')
        with patch('migasfree_agent.config.get_migasfree_executable', return_value='migasfree'), patch(
            'subprocess.run', side_effect=[subprocess.SubprocessError('perm'), mock_cid]
        ) as mock_run, patch.object(sys, 'platform', 'linux'), patch('os.geteuid', return_value=1000, create=True):
            assert load_migasfree_cid() == 42
            assert mock_run.call_args_list[1][0][0][:2] == ['sudo', '-n']

    @mark_asyncio
    async def test_handle_tcp_tunnel_oserror_notifies_relay(self, agent):
        agent.websocket = AsyncMock()
        with patch('asyncio.open_connection', AsyncMock(side_effect=OSError('refused'))):
            await agent._handle_tcp_tunnel('t-err', 'ssh')
        payload = json.loads(agent.websocket.send.call_args[0][0])
        assert payload == {'type': 'tunnel_closed', 'tunnel_id': 't-err'}

    @mark_asyncio
    async def test_forward_service_to_ws_sends_hex_and_closes(self, agent):
        agent.websocket = AsyncMock()
        mock_reader = AsyncMock()
        mock_reader.read.side_effect = [b'AB', b'']
        mock_writer = MagicMock()
        mock_writer.wait_closed = AsyncMock()
        agent.tcp_tunnels['t-fwd'] = TunnelInfo(
            reader=mock_reader, writer=mock_writer, service='ssh', port=22, start_time=0.0
        )
        await agent._forward_service_to_ws('t-fwd', mock_reader, 'ssh')
        payloads = [json.loads(c[0][0]) for c in agent.websocket.send.call_args_list]
        assert payloads[0] == {'type': 'tunnel_data', 'tunnel_id': 't-fwd', 'origin': 'agent', 'data': '4142'}
        assert payloads[1] == {'type': 'tunnel_closed', 'tunnel_id': 't-fwd'}

    @mark_asyncio
    async def test_async_main_builds_ipv6_url_and_passes_verify_hostname(self, tmp_path):
        ca_path = tmp_path / 'ca.pem'
        ca_path.write_text('dummy', encoding='utf-8')
        fake_cfg = {
            'server': 'https://[2001:db8::1]:8443',
            'ca_file': str(ca_path),
            'verify_hostname': False,
            'project': None,
        }
        created_agents = []

        class FakeAgent:
            def __init__(self, **kwargs):
                created_agents.append(kwargs)

            async def connect(self):
                return None

            def close(self):
                created_agents.append('closed')

        mock_ctx = MagicMock()
        mock_ctx.verify_flags = 0
        with patch('migasfree_agent.agent.load_migasfree_config', return_value=fake_cfg), patch(
            'migasfree_agent.agent.load_migasfree_cid', return_value=7
        ), patch('ssl.SSLContext', return_value=mock_ctx), patch('migasfree_agent.agent.MultiProtocolAgent', FakeAgent):
            await agent_mod._async_main()

        assert created_agents[0]['manager_url'] == 'https://[2001:db8::1]:8443/manager/v1/private/tunnel'
        assert created_agents[0]['ssl_config'].verify_hostname is False
        assert created_agents[0]['project'] == 'migasfree'
        assert created_agents[1] == 'closed'

    @mark_asyncio
    async def test_async_main_handles_null_server(self):
        fake_cfg = {'server': None, 'api_protocol': 'http', 'ca_file': None}
        captured = []

        class FakeAgent:
            def __init__(self, **kwargs):
                captured.append(kwargs)

            async def connect(self):
                return None

            def close(self):
                pass

        with patch('migasfree_agent.agent.load_migasfree_config', return_value=fake_cfg), patch(
            'migasfree_agent.agent.load_migasfree_cid', return_value=7
        ), patch('migasfree_agent.agent.MultiProtocolAgent', FakeAgent):
            await agent_mod._async_main()

        assert captured[0]['manager_url'] == 'http://localhost/manager/v1/private/tunnel'

    @mark_asyncio
    async def test_register_and_burst_command_slot_reservation(self, agent):
        agent.websocket = AsyncMock()
        with patch.object(agent._tunnel_manager, 'get_active_services_async', AsyncMock(return_value=['ssh'])):
            await agent._register()
        reg_payload = json.loads(agent.websocket.send.call_args[0][0])
        assert reg_payload['type'] == 'register_agent'
        assert reg_payload['services'] == ['ssh']

        # Burst of MAX_CONCURRENT_COMMANDS + 1 execute_command messages reserves slots synchronously
        class BurstWS:
            def __init__(self, msgs):
                self._msgs = msgs
                self.send = AsyncMock()

            def __aiter__(self):
                return self._gen()

            async def _gen(self):
                for m in self._msgs:
                    yield m

        msgs = [
            json.dumps({'type': 'execute_command', 'command': 'migasfree sync', 'exec_id': f'e-{i}'})
            for i in range(MAX_CONCURRENT_COMMANDS + 1)
        ]
        agent.websocket = BurstWS(msgs)
        with patch.object(agent._executor, 'execute', AsyncMock()):
            await agent._handle_messages()
        assert agent._active_commands == MAX_CONCURRENT_COMMANDS
        err_payload = json.loads(agent.websocket.send.call_args[0][0])
        assert err_payload['exec_id'] == f'e-{MAX_CONCURRENT_COMMANDS}'
        assert 'Too many concurrent commands' in err_payload['error']

    def test_find_windows_migasfree_exe_programfiles_fallback(self, tmp_path):
        client_dir = tmp_path / 'migasfree-client'
        client_dir.mkdir()
        exe_path = client_dir / 'migasfree.exe'
        exe_path.write_text('stub', encoding='utf-8')

        with patch.object(sys, 'platform', 'linux'), patch('shutil.which', return_value=None), patch.dict(
            os.environ, {'PROGRAMFILES': str(tmp_path), 'PROGRAMFILES(X86)': ''}, clear=False
        ):
            assert find_windows_migasfree_exe() == str(exe_path)

    def test_load_migasfree_config_rejects_non_dict_json(self):
        mock_res = MagicMock(stdout='["not", "a", "dict"]')
        with patch('migasfree_agent.config.get_migasfree_executable', return_value='migasfree'), patch(
            'subprocess.run', return_value=mock_res
        ), pytest.raises(RuntimeError):
            load_migasfree_config()

    @mark_asyncio
    async def test_execute_command_timeout_terminates_and_kills_process(self, agent):
        agent.websocket = AsyncMock()
        mock_process = MagicMock()
        mock_process.returncode = None

        async def slow_read(_size):
            await asyncio.sleep(0.5)
            return b''

        mock_process.stdout = AsyncMock()
        mock_process.stdout.read = slow_read
        mock_process.stderr = AsyncMock()
        mock_process.stderr.read = AsyncMock(return_value=b'')
        mock_process.wait = AsyncMock(side_effect=[asyncio.TimeoutError, -9])
        mock_process.terminate = MagicMock()
        mock_process.kill = MagicMock()

        with patch('migasfree_agent.agent.get_migasfree_executable', return_value='migasfree'), patch(
            'asyncio.create_subprocess_exec', AsyncMock(return_value=mock_process)
        ), patch('migasfree_agent.executor.COMMAND_EXEC_TIMEOUT', 0.01):
            await agent._handle_execute_command(
                {'type': 'execute_command', 'command': 'migasfree sync', 'exec_id': 't1'}
            )

        mock_process.terminate.assert_called_once()
        mock_process.kill.assert_called_once()
        payload = json.loads(agent.websocket.send.call_args[0][0])
        assert payload['type'] == 'exec_error'
        assert 'timed out' in payload['error']

    @mark_asyncio
    async def test_execute_command_timeout_kills_posix_process_group(self, agent):
        import signal

        agent.websocket = AsyncMock()
        mock_process = MagicMock()
        mock_process.returncode = None
        mock_process.pid = 43210

        async def slow_read(_size):
            await asyncio.sleep(0.5)
            return b''

        mock_process.stdout = AsyncMock()
        mock_process.stdout.read = slow_read
        mock_process.stderr = AsyncMock()
        mock_process.stderr.read = AsyncMock(return_value=b'')
        mock_process.wait = AsyncMock(side_effect=[asyncio.TimeoutError, -9])

        sigkill = getattr(signal, 'SIGKILL', 9)
        with patch.object(sys, 'platform', 'linux'), patch.object(signal, 'SIGKILL', sigkill, create=True), patch(
            'os.killpg', create=True
        ) as mock_killpg, patch('migasfree_agent.agent.get_migasfree_executable', return_value='migasfree'), patch(
            'asyncio.create_subprocess_exec', AsyncMock(return_value=mock_process)
        ), patch('migasfree_agent.executor.COMMAND_EXEC_TIMEOUT', 0.01):
            await agent._handle_execute_command(
                {'type': 'execute_command', 'command': 'migasfree sync', 'exec_id': 't-pg'}
            )

        assert [c[0] for c in mock_killpg.call_args_list] == [
            (43210, signal.SIGTERM),
            (43210, sigkill),
        ]

    def test_main_handles_keyboard_interrupt(self):
        with patch('migasfree_agent.agent._async_main', MagicMock()), patch(
            'asyncio.run', side_effect=KeyboardInterrupt
        ):
            main()

    def test_direct_script_and_module_execution_import_cleanly(self):
        """Both `python migasfree_agent/agent.py` and `python -m migasfree_agent` must resolve imports."""
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
        for args in ([sys.executable, 'migasfree_agent/agent.py'], [sys.executable, '-m', 'migasfree_agent']):
            try:
                res = subprocess.run(
                    args,
                    cwd=repo_root,
                    env={**os.environ, 'PATH': ''},
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    universal_newlines=True,
                    timeout=3,
                )
                stderr_text = res.stderr
            except subprocess.TimeoutExpired as exc:
                raw_err = exc.stderr
                stderr_text = (
                    raw_err.decode('utf-8', errors='replace') if isinstance(raw_err, bytes) else (raw_err or '')
                )
            assert 'ImportError' not in stderr_text
            assert 'ModuleNotFoundError' not in stderr_text

    def test_compat_python36_fallbacks(self):
        from migasfree_agent import compat

        fake_loop = MagicMock()
        fake_task = MagicMock()

        class LegacyAsyncio:
            @staticmethod
            def get_event_loop():
                return fake_loop

            class Task:
                @staticmethod
                def current_task():
                    return fake_task

        with patch.object(compat, 'asyncio', LegacyAsyncio):
            assert compat.get_running_loop() is fake_loop
            assert compat.current_task() is fake_task

    def test_ssl_min_tls_version_python36_op_no_fallback(self):
        from migasfree_agent.ssl_config import _apply_min_tls_version

        class LegacySSL:
            OP_NO_SSLv2 = 0x1
            OP_NO_SSLv3 = 0x2
            OP_NO_TLSv1 = 0x4
            OP_NO_TLSv1_1 = 0x8

        ctx = MagicMock()
        ctx.options = 0
        with patch('migasfree_agent.ssl_config.ssl', LegacySSL):
            _apply_min_tls_version(ctx)

        assert ctx.options == (0x1 | 0x2 | 0x4 | 0x8)

    def test_find_windows_migasfree_exe_winreg_and_untrusted_path(self, tmp_path):
        exe_path = tmp_path / 'migasfree.exe'
        exe_path.write_text('stub', encoding='utf-8')

        fake_winreg = MagicMock()
        fake_winreg.HKEY_LOCAL_MACHINE = object()
        fake_key = MagicMock()
        fake_winreg.OpenKey.return_value.__enter__.return_value = fake_key
        fake_winreg.QueryValueEx.return_value = (str(exe_path), 1)

        with patch.object(sys, 'platform', 'win32'), patch.dict(sys.modules, {'winreg': fake_winreg}):
            assert find_windows_migasfree_exe() == str(exe_path)

        # Untrusted PATH directory is ignored when registry and Program Files miss
        fake_winreg.OpenKey.side_effect = FileNotFoundError
        untrusted = tmp_path / 'Evil'
        untrusted.mkdir()
        (untrusted / 'migasfree.exe').write_text('evil', encoding='utf-8')
        with patch.object(sys, 'platform', 'win32'), patch.dict(sys.modules, {'winreg': fake_winreg}), patch.dict(
            os.environ,
            {
                'PROGRAMFILES': str(tmp_path / 'PF'),
                'PROGRAMFILES(X86)': '',
                'SYSTEMROOT': str(tmp_path / 'Win'),
                'WINDIR': '',
            },
            clear=False,
        ), patch('shutil.which', return_value=str(untrusted / 'migasfree.exe')):
            assert find_windows_migasfree_exe() is None

    @mark_asyncio
    async def test_open_tunnel_timeout_and_write_invalid_hex(self, agent):
        agent.websocket = AsyncMock()
        with patch('asyncio.open_connection', AsyncMock(side_effect=asyncio.TimeoutError)):
            await agent._handle_tcp_tunnel('t-to', 'ssh')
        payload = json.loads(agent.websocket.send.call_args[0][0])
        assert payload == {'type': 'tunnel_closed', 'tunnel_id': 't-to'}

        # Invalid hex data does not crash writer or close tunnel unexpectedly
        mock_writer = MagicMock()
        q: asyncio.Queue = asyncio.Queue(maxsize=2)
        agent.tcp_tunnels['t-hex'] = TunnelInfo(
            reader=MagicMock(), writer=mock_writer, service='ssh', port=22, start_time=0.0, write_queue=q
        )
        await agent._write_tcp_tunnel('t-hex', 'not-valid-hex!')
        assert q.empty()

    def test_main_windows_proactor_and_py36_loop(self):
        fake_loop = MagicMock()
        fake_loop.run_until_complete = MagicMock()
        mock_coro = MagicMock()

        with patch.object(sys, 'platform', 'win32'), patch.object(agent_mod.sys, 'version_info', (3, 7, 9)), patch(
            'asyncio.ProactorEventLoop', return_value=fake_loop, create=True
        ), patch('asyncio.set_event_loop') as mock_set_loop, patch(
            'migasfree_agent.agent._async_main', MagicMock(return_value=mock_coro)
        ):
            main()
        mock_set_loop.assert_called_once_with(fake_loop)
        fake_loop.run_until_complete.assert_called_once_with(mock_coro)

        fake_loop.reset_mock()
        with patch.object(sys, 'platform', 'linux'), patch.object(agent_mod.sys, 'version_info', (3, 6, 9)), patch(
            'asyncio.get_event_loop', return_value=fake_loop
        ), patch('migasfree_agent.agent._async_main', MagicMock(return_value=mock_coro)):
            main()
        fake_loop.run_until_complete.assert_called_once_with(mock_coro)

    @mark_asyncio
    async def test_execute_filters_loader_env_and_windows_shlex(self, agent):
        agent.websocket = AsyncMock()
        mock_process = AsyncMock()
        mock_process.returncode = None
        mock_process.stdout.read.side_effect = [b'']
        mock_process.stderr.read.side_effect = [b'']
        mock_process.wait.return_value = 0

        with patch.dict(
            os.environ,
            {'LD_PRELOAD': '/tmp/evil.so', 'PYTHONPATH': '/tmp/evil', 'SAFE_VAR': 'ok'},
            clear=False,
        ), patch('migasfree_agent.executor.sys.platform', 'win32'), patch(
            'migasfree_agent.agent.get_migasfree_executable', return_value=r'C:\Program Files\migasfree.exe'
        ), patch('asyncio.create_subprocess_exec', return_value=mock_process) as mock_exec:
            await agent._handle_execute_command(
                {
                    'type': 'execute_command',
                    'command': r'migasfree --opt="val with spaces" --dir "C:\Temp\dir"',
                    'exec_id': 'win-1',
                }
            )

        args = mock_exec.call_args[0]
        assert args == (r'C:\Program Files\migasfree.exe', '--opt=val with spaces', '--dir', r'C:\Temp\dir')
        env = mock_exec.call_args[1]['env']
        assert 'LD_PRELOAD' not in env
        assert 'PYTHONPATH' not in env
        assert env['SAFE_VAR'] == 'ok'

    @mark_asyncio
    async def test_execute_drains_pipes_when_ws_send_returns_false(self, agent):
        agent.websocket = AsyncMock()
        agent.websocket.send.side_effect = websockets.ConnectionClosed(None, None)
        mock_process = AsyncMock()
        mock_process.returncode = None
        mock_process.stdout.read.side_effect = [b'chunk1', b'chunk2', b'']
        mock_process.stderr.read.side_effect = [b'']
        mock_process.wait.return_value = 0

        with patch('migasfree_agent.agent.get_migasfree_executable', return_value='migasfree'), patch(
            'asyncio.create_subprocess_exec', return_value=mock_process
        ):
            await agent._handle_execute_command(
                {'type': 'execute_command', 'command': 'migasfree sync', 'exec_id': 'e-drain'}
            )
        assert mock_process.stdout.read.call_count == 3
        mock_process.wait.assert_awaited_once()

    @mark_asyncio
    async def test_write_tcp_tunnel_byte_limit_closes_slow_tunnel(self, agent):
        from migasfree_agent.tunnels import TUNNEL_WRITE_QUEUE_MAX_BYTES

        agent.websocket = AsyncMock()
        q: asyncio.Queue = asyncio.Queue(maxsize=256)
        mock_writer = MagicMock()
        mock_writer.wait_closed = AsyncMock()
        agent.tcp_tunnels['big'] = TunnelInfo(
            reader=MagicMock(),
            writer=mock_writer,
            service='ssh',
            port=22,
            start_time=0.0,
            write_queue=q,
            queued_bytes=TUNNEL_WRITE_QUEUE_MAX_BYTES - 1,
        )
        await agent._write_tcp_tunnel('big', b'hello'.hex())
        assert 'big' not in agent.tcp_tunnels

    @mark_asyncio
    async def test_execute_command_subprocess_oserror_sends_exec_error_and_releases_slot(self, agent):
        agent.websocket = AsyncMock()
        with patch('migasfree_agent.agent.get_migasfree_executable', return_value='/no/such/migasfree'), patch(
            'asyncio.create_subprocess_exec', side_effect=FileNotFoundError('no such file')
        ):
            await agent._handle_execute_command(
                {'type': 'execute_command', 'command': 'migasfree sync', 'exec_id': 'e-oserr'}
            )
        assert agent._active_commands == 0
        payload = json.loads(agent.websocket.send.call_args[0][0])
        assert payload['type'] == 'exec_error'
        assert payload['exec_id'] == 'e-oserr'

    @mark_asyncio
    async def test_prestart_cancellation_releases_command_slot(self, agent):
        class SingleMsgWS:
            def __aiter__(self):
                return self._gen()

            async def _gen(self):
                yield json.dumps({'type': 'execute_command', 'command': 'migasfree sync', 'exec_id': 'e-pre'})

            send = AsyncMock()

        started = False

        async def never_runs(*_args, **_kwargs):
            nonlocal started
            started = True

        agent.websocket = SingleMsgWS()
        with patch.object(agent._executor, 'execute', side_effect=never_runs):
            await agent._handle_messages()
            assert agent._active_commands == 1
            await agent._cleanup_session_resources()

        assert started is False
        assert agent._active_commands == 0

    @mark_asyncio
    async def test_execute_command_preserves_split_multibyte_utf8(self, agent):
        agent.websocket = AsyncMock()
        mock_process = AsyncMock()
        mock_process.returncode = None
        # 'ñ' in UTF-8 is b'\xc3\xb1', split across two consecutive read() chunks
        mock_process.stdout.read.side_effect = [b'Espa\xc3', b'\xb1a\n', b'']
        mock_process.stderr.read.side_effect = [b'']
        mock_process.wait.return_value = 0

        with patch('migasfree_agent.agent.get_migasfree_executable', return_value='migasfree'), patch(
            'asyncio.create_subprocess_exec', return_value=mock_process
        ):
            await agent._handle_execute_command(
                {'type': 'execute_command', 'command': 'migasfree sync', 'exec_id': 'e-utf8'}
            )

        outputs = [
            json.loads(c[0][0])['data']
            for c in agent.websocket.send.call_args_list
            if json.loads(c[0][0]).get('type') == 'exec_output'
        ]
        assert ''.join(outputs) == 'España\n'
        assert '\ufffd' not in ''.join(outputs)

    @mark_asyncio
    async def test_tunnels_close_writer_propagates_cancelled_error_python37(self):
        from migasfree_agent.tunnels import _close_stream_writer

        mock_writer = MagicMock()
        mock_writer.wait_closed = AsyncMock(side_effect=asyncio.CancelledError)
        with pytest.raises(asyncio.CancelledError):
            await _close_stream_writer(mock_writer, timeout=0.1)

    @mark_asyncio
    async def test_fetch_relay_refuses_redirect_and_uppercase_wss_attaches_ssl(self, agent):
        redirect_resp = MagicMock(status_code=307)
        agent.session.post = MagicMock(return_value=redirect_resp)
        assert await agent._fetch_relay_assignment() is None
        assert agent.session.post.call_args[1]['allow_redirects'] is False

        agent.server_url = 'WSS://relay.example/ws'
        assert agent._build_connect_kwargs()['ssl'] is agent.ssl_config.context

    @mark_asyncio
    async def test_get_active_services_async_and_connect_backoff_doubling(self, agent):
        with patch(
            'migasfree_agent.tunnels.is_port_open_async',
            AsyncMock(side_effect=lambda p: p == 22),
        ):
            active = await agent._tunnel_manager.get_active_services_async()
        assert active == ['ssh']

        sleep_delays = []

        async def track_sleep(d):
            sleep_delays.append(d)
            if len(sleep_delays) >= 2:
                raise asyncio.CancelledError()

        agent._fetch_relay_assignment = AsyncMock(return_value=None)
        with patch('asyncio.sleep', side_effect=track_sleep), pytest.raises(asyncio.CancelledError):
            await agent.connect()
        assert len(sleep_delays) == 2
        assert 5.0 <= sleep_delays[0] <= 6.0
        assert 10.0 <= sleep_delays[1] <= 11.0
