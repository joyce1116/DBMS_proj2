"""电影浏览查询。所有筛选值均通过 SQL 参数传递。"""

from psycopg.rows import dict_row


class QueryError(ValueError):
    """请求查询参数不合法。"""


MOVIE_SELECT = """
SELECT m.id, m.source_subject_id, m.source_url, m.title, m.release_year,
       m.summary, m.source_average, m.source_rating_count,
       s.average_rating, s.rating_count, s.star_1, s.star_2, s.star_3, s.star_4, s.star_5,
       COALESCE((SELECT array_agg(d.name ORDER BY d.name)
                 FROM movie_directors md JOIN directors d ON d.id = md.director_id
                 WHERE md.movie_id = m.id), ARRAY[]::text[]) AS directors,
       COALESCE((SELECT array_agg(t.name ORDER BY t.name)
                 FROM movie_tags mt JOIN tags t ON t.id = mt.tag_id
                 WHERE mt.movie_id = m.id), ARRAY[]::text[]) AS tags
FROM movies m JOIN movie_rating_stats s ON s.movie_id = m.id
"""


def movie_record(row: dict, *, detail: bool = False) -> dict:
    result = {key: row[key] for key in ("id", "source_subject_id", "source_url", "title", "release_year", "directors", "tags")}
    result["source_rating"] = {"average": float(row["source_average"]), "rating_count": row["source_rating_count"], "scale": 10}
    result["rating_stats"] = {
        "average": None if row["average_rating"] is None else float(row["average_rating"]),
        "rating_count": row["rating_count"], "scale": 5,
        "distribution": {str(star): row[f"star_{star}"] for star in range(1, 6)},
    }
    if detail:
        result["summary"] = row["summary"]
    return result


def list_movies(connection, *, keyword="", tag="", page=1, page_size=20) -> dict:
    if not 1 <= page <= 1_000_000 or not 1 <= page_size <= 100:
        raise QueryError("page 需为 1～1000000，page_size 需为 1～100")
    keyword, tag = keyword.strip(), tag.strip()
    if len(keyword) > 200 or len(tag) > 100:
        raise QueryError("搜索词或标签过长")
    clauses, parameters = [], []
    if keyword:
        clauses.append("m.title ILIKE %s ESCAPE '!'")
        escaped = keyword.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        parameters.append(f"%{escaped}%")
    if tag:
        clauses.append("EXISTS (SELECT 1 FROM movie_tags mt JOIN tags t ON t.id = mt.tag_id WHERE mt.movie_id = m.id AND t.name = %s)")
        parameters.append(tag)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    total = connection.execute("SELECT count(*) FROM movies m" + where, parameters).fetchone()[0]
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(MOVIE_SELECT + where + " ORDER BY m.id LIMIT %s OFFSET %s",
                              [*parameters, page_size, (page - 1) * page_size]).fetchall()
    return {"items": [movie_record(row) for row in rows], "total": total, "page": page, "page_size": page_size}


def list_tags(connection) -> list[dict]:
    with connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute("""SELECT t.id, t.name, count(mt.movie_id) AS movie_count
            FROM tags t JOIN movie_tags mt ON mt.tag_id = t.id
            GROUP BY t.id ORDER BY t.name""").fetchall()


def movie_detail(connection, movie_id: int, viewer_id: int | None = None) -> dict | None:
    with connection.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(MOVIE_SELECT + " WHERE m.id = %s", (movie_id,)).fetchone()
        if row is None:
            return None
        result = movie_record(row, detail=True)
        result["source_comments"] = cursor.execute("""SELECT id, source_comment_id, author_display_name, content, rating
            FROM source_comments WHERE movie_id = %s ORDER BY id""", (movie_id,)).fetchall()
        result["local_comments"] = cursor.execute("""SELECT r.id, r.user_id, u.nickname AS author_display_name,
            r.content, r.rating, r.created_at,
            (SELECT count(*) FROM review_likes l WHERE l.review_id = r.id) AS like_count,
            EXISTS (SELECT 1 FROM review_likes l WHERE l.review_id = r.id AND l.user_id = %s) AS liked_by_me
            FROM reviews r JOIN users u ON u.id = r.user_id
            WHERE r.movie_id = %s AND r.content IS NOT NULL ORDER BY r.created_at DESC, r.id DESC""", (viewer_id, movie_id)).fetchall()
    for comment in result["source_comments"] + result["local_comments"]:
        comment["rating"] = None if comment["rating"] is None else int(comment["rating"])
        if "created_at" in comment:
            comment["created_at"] = comment["created_at"].isoformat()
    return result


def rankings(connection, *, basis="local", limit=20) -> dict:
    if basis not in ("local", "source") or not 1 <= limit <= 100:
        raise QueryError("basis 需为 local 或 source，limit 需为 1～100")
    if basis == "local":
        # 视图的展示均分已舍入。用同一行的星级人数还原总星数，按 NUMERIC 均分排序。
        suffix = """
            WHERE s.rating_count > 0
            ORDER BY (s.star_1::numeric + 2 * s.star_2 + 3 * s.star_3 + 4 * s.star_4 + 5 * s.star_5)
                     / s.rating_count DESC, s.rating_count DESC, m.id
            LIMIT %s"""
    else:
        suffix = " WHERE m.source_rating_count > 0 ORDER BY m.source_average DESC, m.source_rating_count DESC, m.id LIMIT %s"
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(MOVIE_SELECT + suffix, (limit,)).fetchall()
    return {"basis": basis, "scale": 5 if basis == "local" else 10, "items": [movie_record(row) for row in rows]}
