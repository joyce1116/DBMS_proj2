"""采集结果的清洗与数据契约；暂不涉及数据库写入。"""

import math
import re
import unicodedata
from collections.abc import Mapping


class DataError(ValueError):
    """数据未满足示例数据契约。"""


def clean_text(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise DataError(f"{field} 必须是文本")
    result = " ".join(unicodedata.normalize("NFC", value).split())
    if not result:
        raise DataError(f"{field} 不能为空")
    return result


def subject_id(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]*", value):
        raise DataError("豆瓣条目 ID 必须是无前导零的正整数字符串")
    return value


def subject_url(value: str) -> str:
    return f"https://movie.douban.com/subject/{subject_id(value)}/"


def integer(value: object, field: str, minimum: int, maximum: int | None = None) -> int:
    if type(value) is int:
        result = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        result = int(value.strip())
    else:
        raise DataError(f"{field} 必须是整数")
    if result < minimum or (maximum is not None and result > maximum):
        raise DataError(f"{field} 超出合法范围")
    return result


def text_list(value: object, field: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise DataError(f"{field} 必须是非空列表")
    return list(dict.fromkeys(clean_text(item, field) for item in value))


def clean_movie(raw: object) -> dict:
    if not isinstance(raw, Mapping):
        raise DataError("电影记录必须是对象")
    sid = subject_id(raw.get("source_subject_id"))
    if raw.get("source") != "douban" or raw.get("kind") != "movie":
        raise DataError("当前仅支持豆瓣电影数据")
    url = subject_url(sid)
    if raw.get("source_url") != url:
        raise DataError("来源 URL 与豆瓣条目 ID 不一致")
    rating = raw.get("source_rating")
    if not isinstance(rating, Mapping) or type(rating.get("scale")) is not int or rating["scale"] != 10:
        raise DataError("豆瓣来源评分使用 10 分制")
    average = rating.get("average")
    if isinstance(average, bool) or not isinstance(average, (str, int, float)):
        raise DataError("来源平均分必须是数值")
    try:
        average = float(average)
    except ValueError as exc:
        raise DataError("来源平均分必须是数值") from exc
    if not math.isfinite(average) or not 0 <= average <= 10:
        raise DataError("来源平均分必须在 0~10 之间")
    comments = raw.get("sample_comments")
    if not isinstance(comments, list) or not comments:
        raise DataError("每部电影至少需要一条真实来源的示例短评")
    cleaned_comments: dict[str, dict] = {}
    for comment in comments:
        if not isinstance(comment, Mapping):
            raise DataError("示例短评必须是对象")
        cid = subject_id(comment.get("source_comment_id"))
        star = comment.get("rating")
        cleaned = {
            "source_comment_id": cid,
            "author_display_name": clean_text(comment.get("author_display_name"), "短评作者显示名"),
            "content": clean_text(comment.get("content"), "短评正文"),
            "rating": None if star is None else integer(star, "短评星级", 1, 5),
        }
        if cid in cleaned_comments and cleaned_comments[cid] != cleaned:
            raise DataError(f"来源短评 {cid} 存在冲突记录")
        cleaned_comments[cid] = cleaned
    return {
        "source": "douban",
        "source_subject_id": sid,
        "source_url": url,
        "kind": "movie",
        "title": clean_text(raw.get("title"), "作品名称"),
        "year": integer(raw.get("year"), "年代", 1000, 9999),
        "directors": text_list(raw.get("directors"), "导演"),
        "tags": text_list(raw.get("tags"), "标签分类"),
        "summary": clean_text(raw.get("summary"), "简介"),
        "source_rating": {
            "average": average,
            "scale": 10,
            "rating_count": integer(rating.get("rating_count"), "来源评分人数", 0),
        },
        "sample_comments": list(cleaned_comments.values()),
    }


def clean_dataset(items: object) -> dict:
    if not isinstance(items, list) or not items:
        raise DataError("数据集必须包含至少一部电影")
    movies: dict[str, dict] = {}
    comment_owners: dict[str, str] = {}
    for raw in items:
        movie = clean_movie(raw)
        sid = movie["source_subject_id"]
        if sid in movies and movies[sid] != movie:
            raise DataError(f"电影 {sid} 存在冲突记录")
        for comment in movie["sample_comments"]:
            cid = comment["source_comment_id"]
            owner = comment_owners.setdefault(cid, sid)
            if owner != sid:
                raise DataError(f"来源短评 {cid} 同时出现在电影 {owner} 和 {sid} 中")
        movies[sid] = movie
    return {"schema_version": 1, "items": list(movies.values())}


def validate_dataset(document: object) -> dict:
    if not isinstance(document, dict) or type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        raise DataError("数据集 schema_version 必须为整数 1")
    return clean_dataset(document.get("items"))
