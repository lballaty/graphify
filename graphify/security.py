# Security helpers - URL validation, safe fetch, path guards, label sanitisation
from __future__ import annotations

import html
import http.client
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

import ipaddress
import socket

_ALLOWED_SCHEMES = {"http", "https"}
_MAX_FETCH_BYTES = 52_428_800   # 50 MB hard cap for binary downloads
_MAX_TEXT_BYTES  = 10_485_760   # 10 MB hard cap for HTML / text

# AWS metadata, link-local, and common cloud metadata endpoints
_BLOCKED_HOSTS = {"metadata.google.internal", "metadata.google.com"}


def _is_public_address(address: str) -> bool:
    return ipaddress.ip_address(address).is_global


# ---------------------------------------------------------------------------
# URL validation
# ---------------------------------------------------------------------------

def _parse_and_resolve_public_url(url: str):
    """Validate a URL and return its parsed form plus the exact public DNS answers."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise ValueError(
            f"Blocked URL scheme '{parsed.scheme}' - only http and https are allowed. "
            f"Got: {url!r}"
        )

    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Blocked URLs containing embedded credentials.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Blocked URL with an invalid port: {url!r}") from exc

    hostname = parsed.hostname
    if not hostname:
        raise ValueError(f"Blocked URL without a hostname: {url!r}")

    normalized_hostname = hostname.rstrip(".").lower()
    if normalized_hostname in _BLOCKED_HOSTS or any(
        normalized_hostname.endswith("." + blocked) for blocked in _BLOCKED_HOSTS
    ):
        raise ValueError(f"Blocked cloud metadata endpoint '{hostname}'. Got: {url!r}")

    try:
        infos = socket.getaddrinfo(hostname, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"Blocked URL whose hostname could not be resolved: {hostname!r}.") from exc
    if not infos:
        raise ValueError(f"Blocked URL whose hostname did not resolve: {hostname!r}.")

    # Reject mixed public/private answers too: clients must not pick a convenient
    # public answer from a DNS response that also contains a private destination.
    for family, socktype, proto, _canonname, sockaddr in infos:
        addr = sockaddr[0].split("%", 1)[0]
        if not _is_public_address(addr):
            raise ValueError(
                f"Blocked non-public IP {addr} (resolved from '{hostname}'). Got: {url!r}"
            )

    return parsed, infos


def validate_url(url: str) -> str:
    """Raise ValueError if *url* is not http or https, or targets a private/internal IP.

    Blocks file://, ftp://, data:, and any other scheme that could be used
    for SSRF or local file access. Also blocks requests to private/reserved
    IP ranges (127.x, 10.x, 169.254.x, etc.) and cloud metadata endpoints
    to prevent SSRF in cloud environments.
    """
    _parse_and_resolve_public_url(url)
    return url


class _PinnedResponse:
    """Small response adapter that also closes the socket owner."""

    def __init__(self, connection, response, url: str):
        self.connection = connection
        self.response = response
        self.url = url
        self.status = response.status
        self.code = response.status
        self.reason = response.reason
        self.headers = response.headers
        self._closed = False
        encoding = (self.headers.get("Content-Encoding") or "").strip().lower()
        if encoding and encoding != "identity":
            if encoding not in {"gzip", "deflate"}:
                self.close()
                raise OSError(f"Unsupported HTTP content encoding: {encoding}")
            self._decoder = zlib.decompressobj(
                16 + zlib.MAX_WBITS if encoding == "gzip" else zlib.MAX_WBITS
            )
            self._decoded = bytearray()
            self._compressed_pending = b""
            self._decode_done = False
        else:
            self._decoder = None
            self._decoded = bytearray()
            self._decode_done = True

    def read(self, amount: int = -1) -> bytes:
        try:
            if self._decoder is None:
                data = self.response.read(amount)
                if not data:
                    self.close()
                return data

            if amount is None or amount < 0:
                while not self._decode_done:
                    self._decode_more(65_536)
                data = bytes(self._decoded)
                self._decoded.clear()
                return data

            while len(self._decoded) < amount and not self._decode_done:
                self._decode_more(amount - len(self._decoded))
            data = bytes(self._decoded[:amount])
            del self._decoded[:amount]
            if not data and self._decode_done:
                self.close()
            return data
        except (OSError, http.client.HTTPException, zlib.error) as exc:
            self.close()
            hostname = urllib.parse.urlsplit(self.url).hostname or "<unknown>"
            raise OSError(
                f"Failed while reading response from {hostname} "
                f"({type(exc).__name__}: {exc})."
            ) from exc

    def _decode_more(self, max_output: int):
        chunk = self._compressed_pending or self.response.read(65_536)
        if chunk:
            self._decoded.extend(self._decoder.decompress(chunk, max_output))
            self._compressed_pending = self._decoder.unconsumed_tail
        else:
            self._decoded.extend(self._decoder.flush())
            self._decode_done = True

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self.response.close()
        finally:
            self.connection.close()

    @property
    def closed(self):
        return self._closed

    def readable(self):
        return not self._closed

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


class _AuthorityHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection that uses a pre-connected socket and exact URL authority."""

    def __init__(self, host, port, authority, timeout):
        super().__init__(host, port, timeout=timeout)
        self.authority = authority

    def putrequest(self, method, url, skip_host=False, skip_accept_encoding=False):
        super().putrequest(method, url, skip_host=True, skip_accept_encoding=skip_accept_encoding)
        self.putheader("Host", self.authority)


def _open_pinned_once(url, parsed, addresses, *, method, body, headers, timeout,
                      ssl_context=None, source_address=None) -> _PinnedResponse:
    hostname = parsed.hostname.encode("idna").decode("ascii")
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    host_for_header = f"[{hostname}]" if ":" in hostname else hostname
    authority = host_for_header + (f":{parsed.port}" if parsed.port is not None else "")
    path = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
    connection = _AuthorityHTTPConnection(hostname, port, authority, timeout)
    last_error = None

    for family, socktype, proto, _canonname, sockaddr in addresses:
        sock = socket.socket(family, socktype, proto)
        try:
            sock.settimeout(timeout)
            if source_address:
                bind_host = source_address
                bind_addr = (bind_host, 0, 0, 0) if family == socket.AF_INET6 else (bind_host, 0)
                sock.bind(bind_addr)
            # Connect to the captured sockaddr; never pass the hostname to connect().
            sock.connect(sockaddr)
            if parsed.scheme.lower() == "https":
                context = ssl_context or ssl.create_default_context()
                sock = context.wrap_socket(sock, server_hostname=hostname)
            connection.sock = sock
            break
        except OSError as exc:
            last_error = exc
            sock.close()
    else:
        connection.close()
        if last_error:
            raise last_error
        raise OSError(f"Could not connect to any validated address for {hostname!r}.")

    try:
        outgoing = {k: v for k, v in headers.items() if k.lower() != "host"}
        connection.request(method, path, body=body, headers=outgoing)
        response = connection.getresponse()
        return _PinnedResponse(connection, response, url)
    except Exception:
        connection.close()
        raise


def _proxy_is_configured_for_url(url: str, proxies: dict[str, str | None], *, system=False) -> bool:
    """Return whether the request would use a proxy, honoring an explicit bypass list."""
    parsed = urllib.parse.urlsplit(url)
    host = parsed.netloc
    effective_proxies = urllib.request.getproxies() if system else proxies
    if system:
        bypass = urllib.request.proxy_bypass(host)
    else:
        bypass = urllib.request.proxy_bypass_environment(host, effective_proxies)
    if bypass:
        return False
    return any(effective_proxies.get(key) for key in (parsed.scheme.lower(), "all"))


def _open_pinned_response(url: str, *, method="GET", body=None, headers=None, timeout=30,
                          ssl_context=None, source_address=None, proxies=None,
                          system_proxies=False, cookiejar=None, max_redirects=10):
    """Open a URL using only captured public addresses and re-pin every redirect."""
    current_url = url
    current_method = method
    current_body = body
    current_headers = dict(headers or {})

    for redirect_count in range(max_redirects + 1):
        if _proxy_is_configured_for_url(
            current_url, proxies or {}, system=system_proxies
        ):
            raise ValueError(
                "Graphify's pinned URL transport does not support the configured proxy "
                "for this destination; request stopped before network access."
            )

        parsed, addresses = _parse_and_resolve_public_url(current_url)
        cookie_request = None
        outgoing_headers = dict(current_headers)
        if cookiejar is not None:
            cookie_request = urllib.request.Request(
                current_url, headers=outgoing_headers, data=current_body, method=current_method
            )
            cookiejar.add_cookie_header(cookie_request)
            outgoing_headers = dict(cookie_request.header_items())

        response = _open_pinned_once(
            current_url, parsed, addresses,
            method=current_method, body=current_body, headers=outgoing_headers,
            timeout=timeout, ssl_context=ssl_context, source_address=source_address,
        )

        if cookiejar is not None and cookie_request is not None:
            class CookieResponseInfo:
                def info(self):
                    return response.headers

                def geturl(self):
                    return current_url

                def getcode(self):
                    return response.status

            cookiejar.extract_cookies(CookieResponseInfo(), cookie_request)

        location = response.headers.get("Location")
        if response.status not in (301, 302, 303, 307, 308) or not location:
            return response
        if redirect_count >= max_redirects:
            response.redirect_loop = True
            return response

        next_url = urllib.parse.urljoin(current_url, location)
        # Validate before the next socket is opened; the next iteration resolves
        # exactly once and connects only to that captured answer set.
        try:
            next_parsed = urllib.parse.urlsplit(next_url)
            _validate_url_syntax(next_url)
        except ValueError:
            response.close()
            raise

        old_origin = (parsed.scheme.lower(), parsed.hostname, parsed.port)
        new_origin = (next_parsed.scheme.lower(), next_parsed.hostname, next_parsed.port)
        if old_origin != new_origin:
            current_headers = {
                key: value for key, value in current_headers.items()
                if key.lower() not in {"authorization", "proxy-authorization", "cookie", "host"}
            }

        if response.status == 303 and current_method.upper() != "HEAD" or (
            response.status in (301, 302) and current_method.upper() == "POST"
        ):
            current_method, current_body = "GET", None
            current_headers = {
                key: value for key, value in current_headers.items()
                if key.lower() not in {"content-length", "content-type", "transfer-encoding"}
            }
        response.close()
        current_url = next_url

    raise AssertionError("unreachable redirect loop")


def _validate_url_syntax(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise ValueError(
            f"Blocked URL scheme '{parsed.scheme}' - only http and https are allowed. "
            f"Got: {url!r}"
        )
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Blocked URLs containing embedded credentials.")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"Blocked URL with an invalid port: {url!r}") from exc
    if not parsed.hostname:
        raise ValueError(f"Blocked URL without a hostname: {url!r}")
    normalized_hostname = parsed.hostname.rstrip(".").lower()
    if normalized_hostname in _BLOCKED_HOSTS or any(
        normalized_hostname.endswith("." + blocked) for blocked in _BLOCKED_HOSTS
    ):
        raise ValueError(f"Blocked cloud metadata endpoint '{parsed.hostname}'. Got: {url!r}")
    return url


# ---------------------------------------------------------------------------
# Safe fetch
# ---------------------------------------------------------------------------

def safe_fetch(url: str, max_bytes: int = _MAX_FETCH_BYTES, timeout: int = 30) -> bytes:
    """Fetch *url* and return raw bytes.

    Protections applied:
    - URL scheme validated (http / https only)
    - Redirects re-validated via _NoFileRedirectHandler
    - Response body capped at *max_bytes* (streaming read)
    - Non-2xx status raises urllib.error.HTTPError
    - Network errors propagate as urllib.error.URLError / OSError

    Raises:
        ValueError        - disallowed scheme or redirect target
        urllib.error.HTTPError  - non-2xx HTTP status
        urllib.error.URLError   - DNS / connection failure
        OSError               - size cap exceeded
    """
    if max_bytes < 1:
        raise ValueError("max_bytes must be a positive integer.")
    if timeout <= 0:
        raise ValueError("timeout must be a positive number of seconds.")
    _validate_url_syntax(url)
    response = _open_pinned_response(
        url,
        headers={"User-Agent": "Mozilla/5.0 graphify/1.0"},
        timeout=timeout,
        proxies=urllib.request.getproxies(),
        system_proxies=True,
    )

    with response as resp:
        if not 200 <= resp.status < 300:
            raise urllib.error.HTTPError(
                resp.url, resp.status, f"HTTP {resp.status}", resp.headers, resp
            )

        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = resp.read(65_536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise OSError(
                    f"Response from {url!r} exceeds size limit "
                    f"({max_bytes // 1_048_576} MB). Aborting download."
                )
            chunks.append(chunk)

    return b"".join(chunks)


def safe_fetch_text(url: str, max_bytes: int = _MAX_TEXT_BYTES, timeout: int = 15) -> str:
    """Fetch *url* and return decoded text (UTF-8, replacing bad bytes).

    Wraps safe_fetch with tighter defaults for HTML / text content.
    """
    raw = safe_fetch(url, max_bytes=max_bytes, timeout=timeout)
    return raw.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Path validation
# ---------------------------------------------------------------------------

def validate_graph_path(path: str | Path, base: Path | None = None) -> Path:
    """Resolve *path* and verify it stays inside *base*.

    *base* defaults to the `graphify-out` directory relative to CWD.
    Also requires the base directory to exist, so a caller cannot
    trick graphify into reading files before any graph has been built.

    Raises:
        ValueError  - path escapes base, or base does not exist
        FileNotFoundError - resolved path does not exist
    """
    if base is None:
        base = Path("graphify-out").resolve()

    base = base.resolve()
    if not base.exists():
        raise ValueError(
            f"Graph base directory does not exist: {base}. "
            "Run /graphify first to build the graph."
        )

    resolved = Path(path).resolve()
    try:
        resolved.relative_to(base)
    except ValueError:
        raise ValueError(
            f"Path {path!r} escapes the allowed directory {base}. "
            "Only paths inside graphify-out/ are permitted."
        )

    if not resolved.exists():
        raise FileNotFoundError(f"Graph file not found: {resolved}")

    return resolved


# ---------------------------------------------------------------------------
# Label sanitisation (mirrors code-review-graph's _sanitize_name pattern)
# ---------------------------------------------------------------------------

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_MAX_LABEL_LEN = 256


def sanitize_label(text: str) -> str:
    """Strip control characters and cap length.

    Safe for embedding in JSON data (inside <script> tags) and plain text.
    For direct HTML injection, wrap the result with html.escape().
    """
    text = _CONTROL_CHAR_RE.sub("", text)
    if len(text) > _MAX_LABEL_LEN:
        text = text[:_MAX_LABEL_LEN]
    return text
