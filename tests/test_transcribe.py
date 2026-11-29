"""Tests for graphify.transcribe — video/audio transcription support."""
from __future__ import annotations

import os
import http.server
import socket
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch
import urllib.request

import pytest

from graphify.transcribe import (
    VIDEO_EXTENSIONS,
    build_whisper_prompt,
    download_audio,
    transcribe,
    transcribe_all,
)


# ---------------------------------------------------------------------------
# VIDEO_EXTENSIONS
# ---------------------------------------------------------------------------

def test_video_extensions_set():
    assert ".mp4" in VIDEO_EXTENSIONS
    assert ".mp3" in VIDEO_EXTENSIONS
    assert ".wav" in VIDEO_EXTENSIONS
    assert ".mov" in VIDEO_EXTENSIONS
    assert ".py" not in VIDEO_EXTENSIONS

def test_download_audio_sets_timeout_and_size_cap(tmp_path, monkeypatch):
    from types import SimpleNamespace

    captured = {}

    class FakeYoutubeDL:
        def __init__(self, options):
            captured.update(options)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            assert url == "https://www.youtube.com/watch?v=abc"
            assert download is True
            # Simulate yt-dlp producing its requested m4a output.
            template = captured["outtmpl"].replace("%(ext)s", "m4a")
            Path(template).write_bytes(b"audio")
            return {"ext": "m4a"}

    from graphify.transcribe import _expected_yt_dlp_version

    fake_module = SimpleNamespace(
        YoutubeDL=FakeYoutubeDL,
        version=SimpleNamespace(__version__=_expected_yt_dlp_version()),
    )
    monkeypatch.setattr("graphify.transcribe._get_yt_dlp", lambda: fake_module)
    monkeypatch.setattr("graphify.transcribe._build_pinned_youtube_dl", lambda _module: FakeYoutubeDL)
    result = download_audio("www.youtube.com/watch?v=abc", tmp_path)
    assert result.exists()
    assert captured["socket_timeout"] == 30
    assert captured["max_filesize"] == 1_073_741_824
    assert captured["noplaylist"] is True

def test_download_audio_rejects_disallowed_url_before_loading_downloader(tmp_path, monkeypatch):
    def unexpected_loader():
        raise AssertionError("yt-dlp must not load for a disallowed URL")

    monkeypatch.setattr("graphify.transcribe._get_yt_dlp", unexpected_loader)
    with pytest.raises(ValueError, match="only http and https"):
        download_audio("file:///etc/passwd", tmp_path)

def test_download_size_limit_must_be_positive(monkeypatch):
    from graphify.transcribe import _max_video_bytes

    monkeypatch.setenv("GRAPHIFY_MAX_VIDEO_BYTES", "0")
    with pytest.raises(ValueError, match="positive integer"):
        _max_video_bytes()


def test_download_audio_validates_url_limit_before_cache_or_downloader(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHIFY_MAX_VIDEO_BYTES", "0")
    monkeypatch.setattr(
        "graphify.transcribe._get_yt_dlp",
        lambda: pytest.fail("invalid URL size limit must fail before loading downloader"),
    )
    with pytest.raises(ValueError, match="GRAPHIFY_MAX_VIDEO_BYTES"):
        download_audio("https://example.com/video", tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_real_ytdlp_native_downloader_routes_extraction_and_saves_local_hls_bytes(monkeypatch, tmp_path):
    yt_dlp = pytest.importorskip("yt_dlp")
    from graphify import security
    from yt_dlp.extractor.common import InfoExtractor

    seen = []
    routes = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Host"), self.headers.get("Cookie")))
            status, headers, body = routes.get(self.path, (404, {}, b"missing"))
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_port
    lookups = []
    connections = []
    original_connect = socket.socket.connect

    def fake_getaddrinfo(host, target_port, *_args):
        lookups.append((host, target_port))
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", target_port))]

    def guarded_connect(sock, address):
        connections.append(address)
        assert address[0] in {"127.0.0.1", "::1"}, f"outbound test connection blocked: {address!r}"
        return original_connect(sock, address)

    monkeypatch.setattr(security.socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(security, "_is_public_address", lambda address: address == "127.0.0.1")
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(
        urllib.request,
        "getproxies",
        lambda: {
            "http": "http://proxy.invalid:8080",
            "https": "http://proxy.invalid:8080",
            "no": "public.test,api.test,cdn.test,fragment.test",
        },
    )
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda _host: False)

    routes.update({
        "/extract": (
            302,
            {"Location": f"http://public.test:{port}/page", "Set-Cookie": "session=ok; Path=/"},
            b"",
        ),
        "/page": (200, {"Content-Type": "text/plain"}, b"fixture page"),
        "/followup": (200, {"Content-Type": "application/json"}, b'{"ok": true}'),
        "/manifest.m3u8": (
            302,
            {"Location": f"http://cdn.test:{port}/redirected/manifest.m3u8"},
            b"",
        ),
        "/redirected/manifest.m3u8": (
            200,
            {"Content-Type": "application/vnd.apple.mpegurl"},
            b"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nsegment.ts\n#EXT-X-ENDLIST\n",
        ),
        "/redirected/segment.ts": (200, {"Content-Type": "video/mp2t"}, b"local segment"),
    })

    class LocalFixtureIE(InfoExtractor):
        _VALID_URL = rf"http://public\.test:{port}/extract"

        def _real_extract(self, url):
            page = self._download_webpage(url, "fixture")
            followup = self._download_webpage(f"http://api.test:{port}/followup", "fixture")
            return {
                "id": "fixture",
                "title": page,
                "description": followup,
                "formats": [{
                    "format_id": "fixture",
                    "url": f"http://cdn.test:{port}/manifest.m3u8",
                    "protocol": "m3u8_native",
                    "ext": "m4a",
                    "vcodec": "none",
                    "acodec": "aac",
                }],
            }

    try:
        downloader_class = __import__("graphify.transcribe", fromlist=["_build_pinned_youtube_dl"])._build_pinned_youtube_dl(yt_dlp)
        output_path = tmp_path / "native_%(id)s.%(ext)s"
        with downloader_class({
            "quiet": True,
            "no_warnings": True,
            "outtmpl": str(output_path),
        }) as ydl:
            assert set(ydl._request_director.handlers) == {"GraphifyPinned"}
            ydl.add_info_extractor(LocalFixtureIE(ydl))
            info = ydl.extract_info(f"http://public.test:{port}/extract", ie_key="LocalFixture")
            assert info["title"] == "fixture page"
            assert info["description"] == '{"ok": true}'
            saved_media = tmp_path / "native_fixture.m4a"
            assert saved_media.exists()
            assert saved_media.read_bytes() == b"local segment"

        assert [(host, request_port) for host, request_port in lookups] == [
            ("public.test", port), ("public.test", port),
            ("api.test", port), ("cdn.test", port), ("cdn.test", port),
            ("cdn.test", port),
        ]
        assert [(host, request_port) for host, request_port in connections] == [
            ("127.0.0.1", port)
        ] * 6
        assert [path for path, _host, _cookie in seen] == [
            "/extract", "/page", "/followup", "/manifest.m3u8",
            "/redirected/manifest.m3u8", "/redirected/segment.ts",
        ]
        assert seen[1] == ("/page", f"public.test:{port}", "session=ok")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_pinned_ytdlp_rejects_explicit_external_downloader_before_network(monkeypatch):
    yt_dlp = pytest.importorskip("yt_dlp")
    from graphify import security
    from graphify.transcribe import _build_pinned_youtube_dl

    lookups = []
    monkeypatch.setattr(security.socket, "getaddrinfo", lambda *args: lookups.append(args) or [])
    downloader_class = _build_pinned_youtube_dl(yt_dlp)
    with pytest.raises(RuntimeError, match="native downloader only"):
        downloader_class({"external_downloader": "ffmpeg"})
    assert lookups == []


def test_pinned_ytdlp_rejects_automatically_selected_external_downloader_before_network(monkeypatch):
    yt_dlp = pytest.importorskip("yt_dlp")
    from graphify import security
    from graphify.transcribe import _build_pinned_youtube_dl
    from yt_dlp.networking.exceptions import RequestError

    lookups = []
    monkeypatch.setattr(security.socket, "getaddrinfo", lambda *args: lookups.append(args) or [])
    downloader_class = _build_pinned_youtube_dl(yt_dlp)
    with downloader_class({"quiet": True}) as ydl:
        info = {
            "id": "fixture",
            "url": "rtmp://public.test/media",
            "protocol": "rtmp_ffmpeg",
            "ext": "m4a",
        }
        with pytest.raises(RequestError, match="no external or automatic fallback"):
            ydl.dl("fixture.m4a", info)
    assert lookups == []


def test_pinned_ytdlp_rejects_rtmp_helper_before_launch_or_network(monkeypatch, tmp_path):
    yt_dlp = pytest.importorskip("yt_dlp")
    from graphify import security
    from graphify.transcribe import _build_pinned_youtube_dl
    from yt_dlp.downloader import RtmpFD
    from yt_dlp.networking.exceptions import RequestError

    lookups = []
    helper_launches = []
    monkeypatch.setattr(security.socket, "getaddrinfo", lambda *args: lookups.append(args) or [])
    monkeypatch.setattr(
        RtmpFD,
        "real_download",
        lambda *_args, **_kwargs: helper_launches.append(True) or True,
    )
    downloader_class = _build_pinned_youtube_dl(yt_dlp)
    output = tmp_path / "rtmp.m4a"
    with downloader_class({"quiet": True}) as ydl:
        info = {
            "id": "fixture",
            "url": "rtmp://public.test/media",
            "protocol": "rtmp",
            "ext": "m4a",
        }
        with pytest.raises(RequestError, match="unreviewed yt-dlp downloader rtmp"):
            ydl.dl(str(output), info)

    assert helper_launches == []
    assert lookups == []
    assert not output.exists()


def test_pinned_ytdlp_rejects_unsupported_hls_auto_fallback_before_launch(monkeypatch):
    yt_dlp = pytest.importorskip("yt_dlp")
    from graphify import security
    from graphify.transcribe import _build_pinned_youtube_dl
    from yt_dlp.networking.exceptions import RequestError

    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            body = b'#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI="key"\n#EXTINF:1,\nsegment.ts\n#EXT-X-ENDLIST\n'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_port
    lookups = []
    connections = []
    original_connect = socket.socket.connect
    monkeypatch.setattr(
        security.socket,
        "getaddrinfo",
        lambda host, target_port, *_args: lookups.append((host, target_port)) or [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", target_port))
        ],
    )
    monkeypatch.setattr(security, "_is_public_address", lambda address: address == "127.0.0.1")

    def record_connect(sock, address):
        connections.append(address)
        return original_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", record_connect)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda _host: False)

    def forbidden_external_launch(*_args, **_kwargs):
        raise AssertionError("unsupported HLS must be rejected before FFmpeg launch")

    monkeypatch.setattr("yt_dlp.downloader.external.FFmpegFD.real_download", forbidden_external_launch)
    downloader_class = _build_pinned_youtube_dl(yt_dlp)
    try:
        with downloader_class({"quiet": True}) as ydl:
            info = {
                "id": "fixture",
                "url": f"http://public.test:{port}/unsupported.m3u8",
                "protocol": "m3u8_native",
                "ext": "m4a",
            }
            with pytest.raises(RequestError, match="external fallback"):
                ydl.dl("fixture.m4a", info)
        assert seen == ["/unsupported.m3u8"]
        assert lookups == [("public.test", port)]
        assert connections == [("127.0.0.1", port)]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_download_audio_rejects_unsupported_ytdlp_version_before_dns_or_output(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from graphify import security

    lookups = []
    monkeypatch.setattr("graphify.transcribe._get_yt_dlp", lambda: SimpleNamespace(
        version=SimpleNamespace(__version__="0.0.0")
    ))
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda _host: False)
    monkeypatch.setattr(security.socket, "getaddrinfo", lambda *args: lookups.append(args) or [])
    output_dir = tmp_path / "downloads"
    with pytest.raises(RuntimeError, match="Pinned Graphify downloads require yt-dlp"):
        download_audio("http://public.test/media", output_dir)
    assert lookups == []
    assert not output_dir.exists()


def test_real_ytdlp_director_rejects_configured_proxy_before_dns(monkeypatch):
    yt_dlp = pytest.importorskip("yt_dlp")
    from graphify.transcribe import _build_pinned_youtube_dl
    from yt_dlp.networking.exceptions import RequestError
    from graphify import security

    lookups = []
    monkeypatch.setattr(security.socket, "getaddrinfo", lambda *args: lookups.append(args) or [])
    monkeypatch.setattr(urllib.request, "proxy_bypass_environment", lambda _host, _proxies=None: False)
    downloader_class = _build_pinned_youtube_dl(yt_dlp)
    with downloader_class({"quiet": True, "proxy": "http://127.0.0.1:8888"}) as ydl:
        with pytest.raises(RequestError, match="configured proxy"):
            ydl.urlopen("http://public.test/resource")
    assert lookups == []


def test_real_ytdlp_director_rejects_environment_proxy_before_dns(monkeypatch):
    yt_dlp = pytest.importorskip("yt_dlp")
    from graphify.transcribe import _build_pinned_youtube_dl
    from yt_dlp.networking.exceptions import RequestError
    from graphify import security

    lookups = []
    monkeypatch.setattr(
        urllib.request,
        "getproxies",
        lambda: {"http": "http://proxy.invalid:8080", "https": "http://proxy.invalid:8080"},
    )
    monkeypatch.setattr(urllib.request, "proxy_bypass_environment", lambda _host, _proxies=None: False)
    monkeypatch.setattr(security.socket, "getaddrinfo", lambda *args: lookups.append(args) or [])

    downloader_class = _build_pinned_youtube_dl(yt_dlp)
    with downloader_class({"quiet": True}) as ydl:
        with pytest.raises(RequestError, match="configured proxy"):
            ydl.urlopen("http://public.test/resource")
    assert lookups == []


def test_real_ytdlp_director_surfaces_connect_errors_with_host_context(monkeypatch):
    yt_dlp = pytest.importorskip("yt_dlp")
    from graphify.transcribe import _build_pinned_youtube_dl
    from yt_dlp.networking.exceptions import RequestError
    from graphify import security

    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    closed_port = probe.getsockname()[1]
    probe.close()
    monkeypatch.setattr(
        security.socket,
        "getaddrinfo",
        lambda _host, port, *_args: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", port))
        ],
    )
    monkeypatch.setattr(security, "_is_public_address", lambda address: address == "127.0.0.1")
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    monkeypatch.setattr(urllib.request, "proxy_bypass_environment", lambda _host, _proxies=None: False)

    downloader_class = _build_pinned_youtube_dl(yt_dlp)
    with downloader_class({"quiet": True}) as ydl:
        with pytest.raises(RequestError, match="could not reach public.test.*Connection refused"):
            ydl.urlopen(f"http://public.test:{closed_port}/resource")


# ---------------------------------------------------------------------------
# build_whisper_prompt
# ---------------------------------------------------------------------------

def test_build_whisper_prompt_no_nodes():
    """Empty god_nodes returns fallback prompt."""
    prompt = build_whisper_prompt([])
    assert "punctuation" in prompt.lower() or len(prompt) > 0


def test_build_whisper_prompt_env_override(monkeypatch):
    """GRAPHIFY_WHISPER_PROMPT env var short-circuits LLM call."""
    monkeypatch.setenv("GRAPHIFY_WHISPER_PROMPT", "Custom domain hint.")
    prompt = build_whisper_prompt([{"label": "Python"}, {"label": "FastAPI"}])
    assert prompt == "Custom domain hint."


def test_build_whisper_prompt_returns_topic_string():
    """Returns a topic-based prompt from god node labels — no LLM call."""
    god_nodes = [{"label": "neural networks"}, {"label": "transformers"}, {"label": "attention"}]
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("GRAPHIFY_WHISPER_PROMPT", None)
        prompt = build_whisper_prompt(god_nodes)
    assert "neural networks" in prompt.lower() or "transformers" in prompt.lower()
    assert "punctuation" in prompt.lower()


def test_build_whisper_prompt_nodes_without_labels():
    """Nodes missing 'label' keys are safely skipped."""
    god_nodes = [{"id": "1"}, {"id": "2", "label": ""}]
    prompt = build_whisper_prompt(god_nodes)
    assert len(prompt) > 0


# ---------------------------------------------------------------------------
# transcribe
# ---------------------------------------------------------------------------

def test_transcribe_uses_cache(tmp_path):
    """If transcript already exists, transcribe() returns cached path without running Whisper."""
    video = tmp_path / "lecture.mp4"
    video.write_bytes(b"fake")
    with patch("graphify.transcribe._probe_media_duration", return_value=1.0):
        _test_transcribe_uses_cache(video, tmp_path)


def _test_transcribe_uses_cache(video, tmp_path):
    out_dir = tmp_path / "transcripts"
    out_dir.mkdir()
    cached = out_dir / "lecture.txt"
    cached.write_text("Cached transcript content.")

    result = transcribe(video, output_dir=out_dir)
    assert result == cached


def test_transcribe_force_reruns(tmp_path):
    """force=True re-transcribes even when cache exists."""
    video = tmp_path / "talk.mp4"
    video.write_bytes(b"fake")
    out_dir = tmp_path / "transcripts"
    out_dir.mkdir()
    (out_dir / "talk.txt").write_text("Old transcript.")

    fake_segment = MagicMock()
    fake_segment.text = "New transcript segment."
    fake_info = MagicMock()
    fake_info.language = "en"

    fake_model = MagicMock()
    fake_model.transcribe.return_value = ([fake_segment], fake_info)

    with patch("graphify.transcribe._probe_media_duration", return_value=1.0), patch(
        "graphify.transcribe._get_whisper", return_value=lambda *a, **kw: fake_model
    ):
        result = transcribe(video, output_dir=out_dir, force=True)

    assert result.read_text() == "New transcript segment."


def test_transcribe_missing_faster_whisper(tmp_path):
    """ImportError propagates when faster_whisper is not installed."""
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"fake")

    with patch("graphify.transcribe._probe_media_duration", return_value=1.0), patch(
        "graphify.transcribe._get_whisper", side_effect=ImportError("faster-whisper not installed")
    ):
        with pytest.raises(ImportError):
            transcribe(video, output_dir=tmp_path / "out")


# ---------------------------------------------------------------------------
# transcribe_all
# ---------------------------------------------------------------------------

def test_transcribe_all_empty():
    """Empty input returns empty list without error."""
    assert transcribe_all([]) == []


def test_transcribe_all_uses_cache(tmp_path):
    """transcribe_all() returns cached paths for already-transcribed files."""
    video = tmp_path / "lecture.mp4"
    video.write_bytes(b"fake")
    out_dir = tmp_path / "transcripts"
    out_dir.mkdir()
    cached = out_dir / "lecture.txt"
    cached.write_text("Cached.")

    with patch("graphify.transcribe._probe_media_duration", return_value=1.0):
        results = transcribe_all([str(video)], output_dir=out_dir)
    assert len(results) == 1
    assert str(cached) in results[0]


def test_transcribe_all_skips_failed(tmp_path):
    """transcribe_all() warns and skips files that fail to transcribe."""
    video = tmp_path / "broken.mp4"
    video.write_bytes(b"fake")

    def raise_import(*args, **kwargs):
        raise ImportError("faster_whisper not installed")

    with patch("graphify.transcribe.transcribe", side_effect=RuntimeError("boom")):
        results = transcribe_all([str(video)], output_dir=tmp_path / "out")

    assert results == []
