# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""
Database models for TradingAgents using SQLAlchemy ORM.

Provides persistent storage for:
- Trading decisions and results
- Historical analysis reports
- Portfolio performance tracking
- Strategy backtesting results
"""

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text
)
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import relationship

Base = declarative_base()


class TradingDecision(Base):
    """Represents a trading decision made by TradingAgents."""

    __tablename__ = "trading_decisions"

    id = Column(Integer, primary_key=True, index=True)
    ticker = Column(String(20), index=True, nullable=False)
    trade_date = Column(DateTime, index=True, nullable=False)
    decision = Column(String(20), nullable=False)  # BUY, SELL, HOLD
    confidence = Column(Float, nullable=False)

    # Analysis components
    market_analyst_score = Column(Float)
    sentiment_analyst_score = Column(Float)
    news_analyst_score = Column(Float)
    fundamental_analyst_score = Column(Float)

    # Research consensus
    bull_researcher_score = Column(Float)
    bear_researcher_score = Column(Float)

    # Risk assessment
    risk_assessment = Column(JSON)
    position_size = Column(Float)  # Suggested position size (0-1)

    # Outcome tracking
    entry_price = Column(Float)
    exit_price = Column(Float)
    exit_date = Column(DateTime)
    realized_return = Column(Float)
    alpha_vs_benchmark = Column(Float)

    # Full reports
    market_report = Column(Text)
    sentiment_report = Column(Text)
    news_report = Column(Text)
    fundamental_report = Column(Text)
    research_report = Column(Text)
    risk_report = Column(Text)
    final_report = Column(Text)

    # Metadata
    llm_provider = Column(String(50))
    model = Column(String(100))
    temperature = Column(Float)
    debate_rounds = Column(Integer)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    portfolio_trades = relationship("PortfolioTrade", back_populates="decision")


class PortfolioTrade(Base):
    """Represents an actual trade executed in a portfolio."""

    __tablename__ = "portfolio_trades"

    id = Column(Integer, primary_key=True, index=True)
    decision_id = Column(Integer, ForeignKey("trading_decisions.id"), nullable=False)

    ticker = Column(String(20), index=True, nullable=False)
    entry_date = Column(DateTime, index=True, nullable=False)
    exit_date = Column(DateTime, index=True)

    action = Column(String(10), nullable=False)  # BUY, SELL
    quantity = Column(Float, nullable=False)
    entry_price = Column(Float, nullable=False)
    exit_price = Column(Float)
    commission = Column(Float, default=0.0)

    realized_pnl = Column(Float)
    unrealized_pnl = Column(Float)
    return_pct = Column(Float)

    # Performance metrics
    max_profit = Column(Float)
    max_loss = Column(Float)
    max_drawdown = Column(Float)

    # Status
    status = Column(String(20), default="OPEN")  # OPEN, CLOSED, CANCELLED

    # Notes
    notes = Column(Text)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    decision = relationship("TradingDecision", back_populates="portfolio_trades")


class PortfolioSnapshot(Base):
    """Represents a portfolio state at a point in time."""

    __tablename__ = "portfolio_snapshots"

    id = Column(Integer, primary_key=True, index=True)
    snapshot_date = Column(DateTime, index=True, nullable=False)

    # Portfolio metrics
    total_value = Column(Float, nullable=False)
    cash_balance = Column(Float, nullable=False)
    invested_value = Column(Float, nullable=False)

    # Performance
    daily_return = Column(Float)
    total_return = Column(Float)
    benchmark_return = Column(Float)
    alpha = Column(Float)

    # Risk metrics
    volatility = Column(Float)
    sharpe_ratio = Column(Float)
    max_drawdown = Column(Float)
    beta = Column(Float)

    # Position breakdown
    positions = Column(JSON)  # List of {ticker, quantity, value, weight}

    created_at = Column(DateTime, default=datetime.utcnow)


class BacktestResult(Base):
    """Represents results of a strategy backtest."""

    __tablename__ = "backtest_results"

    id = Column(Integer, primary_key=True, index=True)
    strategy_id = Column(Integer, ForeignKey("strategies.id"), nullable=True)
    strategy_name = Column(String(100), index=True, nullable=False)
    backtest_date = Column(DateTime, index=True, default=datetime.utcnow)

    # Parameters
    start_date = Column(DateTime, nullable=False)
    end_date = Column(DateTime, nullable=False)
    initial_capital = Column(Float, nullable=False)
    tickers = Column(JSON)  # List of tickers tested

    # Strategy parameters
    parameters = Column(JSON)  # Strategy configuration

    # Performance metrics
    final_value = Column(Float, nullable=False)
    total_return = Column(Float, nullable=False)
    annualized_return = Column(Float)
    volatility = Column(Float)
    sharpe_ratio = Column(Float)
    sortino_ratio = Column(Float)
    max_drawdown = Column(Float)
    calmar_ratio = Column(Float)
    win_rate = Column(Float)
    profit_factor = Column(Float)

    # Benchmark comparison
    benchmark_return = Column(Float)
    alpha = Column(Float)
    beta = Column(Float)

    # Trade statistics
    total_trades = Column(Integer)
    winning_trades = Column(Integer)
    losing_trades = Column(Integer)
    avg_trade_return = Column(Float)
    best_trade = Column(Float)
    worst_trade = Column(Float)

    # Risk metrics
    value_at_risk_95 = Column(Float)
    expected_shortfall_95 = Column(Float)

    # Equity curve
    equity_curve = Column(JSON)  # List of {date, value, benchmark_value}

    # Trade log
    trade_log = Column(JSON)  # List of all trades executed

    # Notes
    notes = Column(Text)

    created_at = Column(DateTime, default=datetime.utcnow)


class Strategy(Base):
    """Represents a trading strategy definition."""

    __tablename__ = "strategies"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False)
    description = Column(Text)

    # Strategy configuration
    parameters = Column(JSON)  # Strategy parameters and their ranges
    default_parameters = Column(JSON)  # Default parameter values

    # Strategy metadata
    category = Column(String(50))  # trend, mean_reversion, momentum, etc.
    asset_class = Column(String(50))  # equity, crypto, forex, etc.
    timeframe = Column(String(20))  # 1m, 5m, 1h, 1d, etc.

    # Performance summary
    total_backtests = Column(Integer, default=0)
    avg_sharpe_ratio = Column(Float)
    best_sharpe_ratio = Column(Float)
    avg_max_drawdown = Column(Float)
    best_return = Column(Float)

    # Status
    is_active = Column(Boolean, default=True)
    is_favorite = Column(Boolean, default=False)

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    backtest_results = relationship("BacktestResult", backref="strategy")


class MarketData(Base):
    """Cached market data for performance and audit."""

    __tablename__ = "market_data"

    id = Column(Integer, primary_key=True, index=True)
    ticker = Column(String(20), index=True, nullable=False)
    data_type = Column(String(50), index=True, nullable=False)  # price, volume, indicators, etc.
    date = Column(DateTime, index=True, nullable=False)

    # Data
    open = Column(Float)
    high = Column(Float)
    low = Column(Float)
    close = Column(Float)
    volume = Column(Float)
    adjusted_close = Column(Float)

    # Additional fields for indicators or fundamentals
    data_fields = Column(JSON)  # Flexible storage for various data types

    # Metadata
    source = Column(String(50))  # yfinance, alpha_vantage, etc.
    fetched_at = Column(DateTime, default=datetime.utcnow)

    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        # Unique constraint on ticker, data_type, date
        {"sqlite_autoincrement": True},
    )


class AnalysisReport(Base):
    """Full analysis reports for historical reference."""

    __tablename__ = "analysis_reports"

    id = Column(Integer, primary_key=True, index=True)
    ticker = Column(String(20), index=True, nullable=False)
    analysis_date = Column(DateTime, index=True, nullable=False)
    report_type = Column(String(50), nullable=False)  # daily, weekly, ad_hoc

    # Full markdown reports
    full_report = Column(Text, nullable=False)

    # Key insights
    summary = Column(Text)
    key_findings = Column(JSON)  # List of key insights
    risk_factors = Column(JSON)  # List of risk factors
    opportunities = Column(JSON)  # List of opportunities

    # Related decision
    decision_id = Column(Integer, ForeignKey("trading_decisions.id"))

    # Metadata
    llm_provider = Column(String(50))
    model = Column(String(100))
    analysis_duration = Column(Float)  # Time taken to run analysis

    created_at = Column(DateTime, default=datetime.utcnow)