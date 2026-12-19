"""本地网页版（ChartProof Web）：只监听本机 127.0.0.1，复用现有服务层与 SQLite 数据。"""

from chartproof.web.server import main

__all__ = ["main"]
