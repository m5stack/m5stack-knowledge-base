"""Review specific post-pilot audit IDs without editing or erasing audit records."""

import argparse

from kb import traffic
from kb.db import Store, canonical, transaction


def review_ids(store, ids, *, restore=False, apply=False):
    ids = set(ids)
    if not ids or any(type(i) is not int or i <= 0 for i in ids):
        raise ValueError("Expected positive audit IDs")
    with store.connect() as db, transaction(db):
        review = traffic._review(db)
        current = set(review.get("ids", []))
        actors = set(review.get("test_actors", [])) | {"anonymous", "local"}
        found = {
            r["id"]
            for r in db.execute(
                "SELECT id,actor,action FROM audit WHERE id IN (SELECT value FROM json_each(?))",
                (canonical(sorted(ids)),),
            )
            if r["id"] > review.get("through", 0)
            and r["actor"] not in actors
            and r["action"] in traffic.ACTIONS
        }
        if found != ids:
            raise ValueError("Not all IDs are eligible post-pilot material requests")
        updated = current - ids if restore else current | ids
        delta = len(updated) - len(current)
        if apply and delta:
            review.update(ids=sorted(updated), excluded=review.get("excluded", 0) + delta)
            db.execute(
                "INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)",
                (traffic.BASELINE, canonical(review)),
            )
        return {"applied": bool(apply and delta), "change_in_excluded": delta}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids", nargs="+", type=int)
    parser.add_argument("--restore", action="store_true")
    parser.add_argument("--apply", action="store_true")
    print(canonical(review_ids(Store.from_env(), **vars(parser.parse_args()))))
