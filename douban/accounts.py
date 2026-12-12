"""本地用户与 PostgreSQL 会话。"""

import hashlib
import secrets

from psycopg import errors
from psycopg.rows import dict_row
from werkzeug.security import check_password_hash, generate_password_hash


COOKIE_NAME = "douban_session"


class BusinessError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def public_user(row):
    if row is None or row.get("id") is None:
        return None
    return {"id": row["id"], "username": row["username"], "nickname": row["nickname"], "created_at": row["created_at"].isoformat()}


def normalized_username(value):
    if not isinstance(value, str):
        raise BusinessError("用户名必须是文本")
    value = value.strip().lower()
    if not 1 <= len(value) <= 50 or any(char.isspace() for char in value):
        raise BusinessError("用户名需为 1～50 个字符，不能包含空白")
    return value


def resolve_session(connection, token):
    if not isinstance(token, str) or not 1 <= len(token) <= 128:
        return None
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with connection.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute("""SELECT s.token_hash, s.csrf_token, s.expires_at,
            u.id, u.username, u.nickname, u.created_at
            FROM sessions s LEFT JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = %s AND s.expires_at > CURRENT_TIMESTAMP""", (digest,)).fetchone()
    if row is None:
        return None
    return {"token_hash": row["token_hash"], "csrf_token": row["csrf_token"], "expires_at": row["expires_at"], "user": public_user(row)}


def create_session(connection, user_id=None):
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode("ascii")).hexdigest()
    connection.execute("INSERT INTO sessions (token_hash, user_id, csrf_token) VALUES (%s, %s, %s)", (digest, user_id, csrf))
    return token, resolve_session(connection, token)


def end_session(connection, current):
    if current:
        connection.execute("DELETE FROM sessions WHERE token_hash = %s", (current["token_hash"],))


def register(connection, payload, current):
    username = normalized_username(payload.get("username"))
    password, nickname = payload.get("password"), payload.get("nickname")
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        raise BusinessError("密码长度需为 8～128 个字符")
    if not isinstance(nickname, str) or not 1 <= len(nickname.strip()) <= 80:
        raise BusinessError("昵称需为 1～80 个非空字符")
    password_hash = generate_password_hash(password, method="scrypt")
    try:
        with connection.transaction():
            user_id = connection.execute("INSERT INTO users (username, password_hash, nickname) VALUES (%s, %s, %s) RETURNING id",
                                         (username, password_hash, nickname.strip())).fetchone()[0]
            end_session(connection, current)
            return create_session(connection, user_id)
    except errors.UniqueViolation:
        raise BusinessError("用户名已存在", 409) from None


def login(connection, payload, current):
    username = normalized_username(payload.get("username"))
    password = payload.get("password")
    if not isinstance(password, str) or not 1 <= len(password) <= 128:
        raise BusinessError("用户名或密码错误", 401)
    with connection.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute("SELECT id, password_hash FROM users WHERE username = %s", (username,)).fetchone()
    if row is None or not check_password_hash(row["password_hash"], password):
        raise BusinessError("用户名或密码错误", 401)
    with connection.transaction():
        end_session(connection, current)
        return create_session(connection, row["id"])
