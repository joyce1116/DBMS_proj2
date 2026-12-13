-- 核心表定义，适用于 PostgreSQL 14 及以上版本。
-- 在空数据库或测试专用 schema 内执行；事务由调用方统一管理。

CREATE TABLE users (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username VARCHAR(50) NOT NULL,
    password_hash TEXT NOT NULL,
    nickname VARCHAR(80) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_users_username UNIQUE (username),
    CONSTRAINT ck_users_username CHECK (
        username ~ '[^[:space:]]' AND username = lower(btrim(username))
    ),
    CONSTRAINT ck_users_password_hash CHECK (password_hash ~ '[^[:space:]]'),
    CONSTRAINT ck_users_nickname CHECK (nickname ~ '[^[:space:]]')
);

CREATE TABLE movies (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_subject_id TEXT NOT NULL,
    source_url TEXT NOT NULL,
    title TEXT NOT NULL,
    release_year SMALLINT NOT NULL,
    summary TEXT NOT NULL,
    source_average NUMERIC NOT NULL,
    source_rating_count BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_movies_source_subject UNIQUE (source_subject_id),
    CONSTRAINT uq_movies_source_url UNIQUE (source_url),
    CONSTRAINT ck_movies_source_subject CHECK (source_subject_id ~ '^[1-9][0-9]*$'),
    CONSTRAINT ck_movies_source_url CHECK (
        source_url = 'https://movie.douban.com/subject/' || source_subject_id || '/'
    ),
    CONSTRAINT ck_movies_title CHECK (title ~ '[^[:space:]]'),
    CONSTRAINT ck_movies_year CHECK (release_year BETWEEN 1000 AND 9999),
    CONSTRAINT ck_movies_summary CHECK (summary ~ '[^[:space:]]'),
    CONSTRAINT ck_movies_source_average CHECK (source_average BETWEEN 0 AND 10),
    CONSTRAINT ck_movies_source_count CHECK (source_rating_count >= 0)
);

CREATE TABLE directors (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name TEXT NOT NULL,
    CONSTRAINT uq_directors_name UNIQUE (name),
    CONSTRAINT ck_directors_name CHECK (name ~ '[^[:space:]]')
);

CREATE TABLE movie_directors (
    movie_id BIGINT NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
    director_id BIGINT NOT NULL REFERENCES directors(id) ON DELETE RESTRICT,
    PRIMARY KEY (movie_id, director_id)
);

CREATE TABLE tags (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name TEXT NOT NULL,
    CONSTRAINT uq_tags_name UNIQUE (name),
    CONSTRAINT ck_tags_name CHECK (name ~ '[^[:space:]]')
);

CREATE TABLE movie_tags (
    movie_id BIGINT NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
    tag_id BIGINT NOT NULL REFERENCES tags(id) ON DELETE RESTRICT,
    PRIMARY KEY (movie_id, tag_id)
);

-- 来源短评保存公开显示名，不建立可登录账号。
CREATE TABLE source_comments (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    movie_id BIGINT NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
    source_comment_id TEXT NOT NULL,
    author_display_name TEXT NOT NULL,
    content TEXT NOT NULL,
    rating NUMERIC,
    imported_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_source_comments_id UNIQUE (source_comment_id),
    CONSTRAINT ck_source_comments_id CHECK (source_comment_id ~ '^[1-9][0-9]*$'),
    CONSTRAINT ck_source_comments_author CHECK (author_display_name ~ '[^[:space:]]'),
    CONSTRAINT ck_source_comments_content CHECK (content ~ '[^[:space:]]'),
    CONSTRAINT ck_source_comments_rating CHECK (
        rating BETWEEN 1 AND 5 AND rating = trunc(rating)
    )
);

-- 一名本地用户对一部电影只有一条记录，允许仅评分或仅短评。
CREATE TABLE reviews (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    movie_id BIGINT NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
    rating NUMERIC,
    content TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_reviews_user_movie UNIQUE (user_id, movie_id),
    CONSTRAINT ck_reviews_rating CHECK (
        rating BETWEEN 1 AND 5 AND rating = trunc(rating)
    ),
    CONSTRAINT ck_reviews_content CHECK (content ~ '[^[:space:]]'),
    CONSTRAINT ck_reviews_has_content CHECK (rating IS NOT NULL OR content IS NOT NULL)
);

CREATE TABLE movie_marks (
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    movie_id BIGINT NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
    status VARCHAR(10) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, movie_id),
    CONSTRAINT ck_movie_marks_status CHECK (status IN ('wish', 'watching', 'watched'))
);

CREATE FUNCTION set_updated_at() RETURNS TRIGGER
LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at := CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$;

CREATE TRIGGER reviews_set_updated_at
BEFORE UPDATE ON reviews FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER movie_marks_set_updated_at
BEFORE UPDATE ON movie_marks FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE INDEX idx_movies_title ON movies (title);
CREATE INDEX idx_movie_directors_director ON movie_directors (director_id, movie_id);
CREATE INDEX idx_movie_tags_tag ON movie_tags (tag_id, movie_id);
CREATE INDEX idx_source_comments_movie ON source_comments (movie_id, id);
CREATE INDEX idx_reviews_movie_recent ON reviews (movie_id, created_at DESC, id DESC);
CREATE INDEX idx_reviews_user_recent ON reviews (user_id, created_at DESC, id DESC);
CREATE INDEX idx_movie_marks_movie ON movie_marks (movie_id);

-- 普通视图实时统计本地评分；未评分短评和来源评分不参加该统计。
CREATE VIEW movie_rating_stats AS
SELECT
    m.id AS movie_id,
    round(avg(r.rating), 2) AS average_rating,
    count(r.rating) AS rating_count,
    count(*) FILTER (WHERE r.rating = 1) AS star_1,
    count(*) FILTER (WHERE r.rating = 2) AS star_2,
    count(*) FILTER (WHERE r.rating = 3) AS star_3,
    count(*) FILTER (WHERE r.rating = 4) AS star_4,
    count(*) FILTER (WHERE r.rating = 5) AS star_5
FROM movies AS m
LEFT JOIN reviews AS r ON r.movie_id = m.id
GROUP BY m.id;

COMMENT ON TABLE source_comments IS '豆瓣来源示例短评，与本地用户评分分别保存';
COMMENT ON COLUMN movies.source_average IS '豆瓣来源平均分，固定为 10 分制';
COMMENT ON VIEW movie_rating_stats IS '本地 1~5 星评分的实时聚合，未评分电影平均分为 NULL';

CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY,
    user_id BIGINT REFERENCES users(id) ON DELETE CASCADE,
    csrf_token TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMPTZ NOT NULL DEFAULT (CURRENT_TIMESTAMP + INTERVAL '7 days'),
    CONSTRAINT ck_sessions_token_hash CHECK (token_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_sessions_csrf_token CHECK (csrf_token ~ '^[A-Za-z0-9_-]{43}$'),
    CONSTRAINT ck_sessions_expiry CHECK (expires_at > created_at)
);
CREATE INDEX idx_sessions_user ON sessions (user_id);
CREATE INDEX idx_sessions_expiry ON sessions (expires_at);
COMMENT ON TABLE sessions IS '匿名及已登录会话，浏览器持有随机令牌，数据库保存摘要';

CREATE TABLE collections (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title VARCHAR(100) NOT NULL CHECK (title ~ '[^[:space:]]'),
    description TEXT NOT NULL DEFAULT '' CHECK (char_length(description) <= 2000),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE collection_items (
    collection_id BIGINT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    movie_id BIGINT NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
    recommendation TEXT NOT NULL DEFAULT '' CHECK (char_length(recommendation) <= 1000),
    added_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (collection_id, movie_id)
);
CREATE TABLE review_likes (
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    review_id BIGINT NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, review_id)
);
CREATE TABLE follows (
    follower_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    followed_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (follower_id, followed_id),
    CONSTRAINT ck_follows_not_self CHECK (follower_id <> followed_id)
);
CREATE INDEX idx_collections_owner ON collections (owner_id, created_at DESC, id DESC);
CREATE INDEX idx_collection_items_movie ON collection_items (movie_id);
CREATE INDEX idx_review_likes_review ON review_likes (review_id);
CREATE INDEX idx_follows_followed ON follows (followed_id, follower_id);

CREATE FUNCTION check_review_like() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    author_id BIGINT;
    body TEXT;
BEGIN
    SELECT user_id, content INTO author_id, body FROM reviews WHERE id = NEW.review_id FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'review does not exist' USING ERRCODE = '23503';
    END IF;
    IF author_id = NEW.user_id OR body IS NULL THEN
        RAISE EXCEPTION 'only other users comments can be liked' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER review_likes_check BEFORE INSERT OR UPDATE ON review_likes
FOR EACH ROW EXECUTE FUNCTION check_review_like();

CREATE FUNCTION clean_review_likes() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM review_likes WHERE review_id = NEW.id AND (NEW.content IS NULL OR user_id = NEW.user_id);
    RETURN NEW;
END;
$$;
CREATE TRIGGER reviews_clean_likes AFTER UPDATE OF content, user_id ON reviews
FOR EACH ROW EXECUTE FUNCTION clean_review_likes();
