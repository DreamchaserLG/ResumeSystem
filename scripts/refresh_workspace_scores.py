"""Persist changed matches after commits and reconcile them after restarts."""
import logging

import psycopg
from sqlalchemy import text

from app.core.config import get_settings
from app.core.db import rls_session
from app.core.job_candidate_snapshots import refresh_job_candidate_snapshots, snapshot_actor
from app.core.workspace_scores import refresh_rank_cache, refresh_scores

RECONCILE_INTERVAL = 30
logger = logging.getLogger(__name__)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # A single writer avoids replacing a newer result with an older snapshot.
    with psycopg.connect(get_settings().app_database_url, autocommit=True) as listener:
        listener.execute("SELECT pg_advisory_lock(721379, 38)")
        listener.execute("LISTEN workspace_score_refresh")
        logger.info("Listening for workspace score updates")
        while True:
            snapshots = 0
            actor = snapshot_actor()
            if actor:
                with rls_session(departments=actor.departments,user_id=actor.user_id,repeatable_read=True) as session:
                    snapshots = refresh_job_candidate_snapshots(session,actor)
                if snapshots:
                    logger.info("Stored %s job candidate snapshots",snapshots)
            with rls_session(repeatable_read=True) as lookup:
                departments = lookup.execute(text("SELECT id FROM department ORDER BY id")).scalars().all()
            with rls_session(departments=departments, repeatable_read=True) as session:
                updated = refresh_scores(session, departments)
            if updated:
                logger.info("Stored %s workspace scores", updated)
            refresh_rank_cache()
            if snapshots==250:
                continue
            # Periodic reconciliation covers missed notifications and month-based experience gates.
            next(listener.notifies(timeout=RECONCILE_INTERVAL, stop_after=1), None)


if __name__ == "__main__":
    main()
