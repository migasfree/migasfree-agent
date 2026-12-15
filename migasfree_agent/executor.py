"""Whitelisted asynchronous remote command execution."""

import asyncio
import codecs
import logging
import os
import shlex
import signal
import sys
from contextlib import suppress
from typing import Any, Callable, Coroutine, Dict, List, Optional

from .config import get_migasfree_executable

logger = logging.getLogger(__name__)

# Allowed commands for execution (whitelist for security)
ALLOWED_COMMANDS = ['migasfree']
COMMAND_EXEC_TIMEOUT = 1800
MAX_CONCURRENT_COMMANDS = 10
STREAM_READ_SIZE = 8192
_LOADER_ENV_VARS = frozenset({'LD_PRELOAD', 'LD_LIBRARY_PATH', 'LD_AUDIT', 'PYTHONPATH', 'PYTHONHOME'})

SendJsonFn = Callable[[dict], Coroutine[Any, Any, bool]]


def _split_windows_command(command: str) -> List[str]:
    """Splits a Windows command string preserving backslashes and embedded quoted substrings."""
    parts: List[str] = []
    current: List[str] = []
    in_token = False
    quote_char: Optional[str] = None
    for ch in command:
        if quote_char is None:
            if ch.isspace():
                if in_token:
                    parts.append(''.join(current))
                    current = []
                    in_token = False
            elif ch in ('"', "'"):
                quote_char = ch
                in_token = True
            else:
                current.append(ch)
                in_token = True
        elif ch == quote_char:
            quote_char = None
        else:
            current.append(ch)
    if quote_char is not None:
        raise ValueError('No closing quotation')
    if in_token:
        parts.append(''.join(current))
    return parts


class CommandExecutor:
    """Executes whitelisted administrative commands with real-time streaming output."""

    def __init__(
        self,
        send_ws_json: SendJsonFn,
        resolve_executable: Callable[[], str] = get_migasfree_executable,
    ) -> None:
        self._send_ws_json = send_ws_json
        self._resolve_executable = resolve_executable
        self.active_commands = 0

    def try_reserve_slot(self) -> bool:
        """Synchronously reserves an execution slot before scheduling a background task."""
        if self.active_commands >= MAX_CONCURRENT_COMMANDS:
            return False
        self.active_commands += 1
        return True

    def release_slot(self) -> None:
        """Releases a previously reserved execution slot."""
        self.active_commands = max(0, self.active_commands - 1)

    async def send_exec_error(self, exec_id: str, error_msg: str) -> None:
        """Sends an execution error message."""
        try:
            await self._send_ws_json(
                {
                    'type': 'exec_error',
                    'exec_id': exec_id,
                    'error': error_msg,
                }
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f'Failed to send exec error: {e}')

    async def terminate_process(self, process: Optional[asyncio.subprocess.Process]) -> None:
        """Terminates or kills a running subprocess (and its POSIX process group) cleanly."""
        if process is None or process.returncode is not None:
            return
        pid = getattr(process, 'pid', None)
        pgid: Optional[int] = (
            pid if (sys.platform != 'win32' and isinstance(pid, int) and pid > 0 and hasattr(os, 'killpg')) else None
        )
        with suppress(ProcessLookupError, PermissionError):
            if pgid is not None:
                try:
                    os.killpg(pgid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError, OSError):
                    process.terminate()
            else:
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                with suppress(ProcessLookupError, PermissionError):
                    if pgid is not None:
                        try:
                            os.killpg(pgid, getattr(signal, 'SIGKILL', signal.SIGTERM))
                        except (ProcessLookupError, PermissionError, OSError):
                            process.kill()
                    else:
                        process.kill()
                    await process.wait()

    async def execute(self, message: dict, slot_reserved: bool = False) -> None:
        """Handles remote command execution."""
        if not slot_reserved and not self.try_reserve_slot():
            exec_id = message.get('exec_id')
            if isinstance(exec_id, str) and exec_id:
                await self.send_exec_error(exec_id, 'Too many concurrent commands running')
            return

        process: Optional[asyncio.subprocess.Process] = None
        try:
            command = message.get('command', '')
            exec_id = message.get('exec_id')
            client_cn = message.get('client_cn', 'unknown')

            if not isinstance(command, str) or not command or not isinstance(exec_id, str) or not exec_id:
                logger.error('Invalid execute_command message: missing command or exec_id')
                return

            try:
                if sys.platform != 'win32':
                    command_parts = shlex.split(command, posix=True)
                else:
                    command_parts = _split_windows_command(command)
            except ValueError as e:
                await self.send_exec_error(exec_id, f'Invalid command syntax: {e}')
                return

            if not command_parts:
                await self.send_exec_error(exec_id, 'Empty command')
                return

            base_command = command_parts[0]
            if base_command not in ALLOWED_COMMANDS:
                error_msg = f'Command "{base_command}" not allowed. Allowed: {", ".join(ALLOWED_COMMANDS)}'
                logger.warning(f'Rejected command from {client_cn}: {command}')
                await self.send_exec_error(exec_id, error_msg)
                return

            # Dynamically resolve 'migasfree' to direct binary (never a .cmd/.bat shim)
            try:
                if base_command == 'migasfree':
                    resolved_exec = self._resolve_executable()
                    if resolved_exec.lower().endswith(('.cmd', '.bat')):
                        error_msg = f'Refusing to execute batch wrapper "{resolved_exec}"; migasfree.exe is required.'
                        logger.error(error_msg)
                        await self.send_exec_error(exec_id, error_msg)
                        return
                    command_parts[0] = resolved_exec

                logger.info(f'Executing command from {client_cn}: {" ".join(command_parts)}')

                # Inherit current environment (minus loader/import injection vars), then force defaults
                env = {
                    **{k: v for k, v in os.environ.items() if isinstance(v, str) and k.upper() not in _LOADER_ENV_VARS},
                    'TERM': 'xterm-256color',
                    'FORCE_COLOR': '1',
                    'CLICOLOR_FORCE': '1',
                    'PYTHONUNBUFFERED': '1',
                }

                subproc_kwargs: Dict[str, Any] = {
                    'stdin': asyncio.subprocess.DEVNULL,
                    'stdout': asyncio.subprocess.PIPE,
                    'stderr': asyncio.subprocess.PIPE,
                    'env': env,
                }
                if sys.platform != 'win32':
                    subproc_kwargs['start_new_session'] = True

                process = await asyncio.create_subprocess_exec(*command_parts, **subproc_kwargs)

                async def stream_output(stream: asyncio.StreamReader, stream_type: str) -> None:
                    decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
                    send_open = True
                    try:
                        while True:
                            chunk = await stream.read(STREAM_READ_SIZE)
                            if not chunk:
                                tail = decoder.decode(b'', final=True)
                                if tail and send_open:
                                    await self._send_ws_json(
                                        {
                                            'type': 'exec_output',
                                            'exec_id': exec_id,
                                            'stream': stream_type,
                                            'data': tail,
                                        }
                                    )
                                break
                            if send_open:
                                text = decoder.decode(chunk, final=False)
                                if text:
                                    send_open = await self._send_ws_json(
                                        {
                                            'type': 'exec_output',
                                            'exec_id': exec_id,
                                            'stream': stream_type,
                                            'data': text,
                                        }
                                    )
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
                await self.terminate_process(process)
                await self.send_exec_error(exec_id, f'Command timed out after {COMMAND_EXEC_TIMEOUT}s')
            except asyncio.CancelledError:
                await self.terminate_process(process)
                raise
            except Exception as e:
                logger.error(f'Error executing command: {e}')
                await self.terminate_process(process)
                await self.send_exec_error(exec_id, str(e))
        finally:
            if not slot_reserved:
                self.release_slot()
