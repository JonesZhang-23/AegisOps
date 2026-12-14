import os
from pathlib import Path

import redis
from dotenv import load_dotenv

load_dotenv()

password_file = os.getenv("REDIS_PASSWORD_FILE")
password = Path(password_file).read_text(encoding="ascii").strip() if password_file else os.getenv("REDIS_PASSWORD")

redis_client = redis.Redis(
    host=os.getenv("REDIS_HOST", "127.0.0.1"),
    port=int(os.getenv("REDIS_PORT", "6379")),
    db=int(os.getenv("REDIS_DB", "0")),
    username=os.getenv("REDIS_USERNAME") or None,
    password=password or None,
    decode_responses=True,
    protocol=2,
    socket_connect_timeout=3,
    socket_timeout=3,
)


def get_redis():
    """获取 Redis 客户端。"""
    return redis_client
