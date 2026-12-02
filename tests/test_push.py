"""Tests for app.youtube.parse_push (T2.1). Fixtures are made-up ids in the
structure from YouTube's push docs; to be checked against a real push in T2.4."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.youtube import PushError, parse_push

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CHANNEL = "UCtestchannel000000000000"


def load(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_new_upload():
    push = parse_push(load("push_new_upload.xml"))
    assert push.deleted == []
    assert len(push.entries) == 1
    e = push.entries[0]
    assert e.video_id == "vidAAAAAAAA"
    assert e.channel_id == CHANNEL
    assert e.title == "Midnight Signal | AI Short Film"
    assert e.link == "https://www.youtube.com/watch?v=vidAAAAAAAA"
    assert e.published == datetime(2026, 12, 3, 19, 0, tzinfo=UTC)
    # nanoseconds trimmed to microseconds
    assert e.updated == datetime(2026, 12, 3, 19, 0, 41, 552394, tzinfo=UTC)


def test_new_upload_has_no_description_field():
    # The push carries no description (DECISIONS #12): the entry type has none,
    # so callers must look the video up in RSS.
    e = parse_push(load("push_new_upload.xml")).entries[0]
    assert not hasattr(e, "description")


def test_title_edit_looks_like_upload_with_old_published():
    e = parse_push(load("push_title_edit.xml")).entries[0]
    assert e.video_id == "songCCCCCCC"
    assert e.published == datetime(2026, 11, 20, 2, 30, tzinfo=UTC)
    assert e.updated is not None and e.published is not None
    assert e.updated > e.published
    assert e.updated.date().isoformat() == "2026-12-03"


def test_deleted_entry():
    push = parse_push(load("push_deleted.xml"))
    assert push.entries == []
    assert len(push.deleted) == 1
    d = push.deleted[0]
    assert d.video_id == "vidAAAAAAAA"
    assert d.channel_id == CHANNEL
    assert d.when == datetime(2026, 12, 3, 21, 0, tzinfo=UTC)


def test_str_body_accepted():
    push = parse_push(load("push_new_upload.xml").decode("utf-8"))
    assert push.entries[0].video_id == "vidAAAAAAAA"


def test_timezone_offset_converted_to_utc():
    body = load("push_new_upload.xml").replace(
        b"<published>2026-12-03T19:00:00+00:00</published>",
        b"<published>2026-12-04T00:30:00+05:30</published>",
    )
    e = parse_push(body).entries[0]
    assert e.published == datetime(2026, 12, 3, 19, 0, tzinfo=UTC)


def test_bad_or_missing_dates_are_none():
    body = (
        load("push_new_upload.xml")
        .replace(
            b"<published>2026-12-03T19:00:00+00:00</published>",
            b"<published>soon</published>",
        )
        .replace(
            b"<updated>2026-12-03T19:00:41.552394234+00:00</updated>\n </entry>",
            b"</entry>",
        )
    )
    e = parse_push(body).entries[0]
    assert e.published is None
    assert e.updated is None


def test_entry_without_video_id_skipped():
    body = load("push_new_upload.xml").replace(
        b"<yt:videoId>vidAAAAAAAA</yt:videoId>", b""
    )
    assert parse_push(body).entries == []


def test_missing_link_falls_back_to_watch_url():
    body = load("push_new_upload.xml").replace(
        b'<link rel="alternate" href="https://www.youtube.com/watch?v=vidAAAAAAAA"/>',
        b"",
    )
    assert (
        parse_push(body).entries[0].link
        == "https://www.youtube.com/watch?v=vidAAAAAAAA"
    )


def test_multiple_entries():
    body = load("push_new_upload.xml")
    entry = body[body.index(b"<entry>") : body.index(b"</entry>") + len(b"</entry>")]
    second = entry.replace(b"vidAAAAAAAA", b"vidZZZZZZZZ")
    body = body.replace(b"</feed>", second + b"\n</feed>")
    assert [e.video_id for e in parse_push(body).entries] == [
        "vidAAAAAAAA",
        "vidZZZZZZZZ",
    ]


def test_empty_feed_is_ok():
    push = parse_push(b'<feed xmlns="http://www.w3.org/2005/Atom"></feed>')
    assert push.entries == [] and push.deleted == []


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not xml at all",
        b"<html><body>hi</body></html>",
        b"<feed><entry>",  # truncated
        b'<rss version="2.0"><channel/></rss>',
    ],
)
def test_invalid_bodies_raise(body):
    with pytest.raises(PushError):
        parse_push(body)


def test_entity_expansion_refused():
    bomb = (
        b'<?xml version="1.0"?>'
        b'<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;">]>'
        b'<feed xmlns="http://www.w3.org/2005/Atom"><title>&lol2;</title></feed>'
    )
    with pytest.raises(PushError):
        parse_push(bomb)


def test_external_entity_refused():
    xxe = (
        b'<?xml version="1.0"?>'
        b'<!DOCTYPE feed [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
        b'<feed xmlns="http://www.w3.org/2005/Atom"><title>&x;</title></feed>'
    )
    with pytest.raises(PushError):
        parse_push(xxe)
