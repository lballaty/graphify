"""Tests for graphify/security.py - URL validation, safe fetch, path guards, label sanitisation."""
from __future__ import annotations

import json
import gzip
import http.server
import socket
import ssl
import subprocess
import threading
import urllib.error
from pathlib import Path
from unittest.mock import patch

import pytest

from graphify.security import (
    sanitize_label,
    safe_fetch,
    safe_fetch_text,
    validate_graph_path,
    validate_url,
    _MAX_FETCH_BYTES,
    _MAX_TEXT_BYTES,
)


@pytest.fixture
def local_http_server(monkeypatch):
    """Local-only server with fake DNS and a guard against non-loopback connects."""
    from graphify import security

    servers = []
    lookups = []
    connections = []
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda _host: False)

    def fake_getaddrinfo(host, port, *_args):
        lookups.append((host, port))
        address = "10.0.0.9" if host.startswith("private.") else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, port or 80))]

    monkeypatch.setattr(security.socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(security, "_is_public_address", lambda address: address == "127.0.0.1")
    original_connect = socket.socket.connect

    def guarded_connect(sock, address):
        connections.append(address)
        assert address[0] in {"127.0.0.1", "::1"}, f"outbound test connection blocked: {address!r}"
        return original_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)

    def start(routes):
        requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append((self.path, self.headers.get("Host")))
                status, headers, body = routes.get(self.path, (404, {}, b"missing"))
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def log_message(self, *_args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        servers.append((server, thread))
        return f"http://public.test:{server.server_port}", requests, server.server_port

    yield start, lookups, connections
    for server, thread in servers:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


# ---------------------------------------------------------------------------
# validate_url
# ---------------------------------------------------------------------------

def test_validate_url_accepts_http(monkeypatch):
    public_info = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 80))
    monkeypatch.setattr("graphify.security.socket.getaddrinfo", lambda *args: [public_info])
    assert validate_url("http://example.com/page") == "http://example.com/page"

def test_validate_url_accepts_https(monkeypatch):
    public_info = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))
    monkeypatch.setattr("graphify.security.socket.getaddrinfo", lambda *args: [public_info])
    assert validate_url("https://arxiv.org/abs/1706.03762") == "https://arxiv.org/abs/1706.03762"

def test_validate_url_rejects_file():
    with pytest.raises(ValueError, match="file"):
        validate_url("file:///etc/passwd")

def test_validate_url_rejects_ftp():
    with pytest.raises(ValueError, match="ftp"):
        validate_url("ftp://files.example.com/data.zip")

def test_validate_url_rejects_data():
    with pytest.raises(ValueError, match="data"):
        validate_url("data:text/html,<script>alert(1)</script>")

def test_validate_url_rejects_empty_scheme():
    with pytest.raises(ValueError):
        validate_url("//no-scheme.example.com")

def test_validate_url_rejects_embedded_credentials():
    with pytest.raises(ValueError, match="credentials"):
        validate_url("https://user:password@example.com/path")

def test_validate_url_fails_closed_when_dns_fails():
    with patch("graphify.security.socket.getaddrinfo", side_effect=__import__("socket").gaierror):
        with pytest.raises(ValueError, match="could not be resolved"):
            validate_url("https://unresolved.example/path")

def test_validate_url_rejects_non_public_dns_results():
    private_info = (2, 1, 6, "", ("10.0.0.5", 0))
    with patch("graphify.security.socket.getaddrinfo", return_value=[private_info]):
        with pytest.raises(ValueError, match="non-public IP"):
            validate_url("https://public-looking.example/path")


def test_validate_url_rejects_mixed_public_and_private_dns_answers(monkeypatch):
    public_info = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))
    private_info = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("10.0.0.5", 443))
    monkeypatch.setattr("graphify.security.socket.getaddrinfo", lambda *args: [public_info, private_info])
    with pytest.raises(ValueError, match="non-public IP"):
        validate_url("https://mixed-answer.example/path")

def test_validate_url_blocks_metadata_subdomains():
    with pytest.raises(ValueError, match="metadata endpoint"):
        validate_url("http://subdomain.metadata.google.internal/path")


# ---------------------------------------------------------------------------
# safe_fetch - scheme and redirect guards (mocked network)
# ---------------------------------------------------------------------------

def test_safe_fetch_rejects_file_url():
    with pytest.raises(ValueError, match="file"):
        safe_fetch("file:///etc/passwd")

def test_safe_fetch_rejects_ftp_url():
    with pytest.raises(ValueError, match="ftp"):
        safe_fetch("ftp://example.com/file.zip")

def test_safe_fetch_returns_bytes_and_preserves_authority(local_http_server):
    start, _, connections = local_http_server
    url, requests, port = start({"/": (200, {}, b"hello world")})
    result = safe_fetch(url + "/")
    assert result == b"hello world"
    assert requests == [("/", f"public.test:{port}")]
    assert connections == [("127.0.0.1", port)]


def test_safe_fetch_pins_an_ipv6_loopback_destination(monkeypatch):
    from graphify import security

    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers.get("Host")))
            body = b"ipv6 pinned"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    class IPv6HTTPServer(http.server.ThreadingHTTPServer):
        address_family = socket.AF_INET6

    try:
        server = IPv6HTTPServer(("::1", 0), Handler)
    except OSError as exc:
        pytest.skip(f"IPv6 loopback is unavailable on this host: {exc}")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_port
    lookups = []
    connections = []
    original_connect = socket.socket.connect

    def fake_getaddrinfo(host, target_port, *_args):
        lookups.append((host, target_port))
        return [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("::1", target_port, 0, 0))]

    def record_connect(sock, address):
        connections.append(address)
        return original_connect(sock, address)

    monkeypatch.setattr(security.socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(security, "_is_public_address", lambda address: address == "::1")
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda _host: False)
    monkeypatch.setattr(socket.socket, "connect", record_connect)
    try:
        assert safe_fetch(f"http://[::1]:{port}/") == b"ipv6 pinned"
        assert lookups == [("::1", port)]
        assert requests == [("/", f"[::1]:{port}")]
        assert connections == [("::1", port, 0, 0)]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_safe_fetch_raises_on_non_2xx(local_http_server):
    start, _, _ = local_http_server
    url, _, _ = start({"/missing": (404, {}, b"Not Found")})
    with pytest.raises(urllib.error.HTTPError):
        safe_fetch(url + "/missing")

def test_safe_fetch_raises_on_size_exceeded(local_http_server):
    start, _, _ = local_http_server
    url, _, _ = start({"/huge": (200, {}, b"x" * 65_537)})
    with pytest.raises(OSError, match="size limit"):
        safe_fetch(url + "/huge", max_bytes=65_536)


def test_safe_fetch_revalidates_redirect_target_before_connect(local_http_server):
    start, lookups, connections = local_http_server
    routes = {}
    url, _, port = start(routes)
    routes["/"] = (302, {"Location": f"http://private.internal:{port}/inside"}, b"")
    with pytest.raises(ValueError, match="non-public IP"):
        safe_fetch(url + "/")
    assert ("private.internal", port) in lookups
    assert connections == [("127.0.0.1", port)]


def test_safe_fetch_repins_each_public_redirect(local_http_server):
    start, lookups, _ = local_http_server
    routes = {"/final": (200, {}, b"redirected")}
    url, requests, port = start(routes)
    routes["/first"] = (302, {"Location": f"http://second.test:{port}/final"}, b"")
    assert safe_fetch(url + "/first") == b"redirected"
    assert requests == [("/first", f"public.test:{port}"), ("/final", f"second.test:{port}")]
    assert [(host, p) for host, p in lookups] == [("public.test", port), ("second.test", port)]


def test_safe_fetch_fails_before_dns_when_proxy_would_be_used(local_http_server, monkeypatch):
    _start, lookups, connections = local_http_server
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"http": "http://proxy.invalid:8080"})
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda _host: False)
    with pytest.raises(ValueError, match="configured proxy"):
        safe_fetch("http://public.test/resource")
    assert lookups == []
    assert connections == []


def test_safe_fetch_allows_no_proxy_bypass_using_pinned_transport(local_http_server, monkeypatch):
    start, _, connections = local_http_server
    url, _, port = start({"/": (200, {}, b"direct pinned")})
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"http": "http://proxy.invalid:8080"})
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda _host: True)
    assert safe_fetch(url + "/") == b"direct pinned"
    assert connections == [("127.0.0.1", port)]


def test_safe_fetch_connects_only_to_the_first_captured_dns_answer(local_http_server, monkeypatch):
    start, _, connections = local_http_server
    url, _, port = start({"/": (200, {}, b"pinned")})
    calls = []

    def rebinding_answer(_host, target_port, *_args):
        calls.append(target_port)
        address = "127.0.0.1" if len(calls) == 1 else "10.0.0.9"
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, target_port))]

    monkeypatch.setattr("graphify.security.socket.getaddrinfo", rebinding_answer)
    assert safe_fetch(url + "/") == b"pinned"
    assert calls == [port]
    assert connections == [("127.0.0.1", port)]

def test_safe_fetch_rejects_non_positive_limits():
    with pytest.raises(ValueError, match="max_bytes"):
        safe_fetch("https://example.com/", max_bytes=0)
    with pytest.raises(ValueError, match="timeout"):
        safe_fetch("https://example.com/", timeout=0)


# ---------------------------------------------------------------------------
# safe_fetch_text
# ---------------------------------------------------------------------------

def test_safe_fetch_text_decodes_utf8(local_http_server):
    start, _, _ = local_http_server
    content = "héllo wörld".encode("utf-8")
    url, _, _ = start({"/": (200, {}, content)})
    result = safe_fetch_text(url + "/")
    assert result == "héllo wörld"

def test_safe_fetch_text_replaces_bad_bytes(local_http_server):
    start, _, _ = local_http_server
    bad = b"hello \xff world"
    url, _, _ = start({"/": (200, {}, bad)})
    result = safe_fetch_text(url + "/")
    assert "hello" in result
    assert "world" in result
    assert "\xff" not in result


def test_safe_fetch_decodes_gzip_content(local_http_server):
    start, _, _ = local_http_server
    url, _, _ = start({"/": (200, {"Content-Encoding": "gzip"}, gzip.compress(b"decoded body"))})
    assert safe_fetch(url + "/") == b"decoded body"


def test_pinned_response_bounds_each_decompression_step(local_http_server, monkeypatch):
    from graphify import security

    start, _, _ = local_http_server
    body = b"x" * (2 * 1024 * 1024)
    url, _, _ = start({"/": (200, {"Content-Encoding": "gzip"}, gzip.compress(body))})
    original_decompressobj = security.zlib.decompressobj
    output_limits = []

    class BoundedDecoder:
        def __init__(self, *args, **kwargs):
            self.decoder = original_decompressobj(*args, **kwargs)

        def decompress(self, data, max_length=0):
            output_limits.append(max_length)
            return self.decoder.decompress(data, max_length)

        def __getattr__(self, name):
            return getattr(self.decoder, name)

    monkeypatch.setattr(security.zlib, "decompressobj", BoundedDecoder)
    with security._open_pinned_response(url + "/") as response:
        assert response.read(1) == b"x"
        assert len(response._decoded) <= 1
    assert output_limits == [1]


def test_safe_fetch_reports_invalid_compression_with_host_context(local_http_server):
    start, _, _ = local_http_server
    url, _, _ = start({"/": (200, {"Content-Encoding": "gzip"}, b"not gzip data")})
    with pytest.raises(OSError, match="Failed while reading response from public.test"):
        safe_fetch(url + "/")


@pytest.fixture
def local_tls_server(monkeypatch, tmp_path):
    from graphify import security

    cert = tmp_path / "server.crt"
    key = tmp_path / "server.key"
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key), "-out", str(cert), "-days", "1",
            "-subj", "/CN=public.test", "-addext", "subjectAltName=DNS:public.test",
        ],
        check=True,
        capture_output=True,
    )

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"tls identity ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert, key)
    server.socket = server_context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    client_context = ssl.create_default_context(cafile=str(cert))
    monkeypatch.setattr(security.ssl, "create_default_context", lambda: client_context)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda _host: False)
    monkeypatch.setattr(
        security.socket,
        "getaddrinfo",
        lambda _host, port, *_args: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", port))
        ],
    )
    monkeypatch.setattr(security, "_is_public_address", lambda address: address == "127.0.0.1")
    yield server.server_port
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def test_safe_fetch_keeps_tls_hostname_when_connecting_to_pinned_ip(local_tls_server):
    assert safe_fetch(f"https://public.test:{local_tls_server}/") == b"tls identity ok"


def test_safe_fetch_rejects_tls_certificate_for_different_original_hostname(local_tls_server):
    with pytest.raises(ssl.SSLCertVerificationError):
        safe_fetch(f"https://wrong.test:{local_tls_server}/")


# ---------------------------------------------------------------------------
# validate_graph_path
# ---------------------------------------------------------------------------

def test_validate_graph_path_allows_inside_base(tmp_path):
    base = tmp_path / "graphify-out"
    base.mkdir()
    graph = base / "graph.json"
    graph.write_text("{}")
    result = validate_graph_path(str(graph), base=base)
    assert result == graph.resolve()

def test_validate_graph_path_blocks_traversal(tmp_path):
    base = tmp_path / "graphify-out"
    base.mkdir()
    evil = tmp_path / "graphify-out" / ".." / "etc_passwd"
    with pytest.raises(ValueError, match="escapes"):
        validate_graph_path(str(evil), base=base)

def test_validate_graph_path_requires_base_exists(tmp_path):
    base = tmp_path / "graphify-out"  # not created
    with pytest.raises(ValueError, match="does not exist"):
        validate_graph_path(str(base / "graph.json"), base=base)

def test_validate_graph_path_raises_if_file_missing(tmp_path):
    base = tmp_path / "graphify-out"
    base.mkdir()
    with pytest.raises(FileNotFoundError):
        validate_graph_path(str(base / "missing.json"), base=base)


# ---------------------------------------------------------------------------
# sanitize_label
# ---------------------------------------------------------------------------

def test_sanitize_label_passthrough_html_chars():
    # sanitize_label does NOT HTML-escape — callers that inject into HTML must
    # wrap with html.escape() themselves (e.g. the title in to_html())
    assert sanitize_label("<script>") == "<script>"
    assert sanitize_label("foo & bar") == "foo & bar"

def test_sanitize_label_strips_control_chars():
    result = sanitize_label("hello\x00\x1fworld")
    assert "\x00" not in result
    assert "\x1f" not in result
    assert "helloworld" in result

def test_sanitize_label_caps_at_256():
    long_label = "a" * 300
    assert len(sanitize_label(long_label)) <= 256

def test_sanitize_label_safe_passthrough():
    assert sanitize_label("MyClass") == "MyClass"
    assert sanitize_label("extract_python") == "extract_python"
