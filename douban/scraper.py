"""低频读取电影公开详情页，同时支持解析手动保存的 HTML。"""

import re
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from .data import DataError, clean_movie, subject_url


class FetchError(ValueError):
    """网络错误、访问限制或页面结构不符合预期。"""


def fetch_html(session: requests.Session, sid: str) -> str:
    url = subject_url(sid)
    try:
        response = session.get(
            url,
            timeout=(10, 20),
            allow_redirects=False,
            headers={
                "User-Agent": "NewDoubanCourseProject/0.1 (small public sample)",
                "Accept": "text/html",
            },
        )
    except requests.RequestException as exc:
        raise FetchError(f"条目 {sid} 请求失败，请检查网络及代理设置") from exc
    if 300 <= response.status_code < 400:
        raise FetchError(f"条目 {sid} 返回重定向，可能需要安全验证；已停止采集")
    if response.status_code != 200:
        raise FetchError(f"条目 {sid} 返回 HTTP {response.status_code}；已停止采集")
    if urlparse(response.url).hostname != "movie.douban.com":
        raise FetchError(f"条目 {sid} 返回了来源站点之外的页面")
    response.encoding = "utf-8"
    return response.text


def parse_movie_html(html: str, sid: str, comment_limit: int = 2) -> dict:
    url = subject_url(sid)
    if type(comment_limit) is not int or not 1 <= comment_limit <= 5:
        raise DataError("每部电影的采集短评数必须在 1~5 之间")
    soup = BeautifulSoup(html, "html.parser")

    def required(selector: str, field: str) -> str:
        node = soup.select_one(selector)
        if node is None or not node.get_text(strip=True):
            raise FetchError(f"条目 {sid} 缺少{field}；请检查页面是否完整或需要验证")
        return node.get_text(" ", strip=True)

    title = required('h1 [property="v:itemreviewed"]', "电影标题")
    canonical = soup.select_one('link[rel="canonical"]')
    if canonical and canonical.get("href") != url:
        raise FetchError(f"条目 {sid} 与页面 canonical URL 不一致")
    og_url = soup.find("meta", attrs={"property": "og:url"})
    if og_url and og_url.get("content") != url:
        raise FetchError(f"条目 {sid} 与页面 og:url 不一致")
    year_text = required("h1 .year", "年代")
    year_match = re.fullmatch(r"\(([0-9]{4})\)", year_text)
    if not year_match:
        raise FetchError(f"条目 {sid} 的年代格式无法识别：{year_text}")
    expanded_summary = '#link-report-intra .all.hidden, #link-report .all.hidden'
    summary = required(expanded_summary, "完整简介") if soup.select_one(expanded_summary) else required('[property="v:summary"]', "简介")
    comments = []
    for node in soup.select(".comment-item"):
        author = node.select_one(".comment-info a")
        content = node.select_one(".short")
        cid = node.get("data-cid")
        if not cid or author is None or content is None:
            raise FetchError(f"条目 {sid} 的短评缺少来源 ID、作者或正文")
        star_node = node.select_one(".comment-info .rating")
        star = None
        if star_node:
            classes = star_node.get("class", [])
            star_classes = [value for value in classes if value.startswith("allstar")]
            if len(star_classes) != 1 or not re.fullmatch(r"allstar[1-5]0", star_classes[0]):
                raise FetchError(f"条目 {sid} 的短评星级格式无法识别")
            star = int(star_classes[0][-2])
        comments.append({
            "source_comment_id": cid,
            "author_display_name": author.get_text(" ", strip=True),
            "content": content.get_text(" ", strip=True),
            "rating": star,
        })
        if len(comments) == comment_limit:
            break
    return clean_movie({
        "source": "douban",
        "source_subject_id": sid,
        "source_url": url,
        "kind": "movie",
        "title": title,
        "year": year_match[1],
        "directors": [node.get_text(" ", strip=True) for node in soup.select('[rel="v:directedBy"]')],
        "tags": [node.get_text(" ", strip=True) for node in soup.select('[property="v:genre"]')],
        "summary": summary,
        "source_rating": {
            "average": required('[property="v:average"]', "来源平均分"),
            "scale": 10,
            "rating_count": required('[property="v:votes"]', "来源评分人数"),
        },
        "sample_comments": comments,
    })
