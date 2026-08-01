"""自动更新调度器健壮性测试：_should_fire 不变量 + 失败路径状态收敛。

依赖 conftest 把数据层重定向到临时库，不污染真实缓存。
"""
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from backend import autoupdate, db, ingestion


_TZ = timezone(timedelta(hours=8))


def _setup_settings(enabled=True, interval_hours=6):
    """初始化 update_settings 表并激活自动更新（临时库）。"""
    conn = db.get_conn()
    try:
        db.init_update_settings(conn)
        autoupdate.activate(conn, enabled=enabled, interval_hours=interval_hours)
    finally:
        conn.close()


def test_should_fire_disabled():
    assert autoupdate._should_fire(
        {"enabled": False, "running": 0, "next_run_at": "2030-01-01 00:00"}) is False


def test_should_fire_running():
    # 正在运行中：即使到点也不重复触发
    assert autoupdate._should_fire(
        {"enabled": True, "running": 1, "next_run_at": "2000-01-01 00:00"}) is False


def test_should_fire_missing_next_run():
    # 关键守卫：激活但 next_run_at 缺失（历史/损坏库）时，不自动触发，
    # 避免「无 next_run_at 时每 30s 反复刷新」的忙等循环。
    assert autoupdate._should_fire(
        {"enabled": True, "running": 0, "next_run_at": None}) is False


def test_should_fire_future():
    assert autoupdate._should_fire(
        {"enabled": True, "running": 0, "next_run_at": "2030-01-01 00:00"}) is False


def test_should_fire_due():
    assert autoupdate._should_fire(
        {"enabled": True, "running": 0, "next_run_at": "2000-01-01 00:00"}) is True


def test_run_refresh_reschedules_on_failure(monkeypatch):
    """刷新失败时仍应：复位 running、按间隔推进 next_run_at、持久化失败摘要。

    修复点：原实现失败后只复位 running、不推进 next_run_at，导致离网/限流时
    调度器每 30s 反复触发刷新（忙等重试），且「上次结果」不反映失败。
    """
    _setup_settings(enabled=True, interval_hours=6)

    def boom(conn, limit=None, timeout=12, yf=None):
        raise RuntimeError("network down")

    monkeypatch.setattr(ingestion, "refresh_live", boom)

    summary = autoupdate._run_refresh(None)

    conn = db.get_conn()
    try:
        st = db.get_update_settings(conn)
    finally:
        conn.close()

    # 状态机收敛：running 必定复位（不卡死调度/手动触发）
    assert st["running"] == 0
    # 失败也按间隔重排 next_run_at（避免每 30s 忙等重试）
    assert st["next_run_at"], "失败也应推进 next_run_at"
    nxt = autoupdate._parse(st["next_run_at"])
    assert nxt > datetime.now(_TZ), "next_run_at 应在未来（按下个间隔）"
    # 「上次结果」如实反映失败
    assert st["last_run_at"], "应记录上次运行时间"
    last = autoupdate.json.loads(st["last_summary"]) if st["last_summary"] else {}
    assert last.get("note") == "刷新异常" or last.get("errors"), "应持久化失败摘要"
    assert summary.get("note") == "刷新异常"


def test_run_refresh_logs_summary(monkeypatch):
    """自动更新应产出结构化日志（触发 / 完成摘要），使后台刷新在服务端可见。

    验证：_run_refresh 完成后至少记录一次「完成」info 日志，且日志文本含更新计数；
    不改变任何数据行为（summary 原样返回）。用 MagicMock 替换模块 logger 捕获记录。
    """
    _setup_settings(enabled=True, interval_hours=6)
    sample = {"updated": 3, "failed": 1, "skipped": 1, "fund_updated": 2,
              "errors": ["TST: 网络超时"], "note": "ok"}
    # 与 ingestion.refresh_live 真实签名一致的桩（conn, limit=...）
    monkeypatch.setattr(
        ingestion, "refresh_live",
        lambda conn, limit=None, timeout=12, yf=None, ts_pro=None: sample,
    )
    recorder = MagicMock()
    monkeypatch.setattr(autoupdate, "logger", recorder)

    res = autoupdate._run_refresh(None)

    assert res == sample, "日志不应改变返回结果"
    # 至少一次 info 记录完成摘要
    assert recorder.info.called, "应记录完成摘要日志"
    text = " ".join(str(a) for call in recorder.info.call_args_list for a in call.args)
    assert "完成" in text and "更新" in text, f"完成日志应含更新计数，实际：{text}"
    # 失败个股应单独 warning（可观测性）
    assert recorder.warning.called, "应记录个股失败告警"
