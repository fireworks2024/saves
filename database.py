# -*- coding: utf-8 -*-
"""数据库连接与会话管理 — MySQL（stock_monitor）"""
import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

DB_URL = os.environ.get(
    "DATABASE_URL",
    "mysql+pymysql://root:root@localhost:3306/stock_monitor?charset=utf8mb4"
)

engine = create_engine(DB_URL, pool_pre_ping=True, pool_recycle=3600)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def init_db():
    Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
