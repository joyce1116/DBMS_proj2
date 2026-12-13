"""PostgreSQL 核心表测试；整个测试 schema 在同一外层事务中创建并回滚。"""

from decimal import Decimal
from pathlib import Path
import unittest
from uuid import uuid4

from psycopg import errors, sql

from douban.database import DatabaseConfigError, connect


ROOT = Path(__file__).resolve().parent.parent


class DatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.connection = connect(autocommit=True)
        except DatabaseConfigError as exc:
            raise unittest.SkipTest(str(exc)) from None
        cls.addClassCleanup(cls.connection.close)
        outer = cls.connection.transaction(force_rollback=True)
        outer.__enter__()
        cls.addClassCleanup(outer.__exit__, None, None, None)
        name = "douban_test_" + uuid4().hex
        cls.connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
        cls.connection.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(name)))
        cls.connection.execute((ROOT / "schema.sql").read_text(encoding="utf-8"), prepare=False)

    def setUp(self):
        transaction = self.connection.transaction(force_rollback=True)
        transaction.__enter__()
        self.addCleanup(transaction.__exit__, None, None, None)
        self.user_a = self.create_user("alice")
        self.user_b = self.create_user("bob")
        self.movie_id = self.create_movie("100001")

    def execute(self, query, parameters=None):
        return self.connection.execute(query, parameters)

    def create_user(self, username):
        return self.execute(
            "INSERT INTO users (username, password_hash, nickname) VALUES (%s, %s, %s) RETURNING id",
            (username, "test_hash_not_a_real_password", "测试用户"),
        ).fetchone()[0]

    def create_movie(self, sid):
        return self.execute(
            """INSERT INTO movies
               (source_subject_id, source_url, title, release_year, summary, source_average, source_rating_count)
               VALUES (%s, %s, '测试电影', 2001, '测试简介', 8.4, 1000) RETURNING id""",
            (sid, f"https://movie.douban.com/subject/{sid}/"),
        ).fetchone()[0]

    def review(self, user_id, rating=None, content=None):
        return self.execute(
            "INSERT INTO reviews (user_id, movie_id, rating, content) VALUES (%s, %s, %s, %s) RETURNING id",
            (user_id, self.movie_id, rating, content),
        ).fetchone()[0]

    def stats(self):
        return self.execute(
            """SELECT average_rating, rating_count, star_1, star_2, star_3, star_4, star_5
               FROM movie_rating_stats WHERE movie_id = %s""", (self.movie_id,)
        ).fetchone()

    def reject(self, error, query, parameters=None):
        with self.assertRaises(error):
            with self.connection.transaction():
                self.execute(query, parameters)

    def test_core_tables_and_statistics_view(self):
        tables = self.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'"
        ).fetchall()
        self.assertEqual({row[0] for row in tables}, {
            "users", "movies", "directors", "movie_directors", "tags", "movie_tags",
            "source_comments", "reviews", "movie_marks", "sessions",
            "collections", "collection_items", "review_likes", "follows",
        })
        self.assertEqual(self.stats(), (None, 0, 0, 0, 0, 0, 0))

    def test_username_unique_and_normalized(self):
        self.reject(errors.UniqueViolation,
                    "INSERT INTO users (username, password_hash, nickname) VALUES ('alice', 'hash', '昵称')")
        for username in ("Alice", " alice ", "\t", ""):
            with self.subTest(username=username):
                self.reject(errors.CheckViolation,
                            "INSERT INTO users (username, password_hash, nickname) VALUES (%s, 'hash', '昵称')", (username,))

    def test_required_and_nonblank_values(self):
        self.reject(errors.NotNullViolation,
                    "INSERT INTO users (username, password_hash, nickname) VALUES (NULL, 'hash', '昵称')")
        self.reject(errors.CheckViolation,
                    "INSERT INTO users (username, password_hash, nickname) VALUES ('charlie', '   ', '昵称')")
        self.reject(errors.CheckViolation,
                    "INSERT INTO users (username, password_hash, nickname) VALUES ('charlie', 'hash', E'\\n\\t')")
        self.reject(errors.NotNullViolation, "UPDATE movies SET title = NULL WHERE id = %s", (self.movie_id,))
        self.reject(errors.CheckViolation, "UPDATE movies SET summary = '  ' WHERE id = %s", (self.movie_id,))

    def test_movie_source_unique_and_consistent(self):
        self.reject(errors.UniqueViolation,
                    "INSERT INTO movies (source_subject_id, source_url, title, release_year, summary, source_average, source_rating_count) SELECT source_subject_id, source_url, title, release_year, summary, source_average, source_rating_count FROM movies WHERE id = %s",
                    (self.movie_id,))
        self.reject(errors.CheckViolation,
                    "UPDATE movies SET source_url = 'https://example.com/' WHERE id = %s", (self.movie_id,))
        self.reject(errors.CheckViolation,
                    "UPDATE movies SET source_subject_id = '001' WHERE id = %s", (self.movie_id,))

    def test_source_average_count_and_year_ranges(self):
        for value in (Decimal("-0.1"), Decimal("10.1"), Decimal("NaN")):
            with self.subTest(average=value):
                self.reject(errors.CheckViolation,
                            "UPDATE movies SET source_average = %s WHERE id = %s", (value, self.movie_id))
        self.reject(errors.CheckViolation,
                    "UPDATE movies SET source_rating_count = -1 WHERE id = %s", (self.movie_id,))
        self.reject(errors.CheckViolation,
                    "UPDATE movies SET release_year = 999 WHERE id = %s", (self.movie_id,))

    def test_foreign_keys_reject_unknown_parents(self):
        self.reject(errors.ForeignKeyViolation,
                    "INSERT INTO reviews (user_id, movie_id, rating) VALUES (%s, %s, 5)", (999999999, self.movie_id))
        self.reject(errors.ForeignKeyViolation,
                    "INSERT INTO movie_tags (movie_id, tag_id) VALUES (%s, %s)", (self.movie_id, 999999999))

    def test_movie_director_and_tag_many_to_many(self):
        director = self.execute("INSERT INTO directors (name) VALUES ('测试导演') RETURNING id").fetchone()[0]
        tag = self.execute("INSERT INTO tags (name) VALUES ('剧情') RETURNING id").fetchone()[0]
        other_movie = self.create_movie("100002")
        for movie_id in (self.movie_id, other_movie):
            self.execute("INSERT INTO movie_directors VALUES (%s, %s)", (movie_id, director))
            self.execute("INSERT INTO movie_tags VALUES (%s, %s)", (movie_id, tag))
        self.assertEqual(self.execute("SELECT count(*) FROM movie_directors").fetchone()[0], 2)
        self.assertEqual(self.execute("SELECT count(*) FROM movie_tags").fetchone()[0], 2)
        self.reject(errors.UniqueViolation, "INSERT INTO movie_directors VALUES (%s, %s)", (self.movie_id, director))
        self.reject(errors.UniqueViolation, "INSERT INTO movie_tags VALUES (%s, %s)", (self.movie_id, tag))

    def test_referenced_director_and_tag_deletion_restricted(self):
        director = self.execute("INSERT INTO directors (name) VALUES ('测试导演') RETURNING id").fetchone()[0]
        tag = self.execute("INSERT INTO tags (name) VALUES ('剧情') RETURNING id").fetchone()[0]
        self.execute("INSERT INTO movie_directors VALUES (%s, %s)", (self.movie_id, director))
        self.execute("INSERT INTO movie_tags VALUES (%s, %s)", (self.movie_id, tag))
        self.reject(errors.ForeignKeyViolation, "DELETE FROM directors WHERE id = %s", (director,))
        self.reject(errors.ForeignKeyViolation, "DELETE FROM tags WHERE id = %s", (tag,))

    def test_duplicate_local_review_rejected(self):
        self.review(self.user_a, 5)
        self.reject(errors.UniqueViolation,
                    "INSERT INTO reviews (user_id, movie_id, rating) VALUES (%s, %s, 3)", (self.user_a, self.movie_id))

    def test_local_rating_rejects_fraction_and_out_of_range(self):
        for rating in (Decimal("0"), Decimal("6"), Decimal("2.5"), Decimal("1.001"), Decimal("NaN")):
            with self.subTest(rating=rating):
                self.reject(errors.CheckViolation,
                            "INSERT INTO reviews (user_id, movie_id, rating) VALUES (%s, %s, %s)",
                            (self.user_a, self.movie_id, rating))

    def test_rating_only_comment_only_and_empty_review(self):
        self.review(self.user_a, 5)
        self.review(self.user_b, content="只有短评")
        third_user = self.create_user("charlie")
        self.reject(errors.CheckViolation,
                    "INSERT INTO reviews (user_id, movie_id) VALUES (%s, %s)", (third_user, self.movie_id))
        self.reject(errors.CheckViolation,
                    "INSERT INTO reviews (user_id, movie_id, content) VALUES (%s, %s, '   ')", (third_user, self.movie_id))
        self.assertEqual(self.stats(), (Decimal("5.00"), 1, 0, 0, 0, 0, 1))

    def test_source_comment_unrated_and_unique(self):
        self.execute(
            "INSERT INTO source_comments (movie_id, source_comment_id, author_display_name, content) VALUES (%s, '200001', '来源作者', '来源短评')", (self.movie_id,))
        self.assertIsNone(self.execute("SELECT rating FROM source_comments").fetchone()[0])
        self.reject(errors.UniqueViolation,
                    "INSERT INTO source_comments (movie_id, source_comment_id, author_display_name, content) VALUES (%s, '200001', '来源作者', '重复短评')", (self.movie_id,))
        self.reject(errors.CheckViolation,
                    "UPDATE source_comments SET rating = 2.5")

    def test_mark_status_unique_and_change(self):
        self.execute("INSERT INTO movie_marks (user_id, movie_id, status) VALUES (%s, %s, 'wish')", (self.user_a, self.movie_id))
        self.reject(errors.UniqueViolation,
                    "INSERT INTO movie_marks (user_id, movie_id, status) VALUES (%s, %s, 'watched')", (self.user_a, self.movie_id))
        self.reject(errors.CheckViolation, "UPDATE movie_marks SET status = 'unknown'")
        self.execute("UPDATE movie_marks SET status = 'watched'")
        self.assertEqual(self.execute("SELECT status FROM movie_marks").fetchone()[0], "watched")

    def test_rating_statistics_after_insert_update_delete(self):
        first = self.review(self.user_a, 5)
        second = self.review(self.user_b, 3)
        self.assertEqual(self.stats(), (Decimal("4.00"), 2, 0, 0, 1, 0, 1))
        self.execute("UPDATE reviews SET rating = 1 WHERE id = %s", (second,))
        self.assertEqual(self.stats(), (Decimal("3.00"), 2, 1, 0, 0, 0, 1))
        self.execute("DELETE FROM reviews WHERE id = %s", (first,))
        self.assertEqual(self.stats(), (Decimal("1.00"), 1, 1, 0, 0, 0, 0))
        self.execute("DELETE FROM reviews WHERE id = %s", (second,))
        self.assertEqual(self.stats(), (None, 0, 0, 0, 0, 0, 0))

    def test_source_scores_do_not_enter_local_statistics(self):
        self.execute("INSERT INTO source_comments (movie_id, source_comment_id, author_display_name, content, rating) VALUES (%s, '200001', '来源作者', '来源短评', 5)", (self.movie_id,))
        self.review(self.user_a, content="本地未打星短评")
        self.assertEqual(self.stats(), (None, 0, 0, 0, 0, 0, 0))

    def test_movie_deletion_cascades_to_children(self):
        director = self.execute("INSERT INTO directors (name) VALUES ('测试导演') RETURNING id").fetchone()[0]
        tag = self.execute("INSERT INTO tags (name) VALUES ('剧情') RETURNING id").fetchone()[0]
        self.execute("INSERT INTO movie_directors VALUES (%s, %s)", (self.movie_id, director))
        self.execute("INSERT INTO movie_tags VALUES (%s, %s)", (self.movie_id, tag))
        self.execute("INSERT INTO source_comments (movie_id, source_comment_id, author_display_name, content) VALUES (%s, '200001', '来源作者', '来源短评')", (self.movie_id,))
        self.review(self.user_a, 5)
        self.execute("INSERT INTO movie_marks (user_id, movie_id, status) VALUES (%s, %s, 'wish')", (self.user_a, self.movie_id))
        self.execute("DELETE FROM movies WHERE id = %s", (self.movie_id,))
        for table in ("movie_directors", "movie_tags", "source_comments", "reviews", "movie_marks"):
            count = self.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone()[0]
            self.assertEqual(count, 0, table)
        self.assertEqual(self.execute("SELECT count(*) FROM directors").fetchone()[0], 1)
        self.assertEqual(self.execute("SELECT count(*) FROM tags").fetchone()[0], 1)

    def test_user_deletion_cascades_to_local_records(self):
        self.review(self.user_a, 5)
        self.execute("INSERT INTO movie_marks (user_id, movie_id, status) VALUES (%s, %s, 'wish')", (self.user_a, self.movie_id))
        self.execute("DELETE FROM users WHERE id = %s", (self.user_a,))
        self.assertEqual(self.execute("SELECT count(*) FROM reviews").fetchone()[0], 0)
        self.assertEqual(self.execute("SELECT count(*) FROM movie_marks").fetchone()[0], 0)
        self.assertEqual(self.execute("SELECT count(*) FROM movies").fetchone()[0], 1)

    def test_update_timestamp_is_set_by_database(self):
        review_id = self.review(self.user_a, 5)
        self.execute("UPDATE reviews SET updated_at = '2000-01-01' WHERE id = %s", (review_id,))
        year = self.execute("SELECT extract(year FROM updated_at) FROM reviews WHERE id = %s", (review_id,)).fetchone()[0]
        self.assertGreater(year, 2000)


if __name__ == "__main__":
    unittest.main()
