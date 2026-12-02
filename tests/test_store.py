"""Tests for app.store.JsonStore. Every test uses a temp file, never data/posted.json."""

import json
import threading

import pytest

from app.store import JsonStore, StoreError, is_done


@pytest.fixture
def store(tmp_path):
    return JsonStore(tmp_path / "posted.json")


# -- create / get ---------------------------------------------------------------


def test_missing_file_is_an_empty_store(store):
    assert not store.path.exists()
    assert store.get("abc") is None
    assert store.all_ids() == set()
    assert store.get_meta("last_post_at") is None
    assert store.get_meta("last_post_at", "never") == "never"


def test_upsert_creates_record_with_defaults(store):
    rec = store.upsert(
        "vid1", {"title": "Midnight Signal", "published": "2026-12-03T19:00:00+00:00"}
    )
    assert rec["title"] == "Midnight Signal"
    assert rec["discord"] is False
    assert rec["telegram"] is False
    assert rec["kind"] is None
    assert rec["skipped"] is None
    assert rec["first_seen"]  # set on create
    assert store.get("vid1") == rec
    assert store.all_ids() == {"vid1"}


def test_creates_missing_data_directory(tmp_path):
    s = JsonStore(tmp_path / "nested" / "dir" / "posted.json")
    s.upsert("vid1", {})
    assert s.path.exists()


def test_empty_file_and_legacy_empty_object_are_read_as_empty(store):
    store.path.write_text("", encoding="utf-8")
    assert store.all_ids() == set()
    store.path.write_text("{}\n", encoding="utf-8")
    assert store.all_ids() == set()
    store.upsert("vid1", {})
    assert store.all_ids() == {"vid1"}


# -- update flags ---------------------------------------------------------------


def test_update_flags_keeps_other_fields_and_first_seen(store):
    first = store.upsert("vid1", {"title": "T"})
    store.upsert("vid1", {"discord": True})
    rec = store.get("vid1")
    assert rec["discord"] is True
    assert rec["telegram"] is False
    assert rec["title"] == "T"
    assert rec["first_seen"] == first["first_seen"]


def test_flags_survive_a_new_store_instance(store):
    store.upsert("vid1", {"discord": True})
    store.upsert("vid1", {"telegram": True})
    again = JsonStore(store.path)
    assert again.get("vid1")["discord"] is True
    assert again.is_done("vid1")


# -- done rule ------------------------------------------------------------------


def test_done_only_when_both_flags_true(store):
    store.upsert("vid1", {})
    assert not store.is_done("vid1")
    store.upsert("vid1", {"discord": True})
    assert not store.is_done("vid1")
    store.upsert("vid1", {"telegram": True})
    assert store.is_done("vid1")


def test_skipped_counts_as_done(store):
    store.upsert("short1", {"kind": "short", "skipped": "short"})
    assert store.is_done("short1")


def test_unknown_video_is_not_done(store):
    assert not store.is_done("nope")


@pytest.mark.parametrize(
    "record, expected",
    [
        (None, False),
        ({}, False),
        ({"discord": True, "telegram": True}, True),
        ({"discord": True, "telegram": "yes"}, False),  # only real booleans count
        ({"discord": False, "telegram": False, "skipped": "video"}, True),
        ({"discord": True, "telegram": False, "skipped": None}, False),
    ],
)
def test_is_done_function(record, expected):
    assert is_done(record) is expected


# -- meta -----------------------------------------------------------------------


def test_meta_set_get_overwrite(store):
    store.set_meta("lease_expires_at", "2026-12-08T00:00:00+00:00")
    store.set_meta("recent", ["a", "b"])
    assert store.get_meta("lease_expires_at") == "2026-12-08T00:00:00+00:00"
    store.set_meta("lease_expires_at", "2026-12-13T00:00:00+00:00")
    assert store.get_meta("lease_expires_at") == "2026-12-13T00:00:00+00:00"
    assert store.get_meta("recent") == ["a", "b"]


def test_meta_and_videos_do_not_interfere(store):
    store.upsert("vid1", {"discord": True})
    store.set_meta("last_post_at", "now")
    assert store.all_ids() == {"vid1"}
    assert store.get("vid1")["discord"] is True
    data = json.loads(store.path.read_text(encoding="utf-8"))
    assert set(data) == {"videos", "meta"}


# -- safety ---------------------------------------------------------------------


def test_returned_records_are_copies(store):
    store.upsert("vid1", {"tags": ["a"]})
    rec = store.get("vid1")
    rec["discord"] = True
    rec["tags"].append("b")
    assert store.get("vid1")["discord"] is False
    assert store.get("vid1")["tags"] == ["a"]


def test_corrupt_file_raises_instead_of_resetting(store):
    store.path.write_text("{not json", encoding="utf-8")
    with pytest.raises(StoreError):
        store.get("vid1")
    with pytest.raises(StoreError):
        store.upsert("vid1", {})
    assert store.path.read_text(encoding="utf-8") == "{not json"  # untouched


def test_wrong_layout_raises(store):
    store.path.write_text('{"videos": []}', encoding="utf-8")
    with pytest.raises(StoreError):
        store.all_ids()


def test_failed_write_leaves_old_file_and_no_temp_files(store):
    store.upsert("vid1", {"discord": True})
    before = store.path.read_text(encoding="utf-8")
    with pytest.raises(TypeError):
        store.set_meta("bad", object())  # not JSON-serialisable
    assert store.path.read_text(encoding="utf-8") == before
    assert [p.name for p in store.path.parent.iterdir()] == ["posted.json"]


def test_rejects_empty_video_id(store):
    with pytest.raises(ValueError):
        store.upsert("", {})


def test_concurrent_upserts_lose_nothing(store):
    def worker(n):
        for i in range(20):
            store.upsert(f"vid{n}-{i}", {"discord": True})

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(store.all_ids()) == 100
