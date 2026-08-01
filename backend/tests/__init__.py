"""pytest 测试包（backend 子包）：评分引擎 / 数据接入 / API smoke。

运行：从项目根目录执行
    python -m pytest backend/tests -q
全程使用重定向到临时目录的 SQLite，不触碰真实 data/app.db。
"""
