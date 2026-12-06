"""Release work queue: one file per item, data/pending/<report>__<ref>.json.

The collector Action adds items and the macro-release routine removes them,
often minutes apart on different machines. With a single data/pending.json
both edited the same JSON array, so a rebase could conflict and drop an item.
One file per item means an add and a remove never touch the same file.

A legacy data/pending.json is migrated into the folder the first time the
queue is read, then removed.
"""
from collectors import common as C


def _dir():
    return C.DATA / "pending"


def _legacy():
    return C.DATA / "pending.json"


def _name(report, ref):
    return f"{report}__{ref}.json"


def _migrate():
    old = C.load_json(_legacy())
    if old is None:
        return
    for it in old.get("items", []):
        p = _dir() / _name(it["report"], it["ref"])
        if not p.exists():
            C.save_json(p, it)
    _legacy().unlink()


def items():
    """Queued items, oldest detection first."""
    _migrate()
    out = [C.load_json(p) for p in _dir().glob("*.json")]
    return sorted((i for i in out if i), key=lambda i: (i.get("detected_at") or "", i["report"], i["ref"]))


def get(report, ref):
    _migrate()
    return C.load_json(_dir() / _name(report, ref))


def add(item):
    """Queue an item; False if that (report, ref) is already queued."""
    _migrate()
    p = _dir() / _name(item["report"], item["ref"])
    if p.exists():
        return False
    C.save_json(p, item)
    return True


def remove(report, ref):
    (_dir() / _name(report, ref)).unlink(missing_ok=True)
