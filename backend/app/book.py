"""Static offline volumes. Only the current page and ZIP directory stay in memory."""

from itertools import islice
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from .cases import case_alerts, case_entries, history_counts
from .transfer import CHUNK_BYTES

PAGE_SIZE = 500
DIRECTORY_SIZE = 50


class Sink:
    def __init__(self):
        self.buffer = bytearray()

    def write(self, data):
        self.buffer.extend(data)
        return len(data)

    def flush(self):
        pass

    def drain(self):
        data = bytes(self.buffer)
        self.buffer.clear()
        return data


def volumes(db, template, context):
    context["c"] = context["c"].copy()
    cid = context["c"]["id"]
    counts = {
        "events": ("事实与时间线", context["total"]),
        "windows_rows": ("Windows 安全事件", context["windows"]),
        "gateway": ("Nginx 网关证据", context["gateway_count"]),
        "peer_rows": ("跨源候选", context["peer_count"]),
    }
    streams = {key: iter(context.pop(key)) for key in counts}
    history = history_counts(db, cid)
    for key, title, count, rows in (
        ("alerts", "告警快照", history["alert_count"], case_alerts(db, cid)),
        ("entries", "调查记录", history["entry_count"], case_entries(db, cid)),
    ):
        if count <= PAGE_SIZE:
            context["c"][key] = list(rows)
        else:
            context["c"][key] = ()
            streams[key] = rows
            counts[key] = (title, count)

    context.update(dict.fromkeys(streams, ()))
    chapters = []
    for key, (title, count) in counts.items():
        if count:
            pages = (count + PAGE_SIZE - 1) // PAGE_SIZE
            chapters.append(
                {
                    "key": key,
                    "title": title,
                    "count": count,
                    "pages": pages,
                    "directories": (pages + DIRECTORY_SIZE - 1) // DIRECTORY_SIZE,
                }
            )
    context.update(
        chapters=chapters, page_size=PAGE_SIZE, directory_size=DIRECTORY_SIZE, **history
    )
    yield "index.html", template.generate(**context, chapter=None)
    for chapter in chapters:
        key = chapter["key"]
        if chapter["directories"] > 1:
            for number in range(1, chapter["directories"] + 1):
                yield (
                    f"{key}-index-{number}.html",
                    template.generate(**context, chapter=chapter, directory=number),
                )
        for page in range(1, chapter["pages"] + 1):
            part = list(islice(streams[key], PAGE_SIZE))
            if len(part) != min(PAGE_SIZE, chapter["count"] - (page - 1) * PAGE_SIZE):
                raise ValueError("Incomplete report page")
            yield (
                f"{key}-{page}.html",
                template.generate(**{**context, key: part}, chapter=chapter, page=page),
            )
        if next(streams[key], None) is not None:
            raise ValueError("Unexpected report rows")


def bundle(pages, encode, overview=None):
    sink = Sink()
    with ZipFile(sink, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
        if overview:
            archive.writestr("overview.txt", overview, compress_type=ZIP_STORED)
            yield sink.drain()
        for name, tokens in pages:
            with archive.open(name, "w") as dest:
                for block in encode(tokens):
                    dest.write(block)
                    if len(sink.buffer) >= CHUNK_BYTES:
                        yield sink.drain()
            if len(sink.buffer) >= CHUNK_BYTES:
                yield sink.drain()
    yield sink.drain()
