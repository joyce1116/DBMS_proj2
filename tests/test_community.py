from uuid import uuid4

from bs4 import BeautifulSoup
from psycopg import errors, sql

from _database_support import PostgresCase, ROOT
from douban.accounts import COOKIE_NAME, create_session, resolve_session
from douban.storage import database_counts, import_dataset, initialize_database
from douban.web import create_app


class CommunityTests(PostgresCase):
    def setUp(self):
        super().setUp()
        import_dataset(self.connection, self.document)
        self.app = create_app(connection_factory=lambda: self.connection, close_connections=False)
        self.app.config["TESTING"] = True
        self.ids, self.clients = [], []
        for name in ("alice", "bob", "charlie"):
            uid = self.execute("INSERT INTO users (username, password_hash, nickname) VALUES (%s, 'test_hash', %s) RETURNING id", (name, name)).fetchone()[0]
            token, current = create_session(self.connection, uid)
            client = self.app.test_client()
            client.set_cookie(COOKIE_NAME, token)
            self.ids.append(uid)
            self.clients.append(client)
        self.client, self.other, self.third = self.clients
        self.guest = self.app.test_client()
        self.movies = [row[0] for row in self.execute("SELECT id FROM movies ORDER BY id LIMIT 2").fetchall()]
        self.review = self.execute("INSERT INTO reviews (user_id, movie_id, rating, content) VALUES (%s, %s, 4, '乙的短评') RETURNING id", (self.ids[1], self.movies[0])).fetchone()[0]

    def write(self, method, path, body=None, client=None):
        client = client or self.client
        csrf = client.get("/api/auth/session").json["csrf_token"]
        return client.open(path, method=method, json={} if body is None else body, headers={"X-CSRF-Token": csrf})

    def collection(self, client=None):
        response = self.write("POST", "/api/collections", {"title": "测试片单", "description": "测试简介"}, client)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json["collection"]["id"]

    def reject(self, error, query, params):
        with self.assertRaises(error):
            with self.connection.transaction():
                self.execute(query, params)

    def test_collection_crud_and_recommendations(self):
        cid = self.collection()
        self.assertEqual(self.client.get("/api/me").json["collections"][0]["id"], cid)
        self.assertEqual(self.write("PATCH", f"/api/collections/{cid}", {"title": "改名片单"}).status_code, 200)
        for mid in self.movies:
            self.assertEqual(self.write("POST", f"/api/collections/{cid}/items", {"movie_id": mid, "recommendation": "推荐理由"}).status_code, 201)
        self.assertEqual(len(self.guest.get(f"/api/collections/{cid}").json["items"]), 2)
        self.assertEqual(self.write("PATCH", f"/api/collections/{cid}/items/{self.movies[0]}", {"recommendation": "更新推荐"}).status_code, 200)
        self.assertEqual(self.write("DELETE", f"/api/collections/{cid}/items/{self.movies[0]}").status_code, 204)
        self.assertEqual(len(self.client.get(f"/api/collections/{cid}").json["items"]), 1)
        self.assertEqual(self.write("DELETE", f"/api/collections/{cid}").status_code, 204)
        self.assertEqual(self.execute("SELECT count(*) FROM collection_items").fetchone()[0], 0)
        self.assertEqual(database_counts(self.connection)["movies"], 10)

    def test_collection_visibility_and_owner_permissions(self):
        cid = self.collection()
        self.write("POST", f"/api/collections/{cid}/items", {"movie_id": self.movies[0]})
        self.assertEqual(self.guest.get(f"/api/collections/{cid}").status_code, 200)
        self.assertEqual(len(self.guest.get(f"/api/collections?owner_id={self.ids[0]}").json["items"]), 1)
        operations = [("PATCH", f"/api/collections/{cid}", {"title": "越权"}),
                      ("DELETE", f"/api/collections/{cid}", {}),
                      ("POST", f"/api/collections/{cid}/items", {"movie_id": self.movies[1]}),
                      ("PATCH", f"/api/collections/{cid}/items/{self.movies[0]}", {"recommendation": "越权"}),
                      ("DELETE", f"/api/collections/{cid}/items/{self.movies[0]}", {})]
        for method, path, body in operations:
            with self.subTest(method=method, path=path):
                self.assertEqual(self.write(method, path, body, self.other).status_code, 403)
        self.assertEqual(self.guest.get(f"/api/collections/{cid}").json["title"], "测试片单")

    def create_many_collections(self):
        self.execute("""INSERT INTO collections (owner_id, title)
                        SELECT %s, '片单' || i FROM generate_series(1, 101) i""", (self.ids[0],))
        return [row[0] for row in self.execute("SELECT id FROM collections ORDER BY id DESC")]

    def test_collection_api_pagination_and_owner_filter(self):
        ids = self.create_many_collections()
        other = self.collection(self.other)
        self.assertEqual(len(self.guest.get("/api/collections").json["items"]), 20)
        for filters, expected in [({}, [other, *ids]), ({"owner_id": self.ids[0]}, ids)]:
            with self.subTest(filters=filters):
                def fetch(**params):
                    return self.guest.get("/api/collections", query_string={**filters, **params}).json

                first = fetch(limit=100)
                second = fetch(page=2, page_size=100, limit=1)
                self.assertEqual((first["page"], first["page_size"], first["total"]), (1, 100, len(expected)))
                self.assertEqual((second["page"], second["page_size"], second["total"]), (2, 100, len(expected)))
                self.assertEqual([item["id"] for item in first["items"]], expected[:100])
                self.assertEqual([item["id"] for item in second["items"]], expected[100:])
                self.assertEqual(fetch(page=2, limit=100), second)
                self.assertEqual(fetch(page=3, page_size=100)["items"], [])

    def test_public_and_profile_collection_navigation(self):
        ids = self.create_many_collections()
        self.create_large_network()

        def page(url):
            response = self.guest.get(url)
            self.assertEqual(response.status_code, 200)
            return BeautifulSoup(response.text, "html.parser")

        def links(doc):
            return [a["href"] for a in doc.select("#collections li a:first-child")]

        def check_navigation(path):
            first = page(path)
            self.assertEqual(links(first), [f"/collections/{cid}" for cid in ids[:100]])
            last = page(first.select_one('#collections a[rel="next"]')["href"])
            self.assertEqual(links(last), [f"/collections/{ids[-1]}"])
            self.assertIsNone(last.select_one('#collections a[rel="next"]'))
            back = page(last.select_one('#collections a[rel="prev"]')["href"])
            self.assertEqual(links(back), links(first))
            return last

        check_navigation("/collections")
        last = check_navigation(f"/users/{self.ids[0]}?following_page=2&followers_page=2")
        for section in ("following", "followers"):
            self.assertEqual(len(last.select(f"#{section} li a")), 1)
            previous = page(last.select_one(f'#{section} a[rel="prev"]')["href"])
            self.assertEqual(links(previous), links(last))

    def test_collection_movie_selector_add_from_second_page(self):
        cid = self.collection()
        self.execute("""INSERT INTO movies (source_subject_id, source_url, title, release_year, summary,
                                           source_average, source_rating_count)
                        SELECT i::text, 'https://movie.douban.com/subject/' || i || '/', '电影' || i,
                               2020, '简介', 0, 0 FROM generate_series(900000001, 900000091) i""")
        ids = [row[0] for row in self.execute("SELECT id FROM movies ORDER BY id")]
        url = f"/collections/{cid}"
        first = BeautifulSoup(self.client.get(url).text, "html.parser")
        self.assertEqual([int(o["value"]) for o in first.select("#movies option")], ids[:100])
        next_url = first.select_one('#movies a[rel="next"]')["href"]
        second = BeautifulSoup(self.client.get(next_url).text, "html.parser")
        self.assertEqual([int(o["value"]) for o in second.select("#movies option")], ids[100:])
        self.assertIsNone(second.select_one('#movies a[rel="next"]'))
        self.assertIsNotNone(second.select_one('#movies a[rel="prev"]'))
        form = second.select_one("#movies form")
        response = self.client.post(form["action"], data={
            "csrf_token": form.select_one('[name="csrf_token"]')["value"],
            "movie_id": form.select_one("option")["value"], "recommendation": "第二页推荐",
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.request.args["movies_page"], "2")
        self.assertIn("第二页推荐", response.text)
        items = self.guest.get(f"/api/collections/{cid}").json["items"]
        self.assertEqual([item["movie_id"] for item in items], [ids[-1]])
        self.assertNotIn('name="movie_id"', self.other.get(next_url).text)

    def test_collection_page_validation_and_empty_lists(self):
        self.assertEqual(self.guest.get("/api/collections").json,
                         {"items": [], "page": 1, "page_size": 20, "total": 0})
        self.assertIn("暂无片单", self.guest.get("/collections").text)
        cid = self.collection()
        for path in ("/api/collections?page=0", "/api/collections?page_size=101", "/api/collections?limit=0",
                     "/collections?page=x", f"/users/{self.ids[0]}?collections_page=-1",
                     f"/collections/{cid}?movies_page=1000001"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 400)
        for path in ("/collections?page=2", f"/users/{self.ids[0]}?collections_page=2",
                     f"/collections/{cid}?movies_page=2"):
            with self.subTest(path=path):
                doc = BeautifulSoup(self.client.get(path).text, "html.parser")
                self.assertIn("本页没有记录", doc.text)
                self.assertIsNotNone(doc.select_one('a[rel="prev"]'))

    def test_collection_validation_duplicates_and_missing_items(self):
        for body in ({}, {"title": " "}, {"title": "x" * 101}, {"title": "a", "description": "x" * 2001}, {"title": "a", "owner_id": self.ids[1]}):
            self.assertEqual(self.write("POST", "/api/collections", body).status_code, 400)
        cid = self.collection()
        path = f"/api/collections/{cid}/items"
        for value in (True, 1.5, "1", -1):
            self.assertEqual(self.write("POST", path, {"movie_id": value}).status_code, 400)
        self.assertEqual(self.write("POST", path, {"movie_id": 9223372036854775807}).status_code, 404)
        self.assertEqual(self.write("POST", path, {"movie_id": self.movies[0], "recommendation": "x" * 1001}).status_code, 400)
        self.assertEqual(self.write("POST", path, {"movie_id": self.movies[0]}).status_code, 201)
        self.assertEqual(self.write("POST", path, {"movie_id": self.movies[0]}).status_code, 409)
        self.assertEqual(self.write("DELETE", f"{path}/{self.movies[1]}").status_code, 404)
        self.assertEqual(self.guest.get("/api/collections/9223372036854775807").status_code, 404)

    def test_like_duplicate_unlike_and_viewer_state(self):
        path = f"/api/reviews/{self.review}/likes"
        first = self.write("POST", path)
        self.assertEqual(first.status_code, 201)
        self.assertEqual(first.json["like_count"], 1)
        self.assertEqual(self.write("POST", path).status_code, 409)
        own = self.client.get(f"/api/movies/{self.movies[0]}").json
        public = self.guest.get(f"/api/movies/{self.movies[0]}").json
        self.assertTrue(own["local_comments"][0]["liked_by_me"])
        self.assertFalse(public["local_comments"][0]["liked_by_me"])
        self.assertEqual(public["local_comments"][0]["like_count"], 1)
        self.write("POST", path, client=self.third)
        self.assertEqual(self.client.get(f"/api/movies/{self.movies[0]}").json["rating_stats"]["rating_count"], 1)
        self.assertEqual(self.write("DELETE", path).status_code, 204)
        self.assertEqual(self.write("DELETE", path).status_code, 204)
        self.assertEqual(self.guest.get(f"/api/movies/{self.movies[0]}").json["local_comments"][0]["like_count"], 1)

    def test_like_self_rating_only_and_missing_review(self):
        self.assertEqual(self.write("POST", f"/api/reviews/{self.review}/likes", client=self.other).status_code, 400)
        rating_only = self.execute("INSERT INTO reviews (user_id, movie_id, rating) VALUES (%s, %s, 5) RETURNING id", (self.ids[2], self.movies[0])).fetchone()[0]
        self.assertEqual(self.write("POST", f"/api/reviews/{rating_only}/likes").status_code, 400)
        self.assertEqual(self.write("POST", "/api/reviews/9223372036854775807/likes").status_code, 404)

    def test_like_sql_constraints_and_cleanup_on_comment_removal(self):
        self.reject(errors.CheckViolation, "INSERT INTO review_likes (user_id, review_id) VALUES (%s, %s)", (self.ids[1], self.review))
        self.execute("INSERT INTO review_likes (user_id, review_id) VALUES (%s, %s)", (self.ids[0], self.review))
        self.reject(errors.UniqueViolation, "INSERT INTO review_likes (user_id, review_id) VALUES (%s, %s)", (self.ids[0], self.review))
        self.reject(errors.ForeignKeyViolation, "INSERT INTO review_likes (user_id, review_id) VALUES (%s, %s)", (self.ids[0], 9223372036854775807))
        self.assertEqual(self.write("PATCH", f"/api/reviews/{self.review}", {"content": None}, self.other).status_code, 200)
        self.assertEqual(self.execute("SELECT count(*) FROM review_likes").fetchone()[0], 0)
        self.assertEqual(self.guest.get(f"/api/movies/{self.movies[0]}").json["local_comments"], [])
        self.reject(errors.CheckViolation, "INSERT INTO review_likes (user_id, review_id) VALUES (%s, %s)", (self.ids[0], self.review))

    def test_likes_clean_when_author_changes_or_review_deleted(self):
        for uid in (self.ids[0], self.ids[2]):
            self.execute("INSERT INTO review_likes (user_id, review_id) VALUES (%s, %s)", (uid, self.review))
        self.execute("UPDATE reviews SET user_id = %s WHERE id = %s", (self.ids[0], self.review))
        self.assertEqual(self.execute("SELECT user_id FROM review_likes").fetchall(), [(self.ids[2],)])
        self.assertEqual(self.write("DELETE", f"/api/reviews/{self.review}").status_code, 204)
        self.assertEqual(self.execute("SELECT count(*) FROM review_likes").fetchone()[0], 0)

    def test_follow_lists_counts_duplicate_and_unfollow(self):
        path = f"/api/users/{self.ids[1]}/follow"
        self.assertEqual(self.write("POST", path).status_code, 201)
        self.assertEqual(self.write("POST", path).status_code, 409)
        profile = self.client.get(f"/api/users/{self.ids[1]}").json
        self.assertTrue(profile["is_following"])
        self.assertEqual(profile["follower_count"], 1)
        self.assertEqual(self.client.get(f"/api/users/{self.ids[0]}/following").json["items"][0]["id"], self.ids[1])
        self.assertEqual(self.guest.get(f"/api/users/{self.ids[1]}/followers").json["items"][0]["id"], self.ids[0])
        self.assertEqual(self.write("DELETE", path).status_code, 204)
        self.assertEqual(self.write("DELETE", path).status_code, 204)
        self.assertEqual(self.client.get(f"/api/users/{self.ids[1]}").json["follower_count"], 0)

    def create_large_network(self):
        self.execute("""INSERT INTO users (username, password_hash, nickname)
                        SELECT 'guest' || i, 'test_hash', 'guest' || i FROM generate_series(1, 99) i""")
        # 同一事务中所有关注时间相同，第二排序键必须稳定。
        owner = self.ids[0]
        self.execute("INSERT INTO follows (follower_id, followed_id) SELECT %s, id FROM users WHERE id <> %s",
                     (owner, owner))
        self.execute("INSERT INTO follows (follower_id, followed_id) SELECT id, %s FROM users WHERE id <> %s",
                     (owner, owner))
        return [row[0] for row in self.execute("SELECT id FROM users ORDER BY id")]

    def test_user_and_connection_api_pagination(self):
        ids = self.create_large_network()
        for path, expected in [("/api/users", ids), (f"/api/users/{ids[0]}/following", ids[1:]),
                               (f"/api/users/{ids[0]}/followers", ids[1:])]:
            with self.subTest(path=path):
                self.assertEqual(len(self.guest.get(path).json["items"]), 20)
                first = self.guest.get(path + "?limit=100").json
                second = self.guest.get(path + "?page=2&page_size=100").json
                self.assertEqual((first["page"], first["page_size"], first["total"]), (1, 100, len(expected)))
                self.assertEqual((second["page"], second["page_size"], second["total"]), (2, 100, len(expected)))
                self.assertEqual([item["id"] for item in first["items"]], expected[:100])
                self.assertEqual([item["id"] for item in second["items"]], expected[100:])
                self.assertEqual(self.guest.get(path + "?page=2&limit=100").json, second)
                self.assertEqual(self.guest.get(path + "?page=3&limit=100").json["items"], [])

    def test_profile_independent_pages_and_community_navigation(self):
        ids = self.create_large_network()

        def page(url):
            response = self.guest.get(url)
            self.assertEqual(response.status_code, 200)
            return BeautifulSoup(response.text, "html.parser")

        first = page(f"/users/{ids[0]}")
        following = page(first.select_one('#following a[rel="next"]')["href"])
        self.assertEqual(len(following.select("#following li")), 1)
        self.assertEqual(len(following.select("#followers li")), 100)
        both = page(following.select_one('#followers a[rel="next"]')["href"])
        for section in ("following", "followers"):
            self.assertEqual([a["href"] for a in both.select(f"#{section} li a")], [f"/users/{ids[-1]}"])
            self.assertIsNone(both.select_one(f'#{section} a[rel="next"]'))
        back = page(both.select_one('#following a[rel="prev"]')["href"])
        self.assertEqual(len(back.select("#following li")), 100)
        self.assertEqual(len(back.select("#followers li")), 1)
        directory = page(page("/community").select_one('a[rel="next"]')["href"])
        self.assertEqual([a["href"] for a in directory.select("ul li a")], [f"/users/{uid}" for uid in ids[100:]])
        self.assertIsNone(directory.select_one('a[rel="next"]'))
        self.assertEqual(len(page(directory.select_one('a[rel="prev"]')["href"]).select("ul li")), 100)

    def test_user_page_validation_and_empty_lists(self):
        owner = self.ids[0]
        for url in ("/api/users?page=0", "/api/users?page_size=101", "/community?page=-1",
                    f"/api/users/{owner}/following?page=x", f"/api/users/{owner}/followers?limit=0",
                    f"/users/{owner}?following_page=0", f"/users/{owner}?followers_page=1000001"):
            with self.subTest(url=url):
                self.assertEqual(self.guest.get(url).status_code, 400)
        for direction in ("following", "followers"):
            self.assertEqual(self.guest.get(f"/api/users/{owner}/{direction}").json,
                             {"items": [], "page": 1, "page_size": 20, "total": 0})
            self.assertEqual(self.guest.get(f"/api/users/9223372036854775807/{direction}").status_code, 404)

    def test_follow_sql_self_duplicate_and_invalid_target(self):
        self.assertEqual(self.write("POST", f"/api/users/{self.ids[0]}/follow").status_code, 400)
        self.assertEqual(self.write("POST", "/api/users/9223372036854775807/follow").status_code, 404)
        self.reject(errors.CheckViolation, "INSERT INTO follows (follower_id, followed_id) VALUES (%s, %s)", (self.ids[0], self.ids[0]))
        self.execute("INSERT INTO follows (follower_id, followed_id) VALUES (%s, %s)", (self.ids[0], self.ids[1]))
        self.reject(errors.UniqueViolation, "INSERT INTO follows (follower_id, followed_id) VALUES (%s, %s)", (self.ids[0], self.ids[1]))

    def test_feed_follows_current_reviews_and_delete(self):
        self.assertEqual(self.client.get("/api/feed").json["items"], [])
        self.write("POST", f"/api/users/{self.ids[1]}/follow")
        other_review = self.execute("INSERT INTO reviews (user_id, movie_id, rating) VALUES (%s, %s, 2) RETURNING id", (self.ids[1], self.movies[1])).fetchone()[0]
        self.execute("INSERT INTO reviews (user_id, movie_id, rating) VALUES (%s, %s, 1)", (self.ids[2], self.movies[0]))
        items = self.client.get("/api/feed").json["items"]
        self.assertEqual([item["id"] for item in items], [other_review, self.review])
        self.assertEqual(len(self.client.get("/api/feed?limit=1").json["items"]), 1)
        self.write("PATCH", f"/api/reviews/{self.review}", {"content": "更新后的动态"}, self.other)
        self.assertEqual(self.client.get("/api/feed").json["items"][1]["content"], "更新后的动态")
        self.write("DELETE", f"/api/reviews/{self.review}", client=self.other)
        self.assertEqual(len(self.client.get("/api/feed").json["items"]), 1)
        self.write("DELETE", f"/api/users/{self.ids[1]}/follow")
        self.assertEqual(self.client.get("/api/feed").json["items"], [])

    def test_community_auth_csrf_and_query_validation(self):
        self.assertEqual(self.guest.get("/api/feed").status_code, 401)
        self.assertEqual(self.guest.post("/api/collections", json={"title": "a"}).status_code, 401)
        self.assertEqual(self.client.post("/api/collections", json={"title": "a"}).status_code, 403)
        for path in ("/api/feed?limit=0", "/api/users?limit=101", "/api/collections?owner_id=abc"):
            self.assertEqual(self.client.get(path).status_code, 400)
        self.assertEqual(self.client.get("/api/collections?owner_id=9223372036854775807").status_code, 200)

    def test_collection_direct_constraints_and_movie_cascade(self):
        cid = self.collection()
        self.execute("INSERT INTO collection_items (collection_id, movie_id) VALUES (%s, %s)", (cid, self.movies[0]))
        self.reject(errors.UniqueViolation, "INSERT INTO collection_items (collection_id, movie_id) VALUES (%s, %s)", (cid, self.movies[0]))
        self.reject(errors.ForeignKeyViolation, "INSERT INTO collection_items (collection_id, movie_id) VALUES (%s, %s)", (cid, 9223372036854775807))
        self.execute("DELETE FROM movies WHERE id = %s", (self.movies[0],))
        self.assertEqual(self.execute("SELECT count(*) FROM collection_items").fetchone()[0], 0)
        self.assertEqual(self.execute("SELECT count(*) FROM collections").fetchone()[0], 1)

    def test_user_deletion_cascades_community_records(self):
        cid = self.collection(self.other)
        self.write("POST", f"/api/collections/{cid}/items", {"movie_id": self.movies[0]}, self.other)
        self.write("POST", f"/api/users/{self.ids[1]}/follow")
        self.write("POST", f"/api/reviews/{self.review}/likes")
        self.execute("DELETE FROM users WHERE id = %s", (self.ids[1],))
        for table in ("collections", "collection_items", "review_likes", "follows"):
            self.assertEqual(self.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone()[0], 0)
        self.assertEqual(self.execute("SELECT count(*) FROM movies").fetchone()[0], 10)

    def test_html_collection_follow_like_feed_and_escaping(self):
        csrf = self.client.get("/api/auth/session").json["csrf_token"]
        response = self.client.post("/collections", data={"csrf_token": csrf, "title": "网页片单", "description": "简介"})
        self.assertEqual(response.status_code, 303)
        cid = self.execute("SELECT id FROM collections").fetchone()[0]
        self.assertEqual(self.client.post(f"/collections/{cid}/items", data={"csrf_token": csrf, "movie_id": self.movies[0], "recommendation": "网页推荐"}).status_code, 303)
        self.assertIn("网页推荐", self.guest.get(f"/collections/{cid}").text)
        visitor = BeautifulSoup(self.other.get(f"/collections/{cid}").text, "html.parser")
        self.assertFalse(visitor.select(f'form[action="/collections/{cid}/edit"]'))
        self.assertEqual(self.client.post(f"/reviews/{self.review}/like", data={"csrf_token": csrf, "action": "like"}).status_code, 303)
        self.assertEqual(self.client.post(f"/users/{self.ids[1]}/follow", data={"csrf_token": csrf, "action": "follow"}).status_code, 303)
        self.assertIn("乙的短评", self.client.get("/community").text)
        self.assertIn("网页片单", self.client.get("/me").text)
        self.assertIn("alice", self.guest.get(f"/users/{self.ids[1]}").text)
        self.write("PATCH", f"/api/collections/{cid}", {"title": "<script>alert(1)</script>"})
        html = self.guest.get(f"/collections/{cid}").text
        self.assertIn("&lt;script&gt;", html)
        self.assertIsNone(BeautifulSoup(html, "html.parser").find("script"))

    def test_upgrade_from_version_two_preserves_session_and_data(self):
        name = "douban_test_" + uuid4().hex
        with self.connection.transaction(force_rollback=True):
            self.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
            self.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(name)))
            for filename in ("001_core.sql", "002_sessions.sql"):
                self.connection.execute((ROOT / "migrations" / filename).read_text(encoding="utf-8"), prepare=False)
            self.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            self.execute("INSERT INTO schema_migrations (version) VALUES (1), (2)")
            import_dataset(self.connection, self.document)
            uid = self.execute("INSERT INTO users (username, password_hash, nickname) VALUES ('existing', 'test_hash', '已有用户') RETURNING id").fetchone()[0]
            token, current = create_session(self.connection, uid)
            before = database_counts(self.connection)
            self.assertTrue(initialize_database(self.connection))
            self.assertEqual(database_counts(self.connection), before)
            self.assertEqual(resolve_session(self.connection, token)["user"]["id"], uid)
            self.assertEqual(self.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall(), [(1,), (2,), (3,)])
            self.assertFalse(initialize_database(self.connection))
