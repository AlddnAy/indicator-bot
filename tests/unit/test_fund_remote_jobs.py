"""Fund remote job queue unit tests."""

from pathlib import Path

from indicator_bot.infrastructure.fund.remote_jobs import FundRemoteJobRepository
from indicator_bot.infrastructure.persistence.schema import bootstrap_schema
import sqlite3


def test_enqueue_claim_complete(tmp_path: Path):
    db = tmp_path / "t.db"
    conn = sqlite3.connect(db)
    bootstrap_schema(conn)
    conn.close()

    repo = FundRemoteJobRepository(db)
    jid = repo.enqueue(
        action="place_limit",
        payload={"symbol": "DOGEUSDT", "side": "LONG", "price": 0.01, "qty": 10},
    )
    assert jid > 0
    assert repo.pending_count() == 1

    job = repo.claim_next("pc-1")
    assert job is not None
    assert job["id"] == jid
    assert job["action"] == "place_limit"
    assert job["payload"]["symbol"] == "DOGEUSDT"
    assert repo.pending_count() == 0
    assert repo.claim_next("pc-2") is None

    assert repo.complete(jid, ok=True, result={"order_id": 1})
    got = repo.get(jid)
    assert got["status"] == "done"
    assert got["result"]["order_id"] == 1
