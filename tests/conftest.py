"""Shared test safeguards for network-sensitive regression modules."""
from __future__ import annotations

import ipaddress
import socket
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def deny_non_loopback_connections(monkeypatch, request):
    """Keep the focused security and downloader suites offline by construction."""
    if Path(str(request.node.fspath)).name not in {"test_security.py", "test_transcribe.py", "test_bounded_workloads.py", "test_detect.py", "test_main.py", "test_multimodal.py", "test_orchestration.py"}:
        return

    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def validate_destination(address):
        if not isinstance(address, tuple) or not address:
            raise AssertionError(f"offline test blocked non-IP socket destination: {address!r}")
        host = str(address[0]).split("%", 1)[0]
        if not ipaddress.ip_address(host).is_loopback:
            raise AssertionError(f"offline test blocked non-loopback connection: {address!r}")

    def guarded_connect(sock, address):
        validate_destination(address)
        return original_connect(sock, address)

    def guarded_connect_ex(sock, address):
        validate_destination(address)
        return original_connect_ex(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
