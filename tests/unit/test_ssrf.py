"""Unit tests for SSRF webhook URL and DNS resolution validation."""

from __future__ import annotations

import pytest

from apps.api.core.exceptions import SSRFValidationError
from apps.api.core.ssrf import validate_webhook_url


@pytest.mark.parametrize(
    "blocked_url",
    [
        "http://10.0.0.1/hook",
        "https://172.16.0.10/hook",
        "https://192.168.1.50/hook",
        "http://127.0.0.1:8080/hook",
        "http://localhost/hook",
        "https://sub.localhost/hook",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/hook",
        "http://[fe80::1]/hook",
        "http://0.0.0.0/hook",
        "ftp://hooks.example.com/hook",
    ],
)
def test_validate_webhook_url_blocks_unsafe_targets(blocked_url: str) -> None:
    with pytest.raises(SSRFValidationError):
        validate_webhook_url(blocked_url, require_https=False)


def test_validate_webhook_url_requires_https_in_production() -> None:
    with pytest.raises(SSRFValidationError):
        validate_webhook_url(
            "http://hooks.example.com/webhook",
            require_https=True,
            dns_resolver=lambda _host, _port: ["93.184.216.34"],
        )


def test_validate_webhook_url_blocks_dns_resolving_to_private_ip() -> None:
    with pytest.raises(SSRFValidationError):
        validate_webhook_url(
            "https://rebind.example.com/webhook",
            require_https=True,
            dns_resolver=lambda _host, _port: ["10.20.30.40"],
        )


def test_validate_webhook_url_blocks_unresolvable_host() -> None:
    def failing_resolver(_host: str, _port: int) -> list[str]:
        raise OSError("DNS lookup failed")

    with pytest.raises(SSRFValidationError):
        validate_webhook_url(
            "https://nonexistent.example.invalid/webhook",
            require_https=True,
            dns_resolver=failing_resolver,
        )


def test_validate_webhook_url_accepts_public_https() -> None:
    validated = validate_webhook_url(
        "https://hooks.example.com/webhook",
        require_https=True,
        dns_resolver=lambda _host, _port: ["93.184.216.34"],
    )
    assert validated == "https://hooks.example.com/webhook"
