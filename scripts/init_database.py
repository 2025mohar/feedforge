"""Apply the idempotent FeedForge schema before starting a hosted instance."""

import json
from pathlib import Path

from sqlalchemy import text

from common.config import settings
from common.db import engine


def main() -> None:
    infra = Path(__file__).resolve().parents[1] / "infra"
    schema_path = infra / "postgres-init.sql"
    with engine.begin() as connection:
        connection.exec_driver_sql("SELECT pg_advisory_xact_lock(677240918)")
        connection.exec_driver_sql(schema_path.read_text())
        if settings.demo_snapshot and not connection.exec_driver_sql(
            "SELECT EXISTS (SELECT 1 FROM items)"
        ).scalar_one():
            with (infra / "demo-stories.jsonl").open() as snapshot:
                rows = [json.loads(line) for line in snapshot]
            connection.execute(text("""
                INSERT INTO items (
                    id, type, title, url, author, score, descendants, created_at, embedded_at
                ) VALUES (
                    :id, 'story', :title, :url, :author, :score, :descendants, :created_at, NOW()
                )
            """), rows)
            connection.execute(text("""
                INSERT INTO item_embeddings (item_id, embedding)
                VALUES (:id, CAST(:embedding AS vector))
            """), rows)


if __name__ == "__main__":
    main()
