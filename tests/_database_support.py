"""导入与接口测试共用的 PostgreSQL 事务夹具。"""

import json
from pathlib import Path
import unittest
from uuid import uuid4

from psycopg import sql

from douban.database import DatabaseConfigError, connect
from douban.storage import initialize_database


ROOT = Path(__file__).resolve().parent.parent


class PostgresCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.connection = connect(autocommit=True)
        except DatabaseConfigError as exc:
            raise unittest.SkipTest(str(exc)) from None
        cls.addClassCleanup(cls.connection.close)
        outer = cls.connection.transaction(force_rollback=True)
        outer.__enter__()
        cls.addClassCleanup(outer.__exit__, None, None, None)
        name = "douban_test_" + uuid4().hex
        cls.connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
        cls.connection.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(name)))
        initialize_database(cls.connection)

    def setUp(self):
        transaction = self.connection.transaction(force_rollback=True)
        transaction.__enter__()
        self.addCleanup(transaction.__exit__, None, None, None)
        self.document = json.loads((ROOT / "data/movies.json").read_text(encoding="utf-8"))

    def execute(self, query, parameters=None):
        return self.connection.execute(query, parameters)
