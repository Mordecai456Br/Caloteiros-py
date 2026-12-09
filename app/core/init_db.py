import logging

from sqlalchemy import text

from app import models  # noqa: F401
from app.core.database import Base, engine

logger = logging.getLogger(__name__)

POSTGRES_ENUM_STATEMENTS = (
    """
    DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_type WHERE typname = 'loan_request_status'
        ) THEN
            CREATE TYPE loan_request_status AS ENUM (
                'pending', 'approved', 'denied'
            );
        END IF;
    END
    $$;
    """,
    """
    DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_type WHERE typname = 'loan_status'
        ) THEN
            CREATE TYPE loan_status AS ENUM (
                'open', 'in progress', 'paid'
            );
        END IF;
    END
    $$;
    """,
    """
    DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_type WHERE typname = 'installments_status'
        ) THEN
            CREATE TYPE installments_status AS ENUM (
                'open', 'partially_paid', 'paid'
            );
        END IF;
    END
    $$;
    """,
)


def init_db() -> None:
    """Inicializa enums (PostgreSQL) e tabelas do banco de dados."""
    with engine.begin() as connection:
        is_postgresql = connection.dialect.name == "postgresql"
        if is_postgresql:
            for statement in POSTGRES_ENUM_STATEMENTS:
                connection.execute(text(statement))

        Base.metadata.create_all(bind=connection)
        if is_postgresql:
            # Keep Data API grants from becoming visible at table creation.
            roles = connection.scalars(text(
                "SELECT rolname FROM pg_roles "
                "WHERE rolname IN ('anon', 'authenticated')"
            ))
            preparer = connection.dialect.identifier_preparer
            grantees = ["PUBLIC"]
            grantees.extend(preparer.quote_identifier(role) for role in roles)
            tables = ", ".join(
                preparer.format_table(table)
                for table in Base.metadata.sorted_tables
            )
            connection.exec_driver_sql(
                f"REVOKE ALL PRIVILEGES ON TABLE {tables} "
                f"FROM {', '.join(grantees)}"
            )

    logger.info("Schema do banco de dados inicializado com sucesso.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    init_db()
