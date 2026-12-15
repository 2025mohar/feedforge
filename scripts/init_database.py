"""Apply the idempotent FeedForge schema before starting a hosted instance."""

from pathlib import Path

from common.db import engine


def main() -> None:
    schema_path = Path(__file__).resolve().parents[1] / "infra" / "postgres-init.sql"
    with engine.begin() as connection:
        connection.exec_driver_sql("SELECT pg_advisory_xact_lock(677240918)")
        connection.exec_driver_sql(schema_path.read_text())


if __name__ == "__main__":
    main()
