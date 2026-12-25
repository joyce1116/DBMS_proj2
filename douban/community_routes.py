"""社区 API 和表单，与账号路由共用登录和 CSRF 校验。"""

from flask import g, jsonify, redirect, render_template, request, url_for

from . import community as model
from .accounts import BusinessError
from .queries import list_movies


def configure_community(app, database, integer_argument):
    def viewer():
        return g.current_user["id"] if g.current_user else None

    def user_id():
        if viewer() is None:
            raise BusinessError("请先登录", 401)
        return viewer()

    def payload():
        result = request.get_json()
        if not isinstance(result, dict):
            raise BusinessError("请求内容必须是 JSON 对象")
        return result

    def empty_payload():
        if payload():
            raise BusinessError("此操作只接受空 JSON 对象")

    def limit():
        return integer_argument("limit", 20, 1, 100)

    def page(name="page"):
        return integer_argument(name, 1, 1, 1_000_000)

    def api_pagination():
        # 兼容原接口的 limit，优先使用与电影列表一致的 page_size。
        size = integer_argument("page_size", 20, 1, 100) if "page_size" in request.args else limit()
        return {"page": page(), "page_size": size}

    @app.get("/api/collections")
    def api_collections():
        owner = integer_argument("owner_id", 1, 1, 9223372036854775807) if "owner_id" in request.args else None
        return jsonify(model.list_collections(database(), owner_id=owner, **api_pagination()))

    @app.post("/api/collections")
    def api_create_collection():
        return jsonify({"collection": model.create_collection(database(), user_id(), payload())}), 201

    @app.get("/api/collections/<int:collection_id>")
    def api_collection(collection_id):
        return jsonify(model.get_collection(database(), collection_id))

    @app.patch("/api/collections/<int:collection_id>")
    def api_update_collection(collection_id):
        return jsonify({"collection": model.update_collection(database(), user_id(), collection_id, payload())})

    @app.delete("/api/collections/<int:collection_id>")
    def api_delete_collection(collection_id):
        empty_payload()
        model.delete_collection(database(), user_id(), collection_id)
        return "", 204

    @app.post("/api/collections/<int:collection_id>/items")
    def api_add_item(collection_id):
        model.add_item(database(), user_id(), collection_id, payload())
        return jsonify(model.get_collection(database(), collection_id)), 201

    @app.patch("/api/collections/<int:collection_id>/items/<int:movie_id>")
    def api_edit_item(collection_id, movie_id):
        model.change_item(database(), user_id(), collection_id, movie_id, payload())
        return jsonify(model.get_collection(database(), collection_id))

    @app.delete("/api/collections/<int:collection_id>/items/<int:movie_id>")
    def api_remove_item(collection_id, movie_id):
        empty_payload()
        model.change_item(database(), user_id(), collection_id, movie_id)
        return "", 204

    @app.route("/api/reviews/<int:review_id>/likes", methods=["POST", "DELETE"])
    def api_like(review_id):
        empty_payload()
        result = model.like_review(database(), user_id(), review_id, remove=request.method == "DELETE")
        return ("", 204) if request.method == "DELETE" else (jsonify(result), 201)

    @app.get("/api/users")
    def api_users():
        return jsonify(model.list_users(database(), viewer_id=viewer(), **api_pagination()))

    @app.get("/api/users/<int:target_id>")
    def api_profile(target_id):
        return jsonify(model.profile(database(), target_id, viewer()))

    @app.route("/api/users/<int:target_id>/follow", methods=["POST", "DELETE"])
    def api_follow(target_id):
        empty_payload()
        remove = request.method == "DELETE"
        model.follow(database(), user_id(), target_id, remove=remove)
        return ("", 204) if remove else (jsonify({"following": True, "user_id": target_id}), 201)

    @app.get("/api/users/<int:target_id>/following")
    def api_following(target_id):
        target = model.profile(database(), target_id)
        return jsonify(model.connections(database(), target, **api_pagination()))

    @app.get("/api/users/<int:target_id>/followers")
    def api_followers(target_id):
        target = model.profile(database(), target_id)
        return jsonify(model.connections(database(), target, followers=True, **api_pagination()))

    @app.get("/api/feed")
    def api_feed():
        return jsonify({"items": model.feed(database(), user_id(), limit=limit())})

    @app.route("/collections", methods=["GET", "POST"])
    def collections_page():
        if request.method == "POST":
            item = model.create_collection(database(), user_id(), {"title": request.form.get("title", ""), "description": request.form.get("description", "")})
            return redirect(url_for("collection_page", collection_id=item["id"]), code=303)
        return render_template("collections.html", collections=model.list_collections(database(), page=page(), page_size=100))

    @app.get("/collections/<int:collection_id>")
    def collection_page(collection_id):
        collection = model.get_collection(database(), collection_id)
        movies = None
        if collection["owner_id"] == viewer():
            movies = list_movies(database(), page=page("movies_page"), page_size=100)
        return render_template("collection.html", collection=collection, movies=movies)

    @app.post("/collections/<int:collection_id>/edit")
    def collection_edit_page(collection_id):
        model.update_collection(database(), user_id(), collection_id, {"title": request.form.get("title", ""), "description": request.form.get("description", "")})
        return redirect(url_for("collection_page", collection_id=collection_id), code=303)

    @app.post("/collections/<int:collection_id>/delete")
    def collection_delete_page(collection_id):
        model.delete_collection(database(), user_id(), collection_id)
        return redirect(url_for("collections_page"), code=303)

    @app.post("/collections/<int:collection_id>/items")
    def item_add_page(collection_id):
        movies_page = page("movies_page")
        raw = request.form.get("movie_id", "")
        if not raw.isascii() or not raw.isdigit() or len(raw) > 19:
            raise BusinessError("电影 ID 不合法")
        model.add_item(database(), user_id(), collection_id, {"movie_id": int(raw), "recommendation": request.form.get("recommendation", "")})
        return redirect(url_for("collection_page", collection_id=collection_id,
                                movies_page=movies_page if movies_page > 1 else None), code=303)

    @app.post("/collections/<int:collection_id>/items/<int:movie_id>/edit")
    def item_edit_page(collection_id, movie_id):
        model.change_item(database(), user_id(), collection_id, movie_id, {"recommendation": request.form.get("recommendation", "")})
        return redirect(url_for("collection_page", collection_id=collection_id), code=303)

    @app.post("/collections/<int:collection_id>/items/<int:movie_id>/delete")
    def item_delete_page(collection_id, movie_id):
        model.change_item(database(), user_id(), collection_id, movie_id)
        return redirect(url_for("collection_page", collection_id=collection_id), code=303)

    @app.post("/reviews/<int:review_id>/like")
    def like_page(review_id):
        action = request.form.get("action", "like")
        if action not in ("like", "unlike"):
            raise BusinessError("点赞操作不合法")
        result = model.like_review(database(), user_id(), review_id, remove=action == "unlike")
        return redirect(url_for("detail", movie_id=result["movie_id"]), code=303)

    @app.post("/users/<int:target_id>/follow")
    def follow_page(target_id):
        action = request.form.get("action", "follow")
        if action not in ("follow", "unfollow"):
            raise BusinessError("关注操作不合法")
        model.follow(database(), user_id(), target_id, remove=action == "unfollow")
        return redirect(url_for("profile_page", target_id=target_id), code=303)

    @app.get("/users/<int:target_id>")
    def profile_page(target_id):
        target = model.profile(database(), target_id, viewer())
        return render_template("profile.html", profile=target,
                               following=model.connections(database(), target, page=page("following_page"), page_size=100),
                               followers=model.connections(database(), target, followers=True, page=page("followers_page"), page_size=100),
                               collections=model.list_collections(database(), owner_id=target_id,
                                                                  page=page("collections_page"), page_size=100))

    @app.get("/community")
    def community_page():
        return render_template("community.html", people=model.list_users(database(), viewer_id=viewer(), page=page(), page_size=100),
                               activities=model.feed(database(), viewer(), limit=100) if viewer() else [])
