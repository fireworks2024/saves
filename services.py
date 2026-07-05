# -*- coding: utf-8 -*-
"""
业务服务层：yfinance 数据抓取、盈亏计算、汇率获取
"""
import yfinance as yf
from datetime import date, timedelta, datetime
from decimal import Decimal
from sqlalchemy.orm import Session
from models import Stock, Position, DailyPrice, DailyPnL, ExchangeRate, User

# ── 市场后缀映射 ──
MARKET_SUFFIX = {"US": "", "HK": ".HK", "JP": ".T", "AU": ".AX", "CN": ""}
MARKET_CURRENCY = {"US": "USD", "HK": "HKD", "JP": "JPY", "AU": "AUD", "CN": "CNY"}

# 需要后缀的交易所
NEEDS_SUFFIX = [".HK", ".T", ".AX"]


def _yfinance_symbol(stock: Stock) -> str:
    """将内部 stock 转为 yfinance 可识别的符号"""
    sym = stock.symbol.upper()
    # 如果已经带后缀则不追加
    for suf in NEEDS_SUFFIX:
        if sym.endswith(suf):
            return sym
    # A 股自动判定交易所后缀
    market = stock.market.upper()
    if market in ("CN", "SZ", "SH"):
        if sym.startswith(("6", "9")):
            return sym + ".SS"
        elif sym.startswith(("0", "2", "3")):
            return sym + ".SZ"
        elif sym.startswith(("4", "8")):
            return sym + ".BJ"
        else:
            return sym + ".SZ"
    if market == "SZ":
        return sym + ".SZ"
    if market == "SH":
        return sym + ".SS"
    suffix = MARKET_SUFFIX.get(stock.market, "")
    return sym + suffix


# ════════════════════════════════════════════════════════════════
#  1. 每日价格抓取
# ════════════════════════════════════════════════════════════════
def fetch_daily_prices(db: Session, target_date: date = None, markets: list = None) -> dict:
    """
    抓取所有活跃股票/基金在 target_date 的收盘价/净值。
    A 股/ETF使用新浪财经，场外基金使用天天基金接口。
    参数 markets: 过滤市场类型，如 ["SZ","SH","CN"] 仅拉A股, ["OF"] 仅拉基金。
                  为 None 则拉取全部活跃持仓。
    返回 {symbol: close_price} 字典。
    """
    if target_date is None:
        target_date = date.today()

    q = db.query(Stock).filter(Stock.is_active == True)
    if markets:
        q = q.filter(Stock.market.in_(markets))
    stocks = q.all()
    results = {}

    for stock in stocks:
        market = stock.market.upper()
        if market == "OF":
            # ── 场外基金：使用天天基金实时估算净值 ──
            try:
                import requests as _req
                sess = _req.Session()
                sess.trust_env = False
                url = f"https://fundgz.1234567.com.cn/js/{stock.symbol}.js"
                r = sess.get(url, headers={"Referer": "https://fund.eastmoney.com"}, timeout=10)
                if r.status_code != 200:
                    print(f"  ⚠ {stock.symbol} 天天基金返回 {r.status_code}")
                    continue
                # 解析: jsonpgz({"fundcode":"...","gsz":"5.5615","gztime":"..."});
                txt = r.text.strip()
                if not txt or "jsonpgz(" not in txt:
                    print(f"  ⚠ {stock.symbol} 天天基金格式异常")
                    continue
                import json as _json
                data_str = txt[txt.index("(")+1:txt.rindex(")")]
                data = _json.loads(data_str)
                gsz = data.get("gsz", "0")
                gztime = data.get("gztime", "")
                close_val = round(float(gsz), 4) if gsz else 0
                if close_val <= 0:
                    print(f"  ⚠ {stock.symbol} 估算净值为0,跳过")
                    continue
                results[stock.symbol] = close_val
                existing = db.query(DailyPrice).filter(
                    DailyPrice.stock_id == stock.id,
                    DailyPrice.trade_date == target_date,
                ).first()
                if existing:
                    existing.close_price = close_val
                else:
                    db.add(DailyPrice(
                        stock_id=stock.id, trade_date=target_date,
                        close_price=close_val, currency=stock.currency,
                        source="fundgz",
                    ))
                db.commit()
                print(f"  ✓ {stock.symbol}  {close_val} CNY (fundgz)")
            except Exception as e:
                db.rollback()
                print(f"  ✗ {stock.symbol} 天天基金失败: {e}")
        elif market in ("SZ", "SH", "CN"):
            # ── A 股：使用新浪财经实时接口 ──
            try:
                prefix = "sh" if market == "SH" else "sz"
                sym = stock.symbol
                # 判定 A 股交易所前缀
                if sym.startswith(("6", "9", "5")):  # 上海: 6xx A股, 5xx ETF, 9xx 科创板
                    prefix = "sh"
                elif sym.startswith(("0", "2", "3", "1")):  # 深圳: 0xx 主板, 2xx 中小板, 3xx 创业板, 1xx ETF
                    prefix = "sz"
                url = f"https://hq.sinajs.cn/list={prefix}{sym}"
                import requests as _req
                sess = _req.Session()
                sess.trust_env = False
                r = sess.get(url, headers={"Referer": "https://finance.sina.com.cn"}, timeout=10)
                if r.status_code != 200:
                    print(f"  ⚠ {stock.symbol} 新浪接口返回 {r.status_code}")
                    continue
                # 解析：var hq_str_sz000531="名称,开盘,昨收,当前,最高,最低,...";
                txt = r.text.strip()
                if not txt or '="' not in txt:
                    print(f"  ⚠ {stock.symbol} 返回格式异常")
                    continue
                # 提取引号内的内容
                data_str = txt.split('="')[1].rstrip('";')
                fields = data_str.split(',')
                if len(fields) < 4:
                    print(f"  ⚠ {stock.symbol} 字段数不足: {len(fields)}")
                    continue
                name = fields[0]
                open_p = float(fields[1]) if fields[1] else 0
                prev_close = float(fields[2]) if fields[2] else 0
                current = float(fields[3]) if fields[3] else 0
                # 用当前价
                close_val = current if current > 0 else prev_close
                results[stock.symbol] = close_val
                # 保存到 DailyPrice
                existing = db.query(DailyPrice).filter(
                    DailyPrice.stock_id == stock.id,
                    DailyPrice.trade_date == target_date,
                ).first()
                if existing:
                    existing.close_price = close_val
                else:
                    db.add(DailyPrice(
                        stock_id=stock.id, trade_date=target_date,
                        close_price=close_val, currency=stock.currency,
                        source="sina",
                    ))
                db.commit()
                print(f"  ✓ {stock.symbol}  {close_val} CNY (sina)")
            except Exception as e:
                db.rollback()
                print(f"  ✗ {stock.symbol} 新浪接口失败: {e}")
        else:
            # ── 非 A 股：使用 yfinance (港股/美股/日股等) ──
            try:
                yf_sym = _yfinance_symbol(stock)
                start = target_date - timedelta(days=5)
                end = target_date + timedelta(days=1)
                data = yf.download(yf_sym, start=start.isoformat(),
                                   end=end.isoformat(), progress=False)
                if data.empty or "Close" not in data.columns:
                    print(f"  ⚠ {stock.symbol} yfinance 无数据")
                    continue
                closes = data["Close"]
                target_close = None
                for idx in reversed(closes.index):
                    if idx.date() <= target_date:
                        target_close = closes[idx]
                        break
                if target_close is None:
                    print(f"  ⚠ {stock.symbol} 在 {target_date} 无收盘价")
                    continue
                close_val = round(float(target_close), 4)
                results[stock.symbol] = close_val
                existing = db.query(DailyPrice).filter(
                    DailyPrice.stock_id == stock.id,
                    DailyPrice.trade_date == target_date,
                ).first()
                if existing:
                    existing.close_price = close_val
                else:
                    db.add(DailyPrice(
                        stock_id=stock.id, trade_date=target_date,
                        close_price=close_val, currency=stock.currency,
                        source="yfinance",
                    ))
                db.commit()
                print(f"  ✓ {stock.symbol}  {close_val} {stock.currency} (yfinance)")
            except Exception as e:
                db.rollback()
                print(f"  ✗ {stock.symbol} yfinance 失败: {e}")

    return results


# ════════════════════════════════════════════════════════════════
#  2. 汇率获取
# ════════════════════════════════════════════════════════════════
def get_exchange_rate(db: Session, from_curr: str, to_curr: str,
                       rate_date: date = None) -> Decimal:
    """获取两个货币间的汇率，优先从数据库读取，否则从 yfinance 抓取"""
    if from_curr == to_curr:
        return Decimal("1.0")

    if rate_date is None:
        rate_date = date.today()

    # 查缓存
    cached = db.query(ExchangeRate).filter(
        ExchangeRate.base_currency == from_curr,
        ExchangeRate.target_currency == to_curr,
        ExchangeRate.rate_date == rate_date,
    ).first()
    if cached:
        return cached.rate

    # 从 yfinance 拉取
    pair = f"{from_curr}{to_curr}=X"
    try:
        start = rate_date - timedelta(days=5)
        end = rate_date + timedelta(days=1)
        data = yf.download(pair, start=start.isoformat(),
                           end=end.isoformat(), progress=False)
        closes = data["Close"]
        target_rate = None
        for idx in reversed(closes.index):
            if idx.date() <= rate_date:
                target_rate = float(closes[idx])
                break

        if target_rate:
            rate = Decimal(str(round(target_rate, 6)))
            db.add(ExchangeRate(
                base_currency=from_curr,
                target_currency=to_curr,
                rate=rate,
                rate_date=rate_date,
                source="yfinance",
            ))
            db.commit()
            return rate
    except Exception as e:
        print(f"  ⚠ 汇率 {pair} 获取失败: {e}")

    return Decimal("1.0")


# ════════════════════════════════════════════════════════════════
#  3. 每日盈亏计算
# ════════════════════════════════════════════════════════════════
def calculate_daily_pnl(db: Session, user_id: int,
                         target_date: date = None,
                         target_currency: str = "CNY") -> list:
    """计算指定用户在 target_date 的每只股票盈亏"""
    if target_date is None:
        target_date = date.today()

    stocks = db.query(Stock).filter(
        Stock.user_id == user_id,
        Stock.is_active == True,
    ).all()
    results = []

    for stock in stocks:
        # 获取收盘价
        price_rec = db.query(DailyPrice).filter(
            DailyPrice.stock_id == stock.id,
            DailyPrice.trade_date == target_date,
        ).first()
        if not price_rec:
            print(f"  ⏭ {stock.symbol} 今日无收盘价")
            continue

        close_price = price_rec.close_price

        # 获取持仓
        positions = db.query(Position).filter(
            Position.stock_id == stock.id,
        ).all()
        if not positions:
            continue

        total_qty = sum(p.quantity for p in positions)
        total_cost = sum(p.price * p.quantity + p.fee for p in positions)

        market_value = close_price * total_qty
        pnl = market_value - total_cost
        pnl_pct = (pnl / total_cost * 100) if total_cost else Decimal("0")

        # 货币转换
        out_currency = target_currency
        if stock.currency != target_currency:
            rate = get_exchange_rate(db, stock.currency,
                                     target_currency, target_date)
            cost_cny = total_cost * rate
            mv_cny = market_value * rate
            pnl_cny = mv_cny - cost_cny
            pnl_pct_cny = (pnl_cny / cost_cny * 100) if cost_cny else Decimal("0")
        else:
            rate = Decimal("1")
            cost_cny = total_cost
            mv_cny = market_value
            pnl_cny = pnl
            pnl_pct_cny = pnl_pct

        # 保存/更新
        existing = db.query(DailyPnL).filter(
            DailyPnL.user_id == user_id,
            DailyPnL.stock_id == stock.id,
            DailyPnL.calc_date == target_date,
        ).first()

        data = dict(
            user_id=user_id,
            stock_id=stock.id,
            calc_date=target_date,
            close_price=round(close_price, 4),
            total_cost=round(cost_cny, 4),
            market_value=round(mv_cny, 4),
            pnl=round(pnl_cny, 4),
            pnl_pct=round(pnl_pct_cny, 4),
            currency=out_currency,
        )

        if existing:
            for k, v in data.items():
                setattr(existing, k, v)
        else:
            db.add(DailyPnL(**data))
        db.commit()

        print(f"  ✓ {stock.symbol} 盈亏: {float(pnl_cny):+.2f} {out_currency}"
              f" ({float(pnl_pct_cny):+.2f}%)")
        results.append({**data, "symbol": stock.symbol, "name": stock.name})

    return results


# ════════════════════════════════════════════════════════════════
#  4. 全量计算（所有用户）
# ════════════════════════════════════════════════════════════════
def run_daily_job(db: Session, target_date: date = None):
    """定时任务入口：抓取价格 → 计算所有用户盈亏"""
    if target_date is None:
        target_date = date.today()
        # 若是周末则跳过
        if target_date.weekday() >= 5:
            print(f"  非交易日 {target_date}，跳过")
            return

    print(f"\n{'='*50}")
    print(f"  每日任务开始: {target_date}")
    print(f"{'='*50}")

    # 1. 抓取价格
    print("\n▶ 抓取收盘价...")
    fetch_daily_prices(db, target_date)

    # 2. 计算所有用户盈亏
    print("\n▶ 计算盈亏...")
    users = db.query(User).all()
    for user in users:
        print(f"\n  👤 {user.username} ({user.default_currency})")
        calculate_daily_pnl(db, user.id, target_date, user.default_currency)

    print(f"\n{'='*50}")
    print(f"  每日任务完成: {datetime.now().strftime('%H:%M:%S')}")
    print(f"{'='*50}")
