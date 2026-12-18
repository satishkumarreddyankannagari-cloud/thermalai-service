"""Background worker: copy search_outbox changes into OpenSearch.

Run:  python -m app.modules.search.worker          (loop)
      python -m app.modules.search.worker --once   (one batch, then exit)
"""
import argparse
import logging
import signal
from collections import defaultdict
from threading import Event
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.modules.search.client import SearchClient, SearchUnavailable, get_search_client
from app.modules.search.documents import ENTITY_TYPES, build_documents, dependents, doc_id
from app.modules.search.models import SearchOutbox

logger = logging.getLogger(__name__)


def sync_batch(db: Session, client: SearchClient, batch_size: int | None = None) -> int:
    """Push one batch of outbox rows to OpenSearch. Returns rows completed.

    If OpenSearch is unreachable the rows stay queued (attempts unchanged) and
    SearchUnavailable propagates. Documents OpenSearch rejects are retried up
    to SEARCH_SYNC_MAX_ATTEMPTS times, then left with their last_error.
    """
    rows = list(db.scalars(
        select(SearchOutbox)
        .where(SearchOutbox.attempts < settings.SEARCH_SYNC_MAX_ATTEMPTS)
        .order_by(SearchOutbox.id)
        .limit(batch_size or settings.SEARCH_SYNC_BATCH_SIZE)
    ))
    if not rows:
        return 0

    # Collapse repeated edits of the same record into one document write.
    targets: dict[str, set[UUID]] = defaultdict(set)
    rows_by_doc: dict[str, list[SearchOutbox]] = defaultdict(list)
    for row in rows:
        # Customer/site rows only fan out to the documents that show them.
        if row.entity_type in ENTITY_TYPES:
            targets[row.entity_type].add(row.entity_id)
            rows_by_doc[doc_id(row.entity_type, row.entity_id)].append(row)
        if row.cascade:
            for child_type, child_ids in dependents(db, row.entity_type, [row.entity_id]).items():
                targets[child_type] |= child_ids

    actions = []
    for entity_type in ENTITY_TYPES:
        if not targets.get(entity_type):
            continue
        for entity_id, document in build_documents(db, entity_type, targets[entity_type]).items():
            key = doc_id(entity_type, entity_id)
            actions.append((key, "delete", None) if document is None else (key, "index", document))

    failures = client.bulk(actions)

    failed_rows = [row for key, error in failures.items() for row in rows_by_doc.get(key, [])]
    failed_ids = {row.id for row in failed_rows}
    for key, error in failures.items():
        logger.warning("Search document %s rejected: %s", key, error)
        if key in rows_by_doc:
            db.execute(
                update(SearchOutbox)
                .where(SearchOutbox.id.in_([row.id for row in rows_by_doc[key]]))
                .values(attempts=SearchOutbox.attempts + 1, last_error=error)
            )
    done_ids = [row.id for row in rows if row.id not in failed_ids]
    if done_ids:
        db.execute(delete(SearchOutbox).where(SearchOutbox.id.in_(done_ids)))
    db.commit()
    logger.info("Search sync | rows=%d | documents=%d | rejected=%d",
                len(rows), len(actions), len(failures))
    return len(done_ids)


def load_all_models() -> None:
    """Import every model so relationships such as Client.contracts resolve."""
    import app.main  # noqa: F401


def run(stop_event: Event, once: bool = False) -> None:
    from app.core.database import SessionLocal

    load_all_models()

    client = get_search_client()
    index_ready = False
    while not stop_event.is_set():
        try:
            if not index_ready:
                client.ensure_index()
                index_ready = True
            with SessionLocal() as db:
                done = sync_batch(db, client)
            if once:
                return
            # Keep draining without waiting while a full batch was processed.
            if done >= settings.SEARCH_SYNC_BATCH_SIZE:
                continue
        except SearchUnavailable as exc:
            logger.warning("OpenSearch unavailable, changes stay queued: %s", exc)
            if once:
                return
        except Exception:  # noqa: BLE001
            logger.exception("Search sync cycle failed")
            if once:
                return
        stop_event.wait(settings.SEARCH_SYNC_INTERVAL_SECONDS)


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync ThermalAI changes into OpenSearch.")
    parser.add_argument("--once", action="store_true", help="Process one batch and exit.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if not settings.SEARCH_ENABLED:
        logger.warning("SEARCH_ENABLED is false; nothing is queued while it is off.")

    stop_event = Event()

    def request_shutdown(signum, _frame) -> None:
        logger.info("Search worker shutdown requested | signal=%s", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, request_shutdown)
    signal.signal(signal.SIGTERM, request_shutdown)
    logger.info("Search worker started | url=%s | index=%s | interval=%ss",
                settings.OPENSEARCH_URL, settings.OPENSEARCH_INDEX, settings.SEARCH_SYNC_INTERVAL_SECONDS)
    run(stop_event, once=args.once)
    logger.info("Search worker stopped")


if __name__ == "__main__":
    main()
