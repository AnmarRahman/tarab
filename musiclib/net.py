"""HTTPS downloads (updates and tools) that work on a fresh Windows install.

Python normally reads Windows' certificate store directly, but Windows only fills that store as its
own programs need certificates, so on a new PC or VM GitHub's root certificate can be missing
("CERTIFICATE_VERIFY_FAILED ... unable to get local issuer certificate") while the browser works.
So certificates are checked by Windows itself (truststore), which fetches missing roots like the
browser does; if that fails, the certifi certificate list bundled with Tarab is used.
"""
from __future__ import annotations

import ssl
import urllib.error
import urllib.request


def _windows_context() -> ssl.SSLContext | None:
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        return None


def _bundled_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(certifi.where())
    except Exception:
        pass
    return ctx


def urlopen(req, timeout: float = 60):
    """urllib.request.urlopen with certificate checks that work on a fresh Windows."""
    ctx = _windows_context()
    if ctx is not None:
        try:
            return urllib.request.urlopen(req, timeout=timeout, context=ctx)
        except urllib.error.URLError as e:
            if not isinstance(getattr(e, "reason", None), ssl.SSLError):
                raise
    return urllib.request.urlopen(req, timeout=timeout, context=_bundled_context())
