from io import BytesIO
from pathlib import Path

from app.detection import detect
from app.ingest import parse

ROOT = Path(__file__).resolve().parents[2]


def read(data):
    return [
        dict(row, id=i)
        for i, (_, row, _) in enumerate(parse(BytesIO(data), "Asia/Shanghai"))
        if row
    ]


def test_fixture():
    events = read((ROOT / "examples/vsec-demo.csv").read_bytes())
    assert len(events) == 18
    alerts = detect(events)
    assert [(a.rule, a.trigger["source_event_id"]) for a in alerts] == [
        ("R01", "105"),
        ("R02", "110"),
        ("R03", "301"),
    ]
    assert [[e["source_event_id"] for e in a.evidence] for a in alerts] == [
        list(map(str, range(101, 106))),
        ["107", "108", "109", "110"],
        ["301"],
    ]
    assert [e["source_event_id"] for e in alerts[0].context] == ["106"]


def test_boundary_and_rearm():
    rows = (ROOT / "examples/vsec-demo.csv").read_text().splitlines()
    rows = rows[:6]
    rows[5] = rows[5].replace("09:03:40", "09:05:00")
    assert not detect(read("\n".join(rows).encode()))
    rows.append(rows[5].replace("105,", "115,"))
    rows.extend("2" + r[1:].replace("09:0", "09:2") for r in rows[1:7].copy())
    assert len(detect(read("\n".join([rows[0], *reversed(rows[1:])]).encode()))) == 2
