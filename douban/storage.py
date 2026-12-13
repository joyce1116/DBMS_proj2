"""初始化核心数据库，以及事务内可重复执行的示例数据导入。"""

from decimal import Decimal
from pathlib import Path

from psycopg import sql

from .data import DataError, validate_dataset


MIGRATION_ROOT = Path(__file__).resolve().parent.parent / "migrations"
MIGRATIONS = ((1, MIGRATION_ROOT / "001_core.sql"), (2, MIGRATION_ROOT / "002_sessions.sql"),
              (3, MIGRATION_ROOT / "003_community.sql"))
SCHEMA_VERSION = MIGRATIONS[-1][0]


def initialize_database(connection) -> bool:
    """新建返回 True；版本已应用时返回 False。异常由事务整体回滚。"""
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(hashtext(current_schema()), hashtext('new_douban_schema'))")
        exists = connection.execute("SELECT to_regclass('schema_migrations') IS NOT NULL").fetchone()[0]
        if exists:
            versions = [row[0] for row in connection.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
            expected = [version for version, path in MIGRATIONS]
            if versions != expected[:len(versions)]:
                raise DataError("数据库结构版本与程序不一致，请检查迁移记录")
        else:
            occupied = connection.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'v', 'm', 'S'))"
            ).fetchone()[0]
            if occupied:
                raise DataError("目标 schema 已有数据对象且没有迁移记录，请使用空的项目 schema 初始化")
            connection.execute("""CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            versions = []
        applied = False
        for version, path in MIGRATIONS:
            if version not in versions:
                connection.execute(path.read_text(encoding="utf-8"), prepare=False)
                connection.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
                applied = True
    return applied


def _named_entity(connection, table: str, name: str) -> int:
    query = sql.SQL("INSERT INTO {} (name) VALUES (%s) ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name RETURNING id").format(sql.Identifier(table))
    return connection.execute(query, (name,)).fetchone()[0]


def import_dataset(connection, document: object) -> dict:
    cleaned = validate_dataset(document)
    comment_owners = {}
    for movie in cleaned["items"]:
        for comment in movie["sample_comments"]:
            cid = comment["source_comment_id"]
            owner = movie["source_subject_id"]
            if cid in comment_owners and comment_owners[cid] != owner:
                raise DataError(f"来源短评 {cid} 同时出现在不同电影中")
            comment_owners[cid] = owner
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(hashtext(current_schema()), hashtext('new_douban_import'))")
        for movie in cleaned["items"]:
            movie_id = connection.execute(
                """INSERT INTO movies
                   (source_subject_id, source_url, title, release_year, summary, source_average, source_rating_count)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (source_subject_id) DO UPDATE SET
                     source_url = EXCLUDED.source_url, title = EXCLUDED.title,
                     release_year = EXCLUDED.release_year, summary = EXCLUDED.summary,
                     source_average = EXCLUDED.source_average, source_rating_count = EXCLUDED.source_rating_count
                   RETURNING id""",
                (movie["source_subject_id"], movie["source_url"], movie["title"], movie["year"], movie["summary"],
                 Decimal(str(movie["source_rating"]["average"])), movie["source_rating"]["rating_count"]),
            ).fetchone()[0]
            connection.execute("DELETE FROM movie_directors WHERE movie_id = %s", (movie_id,))
            for name in movie["directors"]:
                director_id = _named_entity(connection, "directors", name)
                connection.execute("INSERT INTO movie_directors (movie_id, director_id) VALUES (%s, %s)", (movie_id, director_id))
            connection.execute("DELETE FROM movie_tags WHERE movie_id = %s", (movie_id,))
            for name in movie["tags"]:
                tag_id = _named_entity(connection, "tags", name)
                connection.execute("INSERT INTO movie_tags (movie_id, tag_id) VALUES (%s, %s)", (movie_id, tag_id))
            for comment in movie["sample_comments"]:
                row = connection.execute(
                    """INSERT INTO source_comments (movie_id, source_comment_id, author_display_name, content, rating)
                       VALUES (%s, %s, %s, %s, %s)
                       ON CONFLICT (source_comment_id) DO UPDATE SET
                         author_display_name = EXCLUDED.author_display_name,
                         content = EXCLUDED.content, rating = EXCLUDED.rating
                       WHERE source_comments.movie_id = EXCLUDED.movie_id RETURNING id""",
                    (movie_id, comment["source_comment_id"], comment["author_display_name"], comment["content"], comment["rating"]),
                ).fetchone()
                if row is None:
                    raise DataError(f"来源短评 {comment['source_comment_id']} 已属于其他电影，整批导入已回滚")
    return {"movies_processed": len(cleaned["items"]), "comments_processed": len(comment_owners)}


def database_counts(connection) -> dict:
    result = {}
    for table in ("movies", "directors", "tags", "movie_directors", "movie_tags", "source_comments", "users", "reviews", "movie_marks"):
        result[table] = connection.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone()[0]
    return result
