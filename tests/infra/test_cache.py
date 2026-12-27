"""Tests for infra.cache.DiskCache."""

from __future__ import annotations

import time

import pytest

from infra.cache import CacheStats, DiskCache


@pytest.fixture
def cache(tmp_path):
    return DiskCache(tmp_path, "ns", ttl_seconds=60)


def test_set_and_get_roundtrip(cache):
    cache.set("k", {"a": 1})
    assert cache.get("k") == {"a": 1}


def test_get_missing_returns_none(cache):
    assert cache.get("nonexistent") is None


def test_get_expired_returns_none(cache, mocker):
    cache.set("k", 1)
    mocker.patch(
        "infra.cache.time.time",
        return_value=time.time() + 61,
    )
    assert cache.get("k") is None
    assert not cache._path("k").exists()


def test_ttl_none_never_expires(tmp_path, mocker):
    cache = DiskCache(tmp_path, "ns", ttl_seconds=None)
    cache.set("k", 1)
    mocker.patch("infra.cache.time.time", return_value=10**10)
    assert cache.get("k") == 1


def test_ttl_zero_disables_cache(tmp_path):
    cache = DiskCache(tmp_path, "ns", ttl_seconds=0)
    cache.set("k", 1)
    assert cache.get("k") is None
    assert not cache._path("k").exists()
    assert cache.disabled is True


def test_corrupted_json_returns_none(cache):
    path = cache._path("k")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json", encoding="utf-8")
    assert cache.get("k") is None
    assert not path.exists()


def test_atomic_write_cleans_tmp_on_failure(cache, mocker):
    mocker.patch(
        "infra.cache.os.replace",
        side_effect=OSError("disk full"),
    )
    with pytest.raises(OSError):
        cache.set("k", 1)
    assert list(cache._dir.glob("*.tmp")) == []


def test_invalidate_removes_file(cache):
    cache.set("k", 1)
    cache.invalidate("k")
    assert cache.get("k") is None
    assert not cache._path("k").exists()


def test_cleanup_removes_old_files(cache, mocker):
    cache.set("a", 1)
    cache.set("b", 2)
    mocker.patch(
        "infra.cache.time.time", return_value=2_000_000_000.0
    )
    cache.cleanup(max_age_days=30)
    assert not cache._path("a").exists()
    assert not cache._path("b").exists()


def test_cleanup_keeps_recent_files(cache):
    cache.set("a", 1)
    cache.cleanup(max_age_days=30)
    assert cache._path("a").exists()


def test_key_sanitization(tmp_path):
    cache = DiskCache(tmp_path, "ns")
    cache.set("../evil", 1)
    path = cache._path("../evil")
    assert path.parent == tmp_path / "ns"
    # Unsafe chars (incl. path separators) are percent-encoded, so the
    # key can never traverse outside the namespace directory.
    assert "/" not in path.name and "\\" not in path.name
    assert "%" in path.name


def test_key_distinctness(tmp_path):
    cache = DiskCache(tmp_path, "ns")
    # Previously both collapsed to "a_b"; percent-encoding keeps them apart.
    assert cache._path("a/b") != cache._path("a_b")


def test_namespace_isolation(tmp_path):
    first = DiskCache(tmp_path, "one")
    second = DiskCache(tmp_path, "two")
    first.set("k", 1)
    assert second.get("k") is None


def test_cache_stats_records_outcomes():
    stats = CacheStats()
    stats.record("albums", "l1")
    stats.record("albums", "l1")
    stats.record("albums", "l2")
    stats.record("albums", "miss")
    stats.record("catalog", "miss")

    assert stats.snapshot() == {
        "albums": {"l1": 2, "l2": 1, "miss": 1},
        "catalog": {"l1": 0, "l2": 0, "miss": 1},
    }


def test_cache_stats_totals_hit_rate():
    stats = CacheStats()
    stats.record("a", "l1")
    stats.record("a", "l2")
    stats.record("a", "miss")

    totals = stats.totals()

    assert totals["l1"] == 1.0
    assert totals["l2"] == 1.0
    assert totals["miss"] == 1.0
    assert totals["hit_rate"] == pytest.approx(2 / 3)


def test_cache_stats_rejects_unknown_outcome():
    stats = CacheStats()

    with pytest.raises(ValueError, match="unknown cache outcome"):
        stats.record("a", "bogus")


def test_get_read_oserror_keeps_file(cache, mocker):
    cache.set("k", 1)
    path = cache._path("k")
    mocker.patch(
        "pathlib.Path.read_text",
        side_effect=PermissionError("locked"),
    )

    assert cache.get("k") is None
    assert path.exists()


def test_cleanup_derives_cutoff_from_ttl(cache, mocker):
    cache.set("a", 1)
    mocker.patch(
        "infra.cache.time.time",
        return_value=time.time() + 120,
    )

    cache.cleanup()

    assert not cache._path("a").exists()


def test_cleanup_keeps_fresh_entry_with_ttl(cache):
    cache.set("a", 1)

    cache.cleanup()

    assert cache._path("a").exists()


def test_cleanup_skips_never_expiring_cache(tmp_path, mocker):
    cache = DiskCache(tmp_path, "ns", ttl_seconds=None)
    cache.set("a", 1)
    mocker.patch(
        "infra.cache.time.time",
        return_value=time.time() + 400 * 86400,
    )
    cache.cleanup()
    assert cache._path("a").exists()


def test_cleanup_skips_disabled_cache(tmp_path):
    cache = DiskCache(tmp_path, "ns", ttl_seconds=0)
    path = cache._path("a")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"ts": 0, "value": 1}', encoding="utf-8")
    cache.cleanup()
    assert path.exists()


def test_cleanup_explicit_cutoff_still_applies(tmp_path, mocker):
    cache = DiskCache(tmp_path, "ns", ttl_seconds=None)
    cache.set("a", 1)
    mocker.patch(
        "infra.cache.time.time",
        return_value=time.time() + 40 * 86400,
    )
    cache.cleanup(max_age_days=30)
    assert not cache._path("a").exists()


def test_cleanup_read_oserror_keeps_file(cache, mocker):
    cache.set("a", 1)
    path = cache._path("a")
    mocker.patch(
        "pathlib.Path.read_text",
        side_effect=PermissionError("locked"),
    )

    cache.cleanup(max_age_days=30)

    assert path.exists()
