from copy import deepcopy
from uuid import uuid4

from psycopg import sql

from _database_support import PostgresCase
from douban.data import DataError
from douban.queries import movie_detail
from douban.storage import database_counts, import_dataset, initialize_database


class ImportTests(PostgresCase):
    def test_initialization_and_repeat(self):
        name = "douban_test_" + uuid4().hex
        with self.connection.transaction(force_rollback=True):
            self.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
            self.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(name)))
            self.assertTrue(initialize_database(self.connection))
            self.assertFalse(initialize_database(self.connection))
            self.assertEqual(self.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall(), [(1,), (2,), (3,)])
            self.assertEqual(database_counts(self.connection)["movies"], 0)

    def test_nonempty_schema_and_unknown_version_are_rejected(self):
        name = "douban_test_" + uuid4().hex
        with self.connection.transaction(force_rollback=True):
            self.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
            self.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(name)))
            self.execute("CREATE TABLE existing_data (value INTEGER)")
            with self.assertRaises(DataError):
                initialize_database(self.connection)
            self.assertIsNone(self.execute("SELECT to_regclass('movies')").fetchone()[0])
        self.execute("UPDATE schema_migrations SET version = 999 WHERE version = 2")
        with self.assertRaises(DataError):
            initialize_database(self.connection)

    def test_real_dataset_round_trip(self):
        result = import_dataset(self.connection, self.document)
        self.assertEqual(result, {"movies_processed": 10, "comments_processed": 20})
        counts = database_counts(self.connection)
        self.assertEqual(counts["movies"], 10)
        self.assertEqual(counts["source_comments"], 20)
        self.assertEqual(counts["tags"], 13)
        self.assertEqual(counts["directors"], len({name for movie in self.document["items"] for name in movie["directors"]}))
        for original in self.document["items"]:
            movie_id = self.execute("SELECT id FROM movies WHERE source_subject_id = %s", (original["source_subject_id"],)).fetchone()[0]
            loaded = movie_detail(self.connection, movie_id)
            self.assertEqual(loaded["title"], original["title"])
            self.assertEqual(loaded["summary"], original["summary"])
            self.assertEqual(loaded["release_year"], original["year"])
            self.assertEqual(set(loaded["directors"]), set(original["directors"]))
            self.assertEqual(set(loaded["tags"]), set(original["tags"]))
            self.assertEqual(loaded["source_rating"], original["source_rating"])
            actual = [{key: value for key, value in comment.items() if key != "id"} for comment in loaded["source_comments"]]
            self.assertEqual(actual, original["sample_comments"])
            self.assertEqual(loaded["rating_stats"]["rating_count"], 0)

    def test_reimport_keeps_counts_and_ids(self):
        import_dataset(self.connection, self.document)
        counts = database_counts(self.connection)
        ids = self.execute("SELECT source_subject_id, id FROM movies ORDER BY source_subject_id").fetchall()
        comment_ids = self.execute("SELECT source_comment_id, id FROM source_comments ORDER BY source_comment_id").fetchall()
        import_dataset(self.connection, self.document)
        self.assertEqual(database_counts(self.connection), counts)
        self.assertEqual(self.execute("SELECT source_subject_id, id FROM movies ORDER BY source_subject_id").fetchall(), ids)
        self.assertEqual(self.execute("SELECT source_comment_id, id FROM source_comments ORDER BY source_comment_id").fetchall(), comment_ids)

    def test_metadata_update_preserves_local_records(self):
        import_dataset(self.connection, self.document)
        original = self.document["items"][0]
        movie_id = self.execute("SELECT id FROM movies WHERE source_subject_id = %s", (original["source_subject_id"],)).fetchone()[0]
        user_id = self.execute("INSERT INTO users (username, password_hash, nickname) VALUES ('alice', 'test_hash', '测试用户') RETURNING id").fetchone()[0]
        self.execute("INSERT INTO reviews (user_id, movie_id, rating, content) VALUES (%s, %s, 4, '本地短评')", (user_id, movie_id))
        self.execute("INSERT INTO movie_marks (user_id, movie_id, status) VALUES (%s, %s, 'watched')", (user_id, movie_id))
        changed = deepcopy(original)
        changed.update(title="更新后的标题", tags=["新分类"], directors=["新导演"])
        changed["sample_comments"][0]["content"] = "更新的来源正文"
        import_dataset(self.connection, {"schema_version": 1, "items": [changed]})
        loaded = movie_detail(self.connection, movie_id)
        self.assertEqual(loaded["title"], "更新后的标题")
        self.assertEqual(loaded["tags"], ["新分类"])
        self.assertEqual(loaded["directors"], ["新导演"])
        self.assertEqual(loaded["rating_stats"]["average"], 4)
        self.assertEqual(loaded["local_comments"][0]["content"], "本地短评")
        self.assertEqual(self.execute("SELECT status FROM movie_marks").fetchone()[0], "watched")
        self.assertEqual(database_counts(self.connection)["movies"], 10)

    def test_invalid_input_and_cross_movie_comment_ids(self):
        invalid = deepcopy(self.document)
        invalid["items"][1]["sample_comments"][0]["rating"] = 6
        with self.assertRaises(DataError):
            import_dataset(self.connection, invalid)
        self.assertEqual(database_counts(self.connection)["movies"], 0)
        invalid = deepcopy(self.document)
        invalid["items"][1]["sample_comments"][0]["source_comment_id"] = invalid["items"][0]["sample_comments"][0]["source_comment_id"]
        with self.assertRaises(DataError):
            import_dataset(self.connection, invalid)
        self.assertEqual(database_counts(self.connection)["movies"], 0)

    def test_late_conflict_rolls_back_whole_batch(self):
        import_dataset(self.connection, self.document)
        before = database_counts(self.connection)
        changed = deepcopy(self.document["items"][0])
        changed["title"] = "本次更新应回滚"
        conflicting = deepcopy(self.document["items"][1])
        conflicting.update(source_subject_id="900001", source_url="https://movie.douban.com/subject/900001/")
        with self.assertRaises(DataError):
            import_dataset(self.connection, {"schema_version": 1, "items": [changed, conflicting]})
        self.assertEqual(database_counts(self.connection), before)
        original_title = self.execute("SELECT title FROM movies WHERE source_subject_id = %s", (changed["source_subject_id"],)).fetchone()[0]
        self.assertEqual(original_title, self.document["items"][0]["title"])
