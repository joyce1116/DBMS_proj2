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
