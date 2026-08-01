"""通用工具：时区一致的时间戳，避免各模块重复定义导致漂移。

评分引擎、数据接入等都用「北京时间」标记数据更新时间，集中在此处保证一致。
"""
from datetime import datetime, timezone, timedelta

_TZ = timezone(timedelta(hours=8))


def beijing_now():
    """返回北京时间字符串（%Y-%m-%d %H:%M），用于数据更新时间与可追溯标记。"""
    return datetime.now(_TZ).strftime("%Y-%m-%d %H:%M")
