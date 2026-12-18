import hashlib
from io import BytesIO

import pytest

from app.batches import import_file
from app.db import database, transaction
from app.ingest import MAX_SIZE
from app.main import ROOT
from app.streaming import lines

EX = ROOT / "examples"


def test_physical_lines_are_bounded():
    class Reader(BytesIO):
        def readline(self, size=-1):
            assert 0 < size <= 65536
            return super().readline(size)

    data = Reader(b"x" * 300000 + b"\nnext\nend")
    rows = lines(data, 2)
    assert len(next(rows)) == 16385
    assert next(rows) == b"next\n"
    with pytest.raises(ValueError):
        next(rows)


def test_large_local_file_preserves_provenance(tmp_path):
    header, first, *_ = (EX / "gateway-audit.csv").read_bytes().splitlines()
    path = tmp_path / "source.txt"
    with path.open("wb") as f:
        f.write(header + b"\n")
        for _ in range(MAX_SIZE // 65536 + 1):
            f.write(b"x" * 65536)
        f.write(b"\n" + first + b"\n")
    engine = database(tmp_path)
    try:
        with path.open("rb") as f, pytest.raises(ValueError, match="20 MiB"):
            import_file(engine, tmp_path, f, "demo", "UTC")
        with path.open("rb") as f:
            result = import_file(engine, tmp_path, f, "demo", "UTC", large=True)
        assert result["added"] == result["rejected"] == 1
        with path.open("rb") as f:
            assert result["sha256"] == hashlib.file_digest(f, "sha256").hexdigest()
        with transaction(engine) as db:
            assert (
                db.run("SELECT row_no FROM import_rows WHERE status='added'").scalar()
                == 3
            )
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "name,kind", [("linked-ssh.txt", "linux"), ("nginx-demo.jsonl", "nginx")]
)
def test_occurrences_span_blocks(tmp_path, name, kind):
    engine = database(tmp_path)
    data = ((EX / name).read_bytes().splitlines()[0] + b"\n") * 501
    try:
        first = import_file(
            engine, tmp_path, BytesIO(data), "demo", "UTC", kind, large=True
        )
        repeat = import_file(engine, tmp_path, BytesIO(data), "demo", "UTC", kind)
        assert first["added"] == repeat["duplicates"] == 501
    finally:
        engine.dispose()
