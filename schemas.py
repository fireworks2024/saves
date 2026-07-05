# -*- coding: utf-8 -*-
"""
Pydantic 请求/响应 Schema
"""
from datetime import date, datetime
from decimal import Decimal
from typing import Optional, List
from pydantic import BaseModel, Field


# ─── 请求体 ───

class StockCreate(BaseModel):
    user_id: int
    symbol: str
    name: str
    market: str  # US/HK/JP/AU/CN
    currency: str

class PositionCreate(BaseModel):
    user_id: int
    stock_id: int
    trade_date: date
    quantity: Decimal = Field(..., gt=0)
    price: Decimal = Field(..., gt=0)
    fee: Decimal = 0
    notes: Optional[str] = None


# ─── 响应体 ───

class StockOut(BaseModel):
    id: int
    symbol: str
    name: str
    market: str
    currency: str
    is_active: bool

    class Config:
        from_attributes = True

class PositionOut(BaseModel):
    id: int
    stock_id: int
    trade_date: date
    quantity: Decimal
    price: Decimal
    fee: Decimal
    notes: Optional[str]

    class Config:
        from_attributes = True

class PnLOut(BaseModel):
    date: date
    close_price: Decimal
    total_cost: Decimal
    market_value: Decimal
    pnl: Decimal
    pnl_pct: Decimal
    currency: str

    class Config:
        from_attributes = True

class PortfolioSummary(BaseModel):
    total_pnl: Decimal
    total_cost: Decimal
    total_market_value: Decimal
    latest_date: Optional[date]
    stock_count: int
    currency: str

class StockWithStats(BaseModel):
    id: int
    symbol: str
    name: str
    market: str
    currency: str
    latest_price: Optional[Decimal]
    latest_pnl: Optional[Decimal]
    latest_pnl_pct: Optional[Decimal]
    total_cost: Optional[Decimal]
    total_qty: Optional[Decimal]
