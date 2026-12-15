"""Reverse TCP tunnel management over WebSocket."""

import asyncio
import logging
import socket
import time
from contextlib import suppress
from typing import Any, Callable, Coroutine, Dict, List, Optional

from .compat import current_task

logger = logging.getLogger(__name__)

DEFAULT_SERVICES = {
    'ssh': 22,
    'vnc': 5900,
    'rdp': 3389,
}
PORT_CHECK_TIMEOUT = 0.5
TUNNEL_CONNECT_TIMEOUT = 5.0
TUNNEL_CLOSE_TIMEOUT = 2.0
MAX_CONCURRENT_TUNNELS = 50
TUNNEL_WRITE_QUEUE_SIZE = 256
TUNNEL_WRITE_QUEUE_MAX_BYTES = 4 * 1024 * 1024
BUFFER_SIZE = 8192

SendJsonFn = Callable[[dict], Coroutine[Any, Any, bool]]
TrackTaskFn = Callable[[Any], asyncio.Task]


class TunnelInfo:
    """Stores information about an active tunnel."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        service: str,
        port: int,
        start_time: float,
        client_cn: Optional[str] = None,
        write_queue: Optional[asyncio.Queue] = None,
        writer_task: Optional[asyncio.Task] = None,
        queued_bytes: int = 0,
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.service = service
        self.port = port
        self.start_time = start_time
        self.client_cn = client_cn
        self.write_queue = write_queue
        self.writer_task = writer_task
        self.queued_bytes = queued_bytes

    def __repr__(self) -> str:
        return (
            f'TunnelInfo(service={self.service!r}, port={self.port!r}, '
            f'client_cn={self.client_cn!r}, queued_bytes={self.queued_bytes!r})'
        )


async def _close_stream_writer(writer: asyncio.StreamWriter, timeout: float = TUNNEL_CLOSE_TIMEOUT) -> None:
    """Closes a StreamWriter safely without swallowing asyncio.CancelledError on Python 3.7."""
    try:
        writer.close()
        # wait_closed() is only supported in Python 3.7+
        if hasattr(writer, 'wait_closed'):
            await asyncio.wait_for(writer.wait_closed(), timeout=timeout)
    except asyncio.CancelledError:
        raise
    except Exception:
        pass


def is_port_open(port: int) -> bool:
    """Checks synchronously if a port is open on localhost."""
    if port <= 0:
        return False
    with suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(PORT_CHECK_TIMEOUT)
        return sock.connect_ex(('127.0.0.1', port)) == 0
    return False


async def is_port_open_async(port: int) -> bool:
    """Checks asynchronously if a port is open on localhost without blocking the event loop."""
    if port <= 0:
        return False
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection('127.0.0.1', port),
            timeout=PORT_CHECK_TIMEOUT,
        )
        await _close_stream_writer(writer, timeout=0.5)
        return True
    except asyncio.CancelledError:
        raise
    except Exception:
        return False


def format_duration(seconds: float) -> str:
    """Formats duration in HH:MM:SS format."""
    clamped = max(0.0, seconds)
    hours, remainder = divmod(clamped, 3600)
    minutes, secs = divmod(remainder, 60)
    return f'{int(hours):02}:{int(minutes):02}:{int(secs):02}'


class TunnelManager:
    """Manages active local TCP tunnels and non-blocking stream forwarding."""

    def __init__(
        self,
        services: Dict[str, int],
        send_ws_json: SendJsonFn,
        track_task: TrackTaskFn,
        is_ws_connected: Callable[[], bool],
    ) -> None:
        self.services = services
        self._send_ws_json = send_ws_json
        self._track_task = track_task
        self._is_ws_connected = is_ws_connected
        self.tunnels: Dict[str, TunnelInfo] = {}

    def get_active_services(self) -> List[str]:
        """Returns configured local TCP service names currently accepting connections."""
        return [name for name, port in self.services.items() if is_port_open(port)]

    async def get_active_services_async(self) -> List[str]:
        """Concurrently probes configured local TCP services without blocking the event loop."""
        items = list(self.services.items())
        if not items:
            return []
        results = await asyncio.gather(*(is_port_open_async(port) for _, port in items))
        return [name for (name, _), open_ok in zip(items, results) if open_ok]

    async def notify_closed(self, tunnel_id: str) -> None:
        """Best-effort notification to the Relay that a tunnel is closed."""
        if self._is_ws_connected():
            try:
                await self._send_ws_json({'type': 'tunnel_closed', 'tunnel_id': tunnel_id})
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f'Failed to send tunnel_closed for {tunnel_id}: {e}')

    async def open_tunnel(
        self,
        tunnel_id: str,
        service: str = 'ssh',
        client_cn: Optional[str] = None,
    ) -> None:
        """Opens a TCP tunnel to a local service and starts reader/writer tasks."""
        if not tunnel_id:
            logger.error('Ignoring start_tcp_tunnel with empty tunnel_id')
            return

        if tunnel_id in self.tunnels:
            logger.warning(f"Tunnel '{tunnel_id}' already exists; ignoring duplicate start request.")
            return

        if service not in self.services or self.services[service] <= 0:
            logger.error(f"Service '{service}' not available.")
            await self.notify_closed(tunnel_id)
            return

        if len(self.tunnels) >= MAX_CONCURRENT_TUNNELS:
            logger.error(f'Max concurrent tunnels ({MAX_CONCURRENT_TUNNELS}) reached; rejecting {tunnel_id}.')
            await self.notify_closed(tunnel_id)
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
                start_time=time.monotonic(),
                client_cn=client_cn,
                write_queue=write_queue,
            )
            self.tunnels[tunnel_id] = tunnel_info
            tunnel_info.writer_task = self._track_task(
                self.forward_ws_to_service(tunnel_id, writer, write_queue, service)
            )
            self._track_task(self.forward_service_to_ws(tunnel_id, reader, service))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f'Error connecting to local service {service}: {e}')
            if tunnel_id in self.tunnels:
                await self.close_tunnel(tunnel_id)
            else:
                if opened_writer is not None:
                    await _close_stream_writer(opened_writer)
                await self.notify_closed(tunnel_id)

    async def forward_ws_to_service(
        self,
        tunnel_id: str,
        writer: asyncio.StreamWriter,
        write_queue: asyncio.Queue,
        service: str,
    ) -> None:
        """Writes queued WebSocket data to a local TCP service without blocking the WS loop."""
        try:
            while tunnel_id in self.tunnels:
                data = await write_queue.get()
                if data is None:
                    break
                tunnel = self.tunnels.get(tunnel_id)
                if tunnel is not None:
                    tunnel.queued_bytes = max(0, tunnel.queued_bytes - len(data))
                writer.write(data)
                await writer.drain()
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f'Error writing to local service {service}: {e}')
        finally:
            await self.close_tunnel(tunnel_id)

    async def forward_service_to_ws(
        self,
        tunnel_id: str,
        reader: asyncio.StreamReader,
        service: str,
    ) -> None:
        """Forwards data from local service to WebSocket."""
        try:
            while tunnel_id in self.tunnels:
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
            await self.close_tunnel(tunnel_id)

    async def write_tunnel(self, tunnel_id: str, data_hex: str) -> None:
        """Enqueues data to an existing tunnel (with direct fallback if no queue is configured)."""
        tunnel = self.tunnels.get(tunnel_id)
        if tunnel is None:
            return

        try:
            data = bytes.fromhex(data_hex)
            if tunnel.write_queue is not None:
                if tunnel.queued_bytes + len(data) > TUNNEL_WRITE_QUEUE_MAX_BYTES:
                    logger.error(
                        f'Write queue byte limit ({TUNNEL_WRITE_QUEUE_MAX_BYTES}) exceeded '
                        f'for tunnel {tunnel_id}; closing slow tunnel.'
                    )
                    await self.close_tunnel(tunnel_id)
                    return
                tunnel.write_queue.put_nowait(data)
                tunnel.queued_bytes += len(data)
            else:
                tunnel.writer.write(data)
                await tunnel.writer.drain()
        except asyncio.CancelledError:
            raise
        except asyncio.QueueFull:
            logger.error(f'Write queue full for tunnel {tunnel_id}; closing slow tunnel.')
            await self.close_tunnel(tunnel_id)
        except ValueError as e:
            logger.warning(f'Invalid hex payload for tunnel {tunnel_id}: {e}')
            await self.close_tunnel(tunnel_id)
        except Exception as e:
            logger.error(f'Error writing to tunnel: {e}')
            await self.close_tunnel(tunnel_id)

    async def close_tunnel(self, tunnel_id: str) -> None:
        """Closes a tunnel and cleans up resources."""
        if tunnel_id not in self.tunnels:
            return

        tunnel = self.tunnels.pop(tunnel_id)

        if tunnel.writer_task is not None and tunnel.writer_task is not current_task():
            if tunnel.write_queue is not None:
                with suppress(asyncio.QueueFull):
                    tunnel.write_queue.put_nowait(None)
            tunnel.writer_task.cancel()

        await _close_stream_writer(tunnel.writer)

        duration_str = format_duration(time.monotonic() - tunnel.start_time)
        client_str = f' (Client: {tunnel.client_cn})' if tunnel.client_cn else ''
        logger.info(f'Tunnel closed {tunnel.service.upper()}: {tunnel_id} (Duration: {duration_str}){client_str}')

        await self.notify_closed(tunnel_id)
