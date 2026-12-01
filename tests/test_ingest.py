"""Cache freshness: a failed re-fetch falls back to the cached copy with a warning;
with no cached copy the fetch error still fails the run."""
import os
import time

import pytest
import requests

from hoops import config, ingest


@pytest.fixture()
def raw(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RAW", tmp_path)
    return tmp_path


def _stale(path, body=b"cached"):
    path.write_bytes(body)
    old = time.time() - (config.CACHE_MAX_AGE_H + 5) * 3600
    os.utime(path, (old, old))
    return path


def test_fresh_copy_skips_fetch(raw, monkeypatch):
    p = raw / "f.json"
    p.write_bytes(b"cached")
    monkeypatch.setattr(ingest, "_get", lambda url: pytest.fail("should not fetch"))
    assert ingest.fetch("https://example.invalid/f", "f.json") == p


def test_stale_copy_refreshed_when_fetch_works(raw, monkeypatch):
    p = _stale(raw / "f.json")
    monkeypatch.setattr(ingest, "_get", lambda url: b"fresh")
    assert ingest.fetch("https://example.invalid/f", "f.json") == p
    assert p.read_bytes() == b"fresh"


def test_stale_copy_used_with_warning_when_fetch_fails(raw, monkeypatch, capsys):
    p = _stale(raw / "f.json")

    def boom(url):
        raise requests.ConnectionError("blocked")

    monkeypatch.setattr(ingest, "_get", boom)
    assert ingest.fetch("https://example.invalid/f", "f.json") == p
    assert p.read_bytes() == b"cached"
    assert "WARNING" in capsys.readouterr().err


def test_missing_copy_still_raises_when_fetch_fails(raw, monkeypatch):
    def boom(url):
        raise requests.ConnectionError("blocked")

    monkeypatch.setattr(ingest, "_get", boom)
    with pytest.raises(requests.ConnectionError):
        ingest.fetch("https://example.invalid/f", "f.json")


def test_no_refresh_uses_any_copy(raw, monkeypatch):
    p = _stale(raw / "f.json")
    monkeypatch.setattr(ingest, "_get", lambda url: pytest.fail("should not fetch"))
    assert ingest.fetch("https://example.invalid/f", "f.json", refresh=False) == p
