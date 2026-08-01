"""自动数据更新（激活 / 后台调度）。

设计原则（本地优先、离网安全）：
- 默认关闭，需用户在「数据中心」显式激活；
- 激活后按设定间隔（小时）在后台线程执行在线刷新；
- 任何网络失败都保留原缓存，不影响离网查看；
- 状态（激活 / 上次运行 / 下次运行 / 倒计时 / 运行中）持久化，重启后继续生效。
"""
import asyncio
import json
import logging
import threading
from datetime import datetime, timedelta, timezone

from . import db, config, ingestion

# 结构化日志：后台自动刷新与手动刷新此前完全静默（仅把摘要写入 last_summary），
# 运维时无法在服务器日志中看到「何时触发 / 刷新了多少 / 哪些失败」。这里用模块级
# logger 输出关键节点（触发 / 完成摘要 / 错误），不改变任何数据行为，便于离网
# 环境下排查「为何某标的长时间未更新」「哪些标的联网刷新失败」等问题。
logger = logging.getLogger(__name__)

_lock = threading.Lock()
_TZ = timezone(timedelta(hours=8))

# 自动刷新允许的间隔（小时）；前端下拉即此集合，非法值就近归位。
ALLOWED_INTERVALS = [1, 3, 6, 12, 24]


def _now():
    return datetime.now(_TZ)


def _fmt(dt):
    return dt.strftime("%Y-%m-%d %H:%M")


def _parse(s):
    # 解析为北京时区感知时间，便于与北京时区的 next_run_at 直接比较
    return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=_TZ)


def init_settings(conn):
    """启动时调用：建表，并复位可能残留的 running 标志（避免重启卡死调度）。"""
    db.init_update_settings(conn)
    if db.get_update_settings(conn)["running"]:
        db.set_running(conn, 0)


def get_status(conn):
    """返回前端展示所需的激活状态与倒计时。"""
    st = db.get_update_settings(conn)
    status = {
        "enabled": bool(st["enabled"]),
        "interval_hours": st["interval_hours"],
        "limit": st["limit_val"],
        "running": bool(st["running"]),
        "last_run_at": st["last_run_at"],
        "next_run_at": st["next_run_at"],
        "last_summary": None,
        "countdown_min": None,
    }
    if st["last_summary"]:
        try:
            status["last_summary"] = json.loads(st["last_summary"])
        except Exception:
            status["last_summary"] = {"note": st["last_summary"]}
    if status["enabled"] and status["next_run_at"]:
        try:
            status["countdown_min"] = max(
                0, int((_parse(status["next_run_at"]) - datetime.now(_TZ)).total_seconds() // 60)
            )
        except Exception:
            status["countdown_min"] = None
    return status


def activate(conn, enabled, interval_hours=None, limit=None):
    """激活 / 暂停自动更新，并重算下次运行时间。

    参数校验：interval_hours 仅接受 1/3/6/12/24，非集合内值就近归位，
    避免传 0/负数导致 next_run 永远等于 now、调度器每 30s 死循环刷新；
    limit 仅接受正整数，否则置 None（刷新全部）。
    """
    st = db.get_update_settings(conn)
    if interval_hours in ALLOWED_INTERVALS:
        ih = interval_hours
    elif interval_hours:
        ih = min(ALLOWED_INTERVALS, key=lambda x: abs(x - int(interval_hours)))
    else:
        ih = st["interval_hours"] or 24
    if limit is not None:
        try:
            lim = int(limit)
            if lim < 1:  # 非法（负数/0）→ 视为全部刷新
                lim = None
        except (TypeError, ValueError):
            lim = None
    else:
        lim = st["limit_val"]
    next_run = _fmt(_now() + timedelta(hours=ih)) if enabled else None
    db.set_update_settings(
        conn, enabled=1 if enabled else 0, interval_hours=ih, limit_val=lim,
        next_run_at=next_run, running=st["running"],
        last_run_at=st["last_run_at"], last_summary=st["last_summary"],
    )
    return get_status(conn)


def _should_fire(st, now=None):
    """调度器是否应触发一次自动刷新（离网安全 + 防忙等）。

    - 未激活或正在运行中 → 不触发；
    - 必须有 next_run_at（由 activate 在激活时设定）。若缺失（历史/损坏库、
      或未显式激活），不自动触发，避免「无 next_run_at 时每 30s 反复刷新」
      的忙等循环；用户重新激活即可恢复正常；
    - next_run_at 到点（<= now）才触发。
    """
    if not st.get("enabled") or st.get("running"):
        return False
    nxt = st.get("next_run_at")
    if not nxt:
        return False
    now = now or datetime.now(_TZ)
    try:
        return _parse(nxt) <= now
    except Exception:
        return False


def _run_refresh(limit):
    """后台线程执行：加锁避免并发写；完成后统一写回运行状态（含失败）。

    - 获取锁后立即二次检查 running 标志：若已有刷新在进行（调度器与手动触发
      几乎同时到达），直接跳过，避免同一次间隔内重复拉取行情 / 重复写库；
    - 无论刷新成功或失败，都统一复位 running、记录上次结果与时间，并按间隔
      重排 next_run_at：
        * 失败也重排 → 离网/限流时不再「每 30s 反复触发」（忙等重试），
          改为按用户设定间隔重试，降低无谓网络请求；
        * 失败也写回 last_run_at / last_summary → 「上次结果」如实反映
          最近一次尝试（含失败），状态更透明。
    """
    with _lock:
        conn = None
        try:
            conn = db.get_conn()
            st = db.get_update_settings(conn)
            if st["running"]:
                logger.info("自动更新跳过：已有刷新任务在进行（running=1）")
                return {"updated": 0, "failed": 0, "errors": [],
                        "note": "已有刷新任务在进行，已跳过重复触发"}
            db.set_running(conn, 1)
            logger.info("自动更新开始：刷新行情与基本面（limit=%s）", limit)
            try:
                summary = ingestion.refresh_live(conn, limit=limit)
            except Exception as e:
                # 刷新过程异常（网络/解析等）：保留原缓存（离网安全），
                # 以安全摘要记录失败原因，待下方统一写回状态。
                logger.warning("自动更新刷新异常：%s", e)
                summary = {"updated": 0, "failed": 0, "errors": [str(e)], "note": "刷新异常"}
            # 统一写回：复位 running + 记录上次结果/时间 + 按间隔重排下次运行。
            # 成功与失败走同一出口，保证状态机始终收敛（running→0），
            # 且 next_run_at 在失败时也被推进，避免忙等重试。
            st = db.get_update_settings(conn)
            next_run = _fmt(_now() + timedelta(hours=st["interval_hours"] or 24)) if st["enabled"] else None
            db.set_update_settings(
                conn, enabled=st["enabled"], interval_hours=st["interval_hours"],
                limit_val=st["limit_val"], next_run_at=next_run, running=0,
                last_run_at=_fmt(_now()),
                last_summary=json.dumps(summary, ensure_ascii=False),
            )
            # 完成摘要：无论成功失败都输出一行的可观测记录（更新/失败/跳过/基本面）。
            logger.info(
                "自动更新完成：更新 %d / 失败 %d / 跳过(未上市) %d / 基本面更新 %d",
                summary.get("updated", 0), summary.get("failed", 0),
                summary.get("skipped", 0), summary.get("fund_updated", 0),
            )
            for err in (summary.get("errors") or [])[:5]:
                logger.warning("自动更新个股失败：%s", err)
            return summary
        except Exception:
            # 仅捕获「刷新前置」阶段的灾难性异常（如 get_conn / set_running 失败）：
            # 复位 running，避免标志卡在 1 导致调度器与手动触发永久死锁；
            # 以安全摘要返回而非抛出，保证手动刷新接口不出现 500。
            logger.error("自动更新前置异常，已复位 running 标志（避免调度死锁）")
            try:
                if conn is not None:
                    db.set_running(conn, 0)
            except Exception:
                pass
            return {"updated": 0, "failed": 0, "errors": [], "note": "刷新异常"}
        finally:
            try:
                if conn is not None:
                    db.close_conn(conn)
            except Exception:
                pass


async def trigger_now(limit=None):
    """手动立即触发一次刷新（在线程池执行，不阻塞事件循环）。"""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _run_refresh, limit)


async def scheduler_loop():
    """后台调度：每 30s 检查一次，到点自动刷新。异常不影响主服务。"""
    loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(30)
        try:
            conn = db.get_conn()
            st = db.get_update_settings(conn)
            conn.close()
            if not _should_fire(st):
                continue
            await loop.run_in_executor(None, _run_refresh, st.get("limit_val"))
        except Exception:
            try:
                c = db.get_conn()
                db.set_running(c, 0)
                # set_running 是写操作 → 走 close_conn 做 WAL checkpoint(TRUNCATE)
                # + 清理脏标记，与「写后必 checkpoint」全局不变式保持一致
                # （此前裸 c.close() 会跳过 checkpoint 并泄漏脏标记 id）。
                db.close_conn(c)
            except Exception:
                pass