# SPDX-License-Identifier: GPL-3.0-or-later
"""Advanced search shelf filters must exclude multi-shelved books, avoid row
multiplication, and only match shelves visible to the reader."""

from inspect import unwrap
from types import SimpleNamespace

import pytest
from flask import Flask
from sqlalchemy import create_engine, true
from sqlalchemy.orm import sessionmaker

from cps import db, search, ub
from cps.api import search as search_api


pytestmark = pytest.mark.unit


@pytest.fixture
def shelf_db(babel_request_app, monkeypatch):
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS calibre")
    db.Base.metadata.create_all(engine)
    ub.Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    session.execute(db.Books.__table__.insert(), [
        {"id": 1, "title": "unshelved", "sort": "01-unshelved", "path": "", "author_sort": ""},
        {"id": 2, "title": "shelf-1-only", "sort": "02-shelf-1-only", "path": "", "author_sort": ""},
        {"id": 3, "title": "shelves-1-and-2", "sort": "03-shelves-1-and-2", "path": "", "author_sort": ""},
        {"id": 4, "title": "shelf-2-only", "sort": "04-shelf-2-only", "path": "", "author_sort": ""},
        {"id": 5, "title": "other-public-shelf", "sort": "05-other-public-shelf", "path": "", "author_sort": ""},
        {"id": 6, "title": "other-private-only", "sort": "06-other-private-only", "path": "", "author_sort": ""},
        {"id": 7, "title": "own-and-other-private", "sort": "07-own-and-other-private", "path": "", "author_sort": ""},
    ])
    session.add_all([
        ub.Shelf(id=1, name="Own A", user_id=1, is_public=0),
        ub.Shelf(id=2, name="Own B", user_id=1, is_public=0),
        ub.Shelf(id=3, name="Public Other", user_id=2, is_public=1),
        ub.Shelf(id=4, name="Private Other", user_id=2, is_public=0),
    ])
    session.flush()
    session.execute(ub.BookShelf.__table__.insert(), [
        # book 2 on shelf 1 (duplicated link row)
        {"shelf": 1, "book_id": 2, "order": 1},
        {"shelf": 1, "book_id": 2, "order": 2},
        # book 3 on shelves 1 and 2
        {"shelf": 1, "book_id": 3, "order": 3},
        {"shelf": 2, "book_id": 3, "order": 1},
        # book 4 on shelf 2
        {"shelf": 2, "book_id": 4, "order": 2},
        # book 5 on another user's public shelf
        {"shelf": 3, "book_id": 5, "order": 1},
        # book 6 on another user's private shelf only
        {"shelf": 4, "book_id": 6, "order": 1},
        # book 7 on own shelf 1 and another user's private shelf 4
        {"shelf": 1, "book_id": 7, "order": 4},
        {"shelf": 4, "book_id": 7, "order": 2},
        # NULL book_id must not poison NOT IN / NOT EXISTS
        {"shelf": 1, "book_id": None, "order": 9},
    ])
    session.commit()

    user = SimpleNamespace(
        id=1,
        name="reader",
        is_authenticated=True,
        is_anonymous=False,
        filter_language=lambda: "all",
        check_visibility=lambda *_: True,
    )
    monkeypatch.setattr(search, "current_user", user)
    monkeypatch.setattr(search_api, "current_user", user, raising=False)
    monkeypatch.setattr(db, "current_user", user)
    monkeypatch.setattr(ub, "current_user", user)
    monkeypatch.setattr(ub, "searched_ids", {})
    monkeypatch.setattr(search.calibre_db, "session", session)
    monkeypatch.setattr(search.calibre_db, "ensure_session", lambda: None)
    monkeypatch.setattr(search.calibre_db, "get_cc_columns", lambda *_, **__: [])
    monkeypatch.setattr(search.calibre_db, "common_filters", lambda *_, **__: true())
    monkeypatch.setattr(
        search.calibre_db,
        "generate_linked_query",
        lambda _rc, model: session.query(model, db.false().label("is_archived")),
    )
    monkeypatch.setattr(search.calibre_db, "order_authors", lambda rows, **_kw: rows)
    monkeypatch.setattr(search, "render_title_template", lambda _tpl, **ctx: ctx)
    monkeypatch.setattr(search.config, "config_read_column", 0, raising=False)
    monkeypatch.setattr(search_api.config, "config_books_per_page", 60, raising=False)
    monkeypatch.setattr(search_api, "_rows_to_items", lambda rows: [{"id": row.Books.id} for row in rows])
    monkeypatch.setattr(search, "_", lambda text, **kw: text % kw if kw else text)

    monkeypatch.setattr(babel_request_app, "secret_key", "test")
    try:
        yield SimpleNamespace(session=session, user=user, app=babel_request_app)
    finally:
        session.close()
        engine.dispose()


def _term(**overrides):
    term = {
        "title": "",
        "authors": "",
        "publisher": "",
        "comments": "",
        "publishstart": "",
        "publishend": "",
        "ratinghigh": "",
        "ratinglow": "",
        "read_status": "Any",
        "include_tag": [],
        "exclude_tag": [],
        "include_serie": [],
        "exclude_serie": [],
        "include_shelf": [],
        "exclude_shelf": [],
        "include_language": [],
        "exclude_language": [],
        "include_extension": [],
        "exclude_extension": [],
    }
    term.update(overrides)
    return term


def test_exclude_shelf_drops_book_also_on_another_shelf_and_keeps_unshelved(shelf_db):
    q = search.adv_search_shelf(shelf_db.session.query(db.Books), [], ["1"])
    titles = [book.title for book in q.order_by(db.Books.id).all()]
    assert titles == ["unshelved", "shelf-2-only", "other-public-shelf", "other-private-only"]


def test_include_and_exclude_shelves_together(shelf_db):
    # Include preserves OR across selected shelves; exclude overrides membership.
    q = search.adv_search_shelf(shelf_db.session.query(db.Books), ["1", "2"], ["1"])
    assert [book.title for book in q.order_by(db.Books.id).all()] == ["shelf-2-only"]

    q = search.adv_search_shelf(shelf_db.session.query(db.Books), ["1", "2"], [])
    assert [book.title for book in q.order_by(db.Books.id).all()] == [
        "shelf-1-only",
        "shelves-1-and-2",
        "shelf-2-only",
        "own-and-other-private",
    ]
    assert q.count() == 4


def test_title_search_does_not_double_count_books_on_multiple_shelves(shelf_db):
    with shelf_db.app.test_request_context():
        q, _criteria = search.build_adv_search_query(_term(title="shelves-1-and-2"))
        assert q.count() == 1
        assert [row.Books.title for row in q.all()] == ["shelves-1-and-2"]


def test_classic_pagination_and_counts_without_shelf_duplicates(shelf_db):
    with shelf_db.app.test_request_context():
        page1 = search.render_adv_search_results(
            _term(include_shelf=["1", "2"]),
            offset=0,
            limit=2,
            order=([db.Books.id.asc()], "idasc"),
        )
        page2 = search.render_adv_search_results(
            _term(include_shelf=["1", "2"]),
            offset=2,
            limit=2,
            order=([db.Books.id.asc()], "idasc"),
        )

    assert page1["result_count"] == 4
    assert page2["result_count"] == 4
    assert page1["pagination"].total_count == 4
    assert [row.Books.id for row in page1["entries"]] == [2, 3]
    assert [row.Books.id for row in page2["entries"]] == [4, 7]
    assert ub.searched_ids[1] == [2, 3, 4, 7]


def test_classic_empty_shelf_filter_pagination_counts_each_book_once(shelf_db):
    with shelf_db.app.test_request_context():
        page1 = search.render_adv_search_results(
            _term(),
            offset=0,
            limit=4,
            order=([db.Books.id.asc()], "idasc"),
        )
        page2 = search.render_adv_search_results(
            _term(),
            offset=4,
            limit=4,
            order=([db.Books.id.asc()], "idasc"),
        )

    assert page1["result_count"] == 7
    assert [row.Books.id for row in page1["entries"]] == [1, 2, 3, 4]
    assert [row.Books.id for row in page2["entries"]] == [5, 6, 7]


def test_other_users_private_shelf_cannot_include_or_exclude_books(shelf_db):
    inc = search.adv_search_shelf(shelf_db.session.query(db.Books), ["4"], [])
    assert inc.all() == []

    exc = search.adv_search_shelf(shelf_db.session.query(db.Books), [], ["4"])
    assert [book.id for book in exc.order_by(db.Books.id).all()] == [1, 2, 3, 4, 5, 6, 7]

    combined = search.adv_search_shelf(shelf_db.session.query(db.Books), ["1"], ["4"])
    assert [book.id for book in combined.order_by(db.Books.id).all()] == [2, 3, 7]


def test_other_users_public_shelf_is_searchable(shelf_db):
    inc = search.adv_search_shelf(shelf_db.session.query(db.Books), ["3"], [])
    assert [book.id for book in inc.order_by(db.Books.id).all()] == [5]

    exc = search.adv_search_shelf(shelf_db.session.query(db.Books), [], ["3"])
    assert [book.id for book in exc.order_by(db.Books.id).all()] == [1, 2, 3, 4, 6, 7]


@pytest.mark.parametrize("authenticated", [False, True], ids=["anonymous", "guest"])
def test_anonymous_reader_only_matches_public_shelves(shelf_db, authenticated):
    shelf_db.user.is_authenticated = authenticated
    shelf_db.user.is_anonymous = True

    assert search.adv_search_shelf(shelf_db.session.query(db.Books), ["1"], []).all() == []
    exc = search.adv_search_shelf(shelf_db.session.query(db.Books), [], ["1"])
    assert [book.id for book in exc.order_by(db.Books.id).all()] == [1, 2, 3, 4, 5, 6, 7]
    pub = search.adv_search_shelf(shelf_db.session.query(db.Books), ["3"], [])
    assert [book.id for book in pub.order_by(db.Books.id).all()] == [5]


def test_api_advanced_search_exclude_shelf_and_shelf_count(shelf_db):
    with shelf_db.app.test_request_context(json={
        "include_shelf": [1, 2],
        "exclude_shelf": [1],
    }):
        result = unwrap(search_api.advanced_search)().get_json()
        assert result["total"] == 1
        assert [item["id"] for item in result["items"]] == [4]

    with shelf_db.app.test_request_context(json={
        "exclude_shelf": [4],
        "shelf_count": {"operator": "at_least", "count": 1},
    }):
        result = unwrap(search_api.advanced_search)().get_json()
        assert result["total"] == 5
        assert sorted(item["id"] for item in result["items"]) == [2, 3, 4, 5, 7]

    with shelf_db.app.test_request_context(json={
        "exclude_shelf": [1],
        "select_all": True,
    }):
        result = unwrap(search_api.advanced_search)().get_json()
        assert result["total"] == 4
        assert sorted(result["ids"]) == [1, 4, 5, 6]
