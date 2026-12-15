#!/usr/bin/python3
"""
migasfree-agent - Multi-protocol TCP Tunnel Agent (SSH, VNC, RDP, etc.)

This agent establishes secure WebSocket connections to relay servers,
enabling remote access to local services through mTLS authentication.
"""

import asyncio
import inspect
import json
import logging
import os
import random
import socket
import sys
import uuid
from contextlib import suppress
from typing import Any, Dict, Optional, Set, Union
from urllib.parse import urlparse

import requests
import websockets

if __package__ in (None, ''):
    _pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if _pkg_parent not in sys.path:
        sys.path.insert(0, _pkg_parent)

from migasfree_agent.compat import get_running_loop, to_bool
from migasfree_agent.config import (
    SUBPROCESS_TIMEOUT,
    get_migasfree_executable,
    load_migasfree_cid,
    load_migasfree_config,
)
from migasfree_agent.executor import (
    ALLOWED_COMMANDS,
    COMMAND_EXEC_TIMEOUT,
    MAX_CONCURRENT_COMMANDS,
    CommandExecutor,
)
from migasfree_agent.ssl_config import SSLConfig, StrictSSLCompatAdapter
from migasfree_agent.tunnels import (
    BUFFER_SIZE,
    DEFAULT_SERVICES,
    MAX_CONCURRENT_TUNNELS,
    PORT_CHECK_TIMEOUT,
    TUNNEL_CONNECT_TIMEOUT,
    TUNNEL_WRITE_QUEUE_SIZE,
    TunnelInfo,
    TunnelManager,
    format_duration,
    is_port_open,
)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
)
logger = logging.getLogger(__name__)

# Constants
RECONNECT_DELAY = 5
MAX_RECONNECT_DELAY = 60
WEBSOCKET_CONFIG = {
    'ping_interval': 20,
    'ping_timeout': 60,
    'close_timeout': 10,
    'max_size': 10**7,
}

__all__ = [
    'ALLOWED_COMMANDS',
    'BUFFER_SIZE',
    'COMMAND_EXEC_TIMEOUT',
    'DEFAULT_SERVICES',
    'MAX_CONCURRENT_COMMANDS',
    'MAX_CONCURRENT_TUNNELS',
    'MAX_RECONNECT_DELAY',
    'PORT_CHECK_TIMEOUT',
    'RECONNECT_DELAY',
    'SUBPROCESS_TIMEOUT',
    'TUNNEL_CONNECT_TIMEOUT',
    'TUNNEL_WRITE_QUEUE_SIZE',
    'WEBSOCKET_CONFIG',
    'MultiProtocolAgent',
    'SSLConfig',
    'StrictSSLCompatAdapter',
    'TunnelInfo',
    '_to_bool',
    'get_migasfree_executable',
    'load_migasfree_cid',
    'load_migasfree_config',
    'main',
]

# Backward-compatible alias for internal callers/tests
_to_bool = to_bool


class MultiProtocolAgent:
    """
    Agent that creates TCP tunnels through WebSocket connections.

    Supports multiple protocols (SSH, VNC, RDP, etc.) by forwarding
    local ports through a secure relay server.
    """

    def __init__(
        self,
        manager_url: str,
        ssl_config: SSLConfig,
        agent_id: Optional[Union[int, str]] = None,
        project: Optional[str] = None,
        services: Optional[Dict[str, int]] = None,
    ):
        self.manager_url = manager_url.rstrip('/')
        self.ssl_config = ssl_config
        self.server_url: Optional[str] = None
        self.agent_id: Union[int, str] = agent_id if agent_id is not None else str(uuid.uuid4())
        self.project = project or 'Unknown'
        self.hostname = socket.gethostname()
        self.services = services.copy() if services is not None else DEFAULT_SERVICES.copy()
        self.websocket: Optional[Any] = None  # websockets.WebSocketClientProtocol (no stubs)
        self.session = requests.Session()
        adapter = StrictSSLCompatAdapter(
            verify_hostname=self.ssl_config.verify_hostname,
            ca_file=self.ssl_config.ca_file if self.ssl_config.ca_enabled else None,
            cert_file=self.ssl_config.cert_file if self.ssl_config.client_cert_enabled else None,
            key_file=self.ssl_config.key_file if self.ssl_config.client_cert_enabled else None,
        )
        self.session.mount('https://', adapter)
        self.background_tasks: Set[asyncio.Task] = set()

        self._tunnel_manager = TunnelManager(
            services=self.services,
            send_ws_json=self._send_ws_json,
            track_task=self._track_task,
            is_ws_connected=lambda: self.websocket is not None,
        )
        self.tcp_tunnels: Dict[str, TunnelInfo] = self._tunnel_manager.tunnels
        self._executor = CommandExecutor(
            send_ws_json=self._send_ws_json,
            resolve_executable=lambda: get_migasfree_executable(),
        )

    @property
    def _active_commands(self) -> int:
        return self._executor.active_commands

    @_active_commands.setter
    def _active_commands(self, value: int) -> None:
        self._executor.active_commands = value

    def close(self) -> None:
        """Releases persistent HTTP session resources."""
        with suppress(Exception):
            self.session.close()

    def _track_task(self, coro: Any) -> asyncio.Task:
        """Schedules a background task in a Python 3.6+ compatible way."""
        task: asyncio.Task = asyncio.ensure_future(coro)
        self.background_tasks.add(task)
        task.add_done_callback(self.background_tasks.discard)
        return task

    def _is_port_open(self, port: int) -> bool:
        """Checks if a port is open on localhost."""
        return is_port_open(port)

    def _get_system_info(self) -> dict:
        """Gets system information and active services."""
        return {'services': self._tunnel_manager.get_active_services()}

    def _format_duration(self, seconds: float) -> str:
        """Formats duration in HH:MM:SS format."""
        return format_duration(seconds)

    async def _send_ws_json(self, payload: dict) -> bool:
        """Sends a JSON payload over the active WebSocket if connected."""
        ws = self.websocket
        if ws is None:
            return False
        try:
            await ws.send(json.dumps(payload))
            return True
        except websockets.ConnectionClosed:
            logger.debug('WebSocket closed while sending message')
            return False

    async def _register(self) -> None:
        """Registers the agent with the server via WebSocket."""
        active_services = await self._tunnel_manager.get_active_services_async()
        message = {
            'type': 'register_agent',
            'id': self.agent_id,
            'name': f'{self.hostname} [CID-{self.agent_id}]',
            'services': active_services,
            'mode': 'tcp_tunnel',
        }
        if await self._send_ws_json(message):
            logger.info(f'Agent registered: {self.agent_id}')

    def _ws_is_open(self) -> bool:
        """Checks if the WebSocket connection is open (compatible with websockets v8.1-v14+)."""
        ws = self.websocket
        if ws is None:
            return False
        # websockets v10-v13: has a .closed boolean attribute
        if hasattr(ws, 'closed'):
            return not bool(ws.closed)
        # websockets v14+: uses .state (websockets.protocol.State enum)
        if hasattr(ws, 'state'):
            try:
                from websockets.protocol import State

                return bool(ws.state is State.OPEN)
            except ImportError:
                return False
        return False

    async def _heartbeat_loop(self) -> None:
        """Periodically registers the agent to keep status active in Redis."""
        try:
            while self._ws_is_open():
                await asyncio.sleep(60)
                if self._ws_is_open():
                    logger.debug('Sending periodic heartbeat registration')
                    await self._register()
        except asyncio.CancelledError:
            logger.debug('Heartbeat loop cancelled')
        except Exception as e:
            logger.error(f'Error in heartbeat loop: {e}')

    async def _handle_tcp_tunnel(
        self,
        tunnel_id: str,
        service: str = 'ssh',
        client_cn: Optional[str] = None,
    ) -> None:
        await self._tunnel_manager.open_tunnel(tunnel_id, service, client_cn)

    async def _forward_service_to_ws(
        self,
        tunnel_id: str,
        reader: asyncio.StreamReader,
        service: str,
    ) -> None:
        await self._tunnel_manager.forward_service_to_ws(tunnel_id, reader, service)

    async def _write_tcp_tunnel(self, tunnel_id: str, data_hex: str) -> None:
        await self._tunnel_manager.write_tunnel(tunnel_id, data_hex)

    async def _close_tcp_tunnel(self, tunnel_id: str) -> None:
        await self._tunnel_manager.close_tunnel(tunnel_id)

    async def _cleanup_session_resources(self) -> None:
        """Closes active tunnels and cancels background tasks on WebSocket disconnect."""
        self.websocket = None

        if self.tcp_tunnels:
            await asyncio.gather(
                *(self._close_tcp_tunnel(tid) for tid in list(self.tcp_tunnels.keys())),
                return_exceptions=True,
            )

        pending = [task for task in list(self.background_tasks) if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def _handle_messages(self) -> None:
        """Processes incoming WebSocket messages."""
        handlers = {
            'start_tcp_tunnel': self._handle_start_tunnel,
            'tunnel_data': self._handle_tunnel_data,
            'close_tcp_tunnel': self._handle_close_tunnel,
            'execute_command': self._handle_execute_command,
        }
        # Handlers that should run in background (non-blocking)
        background_handlers = {'execute_command'}

        try:
            ws = self.websocket
            if ws is None:
                return
            async for message_raw in ws:
                try:
                    message = json.loads(message_raw)
                except (json.JSONDecodeError, TypeError, ValueError) as e:
                    logger.warning(f'Ignoring malformed WebSocket message: {e}')
                    continue

                if not isinstance(message, dict):
                    logger.warning('Ignoring non-object WebSocket message')
                    continue

                msg_type = message.get('type')
                handler = handlers.get(msg_type) if isinstance(msg_type, str) else None
                if handler:
                    # Reserve command concurrency slot synchronously before scheduling background task
                    if msg_type in background_handlers:
                        if not self._executor.try_reserve_slot():
                            exec_id = message.get('exec_id')
                            logger.warning(f'Max concurrent commands ({MAX_CONCURRENT_COMMANDS}) reached')
                            if isinstance(exec_id, str) and exec_id:
                                await self._send_exec_error(exec_id, 'Too many concurrent commands running')
                            continue
                        task = self._track_task(self._executor.execute(message, slot_reserved=True))
                        task.add_done_callback(lambda _t: self._executor.release_slot())
                    else:
                        await handler(message)
        except asyncio.CancelledError:
            raise
        except websockets.ConnectionClosed:
            logger.warning('WebSocket connection closed')
        except Exception as e:
            logger.error(f'WebSocket error: {e}')

    async def _handle_start_tunnel(self, message: dict) -> None:
        """Handles start_tcp_tunnel message."""
        tunnel_id = message.get('tunnel_id')
        service = message.get('service', 'ssh')
        client_cn = message.get('client_cn')
        if not isinstance(tunnel_id, str) or not tunnel_id:
            logger.warning('Ignoring start_tcp_tunnel without valid tunnel_id')
            return
        if not isinstance(service, str):
            logger.warning('Ignoring start_tcp_tunnel without valid service')
            return
        await self._handle_tcp_tunnel(
            tunnel_id,
            service,
            client_cn if isinstance(client_cn, str) else None,
        )

    async def _handle_tunnel_data(self, message: dict) -> None:
        """Handles tunnel_data message."""
        tunnel_id = message.get('tunnel_id')
        data = message.get('data')
        if not isinstance(tunnel_id, str) or not isinstance(data, str):
            return
        await self._write_tcp_tunnel(tunnel_id, data)

    async def _handle_close_tunnel(self, message: dict) -> None:
        """Handles close_tcp_tunnel message."""
        tunnel_id = message.get('tunnel_id')
        if not isinstance(tunnel_id, str) or not tunnel_id:
            return
        await self._close_tcp_tunnel(tunnel_id)

    async def _handle_execute_command(self, message: dict) -> None:
        """Handles remote command execution."""
        await self._executor.execute(message)

    async def _send_exec_error(self, exec_id: str, error_msg: str) -> None:
        """Sends an execution error message."""
        await self._executor.send_exec_error(exec_id, error_msg)

    async def _fetch_relay_assignment(self) -> Optional[str]:
        """Fetches relay server assignment from manager."""
        logger.info(f'Contacting Manager at {self.manager_url}')

        def do_request() -> requests.Response:
            kwargs: Dict[str, Any] = {
                'json': {
                    'id': self.agent_id,
                    'name': self.hostname,
                    'services': self._get_system_info()['services'],
                },
                'timeout': 5,
            }
            if self.ssl_config.client_cert_enabled:
                kwargs['cert'] = (self.ssl_config.cert_file, self.ssl_config.key_file)
            if self.ssl_config.ca_enabled:
                kwargs['verify'] = self.ssl_config.ca_file
            else:
                kwargs['verify'] = True
            return self.session.post(f'{self.manager_url}/register', allow_redirects=False, **kwargs)

        try:
            loop = get_running_loop()
            resp = await loop.run_in_executor(None, do_request)
            if isinstance(resp.status_code, int) and 300 <= resp.status_code < 400:
                raise ValueError(f'Manager redirect refused ({resp.status_code})')
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict):
                raise ValueError('Manager response is not a JSON object')
            relay_url = payload.get('relay')
            if not isinstance(relay_url, str) or not relay_url:
                raise ValueError('Manager response missing valid relay URL')
            parsed_relay = urlparse(relay_url)
            if parsed_relay.scheme not in ('ws', 'wss') or not parsed_relay.netloc:
                raise ValueError(f'Invalid relay WebSocket URL: {relay_url}')
            if parsed_relay.scheme == 'ws':
                logger.warning('Relay URL uses unencrypted ws:// scheme; traffic is not TLS-protected.')
            return relay_url
        except asyncio.CancelledError:
            raise
        except (requests.RequestException, ValueError, KeyError, TypeError) as e:
            logger.error(f'Manager error: {e}')
            return None

    def _build_connect_kwargs(self) -> dict:
        """Builds WebSocket connection kwargs."""
        kwargs: Dict[str, Any] = dict(WEBSOCKET_CONFIG)

        if self.server_url and urlparse(self.server_url).scheme == 'wss':
            kwargs['ssl'] = self.ssl_config.context

        return kwargs

    def _connect_websocket(self, connect_kwargs: dict, headers: dict) -> Any:
        """Connects to WebSocket with version compatibility handling."""
        use_additional_headers = False
        try:
            sig = inspect.signature(websockets.connect)
            if 'additional_headers' in sig.parameters:
                use_additional_headers = True
        except Exception:
            # additional_headers was introduced in websockets 14.0 (v10-v13 use extra_headers)
            with suppress(Exception):
                if int(websockets.__version__.split('.')[0]) >= 14:
                    use_additional_headers = True

        server_url: str = self.server_url or ''
        if use_additional_headers:
            return websockets.connect(server_url, additional_headers=headers, **connect_kwargs)
        return websockets.connect(server_url, extra_headers=headers, **connect_kwargs)

    async def connect(self) -> None:
        """Main connection loop with exponential backoff and clean session teardown."""
        delay = RECONNECT_DELAY
        while True:
            connected = False
            try:
                if not self.server_url:
                    self.server_url = await self._fetch_relay_assignment()

                if self.server_url:
                    logger.info(f'Connecting to {self.server_url}')
                    headers = {'X-Agent-ID': str(self.agent_id)}
                    connect_kwargs = self._build_connect_kwargs()

                    async with self._connect_websocket(connect_kwargs, headers) as ws:
                        self.websocket = ws
                        logger.info('Connection established')
                        await self._register()
                        connected = True
                        delay = RECONNECT_DELAY

                        # Start periodic heartbeat task
                        heartbeat_task = asyncio.ensure_future(self._heartbeat_loop())
                        try:
                            await self._handle_messages()
                        finally:
                            heartbeat_task.cancel()
                            with suppress(asyncio.CancelledError):
                                await heartbeat_task
                            await self._cleanup_session_resources()

                    logger.warning('Disconnected from Relay')
                    self.server_url = None

            except asyncio.CancelledError:
                await self._cleanup_session_resources()
                raise
            except Exception as e:
                logger.error(f'Connection error: {e}')
                await self._cleanup_session_resources()
                self.server_url = None

            await asyncio.sleep(delay + random.uniform(0, 1))
            if not connected:
                delay = min(delay * 2, MAX_RECONNECT_DELAY)


async def _async_main() -> None:
    """Asynchronous entry point."""
    config = load_migasfree_config()

    api_protocol = config.get('api_protocol') or 'https'
    server = config.get('server') or 'localhost'
    if '://' not in server:
        server = f'{api_protocol}://{server}'

    parsed = urlparse(server)
    fqdn = parsed.hostname or 'localhost'
    port = parsed.port
    protocol = (parsed.scheme or api_protocol).lower()
    if protocol not in ('http', 'https'):
        raise ValueError(f'Unsupported Manager URL scheme: {protocol}')
    if protocol == 'http':
        logger.warning('Manager URL uses unencrypted http:// scheme.')

    host_part = f'[{fqdn}]' if ':' in fqdn else fqdn
    port_str = f':{port}' if port else ''
    manager_url = f'{protocol}://{host_part}{port_str}/manager/v1/private/tunnel'

    ca_file = config.get('ca_file') or ''
    cert_file = ''
    key_file = ''
    if ca_file:
        mtls_dir = os.path.dirname(ca_file)
        cert_file = os.path.join(mtls_dir, 'cert.pem')
        key_file = os.path.join(mtls_dir, 'key.pem')

    verify_hostname = to_bool(config.get('verify_hostname', True), default=True)
    ssl_config = SSLConfig(
        fqdn=fqdn,
        ca_file=ca_file,
        cert_file=cert_file,
        key_file=key_file,
        verify_hostname=verify_hostname,
    )
    if not ssl_config.client_cert_enabled:
        logger.warning('mTLS client certificates not found; running without client certificate authentication.')
    elif not ssl_config.ca_enabled:
        logger.warning('Custom CA certificate not found; using OS trust store alongside client certificate.')

    agent_id = load_migasfree_cid()
    project = config.get('project') or 'migasfree'

    agent = MultiProtocolAgent(
        manager_url=manager_url,
        ssl_config=ssl_config,
        services=DEFAULT_SERVICES,
        agent_id=agent_id,
        project=project,
    )
    try:
        await agent.connect()
    finally:
        agent.close()


def main() -> None:
    """Synchronous CLI entry point."""
    try:
        if sys.platform == 'win32' and sys.version_info < (3, 8) and hasattr(asyncio, 'ProactorEventLoop'):
            loop = asyncio.ProactorEventLoop()  # type: ignore[attr-defined]
            asyncio.set_event_loop(loop)
            loop.run_until_complete(_async_main())
        elif sys.version_info >= (3, 7):  # noqa: UP036
            asyncio.run(_async_main())
        else:
            loop = asyncio.get_event_loop()
            loop.run_until_complete(_async_main())
    except KeyboardInterrupt:
        logger.info('Agent stopped')


if __name__ == '__main__':
    main()
