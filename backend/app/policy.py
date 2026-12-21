"""Append-only settings. Historical alerts retain their original version."""

from .detection import RULES, VERSION


def policies(db):
    rows = db.rows("""SELECT * FROM rule_versions WHERE id IN
        (SELECT max(id) FROM rule_versions GROUP BY rule) ORDER BY rule""")
    return {r["rule"]: r for r in rows}


def revision(base, settings):
    versions = [r["id"] for r in settings.values() if r["version"] != VERSION]
    return f"{base}/rules-{max(versions)}" if versions else base


def describe_rule(db, row, cache=None):
    """Resolve the settings that applied to this alert, including retired versions."""
    rule, version = row["rule"], row["version"]
    title, template, _ = RULES[rule]
    if cache is None:
        cache = {}
    key = (rule, version)
    if key not in cache:
        settings = (
            row
            if "threshold" in row
            else db.one(
                "SELECT minutes,threshold FROM rule_versions WHERE rule=? AND version=?",
                rule,
                version,
            )
        )
        cache[key] = template.format(**settings)
    return dict(**row, title=title, hint=cache[key])
