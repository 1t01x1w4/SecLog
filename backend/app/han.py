"""Short literal Han terms for the contentless FTS5 index (schema 014)."""

import re
from functools import lru_cache

# Keep these ranges and the token format stable. Any change requires a rebuild.
_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]+")


def short_han(text):
    return len(text) in (1, 2) and _RUN.fullmatch(text) is not None


def tokenizer():
    # One bounded cache per SQLite connection. Varying counters, timestamps
    # and Latin task IDs do not change the Han runs. Never cache long notes.
    cached = lru_cache(maxsize=128)(_tokens)

    def han_terms(case_id, text):
        runs = tuple(_RUN.findall(text))
        if not runs:
            return ""
        if len(text) <= 128:
            return cached(case_id, runs)
        return _tokens(case_id, runs)

    return han_terms


def _tokens(case_id, runs):
    # FTS5's ASCII tokenizer keeps each space-delimited Han token intact.
    # Prefix every posting with the case, avoiding a second long posting list.
    # Separators in the triggers keep each task value in a separate run.
    terms = set()
    for run in runs:
        terms.update(run)
        terms.update(run[i : i + 2] for i in range(len(run) - 1))
    prefix = f"{case_id}x"
    return prefix + (" " + prefix).join(sorted(terms))
