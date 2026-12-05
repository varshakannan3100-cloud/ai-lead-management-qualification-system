"""SQLAlchemy engine, session factory, and FastAPI dependency management."""

from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings


def create_db_engine(database_url: str) -> Engine:
    """Build a synchronous SQLAlchemy Engine configured for PostgreSQL."""
    settings = get_settings()
    return create_engine(
        database_url,
        pool_pre_ping=settings.DB_POOL_PRE_PING,
        pool_size=settings.DB_POOL_SIZE,
        max_overflow=settings.DB_MAX_OVERFLOW,
        pool_timeout=settings.DB_POOL_TIMEOUT,
        echo=settings.DB_ECHO,
    )


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Lazily initialize and cache the application's PostgreSQL engine."""
    settings = get_settings()
    return create_db_engine(settings.require_database_url())


@lru_cache(maxsize=1)
def get_session_factory() -> sessionmaker[Session]:
    """Lazily initialize and cache the SQLAlchemy sessionmaker."""
    return sessionmaker(
        bind=get_engine(),
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )


def dispose_engine() -> None:
    """Dispose pooled database connections cleanly on application shutdown."""
    if get_engine.cache_info().currsize > 0:
        get_engine().dispose()
    get_session_factory.cache_clear()
    get_engine.cache_clear()


def get_db() -> Generator[Session, None, None]:
    """Yield a scoped SQLAlchemy Session and ensure rollback/cleanup on exit."""
    session_factory = get_session_factory()
    db = session_factory()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
