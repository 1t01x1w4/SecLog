"""Short literal Han terms for the contentless FTS5 index (schema 014)."""

import re

# Keep these ranges and the token format stable. Any change requires a rebuild.
_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]+")


def short_han(text):
    return len(text) in (1, 2) and _RUN.fullmatch(text) is not None


def han_terms(case_id, text):
    # FTS5's ASCII tokenizer keeps each space-delimited Han token intact.
    # Prefix every posting with the case, avoiding a second long posting list.
    # JSON quoting in entry_text keeps separate task values in separate runs.
    terms = set()
    for run in _RUN.findall(text):
        terms.update(run)
        terms.update(run[i : i + 2] for i in range(len(run) - 1))
    return " ".join(f"{case_id}x{term}" for term in sorted(terms))
