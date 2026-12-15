"""Python 3.6+ compatibility and shared low-level helpers."""

import asyncio
import ssl
from typing import Any, Optional


def to_bool(value: Any, default: bool = True) -> bool:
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


def disable_strict_x509_flags(context: ssl.SSLContext) -> None:
    """Relaxes RFC 5280 strict verification flags for legacy/internal CAs (Python 3.13+)."""
    if hasattr(ssl, 'VERIFY_X509_STRICT'):
        context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    if hasattr(ssl, 'VERIFY_X509_PARTIAL_CHAIN'):
        context.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN


def get_running_loop() -> asyncio.AbstractEventLoop:
    """Returns the current running event loop (Python 3.6+ compatible)."""
    if hasattr(asyncio, 'get_running_loop'):
        return asyncio.get_running_loop()
    return asyncio.get_event_loop()


def current_task() -> Optional[asyncio.Task]:
    """Returns the currently running asyncio Task (Python 3.6+ compatible)."""
    if hasattr(asyncio, 'current_task'):
        return asyncio.current_task()
    task: Optional[asyncio.Task] = asyncio.Task.current_task()  # type: ignore[attr-defined]
    return task
