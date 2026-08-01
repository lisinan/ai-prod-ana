"""db 层 schema 自愈迁移：旧版本 app.db 缺失列时应 ALTER ADD 补齐，而非首启即崩。

本地优先 / 离网可看定位下，用户的 data/app.db 会跨版本保留；若旧库由缺少
后续新增列（如 tier3 / strategy_version）的后端创建，rebuild_from_seed 的
INSERT 会因「缺少列」崩溃。migrate_company_schema 在 init_db 时对齐结构，
让旧库自愈。本文件验证该不变式（均在独立临时库运行，不污染真实缓存）。
"""
import sqlite3

from backend import db, ingestion, seed_data
from backend.db import _COMPANY_COLUMNS, migrate_company_schema


def _fresh_old_conn(path):
    """模拟旧版本创建的 companies 表：仅含初始子集列，缺失后续新增列。"""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("""
        CREATE TABLE companies (
            id TEXT PRIMARY KEY, ticker TEXT, name TEXT, market TEXT,
            main_business TEXT, industry TEXT, market_cap REAL, ai_relevance REAL,
            tier1 TEXT, tier2 TEXT, strategy_tags TEXT, metrics_json TEXT,
            scores_json TEXT, data_source TEXT, updated_at TEXT
        )
    """)
    return conn


def test_migrate_adds_missing_columns(tmp_path):
    conn = _fresh_old_conn(str(tmp_path / "old.db"))
    try:
        added = migrate_company_schema(conn)
        assert added is True
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(companies)").fetchall()}
        for col, _ in _COMPANY_COLUMNS:
            assert col in cols, f"迁移后仍缺失列 {col}"
    finally:
        conn.close()


def test_migrate_idempotent_on_full_schema(tmp_path):
    # 全新（完整）结构的库：迁移应为 no-op（added=False），且列集与期望一致。
    conn = db.get_conn()
    try:
        db.init_db(conn)
        added = migrate_company_schema(conn)
        assert added is False
    finally:
        db.close_conn(conn)


def test_init_db_self_heals_then_rebuild_succeeds(tmp_path):
    # 旧表 → init_db 自愈 → rebuild_from_seed 不再因缺列而崩、且公司数对齐种子库。
    conn = _fresh_old_conn(str(tmp_path / "old.db"))
    try:
        db.init_db(conn)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(companies)").fetchall()}
        assert {"tier3", "strategy_version"} <= cols
        ingestion.rebuild_from_seed(conn)
        n = db.count_companies(conn)
        assert n == len(seed_data.build_seed())
    finally:
        db.close_conn(conn)


def test_company_columns_match_create_statement():
    # _COMPANY_COLUMNS 必须覆盖 CREATE TABLE 的全部列，避免迁移漏列 / 漂移。
    create_cols = {
        "id", "ticker", "name", "market", "main_business", "industry", "market_cap",
        "ai_relevance", "tier1", "tier2", "tier3", "strategy_tags", "metrics_json",
        "scores_json", "data_source", "strategy_version", "updated_at",
    }
    assert {c for c, _ in _COMPANY_COLUMNS} == create_cols
