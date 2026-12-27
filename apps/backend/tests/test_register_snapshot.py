from types import SimpleNamespace as Obj
from uuid import uuid4

from services import register_snapshot as cache


def test_unchanged_snapshot_reused_only_after_revalidation(monkeypatch):
    monkeypatch.setattr(cache, "_entries", cache.OrderedDict())
    ctx = Obj(company_id=uuid4(), branch_id=None, role=Obj(value="company_owner"), user=Obj(id=uuid4()))
    versions = ["repeatable read"] + ["1/(0,1)"] * len(cache._SOURCES)
    reads = []

    def execute(sql, params):
        reads.append(params)
        return Obj(one=lambda: tuple(versions))

    db = Obj(info={"register_snapshot": True}, execute=execute)
    ticket, body = cache.lookup(db, ctx, None)
    assert ticket and body is None
    cache.remember(ticket, b"[]")
    assert cache.lookup(db, ctx, None) == (None, b"[]")
    assert len(reads) == 2
    for index in range(1, len(versions)):
        versions[index] = None
        assert cache.lookup(db, ctx, None)[1] is None
        versions[index] = "1/(0,1)"
    for key, replacement in (("branch_id", uuid4()), ("company_id", uuid4()),
                             ("role", Obj(value="company_admin")), ("user", Obj(id=uuid4()))):
        other = Obj(**{**vars(ctx), key: replacement})
        assert cache.lookup(db, other, other.branch_id)[1] is None
    versions[0] = "read committed"
    assert cache.lookup(db, ctx, None) == (None, None)
    versions[0] = "repeatable read"
    monkeypatch.setattr(cache, "monotonic", lambda: float("inf"))
    assert cache.lookup(db, ctx, None)[1] is None
    assert not cache._entries
