# Calibre-Web Automated – fork of Calibre-Web
# Copyright (C) 2018-2026 Calibre-Web contributors
# Copyright (C) 2024-2026 Calibre-Web Automated contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# See CONTRIBUTORS for full list of authors.

"""Regression tests for hybrid duplicate SQL prefilter with co-authors (#3238).

When one copy of a book lists a second author (e.g. ``Shelley, Mary & Editor, Ed``)
and the other lists only the primary author (``Shelley, Mary``),
``find_duplicate_candidate_ids_sql`` took ``substr(..., 1, instr(..., '&') - 1)``
without trimming the trailing space before ``&``. SQLite grouped the two rows into
separate single-book groups and dropped both, causing hybrid scans and
``get_unresolved_duplicate_count`` to miss the duplicate pair.
"""

import ast
import importlib.util
import pathlib
import sys
from types import ModuleType, SimpleNamespace

import pytest
import unidecode
from sqlalchemy import Column, DateTime, Integer, String, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.sql.expression import true

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _isolate_sys_modules():
    """Restore sys.modules after loading cps.duplicates with lightweight stubs."""
    saved = sys.modules.copy()
    yield
    for name in list(sys.modules):
        if name not in saved:
            del sys.modules[name]
    for name, module in saved.items():
        if sys.modules.get(name) is not module:
            sys.modules[name] = module


def _install_stub(name, attrs=None):
    module = ModuleType(name)
    for key, value in (attrs or {}).items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


def _load_duplicates_with_sqlite():
    base = declarative_base()

    class Books(base):
        __tablename__ = "books"
        id = Column(Integer, primary_key=True)
        title = Column(String)
        author_sort = Column(String)
        timestamp = Column(DateTime)

    engine = create_engine("sqlite:///:memory:")
    base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    class _Logger:
        def debug(self, *args, **kwargs):
            return None

        def info(self, *args, **kwargs):
            return None

        def warning(self, *args, **kwargs):
            return None

        def error(self, *args, **kwargs):
            return None

    class _Blueprint:
        def __init__(self, *args, **kwargs):
            return None

        def route(self, *args, **kwargs):
            return lambda fn: fn

    _install_stub("cps")
    _install_stub("cps.db", {"Books": Books})
    _install_stub("cps.calibre_db", {"session": session})
    _install_stub("cps.logger", {"create": lambda: _Logger()})
    _install_stub("cps.ub", {"session": None, "DismissedDuplicateGroup": object()})
    _install_stub("cps.csrf", {"exempt": lambda fn: fn})
    _install_stub("cps.config")
    _install_stub("cps.constants")
    _install_stub("cps.helper")
    _install_stub("cps.user_book_data")
    _install_stub("cps.services")
    _install_stub(
        "cps.services.worker",
        {
            "WorkerThread": object,
            "STAT_FINISH_SUCCESS": 0,
            "STAT_FAIL": 1,
            "STAT_ENDED": 2,
            "STAT_CANCELLED": 3,
        },
    )
    _install_stub("cps.admin", {"admin_required": lambda fn: fn})
    _install_stub("cps.usermanagement", {"login_required_if_no_ano": lambda fn: fn})
    _install_stub("cps.render_template", {"render_title_template": lambda *a, **k: ""})
    _install_stub("cps.duplicate_notice", {"duplicate_setup_notice_file": lambda u: ""})
    _install_stub(
        "cps.cw_login",
        {
            "current_user": SimpleNamespace(
                is_authenticated=False,
                id=1,
                role_admin=lambda: False,
                role_edit=lambda: False,
            )
        },
    )
    _install_stub(
        "flask",
        {
            "Blueprint": _Blueprint,
            "jsonify": lambda *a, **k: None,
            "request": object(),
            "abort": lambda *a, **k: None,
        },
    )
    _install_stub("flask_babel", {"gettext": lambda text: text})
    cwa_db = _install_stub("cwa_db", {"CWA_DB": lambda: SimpleNamespace(cwa_settings={})})
    _install_stub("cps.cwa_db_loader", {"load_cwa_db": lambda: cwa_db})

    duplicates_path = pathlib.Path(__file__).resolve().parents[2] / "cps" / "duplicates.py"
    spec = importlib.util.spec_from_file_location("cps.duplicates", duplicates_path)
    module = importlib.util.module_from_spec(spec)
    module.__package__ = "cps"
    sys.modules["cps.duplicates"] = module
    spec.loader.exec_module(module)
    module.get_common_filters = lambda user_id=None, allow_show_global=False, **kw: true()
    return module, Books, session, engine


@pytest.fixture()
def sqlite_dup():
    module, books_cls, session, engine = _load_duplicates_with_sqlite()
    try:
        yield module, books_cls, session
    finally:
        session.close()
        engine.dispose()


def test_sql_prefilter_matches_single_and_coauthored_primary_author(sqlite_dup):
    dup, Books, session = sqlite_dup
    session.add_all([
        Books(id=1, title="Frankenstein", author_sort="Shelley, Mary"),
        Books(id=2, title="Frankenstein", author_sort="Shelley, Mary & Editor, Ed"),
        Books(id=3, title="Frankenstein", author_sort="Shelley, Percy & Editor, Ed"),
    ])
    session.commit()

    assert dup.find_duplicate_candidate_ids_sql(use_title=True, use_author=True) == {1, 2}
    assert dup.find_duplicate_candidate_ids_sql(use_title=False, use_author=True) == {1, 2}


def test_sql_prefilter_trims_extra_spaces_and_strips_author_prefix_in_title(sqlite_dup):
    dup, Books, session = sqlite_dup
    session.add_all([
        Books(id=1, title="Dune", author_sort="Herbert, Frank"),
        Books(id=2, title="Herbert, Frank, Dune", author_sort="Herbert, Frank   & Son, Brian"),
        Books(id=3, title="Dune Messiah", author_sort="Herbert, Frank & Son, Brian"),
    ])
    session.commit()

    assert dup.find_duplicate_candidate_ids_sql(use_title=True, use_author=True) == {1, 2}
    assert dup.find_duplicate_candidate_ids_sql(use_title=False, use_author=True) == {1, 2, 3}


def test_sql_prefilter_does_not_group_distinct_primary_authors(sqlite_dup):
    dup, Books, session = sqlite_dup
    session.add_all([
        Books(id=1, title="Shared Title", author_sort="Shelley, Mary & Editor, Ed"),
        Books(id=2, title="Shared Title", author_sort="Shelley, Percy & Editor, Ed"),
        Books(id=3, title="Shared Title", author_sort="Shelley, Mary&Other, Author"),
    ])
    session.commit()

    assert dup.find_duplicate_candidate_ids_sql(use_title=True, use_author=True) == {1, 3}


def _use_production_lower(session):
    """Register ``cps.db.lcase`` as SQLite's lower(), as the app does. The stubs
    above replace ``cps.db``, so the function is taken from its source."""
    source = (pathlib.Path(__file__).resolve().parents[2] / "cps" / "db.py").read_text(encoding="utf-8")
    lcase = next(node for node in ast.parse(source).body
                 if isinstance(node, ast.FunctionDef) and node.name == "lcase")
    namespace = {"unidecode": unidecode}
    exec(compile(ast.Module(body=[lcase], type_ignores=[]), "cps/db.py", "exec"), namespace)
    session.connection().connection.driver_connection.create_function("lower", 1, namespace["lcase"])


def test_sql_prefilter_matches_titles_differing_only_in_punctuation(sqlite_dup):
    """The prefilter must keep the pairs the Python step groups, so its title
    key has to fold punctuation and accents the same way."""
    dup, Books, session = sqlite_dup
    _use_production_lower(session)
    session.add_all([
        Books(id=1, title="The Book!", author_sort="Doe, Jane"),
        Books(id=2, title="The Book", author_sort="Doe, Jane"),
        Books(id=3, title="Doe, Jane, The--Book", author_sort="Doe, Jane & Roe, Sam"),
        Books(id=4, title="Café® Stories", author_sort="Doe, Jane"),
        Books(id=5, title="Cafe Stories", author_sort="Doe, Jane"),
        Books(id=6, title="The Book: Part 1", author_sort="Doe, Jane"),
        Books(id=7, title="The Book: Part 2", author_sort="Doe, Jane"),
        Books(id=8, title="The Book", author_sort="Doe, John"),
    ])
    session.commit()

    assert dup.find_duplicate_candidate_ids_sql(use_title=True, use_author=True) == {1, 2, 3, 4, 5}
    assert dup.find_duplicate_candidate_ids_sql(use_title=True, use_author=False) == {2, 8}


def test_sql_prefilter_handles_transliterated_authors(sqlite_dup):
    """lower() turns the one-character author ``Ⅷ`` into ``viii``, so the title
    prefix has to be matched and cut on the same transliterated text. It also
    leaves a trailing space after ``日本人``."""
    dup, Books, session = sqlite_dup
    _use_production_lower(session)
    session.add_all([
        Books(id=1, title="Viii, Deep", author_sort="Ⅷ"),
        Books(id=2, title="Deep", author_sort="Ⅷ"),
        Books(id=3, title="日本語", author_sort="日本人"),
        Books(id=4, title="日本語", author_sort="日本人 & Roe, Sam"),
    ])
    session.commit()

    assert dup.find_duplicate_candidate_ids_sql(use_title=True, use_author=True) == {1, 2, 3, 4}


def test_hybrid_scan_never_groups_books_with_missing_metadata(sqlite_dup):
    """A missing title or author is not a match, not even with a book that is
    really called ``Untitled``. A title of only spaces matches ``!``, though."""
    dup, Books, session = sqlite_dup
    _use_production_lower(session)
    Books.authors = property(
        lambda book: [SimpleNamespace(name=book.author_sort)] if book.author_sort else [])
    dup.calibre_db.order_authors = lambda books: books[0].authors
    session.add_all([
        Books(id=1, title="Untitled!", author_sort="Homer"),
        Books(id=2, title="Untitled", author_sort="Homer"),
        Books(id=3, title="", author_sort="Homer"),
        Books(id=4, title=None, author_sort="Homer"),
        Books(id=5, title=" ", author_sort="Homer"),
        Books(id=6, title="!", author_sort="Homer"),
        Books(id=7, title="Iliad!", author_sort=None),
        Books(id=8, title="Iliad", author_sort=None),
    ])
    session.commit()

    candidate_ids = dup.find_duplicate_candidate_ids_sql(use_title=True, use_author=True)
    groups = dup.find_duplicate_books_python(
        True, True, False, False, False, False, include_dismissed=True, candidate_ids=candidate_ids)

    assert sorted(sorted(book.id for book in group["books"]) for group in groups) == [[1, 2], [5, 6]]


def test_sql_prefilter_ignores_writes_during_the_scan(sqlite_dup, monkeypatch):
    """Sessions share one connection, so another thread can rename both copies
    while the prefilter still reads. The pair has to survive that."""
    dup, Books, session = sqlite_dup
    session.add_all([Books(id=i, title=f"Book {i}", author_sort="Homer") for i in range(2, 2500)])
    session.add_all([Books(id=i, title="Iliad", author_sort="Homer") for i in (1, 2500)])
    session.commit()
    connection = session.connection().connection.driver_connection
    normalize = dup.normalize_text_for_duplicates

    def rename_then_normalize(*args, **kwargs):
        connection.execute("UPDATE books SET title = 'Odyssey' WHERE id IN (1, 2500)")
        return normalize(*args, **kwargs)

    monkeypatch.setattr(dup, "normalize_text_for_duplicates", rename_then_normalize)

    assert dup.find_duplicate_candidate_ids_sql(use_title=True, use_author=True) == {1, 2500}


def test_sql_prefilter_min_book_id_keeps_groups_with_a_new_book(sqlite_dup):
    dup, Books, session = sqlite_dup
    session.add_all([
        Books(id=1, title="Old", author_sort="Doe, Jane"),
        Books(id=2, title="Old", author_sort="Doe, Jane"),
        Books(id=3, title="New!", author_sort="Doe, Jane"),
        Books(id=4, title="New", author_sort="Doe, Jane"),
    ])
    session.commit()

    assert dup.find_duplicate_candidate_ids_sql(True, True, min_book_id=4) == {3, 4}
