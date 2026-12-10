"""运行方式：python -B -m douban --help。"""

import argparse
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time

import requests

from .data import DataError, clean_dataset, subject_id, validate_dataset
from .scraper import FetchError, fetch_html, parse_movie_html


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def project_path(value: str | Path) -> Path:
    path = Path(value).resolve()
    if not path.is_relative_to(PROJECT_ROOT):
        raise DataError("文件路径必须位于本项目目录内")
    return path


def write_dataset(document: dict, output: Path) -> None:
    """整个批次校验成功后原子替换；失败时保留原文件。"""
    document = validate_dataset(document)
    output = project_path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(document, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
        os.replace(temporary, output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="新豆瓣：电影示例数据采集、清洗与检查")
    commands = root.add_subparsers(dest="command", required=True)
    fetch = commands.add_parser("fetch", help="低频采集少量公开详情页，遇到访问限制立即停止")
    fetch.add_argument("--ids", nargs="+", required=True, help="豆瓣电影条目 ID，最多 5 个")
    fetch.add_argument("--interval", type=float, default=3, help="连续请求的间隔秒数，至少 2 秒")
    fetch.add_argument("--comment-limit", type=int, default=2, choices=range(1, 6))
    fetch.add_argument("--output", type=Path, default=Path("data/movies.json"))
    offline = commands.add_parser("parse-html", help="解析项目内保存的豆瓣详情页 HTML")
    offline.add_argument("--input", type=Path, required=True, help="包含 <豆瓣条目ID>.html 的目录")
    offline.add_argument("--comment-limit", type=int, default=2, choices=range(1, 6))
    offline.add_argument("--output", type=Path, default=Path("data/movies.json"))
    check = commands.add_parser("check", help="检查 JSON 数据是否满足字段与清洗规则")
    check.add_argument("--input", type=Path, default=Path("data/movies.json"))
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "check":
            source = project_path(args.input)
            document = validate_dataset(json.loads(source.read_text(encoding="utf-8")))
        else:
            output = project_path(args.output)
            if args.command == "fetch":
                ids = list(dict.fromkeys(subject_id(value) for value in args.ids))
                if len(ids) > 5:
                    raise DataError("单批最多采集 5 部电影")
                if not math.isfinite(args.interval) or args.interval < 2:
                    raise DataError("请求间隔必须是至少 2 秒的有限数值")
                items = []
                with requests.Session() as session:
                    for index, sid in enumerate(ids):
                        if index:
                            time.sleep(args.interval)
                        items.append(parse_movie_html(fetch_html(session, sid), sid, args.comment_limit))
            else:
                source = project_path(args.input)
                if not source.is_dir():
                    raise DataError("HTML 输入目录不存在")
                paths = sorted(source.glob("*.html"))
                if not paths:
                    raise DataError("输入目录中未找到 HTML 文件")
                items = [parse_movie_html(project_path(path).read_text(encoding="utf-8-sig"), subject_id(path.stem), args.comment_limit) for path in paths]
            document = clean_dataset(items)
            write_dataset(document, output)
        count = len(document["items"])
        comments = sum(len(item["sample_comments"]) for item in document["items"])
        print(f"检查通过：{count} 部电影，{comments} 条示例短评。")
        if args.command != "check":
            print(f"数据已写入：{output.relative_to(PROJECT_ROOT)}")
        return 0
    except (DataError, FetchError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
