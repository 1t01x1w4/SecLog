"""Search is scoped before counting, locating, hydrating or returning a cursor."""

import json

import pytest
from test_timeline import create_case, sample

from app import history
from app.cases import history_counts
from app.db import transaction

URL = "/api/cases/1/history/entries"


@pytest.fixture
def notes(client):
    create_case(client, sample(110))
    with transaction(client.app.state.engine, True) as db:
        db.insert_many(
            "case_entries",
            "case_id,kind,author,recorded_at,content,event_id",
            (
                (
                    1,
                    "笔记" if i % 2 else "结论",
                    "甲" if i <= 50 else "乙",
                    f"2026-12-{1 + i // 50:02}T23:59:59+00:00",
                    f"Alpha%_{i}",
                    i if i % 2 else None,
                )
                for i in range(1, 101)
            ),
        )
        db.run("DELETE FROM case_entries WHERE id=20")
        db.run("""INSERT INTO cases(title,owner,source,created_at)
                VALUES('other','operator','demo','now')""")
        db.run("""INSERT INTO case_entries(case_id,kind,author,recorded_at,content,event_id)
            VALUES(2,'笔记','甲','2026-12-01T10:00:00+00:00','Alpha%_only_other_case',1)""")
    return client


def test_upgrade_backfills_existing_tasks_and_counts(tmp_path):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine

    from app.db import database
    from app.ledger import Ledger
    from app.main import ROOT

    config = Config()
    config.set_main_option("script_location", str(ROOT / "backend/migrations"))
    engine = create_engine("sqlite:///" + (tmp_path / "seclog.db").as_posix())
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "012")
        conn.exec_driver_sql("""INSERT INTO cases(title,owner,source,created_at)
                VALUES('Old','test','demo','then')""")
        conn.exec_driver_sql(
            """INSERT INTO case_entries(case_id,kind,author,recorded_at,content,task)
                VALUES(1,'任务','test','then','旧记录',?)""",
            (json.dumps({"target": "历史目标"}),),
        )
        # Simulate an existing ledger by preparing a valid empty archive.
        Ledger(tmp_path).initialize(conn, True)
    engine.dispose()

    engine = database(tmp_path)
    try:
        with transaction(engine) as db:
            assert history_counts(db, 1)["entry_count"] == 1
            for term in ("旧", "记录", "目标", "历"):
                assert (
                    history.search_entries(db, 1, history.Search(q=term))["total"] == 1
                )
            assert (
                history.search_entries(db, 1, history.Search(q="历史目标"))["total"]
                == 1
            )
    finally:
        engine.dispose()


def test_index_matches_scan_for_literal_text_and_cursors(notes, monkeypatch):
    with transaction(notes.app.state.engine, True) as db:
        assert history.has_index(db)
        task = json.dumps({"target": '登录"核验"\\n', "owner": "值班员甲"})
        db.run(
            "UPDATE case_entries SET content=?,task=? WHERE id=2",
            ('A_百分比% OR (NEAR "X") *-🧑‍💻\x00后续内容', task),
        )
        queries = [
            history.Search(q=q)
            for q in (
                "百分比%",
                'near "x"',
                "OR (",
                "🧑‍💻",
                "后续内容",
                "百分",
                "百",
                "录",
                "登录",
                "员甲",
                "后续",
                "甲乙",
                "比%",
                "%",
                '登录"核验"',
                "值班员甲",
                "owner",
                '" "相邻',
                '") *-',
                '"""',
                "NO MATCH",
                "比% OR",
                "alpha%_",
                "\\n",
                "\x00后续",
                "Alpha%_only_other_case",
            )
        ]
        queries += [
            history.Search(q="Alpha", size=5, through=90, kind="笔记", **args)
            for args in ({"before": 56}, {"after": 30}, {"locate": 40})
        ]
        indexed = [history.search_entries(db, 1, q) for q in queries]
        monkeypatch.setattr(history, "has_index", lambda db: False)
        assert indexed == [history.search_entries(db, 1, q) for q in queries]


def test_short_han_postings_are_case_scoped_and_match_page_scans(notes, monkeypatch):
    with transaction(notes.app.state.engine, True) as db:
        db.run("UPDATE case_entries SET content='响应𠀀' WHERE id%3=0")
        db.run("UPDATE case_entries SET content='响应𠀀' WHERE case_id=2")
        db.run(
            "UPDATE case_entries SET content='响', task=? WHERE id=5",
            (json.dumps({"target": "应", "owner": "人"}),),
        )
        assert (
            db.run("""SELECT count(*) FROM entry_han
            WHERE entry_han MATCH '1x响应'""").scalar()
            == 33
        )
        assert (
            db.run("""SELECT count(*) FROM entry_han
            WHERE entry_han MATCH '2x响应'""").scalar()
            == 1
        )
        for term in ("应", "响应", "𠀀", "应𠀀"):
            search = history.Search(q=term)
            assert "entry_han" in history.conditions(db, 1, "demo", search).table
            for cursor in ({"before": 65}, {"after": 48}, {"locate": 21}):
                query = history.Search(
                    q=term, size=4, through=93, kind="结论", **cursor
                )
                actual = history.search_entries(db, 1, query)
                with monkeypatch.context() as patch:
                    patch.setattr(history, "has_index", lambda db: False)
                    assert actual == history.search_entries(db, 1, query)
        assert history.search_entries(db, 1, history.Search(q="应人"))["total"] == 0


def test_frequent_short_terms_count_each_matching_note_once(notes, monkeypatch):
    with transaction(notes.app.state.engine, True) as db:
        db.run("UPDATE case_entries SET content='核对核对' WHERE case_id IN (1,2)")
        for term in ("核", "核对"):
            for args in ({}, {"locate": 45}, {"kind": "笔记"}, {"through": 73}):
                query = history.Search(q=term, **args)
                selection = history.conditions(db, 1, "demo", query)
                assert bool(selection.exact_posting) == (
                    "kind" not in args and "through" not in args
                )
                actual = history.search_entries(db, 1, query)
                with monkeypatch.context() as patch:
                    patch.setattr(history, "has_index", lambda db: False)
                    assert actual == history.search_entries(db, 1, query)


def test_dense_term_switches_to_exact_case_scan(notes):
    with transaction(notes.app.state.engine) as db:
        assert history.dense_term(db, 1, "alpha")
        assert not history.dense_term(db, 1, "alpha%_10")
        assert not history.dense_term(db, 2, "alpha")
        page = history.search_entries(db, 1, history.Search(q="Alpha"))
        assert page["total"] == 99
        older = history.search_entries(
            db,
            1,
            history.Search(
                q="Alpha", before=page["next_before"], through=page["through"]
            ),
        )
        assert older["items"][-1]["id"] == page["items"][0]["id"] - 1


@pytest.mark.parametrize("term", ["次", "一次", "一次性"])
def test_index_and_counts_follow_moves_deletes_and_rollback(notes, term):
    engine = notes.app.state.engine
    query = history.Search(q=term)
    with transaction(engine, True) as db:
        db.run("UPDATE case_entries SET content='一次性记录' WHERE id=2")
        assert history.search_entries(db, 1, query)["total"] == 1
        db.run("UPDATE case_entries SET case_id=2 WHERE id=2")
        assert history.search_entries(db, 1, query)["total"] == 0
        assert history.search_entries(db, 2, query)["total"] == 1
        assert history_counts(db, 2)["entry_count"] == 2
    with pytest.raises(RuntimeError), transaction(engine, True) as db:
        db.run("DELETE FROM case_entries WHERE id=2")
        assert history.search_entries(db, 2, query)["total"] == 0
        assert history_counts(db, 2)["entry_count"] == 1
        raise RuntimeError("rollback")
    with transaction(engine) as db:
        assert history.search_entries(db, 2, query)["total"] == 1
        assert history_counts(db, 2)["entry_count"] == 2


def test_intersection_literals_tasks_and_utc_dates(notes):
    c = notes
    filters = {
        "kind": "笔记",
        "author": "甲",
        "q": "ALPHA%_",
        "cited": "true",
        "start": "2026-12-01",
        "end": "2026-12-01",
    }
    result = c.get(URL, params=filters).json()
    assert result["total"] == 24 and result["items"][-1]["content"] == "Alpha%_49"
    assert c.get(URL, params={"q": "alpha_X"}).json()["total"] == 0
    assert c.get(URL, params={"kind": "结论", "cited": "false"}).json()["total"] == 50
    filters["source_event_id"] = "E00109"
    one = c.get(URL, params=filters).json()
    assert one["total"] == 1 and one["items"][0]["event_id"] == 1
    body = {
        "author": "Test",
        "kind": "任务",
        "content": "review",
        "task": {"owner": "test-user", "target": "核对记录", "approval": "待批准"},
    }
    c.post("/api/cases/1/entries", json=body).raise_for_status()
    match = c.get(URL, params={"q": "TEST-USER"}).json()
    assert match["total"] == 1 and match["items"][0]["task"]["target"] == "核对记录"
    assert c.get(URL, params={"q": "approval"}).json()["total"] == 0


def test_locate_respects_filters_holes_and_frozen_history(notes):
    c = notes

    def query(**args):
        return (
            c.get(URL, params={"kind": "笔记", "size": 7, **args})
            .raise_for_status()
            .json()
        )

    expected = [n for n in range(100, 0, -2) if n != 20]
    page = query(locate=52)
    assert page["total"] == len(expected)
    start = expected.index(52) // 7 * 7
    assert page["page"] == start // 7 + 1

    def ids(data):
        return [r["id"] for r in reversed(data["items"])]

    assert ids(page) == expected[start : start + 7]
    c.post(
        "/api/cases/1/entries", json={"author": "a", "kind": "笔记", "content": "late"}
    ).raise_for_status()
    all_ids = ids(page)
    for direction in ("before", "after"):
        result = page
        while key := result[f"next_{direction}"]:
            result = query(through=page["through"], **{direction: key})
            assert len(result["items"]) <= 7
            if direction == "before":
                all_ids.extend(ids(result))
            else:
                all_ids = ids(result) + all_ids
    assert all_ids == expected
    assert query()["total"] == len(expected) + 1
    assert c.get(URL, params={"locate": 52, "kind": "结论"}).status_code == 404
    assert c.get(URL, params={"locate": 102}).status_code == 404
    assert c.get(URL, params={"q": "only_other_case"}).json()["total"] == 0


def test_reverse_cursor_only_when_matching_rows_exist(notes):
    for boundary, key in (
        ({"before": 102}, "next_after"),
        ({"after": 1}, "next_before"),
    ):
        result = notes.get(URL, params={**boundary, "kind": "笔记", "size": 3}).json()
        assert len(result["items"]) == 3 and result[key] is None


def test_citation_opens_exact_page_within_case(notes):
    url = "/api/cases/1/entries/{}/timeline?size=25"
    ref = notes.get(url.format(2)).json()
    assert ref["focus_id"] == 1 and ref["event_page"] == 5
    assert ref["events"][-1]["source_event_id"] == "E00109"
    for eid in (3, 20, 102):
        assert notes.get(url.format(eid)).status_code == 404


@pytest.mark.parametrize(
    "bad",
    [
        {"after": -1},
        {"locate": 0},
        {"locate": 5, "before": 7},
        {"before": 12, "after": 3},
        {"q": "a" * 121},
        {"kind": "X"},
        {"start": "2026-12-31", "end": "2026-12-01"},
        {"end": "2026-13-05"},
        {"through": 2**63},
    ],
)
def test_invalid_search_is_rejected(client, bad):
    assert client.get(URL, params=bad).status_code == 422
