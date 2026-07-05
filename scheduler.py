# -*- coding: utf-8 -*-
"""
APScheduler 定时任务
每个交易日 16:30（北京时间）自动执行收盘价抓取和盈亏计算
"""
from datetime import datetime
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from database import SessionLocal
from services import run_daily_job


def execute_daily():
    """定时任务回调"""
    print(f"\n⏰ 定时任务触发: {datetime.now()}")
    db = SessionLocal()
    try:
        run_daily_job(db)
    except Exception as e:
        print(f"  ❌ 任务执行异常: {e}")
        import traceback
        traceback.print_exc()
    finally:
        db.close()


def start_scheduler():
    """启动后台调度器（不阻塞主线程）"""
    scheduler = BackgroundScheduler()
    scheduler.add_job(
        execute_daily,
        CronTrigger(day_of_week="mon-fri", hour=16, minute=30),
        id="daily_pnl_job",
        name="每日收盘价抓取+盈亏计算",
        misfire_grace_time=3600,
    )
    scheduler.start()
    print("⏰ 定时任务已启动: 交易日 16:30 自动执行")
    return scheduler
