"""The OpenAPI document the console's types are generated from (python -m lotse.openapi)."""

import json
from pathlib import Path

import pytest

from lotse import openapi


def test_the_document_lists_the_routes_without_the_ingress_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LOTSE_API_PREFIX", "/api")
    paths = json.loads(openapi.document())["paths"]
    assert "/v1/tenants" in paths
    assert "/v1/documents/{document_id}/chunks/{chunk_id}" in paths
    assert not any(p.startswith("/api") for p in paths)


def test_the_document_depends_on_the_code_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first = openapi.document()
    # A .env in the working directory and deployment settings change nothing.
    (tmp_path / ".env").write_text("LOTSE_API_PREFIX=/elsewhere\nLOTSE_ENV=prod\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOTSE_ENV", "prod")
    assert openapi.document() == first
    assert first.endswith("}\n")


def test_write_then_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "openapi.json"
    assert openapi.main([str(target)]) == 0
    assert target.read_text() == openapi.document()
    assert openapi.main(["--check", str(target)]) == 0

    target.write_text(target.read_text().replace('"title"', '"renamed"', 1))
    assert openapi.main(["--check", str(target)]) == 1
    assert "out of date" in capsys.readouterr().err
    assert openapi.main(["--check", str(tmp_path / "missing.json")]) == 1
