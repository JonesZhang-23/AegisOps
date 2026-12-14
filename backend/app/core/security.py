from datetime import datetime, timedelta, timezone
from hashlib import sha256
from os import getenv
from secrets import token_urlsafe
from uuid import uuid4

import jwt


# 本地单进程可使用临时密钥，多进程部署需共享显式配置的密钥。
SECRET_KEY = getenv("JWT_SECRET_KEY") or token_urlsafe(48)

# JWT 加密算法
ALGORITHM = "HS256"

# Token 有效时间：2小时
ACCESS_TOKEN_EXPIRE_MINUTES = 120


def create_access_token(data: dict):
    """
    创建 JWT Token
    """

    # 复制一份数据，避免修改原数据
    to_encode = data.copy()

    # 设置过期时间
    expire = datetime.now(timezone.utc) + timedelta(
        minutes=ACCESS_TOKEN_EXPIRE_MINUTES
    )

    to_encode.update({
        "exp": expire,
        "jti": uuid4().hex,
    })

    # 生成 JWT
    encoded_jwt = jwt.encode(
        to_encode,
        SECRET_KEY,
        algorithm=ALGORITHM
    )

    return encoded_jwt


def password_version(password_hash: str) -> str:
    return sha256(password_hash.encode()).hexdigest()
