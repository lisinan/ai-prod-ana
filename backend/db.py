"""SQLite 数据层：本地存储 + 缓存，离网后仍可读。"""
import sqlite3
import os
import json
import threading
from . import config

# 数据版本号（epoch）：任何写操作（upsert / 重建 / 重置）都会使其自增，
# 上层（api 层）据此判断内存缓存是否需要失效，避免对只读请求重复读库 + 解析 JSON。
_DATA_EPOCH = 0


def bump_data_epoch():
    """在数据被改写后调用，使上层缓存失效。"""
    global _DATA_EPOCH
    _DATA_EPOCH += 1


def data_epoch():
    """当前数据版本号；与缓存中保存的 epoch 不一致即需重载。"""
    return _DATA_EPOCH


# ---------------------------------------------------------------------------
# 写连接脏标记：决定 close_conn 是否需要做 WAL checkpoint（见 close_conn）。
# sqlite3.Connection 是 C 扩展类型、不可挂载自定义属性，且不支持弱引用，
# 故用「连接对象 id」的集合来跟踪哪些连接发生过写操作。
# 安全性：连接在 close_conn 执行期间始终被强引用，其 id 在此期间稳定不会被复用，
# 因此「标记 → 关闭时检查」不会误判；理论上的 id 复用仅发生在连接已关闭（id 已清除）
# 之后，其影响最多是「只读连接被多 checkpoint 一次」（与原行为一致，无害）。
# ---------------------------------------------------------------------------
_dirty_lock = threading.Lock()
_dirty_conns = set()


def _mark_dirty(conn):
    with _dirty_lock:
        _dirty_conns.add(id(conn))


def _is_dirty(conn):
    with _dirty_lock:
        return id(conn) in _dirty_conns


def _clear_dirty(conn):
    with _dirty_lock:
        _dirty_conns.discard(id(conn))


def get_conn():
    os.makedirs(config.DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    # 本地优先 + 后台自动刷新会与接口并发读写；WAL 下允许多读，
    # busy_timeout 避免短时并发出现 "database is locked"。
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    # 性能 / 一致性调优（WAL 模式下均安全）：
    #  - synchronous=NORMAL：WAL 的官方推荐设置，避免每次写事务都等 fsync，
    #    写入延迟显著下降且不会造成库损坏（极端断电最多丢失最近一个事务，
    #    与「本地缓存、可重建、离网安全」定位一致；写后本就 TRUNCATE checkpoint）；
    #  - cache_size=-16000：约 16MB 页缓存，放大热点页驻留，加速只读查询；
    #  - mmap_size：内存映射数据库文件，顺序 / 全表扫描更快。
    # 个别文件系统 / 构建不支持 mmap，故单独 try 保护，失败不影响主流程。
    try:
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA cache_size=-16000;")
    except Exception:
        pass
    try:
        conn.execute("PRAGMA mmap_size=268435456;")
    except Exception:
        pass
    return conn


def close_conn(conn):
    """关闭连接。

    checkpoint 策略（性能 / 并发优化）：
    原实现每次关闭连接（含只读请求）都做 PRAGMA wal_checkpoint(TRUNCATE)。
    在只读高频访问 + 后台自动刷新并发写的场景下，TRUNCATE 会在主库上加短暂锁，
    可能与写入线程争用、偶发 "database is locked"（虽被 busy_timeout 兜住，但有开销）。
    优化为：**仅当本连接真正发生过写操作**（由 _mark_dirty 标记）时才 checkpoint(TRUNCATE)。
    - 读请求：不 checkpoint，纯读不改动数据，避免无谓的锁竞争；
    - 写请求（upsert / 重置 / 激活设置等）：关闭时 checkpoint，把 WAL 合并进主库
      并删除 -wal/-shm，使 data/app.db 仍是「单文件、自包含、可拷贝」的缓存
      （保留原「离网可移植」保证，异常退出亦然——写后必 checkpoint）。
    这符合 WAL 的标准用法：checkpoint 应在写入后/空闲时进行，而非每次读取都做。
    """
    if conn is None:
        return
    try:
        if _is_dirty(conn):
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            except Exception:
                pass
    finally:
        _clear_dirty(conn)
        try:
            conn.close()
        except Exception:
            pass


# 期望的 companies 表结构（列名 → 类型）。用于「schema 自愈迁移」：
# 用户本地的 data/app.db 由旧版本创建时可能缺少后续新增的列（如 tier3），
# 若不补齐，rebuild_from_seed 的 INSERT 会因「缺少列」而崩溃、整套离线缓存失效。
# 这里把期望列集中登记为单一事实来源，init_db 在每次启动时对齐（缺列则 ALTER ADD）。
_COMPANY_COLUMNS = [
    ("id", "TEXT"), ("ticker", "TEXT"), ("name", "TEXT"), ("market", "TEXT"),
    ("main_business", "TEXT"), ("industry", "TEXT"), ("market_cap", "REAL"),
    ("ai_relevance", "REAL"), ("tier1", "TEXT"), ("tier2", "TEXT"), ("tier3", "TEXT"),
    ("strategy_tags", "TEXT"), ("metrics_json", "TEXT"), ("scores_json", "TEXT"),
    ("data_source", "TEXT"), ("strategy_version", "TEXT"), ("updated_at", "TEXT"),
]


def migrate_company_schema(conn):
    """对齐 companies 表结构到最新 schema：缺失列用 ALTER TABLE ADD COLUMN 补齐。

    幂等：列已存在则跳过；仅在确有新增列时返回 True（调用方据此决定是否
    bump epoch / 标记脏并 checkpoint）。设计意图（本地优先 / 离网可看）：
    用户跨版本升级后端后，旧 app.db 仍能自愈而非首启即崩；写入路径
    （rebuild_from_seed）依赖全部列存在，自愈后语义与全新库一致。
    """
    rows = conn.execute("PRAGMA table_info(companies)").fetchall()
    existing = {r["name"] for r in rows}
    added = False
    for col, ctype in _COMPANY_COLUMNS:
        if col not in existing:
            # 新增列不得 NOT NULL（旧行无值会违约）；全部列在写入路径均有非空默认值，
            # 缺省 NULL 仅影响尚未重写的旧行，下一次 rebuild/refresh 即被覆盖。
            conn.execute(f"ALTER TABLE companies ADD COLUMN {col} {ctype}")
            added = True
    return added


def init_db(conn=None):
    own = conn is None
    conn = conn or get_conn()
    conn.execute("""
    CREATE TABLE IF NOT EXISTS companies (
        id              TEXT PRIMARY KEY,
        ticker          TEXT,
        name            TEXT,
        market          TEXT,
        main_business   TEXT,
        industry        TEXT,
        market_cap      REAL,
        ai_relevance    REAL,
        tier1           TEXT,
        tier2           TEXT,
        tier3           TEXT,
        strategy_tags   TEXT,
        metrics_json    TEXT,
        scores_json     TEXT,
        data_source     TEXT,
        strategy_version TEXT,
        updated_at      TEXT
    )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_company_tier1 ON companies(tier1)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_company_market ON companies(market)")
    # schema 自愈：补齐旧版本 app.db 缺失的列（见 migrate_company_schema）。
    if migrate_company_schema(conn):
        _mark_dirty(conn)
    conn.commit()
    _mark_dirty(conn)
    if own:
        # 用 close_conn 收尾（而非裸 conn.close）：写后做 WAL checkpoint(TRUNCATE)，
        # 保持「单文件、可拷贝」的离网可移植保证，并清理 _dirty_conns 的写连接标记。
        # 此前裸 close 会跳过 checkpoint 且泄漏脏标记 id。
        close_conn(conn)


def count_companies(conn=None):
    own = conn is None
    conn = conn or get_conn()
    c = conn.execute("SELECT COUNT(*) AS n FROM companies").fetchone()["n"]
    if own:
        conn.close()
    return c


def upsert_company(conn, rec):
    conn.execute("""
    INSERT OR REPLACE INTO companies
    (id, ticker, name, market, main_business, industry, market_cap, ai_relevance,
     tier1, tier2, tier3, strategy_tags, metrics_json, scores_json,
     data_source, strategy_version, updated_at)
    VALUES (:id, :ticker, :name, :market, :main_business, :industry, :market_cap,
     :ai_relevance, :tier1, :tier2, :tier3, :strategy_tags, :metrics_json,
     :scores_json, :data_source, :strategy_version, :updated_at)
    """, rec)
    _mark_dirty(conn)
    bump_data_epoch()


def load_all(conn=None):
    own = conn is None
    conn = conn or get_conn()
    rows = conn.execute("SELECT * FROM companies ORDER BY ticker").fetchall()
    out = [dict(r) for r in rows]
    if own:
        conn.close()
    return out


def get_by_id(conn, cid):
    row = conn.execute("SELECT * FROM companies WHERE id=?", (cid,)).fetchone()
    return dict(row) if row else None


# ---------------------------------------------------------------------------
# 自动更新设置（激活 / 调度状态），单行为准
# ---------------------------------------------------------------------------
def init_update_settings(conn=None):
    own = conn is None
    conn = conn or get_conn()
    conn.execute("""
    CREATE TABLE IF NOT EXISTS update_settings (
        id              INTEGER PRIMARY KEY CHECK (id = 1),
        enabled         INTEGER NOT NULL DEFAULT 0,
        interval_hours  INTEGER NOT NULL DEFAULT 24,
        limit_val       INTEGER,
        last_run_at     TEXT,
        next_run_at     TEXT,
        running         INTEGER NOT NULL DEFAULT 0,
        last_summary    TEXT
    )
    """)
    conn.execute(
        "INSERT OR IGNORE INTO update_settings (id, enabled, interval_hours, running) VALUES (1, 0, 24, 0)"
    )
    conn.commit()
    _mark_dirty(conn)
    if own:
        # 同 init_db：自带连接用 close_conn 收尾，保证 checkpoint + 清理脏标记。
        close_conn(conn)


def get_update_settings(conn=None):
    own = conn is None
    conn = conn or get_conn()
    row = conn.execute("SELECT * FROM update_settings WHERE id=1").fetchone()
    out = dict(row) if row else {
        "enabled": 0, "interval_hours": 24, "limit_val": None,
        "last_run_at": None, "next_run_at": None, "running": 0, "last_summary": None,
    }
    if own:
        conn.close()
    return out


def set_update_settings(conn, enabled, interval_hours, limit_val, next_run_at, running, last_run_at, last_summary):
    conn.execute("""
    UPDATE update_settings SET
        enabled=?, interval_hours=?, limit_val=?, next_run_at=?, running=?, last_run_at=?, last_summary=?
    WHERE id=1
    """, (int(enabled), int(interval_hours), limit_val, next_run_at, int(running), last_run_at, last_summary))
    _mark_dirty(conn)
    conn.commit()


def set_running(conn, running):
    conn.execute("UPDATE update_settings SET running=? WHERE id=1", (int(running),))
    _mark_dirty(conn)
    conn.commit()
