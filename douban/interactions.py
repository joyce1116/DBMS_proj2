"""本地评分短评和观看状态；所有写入显式使用事务。"""

from psycopg import errors
from psycopg.rows import dict_row

from .accounts import BusinessError


def ensure_movie(connection, movie_id):
    if not 1 <= movie_id <= 9223372036854775807:
        raise BusinessError("未找到电影", 404)
    if connection.execute("SELECT id FROM movies WHERE id = %s FOR KEY SHARE", (movie_id,)).fetchone() is None:
        raise BusinessError("未找到电影", 404)


def review_fields(payload, previous=None):
    if set(payload) - {"rating", "content"}:
        raise BusinessError("评分短评只接受 rating 和 content 字段")
    previous = previous or {"rating": None, "content": None}
    rating = payload.get("rating", previous["rating"])
    content = payload.get("content", previous["content"])
    if rating is not None and (type(rating) is not int or not 1 <= rating <= 5):
        raise BusinessError("评分必须为 1～5 的整数")
    if content is not None:
        if not isinstance(content, str) or len(content.strip()) > 1000:
            raise BusinessError("短评必须是最多 1000 个字符的文本")
        content = content.strip() or None
    if rating is None and content is None:
        raise BusinessError("评分和短评至少填写一项")
    return rating, content


def serialize_review(row):
    return {**row, "rating": None if row["rating"] is None else int(row["rating"]),
            "created_at": row["created_at"].isoformat(), "updated_at": row["updated_at"].isoformat()}


def own_review(connection, user_id, movie_id):
    with connection.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute("SELECT * FROM reviews WHERE user_id = %s AND movie_id = %s", (user_id, movie_id)).fetchone()
    return serialize_review(row) if row else None


def create_review(connection, user_id, movie_id, payload):
    rating, content = review_fields(payload)
    try:
        with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
            ensure_movie(connection, movie_id)
            row = cursor.execute("INSERT INTO reviews (user_id, movie_id, rating, content) VALUES (%s, %s, %s, %s) RETURNING *",
                                 (user_id, movie_id, rating, content)).fetchone()
            return serialize_review(row)
    except errors.UniqueViolation:
        raise BusinessError("你已对这部电影发表记录，请修改原记录", 409) from None


def owned_review(connection, user_id, review_id):
    if not 1 <= review_id <= 9223372036854775807:
        raise BusinessError("未找到评分短评", 404)
    with connection.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute("SELECT * FROM reviews WHERE id = %s FOR UPDATE", (review_id,)).fetchone()
    if row is None:
        raise BusinessError("未找到评分短评", 404)
    if row["user_id"] != user_id:
        raise BusinessError("只能修改或删除自己的评分短评", 403)
    return row


def update_review(connection, user_id, review_id, payload):
    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        previous = owned_review(connection, user_id, review_id)
        previous["rating"] = None if previous["rating"] is None else int(previous["rating"])
        rating, content = review_fields(payload, previous)
        row = cursor.execute("UPDATE reviews SET rating = %s, content = %s WHERE id = %s RETURNING *", (rating, content, review_id)).fetchone()
        return serialize_review(row)


def delete_review(connection, user_id, review_id):
    with connection.transaction():
        previous = owned_review(connection, user_id, review_id)
        connection.execute("DELETE FROM reviews WHERE id = %s", (review_id,))
        return previous["movie_id"]


def set_mark(connection, user_id, movie_id, payload):
    if set(payload) != {"status"} or payload["status"] not in ("wish", "watching", "watched"):
        raise BusinessError("状态需为 wish、watching 或 watched")
    with connection.transaction():
        ensure_movie(connection, movie_id)
        connection.execute("""INSERT INTO movie_marks (user_id, movie_id, status) VALUES (%s, %s, %s)
            ON CONFLICT (user_id, movie_id) DO UPDATE SET status = EXCLUDED.status""", (user_id, movie_id, payload["status"]))
    return {"movie_id": movie_id, "status": payload["status"]}


def delete_mark(connection, user_id, movie_id):
    with connection.transaction():
        ensure_movie(connection, movie_id)
        connection.execute("DELETE FROM movie_marks WHERE user_id = %s AND movie_id = %s", (user_id, movie_id))


def personal_records(connection, user):
    with connection.cursor(row_factory=dict_row) as cursor:
        reviews = cursor.execute("""SELECT r.*, m.title FROM reviews r JOIN movies m ON m.id = r.movie_id
            WHERE r.user_id = %s ORDER BY r.updated_at DESC, r.id DESC""", (user["id"],)).fetchall()
        marks = cursor.execute("""SELECT mm.movie_id, mm.status, m.title FROM movie_marks mm
            JOIN movies m ON m.id = mm.movie_id WHERE mm.user_id = %s ORDER BY mm.updated_at DESC, mm.movie_id""", (user["id"],)).fetchall()
        collections = cursor.execute("SELECT id, title, description FROM collections WHERE owner_id = %s ORDER BY created_at DESC, id DESC", (user["id"],)).fetchall()
    return {"user": user, "reviews": [serialize_review(row) for row in reviews], "marks": marks, "collections": collections}
