"""Check the compact index and every offline link without a browser or network."""

import re
from io import BytesIO
from threading import Event
from zipfile import ZipFile

import pytest
from test_timeline import create_case, sample

from app import book, reports, spool
from app.db import transaction
from case_benchmark import seed_history


@pytest.mark.parametrize("ext", ["zip", "html", "md"])
def test_download_releases_snapshot_before_sending_and_closes_spool(
    client, monkeypatch, ext
):
    create_case(client, sample(5))
    engine = client.app.state.engine
    prepare = reports.prepare_download
    files = []

    def observe(file, blocks):
        stream = prepare(file, blocks)
        files.append(file)

        def read():
            assert engine.pool.checkedout() == 0
            yield from stream

        return read()

    monkeypatch.setattr(reports, "SPOOL_LIMIT", 1)
    monkeypatch.setattr(reports, "prepare_download", observe)
    result = client.get(f"/api/cases/1/report.{ext}").raise_for_status()
    assert result.content and files[0].closed


def test_failed_render_closes_spool(client, monkeypatch):
    create_case(client, sample(5))
    files = []

    def fail(file, data):
        files.append(file)
        raise OSError("temporary disk full")

    monkeypatch.setattr(spool.SpooledTemporaryFile, "write", fail)
    with pytest.raises(OSError, match="temporary disk full"):
        client.get("/api/cases/1/report.zip")
    assert files[0].closed


@pytest.mark.parametrize("ext", ["zip", "html", "md"])
def test_overview_reaches_http_before_redaction(client, monkeypatch, ext):
    create_case(client, sample(5))
    first = Event()
    sent = []
    summarize = reports.summarize
    stream_response = reports.StreamingResponse.stream_response

    def pause(*args):
        assert first.wait(5), "no body until after the full redaction pass"
        return summarize(*args)

    async def capture(response, send):
        async def observe(message):
            await send(message)
            if message.get("body") and not sent:
                sent.append(message["body"])
                first.set()

        await stream_response(response, observe)

    monkeypatch.setattr(reports, "EARLY_ROWS", 5)
    monkeypatch.setattr(reports, "SPOOL_LIMIT", 1)
    monkeypatch.setattr(reports, "summarize", pause)
    monkeypatch.setattr(reports.StreamingResponse, "stream_response", capture)
    response = client.get(f"/api/cases/1/report.{ext}").raise_for_status()
    assert "IR-001 共 5 条主事件".encode() in sent[0]
    assert b"OBJ-4201" not in sent[0] and b"bench-user" not in response.content
    if ext == "zip":
        with ZipFile(BytesIO(response.content)) as archive:
            assert archive.namelist()[0] == "overview.txt"
            assert "1 条调查记录" in archive.read("overview.txt").decode()
            assert archive.testzip() is None
            assert b"E00004" in archive.read("events-1.html")
    else:
        assert "E00004" in response.text
        assert response.text.count("<!doctype html>") == (1 if ext == "html" else 0)


def test_history_pagination_and_links(client, monkeypatch):
    c = client
    create_case(c, sample(501))
    with transaction(c.app.state.engine, True) as db:
        seed_history(db, 500)
        db.run(
            "UPDATE case_entries SET content=? WHERE id=501",
            ("<script> bench-user 192.0.2.10 obj-100",),
        )
    # Small directory size exercises the second level with just two pages.
    monkeypatch.setattr(book, "DIRECTORY_SIZE", 1)

    def reject_materialization(*args):
        pytest.fail("paged exports must not fetch the entire case history")

    monkeypatch.setattr(reports, "case_info", reject_materialization)
    url = "/api/cases/1/report."
    preview = c.get(url + "md?preview=true").text
    assert "501 条告警" in preview and "501 条调查记录" in preview
    result = c.get(url + "zip")
    assert result.is_success
    with ZipFile(BytesIO(result.content)) as z:
        pages = {p: z.read(p).decode() for p in z.namelist()}
    assert len(pages) == 13
    index = pages["index.html"]
    assert "Note-" not in index and "触发事件" not in index
    for name, html in pages.items():
        for url in re.findall(r'href="([^"]+)"', html):
            filename, _, anchor = url.partition("#")
            target = pages[filename or name]
            if anchor:
                assert f'id="{anchor}"' in target
        assert all(
            s not in html for s in ("bench-user", "192.0.2.10", "obj-100", "<script>")
        )
    for key in ("alerts", "entries", "events"):
        assert f"{key}-index-2.html" in index
        assert f"{key}-2.html" in pages[f"{key}-index-2.html"]
        assert "下一组" in pages[f"{key}-index-1.html"]
        assert "上一组" in pages[f"{key}-index-2.html"]
        assert "下一页" not in pages[f"{key}-2.html"]
        assert "上一页" in pages[f"{key}-2.html"]
    assert pages["alerts-1.html"].count("触发事件") == 500
    assert "重算前快照" in pages["alerts-2.html"]
    assert pages["entries-1.html"].count('class="entry"') == 500
    assert (
        "&lt;script&gt;" in pages["entries-2.html"]
        and "#501" in pages["entries-2.html"]
    )
    assert "report.zip" in c.get("/api/audit").text


def test_task_in_last_page_and_small_event_preview(client, monkeypatch):
    create_case(client, sample(5))
    monkeypatch.setattr(book, "PAGE_SIZE", 2)
    with transaction(client.app.state.engine, True) as db:
        db.insert_many(
            "case_entries",
            "case_id,kind,author,recorded_at,content",
            ((1, "笔记", "Test", "now", f"note-{i}") for i in range(51)),
        )
    body = {
        "author": "Test",
        "kind": "任务",
        "content": "review",
        "task": {
            "target": "check",
            "owner": "A",
            "approval": "已批准",
            "executed_at": "2026-01-01T00:00:00Z",
            "result": "confirmed",
            "verification": "reviewed",
        },
    }
    client.post("/api/cases/1/entries", json=body).raise_for_status()
    assert "53 条调查记录" in client.get("/api/cases/1/report.md?preview=true").text
    with ZipFile(BytesIO(client.get("/api/cases/1/report.zip").content)) as z:
        assert "alerts-1.html" not in z.namelist()
        page = z.read("entries-27.html").decode()
        assert (
            "confirmed" in page and "reviewed" in page and "已执行措施（模拟）" in page
        )
