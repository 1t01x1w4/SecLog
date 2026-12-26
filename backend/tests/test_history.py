"""Bounded workbench reads, full-case decisions and unchanged evidence."""

import pytest
from test_timeline import create_case, sample

from app.db import transaction
from app.evidence import rebuild_timeline
from case_benchmark import seed_history


def test_windows_are_independent_of_writes_and_timeline(client):
    create_case(client, sample(110))
    with transaction(client.app.state.engine, True) as db:
        seed_history(db, 109)
        # A Windows snapshot may be off the current alert page.
        db.run("UPDATE alerts SET rule='R05' WHERE id=1")
        rebuild_timeline(db, 1)
        db.run("DELETE FROM case_entries WHERE id=50")
    url = "/api/cases/1"
    case = client.get(url).json()
    assert (
        case["force_utc"] and case["entry_count"] == 109 and case["alert_count"] == 110
    )
    assert len(case["alerts"]) == len(case["entries"]) == 25
    assert "entries" not in client.get(url + "/timeline?page=2").json()
    assert len(client.get(url + "/timeline?page=3").json()["events"]) == 10
    saved = client.post(
        url + "/entries?page=2",
        json={
            "kind": "任务",
            "author": "test",
            "content": "added",
            "event_id": 1,
            "task": {"owner": "test", "target": "check", "approval": "待批准"},
        },
    ).json()
    assert saved["event_page"] == 2 and len(saved["entries"]) == 25
    assert saved["entries"][-1]["task"]["target"] == "check"
    assert saved["entries"][-1]["source_event_id"] == "E00109"
    for section in ("entries", "alerts"):
        values = [r["id"] for r in reversed(case[section])]
        cursor = values[-1]
        while cursor:
            page = client.get(
                url + f"/history/{section}?before={cursor}&size=11"
            ).json()
            assert 0 < len(page["items"]) <= 11
            values.extend(r["id"] for r in reversed(page["items"]))
            cursor = page["next_before"]
        assert values == [
            i for i in range(110, 0, -1) if section != "entries" or i != 50
        ]
    report = client.get(url + "/report.html").text
    assert "Note-1" in report and "Note-109" in report and "added" in report


@pytest.mark.parametrize(
    "query", ["before=0", "before=9223372036854775808", "size=201", "size=0"]
)
def test_history_validates_cursor(client, query):
    assert client.get("/api/cases/1/history/entries?" + query).status_code == 422


def test_close_checks_earlier_pages(client):
    create_case(client, sample(6))
    url = "/api/cases/1/"
    with transaction(client.app.state.engine, True) as db:
        db.run("UPDATE case_entries SET event_id=1 WHERE id=1")
        db.insert_many(
            "case_entries",
            "case_id,kind,author,recorded_at,content",
            ((1, "笔记" if i else "结论", "Test", "now", str(i)) for i in range(70)),
        )

    def move(status):
        return client.post(
            url + "transitions",
            json={"author": "test", "status": status, "reason": "OK"},
        )

    assert move("待复核").is_success
    assert move("已关闭").status_code == 409
    assert client.post(
        url + "entries", json={"author": "test", "kind": "复核", "content": "checked"}
    ).is_success
    assert move("已关闭").is_success
