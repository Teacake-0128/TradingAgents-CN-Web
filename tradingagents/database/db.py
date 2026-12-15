# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""
Database initialization and session management for TradingAgents.
"""

import logging
import os
from contextlib import contextmanager
from typing import Generator, Optional

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

from tradingagents.database.models import Base

logger = logging.getLogger(__name__)


class DatabaseConfig:
    """Database configuration."""

    # Default connection URL (can be overridden by environment variable)
    DEFAULT_URL = "postgresql://tradingagents:tradingagents@localhost:5432/tradingagents"

    # Fallback to SQLite if PostgreSQL not available
    SQLITE_FALLBACK = "sqlite:///tradingagents.db"

    # Connection pool settings
    POOL_SIZE = 5
    MAX_OVERFLOW = 10
    POOL_TIMEOUT = 30
    POOL_RECYCLE = 3600

    # Enable query logging in debug mode
    ECHO_SQL = False


@contextmanager
def get_session(
    db_url: Optional[str] = None,
    echo: bool = False
) -> Generator[Session, None, None]:
    """Get a database session for use in a context manager.

    Args:
        db_url: Database connection URL. If None, uses default.
        echo: Enable SQL query logging.

    Yields:
        SQLAlchemy Session.

    Example:
        with get_session() as session:
            decision = TradingDecision(ticker="AAPL", decision="BUY", confidence=0.75)
            session.add(decision)
            session.commit()
    """
    engine = None
    session = None

    try:
        # Get database URL
        url = db_url or DatabaseConfig.DEFAULT_URL

        # Try PostgreSQL first, fall back to SQLite
        try:
            engine = create_engine(
                url,
                poolclass=QueuePool,
                pool_size=DatabaseConfig.POOL_SIZE,
                max_overflow=DatabaseConfig.MAX_OVERFLOW,
                pool_timeout=DatabaseConfig.POOL_TIMEOUT,
                pool_recycle=DatabaseConfig.POOL_RECYCLE,
                echo=echo or DatabaseConfig.ECHO_SQL
            )
            # Test connection
            with engine.connect() as conn:
                conn.execute("SELECT 1")
            logger.info(f"Connected to PostgreSQL database: {url}")
        except Exception as e:
            logger.warning(f"PostgreSQL connection failed: {e}. Falling back to SQLite.")
            url = DatabaseConfig.SQLITE_FALLBACK
            engine = create_engine(url, echo=echo or DatabaseConfig.ECHO_SQL)
            logger.info(f"Connected to SQLite database: {url}")

        # Create session factory
        SessionLocal = sessionmaker(bind=engine)
        session = SessionLocal()

        yield session

        # Commit on success
        session.commit()

    except Exception as e:
        # Rollback on error
        if session:
            session.rollback()
        logger.error(f"Database session error: {e}")
        raise

    finally:
        # Close session
        if session:
            session.close()


def init_database(
    db_url: Optional[str] = None,
    drop_all: bool = False
) -> bool:
    """Initialize database schema.

    Args:
        db_url: Database connection URL. If None, uses default.
        drop_all: Drop all existing tables before creating.

    Returns:
        True if successful, False otherwise.
    """
    try:
        # Get database URL
        url = db_url or DatabaseConfig.DEFAULT_URL

        # Try PostgreSQL first
        try:
            engine = create_engine(url)
            # Test connection
            with engine.connect() as conn:
                conn.execute("SELECT 1")
            logger.info(f"Using PostgreSQL database: {url}")
        except Exception as e:
            logger.warning(f"PostgreSQL connection failed: {e}. Using SQLite.")
            url = DatabaseConfig.SQLITE_FALLBACK
            engine = create_engine(url)
            logger.info(f"Using SQLite database: {url}")

        # Create or drop tables
        if drop_all:
            logger.warning("Dropping all existing tables...")
            Base.metadata.drop_all(bind=engine)

        logger.info("Creating database schema...")
        Base.metadata.create_all(bind=engine)

        logger.info("Database initialization complete.")
        return True

    except Exception as e:
        logger.error(f"Database initialization failed: {e}")
        return False


class DatabaseManager:
    """Manages database connections and sessions."""

    def __init__(self, db_url: Optional[str] = None):
        """Initialize database manager.

        Args:
            db_url: Database connection URL.
        """
        self.db_url = db_url or DatabaseConfig.DEFAULT_URL
        self.engine = None
        self.SessionLocal = None
        self._connected = False

    def connect(self) -> bool:
        """Connect to the database.

        Returns:
            True if successful, False otherwise.
        """
        try:
            # Try PostgreSQL first
            try:
                self.engine = create_engine(
                    self.db_url,
                    poolclass=QueuePool,
                    pool_size=DatabaseConfig.POOL_SIZE,
                    max_overflow=DatabaseConfig.MAX_OVERFLOW
                )
                # Test connection
                with self.engine.connect() as conn:
                    conn.execute("SELECT 1")
                logger.info(f"Connected to PostgreSQL: {self.db_url}")
            except Exception as e:
                logger.warning(f"PostgreSQL connection failed: {e}. Using SQLite.")
                self.db_url = DatabaseConfig.SQLITE_FALLBACK
                self.engine = create_engine(self.db_url)
                logger.info(f"Connected to SQLite: {self.db_url}")

            self.SessionLocal = sessionmaker(bind=self.engine)
            self._connected = True
            return True

        except Exception as e:
            logger.error(f"Failed to connect to database: {e}")
            self._connected = False
            return False

    def create_tables(self, drop_all: bool = False) -> bool:
        """Create database tables.

        Args:
            drop_all: Drop existing tables first.

        Returns:
            True if successful.
        """
        if not self._connected:
            if not self.connect():
                return False

        try:
            if drop_all:
                Base.metadata.drop_all(bind=self.engine)

            Base.metadata.create_all(bind=self.engine)
            logger.info("Database tables created successfully.")
            return True

        except Exception as e:
            logger.error(f"Failed to create tables: {e}")
            return False

    def get_session(self) -> Session:
        """Get a new database session.

        Returns:
            SQLAlchemy Session.
        """
        if not self._connected:
            if not self.connect():
                raise RuntimeError("Database not connected")

        return self.SessionLocal()

    @contextmanager
    def session_scope(self) -> Generator[Session, None, None]:
        """Provide a transactional scope around a series of operations.

        Yields:
            SQLAlchemy Session.

        Example:
            with db_manager.session_scope() as session:
                decision = TradingDecision(...)
                session.add(decision)
                # Automatically commits or rolls back
        """
        session = self.get_session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def close(self):
        """Close database connection."""
        if self.engine:
            self.engine.dispose()
            self._connected = False
            logger.info("Database connection closed.")


# Global database manager instance
_global_db_manager: Optional[DatabaseManager] = None


def get_db_manager() -> DatabaseManager:
    """Get or create the global database manager instance.

    Returns:
        DatabaseManager instance.
    """
    global _global_db_manager
    if _global_db_manager is None:
        _global_db_manager = DatabaseManager()
    return _global_db_manager


def save_trading_decision(decision_data: dict) -> Optional[int]:
    """Save a trading decision to the database.

    Args:
        decision_data: Dictionary containing decision data.

    Returns:
        ID of the saved decision, or None if failed.
    """
    from tradingagents.database.models import TradingDecision

    try:
        with get_db_manager().session_scope() as session:
            decision = TradingDecision(**decision_data)
            session.add(decision)
            session.flush()
            return decision.id
    except Exception as e:
        logger.error(f"Failed to save trading decision: {e}")
        return None


def get_trading_decision(ticker: str, trade_date: str) -> Optional[dict]:
    """Get a trading decision by ticker and date.

    Args:
        ticker: Stock ticker.
        trade_date: Trade date string (YYYY-MM-DD).

    Returns:
        Decision data as dict, or None if not found.
    """
    from tradingagents.database.models import TradingDecision
    from datetime import datetime

    try:
        with get_db_manager().session_scope() as session:
            decision = session.query(TradingDecision).filter(
                TradingDecision.ticker == ticker,
                TradingDecision.trade_date == datetime.strptime(trade_date, "%Y-%m-%d")
            ).first()

            if decision:
                return {
                    "id": decision.id,
                    "ticker": decision.ticker,
                    "trade_date": decision.trade_date.isoformat(),
                    "decision": decision.decision,
                    "confidence": decision.confidence,
                    "market_analyst_score": decision.market_analyst_score,
                    "sentiment_analyst_score": decision.sentiment_analyst_score,
                    "news_analyst_score": decision.news_analyst_score,
                    "fundamental_analyst_score": decision.fundamental_analyst_score,
                    "bull_researcher_score": decision.bull_researcher_score,
                    "bear_researcher_score": decision.bear_researcher_score,
                    "risk_assessment": decision.risk_assessment,
                    "position_size": decision.position_size,
                    "entry_price": decision.entry_price,
                    "exit_price": decision.exit_price,
                    "exit_date": decision.exit_date.isoformat() if decision.exit_date else None,
                    "realized_return": decision.realized_return,
                    "alpha_vs_benchmark": decision.alpha_vs_benchmark,
                }
            return None

    except Exception as e:
        logger.error(f"Failed to get trading decision: {e}")
        return None


def get_recent_decisions(
    ticker: Optional[str] = None,
    limit: int = 10
) -> list:
    """Get recent trading decisions.

    Args:
        ticker: Filter by ticker (optional).
        limit: Maximum number of decisions to return.

    Returns:
        List of decision dictionaries.
    """
    from tradingagents.database.models import TradingDecision

    try:
        with get_db_manager().session_scope() as session:
            query = session.query(TradingDecision)

            if ticker:
                query = query.filter(TradingDecision.ticker == ticker)

            decisions = query.order_by(
                TradingDecision.trade_date.desc()
            ).limit(limit).all()

            return [
                {
                    "id": d.id,
                    "ticker": d.ticker,
                    "trade_date": d.trade_date.isoformat(),
                    "decision": d.decision,
                    "confidence": d.confidence,
                    "realized_return": d.realized_return,
                    "alpha_vs_benchmark": d.alpha_vs_benchmark,
                }
                for d in decisions
            ]
    except Exception as e:
        logger.error(f"Failed to get recent decisions: {e}")
        return []