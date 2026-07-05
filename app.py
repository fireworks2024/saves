# -*- coding: utf-8 -*-
"""
FastAPI — 股票监控与盈亏日历
核心功能：搜索股票 → 加入监控 → 每日更新价格 → 盈亏日历
"""
import os
from datetime import date, timedelta, datetime
from decimal import Decimal
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
import yfinance as yf
from fastapi import FastAPI, Depends, Query, Body, HTTPException, UploadFile, File
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy import func
import uvicorn

from database import init_db, get_db, SessionLocal
from models import (
    User, Stock, Position, DailyPrice, DailyPnL,
    Property, Vehicle, Collectible, Liability, DailyNetWorth, Transaction,
)
from services import fetch_daily_prices, calculate_daily_pnl, run_daily_job
from bill_parser import parse_bill
from csv_handler import parse_csv_content, generate_csv, generate_sample_csv, REQUIRED_FIELDS


# ─── 定时任务 ───
SCHEDULER = None

def start_scheduler():
    """启动后台定时任务：收盘价 + 净值更新"""
    global SCHEDULER
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger
        SCHEDULER = BackgroundScheduler()
        # 15:30 — A股/ETF 收盘价拉取（A股15:00收盘）
        SCHEDULER.add_job(
            scheduled_price_fetch_stock,
            CronTrigger(day_of_week='mon-fri', hour='15', minute='30', timezone='Asia/Shanghai'),
            id='price_fetch_stock',
            replace_existing=True,
        )
        # 20:00 — 场外基金净值拉取（净值通常在18:00-22:00公布）
        SCHEDULER.add_job(
            scheduled_price_fetch_fund,
            CronTrigger(day_of_week='mon-fri', hour='20', minute='0', timezone='Asia/Shanghai'),
            id='price_fetch_fund',
            replace_existing=True,
        )
        SCHEDULER.start()
        print("✓ 定时任务已启动 (A股15:30收市价 / 基金20:00净值)")
    except Exception as e:
        print(f"  ⚠ 定时任务启动失败: {e}")

def scheduled_price_fetch_stock():
    """拉取 A股/ETF 收盘价"""
    from database import SessionLocal
    db = SessionLocal()
    try:
        now = datetime.now()
        print(f"\n{'='*50}")
        print(f"  A股/ETF 收盘价拉取: {now.strftime('%Y-%m-%d %H:%M')}")
        print(f"{'='*50}")
        prices = fetch_daily_prices(db, markets=["SZ", "SH", "CN"])
        if prices:
            user = db.query(User).first()
            if user:
                calculate_daily_pnl(db, user.id, date.today(), user.default_currency)
        print(f"  完成: 更新 {len(prices)} 只股票/ETF")
    except Exception as e:
        print(f"  ✗ 定时任务异常: {e}")
    finally:
        db.close()

def scheduled_price_fetch_fund():
    """拉取场外基金净值"""
    from database import SessionLocal
    db = SessionLocal()
    try:
        now = datetime.now()
        print(f"\n{'='*50}")
        print(f"  场外基金净值拉取: {now.strftime('%Y-%m-%d %H:%M')}")
        print(f"{'='*50}")
        prices = fetch_daily_prices(db, markets=["OF"])
        if prices:
            user = db.query(User).first()
            if user:
                calculate_daily_pnl(db, user.id, date.today(), user.default_currency)
        print(f"  完成: 更新 {len(prices)} 只基金")
    except Exception as e:
        print(f"  ✗ 定时任务异常: {e}")
    finally:
        db.close()

tpl_dir = Path(__file__).parent / "templates"
jinja_env = Environment(loader=FileSystemLoader(str(tpl_dir)), autoescape=True)

def render(name, **context):
    """渲染 Jinja2 模板"""
    html = jinja_env.get_template(name).render(**context)
    return HTMLResponse(html)

# ─── OCR 路由（测试用，已移到 app 定义之后） ───

app = FastAPI(title="财富核心 - WealthCore")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


# ─── 启动：自动创建默认用户 + 初始化常见国外股票 ───
@app.on_event("startup")
def startup():
    init_db()
    db = SessionLocal()
    if db.query(User).count() == 0:
        user = User(username="default", default_currency="CNY")
        db.add(user)
        db.commit()
        print("✓ 默认用户已创建")
    else:
        user = db.query(User).first()
    # 将常见国外股票也写入数据库（方便统一搜索）
    for s in COMMON_STOCKS:
        exists = db.query(Stock).filter(
            Stock.user_id == user.id, Stock.symbol == s["symbol"],
        ).first()
        if not exists:
            db.add(Stock(
                user_id=user.id, symbol=s["symbol"], name=s["name"],
                market=s["market"], currency=s["currency"],
                is_active=False,
            ))
    db.commit()
    total_stocks = db.query(Stock).filter(Stock.user_id == user.id).count()
    print(f"✓ 股票数据库就绪: {total_stocks} 只")
    db.close()
    # 启动定时拉取任务
    start_scheduler()


# ─── 股票搜索（数据库 + 本地词库） ───
@app.get("/api/search/stocks")
def search_stocks(q: str = Query(min_length=1), db: Session = Depends(get_db)):
    """搜索股票代码或名称（先查 DB，再用本地词库兜底）"""
    q = q.strip().upper()
    results = []

    # 1. 查数据库（A股全量）
    if q.isdigit():  # 数字代码搜索
        stocks = db.query(Stock).filter(
            Stock.symbol.like(f"{q}%"),
            Stock.is_active == False,
        ).limit(10).all()
    else:
        stocks = db.query(Stock).filter(
            Stock.name.like(f"%{q}%"),
            Stock.is_active == False,
        ).limit(10).all()

    for s in stocks:
        results.append({
            "symbol": s.symbol,
            "name": s.name,
            "market": s.market,
            "currency": s.currency,
            "type": "A-SHARE",
            "exchange": s.market,
        })

    # 2. 从本地词库补充国外股票
    if len(results) < 10:
        for s in COMMON_STOCKS:
            sym_match = q in s["symbol"].upper() or s["symbol"].upper() in q
            name_match = q.lower() in s["name"].lower()
            if sym_match or name_match:
                if not any(r["symbol"] == s["symbol"] for r in results):
                    results.append(s)
            if len(results) >= 10:
                break

    return {"code": 0, "data": results[:10]}


COMMON_STOCKS = [
    {"symbol":"AAPL","name":"Apple Inc.","market":"US","currency":"USD","type":"EQUITY","exchange":"NMS"},
    {"symbol":"GOOGL","name":"Alphabet Inc.","market":"US","currency":"USD","type":"EQUITY","exchange":"NMS"},
    {"symbol":"MSFT","name":"Microsoft Corp.","market":"US","currency":"USD","type":"EQUITY","exchange":"NMS"},
    {"symbol":"AMZN","name":"Amazon.com Inc.","market":"US","currency":"USD","type":"EQUITY","exchange":"NMS"},
    {"symbol":"TSLA","name":"Tesla Inc.","market":"US","currency":"USD","type":"EQUITY","exchange":"NMS"},
    {"symbol":"META","name":"Meta Platforms","market":"US","currency":"USD","type":"EQUITY","exchange":"NMS"},
    {"symbol":"NVDA","name":"NVIDIA Corp.","market":"US","currency":"USD","type":"EQUITY","exchange":"NMS"},
    {"symbol":"JPM","name":"JPMorgan Chase","market":"US","currency":"USD","type":"EQUITY","exchange":"NYQ"},
    {"symbol":"V","name":"Visa Inc.","market":"US","currency":"USD","type":"EQUITY","exchange":"NYQ"},
    {"symbol":"0700.HK","name":"Tencent Holdings","market":"HK","currency":"HKD","type":"EQUITY","exchange":"HKG"},
    {"symbol":"9988.HK","name":"Alibaba Group","market":"HK","currency":"HKD","type":"EQUITY","exchange":"HKG"},
    {"symbol":"600519.SS","name":"贵州茅台","market":"CN","currency":"CNY","type":"EQUITY","exchange":"SHH"},
    {"symbol":"000001.SZ","name":"平安银行","market":"CN","currency":"CNY","type":"EQUITY","exchange":"Shenzhen"},
    {"symbol":"BTC-USD","name":"Bitcoin USD","market":"CRYPTO","currency":"USD","type":"CRYPTOCURRENCY","exchange":"CCC"},
    {"symbol":"ETH-USD","name":"Ethereum USD","market":"CRYPTO","currency":"USD","type":"CRYPTOCURRENCY","exchange":"CCC"},
    {"symbol":"TSM","name":"Taiwan Semiconductor","market":"US","currency":"USD","type":"EQUITY","exchange":"NYQ"},
    {"symbol":"BABA","name":"Alibaba Group ADR","market":"US","currency":"USD","type":"EQUITY","exchange":"NYQ"},
    {"symbol":"NIO","name":"NIO Inc.","market":"US","currency":"USD","type":"EQUITY","exchange":"NMS"},
    {"symbol":"PDD","name":"Pinduoduo Inc.","market":"US","currency":"USD","type":"EQUITY","exchange":"NMS"},
    {"symbol":"AMD","name":"Advanced Micro Devices","market":"US","currency":"USD","type":"EQUITY","exchange":"NMS"},
]


def _detect_market(sym: str) -> str:
    sym = sym.upper()
    if ".HK" in sym:
        return "HK"
    if ".SS" in sym or ".SZ" in sym:
        return "CN"
    if ".T" in sym:
        return "JP"
    if ".AX" in sym:
        return "AU"
    if "-USD" in sym:
        return "CRYPTO"
    return "US"


# ─── 用户 API ───
@app.get("/api/users")
def list_users(db: Session = Depends(get_db)):
    return [{"id": u.id, "username": u.username} for u in db.query(User).all()]


# ─── 监控股票 API ───
@app.post("/api/watchlist")
def add_to_watchlist(symbol: str = Query(...), name: str = "",
                      market: str = "US", currency: str = "USD",
                      shares: int = Query(1), cost_price: float = Query(100.0),
                      buy_date: str = Query(""),
                      db: Session = Depends(get_db)):
    """添加股票到监控列表"""
    user = db.query(User).first()
    if not user:
        raise HTTPException(400, "无用户")
    # 解析买入日期
    trade_dt = date.today()
    if buy_date:
        from datetime import datetime as _dt
        try:
            trade_dt = _dt.strptime(buy_date[:10], "%Y-%m-%d").date()
        except Exception:
            pass
    existing = db.query(Stock).filter(
        Stock.user_id == user.id, Stock.symbol == symbol,
    ).first()
    if existing:
        if existing.is_active:
            raise HTTPException(400, "该股票已在监控列表中")
        # 之前删除过的，重新激活
        existing.is_active = True
        existing.name = name or symbol
        # 检查是否有持仓记录，没有则创建（用用户指定的参数）
        pos = db.query(Position).filter(Position.stock_id == existing.id).first()
        if pos:
            pos.quantity = Decimal(str(shares))
            pos.price = Decimal(str(cost_price))
            pos.trade_date = trade_dt
        else:
            db.add(Position(
                user_id=user.id, stock_id=existing.id,
                trade_date=trade_dt, quantity=Decimal(str(shares)),
                price=Decimal(str(cost_price)), fee=0, notes="用户添加",
            ))
        db.commit()
        stock = existing
        # 重新生成盈亏数据
        _regenerate_pnl(db, user.id, stock, symbol)
        return {"success": True, "stock_id": stock.id, "symbol": symbol, "reactivated": True}
    if not name:
        name = symbol
    stock = Stock(user_id=user.id, symbol=symbol, name=name,
                   market=market, currency=currency)
    db.add(stock)
    db.commit()

    # 添加持仓（使用用户指定参数）
    db.add(Position(
        user_id=user.id, stock_id=stock.id,
        trade_date=trade_dt, quantity=Decimal(str(shares)),
        price=Decimal(str(cost_price)), fee=0, notes="用户添加",
    ))
    db.commit()

    # 生成盈亏数据（从买入日起算）
    _regenerate_pnl(db, user.id, stock, symbol, Decimal(str(cost_price)), currency)

    return {"success": True, "stock_id": stock.id, "symbol": symbol}


def _regenerate_pnl(db, user_id, stock, symbol, price=None, currency=None):
    """按实际持仓生成模拟盈亏数据（从买入日起，随机游走生成连续价格）"""
    import random as _r
    _r.seed(hash(symbol) % (2**31))
    from datetime import date as dt_date, timedelta
    if price is None:
        price = Decimal("100")
    if currency is None:
        currency = stock.currency
    pos = db.query(Position).filter(
        Position.stock_id == stock.id,
    ).order_by(Position.trade_date.asc()).first()
    if not pos:
        return
    qty = float(pos.quantity or 1)
    buy_price = float(pos.price or 100)
    buy_date = pos.trade_date
    today = dt_date.today()

    # 从买入日向后生成随机游走价格
    dates = []
    d = buy_date
    while d <= today:
        if d.weekday() < 5:
            dates.append(d)
        d += timedelta(days=1)

    prev_close = buy_price
    for d in dates:
        change_pct = round(_r.uniform(-4, 4), 2)
        close_p = prev_close * (1 + change_pct / 100)
        total_cost = buy_price * qty
        mv = close_p * qty
        # pnl = 当日收盘计算的总盈亏（从买入价起算，用于持仓列表）
        pnl_val = mv - total_cost
        existing_pnl = db.query(DailyPnL).filter(
            DailyPnL.stock_id == stock.id,
            DailyPnL.calc_date == d,
        ).first()
        if not existing_pnl:
            db.add(DailyPnL(
                user_id=user_id, stock_id=stock.id, calc_date=d,
                close_price=round(close_p, 4),
                total_cost=round(total_cost, 4),
                market_value=round(mv, 4),
                pnl=round(pnl_val, 4),
                pnl_pct=round(change_pct, 4),
                currency=currency,
            ))
        else:
            # 已存在的真实数据不覆盖
            pass
        prev_close = close_p
    db.commit()


@app.get("/api/watchlist")
def get_watchlist(db: Session = Depends(get_db)):
    """获取监控列表及最新盈亏"""
    user = db.query(User).first()
    if not user:
        return {"code": 0, "data": []}
    stocks = db.query(Stock).filter(
        Stock.user_id == user.id, Stock.is_active == True,
    ).all()
    result = []
    for s in stocks:
        records = db.query(DailyPnL).filter(
            DailyPnL.stock_id == s.id,
        ).order_by(DailyPnL.calc_date.desc()).limit(2).all()
        latest = records[0] if len(records) > 0 else None
        prev = records[1] if len(records) > 1 else None
        has_price = db.query(DailyPrice).filter(
            DailyPrice.stock_id == s.id,
        ).first() is not None
        # 读取持仓股数
        pos = db.query(Position).filter(Position.stock_id == s.id).first()
        quantity = float(pos.quantity) if pos else 0
        today_change = None
        today_change_pct = None
        if latest and prev:
            today_change = float(latest.close_price) - float(prev.close_price)
            today_change_pct = (float(latest.close_price) / float(prev.close_price) - 1) * 100
        result.append({
            "stock_id": s.id,
            "symbol": s.symbol,
            "name": s.name,
            "market": s.market,
            "currency": s.currency,
            "latest_date": latest.calc_date.isoformat() if latest else None,
            "latest_price": float(latest.close_price) if latest else None,
            "prev_close": float(prev.close_price) if prev else None,
            "today_change": round(today_change, 4) if today_change is not None else None,
            "today_change_pct": round(today_change_pct, 4) if today_change_pct is not None else None,
            "latest_pnl": float(latest.pnl) if latest else None,
            "latest_pnl_pct": float(latest.pnl_pct) if latest else None,
            "total_cost": float(latest.total_cost) if latest else None,
            "market_value": float(latest.market_value) if latest else None,
            "quantity": quantity,
            "has_data": has_price,
        })
    return {"code": 0, "data": result}

@app.delete("/api/watchlist/{stock_id}")
def remove_from_watchlist(stock_id: int, db: Session = Depends(get_db)):
    """从监控列表移除"""
    stock = db.query(Stock).filter(Stock.id == stock_id).first()
    if not stock:
        raise HTTPException(404)
    stock.is_active = False
    db.commit()
    return {"success": True}


# ─── P&L 日历 API ───
@app.get("/api/pnl/portfolio")
def get_portfolio_pnl(user_id: int = Query(1), year: int = Query(0), month: int = Query(0), db: Session = Depends(get_db)):
    """聚合所有持仓的每日涨跌，返回组合级日盈亏（当日涨跌，非累计）"""
    from sqlalchemy import func as sf
    stocks = db.query(Stock).filter(Stock.user_id == user_id, Stock.is_active == True).all()
    if not stocks:
        return []
    stock_ids = [s.id for s in stocks]
    q = db.query(DailyPnL).filter(DailyPnL.stock_id.in_(stock_ids))
    if year and month:
        from datetime import date as dt_date
        start = dt_date(year, month, 1)
        if month == 12:
            end = dt_date(year + 1, 1, 1)
        else:
            end = dt_date(year, month + 1, 1)
        q = q.filter(DailyPnL.calc_date >= start, DailyPnL.calc_date < end)
    records = q.order_by(DailyPnL.calc_date.asc()).all()

    # 同时获取前一天的记录（用于计算首日涨跌）
    prev_records = {}
    if year and month:
        from datetime import date as dt_date, timedelta
        lead_start = dt_date(year, month, 1) - timedelta(days=7)  # 往前多取一周
        prev_q = db.query(DailyPnL).filter(
            DailyPnL.stock_id.in_(stock_ids),
            DailyPnL.calc_date >= lead_start,
            DailyPnL.calc_date < start,
        ).order_by(DailyPnL.calc_date.asc()).all()
        for r in prev_q:
            prev_records[r.stock_id] = r  # 循环取最后一个（最接近月初的）

    # 按 stock_id 分组，算每天涨跌（当日收盘 - 前日收盘）× 股数
    from collections import defaultdict
    stock_groups = defaultdict(list)
    for r in records:
        stock_groups[r.stock_id].append(r)

    daily_changes = defaultdict(lambda: {"pnl": 0.0, "count": 0, "win": 0})

    for sid, recs in stock_groups.items():
        # 按日期排序
        recs.sort(key=lambda x: x.calc_date)
        # 取前月的最后一条记录作为"前日"基准
        prev_close_for_first = None
        if sid in prev_records:
            prev_close_for_first = float(prev_records[sid].close_price)
        for i, r in enumerate(recs):
            d = r.calc_date.isoformat()
            close = float(r.close_price)
            # 股数 = 市值 / 收盘价
            qty = float(r.market_value) / float(r.close_price) if r.close_price else 0
            if qty == 0:
                qty = 1
            if prev_close_for_first is not None:
                # 有上月末收盘价，用其计算本月首日涨跌
                daily_pnl = (close - prev_close_for_first) * qty
                prev_close_for_first = None  # 只用一次
            elif i == 0:
                # 首日且无上月数据：从买入成本价算当日涨跌
                cost_price = float(r.total_cost) / qty if qty else 0
                daily_pnl = (close - cost_price) * qty if cost_price else 0
            else:
                # 后续每日：(当日收盘 - 前日收盘) × 股数
                prev_close = float(recs[i-1].close_price)
                daily_pnl = (close - prev_close) * qty
            daily_changes[d]["pnl"] += daily_pnl
            daily_changes[d]["count"] += 1
            if daily_pnl > 0:
                daily_changes[d]["win"] += 1

    result = []
    for d in sorted(daily_changes.keys()):
        info = daily_changes[d]
        result.append({
            "date": d,
            "pnl": round(info["pnl"], 2),
            "stock_count": info["count"],
            "win_count": info["win"],
        })
    return result


@app.get("/api/pnl/{stock_id}")
def get_pnl(stock_id: int, limit: int = Query(90, le=365), db: Session = Depends(get_db)):
    records = db.query(DailyPnL).filter(DailyPnL.stock_id == stock_id)\
        .order_by(DailyPnL.calc_date.desc()).limit(limit).all()
    return [{
        "date": r.calc_date.isoformat(),
        "pnl_pct": float(r.pnl_pct),
        "close_price": float(r.close_price),
        "pnl": float(r.pnl),
        "currency": r.currency,
    } for r in records]


# ─── 手动触发价格更新 ───
@app.post("/api/job/run")
def trigger_job(db: Session = Depends(get_db)):
    """手动触发：分别拉取A股收盘价和基金净值"""
    now = datetime.now()
    h = now.hour
    print(f"\n{'='*50}")
    print(f"  手动触发数据拉取: {now.strftime('%Y-%m-%d %H:%M')}")
    print(f"{'='*50}")
    from services import fetch_daily_prices, calculate_daily_pnl
    user = db.query(User).first()
    # 15:30后优先A股，否则全量
    if h >= 15:
        prices = fetch_daily_prices(db, markets=["SZ", "SH", "CN"])
        if prices and user:
            calculate_daily_pnl(db, user.id, date.today(), user.default_currency)
        print(f"  A股/ETF: 更新 {len(prices)} 只")
    if h >= 20 or h < 9:
        prices_f = fetch_daily_prices(db, markets=["OF"])
        if prices_f and user:
            calculate_daily_pnl(db, user.id, date.today(), user.default_currency)
        print(f"  基金: 更新 {len(prices_f)} 只")
    if h < 15:
        prices = fetch_daily_prices(db)
        if prices and user:
            calculate_daily_pnl(db, user.id, date.today(), user.default_currency)
        print(f"  全量: 更新 {len(prices)} 只")
    return {"success": True}

@app.get("/api/data_timestamps")
def get_data_timestamps(db: Session = Depends(get_db)):
    """返回各市场类型的最新数据时间戳"""
    from models import DailyPrice
    now = datetime.now()
    result = {}

    # A股/ETF 最新数据时间（15:00收市）
    latest_stock = db.query(DailyPrice).filter(
        DailyPrice.source.in_(["sina"])
    ).order_by(DailyPrice.trade_date.desc()).first()
    if latest_stock:
        result["stock"] = {
            "date": latest_stock.trade_date.isoformat(),
            "time": "15:00",
            "source": "sina",
            "note": "A股/ETF 收盘价",
        }
    else:
        result["stock"] = {"date": None, "time": "15:00", "source": "sina", "note": "A股/ETF 收盘价"}

    # 基金最新数据时间（20:00净值更新）
    latest_fund = db.query(DailyPrice).filter(
        DailyPrice.source.in_(["fundgz"])
    ).order_by(DailyPrice.trade_date.desc()).first()
    if latest_fund:
        result["fund"] = {
            "date": latest_fund.trade_date.isoformat(),
            "time": "20:00",
            "source": "fundgz",
            "note": "场外基金 净值",
        }
    else:
        result["fund"] = {"date": None, "time": "20:00", "source": "fundgz", "note": "场外基金 净值"}

    # 下次定时任务执行时间
    global SCHEDULER
    if SCHEDULER and SCHEDULER.running:
        next_stock = SCHEDULER.get_job("price_fetch_stock")
        next_fund = SCHEDULER.get_job("price_fetch_fund")
        result["next_stock"] = str(next_stock.next_run_time) if next_stock else None
        result["next_fund"] = str(next_fund.next_run_time) if next_fund else None
    else:
        result["next_stock"] = None
        result["next_fund"] = None

    return result

@app.delete("/api/vehicles/{item_id}")
def delete_vehicle(item_id: int, db: Session = Depends(get_db)):
    item = db.query(Vehicle).filter(Vehicle.id == item_id).first()
    if not item: raise HTTPException(404)
    db.delete(item); db.commit()
    return {"success": True}

# ─── 收藏品 CRUD ───
@app.post("/api/collectibles")
def add_collectible(user_id: int = Query(...), name: str = Query(...),
                     category: str = Query(...), series: str = "",
                     character_name: str = "", purchase_date: str = "",
                     purchase_price: float = 0, quantity: int = 1,
                     brand: str = "", scale: str = "",
                     limited_edition: bool = False, current_value: float = 0,
                     condition: str = "mint", storage_location: str = "",
                     notes: str = "", db: Session = Depends(get_db)):
    from datetime import date as dt_date
    c = Collectible(user_id=user_id, name=name, category=category,
                     series=series, character_name=character_name,
                     purchase_price=purchase_price or None,
                     current_value=current_value or None,
                     quantity=quantity, brand=brand, scale=scale,
                     limited_edition=limited_edition,
                     condition=condition, storage_location=storage_location,
                     purchase_date=dt_date.fromisoformat(purchase_date) if purchase_date else None,
                     notes=notes)
    db.add(c); db.commit(); db.refresh(c)
    return {"success": True, "collectible_id": c.id}

@app.get("/api/collectibles")
def list_collectibles(user_id: int = Query(...), db: Session = Depends(get_db)):
    items = db.query(Collectible).filter(Collectible.user_id == user_id).all()
    return [{"id": r.id, "name": r.name, "category": r.category,
             "series": r.series or "", "character_name": r.character_name or "",
             "purchase_price": float(r.purchase_price) if r.purchase_price else None,
             "current_value": float(r.current_value) if r.current_value else None,
             "quantity": r.quantity, "condition": r.condition,
             "brand": r.brand or "", "scale": r.scale or "",
             "limited_edition": r.limited_edition}
            for r in items]

@app.delete("/api/collectibles/{item_id}")
def delete_collectible(item_id: int, db: Session = Depends(get_db)):
    item = db.query(Collectible).filter(Collectible.id == item_id).first()
    if not item: raise HTTPException(404)
    db.delete(item); db.commit()
    return {"success": True}

# ─── 负债 CRUD ───
@app.post("/api/liabilities")
def add_liability(user_id: int = Query(...), name: str = Query(...),
                   type: str = Query(...), total_amount: float = Query(...),
                   remaining_amount: float = Query(...),
                   interest_rate: float = 0, start_date: str = "",
                   end_date: str = "", monthly_payment: float = 0,
                   notes: str = "", db: Session = Depends(get_db)):
    from datetime import date as dt_date
    l = Liability(user_id=user_id, name=name, type=type,
                   total_amount=total_amount, remaining_amount=remaining_amount,
                   interest_rate=interest_rate or None,
                   monthly_payment=monthly_payment or None,
                   start_date=dt_date.fromisoformat(start_date) if start_date else None,
                   end_date=dt_date.fromisoformat(end_date) if end_date else None,
                   notes=notes)
    db.add(l); db.commit(); db.refresh(l)
    return {"success": True, "liability_id": l.id}

@app.get("/api/liabilities")
def list_liabilities(user_id: int = Query(...), db: Session = Depends(get_db)):
    items = db.query(Liability).filter(Liability.user_id == user_id).all()
    return [{"id": r.id, "name": r.name, "type": r.type,
             "total_amount": float(r.total_amount),
             "remaining_amount": float(r.remaining_amount),
             "interest_rate": float(r.interest_rate) if r.interest_rate else None,
             "monthly_payment": float(r.monthly_payment) if r.monthly_payment else None,
             "start_date": r.start_date.isoformat() if r.start_date else None,
             "end_date": r.end_date.isoformat() if r.end_date else None}
            for r in items]

@app.delete("/api/liabilities/{item_id}")
def delete_liability(item_id: int, db: Session = Depends(get_db)):
    item = db.query(Liability).filter(Liability.id == item_id).first()
    if not item: raise HTTPException(404)
    db.delete(item); db.commit()
    return {"success": True}


# ─── 记账 CRUD ───
INCOME_CATEGORIES = ["工资","奖金","投资收益","兼职","红包","其他收入"]
EXPENSE_CATEGORIES = ["餐饮","交通","购物","住房","娱乐","医疗","教育","通讯","日用品","服饰","美容","宠物","旅行","人情","其他支出"]

@app.post("/api/transactions")
def add_transaction(user_id: int = Query(...), tx_date: str = Query(...),
                     tx_type: str = Query(...), category: str = Query(...),
                     amount: float = Query(...), notes: str = "",
                     db: Session = Depends(get_db)):
    from datetime import date as dt_date
    t = Transaction(user_id=user_id, tx_date=dt_date.fromisoformat(tx_date),
                     tx_type=tx_type, category=category, amount=amount, notes=notes)
    db.add(t); db.commit(); db.refresh(t)
    return {"success": True, "tx_id": t.id}

@app.get("/api/transactions")
def list_transactions(user_id: int = Query(...), year: int = None, month: int = None,
                       db: Session = Depends(get_db)):
    q = db.query(Transaction).filter(Transaction.user_id == user_id)
    if year and month:
        from datetime import date as dt_date
        q = q.filter(Transaction.tx_date >= dt_date(year, month, 1),
                     Transaction.tx_date < dt_date(year + (month//12), (month%12)+1, 1))
    items = q.order_by(Transaction.tx_date.desc()).all()
    return [{"id": r.id, "tx_date": r.tx_date.isoformat(), "tx_type": r.tx_type,
             "category": r.category, "amount": float(r.amount), "notes": r.notes or ""}
            for r in items]

@app.delete("/api/transactions/{tx_id}")
def delete_transaction(tx_id: int, db: Session = Depends(get_db)):
    t = db.query(Transaction).filter(Transaction.id == tx_id).first()
    if not t: raise HTTPException(404)
    db.delete(t); db.commit()
    return {"success": True}

@app.post("/api/seed_transactions")
def seed_transactions(db: Session = Depends(get_db)):
    """填充示例记账数据"""
    from datetime import date as dt_date, timedelta
    import random as _r
    _r.seed(123)
    user = db.query(User).first()
    if not user: return {"error": "无用户"}
    if db.query(Transaction).filter(Transaction.user_id == user.id).count() > 0:
        return {"already_seeded": True}
    today = dt_date.today()
    cats_income = ["工资","投资收益","兼职","奖金","红包"]
    cats_expense = ["餐饮","交通","购物","娱乐","日用品","服饰","美容","宠物","旅行","通讯","医疗","教育","居住"]
    for days_ago in range(60):
        d = today - timedelta(days=days_ago)
        # 工资每月15号发
        if d.day == 15:
            db.add(Transaction(user_id=user.id, tx_date=d, tx_type="income",
                    category="工资", amount=_r.randint(15000, 25000), notes="月薪"))
        # 日常支出每天2-4笔
        for _ in range(_r.randint(2, 4)):
            cat = _r.choice(cats_expense)
            amt = round(_r.uniform(10, 500), 2)
            notes = ""
            if cat == "餐饮": notes = _r.choice(["午餐","晚餐","咖啡","外卖","早餐"])
            elif cat == "交通": notes = _r.choice(["地铁","打车","公交","加油","停车费"])
            elif cat == "购物": notes = _r.choice(["超市","网购","水果","零食"])
            elif cat == "娱乐": notes = _r.choice(["电影","游戏","KTV","剧本杀"])
            elif cat == "日用品": notes = _r.choice(["纸巾","洗护","厨房用品"])
            elif cat == "服饰": notes = _r.choice(["衣服","鞋子","包包"])
            elif cat == "美容": notes = _r.choice(["理发","护肤","美甲"])
            elif cat == "宠物": notes = _r.choice(["猫粮","狗粮","疫苗","宠物用品"])
            elif cat == "旅行": notes = _r.choice(["机票","酒店","门票","餐饮"])
            elif cat == "通讯": notes = _r.choice(["话费","流量包"])
            elif cat == "医疗": notes = _r.choice(["挂号","买药","体检"])
            elif cat == "教育": notes = _r.choice(["课程","书籍","培训"])
            elif cat == "居住": notes = _r.choice(["房租","水电","物业","维修"])
            db.add(Transaction(user_id=user.id, tx_date=d, tx_type="expense",
                    category=cat, amount=amt, notes=notes))
        # 偶尔收入
        if _r.random() < 0.1:
            db.add(Transaction(user_id=user.id, tx_date=d, tx_type="income",
                    category=_r.choice(cats_income), amount=round(_r.uniform(500, 5000), 2), notes=""))
    db.commit()
    return {"success": True}


# ─── 净资产总览 ───
@app.get("/api/networth/{user_id}")
def get_networth(user_id: int, db: Session = Depends(get_db)):
    """计算并返回用户净资产总览"""
    from sqlalchemy import func as sf
    user = db.query(User).filter(User.id == user_id).first()
    if not user: raise HTTPException(404)

    # 股票市值
    latest_pnl = db.query(DailyPnL).filter(DailyPnL.user_id == user_id)\
        .order_by(DailyPnL.calc_date.desc()).first()
    stocks_val = 0
    if latest_pnl:
        aggr = db.query(sf.sum(DailyPnL.market_value)).filter(
            DailyPnL.user_id == user_id, DailyPnL.calc_date == latest_pnl.calc_date).scalar()
        stocks_val = float(aggr) if aggr else 0

    props_val = float(db.query(sf.sum(Property.current_value)).filter(
        Property.user_id == user_id).scalar() or 0)
    vehs_val = float(db.query(sf.sum(Vehicle.current_value)).filter(
        Vehicle.user_id == user_id).scalar() or 0)
    coll_val = float(db.query(sf.sum(Collectible.current_value)).filter(
        Collectible.user_id == user_id).scalar() or 0)
    liab_val = float(db.query(sf.sum(Liability.remaining_amount)).filter(
        Liability.user_id == user_id).scalar() or 0)

    total_assets = stocks_val + props_val + vehs_val + coll_val
    net_worth = total_assets - liab_val

    return {
        "total_assets": round(total_assets, 2),
        "total_liabilities": round(liab_val, 2),
        "net_worth": round(net_worth, 2),
        "stocks_value": round(stocks_val, 2),
        "properties_value": round(props_val, 2),
        "vehicles_value": round(vehs_val, 2),
        "collectibles_value": round(coll_val, 2),
        "currency": user.default_currency,
    }

# ─── 一键填充示例数据 ───
@app.post("/api/add_fund")
def add_fund(code: str = Query(...), db: Session = Depends(get_db)):
    """手动添加一只场外基金到数据库（按代码从天天基金获取名称）"""
    user = db.query(User).first()
    if not user:
        return {"error": "无用户"}
    existing = db.query(Stock).filter(
        Stock.user_id == user.id, Stock.symbol == code,
    ).first()
    if existing:
        return {"success": True, "symbol": code, "name": existing.name, "already_existed": True}
    import requests as _req
    sess = _req.Session()
    sess.trust_env = False
    try:
        r = sess.get(f"https://fundgz.1234567.com.cn/js/{code}.js",
                     headers={"Referer": "https://fund.eastmoney.com"}, timeout=10)
        txt = r.text.strip()
        if "jsonpgz(" not in txt:
            return {"error": f"未找到基金 {code}"}
        import json as _json
        data = _json.loads(txt[txt.index("(")+1:txt.rindex(")")])
        name = data.get("name", code)
    except Exception as e:
        return {"error": f"查询失败: {e}"}
    db.add(Stock(user_id=user.id, symbol=code, name=name, market="OF", currency="CNY", is_active=False))
    db.commit()
    return {"success": True, "symbol": code, "name": name}


@app.post("/api/seed_funds")
def seed_funds(db: Session = Depends(get_db)):
    """拉取全量场外基金到数据库"""
    user = db.query(User).first()
    if not user:
        return {"error": "无用户"}
    uid = user.id
    import akshare as ak
    try:
        df = ak.fund_info_index_em()
    except Exception as e:
        return {"error": f"拉取基金列表失败: {e}"}
    added = 0
    skipped = 0
    errors = 0
    for _, row in df.iterrows():
        code = str(row["基金代码"]).strip()
        name = str(row["基金名称"]).strip()
        if not code or not name:
            continue
        existing = db.query(Stock).filter(
            Stock.user_id == uid, Stock.symbol == code,
        ).first()
        if existing:
            skipped += 1
            continue
        try:
            db.add(Stock(
                user_id=uid, symbol=code, name=name,
                market="OF", currency="CNY", is_active=False,
            ))
            db.flush()
            added += 1
        except Exception:
            db.rollback()
            errors += 1
            continue
    db.commit()
    total = db.query(Stock).filter(
        Stock.user_id == uid, Stock.market == "OF",
    ).count()
    return {"success": True, "added": added, "skipped": skipped, "errors": errors, "total_funds": total}


@app.post("/api/seed_etfs")
def seed_etfs(db: Session = Depends(get_db)):
    """拉取全量 A 股 ETF 到数据库"""
    user = db.query(User).first()
    if not user:
        return {"error": "无用户"}
    uid = user.id
    import akshare as ak
    try:
        df = ak.fund_etf_spot_em()
    except Exception as e:
        return {"error": f"拉取ETF列表失败: {e}"}
    added = 0
    skipped = 0
    for _, row in df.iterrows():
        code = str(row["代码"])
        name = str(row["名称"])
        existing = db.query(Stock).filter(
            Stock.user_id == uid, Stock.symbol == code,
        ).first()
        if existing:
            skipped += 1
            continue
        # 判定交易所
        market = "SH" if code.startswith(("5", "6", "9")) else "SZ"
        db.add(Stock(
            user_id=uid, symbol=code, name=name,
            market=market, currency="CNY", is_active=False,
        ))
        added += 1
    db.commit()
    total = db.query(Stock).filter(
        Stock.user_id == uid,
        Stock.symbol.in_([str(r["代码"]) for _, r in df.iterrows()]),
    ).count()
    return {"success": True, "added": added, "skipped": skipped, "total_etfs": total}


@app.post("/api/seed_assets")
def seed_assets(db: Session = Depends(get_db)):
    from datetime import date as dt_date
    user = db.query(User).first()
    if not user:
        return {"error": "无用户"}
    uid = user.id

    # 房产
    if db.query(Property).filter(Property.user_id == uid).count() == 0:
        db.add(Property(user_id=uid, name="北京朝阳区住宅", address="北京市朝阳区望京",
                         purchase_date=dt_date(2020,6,1), purchase_price=4500000, area=120,
                         current_value=5200000, last_valuation_date=dt_date(2026,6,1), mortgage_balance=1800000))
        db.add(Property(user_id=uid, name="上海浦东新区公寓", address="上海市浦东新区",
                         purchase_date=dt_date(2022,3,1), purchase_price=3800000, area=95,
                         current_value=4000000, last_valuation_date=dt_date(2026,5,15), mortgage_balance=2000000))

    # 车辆
    if db.query(Vehicle).filter(Vehicle.user_id == uid).count() == 0:
        db.add(Vehicle(user_id=uid, name="Tesla Model 3", license_plate="京A12345",
                        purchase_date=dt_date(2023,8,1), purchase_price=280000,
                        current_value=220000, last_valuation_date=dt_date(2026,6,1), loan_balance=80000))
        db.add(Vehicle(user_id=uid, name="Toyota Camry", license_plate="京B67890",
                        purchase_date=dt_date(2021,5,1), purchase_price=200000,
                        current_value=130000, last_valuation_date=dt_date(2026,4,1), loan_balance=0))

    # 收藏品
    if db.query(Collectible).filter(Collectible.user_id == uid).count() == 0:
        db.add(Collectible(user_id=uid, name="初音未来 1/7 手办", category="手办",
                series="初音未来", brand="Good Smile", scale="1/7",
                purchase_date=dt_date(2025,12,1), purchase_price=1500, quantity=1,
                current_value=1800, last_valuation_date=dt_date(2026,5,1),
                condition="mint", storage_location="展示柜A"))
        db.add(Collectible(user_id=uid, name="EVA 初号机 限定版", category="模型",
                series="EVA", character_name="初号机",
                purchase_date=dt_date(2026,1,15), purchase_price=3500, quantity=1,
                brand="Bandai", scale="1/6", limited_edition=True, edition_number="0123/5000",
                current_value=4200, last_valuation_date=dt_date(2026,5,1),
                condition="excellent", storage_location="展示柜B"))

    # 负债
    if db.query(Liability).filter(Liability.user_id == uid).count() == 0:
        db.add(Liability(user_id=uid, name="房贷-北京", type="mortgage",
                total_amount=3800000, remaining_amount=1800000, interest_rate=4.2,
                start_date=dt_date(2020,6,1), end_date=dt_date(2050,6,1), monthly_payment=18000))
        db.add(Liability(user_id=uid, name="车贷-Tesla", type="car_loan",
                total_amount=150000, remaining_amount=80000, interest_rate=3.8,
                start_date=dt_date(2023,8,1), end_date=dt_date(2028,8,1), monthly_payment=2800))

    db.commit()
    return {"success": True}


# ─── 固定资产 API ───
@app.get("/api/properties")
def list_properties(db: Session = Depends(get_db)):
    user = db.query(User).first()
    if not user: return {"data": []}
    props = db.query(Property).filter(Property.user_id == user.id).order_by(Property.created_at.desc()).all()
    return {"data": [{
        "id": p.id, "name": p.name, "address": p.address,
        "purchase_date": str(p.purchase_date) if p.purchase_date else "",
        "purchase_price": float(p.purchase_price) if p.purchase_price else 0,
        "area": float(p.area) if p.area else 0,
        "current_value": float(p.current_value) if p.current_value else 0,
        "last_valuation_date": str(p.last_valuation_date) if p.last_valuation_date else "",
        "mortgage_balance": float(p.mortgage_balance) if p.mortgage_balance else 0,
        "notes": p.notes or "",
    } for p in props]}

@app.post("/api/properties")
def add_property(
    name: str = Query(), address: str = Query(""), purchase_date: str = Query(""),
    purchase_price: float = Query(0), area: float = Query(0),
    current_value: float = Query(0), mortgage_balance: float = Query(0), notes: str = Query(""),
    db: Session = Depends(get_db),
):
    user = db.query(User).first()
    if not user: raise HTTPException(400, "无用户")
    p = Property(user_id=user.id, name=name, address=address, purchase_price=purchase_price,
                 area=area, current_value=current_value, mortgage_balance=mortgage_balance, notes=notes)
    if purchase_date: p.purchase_date = date.fromisoformat(purchase_date)
    if current_value: p.last_valuation_date = date.today()
    db.add(p); db.commit()
    return {"id": p.id}

@app.put("/api/properties/{pid}")
def update_property(pid: int,
    name: str = Query(None), address: str = Query(None), purchase_date: str = Query(None),
    purchase_price: float = Query(None), area: float = Query(None),
    current_value: float = Query(None), mortgage_balance: float = Query(None),
    notes: str = Query(None), db: Session = Depends(get_db),
):
    p = db.query(Property).filter(Property.id == pid).first()
    if not p: raise HTTPException(404, "不存在")
    if name is not None: p.name = name
    if address is not None: p.address = address
    if purchase_price is not None: p.purchase_price = purchase_price
    if area is not None: p.area = area
    if current_value is not None: p.current_value = current_value; p.last_valuation_date = date.today()
    if mortgage_balance is not None: p.mortgage_balance = mortgage_balance
    if notes is not None: p.notes = notes
    if purchase_date: p.purchase_date = date.fromisoformat(purchase_date)
    db.commit()
    return {"id": p.id}

@app.delete("/api/properties/{pid}")
def delete_property(pid: int, db: Session = Depends(get_db)):
    p = db.query(Property).filter(Property.id == pid).first()
    if not p: raise HTTPException(404, "不存在")
    db.delete(p); db.commit()
    return {"ok": True}


@app.get("/api/vehicles")
def list_vehicles(db: Session = Depends(get_db)):
    user = db.query(User).first()
    if not user: return {"data": []}
    vehs = db.query(Vehicle).filter(Vehicle.user_id == user.id).order_by(Vehicle.created_at.desc()).all()
    return {"data": [{
        "id": v.id, "name": v.name, "license_plate": v.license_plate or "",
        "purchase_date": str(v.purchase_date) if v.purchase_date else "",
        "purchase_price": float(v.purchase_price) if v.purchase_price else 0,
        "current_value": float(v.current_value) if v.current_value else 0,
        "last_valuation_date": str(v.last_valuation_date) if v.last_valuation_date else "",
        "loan_balance": float(v.loan_balance) if v.loan_balance else 0,
        "notes": v.notes or "",
    } for v in vehs]}

@app.post("/api/vehicles")
def add_vehicle(
    name: str = Query(), license_plate: str = Query(""), purchase_date: str = Query(""),
    purchase_price: float = Query(0), current_value: float = Query(0),
    loan_balance: float = Query(0), notes: str = Query(""), db: Session = Depends(get_db),
):
    user = db.query(User).first()
    if not user: raise HTTPException(400, "无用户")
    v = Vehicle(user_id=user.id, name=name, license_plate=license_plate,
                purchase_price=purchase_price, current_value=current_value,
                loan_balance=loan_balance, notes=notes)
    if purchase_date: v.purchase_date = date.fromisoformat(purchase_date)
    if current_value: v.last_valuation_date = date.today()
    db.add(v); db.commit()
    return {"id": v.id}

@app.put("/api/vehicles/{vid}")
def update_vehicle(vid: int,
    name: str = Query(None), license_plate: str = Query(None),
    purchase_date: str = Query(None), purchase_price: float = Query(None),
    current_value: float = Query(None), loan_balance: float = Query(None),
    notes: str = Query(None), db: Session = Depends(get_db),
):
    v = db.query(Vehicle).filter(Vehicle.id == vid).first()
    if not v: raise HTTPException(404, "不存在")
    if name is not None: v.name = name
    if license_plate is not None: v.license_plate = license_plate
    if purchase_price is not None: v.purchase_price = purchase_price
    if current_value is not None: v.current_value = current_value; v.last_valuation_date = date.today()
    if loan_balance is not None: v.loan_balance = loan_balance
    if notes is not None: v.notes = notes
    if purchase_date: v.purchase_date = date.fromisoformat(purchase_date)
    db.commit()
    return {"id": v.id}

@app.delete("/api/vehicles/{vid}")
def delete_vehicle(vid: int, db: Session = Depends(get_db)):
    v = db.query(Vehicle).filter(Vehicle.id == vid).first()
    if not v: raise HTTPException(404, "不存在")
    db.delete(v); db.commit()
    return {"ok": True}


# ─── 前端页面路由 ───
@app.get("/", response_class=HTMLResponse)
def index():
    return render("pages/overview.html", page="overview", page_title="主仪表盘", page_subtitle="今日资产概览")

@app.get("/overview", response_class=HTMLResponse)
def page_overview():
    return render("pages/overview.html", page="overview", page_title="主仪表盘", page_subtitle="今日资产概览")

@app.get("/investment", response_class=HTMLResponse)
def page_investment():
    return render("pages/investment.html", page="investment", page_title="投资管理", page_subtitle="持仓与收益监控")

@app.get("/assets", response_class=HTMLResponse)
def page_assets():
    return render("pages/assets.html", page="assets", page_title="固定资产", page_subtitle="房产与车辆资产")

@app.get("/ledger", response_class=HTMLResponse)
def page_ledger():
    return render("pages/ledger.html", page="ledger", page_title="收支记账", page_subtitle="记录日常流水")


# ─── 导入账单（OCR + 解析 + 入库） ───

@app.get("/import_bill")
def import_bill_page():
    """导入账单页面"""
    return render("pages/import_bill.html", page="import_bill",
                   page_title="导入账单", page_subtitle="截图上传 → 自动识别 → 确认入库")


@app.post("/api/bill/parse")
async def bill_parse(file: UploadFile = File(...)):
    """上传账单截图 → 腾讯云OCR → 结构化解析 → 返回交易列表"""
    import base64
    import json as json_mod
    import tempfile
    
    content = await file.read()
    
    # 1. 腾讯云 OCR 识别
    try:
        from tencentcloud.common import credential
        from tencentcloud.common.profile.client_profile import ClientProfile
        from tencentcloud.common.profile.http_profile import HttpProfile
        from tencentcloud.ocr.v20181119 import ocr_client, models
        
        secret_id = os.getenv('TENCENT_SECRET_ID', '')
        secret_key = os.getenv('TENCENT_SECRET_KEY', '')
        if not secret_id or not secret_key:
            env_file = os.path.join(os.path.dirname(__file__), '.env')
            if os.path.exists(env_file):
                with open(env_file, 'r', encoding='utf-8') as f:
                    for line in f:
                        line = line.strip()
                        if not line or line.startswith('#') or '=' not in line:
                            continue
                        k, v = line.split('=', 1)
                        if k.strip() == 'TENCENT_SECRET_ID':
                            secret_id = v.strip()
                        elif k.strip() == 'TENCENT_SECRET_KEY':
                            secret_key = v.strip()
        
        if not secret_id or not secret_key:
            return {"success": False, "error": "未配置腾讯云 API 密钥"}
        
        cred_obj = credential.Credential(secret_id, secret_key)
        httpProfile = HttpProfile()
        httpProfile.endpoint = "ocr.tencentcloudapi.com"
        clientProfile = ClientProfile()
        clientProfile.httpProfile = httpProfile
        client = ocr_client.OcrClient(cred_obj, "ap-guangzhou", clientProfile)
        
        image_base64 = base64.b64encode(content).decode('utf-8')
        req = models.GeneralBasicOCRRequest()
        req.from_json_string(json_mod.dumps({"ImageBase64": image_base64}))
        
        print("  📷 账单识别：正在调用腾讯云 OCR...")
        resp = client.GeneralBasicOCR(req)
        result = json_mod.loads(resp.to_json_string())
        text_detections = result.get('TextDetections', [])
        
        # 提取所有文本行
        raw_lines = []
        for item in text_detections:
            raw_lines.append(item.get('DetectedText', ''))
        
        print(f"  ✓ OCR 识别完成，共 {len(raw_lines)} 行文本")
        
    except Exception as e:
        print(f"  ✗ 腾讯云 OCR 失败: {e}")
        return {"success": False, "error": f"OCR 识别失败: {str(e)}"}
    
    # 2. 结构化解析
    try:
        parsed = parse_bill(raw_lines)
        if not parsed.get("success"):
            return {
                "success": False,
                "error": parsed.get("error", "无法解析该账单格式"),
                "raw_text": "\n".join(raw_lines),
                "detected_type": parsed.get("bill_type", "unknown"),
            }
        
        # 补充原始文本（用于调试）
        parsed["raw_text"] = "\n".join(raw_lines)
        print(f"  ✓ 解析完成，共 {len(parsed['transactions'])} 笔交易")
        return parsed
        
    except Exception as e:
        print(f"  ✗ 解析失败: {e}")
        return {"success": False, "error": f"解析失败: {str(e)}", "raw_text": "\n".join(raw_lines)}


@app.post("/api/bill/import")
def bill_import(data: dict = Body(...), db: Session = Depends(get_db)):
    """确认导入交易到记账系统"""
    transactions = data.get("transactions", [])
    
    if not transactions:
        return {"success": False, "error": "没有交易数据"}
    
    user = db.query(User).first()
    if not user:
        return {"success": False, "error": "无用户"}
    
    from datetime import date as dt_date
    imported = 0
    errors = []
    
    for tx in transactions:
        merchant = tx.get("merchant", "").strip()
        amount = tx.get("amount", 0)
        date_str = tx.get("date", "")
        time_str = tx.get("time", "")
        
        if not merchant or not date_str:
            errors.append(f"商户/日期缺失: {merchant}")
            continue
        
        try:
            # 解析日期
            from datetime import date as dt_date
            parts = date_str.split("-")
            tx_date = dt_date(int(parts[0]), int(parts[1]), int(parts[2]))
            
            # 判断收支类型
            tx_type = "expense" if amount < 0 else "income"
            abs_amount = abs(amount)
            
            # 自动归类（根据商户名关键词）
            category = "其他"
            merchant_lower = merchant.lower()
            if any(k in merchant for k in ["餐饮", "烤肉", "零食", "便利店", "超市", "生鲜", "水果", "外卖"]):
                category = "餐饮"
            elif any(k in merchant for k in ["移动", "联通", "电信", "话费"]):
                category = "通讯"
            elif any(k in merchant for k in ["拼多多", "淘宝", "京东", "天猫", "电商"]):
                category = "购物"
            elif any(k in merchant for k in ["滴滴", "打车", "地铁", "公交", "油站", "高铁"]):
                category = "交通"
            elif any(k in merchant for k in ["理发", "美容", "美发"]):
                category = "生活服务"
            
            # 写入 Transaction 表
            db.add(Transaction(
                user_id=user.id,
                tx_date=tx_date,
                tx_type=tx_type,
                category=category,
                amount=abs_amount,
                notes=f"[自动导入] {merchant}",
            ))
            imported += 1
            
        except Exception as e:
            errors.append(f"导入失败: {merchant} - {str(e)}")
    
    if imported > 0:
        db.commit()
    
    return {
        "success": True,
        "imported": imported,
        "total": len(transactions),
        "errors": errors[:5] if errors else [],
    }


# ─── CSV 导入导出 ───

@app.post("/api/csv/parse")
async def csv_parse(file: UploadFile = File(...)):
    """上传 CSV 文件 → 解析 → 返回交易列表"""
    content = await file.read()
    
    # 校验文件扩展名
    if not file.filename.lower().endswith('.csv'):
        return {"success": False, "error": "请上传 .csv 格式的文件"}
    
    # 解析
    result = parse_csv_content(content)
    return result


@app.post("/api/csv/import")
async def csv_import(data: dict = Body(...), db: Session = Depends(get_db)):
    """确认导入 CSV 交易到记账系统"""
    transactions = data.get("transactions", [])
    if not transactions:
        return {"success": False, "error": "没有交易数据"}
    
    user = db.query(User).first()
    if not user:
        return {"success": False, "error": "无用户"}
    
    from datetime import date as dt_date
    imported = 0
    errors = []
    target_year = 0
    target_month = 0
    
    for tx in transactions:
        try:
            date_str = tx.get("日期", "")
            merchant = tx.get("交易对方", "")
            desc = tx.get("描述", "")
            # 优先使用 _cat_key（系统分类键），否则用中文分类名
            category = tx.get("_cat_key", "") or tx.get("分类", "other")
            amount = tx.get("金额", 0)
            
            if not date_str or not merchant:
                errors.append(f"日期或交易对方缺失: {merchant}")
                continue
            
            # 解析日期（支持多种格式）
            date_str = str(date_str).strip()
            # 先去掉时分秒（否则会和日期数字粘在一起）
            date_str = date_str.split(' ')[0].split('T')[0]
            # 2026/7/2 → 2026-07-02
            date_str = date_str.replace('/', '-')
            # 2026年7月2日 → 2026-7-2
            date_str = date_str.replace('年', '-').replace('月', '-').replace('日', '')
            
            parts = date_str.split("-")
            if len(parts) < 3:
                errors.append(f"无法解析日期: {tx.get('日期', '')}")
                continue
            tx_date = dt_date(int(parts[0]), int(parts[1]), int(parts[2]))
            
            # 记录第一个交易的月份（用于前端导航）
            if target_year == 0:
                target_year = tx_date.year
                target_month = tx_date.month
    
            # 金额正负决定收支类型
            tx_type = "income" if amount >= 0 else "expense"
            abs_amount = abs(amount)
            
            # 写入 Transaction 表
            notes_parts = []
            if merchant:
                notes_parts.append(merchant)
            if desc:
                notes_parts.append(desc)
            
            db.add(Transaction(
                user_id=user.id,
                tx_date=tx_date,
                tx_type=tx_type,
                category=category,
                amount=abs_amount,
                notes=" | ".join(notes_parts) if notes_parts else "[CSV导入]",
            ))
            imported += 1
            
        except Exception as e:
            errors.append(f"导入失败: {str(e)[:50]}")
    
    if imported > 0:
        db.commit()
    
    return {
        "success": True,
        "imported": imported,
        "total": len(transactions),
        "errors": errors[:5] if errors else [],
        "target_year": target_year,
        "target_month": target_month,
    }


@app.get("/api/csv/export")
def csv_export(year: int = 0, month: int = 0, db: Session = Depends(get_db)):
    """导出交易为 CSV"""
    from datetime import date as dt_date
    
    user = db.query(User).first()
    if not user:
        return {"success": False, "error": "无用户"}
    
    query = db.query(Transaction).filter(Transaction.user_id == user.id)
    
    if year > 0:
        if month > 0:
            query = query.filter(
                Transaction.tx_date >= dt_date(year, month, 1),
                Transaction.tx_date < dt_date(year + (month // 12), (month % 12) + 1, 1),
            )
        else:
            query = query.filter(
                Transaction.tx_date >= dt_date(year, 1, 1),
                Transaction.tx_date < dt_date(year + 1, 1, 1),
            )
    
    transactions = query.order_by(Transaction.tx_date.desc()).all()
    
    # 转换为标准格式
    rows = []
    for tx in transactions:
        amount = tx.amount
        if tx.tx_type == "expense":
            amount = -amount
        
        # 从 notes 中拆分交易对方和描述
        notes = tx.notes or ""
        merchant = notes
        desc = ""
        if " | " in notes:
            parts = notes.split(" | ", 1)
            merchant = parts[0]
            desc = parts[1]
        
        rows.append({
            "日期": tx.tx_date.strftime("%Y-%m-%d"),
            "交易对方": merchant,
            "描述": desc,
            "分类": tx.category or "其他",
            "金额": amount,
        })
    
    csv_text = generate_csv(rows)
    
    from fastapi.responses import StreamingResponse
    import io as io_mod
    
    return StreamingResponse(
        io_mod.StringIO(csv_text),
        media_type="text/csv",
        headers={
            "Content-Disposition": f"attachment; filename=transactions_{year or 'all'}.csv",
        },
    )


if __name__ == "__main__":
    print("=" * 50)
    print("  WealthCore | 资产管理平台")
    print("  端口: 5099")
    print("=" * 50)
    uvicorn.run(app, host="127.0.0.1", port=5099)
