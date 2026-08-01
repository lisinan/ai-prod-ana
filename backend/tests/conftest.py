"""pytest 全局配置：把数据层重定向到临时目录，保证测试不污染真实缓存。

放在 conftest 顶层（而非 fixture 内），确保在测试模块 import backend.api 之前
config.DB_PATH 已是临时库——api 模块在 TestClient 触发 lifespan 时再用临时库建表/播种。
"""
import os
import sys
import tempfile
import shutil
import pytest

# 保证 ``import backend`` 可用（项目根目录加入 sys.path）
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import config  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="ai_pytest_")
config.DATA_DIR = _TMP
config.DB_PATH = os.path.join(_TMP, "app.db")


@pytest.fixture(scope="session", autouse=True)
def _cleanup_tmp():
    yield
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def _no_rate_limit_sleeps():
    """测试中关闭刷新的限速/退避等待（桩无网络，sleep 只会拖慢套件）。"""
    from backend import ingestion
    saved = (ingestion._TS_SLEEP, ingestion._YF_SLEEP, ingestion._YF_RL_WAIT)
    ingestion._TS_SLEEP = ingestion._YF_SLEEP = ingestion._YF_RL_WAIT = 0
    yield
    ingestion._TS_SLEEP, ingestion._YF_SLEEP, ingestion._YF_RL_WAIT = saved
