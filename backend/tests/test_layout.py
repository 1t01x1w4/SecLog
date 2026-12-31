"""The physical alert key and Han cache must not change visible data."""

import json

from alembic import command
from test_operations import SOURCE, upload, wait

from app import generations
from app.analysis import analyze
from app.db import database, transaction
from app.han import tokenizer
from app.history import Search, search_entries
from app.ingest import digest


def test_new_version_preserves_public_digest_and_full_replay(client, monkeypatch):
    upload(client)
    client.post("/api/analyses", json=SOURCE).raise_for_status()
    old = client.get("/api/alerts?rule=R02").json()["items"][0]
    client.post(
        "/api/rules/R02",
        json={"version": "1.0", "threshold": 2, "minutes": 7, "enabled": True},
    ).raise_for_status()
    paths = []
    partition = generations.fresh_partition

    def capture(db):
        paths.append(partition(db))
        return paths[-1]

    monkeypatch.setattr(generations, "LARGE_ALERT_HISTORY", 1)
    monkeypatch.setattr(generations, "fresh_partition", capture)
    task = client.post("/api/jobs", json=SOURCE).json()
    result = wait(client, task["id"])["result"]
    assert paths == [True]
    assert result["checkpoint_ms"] >= result["max_checkpoint_ms"] >= 0
    alert = client.get("/api/alerts?rule=R02").json()["items"][0]
    expected = digest(["1.1", "demo", "R02", alert["group_key"], alert["trigger_id"]])
    assert alert["fingerprint"] == expected
    assert (
        client.get(f"/api/alerts/{old['id']}").json()["fingerprint"]
        == old["fingerprint"]
    )
    with transaction(client.app.state.engine, True) as db:
        raw = db.one("SELECT fingerprint FROM alerts WHERE id=?", alert["id"])
        assert raw["fingerprint"].endswith(":" + expected)
        assert analyze(db, "demo", full=True)["added"] == 0
        db.run(
            "INSERT INTO publication(slot,generation,source,base) VALUES(1,?,'demo',?)",
            (task["id"], alert["id"]),
        )
        prior = db.one(
            "SELECT fingerprint FROM public_prior_alerts WHERE id=?", alert["id"]
        )
        assert prior["fingerprint"] == expected
        db.run("DELETE FROM publication")
    assert client.get("/api/alerts?rule=R02").json()["items"][0] == alert


def test_mixed_and_previously_used_ranges_keep_small_batches(client):
    with transaction(client.app.state.engine, True) as db:
        db.run("CREATE TEMP TABLE new_alerts(fingerprint TEXT)")
        key = "v0000000000000006:" + "a" * 64
        db.run("INSERT INTO new_alerts VALUES(?)", (key,))
        assert generations.fresh_partition(db)
        db.run("INSERT INTO new_alerts VALUES(?)", ("b" * 64,))
        assert not generations.fresh_partition(db)
        db.run("DELETE FROM new_alerts WHERE rowid=2")
        db.run(
            """INSERT INTO alerts(source,rule,version,group_key,start_at,end_at,
               trigger_id,triggered_at,severity,fingerprint,snapshot)
               VALUES('s','R01','1.1','g','a','b','x','t','s',?,'old')""",
            (key,),
        )
        assert not generations.fresh_partition(db)
        db.run("DROP TABLE new_alerts")


def test_upgrade_keeps_old_layout_and_deletes_legacy_postings(tmp_path, monkeypatch):
    upgrade = command.upgrade
    old_digest = digest(["1.1", "demo", "R02", "group", "event"])
    with monkeypatch.context() as patch:
        patch.setattr(command, "upgrade", lambda config, rev: upgrade(config, "014"))
        engine = database(tmp_path)
        try:
            with transaction(engine, True) as db:
                last = db.insert("""INSERT INTO rule_versions(rule,version,enabled,threshold,minutes)
                    VALUES('R02','1.1',1,3,11)""")
                db.run(
                    """INSERT INTO alerts(source,rule,version,group_key,start_at,end_at,
                       trigger_id,triggered_at,severity,fingerprint,snapshot)
                       VALUES('demo','R02','1.1','group','a','b','event','t','s',?,'old')""",
                    (old_digest,),
                )
                db.run("""INSERT INTO cases(title,owner,source,created_at)
                    VALUES('Old','test','demo','then')""")
                db.run(
                    """INSERT INTO case_entries(case_id,kind,author,recorded_at,content,task)
                    VALUES(1,'任务','u','t',?,?)""",
                    ("核对\\n记录", json.dumps({"target": "复查终端"})),
                )
        finally:
            engine.dispose()
    engine = database(tmp_path)
    try:
        with transaction(engine, True) as db:
            assert db.run("SELECT legacy_through FROM alert_layout").scalar() == last
            for table in ("alerts", "public_alerts"):
                assert (
                    db.run(f"SELECT fingerprint FROM {table}").scalar_one()
                    == old_digest
                )
            assert search_entries(db, 1, Search(q="核对"))["total"] == 1
            db.run("UPDATE case_entries SET content='new',task=NULL")
            for term in ("核", "复查", "终端", "记录"):
                assert not search_entries(db, 1, Search(q=term))["total"]
    finally:
        engine.dispose()


def test_cached_runs_stay_case_local_and_preserve_boundaries():
    terms = tokenizer()
    assert terms(1, "甲1乙") == terms(1, "甲100乙")
    assert "1x甲乙" not in terms(1, "甲1乙")
    assert "2x甲乙" in terms(2, "甲乙")
    assert "1x甲乙" in terms(1, "甲乙" * 200)
