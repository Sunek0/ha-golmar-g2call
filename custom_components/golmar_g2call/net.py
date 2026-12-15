"""Small shared HTTP helpers for the Golmar clients."""

from __future__ import annotations


def ssl_param(verify_tls: bool) -> bool | None:
    """Return the aiohttp ``ssl`` argument for the requested TLS policy.

    The monitor and the Qualvision servers use self-signed certificates, so
    verification is opt-in. ``None`` means "verify" and ``False`` disables it.
    """
    return None if verify_tls else False
