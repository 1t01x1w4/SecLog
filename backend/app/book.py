"""Static offline volumes. Only the current page and ZIP directory stay in memory."""

from itertools import islice
from zipfile import ZIP_DEFLATED, ZipFile

PAGE_SIZE = 500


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


def volumes(template, context):
    counts = {
        "events": ("事实与时间线", context["total"]),
        "windows_rows": ("Windows 安全事件", context["windows"]),
        "gateway": ("Nginx 网关证据", context["gateway_count"]),
        "peer_rows": ("跨源候选", context["peer_count"]),
    }
    rows = {key: iter(context.pop(key)) for key in counts}
    context.update(dict.fromkeys(counts, ()))
    chapters = []
    for key, (title, count) in counts.items():
        if count:
            chapters.append(
                {
                    "key": key,
                    "title": title,
                    "count": count,
                    "pages": (count + PAGE_SIZE - 1) // PAGE_SIZE,
                }
            )
    context.update(chapters=chapters, page_size=PAGE_SIZE)
    yield "index.html", template.generate(**context, chapter=None)
    for chapter in chapters:
        key = chapter["key"]
        for page in range(1, chapter["pages"] + 1):
            part = list(islice(rows[key], PAGE_SIZE))
            if len(part) != min(PAGE_SIZE, chapter["count"] - (page - 1) * PAGE_SIZE):
                raise ValueError("Incomplete report page")
            yield (
                f"{key}-{page}.html",
                template.generate(**{**context, key: part}, chapter=chapter, page=page),
            )
        if next(rows[key], None) is not None:
            raise ValueError("Unexpected report rows")


def bundle(template, context, encode):
    sink = Sink()
    with ZipFile(sink, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
        for name, tokens in volumes(template, context):
            with archive.open(name, "w") as dest:
                for block in encode(tokens):
                    dest.write(block)
                    if sink.buffer:
                        yield sink.drain()
            yield sink.drain()
    yield sink.drain()
