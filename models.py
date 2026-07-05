# -*- coding: utf-8 -*-
"""
SQLAlchemy ORM 模型
6 张核心表：users, stocks, positions, daily_prices, daily_pnl, exchange_rates
"""
from datetime import datetime
from sqlalchemy import (
    Column, Integer, String, DECIMAL, Date, DateTime,
    Boolean, ForeignKey, UniqueConstraint, Index,
)
from sqlalchemy.orm import relationship
from database import Base


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(50), unique=True, nullable=False)
    email = Column(String(100), unique=True, nullable=True)
    password_hash = Column(String(255), nullable=True)
    default_currency = Column(String(3), default="CNY")
    created_at = Column(DateTime, default=datetime.utcnow)

    stocks = relationship("Stock", back_populates="user")
    positions = relationship("Position", back_populates="user")
    daily_pnl = relationship("DailyPnL", back_populates="user")
    properties = relationship("Property", back_populates="user")
    vehicles = relationship("Vehicle", back_populates="user")
    collectibles = relationship("Collectible", back_populates="user")
    liabilities = relationship("Liability", back_populates="user")
    net_worths = relationship("DailyNetWorth", back_populates="user")
    transactions = relationship("Transaction", back_populates="user")


class Stock(Base):
    __tablename__ = "stocks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    symbol = Column(String(20), nullable=False)          # 完整代码: AAPL, 0700.HK, 9984.T
    name = Column(String(100), nullable=False)            # 股票名称
    market = Column(String(10), nullable=False)           # US/HK/JP/AU/CN
    currency = Column(String(3), nullable=False)          # USD/HKD/JPY/AUD/CNY
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("user_id", "symbol"),)

    user = relationship("User", back_populates="stocks")
    positions = relationship("Position", back_populates="stock")
    daily_prices = relationship("DailyPrice", back_populates="stock")
    daily_pnl = relationship("DailyPnL", back_populates="stock")


class Position(Base):
    __tablename__ = "positions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    stock_id = Column(Integer, ForeignKey("stocks.id"), nullable=False)
    trade_date = Column(Date, nullable=False)
    quantity = Column(DECIMAL(18, 4), nullable=False)
    price = Column(DECIMAL(18, 4), nullable=False)
    fee = Column(DECIMAL(18, 4), default=0)
    notes = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("User", back_populates="positions")
    stock = relationship("Stock", back_populates="positions")


class DailyPrice(Base):
    __tablename__ = "daily_prices"

    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_id = Column(Integer, ForeignKey("stocks.id"), nullable=False)
    trade_date = Column(Date, nullable=False)
    close_price = Column(DECIMAL(18, 4), nullable=False)
    currency = Column(String(3), nullable=False)
    source = Column(String(20), default="yfinance")
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("stock_id", "trade_date"),)

    stock = relationship("Stock", back_populates="daily_prices")


class DailyPnL(Base):
    __tablename__ = "daily_pnl"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    stock_id = Column(Integer, ForeignKey("stocks.id"), nullable=False)
    calc_date = Column(Date, nullable=False)
    close_price = Column(DECIMAL(18, 4), nullable=False)
    total_cost = Column(DECIMAL(18, 4), nullable=False)
    market_value = Column(DECIMAL(18, 4), nullable=False)
    pnl = Column(DECIMAL(18, 4), nullable=False)
    pnl_pct = Column(DECIMAL(10, 4), nullable=False)
    currency = Column(String(3), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("user_id", "stock_id", "calc_date"),)

    user = relationship("User", back_populates="daily_pnl")
    stock = relationship("Stock", back_populates="daily_pnl")


class ExchangeRate(Base):
    __tablename__ = "exchange_rates"

    id = Column(Integer, primary_key=True, autoincrement=True)
    base_currency = Column(String(3), nullable=False)
    target_currency = Column(String(3), nullable=False)
    rate = Column(DECIMAL(18, 6), nullable=False)
    rate_date = Column(Date, nullable=False)
    source = Column(String(20), default="yfinance")
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("base_currency", "target_currency", "rate_date"),)


class Property(Base):
    __tablename__ = "properties"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    name = Column(String(100), nullable=False)
    address = Column(String(255))
    purchase_date = Column(Date)
    purchase_price = Column(DECIMAL(18, 2))
    area = Column(DECIMAL(10, 2))
    current_value = Column(DECIMAL(18, 2))
    last_valuation_date = Column(Date)
    mortgage_balance = Column(DECIMAL(18, 2), default=0)
    notes = Column(String(255))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    user = relationship("User", back_populates="properties")


class Vehicle(Base):
    __tablename__ = "vehicles"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    name = Column(String(100), nullable=False)
    license_plate = Column(String(20))
    purchase_date = Column(Date)
    purchase_price = Column(DECIMAL(18, 2))
    current_value = Column(DECIMAL(18, 2))
    last_valuation_date = Column(Date)
    loan_balance = Column(DECIMAL(18, 2), default=0)
    notes = Column(String(255))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    user = relationship("User", back_populates="vehicles")


class Collectible(Base):
    __tablename__ = "collectibles"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    name = Column(String(100), nullable=False)
    category = Column(String(50), nullable=False)
    series = Column(String(100))
    character_name = Column(String(100))
    purchase_date = Column(Date)
    purchase_price = Column(DECIMAL(18, 2))
    purchase_channel = Column(String(100))
    quantity = Column(Integer, default=1)
    brand = Column(String(100))
    scale = Column(String(20))
    limited_edition = Column(Boolean, default=False)
    edition_number = Column(String(50))
    current_value = Column(DECIMAL(18, 2))
    last_valuation_date = Column(Date)
    value_source = Column(String(100))
    condition = Column(String(20), default="mint")
    storage_location = Column(String(100))
    image_url = Column(String(255))
    notes = Column(String(255))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    user = relationship("User", back_populates="collectibles")
    __table_args__ = (
        Index("idx_collectible_category", "category"),
        Index("idx_collectible_series", "series"),
    )


class Liability(Base):
    __tablename__ = "liabilities"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    name = Column(String(100), nullable=False)
    type = Column(String(20), nullable=False)
    total_amount = Column(DECIMAL(18, 2), nullable=False)
    remaining_amount = Column(DECIMAL(18, 2), nullable=False)
    interest_rate = Column(DECIMAL(6, 4))
    start_date = Column(Date)
    end_date = Column(Date)
    monthly_payment = Column(DECIMAL(18, 2))
    notes = Column(String(255))
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    user = relationship("User", back_populates="liabilities")


class DailyNetWorth(Base):
    __tablename__ = "daily_net_worth"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    calc_date = Column(Date, nullable=False)
    stocks_value = Column(DECIMAL(18, 2), default=0)
    properties_value = Column(DECIMAL(18, 2), default=0)
    vehicles_value = Column(DECIMAL(18, 2), default=0)
    other_assets_value = Column(DECIMAL(18, 2), default=0)
    total_liabilities = Column(DECIMAL(18, 2), default=0)
    total_assets = Column(DECIMAL(18, 2), nullable=False)
    net_worth = Column(DECIMAL(18, 2), nullable=False)
    currency = Column(String(3), default="CNY")
    created_at = Column(DateTime, default=datetime.utcnow)
    __table_args__ = (UniqueConstraint("user_id", "calc_date"),)
    user = relationship("User", back_populates="net_worths")


class Transaction(Base):
    __tablename__ = "transactions"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    tx_date = Column(Date, nullable=False, comment="交易日期")
    tx_type = Column(String(10), nullable=False, comment="income/expense")
    category = Column(String(50), nullable=False, comment="分类")
    amount = Column(DECIMAL(18, 2), nullable=False, comment="金额")
    notes = Column(String(255), comment="备注")
    created_at = Column(DateTime, default=datetime.utcnow)
    user = relationship("User", back_populates="transactions")
    __table_args__ = (Index("idx_tx_date", "tx_date"),)
