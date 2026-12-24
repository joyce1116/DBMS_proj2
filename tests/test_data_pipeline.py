"""数据准备测试：自编输入覆盖异常情况，保存的真实页面覆盖样本解析。"""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

from douban.__main__ import PROJECT_ROOT, main, project_path, write_dataset
from douban.data import DataError, clean_dataset, clean_movie, validate_dataset
from douban.scraper import FetchError, fetch_html, parse_movie_html


HTML = """<!doctype html><html><head><meta charset="utf-8">
<link rel="canonical" href="https://movie.douban.com/subject/100001/">
</head><body>
<h1><span property="v:itemreviewed"> 测试电影甲 </span><span class="year">(2001)</span></h1>
<a rel="v:directedBy"> 测试导演 </a>
<span property="v:genre">剧情</span><span property="v:genre"> 犯罪 </span>
<span property="v:genre">剧情</span>
<div id="link-report-intra"><span property="v:summary">  简介第一句。<br>简介第二句。 </span></div>
<strong property="v:average">8.4</strong><span property="v:votes">1000</span>
<div class="comment-item" data-cid="200001"><span class="comment-info">
<a> 测试读者甲 </a><span class="allstar50 rating"></span></span>
<span class="short">  测试短评&nbsp;正文。 </span></div>
<div class="comment-item" data-cid="200002"><span class="comment-info">
<a>测试读者乙</a></span><span class="short">未打星的测试短评。</span></div>
</body></html>"""


def movie() -> dict:
    return parse_movie_html(HTML, "100001")


class CleaningTests(unittest.TestCase):
    def test_complete_html_and_source_rating(self):
        value = movie()
        self.assertEqual(value["title"], "测试电影甲")
        self.assertEqual(value["year"], 2001)
        self.assertEqual(value["directors"], ["测试导演"])
        self.assertEqual(value["tags"], ["剧情", "犯罪"])
        self.assertEqual(value["summary"], "简介第一句。 简介第二句。")
        self.assertEqual(value["source_rating"], {"average": 8.4, "scale": 10, "rating_count": 1000})
        self.assertEqual(value["sample_comments"][0]["content"], "测试短评 正文。")
        self.assertEqual(value["sample_comments"][0]["rating"], 5)
        self.assertIsNone(value["sample_comments"][1]["rating"])

    def test_expanded_summary_is_preferred(self):
        html = HTML.replace("</div>\n<strong", '<span class="all hidden">完整简介。</span></div>\n<strong', 1)
        self.assertEqual(parse_movie_html(html, "100001")["summary"], "完整简介。")

    def test_comment_limit(self):
        self.assertEqual(len(parse_movie_html(HTML, "100001", 1)["sample_comments"]), 1)
        for value in (0, 6, True):
            with self.subTest(value=value), self.assertRaises(DataError):
                parse_movie_html(HTML, "100001", value)

    def test_cleaning_is_repeatable(self):
        value = movie()
        self.assertEqual(clean_movie(value), value)
        document = clean_dataset([value])
        self.assertEqual(validate_dataset(document), document)

    def test_duplicate_movies_and_comments(self):
        value = movie()
        value["sample_comments"].append(deepcopy(value["sample_comments"][0]))
        result = clean_dataset([value, deepcopy(value)])
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(len(result["items"][0]["sample_comments"]), 2)

    def test_conflicting_duplicates_are_rejected(self):
        first = movie()
        second = deepcopy(first)
        second["title"] = "冲突名称"
        with self.assertRaises(DataError):
            clean_dataset([first, second])
        extra = deepcopy(first["sample_comments"][0])
        extra["content"] = "冲突短评"
        first["sample_comments"].append(extra)
        with self.assertRaises(DataError):
            clean_movie(first)

    def test_comment_id_cannot_belong_to_two_movies(self):
        first = movie()
        second = parse_movie_html(HTML.replace("100001", "100002"), "100002")
        # 同一编号即使正文一致，也只能引用一部电影。
        for content in (first["sample_comments"][0]["content"], "另一条正文"):
            second["sample_comments"][0]["content"] = content
            with self.subTest(content=content), self.assertRaisesRegex(DataError, "200001.*100001.*100002"):
                validate_dataset({"schema_version": 1, "items": [first, second]})

    def test_missing_required_fields(self):
        for field in ("title", "year", "directors", "tags", "summary", "source_rating", "sample_comments"):
            value = movie()
            del value[field]
            with self.subTest(field=field), self.assertRaises(DataError):
                clean_movie(value)

    def test_empty_fields_are_rejected(self):
        for field, invalid in (("title", " \n "), ("summary", ""), ("directors", []), ("tags", [" "]), ("sample_comments", [])):
            value = movie()
            value[field] = invalid
            with self.subTest(field=field), self.assertRaises(DataError):
                clean_movie(value)

    def test_source_rating_range_and_types(self):
        for invalid in (-0.1, 10.1, float("nan"), float("inf"), "NaN", True, None, [], "bad"):
            value = movie()
            value["source_rating"]["average"] = invalid
            with self.subTest(value=invalid), self.assertRaises(DataError):
                clean_movie(value)
        for field, invalid in (("scale", 5), ("scale", "10"), ("rating_count", -1), ("rating_count", True), ("rating_count", 1.5)):
            value = movie()
            value["source_rating"][field] = invalid
            with self.subTest(field=field, value=invalid), self.assertRaises(DataError):
                clean_movie(value)

    def test_comment_rating_is_integer_one_to_five(self):
        for invalid in (0, 6, 2.5, True, "3.5"):
            value = movie()
            value["sample_comments"][0]["rating"] = invalid
            with self.subTest(value=invalid), self.assertRaises(DataError):
                clean_movie(value)

    def test_source_identity_and_year_validation(self):
        for field, invalid in (("source_subject_id", "../100001"), ("source_subject_id", "0100001"), ("source_subject_id", 100001), ("source_url", "https://example.com/"), ("source", "other"), ("kind", "book"), ("year", True), ("year", 0)):
            value = movie()
            value[field] = invalid
            with self.subTest(field=field, value=invalid), self.assertRaises(DataError):
                clean_movie(value)

    def test_empty_dataset_and_wrong_version(self):
        for value in ({}, {"schema_version": True, "items": [movie()]}, {"schema_version": 2, "items": [movie()]}, {"schema_version": 1, "items": []}):
            with self.subTest(value=value), self.assertRaises(DataError):
                validate_dataset(value)


class PageAndNetworkTests(unittest.TestCase):
    def test_security_and_incomplete_pages_are_rejected(self):
        for html in ('<html><title>豆瓣</title><p>载入中...</p></html>', "", HTML.replace('class="year"', 'class="missing"'), HTML.replace("(2001)", "待定"), HTML.replace('class="comment-item"', 'class="missing"'), HTML.replace("allstar50", "allstar60"), HTML.replace('data-cid="200001"', "")):
            with self.subTest(html=html[:40]), self.assertRaises((FetchError, DataError)):
                parse_movie_html(html, "100001")

    def test_wrong_saved_page_is_rejected(self):
        canonical = '<link rel="canonical" href="https://movie.douban.com/subject/100001/">'
        og = '<meta property="og:url" content="https://movie.douban.com/subject/100001/">'
        og_html = HTML.replace(canonical, og)
        self.assertEqual(parse_movie_html(og_html, "100001")["title"], "测试电影甲")
        conflicting = HTML.replace(canonical, canonical + og.replace("100001", "100002"))
        for html, sid in ((HTML, "100002"), (og_html, "100002"), (conflicting, "100001")):
            with self.subTest(sid=sid), self.assertRaises(FetchError):
                parse_movie_html(html, sid)

    def test_http_success_and_request_configuration(self):
        session = Mock()
        session.get.return_value = Mock(status_code=200, url="https://movie.douban.com/subject/100001/", text=HTML)
        self.assertEqual(fetch_html(session, "100001"), HTML)
        self.assertFalse(session.get.call_args.kwargs["allow_redirects"])
        self.assertEqual(session.get.call_args.kwargs["timeout"], (10, 20))

    def test_redirect_http_errors_and_wrong_host(self):
        for status in (302, 403, 429, 500):
            session = Mock()
            session.get.return_value = Mock(status_code=status)
            with self.subTest(status=status), self.assertRaises(FetchError):
                fetch_html(session, "100001")
            self.assertEqual(session.get.call_count, 1)
        session = Mock()
        session.get.return_value = Mock(status_code=200, url="https://sec.douban.com/c")
        with self.assertRaises(FetchError):
            fetch_html(session, "100001")

    def test_connection_error(self):
        session = Mock()
        session.get.side_effect = requests.ConnectionError("模拟连接失败")
        with self.assertRaises(FetchError):
            fetch_html(session, "100001")


class SavedSampleTests(unittest.TestCase):
    def test_saved_movie_sample_matches_cleaned_dataset(self):
        paths = sorted((PROJECT_ROOT / "data/html").glob("*.html"))
        expected_ids = {"1292052", "1291546", "1292720", "1292722", "1291561", "1295644", "1292063", "1889243", "3541415", "25662329"}
        self.assertEqual({path.stem for path in paths}, expected_ids)
        document = json.loads((PROJECT_ROOT / "data/movies.json").read_text(encoding="utf-8"))
        movies = [parse_movie_html(path.read_text(encoding="utf-8-sig"), path.stem) for path in paths]
        self.assertEqual(document, clean_dataset(movies))
        self.assertEqual(len(document["items"]), 10)
        self.assertEqual(sum(len(movie["sample_comments"]) for movie in movies), 20)
        tags = {tag for movie in movies for tag in movie["tags"]}
        self.assertTrue({"剧情", "爱情", "动画", "科幻", "犯罪"}.issubset(tags))
        parsed = next(movie for movie in movies if movie["source_subject_id"] == "1292052")
        self.assertEqual(parsed["title"], "肖申克的救赎 The Shawshank Redemption")
        self.assertEqual(parsed["year"], 1994)
        self.assertEqual(parsed["directors"], ["弗兰克·德拉邦特"])
        self.assertEqual(parsed["tags"], ["剧情", "犯罪"])
        self.assertEqual(parsed["source_rating"]["average"], 9.7)
        self.assertEqual([comment["rating"] for comment in parsed["sample_comments"]], [5, 5])


class CommandTests(unittest.TestCase):
    def setUp(self):
        (PROJECT_ROOT / "tmp").mkdir(exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(dir=PROJECT_ROOT / "tmp")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def run_command(self, args):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            status = main(args)
        return status, output.getvalue()

    def test_html_to_json_and_query(self):
        source = self.root / "html"
        source.mkdir()
        (source / "100001.html").write_text(HTML, encoding="utf-8-sig")
        target = self.root / "movies.json"
        status, message = self.run_command(["parse-html", "--input", str(source), "--output", str(target)])
        self.assertEqual(status, 0, message)
        self.assertIn("1 部电影，2 条示例短评", message)
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), clean_dataset([movie()]))
        status, message = self.run_command(["check", "--input", str(target)])
        self.assertEqual(status, 0, message)
        self.assertIn("检查通过", message)

    def test_ten_html_files_to_json(self):
        source = self.root / "html"
        source.mkdir()
        for index, value in enumerate(range(100001, 100011)):
            html = HTML.replace("100001", str(value))
            html = html.replace("200001", str(200001 + 2 * index)).replace("200002", str(200002 + 2 * index))
            (source / f"{value}.html").write_text(html, encoding="utf-8")
        target = self.root / "movies.json"
        status, message = self.run_command(["parse-html", "--input", str(source), "--output", str(target)])
        self.assertEqual(status, 0, message)
        self.assertIn("10 部电影，20 条示例短评", message)
        document = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(len(document["items"]), 10)
        self.assertEqual(len({item["source_subject_id"] for item in document["items"]}), 10)
        comment_ids = {c["source_comment_id"] for item in document["items"] for c in item["sample_comments"]}
        self.assertEqual(len(comment_ids), 20)

    def test_cross_movie_comment_conflict_preserves_output(self):
        source = self.root / "html"
        source.mkdir()
        for sid in ("100001", "100002"):
            (source / f"{sid}.html").write_text(HTML.replace("100001", sid), encoding="utf-8")
        target = self.root / "movies.json"
        write_dataset(clean_dataset([movie()]), target)
        original = target.read_bytes()
        status, message = self.run_command(["parse-html", "--input", str(source), "--output", str(target)])
        self.assertEqual(status, 1)
        self.assertIn("200001", message)
        self.assertEqual(target.read_bytes(), original)
        invalid = self.root / "invalid.json"
        second = parse_movie_html((source / "100002.html").read_text(encoding="utf-8"), "100002")
        invalid.write_text(json.dumps({"schema_version": 1, "items": [movie(), second]}), encoding="utf-8")
        status, message = self.run_command(["check", "--input", str(invalid)])
        self.assertEqual(status, 1)
        self.assertIn("200001", message)

    def test_failed_batch_preserves_existing_file(self):
        target = self.root / "movies.json"
        write_dataset(clean_dataset([movie()]), target)
        original = target.read_bytes()
        with patch("douban.__main__.fetch_html", side_effect=[HTML, FetchError("模拟第二部电影采集失败")]), patch("douban.__main__.time.sleep"):
            status, message = self.run_command(["fetch", "--ids", "100001", "100002", "--output", str(target)])
        self.assertEqual(status, 1)
        self.assertIn("采集失败", message)
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_failed_first_fetch_does_not_create_file(self):
        target = self.root / "movies.json"
        with patch("douban.__main__.fetch_html", side_effect=FetchError("模拟访问限制")):
            status, message = self.run_command(["fetch", "--ids", "100001", "--output", str(target)])
        self.assertEqual(status, 1)
        self.assertIn("访问限制", message)
        self.assertFalse(target.exists())

    def test_duplicate_ids_only_fetch_once(self):
        target = self.root / "movies.json"
        with patch("douban.__main__.fetch_html", return_value=HTML) as fetch:
            status, message = self.run_command(["fetch", "--ids", "100001", "100001", "--output", str(target)])
        self.assertEqual(status, 0, message)
        self.assertEqual(fetch.call_count, 1)

    def test_bad_arguments_do_not_start_network(self):
        target = self.root / "movies.json"
        for args in (["--ids", "../100001"], ["--ids", "1", "2", "3", "4", "5", "6"], ["--ids", "100001", "--interval", "0"], ["--ids", "100001", "--interval", "nan"]):
            with self.subTest(args=args), patch("douban.__main__.fetch_html") as fetch:
                status, _ = self.run_command(["fetch", *args, "--output", str(target)])
                self.assertEqual(status, 1)
                fetch.assert_not_called()
                self.assertFalse(target.exists())

    def test_file_paths_are_confined_to_project(self):
        with self.assertRaises(DataError):
            project_path(PROJECT_ROOT.parent / "outside.json")

    def test_empty_html_directory_and_bad_json(self):
        status, _ = self.run_command(["parse-html", "--input", str(self.root), "--output", str(self.root / "movies.json")])
        self.assertEqual(status, 1)
        source = self.root / "invalid.json"
        source.write_text("{broken", encoding="utf-8")
        status, _ = self.run_command(["check", "--input", str(source)])
        self.assertEqual(status, 1)


if __name__ == "__main__":
    unittest.main()
