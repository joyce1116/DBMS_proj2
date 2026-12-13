from bs4 import BeautifulSoup
from psycopg import sql
from uuid import uuid4
from werkzeug.security import check_password_hash

from _database_support import PostgresCase, ROOT
from douban.accounts import COOKIE_NAME
from douban.storage import database_counts, import_dataset, initialize_database
from douban.web import create_app


class AccountTests(PostgresCase):
    def setUp(self):
        super().setUp()
        import_dataset(self.connection, self.document)
        self.app = create_app(connection_factory=lambda: self.connection, close_connections=False)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.movie_id = self.execute("SELECT id FROM movies WHERE source_subject_id = '1292052'").fetchone()[0]

    def write(self, method, path, payload, client=None):
        client = client or self.client
        csrf = client.get("/api/auth/session").json["csrf_token"]
        return client.open(path, method=method, json=payload, headers={"X-CSRF-Token": csrf})

    def register(self, username="alice", client=None):
        response = self.write("POST", "/api/auth/register", {"username": username, "nickname": username, "password": "test-password-123"}, client)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json["user"]

    def stats(self):
        return self.client.get(f"/api/movies/{self.movie_id}").json["rating_stats"]

    def test_registration_hash_and_normalization(self):
        user = self.register(" Alice ")
        self.assertEqual(user["username"], "alice")
        stored = self.execute("SELECT password_hash FROM users WHERE id = %s", (user["id"],)).fetchone()[0]
        self.assertNotEqual(stored, "test-password-123")
        self.assertTrue(stored.startswith("scrypt:"))
        self.assertTrue(check_password_hash(stored, "test-password-123"))
        self.assertNotIn("password_hash", self.client.get("/api/me").json["user"])

    def test_duplicate_and_invalid_registration(self):
        self.register()
        response = self.write("POST", "/api/auth/register", {"username": "ALICE", "nickname": "重复", "password": "test-password-123"})
        self.assertEqual(response.status_code, 409)
        for field, value in (("username", ""), ("username", "a b"), ("username", "x" * 51), ("nickname", " "), ("nickname", "x" * 81), ("password", "short"), ("password", True)):
            payload = {"username": "bob", "nickname": "昵称", "password": "test-password-123"}
            payload[field] = value
            with self.subTest(field=field, value=value):
                self.assertEqual(self.write("POST", "/api/auth/register", payload).status_code, 400)
        self.assertEqual(self.execute("SELECT count(*) FROM users").fetchone()[0], 1)

    def test_login_logout_rotation_and_old_cookie(self):
        anonymous = self.client.get("/api/auth/session")
        old_token = self.client.get_cookie(COOKIE_NAME).value
        self.register()
        logged_token = self.client.get_cookie(COOKIE_NAME).value
        self.assertNotEqual(old_token, logged_token)
        old_client = self.app.test_client()
        old_client.set_cookie(COOKIE_NAME, old_token)
        self.assertEqual(old_client.get("/api/me").status_code, 401)
        self.assertEqual(self.write("POST", "/api/auth/logout", {}).status_code, 204)
        self.assertIsNone(self.client.get_cookie(COOKIE_NAME))
        old_client.set_cookie(COOKIE_NAME, logged_token)
        self.assertEqual(old_client.get("/api/me").status_code, 401)
        failed = self.write("POST", "/api/auth/login", {"username": "alice", "password": "wrong-password"})
        self.assertEqual(failed.status_code, 401)
        success = self.write("POST", "/api/auth/login", {"username": " ALICE ", "password": "test-password-123"})
        self.assertEqual(success.status_code, 200)
        self.assertEqual(self.client.get("/api/me").json["user"]["username"], "alice")

    def test_expired_forged_and_deleted_user_sessions(self):
        user = self.register()
        raw_token = self.client.get_cookie(COOKIE_NAME).value
        self.assertNotEqual(self.execute("SELECT token_hash FROM sessions WHERE user_id = %s", (user["id"],)).fetchone()[0], raw_token)
        self.execute("UPDATE sessions SET created_at = CURRENT_TIMESTAMP - INTERVAL '2 days', expires_at = CURRENT_TIMESTAMP - INTERVAL '1 day'")
        self.assertEqual(self.client.get("/api/me").status_code, 401)
        self.client.set_cookie(COOKIE_NAME, "forged-token")
        self.assertEqual(self.client.get("/api/me").status_code, 401)
        self.write("POST", "/api/auth/login", {"username": "alice", "password": "test-password-123"})
        self.execute("DELETE FROM users WHERE id = %s", (user["id"],))
        self.assertEqual(self.execute("SELECT count(*) FROM sessions WHERE user_id = %s", (user["id"],)).fetchone()[0], 0)
        self.assertEqual(self.client.get("/api/me").status_code, 401)

    def test_unauthenticated_write_and_personal_page(self):
        self.assertEqual(self.client.get("/api/me").status_code, 401)
        self.assertEqual(self.client.get("/me").status_code, 302)
        self.assertEqual(self.client.post(f"/api/movies/{self.movie_id}/reviews", json={"rating": 5}).status_code, 401)
        self.assertEqual(self.client.put(f"/api/movies/{self.movie_id}/mark", json={"status": "wish"}).status_code, 401)

    def test_csrf_and_json_validation(self):
        self.register()
        path = f"/api/movies/{self.movie_id}/reviews"
        self.assertEqual(self.client.post(path, json={"rating": 5}).status_code, 403)
        self.assertEqual(self.client.post(path, json={"rating": 5}, headers={"X-CSRF-Token": "wrong"}).status_code, 403)
        other = self.app.test_client()
        token = other.get("/api/auth/session").json["csrf_token"]
        self.assertEqual(self.client.post(path, json={"rating": 5}, headers={"X-CSRF-Token": token}).status_code, 403)
        csrf = self.client.get("/api/auth/session").json["csrf_token"]
        self.assertEqual(self.client.post(path, json=[], headers={"X-CSRF-Token": csrf}).status_code, 400)
        self.assertEqual(self.client.post(path, data="rating=5", headers={"X-CSRF-Token": csrf}).status_code, 415)
        self.assertEqual(self.execute("SELECT count(*) FROM reviews").fetchone()[0], 0)

    def test_review_create_edit_remove_rating_and_delete(self):
        self.register()
        response = self.write("POST", f"/api/movies/{self.movie_id}/reviews", {"rating": 5, "content": "初始短评"})
        self.assertEqual(response.status_code, 201)
        review_id = response.json["review"]["id"]
        self.assertEqual(self.stats()["average"], 5)
        changed = self.write("PATCH", f"/api/reviews/{review_id}", {"rating": 3})
        self.assertEqual(changed.json["review"]["content"], "初始短评")
        self.assertEqual(self.stats()["distribution"]["3"], 1)
        self.write("PATCH", f"/api/reviews/{review_id}", {"content": "修改短评", "rating": None})
        self.assertEqual(self.stats()["rating_count"], 0)
        self.assertIsNone(self.stats()["average"])
        self.write("PATCH", f"/api/reviews/{review_id}", {"rating": 2})
        self.assertEqual(self.stats()["average"], 2)
        self.assertEqual(self.write("DELETE", f"/api/reviews/{review_id}", {}).status_code, 204)
        self.assertIsNone(self.stats()["average"])
        self.assertEqual(self.stats()["rating_count"], 0)
        self.assertEqual(len(self.client.get(f"/api/movies/{self.movie_id}").json["source_comments"]), 2)

    def test_duplicate_and_invalid_review_fields(self):
        self.register()
        path = f"/api/movies/{self.movie_id}/reviews"
        for value in (0, 6, 2.5, "5", True, [], {}):
            with self.subTest(rating=value):
                self.assertEqual(self.write("POST", path, {"rating": value}).status_code, 400)
        for payload in ({}, {"content": " "}, {"content": "x" * 1001}, {"rating": 5, "user_id": 999}):
            with self.subTest(payload=str(payload)[:50]):
                self.assertEqual(self.write("POST", path, payload).status_code, 400)
        response = self.write("POST", path, {"rating": 5})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.write("POST", path, {"rating": 3}).status_code, 409)
        review_id = response.json["review"]["id"]
        self.assertEqual(self.write("PATCH", f"/api/reviews/{review_id}", {"rating": None}).status_code, 400)
        self.assertEqual(self.stats()["average"], 5)

    def test_comment_only_and_missing_records(self):
        self.register()
        response = self.write("POST", f"/api/movies/{self.movie_id}/reviews", {"content": "只有短评"})
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(response.json["review"]["rating"])
        self.assertEqual(self.stats()["rating_count"], 0)
        self.assertEqual(self.write("POST", "/api/movies/9223372036854775807/reviews", {"rating": 5}).status_code, 404)
        self.assertEqual(self.write("PATCH", "/api/reviews/9223372036854775807", {"rating": 5}).status_code, 404)

    def test_ownership_personal_records_and_two_user_statistics(self):
        self.register()
        response = self.write("POST", f"/api/movies/{self.movie_id}/reviews", {"rating": 5, "content": "甲的短评"})
        first_id = response.json["review"]["id"]
        self.write("PUT", f"/api/movies/{self.movie_id}/mark", {"status": "wish"})
        other = self.app.test_client()
        self.register("bob", other)
        response = self.write("POST", f"/api/movies/{self.movie_id}/reviews", {"rating": 1, "content": "乙的短评"}, other)
        self.assertEqual(self.stats()["average"], 3)
        self.assertEqual(self.stats()["rating_count"], 2)
        for method in ("PATCH", "DELETE"):
            self.assertEqual(self.write(method, f"/api/reviews/{first_id}", {"rating": 2}, other).status_code, 403)
        self.assertEqual(self.client.get("/api/me").json["reviews"][0]["content"], "甲的短评")
        self.assertEqual(other.get("/api/me").json["reviews"][0]["content"], "乙的短评")
        self.assertEqual(other.get("/api/me").json["marks"], [])
        self.write("PATCH", f"/api/reviews/{first_id}", {"rating": 4})
        self.assertEqual(self.stats()["average"], 2.5)
        self.write("DELETE", f"/api/reviews/{response.json['review']['id']}", {}, other)
        self.assertEqual(self.stats()["average"], 4)
        self.assertEqual(self.stats()["rating_count"], 1)

    def test_mark_create_update_clear_and_validation(self):
        self.register()
        path = f"/api/movies/{self.movie_id}/mark"
        for status in ("wish", "watching", "watched"):
            self.assertEqual(self.write("PUT", path, {"status": status}).status_code, 200)
            self.assertEqual(self.execute("SELECT count(*) FROM movie_marks").fetchone()[0], 1)
        self.assertEqual(self.client.get("/api/me").json["marks"][0]["status"], "watched")
        self.assertEqual(self.write("PUT", path, {"status": "unknown"}).status_code, 400)
        self.assertEqual(self.write("PUT", path, {"status": "wish", "user_id": 999}).status_code, 400)
        self.assertEqual(self.write("DELETE", path, {}).status_code, 204)
        self.assertEqual(self.client.get("/api/me").json["marks"], [])

    def test_html_registration_review_mark_profile_and_logout(self):
        def form_token(path):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            return BeautifulSoup(response.text, "html.parser").find("input", attrs={"name": "csrf_token"})["value"]
        csrf = form_token("/register")
        response = self.client.post("/register", data={"csrf_token": csrf, "username": "alice", "nickname": "测试昵称", "password": "test-password-123"})
        self.assertEqual(response.status_code, 303)
        csrf = form_token(f"/movies/{self.movie_id}")
        self.assertEqual(self.client.post(f"/movies/{self.movie_id}/review", data={"csrf_token": csrf, "rating": "5", "content": "网页短评"}).status_code, 303)
        self.client.post(f"/movies/{self.movie_id}/review", data={"csrf_token": csrf, "rating": "4", "content": "修改网页短评"})
        self.assertEqual(self.execute("SELECT count(*) FROM reviews").fetchone()[0], 1)
        self.assertEqual(self.stats()["average"], 4)
        self.client.post(f"/movies/{self.movie_id}/mark", data={"csrf_token": csrf, "status": "watched"})
        profile = self.client.get("/me")
        self.assertIn("修改网页短评", profile.text)
        self.assertIn("看过", profile.text)
        review_id = self.execute("SELECT id FROM reviews").fetchone()[0]
        self.assertEqual(self.client.post(f"/reviews/{review_id}/delete", data={"csrf_token": csrf}).status_code, 303)
        self.assertEqual(self.client.post("/logout", data={"csrf_token": csrf}).status_code, 303)
        self.assertEqual(self.client.get("/api/me").status_code, 401)
        csrf = form_token("/login")
        self.assertEqual(self.client.post("/login", data={"csrf_token": csrf, "username": "alice", "password": "test-password-123"}).status_code, 303)


class MigrationTests(PostgresCase):
    def test_version_one_upgrade_preserves_data_and_matches_snapshot(self):
        name = "douban_test_" + uuid4().hex
        with self.connection.transaction(force_rollback=True):
            self.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
            self.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(name)))
            self.connection.execute((ROOT / "migrations/001_core.sql").read_text(encoding="utf-8"), prepare=False)
            self.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            self.execute("INSERT INTO schema_migrations (version) VALUES (1)")
            import_dataset(self.connection, self.document)
            user_id = self.execute("INSERT INTO users (username, password_hash, nickname) VALUES ('existing_user', 'test_hash', '已有用户') RETURNING id").fetchone()[0]
            movie_id = self.execute("SELECT id FROM movies ORDER BY id LIMIT 1").fetchone()[0]
            self.execute("INSERT INTO reviews (user_id, movie_id, rating, content) VALUES (%s, %s, 4, '升级前短评')", (user_id, movie_id))
            self.execute("INSERT INTO movie_marks (user_id, movie_id, status) VALUES (%s, %s, 'watched')", (user_id, movie_id))
            before = database_counts(self.connection)
            self.assertTrue(initialize_database(self.connection))
            self.assertEqual(database_counts(self.connection), before)
            self.assertEqual(self.execute("SELECT content FROM reviews").fetchone()[0], "升级前短评")
            self.assertEqual(self.execute("SELECT status FROM movie_marks").fetchone()[0], "watched")
            self.assertEqual(self.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall(), [(1,), (2,), (3,)])
            self.assertFalse(initialize_database(self.connection))
            self.assertEqual(self.execute("SELECT count(*) FROM sessions").fetchone()[0], 0)
            columns = self.execute("SELECT table_name, column_name, data_type, is_nullable FROM information_schema.columns WHERE table_schema = current_schema() AND table_name <> 'schema_migrations' ORDER BY table_name, ordinal_position").fetchall()
        snapshot = "douban_test_" + uuid4().hex
        with self.connection.transaction(force_rollback=True):
            self.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(snapshot)))
            self.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(snapshot)))
            self.connection.execute((ROOT / "schema.sql").read_text(encoding="utf-8"), prepare=False)
            self.assertEqual(self.execute("SELECT table_name, column_name, data_type, is_nullable FROM information_schema.columns WHERE table_schema = current_schema() ORDER BY table_name, ordinal_position").fetchall(), columns)
