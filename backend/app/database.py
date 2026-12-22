"""DB-setup. SQLite-bestand voor lokaal draaien; tests gebruiken hun eigen
in-memory database (zie tests/conftest.py) en raken dit bestand nooit aan."""
import os

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from .models import Base

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./creditpool.db")

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    add_missing_columns(engine)


def add_missing_columns(bind) -> None:
    """Vult een bestaande database aan met later toegevoegde (nullable) kolommen."""
    inspector = inspect(bind)
    with bind.begin() as conn:
        for table in Base.metadata.tables.values():
            present = {c["name"] for c in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name not in present:
                    if not column.nullable:
                        raise RuntimeError(f"Kolom {table.name}.{column.name} vereist een handmatige migratie")
                    kind = column.type.compile(bind.dialect)
                    conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {kind}'))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
