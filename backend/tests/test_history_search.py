"""Search is scoped before counting, locating, hydrating or returning a cursor."""

import pytest
from test_timeline import create_case, sample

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
