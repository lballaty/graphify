"""Hermetic regression tests for Graphify's per-input workload gates."""
from __future__ import annotations

import sys
import struct
import types
import zipfile
import zlib
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from graphify.detect import (
    convert_office_file,
    detect,
    docx_to_markdown,
    extract_pdf_text,
    xlsx_to_markdown,
)
from graphify.workload_limits import (
    WorkloadBudget,
    WorkloadConfigurationError,
    WorkloadLimitExceeded,
    WorkloadLimits,
    atomic_write_text,
    load_workload_limits,
)


def _docx(path: Path, text: str = "alpha") -> None:
    from docx import Document

    document = Document()
    document.add_paragraph(text)
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Key"
    table.cell(0, 1).text = "Value"
    table.cell(1, 0).text = "alpha"
    table.cell(1, 1).text = "one"
    document.save(path)


def _xlsx(path: Path) -> None:
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.title = "Baseline"
    sheet.append(["Key", "Value"])
    sheet.append(["alpha", "one"])
    book.save(path)


def _zip_uncompressed_size(path: Path) -> int:
    with zipfile.ZipFile(path) as archive:
        return sum(item.file_size for item in archive.infolist())


def _png(path: Path, width: int, height: int) -> None:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    row = b"\x00" + (b"\x00\x00\x00\xff" * width)
    data = b"".join(row for _ in range(height))
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(data)) + chunk(b"IEND", b"")
    )


def test_configuration_is_eager_and_rejects_invalid_values(monkeypatch):
    monkeypatch.setenv("GRAPHIFY_MAX_XLSX_ROWS", "0")
    with pytest.raises(ValueError, match="GRAPHIFY_MAX_XLSX_ROWS"):
        load_workload_limits()


def test_invalid_configuration_aborts_detection_before_office_parser(tmp_path, monkeypatch):
    source = tmp_path / "sample.docx"
    _docx(source)
    monkeypatch.setenv("GRAPHIFY_MAX_DOCX_CHARS", "many")
    monkeypatch.setattr(
        "graphify.detect.convert_office_file",
        lambda *_a, **_k: pytest.fail("parser must not be reached with invalid configuration"),
    )
    with pytest.raises(WorkloadConfigurationError, match="GRAPHIFY_MAX_DOCX_CHARS"):
        detect(tmp_path)


def test_text_input_exact_byte_limit_is_included_and_one_over_is_skipped(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHIFY_MAX_INPUT_BYTES", "3")
    exact = tmp_path / "exact.py"
    over = tmp_path / "over.py"
    exact.write_bytes(b"x y")
    over.write_bytes(b"x y z")

    result = detect(tmp_path)
    assert str(exact) in result["files"]["code"]
    assert str(over) not in result["files"]["code"]
    assert result["warning"].count("Workload skip:") == 1
    assert "GRAPHIFY_MAX_INPUT_BYTES" in result["warning"]


def test_streamed_word_count_matches_split_across_tiny_utf8_chunks(tmp_path):
    from graphify.detect import count_words
    content = "alphaß beta\ngamma\tδelta  final"
    path = tmp_path / "chunked.txt"
    path.write_text(content, encoding="utf-8")
    assert count_words(path, limits=WorkloadLimits(max_working_bytes=32)) == len(content.split())


def test_pdf_page_limit_exact_and_one_over(tmp_path):
    from pypdf import PdfWriter

    path = tmp_path / "two-pages.pdf"
    output = PdfWriter()
    output.add_blank_page(width=72, height=72)
    output.add_blank_page(width=72, height=72)
    with path.open("wb") as target:
        output.write(target)
    exact = WorkloadLimits(max_pdf_pages=2)
    assert extract_pdf_text(path, limits=exact) == ""
    with pytest.raises(WorkloadLimitExceeded, match="GRAPHIFY_MAX_PDF_PAGES"):
        extract_pdf_text(path, limits=WorkloadLimits(max_pdf_pages=1))


def test_malformed_pdf_is_skipped_before_cache_or_agent_handoff(tmp_path):
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a PDF")
    result = detect(tmp_path)
    assert str(broken) not in result["files"]["paper"]
    assert "PDF text extraction failed" in result["warning"]
    assert result["warning"].count("Workload skip:") == 1


def test_docx_expansion_and_rendered_character_limits(tmp_path):
    pytest.importorskip("docx")
    path = tmp_path / "sample.docx"
    _docx(path)
    expansion = _zip_uncompressed_size(path)
    extracted = docx_to_markdown(path, limits=WorkloadLimits(max_docx_uncompressed_bytes=expansion))
    assert extracted == "alpha\n| Key | Value |\n| --- | --- |\n| alpha | one |"
    with pytest.raises(WorkloadLimitExceeded, match="GRAPHIFY_MAX_OFFICE_UNCOMPRESSED_BYTES"):
        docx_to_markdown(path, limits=WorkloadLimits(max_docx_uncompressed_bytes=expansion - 1))
    char_count = len(extracted)
    assert docx_to_markdown(path, limits=WorkloadLimits(max_docx_chars=char_count)) == extracted
    with pytest.raises(WorkloadLimitExceeded, match="GRAPHIFY_MAX_DOCX_CHARS"):
        docx_to_markdown(path, limits=WorkloadLimits(max_docx_chars=char_count - 1))


def test_xlsx_expansion_sheets_rows_cells_and_char_limits(tmp_path):
    pytest.importorskip("openpyxl")
    path = tmp_path / "sample.xlsx"
    _xlsx(path)
    expansion = _zip_uncompressed_size(path)
    extracted = xlsx_to_markdown(
        path,
        limits=WorkloadLimits(max_xlsx_uncompressed_bytes=expansion),
    )
    assert extracted == "## Sheet: Baseline\n| Key | Value |\n| --- | --- |\n| alpha | one |"
    assert xlsx_to_markdown(path, limits=WorkloadLimits(
        max_xlsx_sheets=1, max_xlsx_rows=2, max_xlsx_cells=4,
        max_xlsx_chars=len(extracted), max_xlsx_uncompressed_bytes=expansion,
    )) == extracted
    with pytest.raises(WorkloadLimitExceeded, match="GRAPHIFY_MAX_OFFICE_UNCOMPRESSED_BYTES"):
        xlsx_to_markdown(path, limits=WorkloadLimits(max_xlsx_uncompressed_bytes=expansion - 1))
    for kwargs, expected in (
        ({"max_xlsx_sheets": 0}, "GRAPHIFY_MAX_XLSX_SHEETS"),
        ({"max_xlsx_rows": 1}, "GRAPHIFY_MAX_XLSX_ROWS"),
        ({"max_xlsx_cells": 3}, "GRAPHIFY_MAX_XLSX_CELLS"),
        ({"max_xlsx_chars": len(extracted) - 1}, "GRAPHIFY_MAX_XLSX_CHARS"),
    ):
        limits = WorkloadLimits(**kwargs)
        with pytest.raises(WorkloadLimitExceeded, match=expected):
            xlsx_to_markdown(path, limits=limits)


def test_office_sidecar_is_atomically_published(tmp_path):
    pytest.importorskip("docx")
    source = tmp_path / "sample.docx"
    _docx(source)
    out_dir = tmp_path / "converted"
    sidecar = convert_office_file(source, out_dir)
    assert sidecar is not None and "alpha" in sidecar.read_text()
    assert not list(out_dir.glob("*.tmp"))


@pytest.mark.parametrize("extension", ["docx", "xlsx"])
def test_office_validation_failure_preserves_previous_sidecar(tmp_path, extension):
    pytest.importorskip("docx" if extension == "docx" else "openpyxl")
    source = tmp_path / f"sample.{extension}"
    (_docx if extension == "docx" else _xlsx)(source)
    out_dir = tmp_path / "converted"
    previous = convert_office_file(source, out_dir)
    assert previous is not None
    old = previous.read_bytes()
    with pytest.raises(WorkloadLimitExceeded):
        convert_office_file(
            source, out_dir,
            validate_text=lambda _text: (_ for _ in ()).throw(WorkloadLimitExceeded("rejected before publish")),
        )
    assert previous.read_bytes() == old
    assert not list(out_dir.glob(".*.tmp"))


def test_media_detection_checks_exact_and_one_over_bytes_before_duration(tmp_path, monkeypatch):
    import types
    exact = tmp_path / "exact.mp4"
    over = tmp_path / "over.mp4"
    exact.write_bytes(b"1234")
    over.write_bytes(b"12345")
    monkeypatch.setenv("GRAPHIFY_MAX_LOCAL_MEDIA_BYTES", "4")
    opened = []
    def open_media(path, **_kwargs):
        opened.append(path)
        return type("C", (), {"duration": 1_000_000, "streams": [], "close": lambda self: None})()
    monkeypatch.setitem(sys.modules, "av", types.SimpleNamespace(time_base=1_000_000, open=open_media))
    result = detect(tmp_path)
    assert str(exact) in result["files"]["video"]
    assert str(over) not in result["files"]["video"]
    assert opened == [str(exact)]
    assert "GRAPHIFY_MAX_LOCAL_MEDIA_BYTES" in result["warning"]


def test_detect_deadline_rejects_one_input_then_processes_next(tmp_path, monkeypatch):
    import graphify.detect as detect_module
    import graphify.workload_limits as limits_module
    first = tmp_path / "first.py"
    second = tmp_path / "second.py"
    first.write_text("first = 1")
    second.write_text("second = 2")
    ticks = iter([0.0, 100.0] + [0.0] * 200)
    monkeypatch.setattr(limits_module.time, "monotonic", lambda: next(ticks, 100.0))
    monkeypatch.setattr(
        detect_module.os,
        "walk",
        lambda *_a, **_k: iter([(str(tmp_path), [], ["first.py", "second.py"])]),
    )
    monkeypatch.setenv("GRAPHIFY_MAX_PROCESSING_SECONDS", "1")
    result = detect(tmp_path)
    assert str(first) not in result["files"]["code"]
    assert str(second) in result["files"]["code"]
    assert result["warning"].count("Workload skip:") == 1


def test_unknown_or_oversized_image_never_enters_detection_files(tmp_path, monkeypatch):
    unknown = tmp_path / "unknown.png"
    unknown.write_bytes(b"not a png")
    valid = tmp_path / "valid.png"
    _png(valid, 2, 2)
    monkeypatch.setenv("GRAPHIFY_MAX_IMAGE_PIXELS", "3")

    result = detect(tmp_path)
    assert str(unknown) not in result["files"]["image"]
    assert str(valid) not in result["files"]["image"]
    assert result["warning"].count("Workload skip:") == 2
    assert "dimensions could not be established" in result["warning"]
    assert "GRAPHIFY_MAX_IMAGE_PIXELS" in result["warning"]


def test_image_exact_pixel_limit_is_accepted(tmp_path):
    from graphify.workload_limits import validate_image

    path = tmp_path / "four.png"
    _png(path, 2, 2)
    assert validate_image(path, WorkloadLimits(max_image_pixels=4), WorkloadBudget(path, WorkloadLimits())) == (2, 2)
    with pytest.raises(WorkloadLimitExceeded, match="GRAPHIFY_MAX_IMAGE_PIXELS"):
        validate_image(path, WorkloadLimits(max_image_pixels=3), WorkloadBudget(path, WorkloadLimits()))


def test_unknown_media_duration_fails_before_whisper_and_keeps_cached_transcript(tmp_path, monkeypatch):
    media = tmp_path / "unknown.mp4"
    media.write_bytes(b"fixture")
    cached = tmp_path / "transcripts" / "unknown.txt"
    cached.parent.mkdir()
    cached.write_text("old complete transcript")
    container = MagicMock(duration=None, streams=[])
    monkeypatch.setitem(sys.modules, "av", types.SimpleNamespace(open=lambda *_a, **_k: container))
    monkeypatch.setattr("graphify.transcribe._get_whisper", lambda: pytest.fail("model must not load"))

    from graphify.transcribe import transcribe

    with pytest.raises(WorkloadLimitExceeded, match="duration could not be established"):
        transcribe(media, output_dir=cached.parent, force=True)
    assert cached.read_text() == "old complete transcript"


def test_media_duration_limit_and_exact_boundary(tmp_path, monkeypatch):
    media = tmp_path / "short.wav"
    media.write_bytes(b"fixture")
    monkeypatch.setenv("GRAPHIFY_MAX_MEDIA_DURATION_SECONDS", "2")
    container = MagicMock(duration=2_000_000, streams=[])
    monkeypatch.setitem(sys.modules, "av", types.SimpleNamespace(time_base=1_000_000, open=lambda *_a, **_k: container))
    from graphify.transcribe import _probe_media_duration

    assert _probe_media_duration(media, WorkloadBudget(media, load_workload_limits()), load_workload_limits()) == 2
    container.duration = 2_000_001
    with pytest.raises(WorkloadLimitExceeded, match="GRAPHIFY_MAX_MEDIA_DURATION_SECONDS"):
        _probe_media_duration(media, WorkloadBudget(media, load_workload_limits()), load_workload_limits())


def test_transcribe_all_warns_once_and_continues_to_next_input(tmp_path, capsys):
    from graphify.transcribe import transcribe_all

    first = str(tmp_path / "broken.mp4")
    second = str(tmp_path / "good.mp4")

    def fake_transcribe(path, *_args, **_kwargs):
        if path == first:
            raise WorkloadLimitExceeded("duration is unknown")
        return Path(path).with_suffix(".txt")

    from unittest.mock import patch

    with patch("graphify.transcribe.transcribe", side_effect=fake_transcribe):
        result = transcribe_all([first, second], output_dir=tmp_path / "transcripts")
    assert result == [str(Path(second).with_suffix(".txt"))]
    output = capsys.readouterr().out
    assert output.count("warning:") == 1
    assert "good.mp4" not in output


def test_elapsed_and_accounted_working_data_limits(tmp_path, monkeypatch):
    import graphify.workload_limits as module

    times = iter([10.0, 11.01, 12.0])
    monkeypatch.setattr(module.time, "monotonic", lambda: next(times))
    budget = WorkloadBudget(tmp_path / "input", WorkloadLimits(max_processing_seconds=1))
    budget.started_at = 10.0
    monkeypatch.setattr(module.time, "monotonic", lambda: 11.0)
    budget.check_time("exact boundary")
    monkeypatch.setattr(module.time, "monotonic", lambda: 11.01)
    with pytest.raises(WorkloadLimitExceeded, match="GRAPHIFY_MAX_PROCESSING_SECONDS"):
        budget.check_time("controlled stage")
    WorkloadBudget(tmp_path / "input", WorkloadLimits(max_working_bytes=4)).check_working_bytes(4, "exact")
    with pytest.raises(WorkloadLimitExceeded, match="GRAPHIFY_MAX_WORKING_BYTES"):
        WorkloadBudget(tmp_path / "input", WorkloadLimits(max_working_bytes=4)).check_working_bytes(5, "fixture")


def test_atomic_write_replaces_only_complete_output_and_cleans_temp(tmp_path):
    target = tmp_path / "transcript.txt"
    target.write_text("previous complete")
    budget = WorkloadBudget(target, WorkloadLimits(max_processing_seconds=1))
    atomic_write_text(target, "new complete", budget)
    assert target.read_text() == "new complete"
    assert not list(tmp_path.glob(".transcript.txt.*.tmp"))


def test_atomic_write_failure_keeps_previous_file_and_cleans_temp(tmp_path, monkeypatch):
    import graphify.workload_limits as module

    target = tmp_path / "transcript.txt"
    target.write_text("previous complete")
    monkeypatch.setattr(module.os, "replace", lambda *_a: (_ for _ in ()).throw(OSError("publish failed")))
    with pytest.raises(OSError, match="publish failed"):
        atomic_write_text(target, "unpublished")
    assert target.read_text() == "previous complete"
    assert not list(tmp_path.glob(".transcript.txt.*.tmp"))
