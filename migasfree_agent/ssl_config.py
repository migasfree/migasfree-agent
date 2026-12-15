"""TLS/mTLS configuration and HTTP SSL compatibility adapter."""

import logging
import os
import ssl
from dataclasses import dataclass, field  # stdlib 3.7+; backport: pip install dataclasses
from typing import Any

import requests.adapters

from .compat import disable_strict_x509_flags

logger = logging.getLogger(__name__)


class StrictSSLCompatAdapter(requests.adapters.HTTPAdapter):
    """Custom HTTPAdapter that relaxes strict X.509 flags in modern Python (3.13+)."""

    def __init__(self, *args: Any, verify_hostname: bool = True, **kwargs: Any) -> None:
        self.verify_hostname = verify_hostname
        super().__init__(*args, **kwargs)

    def _build_ssl_context(self) -> ssl.SSLContext:
        context = ssl.create_default_context()
        disable_strict_x509_flags(context)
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

        disable_strict_x509_flags(ctx)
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
