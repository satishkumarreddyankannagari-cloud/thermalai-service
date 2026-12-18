"""Copy every ticket, report and asset from MySQL into OpenSearch.

Run once per environment after OpenSearch is first started, and again any time
search looks out of date. Safe to re-run: documents use stable ids
("ticket:<uuid>"), so a re-run overwrites instead of duplicating.

    python -m app.modules.search.reindex              # create index if missing, upsert all
    python -m app.modules.search.reindex --recreate   # drop and rebuild the index
    python -m app.modules.search.reindex --if-empty   # only fill an empty index (deploy pipeline)

Use --recreate after the index mapping changes (for example, an index built
before reports were added).
"""
import argparse
import logging
import sys

from sqlalchemy.orm import Session

from app.modules.search.client import SearchClient, SearchUnavailable, get_search_client
from app.modules.search.documents import ENTITY_TYPES, all_ids, build_documents, doc_id

logger = logging.getLogger(__name__)
LABELS = {"ticket": "Tickets", "report": "Reports", "asset": "Assets"}


def reindex(db: Session, client: SearchClient, recreate: bool = False,
            batch_size: int = 500, only_if_empty: bool = False) -> dict[str, dict[str, int]] | None:
    """Returns per-type stats, or None when only_if_empty skipped a filled index."""
    if recreate:
        client.delete_index()
    client.ensure_index()
    # The worker keeps a filled index current, so deploys only seed an empty one.
    if only_if_empty and not recreate and client.count() > 0:
        return None
    summary: dict[str, dict[str, int]] = {}
    for entity_type in ENTITY_TYPES:
        stats = {"indexed": 0, "removed": 0, "rejected": 0}
        for ids in all_ids(db, entity_type, batch_size):
            actions = []
            for entity_id, document in build_documents(db, entity_type, ids).items():
                key = doc_id(entity_type, entity_id)
                if document is None:
                    actions.append((key, "delete", None))
                    stats["removed"] += 1
                else:
                    actions.append((key, "index", document))
                    stats["indexed"] += 1
            failures = client.bulk(actions)
            ops = {key: op for key, op, _document in actions}
            for key, error in failures.items():
                logger.warning("Rejected %s: %s", key, error)
                stats["indexed" if ops.get(key) == "index" else "removed"] -= 1
            stats["rejected"] += len(failures)
            db.expunge_all()
        summary[entity_type] = stats
    client.refresh()
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Rebuild the ThermalAI search index from MySQL.")
    parser.add_argument("--recreate", action="store_true",
                        help="Delete the index first (use after changing the index mapping).")
    parser.add_argument("--if-empty", action="store_true",
                        help="Skip when the index already has documents (used by the deploy pipeline).")
    parser.add_argument("--batch-size", type=int, default=500)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from app.core.database import SessionLocal
    from app.modules.search.worker import load_all_models

    load_all_models()
    client = get_search_client()
    try:
        with SessionLocal() as db:
            summary = reindex(db, client, recreate=args.recreate, batch_size=max(1, args.batch_size),
                              only_if_empty=args.if_empty)
    except SearchUnavailable as exc:
        print(f"OpenSearch is not reachable: {exc}", file=sys.stderr)
        sys.exit(1)

    if summary is None:
        print(f"Search index already has {client.count()} documents; reindex skipped (--if-empty).")
        return

    print("\nSearch reindex finished")
    for entity_type, stats in summary.items():
        print(f"  {LABELS[entity_type]:<10} indexed={stats['indexed']:>6}  "
              f"removed={stats['removed']:>6}  rejected={stats['rejected']:>4}")
    print(f"  Documents in index: {client.count()}")


if __name__ == "__main__":
    main()
