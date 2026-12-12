"""账号、会话校验和个人写入路由。"""

import secrets

from flask import g, jsonify, redirect, render_template, request, url_for

from . import accounts, interactions


def configure_accounts(app, database, error_response):
    @app.errorhandler(accounts.BusinessError)
    def business_error(error):
        return error_response(str(error), error.status)

    @app.before_request
    def load_login_and_check_csrf():
        g.login_session, g.current_user = None, None
        if request.routing_exception:
            return
        token = request.cookies.get(accounts.COOKIE_NAME)
        if token:
            g.login_session = accounts.resolve_session(database(), token)
            g.current_user = g.login_session["user"] if g.login_session else None
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            public_writes = {"api_register", "api_login", "register_page", "login_page", "api_logout", "logout_page"}
            if request.endpoint not in public_writes and g.current_user is None:
                raise accounts.BusinessError("请先登录", 401)
            if request.path.startswith("/api/"):
                if not request.is_json:
                    raise accounts.BusinessError("请使用 application/json 提交请求", 415)
                csrf = request.headers.get("X-CSRF-Token", "")
            else:
                csrf = request.form.get("csrf_token", "")
            if (not g.login_session or not csrf.isascii() or
                    not secrets.compare_digest(csrf, g.login_session["csrf_token"])):
                raise accounts.BusinessError("会话校验失败，请刷新页面后重试", 403)

    @app.context_processor
    def account_context():
        current = getattr(g, "login_session", None)
        return {"current_user": getattr(g, "current_user", None), "csrf_token": current["csrf_token"] if current else ""}

    @app.after_request
    def private_response(response):
        if getattr(g, "login_session", None) or request.path.startswith("/api/auth/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def user():
        if g.current_user is None:
            raise accounts.BusinessError("请先登录", 401)
        return g.current_user

    def json_payload():
        payload = request.get_json()
        if not isinstance(payload, dict):
            raise accounts.BusinessError("请求内容必须是 JSON 对象")
        return payload

    def set_cookie(response, token, current):
        response.set_cookie(accounts.COOKIE_NAME, token, httponly=True, samesite="Lax",
                            secure=False, path="/", expires=current["expires_at"])
        return response

    def ensure_session():
        if g.login_session:
            return None
        with database().transaction():
            token, g.login_session = accounts.create_session(database())
        return token

    def signed_in(token, current, *, api=False, status=200):
        if api:
            response = jsonify({"user": current["user"], "csrf_token": current["csrf_token"]})
            response.status_code = status
        else:
            response = redirect(url_for("index"), code=303)
        return set_cookie(response, token, current)

    @app.get("/api/auth/session")
    def api_session():
        token = ensure_session()
        response = jsonify({"user": g.login_session["user"], "csrf_token": g.login_session["csrf_token"]})
        response.headers["Cache-Control"] = "no-store"
        return set_cookie(response, token, g.login_session) if token else response

    @app.post("/api/auth/register")
    def api_register():
        token, current = accounts.register(database(), json_payload(), g.login_session)
        return signed_in(token, current, api=True, status=201)

    @app.post("/api/auth/login")
    def api_login():
        token, current = accounts.login(database(), json_payload(), g.login_session)
        return signed_in(token, current, api=True)

    def logout_response(*, api):
        with database().transaction():
            accounts.end_session(database(), g.login_session)
        response = app.make_response(("", 204)) if api else redirect(url_for("index"), code=303)
        response.delete_cookie(accounts.COOKIE_NAME, path="/", httponly=True, samesite="Lax")
        return response

    @app.post("/api/auth/logout")
    def api_logout():
        return logout_response(api=True)

    @app.get("/api/me")
    def api_me():
        return jsonify(interactions.personal_records(database(), user()))

    @app.route("/register", methods=["GET", "POST"])
    def register_page():
        if request.method == "POST":
            token, current = accounts.register(database(), request.form, g.login_session)
            return signed_in(token, current)
        token = ensure_session()
        response = app.make_response(render_template("register.html"))
        return set_cookie(response, token, g.login_session) if token else response

    @app.route("/login", methods=["GET", "POST"])
    def login_page():
        if request.method == "POST":
            token, current = accounts.login(database(), request.form, g.login_session)
            return signed_in(token, current)
        token = ensure_session()
        response = app.make_response(render_template("login.html"))
        return set_cookie(response, token, g.login_session) if token else response

    @app.post("/logout")
    def logout_page():
        return logout_response(api=False)

    @app.get("/me")
    def personal_page():
        if g.current_user is None:
            return redirect(url_for("login_page"))
        return render_template("me.html", records=interactions.personal_records(database(), user()))

    @app.post("/api/movies/<int:movie_id>/reviews")
    def api_create_review(movie_id):
        return jsonify({"review": interactions.create_review(database(), user()["id"], movie_id, json_payload())}), 201

    @app.patch("/api/reviews/<int:review_id>")
    def api_update_review(review_id):
        return jsonify({"review": interactions.update_review(database(), user()["id"], review_id, json_payload())})

    @app.delete("/api/reviews/<int:review_id>")
    def api_delete_review(review_id):
        interactions.delete_review(database(), user()["id"], review_id)
        return "", 204

    @app.put("/api/movies/<int:movie_id>/mark")
    def api_mark(movie_id):
        return jsonify(interactions.set_mark(database(), user()["id"], movie_id, json_payload()))

    @app.delete("/api/movies/<int:movie_id>/mark")
    def api_delete_mark(movie_id):
        interactions.delete_mark(database(), user()["id"], movie_id)
        return "", 204

    @app.post("/movies/<int:movie_id>/review")
    def save_review_page(movie_id):
        current = user()
        value = request.form.get("rating", "")
        if value not in ("", "1", "2", "3", "4", "5"):
            raise accounts.BusinessError("评分必须为 1～5 的整数")
        payload = {"rating": int(value) if value else None, "content": request.form.get("content", "")}
        previous = interactions.own_review(database(), current["id"], movie_id)
        if previous:
            interactions.update_review(database(), current["id"], previous["id"], payload)
        else:
            interactions.create_review(database(), current["id"], movie_id, payload)
        return redirect(url_for("detail", movie_id=movie_id), code=303)

    @app.post("/reviews/<int:review_id>/delete")
    def delete_review_page(review_id):
        movie_id = interactions.delete_review(database(), user()["id"], review_id)
        return redirect(url_for("detail", movie_id=movie_id), code=303)

    @app.post("/movies/<int:movie_id>/mark")
    def save_mark_page(movie_id):
        current = user()
        status = request.form.get("status", "")
        if status:
            interactions.set_mark(database(), current["id"], movie_id, {"status": status})
        else:
            interactions.delete_mark(database(), current["id"], movie_id)
        return redirect(url_for("detail", movie_id=movie_id), code=303)
