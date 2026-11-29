"""Durable, provider-neutral orchestration state for semantic profile chunks."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


MAX_ATTEMPTS = 2
ATTEMPT_TIMEOUT_SECONDS = 600
MAX_LIVE_WORKERS_PER_ROOT = 4


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _identity_path(root: Path, resolved: Path, original: str | Path) -> str:
    try:
        return resolved.relative_to(root).as_posix()
    except ValueError:
        # Explicit follow-symlinks runs may include files outside the target root.
        return str(original)


def validate_semantic_payload(payload: object) -> None:
    """Validate the semantic fragment shape consumed by Graphify's merge stage."""
    fragments = payload if isinstance(payload, list) else [payload]
    if not fragments:
        raise ValueError("Semantic result list must contain at least one fragment")
    if not all(isinstance(fragment, dict) for fragment in fragments):
        raise ValueError("Semantic result must be an object or a list of objects")
    for index, fragment in enumerate(fragments, start=1):
        for field in ("nodes", "edges", "hyperedges"):
            values = fragment.get(field)
            if not isinstance(values, list) or not all(isinstance(value, dict) for value in values):
                raise ValueError(f"Semantic result fragment {index}: {field} must be a list of objects")
        for field in ("input_tokens", "output_tokens"):
            value = fragment.get(field)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                raise ValueError(f"Semantic result fragment {index}: {field} must be a non-negative integer")


def _atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        if os.name != "nt":
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@contextmanager
def _ledger_lock(path: Path):
    """Cross-process advisory lock held only while reading/updating the ledger."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with lock_path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def profile_paths(root: str | Path, profile: str) -> tuple[Path, Path, Path]:
    if not profile or profile in {".", ".."} or "/" in profile or "\\" in profile:
        raise ValueError(f"Invalid profile name: {profile!r}")
    root_path = Path(root).resolve()
    output = root_path / "graphify-out" / profile
    state = output / ".graphify-state"
    return state / "manifest-identity.json", state / "accepted-results.json", root_path / "graphify-out" / ".graphify-state" / "dispatch-ledger.json"


def build_manifest(root: str | Path, profile: str, prompts: list[dict], detection: dict, *, cached_semantic: dict | None = None) -> dict:
    """Bind stable chunk identities to current source bytes and exact prompts."""
    root_path = Path(root).resolve()
    chunks = []
    for item in prompts:
        files = []
        for source in item["files"]:
            path = Path(source)
            if not path.is_absolute():
                path = root_path / path
            try:
                resolved = path.resolve(strict=True)
                digest = _file_digest(resolved)
            except (OSError, ValueError) as exc:
                raise ValueError(f"Cannot bind semantic input {source!r}: {exc}") from exc
            files.append({"path": _identity_path(root_path, resolved, source), "sha256": digest})
        chunk_payload = {"ordinal": item["chunk_num"], "files": files, "prompt": item["prompt"]}
        chunks.append({**chunk_payload, "chunk_id": _digest(_canonical(chunk_payload))})
    inventory = []
    for category, sources in sorted((detection.get("files") or {}).items()):
        for source in sources:
            path = Path(source)
            if not path.is_absolute():
                path = root_path / path
            try:
                resolved = path.resolve(strict=True)
                digest = _file_digest(resolved)
            except (OSError, ValueError) as exc:
                raise ValueError(f"Cannot bind source inventory item {source!r}: {exc}") from exc
            inventory.append({"category": category, "path": _identity_path(root_path, resolved, source), "sha256": digest})
    for sidecar in detection.get("office_sidecars", []):
        source = sidecar["source_path"]
        path = Path(source)
        if not path.is_absolute():
            path = root_path / path
        try:
            resolved = path.resolve(strict=True)
            digest = _file_digest(resolved)
        except (OSError, ValueError) as exc:
            raise ValueError(f"Cannot bind original Office input {source!r}: {exc}") from exc
        inventory.append({"category": "office-original", "path": _identity_path(root_path, resolved, source), "sha256": digest})
    stable = {
        "profile": profile,
        "inventory": inventory,
        "chunks": chunks,
        "rejected": str(detection.get("warning") or ""),
        "cached_semantic_sha256": _digest(_canonical(cached_semantic or {})),
    }
    manifest_id = _digest(_canonical(stable))
    return {"manifest_id": manifest_id, **stable}


def save_manifest(root: str | Path, profile: str, manifest: dict) -> Path:
    """Atomically replace the current prepared manifest."""
    path = profile_paths(root, profile)[0]
    _atomic_json(path, manifest)
    return path


def _load_manifest(root: str | Path, profile: str) -> dict:
    manifest_path, _, _ = profile_paths(root, profile)
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def profile_status(root: str | Path, profile: str) -> dict:
    """Read-only inventory of accepted, missing, invalid and stale chunk results."""
    manifest = _load_manifest(root, profile)
    _, accepted_path, ledger_path = profile_paths(root, profile)
    metadata_path = Path(root).resolve() / "graphify-out" / profile / ".graphify-state" / "run-metadata.json"
    metadata_matches = False
    if metadata_path.is_file():
        try:
            metadata_matches = json.loads(metadata_path.read_text(encoding="utf-8")).get("manifest_id") == manifest["manifest_id"]
        except (OSError, json.JSONDecodeError):
            metadata_matches = False
    accepted = json.loads(accepted_path.read_text(encoding="utf-8")) if accepted_path.exists() else {"results": {}}
    ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.exists() else {"attempts": []}
    results_dir = Path(root).resolve() / "graphify-out" / profile / ".graphify-state" / "semantic-results"
    expected = {str(c["ordinal"]): c for c in manifest["chunks"]}
    valid, missing, invalid, stale, duplicate = [], [], [], [], []
    actual_files = {p.name for p in results_dir.glob("*.json")} if results_dir.exists() else set()
    expected_names = {f"chunk-{int(n):03d}.json" for n in expected}
    duplicate = sorted(actual_files - expected_names)
    for ordinal, chunk in expected.items():
        entry = accepted.get("results", {}).get(ordinal)
        result_path = results_dir / f"chunk-{int(ordinal):03d}.json"
        if not result_path.is_file():
            missing.append(ordinal)
            continue
        if not entry:
            stale.append(ordinal)
            continue
        raw = result_path.read_bytes()
        if entry.get("manifest_id") != manifest["manifest_id"] or entry.get("chunk_id") != chunk["chunk_id"]:
            stale.append(ordinal)
        elif _digest(raw) != entry.get("payload_sha256"):
            invalid.append(ordinal)
        else:
            try:
                payload = json.loads(raw)
                validate_semantic_payload(payload)
            except (json.JSONDecodeError, ValueError):
                invalid.append(ordinal)
            else:
                valid.append(ordinal)
    rejected = [line for line in str(manifest.get("rejected") or "").splitlines() if line.startswith("Workload skip:")]
    attempts = [a for a in ledger["attempts"] if a["manifest_id"] == manifest["manifest_id"]]
    attempts_by_chunk = {ordinal: [a for a in attempts if str(a["chunk_num"]) == ordinal] for ordinal in expected}
    exhausted = [ordinal for ordinal, rows in attempts_by_chunk.items() if len(rows) >= MAX_ATTEMPTS and ordinal not in valid]
    identity_by_ordinal = {str(c["ordinal"]): c["chunk_id"] for c in manifest["chunks"]}
    failed = [{"chunk": str(a["chunk_num"]), "chunk_id": a["chunk_id"], "attempt": a["attempt"], "reason": a.get("failure_reason", "attempt failed")} for a in attempts if a.get("state") == "failed"]
    issues = [
        {"chunk": ordinal, "chunk_id": identity_by_ordinal[ordinal], "state": state}
        for state, ordinals in (("missing", missing), ("invalid", invalid), ("stale", stale))
        for ordinal in ordinals
    ]
    dispatch_candidates = list(dict.fromkeys([*missing, *stale]))
    pending = [ordinal for ordinal in dispatch_candidates if ordinal not in exhausted and not any(a.get("live") for a in attempts_by_chunk[ordinal])]
    return {
        "profile": profile,
        "manifest_id": manifest["manifest_id"],
        "prepared_state_matches": metadata_matches,
        "state_error": None if metadata_matches else "prepared metadata and manifest identity do not match",
        "expected": [str(c["ordinal"]) for c in manifest["chunks"]],
        "chunk_identities": [{"chunk": str(c["ordinal"]), "chunk_id": c["chunk_id"], "files": [f["path"] for f in c["files"]]} for c in manifest["chunks"]],
        "valid": valid,
        "missing": missing,
        "invalid": invalid,
        "recovery_required": list(invalid),
        "stale": stale,
        "duplicate": duplicate,
        "rejected": rejected,
        "pending": pending,
        "exhausted": exhausted,
        "failed": failed,
        "issues": issues,
        "live_workers": sum(1 for a in ledger["attempts"] if a.get("live")),
        "complete": metadata_matches and not (missing or invalid or stale or duplicate or rejected),
    }


def reserve_attempt(root: str | Path, profile: str, chunk_num: int, *, worker_id: str, now: float | None = None, runtime_timeout: int | None = None, runtime_cap: int | None = None) -> dict:
    """Persist an attempt and reserve a root-wide worker slot before dispatch."""
    root_path = Path(root).resolve()
    manifest = _load_manifest(root_path, profile)
    if "Workload skip:" in str(manifest.get("rejected") or ""):
        raise ValueError("Profile contains workload-rejected inputs; dispatch is blocked")
    chunk = next((c for c in manifest["chunks"] if c["ordinal"] == chunk_num), None)
    if chunk is None:
        raise ValueError(f"Unknown semantic chunk {chunk_num}")
    _, _, ledger_path = profile_paths(root_path, profile)
    now = time.time() if now is None else now
    effective_cap = min(MAX_LIVE_WORKERS_PER_ROOT, runtime_cap) if runtime_cap is not None else MAX_LIVE_WORKERS_PER_ROOT
    timeout = min(ATTEMPT_TIMEOUT_SECONDS, runtime_timeout) if runtime_timeout is not None else ATTEMPT_TIMEOUT_SECONDS
    with _ledger_lock(ledger_path):
        ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.exists() else {"attempts": []}
        for prior in ledger["attempts"]:
            if prior.get("live") and now > prior["deadline"] and prior.get("state") == "running":
                prior["state"] = "timed_out"
        live = [a for a in ledger["attempts"] if a.get("live", False)]
        if len(live) >= effective_cap:
            _atomic_json(ledger_path, ledger)
            raise ValueError(f"Dispatch paused: {len(live)} live workers occupy the root cap of {effective_cap}")
        same = [a for a in ledger["attempts"] if a["manifest_id"] == manifest["manifest_id"] and a["chunk_id"] == chunk["chunk_id"]]
        if any(a.get("live") for a in same):
            _atomic_json(ledger_path, ledger)
            raise ValueError("A prior attempt for this chunk is still live; retry waits for confirmed termination")
        if any(a.get("accepted") for a in same):
            raise ValueError("Chunk already has an accepted result")
        if len(same) >= MAX_ATTEMPTS:
            raise ValueError(f"Chunk {chunk_num} exhausted its {MAX_ATTEMPTS}-attempt budget")
        attempt_id = uuid.uuid4().hex
        staging = root_path / "graphify-out" / profile / ".graphify-state" / "semantic-attempts" / attempt_id / f"chunk-{chunk_num:03d}.json"
        record = {"attempt_id": attempt_id, "profile": profile, "manifest_id": manifest["manifest_id"], "chunk_id": chunk["chunk_id"], "chunk_num": chunk_num, "attempt": len(same) + 1, "worker_id": worker_id, "started_at": now, "deadline": now + timeout, "timeout_seconds": timeout, "live": True, "state": "running", "staging_path": str(staging)}
        ledger["attempts"].append(record)
        _atomic_json(ledger_path, ledger)
    return record


def worker_terminated(root: str | Path, profile: str, attempt_id: str, *, now: float | None = None, failure_reason: str | None = None) -> None:
    _, _, ledger_path = profile_paths(root, profile)
    with _ledger_lock(ledger_path):
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        record = next((a for a in ledger["attempts"] if a["attempt_id"] == attempt_id), None)
        if record is None:
            raise ValueError(f"Unknown attempt {attempt_id}")
        record["live"] = False
        record["terminated_at"] = time.time() if now is None else now
        if record["state"] == "running":
            record["state"] = "failed" if failure_reason else "finished"
        if failure_reason:
            record["failure_reason"] = failure_reason
        _atomic_json(ledger_path, ledger)


def accept_result(root: str | Path, profile: str, attempt_id: str, result_path: str | Path | None = None, *, now: float | None = None) -> dict:
    """Validate and atomically accept a still-eligible attempt's payload."""
    root_path = Path(root).resolve()
    manifest = _load_manifest(root_path, profile)
    _, accepted_path, ledger_path = profile_paths(root_path, profile)
    with _ledger_lock(ledger_path):
        ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.exists() else {"attempts": []}
        record = next((a for a in ledger["attempts"] if a["attempt_id"] == attempt_id), None)
        if not record:
            raise ValueError("Unknown attempt")
        if record["manifest_id"] != manifest["manifest_id"] or record["state"] != "running" or not record.get("live"):
            raise ValueError("Late or stale attempt is ineligible")
        now = time.time() if now is None else now
        if now > record["deadline"]:
            record["state"] = "timed_out"
            _atomic_json(ledger_path, ledger)
            raise ValueError("Attempt deadline expired; result is quarantined")
        accepted = json.loads(accepted_path.read_text(encoding="utf-8")) if accepted_path.exists() else {"results": {}}
        ordinal = str(record["chunk_num"])
        prior_accepted = accepted.get("results", {}).get(ordinal)
        if prior_accepted and prior_accepted.get("manifest_id") == manifest["manifest_id"]:
            raise ValueError("Duplicate result rejected; accepted result preserved")
        chunk = next(c for c in manifest["chunks"] if c["ordinal"] == record["chunk_num"])
        if chunk["chunk_id"] != record["chunk_id"]:
            raise ValueError("Stale chunk input identity")
        expected_staging = Path(record["staging_path"])
        staging = Path(result_path) if result_path else expected_staging
        if staging != expected_staging:
            raise ValueError("Result must be written to this attempt's isolated staging destination")
        if staging.is_symlink() or not staging.is_file():
            raise ValueError("Attempt staging result must be a regular file, not a symlink")
        try:
            staging.resolve(strict=True).relative_to(root_path)
        except ValueError as exc:
            raise ValueError("Attempt staging result resolves outside the target root") from exc
        raw = staging.read_bytes()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Semantic result is not valid JSON: {exc}") from exc
        validate_semantic_payload(payload)
        result_dir = root_path / "graphify-out" / profile / ".graphify-state" / "semantic-results"
        try:
            result_dir.resolve().relative_to(root_path)
        except ValueError as exc:
            raise ValueError("Semantic results directory resolves outside the target root") from exc
        final_path = result_dir / f"chunk-{record['chunk_num']:03d}.json"
        result_dir.mkdir(parents=True, exist_ok=True)
        if prior_accepted and final_path.is_file():
            archive = result_dir / "archive" / prior_accepted["manifest_id"]
            archive.mkdir(parents=True, exist_ok=True)
            archived = archive / final_path.name
            if not archived.exists():
                archived.write_bytes(final_path.read_bytes())
        fd, tmp_name = tempfile.mkstemp(prefix=f".{final_path.name}.", dir=result_dir)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(raw); output.flush(); os.fsync(output.fileno())
            os.replace(tmp_name, final_path)
        finally:
            if os.path.exists(tmp_name): os.unlink(tmp_name)
        accepted.setdefault("results", {})[ordinal] = {"manifest_id": manifest["manifest_id"], "chunk_id": chunk["chunk_id"], "attempt_id": attempt_id, "payload_sha256": _digest(raw)}
        _atomic_json(accepted_path, accepted)
        record["state"] = "accepted"; record["accepted"] = True
        _atomic_json(ledger_path, ledger)
    return {"accepted": True, "chunk_num": record["chunk_num"], "path": str(final_path)}
