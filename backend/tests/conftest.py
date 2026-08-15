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
    saved = (ingestion._TS_SLEEP, ingestion._YF_SLEEP, ingestion._YF_RL_WAIT, ingestion._AK_SLEEP)
    ingestion._TS_SLEEP = ingestion._YF_SLEEP = ingestion._YF_RL_WAIT = ingestion._AK_SLEEP = 0
    yield
    ingestion._TS_SLEEP, ingestion._YF_SLEEP, ingestion._YF_RL_WAIT, ingestion._AK_SLEEP = saved


@pytest.fixture(autouse=True)
def _isolate_tushare_token(monkeypatch):
    """测试离线隔离：禁止 _init_tushare 读取真实 TUSHARE_TOKEN（环境变量 /.env）。

    背景：refresh_live 的 ts_pro / ak 参数「省略」时会惰性调 _init_tushare() /
    _init_akshare() 初始化真实客户端；若开发机配了 .env 里的真实 token 或安装了
    akshare，省略参数的用例会触发真实联网（覆盖种子市值、限流），使「离线守卫」
    类断言集体失败且测试不可复现。这里把二者 patch 成返回 None，使「省略」等价于
    「未配置 token / 未安装 akshare → 沿回退链继续」，与测试注入的 yf 桩路径一致；
    显式传 ts_pro / ak 桩的用例（test_refresh_a_share_via_*）不受影响（参数非
    _UNSET 时不调本函数），直接测 _load_tushare_token 的用例也不受影响。
    """
    from backend import ingestion
    monkeypatch.setattr(ingestion, "_init_tushare", lambda: None)
    monkeypatch.setattr(ingestion, "_init_akshare", lambda: None)
