"""本地启动入口：python run.py

启动 FastAPI（内置 uvicorn），自动初始化 SQLite 缓存并托管前端。
默认 http://127.0.0.1:8000  （可用环境变量 PORT 修改）
"""
import os
import uvicorn
from backend.api import app


def main():
    port = int(os.environ.get("PORT", "8000"))
    print(f"AI 产业链投研系统启动中 → http://127.0.0.1:{port}")
    uvicorn.run(app, host="127.0.0.1", port=port, reload=False, log_level="info")


if __name__ == "__main__":
    main()
