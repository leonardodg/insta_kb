"""Unit tests for infra.instagram.ig_sync's pure business logic (no
instagrapi/network/Postgres required)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from infra.instagram import ig_sync

# Valores de teste pra metadados de engajamento -- nomeados pra ruff's
# PLR2004 não ler como número mágico sem explicação.
LIKES_COUNT = 42
COMMENTS_COUNT = 7
VIEWS_COUNT = 1000
DURATION_SECONDS = 12.5
VIEWS_FALLBACK_COUNT = 55


def _media(pk: int | None, **overrides: Any) -> SimpleNamespace:
    """Media duck-typed com os defaults de sempre -- `**overrides` em vez de
    um parâmetro por campo (PLR0913) pra aceitar qualquer atributo do
    `Media` real do instagrapi que um teste precise sobrescrever."""
    defaults: dict[str, Any] = {
        "media_type": 2,
        "caption_text": "",
        "username": "user",
        "code": None,
        "like_count": None,
        "comment_count": None,
        "play_count": None,
        "view_count": None,
        "video_duration": None,
        "taken_at": None,
    }
    defaults.update(overrides)
    username = defaults.pop("username")
    return SimpleNamespace(pk=pk, user=SimpleNamespace(username=username), **defaults)


def test_to_messages_maps_media_to_queue_message():
    items = [
        {
            "media": _media(1, caption_text="Receita boa\nresto"),
            "collection_name": "Receitas",
        }
    ]
    messages = ig_sync.to_messages(items)
    assert len(messages) == 1
    msg = messages[0]
    assert msg["ig_pk"] == "1"
    assert msg["media_type"] == "video"
    assert msg["title"] == "Receita boa"
    assert msg["caption"] == "Receita boa\nresto"
    assert msg["owner_username"] == "user"
    assert msg["collection_name"] == "Receitas"
    assert msg["status"] == "queued"


def test_to_messages_extracts_engagement_metadata():
    taken_at = datetime(2026, 1, 15, 10, 30, 0)
    items = [
        {
            "media": _media(
                1,
                like_count=LIKES_COUNT,
                comment_count=COMMENTS_COUNT,
                play_count=VIEWS_COUNT,
                video_duration=DURATION_SECONDS,
                taken_at=taken_at,
            ),
            "collection_name": None,
        }
    ]
    msg = ig_sync.to_messages(items)[0]
    assert msg["likes"] == LIKES_COUNT
    assert msg["comment_count"] == COMMENTS_COUNT
    assert msg["views"] == VIEWS_COUNT
    assert msg["duration_seconds"] == DURATION_SECONDS
    assert msg["published_at"] == taken_at.isoformat()


def test_to_messages_views_falls_back_to_view_count_without_play_count():
    items = [
        {"media": _media(1, view_count=VIEWS_FALLBACK_COUNT), "collection_name": None}
    ]
    msg = ig_sync.to_messages(items)[0]
    assert msg["views"] == VIEWS_FALLBACK_COUNT


def test_to_messages_engagement_metadata_defaults_to_none():
    items = [{"media": _media(1), "collection_name": None}]
    msg = ig_sync.to_messages(items)[0]
    assert msg["likes"] is None
    assert msg["comment_count"] is None
    assert msg["views"] is None
    assert msg["duration_seconds"] is None
    assert msg["published_at"] is None


def test_engagement_fields_extracts_all_metrics():
    taken_at = datetime(2026, 1, 2, 3, 4, 5)
    media = _media(
        1,
        like_count=LIKES_COUNT,
        comment_count=COMMENTS_COUNT,
        play_count=VIEWS_COUNT,
        video_duration=DURATION_SECONDS,
        taken_at=taken_at,
    )
    fields = ig_sync.engagement_fields(media)
    assert fields["likes"] == LIKES_COUNT
    assert fields["comment_count"] == COMMENTS_COUNT
    assert fields["views"] == VIEWS_COUNT
    assert fields["duration_seconds"] == DURATION_SECONDS
    assert fields["published_at"] == taken_at.isoformat()
    # `published_at_raw` é o datetime puro -- quem lê `dl` no mesmo processo
    # (media_download.default_download) não precisa reparsear a string ISO.
    assert fields["published_at_raw"] is taken_at


def test_engagement_fields_defaults_to_none():
    fields = ig_sync.engagement_fields(_media(1))
    assert fields == {
        "likes": None,
        "comment_count": None,
        "views": None,
        "duration_seconds": None,
        "published_at": None,
        "published_at_raw": None,
    }


def test_to_messages_skips_missing_pk_or_unknown_type():
    items = [
        {"media": _media(None), "collection_name": None},
        {"media": _media(2, media_type=999), "collection_name": None},
    ]
    assert ig_sync.to_messages(items) == []


def test_to_messages_no_caption_gives_none_title():
    items = [{"media": _media(5, caption_text=""), "collection_name": None}]
    msg = ig_sync.to_messages(items)[0]
    assert msg["title"] is None
    assert msg["caption"] is None


def test_dedupe_by_pk_prefers_message_with_collection_name():
    messages = [
        {"ig_pk": "1", "collection_name": None},
        {"ig_pk": "1", "collection_name": "Dev"},
    ]
    result = ig_sync.dedupe_by_pk(messages)
    assert len(result) == 1
    assert result[0]["collection_name"] == "Dev"


def test_dedupe_by_pk_preserves_order():
    messages = [{"ig_pk": "1"}, {"ig_pk": "2"}, {"ig_pk": "1"}]
    result = ig_sync.dedupe_by_pk(messages)
    assert [m["ig_pk"] for m in result] == ["1", "2"]


def test_split_new_separates_existing_from_new():
    messages = [
        {"ig_pk": "1", "collection_name": None},
        {"ig_pk": "2", "collection_name": None},
    ]
    new, skipped = ig_sync.split_new(messages, existing_pks={"1"})
    assert [m["ig_pk"] for m in new] == ["2"]
    assert skipped == 1


def test_split_new_dedupes_within_batch_before_checking_existing():
    messages = [
        {"ig_pk": "1", "collection_name": None},
        {"ig_pk": "1", "collection_name": "Dev"},
    ]
    new, skipped = ig_sync.split_new(messages, existing_pks=set())
    assert len(new) == 1
    assert new[0]["collection_name"] == "Dev"
    assert skipped == 0


def test_post_url_with_code():
    assert ig_sync.post_url(123, code="ABC123") == "https://www.instagram.com/p/ABC123/"


def test_post_url_without_code_falls_back_to_pk_on_import_error():
    # instagrapi.utils.InstagramIdCodec may not be importable/usable in a
    # pure unit test context for arbitrary pk values; the function must
    # never raise either way.
    url = ig_sync.post_url(123)
    assert url.startswith("https://www.instagram.com/p/")


def test_list_categories_none_client_returns_fallback():
    assert ig_sync.list_categories(None) == ig_sync.FALLBACK_CATEGORIES


def test_list_categories_dedupes_and_excludes_catch_all():
    class FakeClient:
        def collections(self):
            return [
                SimpleNamespace(name="All posts"),
                SimpleNamespace(name="Receitas"),
                SimpleNamespace(name="receitas"),  # dup, case-insensitive
                SimpleNamespace(name="Dev"),
            ]

    cats = ig_sync.list_categories(FakeClient())
    assert cats == ["Receitas", "Dev"]


def test_list_categories_exception_falls_back():
    class BrokenClient:
        def collections(self):
            raise RuntimeError("API down")

    assert ig_sync.list_categories(BrokenClient()) == ig_sync.FALLBACK_CATEGORIES


def test_parse_items_tolerant_skips_bad_item_keeps_others():
    def extract(raw: dict[str, Any]) -> Any:
        if raw.get("bad"):
            raise ValueError("broken item")
        return raw["pk"]

    discarded: list[dict[str, Any]] = []

    def _on_discard(raw: dict[str, Any], _exc: Exception) -> None:
        discarded.append(raw)

    items = ig_sync.parse_items_tolerant(
        [{"pk": 1}, {"bad": True, "pk": 2}, {"pk": 3}],
        extract,
        on_discard=_on_discard,
    )
    assert items == [1, 3]
    assert discarded == [{"bad": True, "pk": 2}]


def test_parse_items_tolerant_broken_on_discard_does_not_cost_the_page():
    # on_discard failing (e.g. disk full while writing the JSONL) must never
    # cost the rest of the page -- that would trade 500 posts for a log line.
    def extract(raw: dict[str, Any]) -> Any:
        if raw.get("bad"):
            raise ValueError("broken item")
        return raw["pk"]

    def _broken_on_discard(_raw: dict[str, Any], _exc: Exception) -> None:
        raise OSError("disk full")

    items = ig_sync.parse_items_tolerant(
        [{"pk": 1}, {"bad": True, "pk": 2}, {"pk": 3}],
        extract,
        on_discard=_broken_on_discard,
    )
    assert items == [1, 3]


def test_registrar_descarte_writes_jsonl(tmp_path: Path):
    destino = tmp_path / "descartados.jsonl"
    ig_sync.registrar_descarte({"pk": 7}, ValueError("boom"), caminho=str(destino))
    assert destino.exists()
    content = destino.read_text(encoding="utf-8")
    assert '"ig_pk": "7"' in content
    assert "boom" in content


def test_sync_saved_posts_publishes_and_counts():
    total_media_items = 2

    class FakeClient:
        descartados: list[Any] = []

        def saved_posts(self) -> list[Any]:
            return [_media(1), _media(2)]

    published: list[dict[str, Any]] = []
    result = ig_sync.sync_saved_posts(
        FakeClient(),
        existing_pks={"2"},
        publish_fn=published.append,
    )
    assert result["ok"] is True
    assert result["published"] == 1
    assert result["skipped_existing"] == 1
    assert result["total"] == total_media_items
    assert [m["ig_pk"] for m in published] == ["1"]


def test_sync_saved_posts_reports_discarded_count_from_client():
    # The old return shape ({ok, published, skipped_existing, total}) was
    # identical between "you have 3111 posts" and "you just lost 507" -- the
    # only signal was a smaller `total`, with nothing to compare it against.
    # `descartados` comes from the client's own counter (tolerant_client_class
    # in production; 0 for a plain client, like this fake or the legacy path).
    class FakeClientWithDiscards:
        descartados: list[Any] = [{"ig_pk": "99"}]  # already had 1 before sync

        def saved_posts(self) -> list[Any]:
            return [_media(1)]

    result = ig_sync.sync_saved_posts(
        FakeClientWithDiscards(), existing_pks=set(), publish_fn=lambda _m: None
    )
    # No new discard happened during this call (the counter doesn't grow),
    # so the delta reported must be 0, not the client's total.
    assert result["descartados"] == 0


class _FakeCollection:
    def __init__(self, cid: int, name: str, catch_all: bool = False) -> None:
        self.id = cid
        self.name = name
        self.type = "ALL_MEDIA_AUTO_COLLECTION" if catch_all else "MEDIA"


class _MultiCollectionClient:
    """The catch-all comes FIRST, the way Instagram actually returns it --
    exercises that `saved_posts_by_collection` reorders it to last."""

    descartados: list[Any] = []

    def __init__(self) -> None:
        self._cols = [
            _FakeCollection(0, "All posts", catch_all=True),
            _FakeCollection(1, "Dev"),
            _FakeCollection(2, "Receitas"),
        ]
        self._medias = {
            0: [_media(100), _media(200), _media(300)],  # every saved post
            1: [_media(100)],  # 100 belongs to Dev
            2: [_media(200)],  # 200 belongs to Receitas
        }

    def collections(self) -> list[_FakeCollection]:
        return self._cols

    def collection_medias(self, cid: int, amount: int = 0) -> list[Any]:
        return self._medias[cid]


EXPECTED_PUBLISHED = 3
EXPECTED_COLLECTIONS = 3


def test_saved_posts_by_collection_enumerates_catch_all_last():
    names = [
        name for name, _ in ig_sync.saved_posts_by_collection(_MultiCollectionClient())
    ]
    assert names[-1] is None
    assert set(names[:-1]) == {"Dev", "Receitas"}


def test_sync_saved_posts_named_collection_wins_despite_incremental_publish():
    published: list[dict[str, Any]] = []
    ig_sync.sync_saved_posts(
        _MultiCollectionClient(), existing_pks=set(), publish_fn=published.append
    )
    by_pk = {m["ig_pk"]: m["collection_name"] for m in published}
    assert by_pk["100"] == "Dev"
    assert by_pk["200"] == "Receitas"
    assert by_pk["300"] is None  # only ever seen in the catch-all
    assert len(published) == EXPECTED_PUBLISHED  # not 5: dedup across collections


def test_sync_saved_posts_progress_fn_reports_one_event_per_collection():
    events: list[dict[str, Any]] = []
    ig_sync.sync_saved_posts(
        _MultiCollectionClient(),
        existing_pks=set(),
        publish_fn=lambda _m: None,
        progress_fn=events.append,
    )
    assert len(events) == EXPECTED_COLLECTIONS
    assert all("published_total" in e for e in events)
    assert events[-1]["published_total"] == EXPECTED_PUBLISHED


def test_sync_saved_posts_reprocessar_ignores_existing_pks():
    published: list[dict[str, Any]] = []
    result = ig_sync.sync_saved_posts(
        _MultiCollectionClient(),
        existing_pks={"100", "200", "300"},
        publish_fn=published.append,
        reprocessar=True,
    )
    assert result["published"] == EXPECTED_PUBLISHED
    assert len(published) == EXPECTED_PUBLISHED
