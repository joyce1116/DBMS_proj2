"""片单、短评点赞、用户关注和当前评分动态。"""

from datetime import datetime

from psycopg import errors
from psycopg.rows import dict_row

from .accounts import BusinessError
from .interactions import ensure_movie, serialize_review


def encoded(row):
    return {key: value.isoformat() if isinstance(value, datetime) else value for key, value in row.items()}


def valid_id(value):
    return type(value) is int and 1 <= value <= 9223372036854775807


def text(value, label, maximum, *, required=False):
    if not isinstance(value, str) or len(value.strip()) > maximum or (required and not value.strip()):
        raise BusinessError(f"{label}需为{'非空' if required else ''}文本，最多 {maximum} 个字符")
    return value.strip()


def collection_fields(payload, previous=None):
    if set(payload) - {"title", "description"}:
        raise BusinessError("片单只接受 title、description")
    previous = previous or {"title": "", "description": ""}
    return (text(payload.get("title", previous["title"]), "片单名称", 100, required=True),
            text(payload.get("description", previous["description"]), "片单简介", 2000))


def list_collections(connection, *, owner_id=None, page=1, page_size=20):
    where, params = (" WHERE c.owner_id = %s", [owner_id]) if owner_id is not None else ("", [])
    total = connection.execute("SELECT count(*) FROM collections c" + where, params).fetchone()[0]
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute("""SELECT c.*, u.nickname AS owner_nickname,
            (SELECT count(*) FROM collection_items ci WHERE ci.collection_id = c.id) AS item_count
            FROM collections c JOIN users u ON u.id = c.owner_id""" + where +
            " ORDER BY c.created_at DESC, c.id DESC LIMIT %s OFFSET %s",
            [*params, page_size, (page - 1) * page_size]).fetchall()
    return {"items": [encoded(row) for row in rows], "total": total, "page": page, "page_size": page_size}


def get_collection(connection, collection_id):
    if not valid_id(collection_id):
        raise BusinessError("未找到片单", 404)
    with connection.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute("SELECT c.*, u.nickname AS owner_nickname FROM collections c JOIN users u ON u.id = c.owner_id WHERE c.id = %s", (collection_id,)).fetchone()
        if row is None:
            raise BusinessError("未找到片单", 404)
        result = encoded(row)
        result["items"] = [encoded(item) for item in cursor.execute("""SELECT ci.movie_id, ci.recommendation, ci.added_at, m.title, m.release_year
            FROM collection_items ci JOIN movies m ON m.id = ci.movie_id
            WHERE ci.collection_id = %s ORDER BY ci.added_at, ci.movie_id""", (collection_id,)).fetchall()]
    return result


def owned_collection(connection, user_id, collection_id):
    if not valid_id(collection_id):
        raise BusinessError("未找到片单", 404)
    with connection.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute("SELECT * FROM collections WHERE id = %s FOR UPDATE", (collection_id,)).fetchone()
    if row is None:
        raise BusinessError("未找到片单", 404)
    if row["owner_id"] != user_id:
        raise BusinessError("只能管理自己的片单", 403)
    return row


def create_collection(connection, user_id, payload):
    title, description = collection_fields(payload)
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        return encoded(cursor.execute("INSERT INTO collections (owner_id, title, description) VALUES (%s, %s, %s) RETURNING *", (user_id, title, description)).fetchone())


def update_collection(connection, user_id, collection_id, payload):
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        previous = owned_collection(connection, user_id, collection_id)
        title, description = collection_fields(payload, previous)
        return encoded(cursor.execute("UPDATE collections SET title = %s, description = %s WHERE id = %s RETURNING *", (title, description, collection_id)).fetchone())


def delete_collection(connection, user_id, collection_id):
    with connection.transaction():
        owned_collection(connection, user_id, collection_id)
        connection.execute("DELETE FROM collections WHERE id = %s", (collection_id,))


def add_item(connection, user_id, collection_id, payload):
    if set(payload) - {"movie_id", "recommendation"} or not valid_id(payload.get("movie_id")):
        raise BusinessError("movie_id 必须是有效的电影整数 ID")
    recommendation = text(payload.get("recommendation", ""), "推荐语", 1000)
    try:
        with connection.transaction():
            owned_collection(connection, user_id, collection_id)
            ensure_movie(connection, payload["movie_id"])
            connection.execute("INSERT INTO collection_items (collection_id, movie_id, recommendation) VALUES (%s, %s, %s)", (collection_id, payload["movie_id"], recommendation))
    except errors.UniqueViolation:
        raise BusinessError("电影已在片单中", 409) from None


def change_item(connection, user_id, collection_id, movie_id, payload=None):
    if not valid_id(movie_id):
        raise BusinessError("未找到片单中的电影", 404)
    with connection.transaction():
        owned_collection(connection, user_id, collection_id)
        if payload is None:
            row = connection.execute("DELETE FROM collection_items WHERE collection_id = %s AND movie_id = %s RETURNING movie_id", (collection_id, movie_id)).fetchone()
        else:
            if set(payload) != {"recommendation"}:
                raise BusinessError("只接受 recommendation 字段")
            recommendation = text(payload["recommendation"], "推荐语", 1000)
            row = connection.execute("UPDATE collection_items SET recommendation = %s WHERE collection_id = %s AND movie_id = %s RETURNING movie_id", (recommendation, collection_id, movie_id)).fetchone()
        if row is None:
            raise BusinessError("未找到片单中的电影", 404)


def like_review(connection, user_id, review_id, *, remove=False):
    if not valid_id(review_id):
        raise BusinessError("未找到短评", 404)
    try:
        with connection.transaction():
            row = connection.execute("SELECT movie_id, user_id, content FROM reviews WHERE id = %s FOR SHARE", (review_id,)).fetchone()
            if row is None:
                raise BusinessError("未找到短评", 404)
            if remove:
                connection.execute("DELETE FROM review_likes WHERE user_id = %s AND review_id = %s", (user_id, review_id))
            else:
                if row[1] == user_id or row[2] is None:
                    raise BusinessError("只能给其他用户的短评点赞")
                connection.execute("INSERT INTO review_likes (user_id, review_id) VALUES (%s, %s)", (user_id, review_id))
            count = connection.execute("SELECT count(*) FROM review_likes WHERE review_id = %s", (review_id,)).fetchone()[0]
            return {"review_id": review_id, "movie_id": row[0], "like_count": count, "liked": not remove}
    except errors.UniqueViolation:
        raise BusinessError("已经点赞过这条短评", 409) from None


PROFILE_SELECT = """SELECT u.id, u.username, u.nickname, u.created_at,
    (SELECT count(*) FROM follows f WHERE f.followed_id = u.id) AS follower_count,
    (SELECT count(*) FROM follows f WHERE f.follower_id = u.id) AS following_count,
    EXISTS (SELECT 1 FROM follows f WHERE f.follower_id = %s AND f.followed_id = u.id) AS is_following
    FROM users u"""


def profile(connection, user_id, viewer_id=None):
    if not valid_id(user_id):
        raise BusinessError("未找到用户", 404)
    with connection.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(PROFILE_SELECT + " WHERE u.id = %s", (viewer_id, user_id)).fetchone()
    if row is None:
        raise BusinessError("未找到用户", 404)
    return encoded(row)


def list_users(connection, *, viewer_id=None, page=1, page_size=20):
    total = connection.execute("SELECT count(*) FROM users").fetchone()[0]
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(PROFILE_SELECT + " ORDER BY u.id LIMIT %s OFFSET %s",
                              (viewer_id, page_size, (page - 1) * page_size)).fetchall()
    return {"items": [encoded(row) for row in rows], "total": total, "page": page, "page_size": page_size}


def follow(connection, user_id, target_id, *, remove=False):
    if not valid_id(target_id):
        raise BusinessError("未找到用户", 404)
    if user_id == target_id:
        raise BusinessError("不能关注自己")
    try:
        with connection.transaction():
            if connection.execute("SELECT id FROM users WHERE id = %s FOR KEY SHARE", (target_id,)).fetchone() is None:
                raise BusinessError("未找到用户", 404)
            if remove:
                connection.execute("DELETE FROM follows WHERE follower_id = %s AND followed_id = %s", (user_id, target_id))
            else:
                connection.execute("INSERT INTO follows (follower_id, followed_id) VALUES (%s, %s)", (user_id, target_id))
    except errors.UniqueViolation:
        raise BusinessError("已经关注该用户", 409) from None


def connections(connection, user, *, followers=False, page=1, page_size=20):
    """复用用户资料中的关注数和粉丝数，按关系建立时间分页。"""
    if followers:
        join, clause = "u.id = f.follower_id", "f.followed_id = %s"
        total = user["follower_count"]
    else:
        join, clause = "u.id = f.followed_id", "f.follower_id = %s"
        total = user["following_count"]
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute("SELECT u.id, u.username, u.nickname FROM follows f JOIN users u ON " + join +
                              " WHERE " + clause + " ORDER BY f.created_at DESC, u.id LIMIT %s OFFSET %s",
                              (user["id"], page_size, (page - 1) * page_size)).fetchall()
    return {"items": rows, "total": total, "page": page, "page_size": page_size}


def feed(connection, user_id, *, limit=20):
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute("""SELECT r.*, u.nickname, m.title FROM follows f JOIN reviews r ON r.user_id = f.followed_id
            JOIN users u ON u.id = r.user_id JOIN movies m ON m.id = r.movie_id
            WHERE f.follower_id = %s ORDER BY r.created_at DESC, r.id DESC LIMIT %s""", (user_id, limit)).fetchall()
    return [serialize_review(row) for row in rows]
