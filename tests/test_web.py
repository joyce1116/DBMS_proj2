from bs4 import BeautifulSoup

from _database_support import PostgresCase
from douban.storage import import_dataset
from douban.web import create_app


class WebTests(PostgresCase):
    def setUp(self):
        super().setUp()
        import_dataset(self.connection, self.document)
        self.app = create_app(connection_factory=lambda: self.connection, close_connections=False)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.movie_id = self.execute("SELECT id FROM movies WHERE source_subject_id = '1292052'").fetchone()[0]

    def test_health_and_movie_list(self):
        self.assertEqual(self.client.get("/api/health").json, {"status": "ok"})
        response = self.client.get("/api/movies")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["total"], 10)
        self.assertEqual(len(response.json["items"]), 10)
        self.assertTrue(all(movie["rating_stats"]["rating_count"] == 0 for movie in response.json["items"]))

    def test_chinese_and_case_insensitive_search(self):
        chinese = self.client.get("/api/movies", query_string={"q": "救赎"}).json
        self.assertEqual(chinese["total"], 1)
        self.assertEqual(chinese["items"][0]["source_subject_id"], "1292052")
        english = self.client.get("/api/movies", query_string={"q": "inTERSTELLAR"}).json
        self.assertEqual(english["items"][0]["source_subject_id"], "1889243")

    def test_tag_combination_and_pagination(self):
        self.assertEqual(self.client.get("/api/movies", query_string={"tag": "科幻"}).json["total"], 2)
        combined = self.client.get("/api/movies", query_string={"q": "盗梦", "tag": "科幻"}).json
        self.assertEqual(combined["total"], 1)
        self.assertEqual(self.client.get("/api/movies", query_string={"q": "阿甘", "tag": "科幻"}).json["total"], 0)
        first = self.client.get("/api/movies?page=1&page_size=3").json
        second = self.client.get("/api/movies?page=2&page_size=3").json
        self.assertEqual(first["total"], 10)
        self.assertEqual(len(second["items"]), 3)
        self.assertTrue({m["id"] for m in first["items"]}.isdisjoint({m["id"] for m in second["items"]}))

    def test_search_wildcards_and_sql_text_are_literal(self):
        for value in ("%", "_", "!", "%' OR TRUE --"):
            with self.subTest(value=value):
                response = self.client.get("/api/movies", query_string={"q": value})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json["total"], 0)
        self.assertEqual(self.client.get("/api/movies", query_string={"tag": "剧情' OR TRUE --"}).json["total"], 0)

    def test_detail_and_unrated_source_comment(self):
        response = self.client.get(f"/api/movies/{self.movie_id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["source_subject_id"], "1292052")
        self.assertTrue(response.json["summary"])
        self.assertEqual(len(response.json["source_comments"]), 2)
        self.assertIsNone(response.json["rating_stats"]["average"])
        self.assertEqual(sum(response.json["rating_stats"]["distribution"].values()), 0)
        movie_id = self.execute("SELECT movie_id FROM source_comments WHERE rating IS NULL").fetchone()[0]
        comments = self.client.get(f"/api/movies/{movie_id}").json["source_comments"]
        self.assertTrue(any(comment["rating"] is None for comment in comments))

    def test_tags_and_counts(self):
        response = self.client.get("/api/tags")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json["items"]), 13)
        counts = {tag["name"]: tag["movie_count"] for tag in response.json["items"]}
        self.assertEqual(counts["科幻"], 2)

    def test_local_empty_and_source_rankings(self):
        local = self.client.get("/api/rankings").json
        self.assertEqual(local, {"basis": "local", "scale": 5, "items": []})
        source = self.client.get("/api/rankings?basis=source").json
        self.assertEqual(source["scale"], 10)
        self.assertEqual(len(source["items"]), 10)
        self.assertEqual(source["items"][0]["source_subject_id"], "1292052")
        scores = [movie["source_rating"]["average"] for movie in source["items"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_empty_ranking_message_matches_basis(self):
        self.execute("UPDATE movies SET source_rating_count = 0")
        for basis, expected in (("local", "暂无本站评分。"), ("source", "暂无豆瓣来源评分。")):
            with self.subTest(basis=basis):
                params = {"basis": basis}
                self.assertEqual(self.client.get("/api/rankings", query_string=params).json["items"], [])
                page = self.client.get("/rankings", query_string=params)
                self.assertEqual(page.status_code, 200)
                self.assertEqual(BeautifulSoup(page.text, "html.parser").select_one("ol").get_text(strip=True), expected)

    def test_local_ranking_ties_and_detail_statistics(self):
        first = self.execute("INSERT INTO users (username, password_hash, nickname) VALUES ('alice', 'test_hash', '甲') RETURNING id").fetchone()[0]
        second = self.execute("INSERT INTO users (username, password_hash, nickname) VALUES ('bob', 'test_hash', '乙') RETURNING id").fetchone()[0]
        other = self.execute("SELECT id FROM movies WHERE id <> %s ORDER BY id LIMIT 1", (self.movie_id,)).fetchone()[0]
        for user, movie in ((first, self.movie_id), (second, self.movie_id), (first, other)):
            self.execute("INSERT INTO reviews (user_id, movie_id, rating, content) VALUES (%s, %s, 5, '测试本地短评')", (user, movie))
        ranked = self.client.get("/api/rankings").json
        self.assertEqual([movie["id"] for movie in ranked["items"]], [self.movie_id, other])
        detail = self.client.get(f"/api/movies/{self.movie_id}").json
        self.assertEqual(detail["rating_stats"]["average"], 5)
        self.assertEqual(detail["rating_stats"]["rating_count"], 2)
        self.assertEqual(detail["rating_stats"]["distribution"]["5"], 2)
        self.assertEqual(len(detail["local_comments"]), 2)

    def test_local_rankings_use_unrounded_average_before_limit(self):
        users = [row[0] for row in self.execute(
            """INSERT INTO users (username, password_hash, nickname)
               SELECT 'voter' || i, 'test_hash', 'voter' || i FROM generate_series(1, 250) i RETURNING id"""
        ).fetchall()]
        a, b, c, d = [row[0] for row in self.execute("SELECT id FROM movies ORDER BY id LIMIT 4")]
        # A 均分 3.996，B 均分 4。C 与 D 的均分为 4.25 和 4.2，不能用整数除法。
        for movie_id, ratings in [(a, [3] + [4] * 249), (b, [4]), (c, [5, 4, 4, 4]), (d, [5, 4, 4, 4, 4])]:
            with self.connection.cursor() as cursor:
                cursor.executemany("INSERT INTO reviews (user_id, movie_id, rating) VALUES (%s, %s, %s)",
                                   [(uid, movie_id, rating) for uid, rating in zip(users, ratings)])
        ranked = self.client.get("/api/rankings").json["items"]
        self.assertEqual([row["id"] for row in ranked], [c, d, b, a])
        self.assertEqual([row["rating_stats"]["average"] for row in ranked], [4.25, 4.2, 4.0, 4.0])
        self.assertEqual(self.client.get("/api/rankings?limit=3").json["items"], ranked[:3])
        html = BeautifulSoup(self.client.get("/rankings").text, "html.parser")
        self.assertEqual([link["href"] for link in html.select("ol a")],
                         [f"/movies/{mid}" for mid in (c, d, b, a)])

    def test_invalid_parameters_and_not_found(self):
        for path in ("/api/movies?page=0", "/api/movies?page=abc", "/api/movies?page_size=101", "/api/rankings?basis=unknown", "/api/rankings?limit=0"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.json)
        self.assertEqual(self.client.get("/api/movies/9223372036854775807").status_code, 404)
        self.assertEqual(self.client.get("/api/missing").status_code, 404)
        self.assertEqual(self.client.post("/api/movies").status_code, 405)

    def test_html_list_detail_rankings_and_escaping(self):
        index = self.client.get("/")
        self.assertEqual(index.status_code, 200)
        self.assertIn("肖申克的救赎", index.text)
        self.assertEqual(len(BeautifulSoup(self.client.get(f"/movies/{self.movie_id}").text, "html.parser").select("article.comment")), 2)
        self.assertIn("暂无本站评分", self.client.get("/rankings").text)
        self.assertIn("肖申克的救赎", self.client.get("/rankings?basis=source").text)
        self.execute("UPDATE movies SET title = '<script>alert(1)</script>' WHERE id = %s", (self.movie_id,))
        html = self.client.get(f"/movies/{self.movie_id}").text
        self.assertIn("&lt;script&gt;", html)
        self.assertIsNone(BeautifulSoup(html, "html.parser").find("script"))
