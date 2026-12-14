"""SSRF validation for outbound webhook URLs and resolved DNS IP addresses."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from urllib.parse import urlsplit

from apps.api.core.config import get_settings
from apps.api.core.exceptions import SSRFValidationError

DnsResolver = Callable[[str, int], list[str]]


def default_dns_resolver(hostname: str, port: int) -> list[str]:
    """Resolve hostname to a deduplicated list of IPv4/IPv6 address strings."""
    results = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    seen: set[str] = set()
    for _family, _socktype, _proto, _canonname, sockaddr in results:
        raw_ip = str(sockaddr[0])
        # Strip IPv6 zone/scope ID if present (e.g., fe80::1%eth0)
        ip_str = raw_ip.split("%", 1)[0]
        if ip_str not in seen:
            seen.add(ip_str)
            ips.append(ip_str)
    return ips


def is_ip_blocked(ip_str: str) -> bool:
    """Return True if an IPv4 or IPv6 address belongs to a blocked/non-public range."""
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return True

    if (
        isinstance(ip_obj, ipaddress.IPv6Address)
        and ip_obj.ipv4_mapped is not None
        and is_ip_blocked(str(ip_obj.ipv4_mapped))
    ):
        return True

    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_unspecified
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or getattr(ip_obj, "is_site_local", False)
    )


def validate_webhook_url(
    url: str,
    *,
    require_https: bool | None = None,
    dns_resolver: DnsResolver | None = None,
) -> str:
    """Validate a webhook URL and its resolved DNS IPs against SSRF rules.

    Args:
        url: Target webhook URL.
        require_https: Override HTTPS enforcement. Defaults to True when APP_ENV == 'production'.
        dns_resolver: Optional injectable DNS resolver for testing.

    Returns:
        The validated URL string.

    Raises:
        SSRFValidationError: If the URL scheme, host, or resolved IP is unsafe.
    """
    if not isinstance(url, str) or not url.strip():
        raise SSRFValidationError("Webhook URL must be a non-empty string.")

    cleaned_url = url.strip()
    parsed = urlsplit(cleaned_url)
    scheme = parsed.scheme.lower()

    enforce_https = (
        require_https if require_https is not None else get_settings().APP_ENV == "production"
    )
    if enforce_https and scheme != "https":
        raise SSRFValidationError("Webhook URL must use HTTPS in production.")
    if scheme not in {"http", "https"}:
        raise SSRFValidationError("Webhook URL must use http or https scheme.")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise SSRFValidationError("Webhook URL must include a valid hostname.")

    if hostname == "localhost" or hostname.endswith(".localhost") or hostname.endswith(".local"):
        raise SSRFValidationError("Webhook URL hostname is not allowed.")

    port = parsed.port or (443 if scheme == "https" else 80)

    # Check if hostname is already an IP literal
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        resolver = dns_resolver or default_dns_resolver
        try:
            resolved_ips = resolver(hostname, port)
        except OSError as exc:
            raise SSRFValidationError("Webhook target host could not be resolved.") from exc

        if not resolved_ips:
            raise SSRFValidationError("Webhook target host resolved to no IP addresses.") from None

        for ip_str in resolved_ips:
            if is_ip_blocked(ip_str):
                raise SSRFValidationError(
                    "Webhook target resolves to a blocked IP range."
                ) from None
    else:
        if is_ip_blocked(hostname):
            raise SSRFValidationError("Webhook target IP address is in a blocked range.")

    return cleaned_url
