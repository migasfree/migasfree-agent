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
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass, field  # stdlib 3.7+; backport: pip install dataclasses
from typing import Any, Dict, Optional, Set, Union
from urllib.parse import urlparse

import requests
import requests.adapters
import websockets

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
)
logger = logging.getLogger(__name__)

# Constants
DEFAULT_SERVICES = {
    'ssh': 22,
    'vnc': 5900,
    'rdp': 3389,
}
RECONNECT_DELAY = 5
MAX_RECONNECT_DELAY = 60
# Allowed commands for execution (whitelist for security)
ALLOWED_COMMANDS = ['migasfree']
PORT_CHECK_TIMEOUT = 0.5
TUNNEL_CONNECT_TIMEOUT = 5.0
SUBPROCESS_TIMEOUT = 15
COMMAND_EXEC_TIMEOUT = 1800
MAX_CONCURRENT_TUNNELS = 50
MAX_CONCURRENT_COMMANDS = 10
TUNNEL_WRITE_QUEUE_SIZE = 256
BUFFER_SIZE = 8192
WEBSOCKET_CONFIG = {
    'ping_interval': 20,
    'ping_timeout': 60,
    'close_timeout': 10,
    'max_size': 10**7,
}


def _to_bool(value: Any, default: bool = True) -> bool:
    """Safely converts configuration values (bool, int, str) to bool."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ('1', 'true', 'yes', 'on'):
            return True
        if normalized in ('0', 'false', 'no', 'off'):
            return False
    return default


def _disable_strict_x509_flags(context: ssl.SSLContext) -> None:
    """Relaxes RFC 5280 strict verification flags for legacy/internal CAs (Python 3.13+)."""
    if hasattr(ssl, 'VERIFY_X509_STRICT'):
        context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    if hasattr(ssl, 'VERIFY_X509_PARTIAL_CHAIN'):
        context.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN


def _get_running_loop() -> asyncio.AbstractEventLoop:
    """Returns the current running event loop (Python 3.6+ compatible)."""
    if hasattr(asyncio, 'get_running_loop'):
        return asyncio.get_running_loop()
    return asyncio.get_event_loop()


def _current_task() -> Optional[asyncio.Task]:
    """Returns the currently running asyncio Task (Python 3.6+ compatible)."""
    if hasattr(asyncio, 'current_task'):
        return asyncio.current_task()
    task: Optional[asyncio.Task] = asyncio.Task.current_task()  # type: ignore[attr-defined]
    return task


class StrictSSLCompatAdapter(requests.adapters.HTTPAdapter):
    """Custom HTTPAdapter that relaxes strict X.509 flags in modern Python (3.13+)."""

    def __init__(self, *args: Any, verify_hostname: bool = True, **kwargs: Any) -> None:
        self.verify_hostname = verify_hostname
        super().__init__(*args, **kwargs)

    def _build_ssl_context(self) -> ssl.SSLContext:
        context = ssl.create_default_context()
        _disable_strict_x509_flags(context)
        if not self.verify_hostname:
            context.check_hostname = False
        return context

    def init_poolmanager(self, connections: int, maxsize: int, block: bool = False, **kwargs: Any) -> Any:
        kwargs['ssl_context'] = self._build_ssl_context()
        return super().init_poolmanager(connections, maxsize, block=block, **kwargs)

    def proxy_manager_for(self, proxy: str, **kwargs: Any) -> Any:
        kwargs['ssl_context'] = self._build_ssl_context()
        return super().proxy_manager_for(proxy, **kwargs)


@dataclass
class TunnelInfo:
    """Stores information about an active tunnel."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    service: str
    port: int
    start_time: float
    client_cn: Optional[str] = None
    write_queue: Optional[asyncio.Queue] = None
    writer_task: Optional[asyncio.Task] = None


@dataclass
class SSLConfig:
    """SSL/mTLS configuration with configurable hostname verification and CA/cert decoupling."""

    fqdn: str
    key_file: str
    cert_file: str
    ca_file: str
    verify_hostname: bool = True
    ca_enabled: bool = field(init=False)
    client_cert_enabled: bool = field(init=False)
    mtls_enabled: bool = field(init=False)
    context: ssl.SSLContext = field(init=False)

    def __post_init__(self) -> None:
        self.ca_enabled = bool(self.ca_file and os.path.isfile(self.ca_file))
        self.client_cert_enabled = bool(
            self.cert_file and os.path.isfile(self.cert_file) and self.key_file and os.path.isfile(self.key_file)
        )
        # mTLS requires both server CA and client cert/key files on disk
        self.mtls_enabled = self.ca_enabled and self.client_cert_enabled
        self.context = self._create_context()

    def _create_context(self) -> ssl.SSLContext:
        """Creates SSL context with safe defaults and explicit Verify_Hostname support."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        if hasattr(ssl, 'TLSVersion'):
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        else:
            # Fallback for Python 3.6 which lacks TLSVersion attribute
            ctx.options |= ssl.OP_NO_SSLv2 | ssl.OP_NO_SSLv3 | ssl.OP_NO_TLSv1 | ssl.OP_NO_TLSv1_1

        _disable_strict_x509_flags(ctx)
        ctx.check_hostname = self.verify_hostname

        if not self.verify_hostname:
            logger.warning(
                'TLS hostname verification is disabled (Verify_Hostname=False). '
                'Connection is vulnerable to MITM attacks unless restricted to a trusted private CA.'
            )

        if self.verify_hostname:
            ctx.verify_mode = ssl.CERT_REQUIRED
            try:
                ctx.load_default_certs(ssl.Purpose.SERVER_AUTH)
            except Exception as e:
                logger.warning(f'Failed to load system default CA certificates: {e}')
            if self.ca_enabled:
                ctx.load_verify_locations(cafile=self.ca_file)
        elif self.ca_enabled:
            # Do NOT load OS public CAs when check_hostname=False; pin strictly to the Migasfree CA
            ctx.verify_mode = ssl.CERT_REQUIRED
            ctx.load_verify_locations(cafile=self.ca_file)
        else:
            ctx.verify_mode = ssl.CERT_NONE
            logger.warning('No CA certificate found and Verify_Hostname=False; TLS server verification is disabled.')

        if self.client_cert_enabled:
            ctx.load_cert_chain(certfile=self.cert_file, keyfile=self.key_file)
            logger.info('SSL mode: mTLS (client certificate loaded)')
        else:
            logger.info('SSL mode: standard TLS (no client certificate)')

        return ctx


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
        self.tcp_tunnels: Dict[str, TunnelInfo] = {}
        self.websocket: Optional[Any] = None  # websockets.WebSocketClientProtocol (no stubs)
        self.session = requests.Session()
        adapter = StrictSSLCompatAdapter(verify_hostname=self.ssl_config.verify_hostname)
        self.session.mount('https://', adapter)
        self.background_tasks: Set[asyncio.Task] = set()
        self._active_commands = 0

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
        if port <= 0:
            return False
        with suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(PORT_CHECK_TIMEOUT)
            return sock.connect_ex(('127.0.0.1', port)) == 0
        return False

    def _get_system_info(self) -> dict:
        """Gets system information and active services."""
        active_services = []

        for name, port in self.services.items():
            if self._is_port_open(port):
                active_services.append(name)

        return {
            'services': active_services,
        }

    def _format_duration(self, seconds: float) -> str:
        """Formats duration in HH:MM:SS format."""
        hours, remainder = divmod(seconds, 3600)
        minutes, secs = divmod(remainder, 60)
        return f'{int(hours):02}:{int(minutes):02}:{int(secs):02}'

    async def _send_ws_json(self, payload: dict) -> bool:
        """Sends a JSON payload over the active WebSocket if connected."""
        ws = self.websocket
        if ws is None:
            return False
        await ws.send(json.dumps(payload))
        return True

    async def _register(self) -> None:
        """Registers the agent with the server via WebSocket."""
        message = {
            'type': 'register_agent',
            'id': self.agent_id,
            'name': f'{self.hostname} [CID-{self.agent_id}]',
            'services': self._get_system_info()['services'],
            'mode': 'tcp_tunnel',
        }
        if await self._send_ws_json(message):
            logger.info(f'Agent registered: {self.agent_id}')

    def _ws_is_open(self) -> bool:
        """Checks if the WebSocket connection is open (compatible with websockets v10-v14+)."""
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

    async def _notify_tunnel_closed(self, tunnel_id: str) -> None:
        """Best-effort notification to the Relay that a tunnel is closed."""
        if self.websocket is not None:
            with suppress(Exception):
                await self._send_ws_json({'type': 'tunnel_closed', 'tunnel_id': tunnel_id})

    async def _handle_tcp_tunnel(
        self,
        tunnel_id: str,
        service: str = 'ssh',
        client_cn: Optional[str] = None,
    ) -> None:
        """Handles a TCP tunnel to any local service."""
        if not tunnel_id:
            logger.error('Ignoring start_tcp_tunnel with empty tunnel_id')
            return

        if tunnel_id in self.tcp_tunnels:
            logger.warning(f"Tunnel '{tunnel_id}' already exists; ignoring duplicate start request.")
            return

        if service not in self.services or self.services[service] <= 0:
            logger.error(f"Service '{service}' not available.")
            await self._notify_tunnel_closed(tunnel_id)
            return

        if len(self.tcp_tunnels) >= MAX_CONCURRENT_TUNNELS:
            logger.error(f'Max concurrent tunnels ({MAX_CONCURRENT_TUNNELS}) reached; rejecting {tunnel_id}.')
            await self._notify_tunnel_closed(tunnel_id)
            return

        port = self.services[service]
        logger.info(f'Starting tunnel {service.upper()}: {tunnel_id} -> port {port} (Client: {client_cn})')

        opened_writer: Optional[asyncio.StreamWriter] = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection('127.0.0.1', port),
                timeout=TUNNEL_CONNECT_TIMEOUT,
            )
            opened_writer = writer
            write_queue: asyncio.Queue = asyncio.Queue(maxsize=TUNNEL_WRITE_QUEUE_SIZE)
            tunnel_info = TunnelInfo(
                reader=reader,
                writer=writer,
                service=service,
                port=port,
                start_time=time.time(),
                client_cn=client_cn,
                write_queue=write_queue,
            )
            self.tcp_tunnels[tunnel_id] = tunnel_info
            tunnel_info.writer_task = self._track_task(
                self._forward_ws_to_service(tunnel_id, writer, write_queue, service)
            )
            self._track_task(self._forward_service_to_ws(tunnel_id, reader, service))
        except Exception as e:
            logger.error(f'Error connecting to local service {service}: {e}')
            if tunnel_id in self.tcp_tunnels:
                await self._close_tcp_tunnel(tunnel_id)
            else:
                if opened_writer is not None:
                    with suppress(Exception):
                        opened_writer.close()
                        if hasattr(opened_writer, 'wait_closed'):
                            await opened_writer.wait_closed()
                await self._notify_tunnel_closed(tunnel_id)

    async def _forward_ws_to_service(
        self,
        tunnel_id: str,
        writer: asyncio.StreamWriter,
        write_queue: asyncio.Queue,
        service: str,
    ) -> None:
        """Writes queued WebSocket data to a local TCP service without blocking the WS loop."""
        try:
            while tunnel_id in self.tcp_tunnels:
                data = await write_queue.get()
                if data is None:
                    break
                writer.write(data)
                await writer.drain()
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f'Error writing to local service {service}: {e}')
        finally:
            await self._close_tcp_tunnel(tunnel_id)

    async def _forward_service_to_ws(
        self,
        tunnel_id: str,
        reader: asyncio.StreamReader,
        service: str,
    ) -> None:
        """Forwards data from local service to WebSocket."""
        try:
            while tunnel_id in self.tcp_tunnels:
                data = await reader.read(BUFFER_SIZE)
                if not data:
                    break
                message = {
                    'type': 'tunnel_data',
                    'tunnel_id': tunnel_id,
                    'origin': 'agent',
                    'data': data.hex(),
                }
                if not await self._send_ws_json(message):
                    break
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f'Error reading service {service}: {e}')
        finally:
            await self._close_tcp_tunnel(tunnel_id)

    async def _write_tcp_tunnel(self, tunnel_id: str, data_hex: str) -> None:
        """Enqueues data to an existing tunnel (with direct fallback if no queue is configured)."""
        tunnel = self.tcp_tunnels.get(tunnel_id)
        if tunnel is None:
            return

        try:
            data = bytes.fromhex(data_hex)
            if tunnel.write_queue is not None:
                tunnel.write_queue.put_nowait(data)
            else:
                tunnel.writer.write(data)
                await tunnel.writer.drain()
        except asyncio.QueueFull:
            logger.error(f'Write queue full for tunnel {tunnel_id}; closing slow tunnel.')
            await self._close_tcp_tunnel(tunnel_id)
        except Exception as e:
            logger.error(f'Error writing to tunnel: {e}')
            await self._close_tcp_tunnel(tunnel_id)

    async def _close_tcp_tunnel(self, tunnel_id: str) -> None:
        """Closes a tunnel and cleans up resources."""
        if tunnel_id not in self.tcp_tunnels:
            return

        tunnel = self.tcp_tunnels.pop(tunnel_id)

        if tunnel.writer_task is not None and tunnel.writer_task is not _current_task():
            if tunnel.write_queue is not None:
                with suppress(asyncio.QueueFull):
                    tunnel.write_queue.put_nowait(None)
            tunnel.writer_task.cancel()

        with suppress(Exception):
            tunnel.writer.close()
            # wait_closed() is only supported in Python 3.7+
            if hasattr(tunnel.writer, 'wait_closed'):
                await tunnel.writer.wait_closed()

        duration_str = self._format_duration(time.time() - tunnel.start_time)
        client_str = f' (Client: {tunnel.client_cn})' if tunnel.client_cn else ''
        logger.info(f'Tunnel closed {tunnel.service.upper()}: {tunnel_id} (Duration: {duration_str}){client_str}')

        await self._notify_tunnel_closed(tunnel_id)

    async def _cleanup_session_resources(self) -> None:
        """Closes active tunnels and cancels background tasks on WebSocket disconnect."""
        self.websocket = None

        for tunnel_id in list(self.tcp_tunnels.keys()):
            await self._close_tcp_tunnel(tunnel_id)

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
                    # Execute long-running commands in background to not block other messages
                    if msg_type in background_handlers:
                        if self._active_commands >= MAX_CONCURRENT_COMMANDS:
                            exec_id = message.get('exec_id')
                            logger.warning(f'Max concurrent commands ({MAX_CONCURRENT_COMMANDS}) reached')
                            if isinstance(exec_id, str) and exec_id:
                                await self._send_exec_error(exec_id, 'Too many concurrent commands running')
                            continue
                        self._track_task(handler(message))
                    else:
                        await handler(message)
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
        command = message.get('command', '')
        exec_id = message.get('exec_id')
        client_cn = message.get('client_cn', 'unknown')

        if not isinstance(command, str) or not command or not isinstance(exec_id, str) or not exec_id:
            logger.error('Invalid execute_command message: missing command or exec_id')
            return

        # Validate command is in whitelist
        try:
            command_parts = shlex.split(command)
        except ValueError as e:
            await self._send_exec_error(exec_id, f'Invalid command syntax: {e}')
            return

        if not command_parts:
            await self._send_exec_error(exec_id, 'Empty command')
            return

        base_command = command_parts[0]
        if base_command not in ALLOWED_COMMANDS:
            error_msg = f'Command "{base_command}" not allowed. Allowed: {", ".join(ALLOWED_COMMANDS)}'
            logger.warning(f'Rejected command from {client_cn}: {command}')
            await self._send_exec_error(exec_id, error_msg)
            return

        # Dynamically resolve 'migasfree' to direct binary (never a .cmd/.bat shim)
        if base_command == 'migasfree':
            resolved_exec = get_migasfree_executable()
            if resolved_exec.lower().endswith(('.cmd', '.bat')):
                error_msg = f'Refusing to execute batch wrapper "{resolved_exec}"; migasfree.exe is required.'
                logger.error(error_msg)
                await self._send_exec_error(exec_id, error_msg)
                return
            command_parts[0] = resolved_exec

        logger.info(f'Executing command from {client_cn}: {" ".join(command_parts)}')

        process: Optional[asyncio.subprocess.Process] = None
        self._active_commands += 1
        try:
            # Inherit current environment, then apply forced terminal/color/buffering defaults
            env = {
                **{k: v for k, v in os.environ.items() if isinstance(v, str)},
                'TERM': 'xterm-256color',
                'FORCE_COLOR': '1',
                'CLICOLOR_FORCE': '1',
                'PYTHONUNBUFFERED': '1',
            }

            # Execute command with streaming output (non-interactive)
            # Use create_subprocess_exec to prevent shell injection
            process = await asyncio.create_subprocess_exec(
                *command_parts,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )

            # Stream stdout and stderr concurrently
            async def stream_output(stream: asyncio.StreamReader, stream_type: str) -> None:
                try:
                    while True:
                        line = await stream.readline()
                        if not line:
                            break
                        sent = await self._send_ws_json(
                            {
                                'type': 'exec_output',
                                'exec_id': exec_id,
                                'stream': stream_type,
                                'data': line.decode('utf-8', errors='replace'),
                            }
                        )
                        if not sent:
                            break
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error(f'Error streaming {stream_type}: {e}')

            async def run_and_stream() -> int:
                assert process is not None
                stdout_stream = process.stdout
                stderr_stream = process.stderr
                tasks = []
                if stdout_stream is not None:
                    tasks.append(stream_output(stdout_stream, 'stdout'))
                if stderr_stream is not None:
                    tasks.append(stream_output(stderr_stream, 'stderr'))
                if tasks:
                    await asyncio.gather(*tasks)
                return int(await process.wait())

            exit_code = await asyncio.wait_for(run_and_stream(), timeout=COMMAND_EXEC_TIMEOUT)

            # Send completion message
            await self._send_ws_json(
                {
                    'type': 'exec_complete',
                    'exec_id': exec_id,
                    'exit_code': exit_code,
                }
            )

            logger.info(f'Command completed with exit code {exit_code}: {command}')

        except asyncio.TimeoutError:
            logger.error(f'Command timed out after {COMMAND_EXEC_TIMEOUT}s: {command}')
            await self._terminate_process(process)
            await self._send_exec_error(exec_id, f'Command timed out after {COMMAND_EXEC_TIMEOUT}s')
        except asyncio.CancelledError:
            await self._terminate_process(process)
            raise
        except Exception as e:
            logger.error(f'Error executing command: {e}')
            await self._terminate_process(process)
            await self._send_exec_error(exec_id, str(e))
        finally:
            self._active_commands = max(0, self._active_commands - 1)

    async def _terminate_process(self, process: Optional[asyncio.subprocess.Process]) -> None:
        """Terminates or kills a running subprocess cleanly."""
        if process is None or process.returncode is not None:
            return
        with suppress(ProcessLookupError):
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                with suppress(ProcessLookupError):
                    process.kill()
                    await process.wait()

    async def _send_exec_error(self, exec_id: str, error_msg: str) -> None:
        """Sends an execution error message."""
        try:
            await self._send_ws_json(
                {
                    'type': 'exec_error',
                    'exec_id': exec_id,
                    'error': error_msg,
                }
            )
        except Exception as e:
            logger.error(f'Failed to send exec error: {e}')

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
            elif self.ssl_config.verify_hostname:
                kwargs['verify'] = True
            else:
                kwargs['verify'] = False
            return self.session.post(f'{self.manager_url}/register', **kwargs)

        try:
            loop = _get_running_loop()
            resp = await loop.run_in_executor(None, do_request)
            resp.raise_for_status()
            return str(resp.json()['relay'])
        except requests.RequestException as e:
            logger.error(f'Manager error: {e}')
            return None

    def _build_connect_kwargs(self) -> dict:
        """Builds WebSocket connection kwargs."""
        kwargs: Dict[str, Any] = dict(WEBSOCKET_CONFIG)

        if self.server_url and self.server_url.startswith('wss://'):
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
                    if not self.server_url:
                        await asyncio.sleep(delay + random.uniform(0, 1))
                        delay = min(delay * 2, MAX_RECONNECT_DELAY)
                        continue

                logger.info(f'Connecting to {self.server_url}')
                headers = {'X-Agent-ID': str(self.agent_id)}
                connect_kwargs = self._build_connect_kwargs()

                async with self._connect_websocket(connect_kwargs, headers) as ws:
                    self.websocket = ws
                    connected = True
                    delay = RECONNECT_DELAY
                    logger.info('Connection established')
                    await self._register()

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

            except Exception as e:
                logger.error(f'Connection error: {e}')
                await self._cleanup_session_resources()
                self.server_url = None

            wait_time = delay + random.uniform(0, 1)
            await asyncio.sleep(wait_time)
            if not connected:
                delay = min(delay * 2, MAX_RECONNECT_DELAY)


def _find_windows_migasfree_exe() -> Optional[str]:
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

    exe_path = _find_windows_migasfree_exe()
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


async def _async_main() -> None:
    """Asynchronous entry point."""
    config = load_migasfree_config()

    server = config.get('server', 'localhost')
    if '://' not in server:
        server = f'{config.get("api_protocol", "https")}://{server}'

    parsed = urlparse(server)
    fqdn = parsed.hostname or 'localhost'
    port = parsed.port
    protocol = parsed.scheme or config.get('api_protocol', 'https')

    host_part = f'[{fqdn}]' if ':' in fqdn else fqdn
    port_str = f':{port}' if port else ''
    manager_url = f'{protocol}://{host_part}{port_str}/manager/v1/private/tunnel'

    ca_file = config.get('ca_file', '')
    cert_file = ''
    key_file = ''
    if ca_file:
        mtls_dir = os.path.dirname(ca_file)
        cert_file = os.path.join(mtls_dir, 'cert.pem')
        key_file = os.path.join(mtls_dir, 'key.pem')

    verify_hostname = _to_bool(config.get('verify_hostname', True), default=True)
    ssl_config = SSLConfig(
        fqdn=fqdn,
        ca_file=ca_file,
        cert_file=cert_file,
        key_file=key_file,
        verify_hostname=verify_hostname,
    )
    if not ssl_config.mtls_enabled:
        logger.warning('mTLS client certificates not found; running without client certificate authentication.')

    agent_id = load_migasfree_cid()
    project = config.get('project', 'migasfree')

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
        if sys.version_info >= (3, 7):  # noqa: UP036
            asyncio.run(_async_main())
        else:
            loop = asyncio.get_event_loop()
            loop.run_until_complete(_async_main())
    except KeyboardInterrupt:
        logger.info('Agent stopped')


if __name__ == '__main__':
    main()
