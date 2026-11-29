# Video transcription using faster-whisper
# Converts video/audio files to text transcripts for graph extraction
from __future__ import annotations

import os
import http.client
import math
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from graphify.security import (
    _open_pinned_response,
    _proxy_is_configured_for_url,
    _validate_url_syntax,
)
from graphify.workload_limits import (
    WorkloadBudget,
    WorkloadLimitExceeded,
    atomic_write_text,
    check_file_bytes,
    load_workload_limits,
)


VIDEO_EXTENSIONS = {'.mp4', '.mov', '.webm', '.mkv', '.avi', '.m4v', '.mp3', '.wav', '.m4a', '.ogg'}
URL_PREFIXES = ('http://', 'https://', 'www.')

_DEFAULT_MODEL = "base"
_TRANSCRIPTS_DIR = "graphify-out/transcripts"
_FALLBACK_PROMPT = "Use proper punctuation and paragraph breaks."
_DEFAULT_MAX_VIDEO_BYTES = 1_073_741_824  # 1 GiB


def _model_name() -> str:
    return os.environ.get("GRAPHIFY_WHISPER_MODEL", _DEFAULT_MODEL)


def _get_whisper():
    try:
        from faster_whisper import WhisperModel
        return WhisperModel
    except ImportError as exc:
        raise ImportError(
            "Video transcription requires faster-whisper. "
            "Run: pip install 'graphifyy[video]'"
        ) from exc


def _get_yt_dlp():
    try:
        import yt_dlp
        return yt_dlp
    except ImportError as exc:
        raise ImportError(
            "YouTube/URL download requires yt-dlp. "
            "Run: pip install 'graphifyy[video]'"
        ) from exc


def is_url(path: str) -> bool:
    """Return True if the string looks like a URL rather than a file path."""
    return path.lower().startswith(URL_PREFIXES)


def _normalize_media_url(url: str) -> str:
    if url.lower().startswith("www."):
        return "https://" + url
    return url


def _max_video_bytes() -> int:
    raw = os.environ.get("GRAPHIFY_MAX_VIDEO_BYTES")
    if raw is None:
        return _DEFAULT_MAX_VIDEO_BYTES
    try:
        limit = int(raw)
    except ValueError as exc:
        raise ValueError("GRAPHIFY_MAX_VIDEO_BYTES must be a positive integer.") from exc
    if limit < 1:
        raise ValueError("GRAPHIFY_MAX_VIDEO_BYTES must be a positive integer.")
    return limit


def download_audio(
    url: str,
    output_dir: Path,
    *,
    budget: WorkloadBudget | None = None,
) -> Path:
    """Download audio-only stream from a URL using yt-dlp.

    Returns the path to the downloaded audio file (.m4a or .opus).
    Uses cached file if already downloaded.
    """
    url = _normalize_media_url(url)
    _validate_url_syntax(url)
    # Fail on an active proxy before loading yt-dlp or resolving the target. A
    # NO_PROXY match is direct, but still goes through the pinned transport.
    if _proxy_is_configured_for_url(url, urllib.request.getproxies(), system=True):
        raise ValueError(
            "Graphify's pinned URL transport does not support the configured proxy "
            "for this destination; request stopped before network access."
        )
    yt_dlp = _get_yt_dlp()
    expected_version = _expected_yt_dlp_version()
    actual_version = getattr(getattr(yt_dlp, "version", None), "__version__", None)
    if actual_version != expected_version:
        raise RuntimeError(
            f"Pinned Graphify downloads require yt-dlp {expected_version} on Python "
            f"{sys.version_info.major}.{sys.version_info.minor}; found {actual_version or 'unknown'}. "
            "Reinstall the matching graphifyy[video] extra."
        )
    output_dir.mkdir(parents=True, exist_ok=True)

    # yt-dlp uses %(title)s which can be long/weird — use a stable name based on URL hash
    import hashlib
    url_hash = hashlib.sha1(url.encode()).hexdigest()[:12]
    out_template = str(output_dir / f"yt_{url_hash}.%(ext)s")

    # Check for already-downloaded file
    for ext in ('.m4a', '.opus', '.mp3', '.ogg', '.wav', '.webm'):
        candidate = output_dir / f"yt_{url_hash}{ext}"
        if candidate.exists():
            print(f"  cached audio: {candidate.name}")
            return candidate

    ydl_opts = {
        'format': 'bestaudio[ext=m4a]/bestaudio/best',
        'outtmpl': out_template,
        'quiet': True,
        'no_warnings': True,
        'noplaylist': True,
        'socket_timeout': 30,
        'max_filesize': _max_video_bytes(),
        'postprocessors': [],  # no ffmpeg needed — use native audio
    }
    if budget is not None:
        ydl_opts['progress_hooks'] = [
            lambda _status: budget.check_time("downloading URL media")
        ]

    print(f"  downloading audio: {url[:80]} ...", flush=True)
    with _build_pinned_youtube_dl(yt_dlp)(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        ext = info.get('ext', 'm4a')
        downloaded = output_dir / f"yt_{url_hash}.{ext}"
        if not downloaded.exists():
            # yt-dlp may have picked a different extension
            for p in output_dir.glob(f"yt_{url_hash}.*"):
                downloaded = p
                break
        return downloaded


def _expected_yt_dlp_version() -> str:
    """Return the exact yt-dlp release tested for the current Python line."""
    return "2026.10.21" if sys.version_info < (3, 11) else "2026.11.23"


def _build_pinned_youtube_dl(yt_dlp):
    """Create a YoutubeDL restricted to Graphify's pinned handler and native downloaders."""
    from yt_dlp.networking.common import Features, RequestHandler, Response
    from yt_dlp.networking.exceptions import HTTPError, RequestError
    from yt_dlp.downloader import (
        DashSegmentsFD,
        F4mFD,
        HlsFD,
        HttpFD,
        get_suitable_downloader,
    )
    from yt_dlp.dependencies import Cryptodome

    expected_version = _expected_yt_dlp_version()
    actual_version = yt_dlp.version.__version__
    if actual_version != expected_version:
        raise RuntimeError(
            f"Pinned Graphify downloads require yt-dlp {expected_version}; found {actual_version}."
        )

    # Only these reviewed downloaders issue media requests through YoutubeDL's
    # request director. Other FileDownloader subclasses may still launch a
    # helper (for example RtmpFD) without inheriting ExternalFD.
    supported_native_downloaders = (HttpFD, HlsFD, DashSegmentsFD, F4mFD)

    class GraphifyPinnedRH(RequestHandler):
        _SUPPORTED_URL_SCHEMES = ("http", "https")
        _SUPPORTED_PROXY_SCHEMES = None
        _SUPPORTED_FEATURES = (Features.NO_PROXY, Features.ALL_PROXY)

        def _send(self, request):
            proxies = self._get_proxies(request)
            # Older supported yt-dlp releases may expose an empty compatibility
            # proxy map even when the standard library sees environment proxies.
            # Consult stdlib only when neither the request nor yt-dlp supplied one.
            if not request.proxies and not any(
                proxies.get(key) for key in ("http", "https", "all")
            ):
                for key, value in urllib.request.getproxies().items():
                    proxies.setdefault(key, value)
            headers = self._get_headers(request)
            # Match yt-dlp's standard urllib handler without advertising optional
            # Brotli support that this transport does not implement.
            if not any(key.lower() == "accept-encoding" for key in headers):
                headers["Accept-Encoding"] = "gzip, deflate"
            try:
                response = _open_pinned_response(
                    request.url,
                    method=request.method or ("POST" if request.data is not None else "GET"),
                    body=request.data,
                    headers=headers,
                    timeout=self._calculate_timeout(request),
                    ssl_context=self._make_sslcontext(),
                    source_address=self.source_address,
                    proxies=proxies,
                    cookiejar=self._get_cookiejar(request),
                )
            except RequestError:
                raise
            except ValueError as exc:
                # RequestDirector retries other handlers after unexpected errors;
                # policy failures must remain explicit and must never fall back.
                raise RequestError(str(exc), cause=exc) from exc
            except (OSError, http.client.HTTPException) as exc:
                host = urllib.parse.urlsplit(request.url).hostname or "<unknown>"
                raise RequestError(
                    f"Graphify's pinned transport could not reach {host} "
                    f"({type(exc).__name__}: {exc}).",
                    cause=exc,
                ) from exc
            adapted = Response(
                response, response.url, response.headers,
                status=response.status, reason=response.reason,
            )
            if getattr(response, "redirect_loop", False) or response.status >= 400:
                raise HTTPError(adapted, redirect_loop=getattr(response, "redirect_loop", False))
            return adapted

    class GraphifyPinnedYoutubeDL(yt_dlp.YoutubeDL):
        def __init__(self, params=None, auto_init=True):
            params = dict(params or {})
            external_downloader = params.get("external_downloader")
            if external_downloader not in (None, "native"):
                raise RuntimeError(
                    "Graphify's pinned downloader supports yt-dlp's native downloader only; "
                    "external downloader configuration is unsupported."
                )
            if params.get("external_downloader_args"):
                raise RuntimeError(
                    "Graphify's pinned downloader does not accept external downloader arguments."
                )
            # Do not allow yt-dlp to choose FFmpeg for HLS or another format by default.
            params["external_downloader"] = "native"
            params["hls_prefer_native"] = True
            super().__init__(params, auto_init=auto_init)

        def build_request_director(self, handlers, preferences=None):
            # No stock handler is retained as a fallback: unsupported requests fail closed.
            director = super().build_request_director([GraphifyPinnedRH], preferences=[])
            if set(director.handlers) != {"GraphifyPinned"}:
                director.close()
                raise RuntimeError("Graphify pinned downloader did not install its exclusive handler.")
            return director

        def dl(self, name, info, *args, **kwargs):
            downloader = get_suitable_downloader(info, self.params)
            if downloader not in supported_native_downloaders:
                name = getattr(downloader, "FD_NAME", "unknown")
                raise RequestError(
                    f"Graphify's pinned downloader rejects unreviewed yt-dlp downloader {name}; "
                    "only reviewed native downloaders are supported and no external or automatic "
                    "fallback is allowed."
                )

            if issubclass(downloader, HlsFD):
                # HlsFD may delegate unsupported playlists to FFmpeg from inside
                # real_download(). Fetch and validate the manifest through the
                # pinned handler first, then pass it in to prevent that fallback.
                hls = downloader(self, self.params)
                manifest_response = self.urlopen(hls._prepare_url(info, info["url"]))
                try:
                    manifest = manifest_response.read().decode("utf-8", "ignore")
                    manifest_url = manifest_response.url
                finally:
                    manifest_response.close()

                if not HlsFD.can_download(
                    manifest, info, self.params.get("allow_unplayable_formats")
                ):
                    raise RequestError(
                        "Graphify's pinned downloader rejects this HLS playlist; "
                        "yt-dlp would require an unsupported external fallback."
                    )
                if not Cryptodome.AES and "#EXT-X-KEY:METHOD=AES-128" in manifest:
                    raise RequestError(
                        "Graphify's pinned downloader cannot handle this encrypted HLS playlist "
                        "without an unsupported external fallback."
                    )
                info = dict(info)
                info["hls_media_playlist_data"] = manifest
                # HlsFD resolves relative segments against info['url'] when
                # playlist data is supplied instead of fetched by HlsFD.
                info["url"] = manifest_url

            return super().dl(name, info, *args, **kwargs)

    return GraphifyPinnedYoutubeDL


def build_whisper_prompt(god_nodes: list[dict]) -> str:
    """Build a domain hint for Whisper from god nodes extracted from the corpus.

    Formats the top god node labels into a topic string for Whisper.
    The coding agent (Claude Code, Codex, etc.) generates the actual one-sentence
    domain hint from these labels and passes it via GRAPHIFY_WHISPER_PROMPT or
    as initial_prompt — no separate API call needed here.
    """
    if not god_nodes:
        return _FALLBACK_PROMPT

    override = os.environ.get("GRAPHIFY_WHISPER_PROMPT")
    if override:
        return override

    labels = [n.get("label", "") for n in god_nodes[:10] if n.get("label")]
    if not labels:
        return _FALLBACK_PROMPT

    topics = ", ".join(labels[:5])
    return f"Technical discussion about {topics}. Use proper punctuation and paragraph breaks."


def transcribe(
    video_path: Path | str,
    output_dir: Path | None = None,
    initial_prompt: str | None = None,
    force: bool = False,
) -> Path:
    """Transcribe a video/audio file or URL to a .txt transcript.

    If video_path is a URL, audio is downloaded first via yt-dlp.
    Returns the path to the saved transcript file.
    Uses cached transcript if it exists unless force=True.

    initial_prompt: domain hint for Whisper (built from corpus god nodes).
    force: re-transcribe even if transcript already exists.
    """
    limits = load_workload_limits()
    budget = WorkloadBudget(video_path, limits)
    out_dir = Path(output_dir) if output_dir else Path(_TRANSCRIPTS_DIR)

    remote_input = is_url(str(video_path))
    if remote_input:
        audio_path = download_audio(
            _normalize_media_url(str(video_path)), out_dir / "downloads", budget=budget
        )
        downloaded_size = audio_path.stat().st_size
        url_limit = _max_video_bytes()
        if downloaded_size > url_limit:
            raise WorkloadLimitExceeded(
                f"{audio_path}: downloaded audio is {downloaded_size} bytes, above the existing "
                f"GRAPHIFY_MAX_VIDEO_BYTES URL cap ({url_limit}); the input was skipped."
            )
    else:
        audio_path = Path(video_path)
        check_file_bytes(audio_path, limits, budget)

    budget.check_time("media acquisition")
    _probe_media_duration(audio_path, budget, limits, check_local_size=not remote_input)

    transcript_path = out_dir / (audio_path.stem + ".txt")
    if transcript_path.exists() and not force:
        return transcript_path

    # Preflight completes before the heavyweight speech model is loaded and
    # before a transcript destination or temporary file is opened.
    WhisperModel = _get_whisper()
    model_name = _model_name()
    prompt = initial_prompt or _FALLBACK_PROMPT

    print(f"  transcribing {audio_path.name} (model={model_name}) ...", flush=True)
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    budget.check_time("loading the speech model")
    segments, info = model.transcribe(
        str(audio_path),
        beam_size=5,
        initial_prompt=prompt,
    )

    lines = []
    transcript_chars = 0
    transcript_bytes = 0
    for segment in segments:
        budget.check_time("transcribing media segments")
        line = segment.text.strip()
        if not line:
            continue
        separator = 1 if lines else 0
        transcript_chars += len(line) + separator
        transcript_bytes += len(line.encode("utf-8")) + separator
        budget.check_working_bytes(transcript_bytes, "transcript text")
        lines.append(line)
    transcript = "\n".join(lines)

    budget.check_time("before transcript publication")
    atomic_write_text(transcript_path, transcript, budget)
    lang = info.language if hasattr(info, "language") else "unknown"
    print(f"  transcript saved -> {transcript_path} (lang={lang}, {len(lines)} segments)")
    return transcript_path


def _probe_media_duration(
    audio_path: Path,
    budget: WorkloadBudget,
    limits,
    *,
    check_local_size: bool = True,
) -> float:
    """Read container metadata only and fail closed when duration is unknown."""
    if check_local_size:
        check_file_bytes(audio_path, limits, budget)
    try:
        import av
    except ImportError as exc:
        raise RuntimeError(
            "Local media duration preflight requires PyAV. Install graphifyy[video]."
        ) from exc

    container = None
    try:
        container = av.open(str(audio_path), mode="r")
        budget.check_time("probing media duration")
        candidates = []
        container_duration = getattr(container, "duration", None)
        if container_duration is not None:
            # PyAV container duration uses AV_TIME_BASE (microseconds).
            candidates.append(float(container_duration) / float(av.time_base))
        for stream in getattr(container, "streams", ()):
            stream_duration = getattr(stream, "duration", None)
            time_base = getattr(stream, "time_base", None)
            if stream_duration is not None and time_base is not None:
                candidates.append(float(stream_duration * time_base))
        finite = [value for value in candidates if math.isfinite(value) and value > 0]
        if not finite:
            raise WorkloadLimitExceeded(
                f"{audio_path}: media duration could not be established; the input was skipped."
            )
        duration = max(finite)
        if duration > limits.max_media_duration_seconds:
            raise WorkloadLimitExceeded(
                f"{audio_path}: duration {duration:.3f}s exceeds "
                f"GRAPHIFY_MAX_MEDIA_DURATION_SECONDS "
                f"({limits.max_media_duration_seconds}s); the input was skipped."
            )
        budget.check_time("media duration preflight")
        return duration
    except WorkloadLimitExceeded:
        raise
    except Exception as exc:
        raise WorkloadLimitExceeded(
            f"{audio_path}: media duration could not be established safely "
            f"({type(exc).__name__}: {exc}); the input was skipped."
        ) from exc
    finally:
        if container is not None:
            container.close()


def transcribe_all(
    video_files: list[str],
    output_dir: Path | None = None,
    initial_prompt: str | None = None,
) -> list[str]:
    """Transcribe a list of video/audio files or URLs, return paths to transcript .txt files.

    Already-transcribed files are returned from cache instantly.
    initial_prompt is shared across all files — built once from corpus god nodes.
    """
    if not video_files:
        return []

    # Configuration mistakes abort the batch before any downloader/parser or
    # model is touched; per-input media failures below remain isolated.
    load_workload_limits()

    transcript_paths = []
    for vf in video_files:
        try:
            t = transcribe(vf, output_dir, initial_prompt=initial_prompt)
            transcript_paths.append(str(t))
        except Exception as exc:
            print(f"  warning: could not transcribe {vf}: {exc}")
    return transcript_paths
