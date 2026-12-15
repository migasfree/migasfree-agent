"""Whitelisted asynchronous remote command execution."""

import asyncio
import logging
import os
import shlex
from contextlib import suppress
from typing import Any, Callable, Coroutine, Optional

from .config import get_migasfree_executable

logger = logging.getLogger(__name__)

# Allowed commands for execution (whitelist for security)
ALLOWED_COMMANDS = ['migasfree']
COMMAND_EXEC_TIMEOUT = 1800
MAX_CONCURRENT_COMMANDS = 10

SendJsonFn = Callable[[dict], Coroutine[Any, Any, bool]]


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
        except Exception as e:
            logger.error(f'Failed to send exec error: {e}')

    async def terminate_process(self, process: Optional[asyncio.subprocess.Process]) -> None:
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

    async def execute(self, message: dict) -> None:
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
        if base_command == 'migasfree':
            resolved_exec = self._resolve_executable()
            if resolved_exec.lower().endswith(('.cmd', '.bat')):
                error_msg = f'Refusing to execute batch wrapper "{resolved_exec}"; migasfree.exe is required.'
                logger.error(error_msg)
                await self.send_exec_error(exec_id, error_msg)
                return
            command_parts[0] = resolved_exec

        logger.info(f'Executing command from {client_cn}: {" ".join(command_parts)}')

        process: Optional[asyncio.subprocess.Process] = None
        self.active_commands += 1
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
            self.active_commands = max(0, self.active_commands - 1)
