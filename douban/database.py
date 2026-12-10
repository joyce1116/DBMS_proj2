"""从项目内 .env 或显式环境变量读取 PostgreSQL 连接配置。"""

import os
from pathlib import Path

import psycopg
from dotenv import dotenv_values


PROJECT_ROOT = Path(__file__).resolve().parent.parent


class DatabaseConfigError(ValueError):
    """数据库配置缺失或仍为模板占位值。"""


def connection_settings() -> dict:
    path = PROJECT_ROOT / ".env"
    values = dotenv_values(path, encoding="utf-8-sig", interpolate=False) if path.is_file() else {}

    def setting(key: str, default: str = "") -> str:
        return os.environ.get(key, values.get(key) or default)

    database = setting("PGDATABASE")
    username = setting("PGUSER")
    password = setting("PGPASSWORD")
    if not database or not username or password == "replace_with_your_password":
        raise DatabaseConfigError("请在项目 .env 中填写项目数据库的 PGDATABASE、PGUSER 和 PGPASSWORD")
    return {
        "host": setting("PGHOST", "127.0.0.1"),
        "port": setting("PGPORT", "5432"),
        "dbname": database,
        "user": username,
        "password": password,
        "connect_timeout": 5,
        "application_name": "new_douban_project",
        "passfile": str(PROJECT_ROOT / ".pgpass-unused"),
    }


def connect(*, autocommit: bool = False, read_only: bool = False) -> psycopg.Connection:
    connection = psycopg.connect(**connection_settings(), autocommit=autocommit)
    connection.read_only = read_only
    return connection
