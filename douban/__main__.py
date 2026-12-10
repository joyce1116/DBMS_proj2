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
import psycopg

from .data import DataError, clean_dataset, subject_id, validate_dataset
from .database import DatabaseConfigError, connect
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
    root = argparse.ArgumentParser(description="新豆瓣：数据准备、数据库初始化与本地浏览")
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
    commands.add_parser("init-db", help="在空项目 schema 初始化核心表，已应用的版本自动跳过")
    importer = commands.add_parser("import-data", help="将清洗后的 JSON 在一个事务内导入 PostgreSQL")
    importer.add_argument("--input", type=Path, default=Path("data/movies.json"))
    server = commands.add_parser("serve", help="启动本机电影浏览页和查询接口")
    server.add_argument("--port", type=int, default=5000)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "init-db":
            from .storage import initialize_database
            with connect() as connection:
                created = initialize_database(connection)
            print("数据库初始化完成。" if created else "数据库已是当前结构版本，已跳过初始化。")
            return 0
        if args.command == "import-data":
            from .storage import database_counts, import_dataset
            document = json.loads(project_path(args.input).read_text(encoding="utf-8"))
            with connect() as connection:
                result = import_dataset(connection, document)
                counts = database_counts(connection)
            print(f"导入完成：处理 {result['movies_processed']} 部电影、{result['comments_processed']} 条来源短评。")
            print("库中记录：" + json.dumps(counts, ensure_ascii=False))
            return 0
        if args.command == "serve":
            from .web import create_app
            if not 1 <= args.port <= 65535:
                raise DataError("服务端口必须为 1～65535")
            create_app().run(host="127.0.0.1", port=args.port, debug=False, use_reloader=False)
            return 0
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
    except (DataError, DatabaseConfigError, FetchError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        print(f"数据库操作失败（{type(exc).__name__}），请检查连接配置、初始化状态和数据一致性。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
