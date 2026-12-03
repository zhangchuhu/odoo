"""Run from deploy/mercado with python -m optimization_worker.tests.acceptance.term_496."""

import base64
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from copy import deepcopy
from unittest import TestCase, main

from optimization_worker.direct_search import run_term

SOURCE = Path(
    os.environ.get(
        "SHEIN_ACCEPTANCE_SOURCE",
        Path(__file__).resolve().parents[5] / ".local/optimization-codex-worker",
    )
)
SCOPE = (
    "8f9aca26-8323-43e8-89b5-bf65655de316",
    "cc8f93ae8fb6dc2d9b43c40f4ffb9de41e84518b1909312cc93836df1871572c",
    3,
)
FILTER = " WHERE request_id=? AND plan_digest=? AND lease_epoch=?"
EXPECTED = {
    "threshold_met": {"569864230", "565881147"},
    "supplemental": {
        "283733671",
        "565218854",
        "350836106",
        "137079103",
        "579440576",
        "572767613",
    },
}


def source():
    db = sqlite3.connect(
        f"{(SOURCE / 'collector-bindings.sqlite').as_uri()}?mode=ro", uri=True
    )
    try:
        terms = [
            q
            for (q,) in db.execute(
                "SELECT query FROM card_v3_queries" + FILTER + " ORDER BY query_index",
                SCOPE,
            )
        ]
        rows = db.execute(
            "SELECT batch_index,obs_json,screenshot_sha FROM shein_direct_search_reads_v1"
            + FILTER
            + " AND query_index=0 ORDER BY batch_index",
            SCOPE,
        ).fetchall()
    finally:
        db.close()
    assert [r[0] for r in rows] == list(range(5))
    batches = []
    for _, body, sha in rows:
        raw = (SOURCE / "research-scoped-host-files" / f"{sha}.jpg").read_bytes()
        assert hashlib.sha256(raw).hexdigest() == sha
        batches.append(
            dict(
                observation=json.loads(body), screenshot=base64.b64encode(raw).decode()
            )
        )
    return terms, batches


def worker(db, terms, packet=None, fence=lambda: True):
    return run_term(
        db,
        SCOPE,
        terms[:3],
        dict(
            min_sold=500,
            min_reviews=16,
            min_rating=4.1,
            visual_limit=15,
            sales_known_target=30,
        ),
        packet,
        fence,
        lambda raw: hashlib.sha256(raw).hexdigest() + ".jpg",
        tiers=terms,
    )


def check_recovery(terms, batches, prefix, database=None):
    with sqlite3.connect(database or ":memory:") as db:
        token = worker(db, terms)["term_id"]

        def packet(start, stop, reason):
            return dict(
                term_id=token,
                first_batch=start,
                batches=batches[start:stop],
                final_count=stop,
                reason=reason,
            )

        if database:
            assert (
                db.execute("SELECT count(*) FROM card_v3_batches").fetchone()[0]
                == prefix
            )
        elif prefix:
            assert (
                worker(db, terms, packet(0, prefix, "more"))["receipt"]["confirmed"]
                == prefix
            )
        last = packet(prefix, 5, "read_failure")
        result = worker(db, terms, last)
        assert worker(db, terms, last) == result
        assert result["receipt"] == dict(term_id=token, confirmed=5, terminal=True)
        assert result["known_products"] == 8 and result["stage"] == "detail"
        cards = {
            c["product_id"]
            for (body,) in db.execute("SELECT body FROM card_v3_batches")
            for c in json.loads(body)
        }
        groups = {}
        queue = db.execute("SELECT product_id,body FROM card_v3_queue").fetchall()
        for pid, body in queue:
            groups.setdefault(json.loads(body)["tier"], set()).add(pid)
        assert len(queue) == 8 and len(cards) == 26 and groups == EXPECTED, (
            len(cards),
            groups,
        )
        return dict(
            preconfirmed=prefix,
            distinct=len(cards),
            known=result["known_products"],
            tiers={k: sorted(v) for k, v in groups.items()},
            reason=last["reason"],
        )


class Replay496(TestCase):
    def test_read_failure(self):
        terms, batches = source()
        with sqlite3.connect(":memory:") as db:
            token = worker(db, terms)["term_id"]
        for batch in batches:
            batch["observation"]["operation_id"] = token
        for prefix in (0, 4):
            print(json.dumps(check_recovery(terms, batches, prefix)))

    def test_packet_validation(self):
        terms, batches = source()
        with sqlite3.connect(":memory:") as db:
            token = worker(db, terms)["term_id"]
            for batch in batches:
                batch["observation"]["operation_id"] = token

            def packet(first, stop, reason="more"):
                return dict(
                    term_id=token,
                    first_batch=first,
                    final_count=stop,
                    batches=batches[first:stop],
                    reason=reason,
                )

            worker(db, terms, packet(0, 1))
            with self.assertRaises(ValueError):
                worker(db, terms, packet(2, 3))
            conflict = deepcopy(packet(0, 1))
            conflict["batches"][0]["observation"]["observations"][0]["title"] += (
                " changed"
            )
            with self.assertRaises(ValueError):
                worker(db, terms, conflict)
            with self.assertRaises(ValueError):
                worker(db, terms, packet(1, 2), lambda: False)
            result = worker(db, terms, packet(1, 5, "read_failure"))
            self.assertEqual(result["known_products"], 8)
            self.assertEqual(
                db.execute("SELECT count(*) FROM card_v3_queue").fetchone()[0], 8
            )
        with sqlite3.connect(":memory:") as db:
            worker(db, terms)
            empty = packet(0, 0, "read_failure")
            result = worker(db, terms, empty)
            self.assertNotEqual(result["term_id"], token)
            self.assertEqual(worker(db, terms, empty), result)
            self.assertEqual(
                db.execute("SELECT count(*) FROM card_v3_batch_evidence").fetchone()[0],
                0,
            )


if __name__ == "__main__":
    main()
