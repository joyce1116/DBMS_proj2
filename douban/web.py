"""本地电影浏览、账号与个人操作。"""

import re

from flask import Flask, abort, g, jsonify, render_template, request
import psycopg
from werkzeug.exceptions import HTTPException

from .database import DatabaseConfigError, connect
from .queries import QueryError, list_movies, list_tags, movie_detail, rankings
from .interactions import own_review
from .account_routes import configure_accounts
from .community_routes import configure_community


def create_app(*, connection_factory=None, close_connections=True) -> Flask:
    app = Flask(__name__)
    app.json.ensure_ascii = False
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024

    def default_connection():
        writable = request.method not in ("GET", "HEAD") or request.endpoint in ("login_page", "register_page", "api_session")
        return connect(autocommit=True, read_only=not writable)

    factory = connection_factory or default_connection

    def database():
        if "database" not in g:
            g.database = factory()
        return g.database

    @app.teardown_appcontext
    def close_database(error=None):
        connection = g.pop("database", None)
        if connection is not None and close_connections:
            connection.close()

    def integer_argument(name, default, minimum, maximum):
        value = request.args.get(name, str(default))
        if not re.fullmatch(r"[0-9]+", value) or len(value) > len(str(maximum)) or not minimum <= int(value) <= maximum:
            raise QueryError(f"{name} 需为 {minimum}～{maximum} 的整数")
        return int(value)

    def movie_results():
        return list_movies(database(), keyword=request.args.get("q", ""), tag=request.args.get("tag", ""),
                           page=integer_argument("page", 1, 1, 1_000_000),
                           page_size=integer_argument("page_size", 20, 1, 100))

    def ranking_results():
        return rankings(database(), basis=request.args.get("basis", "local"),
                        limit=integer_argument("limit", 20, 1, 100))

    def find_movie(movie_id):
        if movie_id < 1 or movie_id > 9223372036854775807:
            abort(404)
        result = movie_detail(database(), movie_id, g.current_user["id"] if g.current_user else None)
        if result is None:
            abort(404)
        return result

    def error_response(message, code):
        if request.path.startswith("/api/"):
            return jsonify({"error": message}), code
        return render_template("error.html", message=message), code

    @app.errorhandler(QueryError)
    def invalid_query(error):
        return error_response(str(error), 400)

    @app.errorhandler(HTTPException)
    def http_error(error):
        messages = {404: "未找到该页面或电影", 405: "此接口不支持该请求方法"}
        return error_response(messages.get(error.code, "请求失败"), error.code)

    @app.errorhandler(psycopg.Error)
    @app.errorhandler(DatabaseConfigError)
    def database_error(error):
        app.logger.error("数据库请求失败：%s", type(error).__name__)
        return error_response("数据库暂不可用，请检查连接配置及初始化状态", 503)

    @app.get("/api/health")
    def health():
        database().execute("SELECT 1")
        return jsonify({"status": "ok"})

    @app.get("/api/movies")
    def api_movies():
        return jsonify(movie_results())

    @app.get("/api/tags")
    def api_tags():
        return jsonify({"items": list_tags(database())})

    @app.get("/api/movies/<int:movie_id>")
    def api_movie(movie_id):
        return jsonify(find_movie(movie_id))

    @app.get("/api/rankings")
    def api_rankings():
        return jsonify(ranking_results())

    @app.get("/")
    def index():
        return render_template("movies.html", result=movie_results(), tags=list_tags(database()),
                               keyword=request.args.get("q", ""), selected_tag=request.args.get("tag", ""))

    @app.get("/movies/<int:movie_id>")
    def detail(movie_id):
        movie = find_movie(movie_id)
        previous, status = None, ""
        if g.current_user:
            previous = own_review(database(), g.current_user["id"], movie_id)
            row = database().execute("SELECT status FROM movie_marks WHERE user_id = %s AND movie_id = %s", (g.current_user["id"], movie_id)).fetchone()
            status = row[0] if row else ""
        return render_template("movie.html", movie=movie, own_review=previous, mark_status=status)

    @app.get("/rankings")
    def ranking_page():
        return render_template("rankings.html", result=ranking_results())

    configure_accounts(app, database, error_response)
    configure_community(app, database, integer_argument)
    return app
