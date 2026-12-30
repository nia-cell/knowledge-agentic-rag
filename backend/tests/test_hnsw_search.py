"""KNOWLEDGE_TEST_ADMIN_DSN 指向允许创建临时数据库的测试实例。"""
import os
import unittest
from contextlib import contextmanager
from uuid import uuid4
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from knowledge.database import Database, vector_literal
from knowledge.search_strategy import SearchConfig
from knowledge.search_stats import SearchStats
from knowledge.vector_search import ANN, EXACT

MODEL = "text-embedding-v4"
ADMIN = os.getenv("KNOWLEDGE_TEST_ADMIN_DSN")


@contextmanager
def temporary_db():
    name = "hnsw_test_" + uuid4().hex
    with psycopg.connect(ADMIN, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            db = Database(make_conninfo(ADMIN, dbname=name))
            db.vectors.config = SearchConfig()
            db.initialize()
            yield db
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def seed(conn, size, status="completed"):
    kb, doc = uuid4(), uuid4()
    conn.execute("INSERT INTO knowledge_bases(id,name) VALUES (%s,%s)", (kb, str(kb)))
    conn.execute("""INSERT INTO documents(id,knowledge_base_id,title,filename,file_type,status)
                    VALUES (%s,%s,'test','test.txt','txt',%s)""", (doc, kb, status))
    conn.execute("""INSERT INTO chunks(id, document_id, chunk_type, content, chunk_index,
                    embedding, embedding_model)
                    SELECT gen_random_uuid(), %s, 'child', i::text, i,
                    (ARRAY[i::real] || array_fill(0::real, ARRAY[1023]))::vector, %s
                    FROM generate_series(1, %s) i""", (doc, MODEL, size))
    return kb, doc


class StrategyTests(unittest.TestCase):
    def test_feedback(self):
        config = SearchConfig()
        self.assertEqual([config.initial_ef(k) for k in (5, 41, 100)], [40, 80, 160])
        stats = SearchStats()
        key = ("one", 40)
        for i in range(20):
            stats.record(key, 40, i < 4, 80)
        self.assertEqual(stats.width(key), 80)
        self.assertEqual(stats.width(("two", 40)), 40)
        for _ in range(20):
            stats.record(key, 80, True, 80)
        self.assertEqual(stats.width(key), 80)


@unittest.skipUnless(ADMIN, "需要 KNOWLEDGE_TEST_ADMIN_DSN")
class VectorTests(unittest.TestCase):
    def test_paths_and_consistency(self):
        with temporary_db() as db:
            db.initialize()
            self.assertTrue(db.vectors.ready)
            q = [1.] + [0.] * 1023
            with db.connect() as c:
                kb, doc = seed(c, 6000)
                small, _ = seed(c, 2)
                c.execute("""INSERT INTO chunks(id,document_id,chunk_type,content,chunk_index,
                             embedding,embedding_model) VALUES(gen_random_uuid(),%s,'child',
                             'old',0,array_fill(0::real, ARRAY[384])::vector,'legacy')""", (doc,))
                c.execute("ANALYZE chunks")
                c.execute("ANALYZE documents")
                args = dict(q=vector_literal(q), kb=kb, k=5, model=MODEL, dim=1024)

                for query, expected in [(ANN, True), (EXACT, False)]:
                    plan = str(c.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + query, args).fetchall())
                    self.assertEqual("idx_chunks_hnsw_v4_1024" in plan, expected, plan[:230])
            def search():
                return db.vector_search(kb, q, MODEL, 5)
            with self.assertLogs("knowledge.vector_search") as logs:
                results = search()
            self.assertIn("requested_path=hnsw", logs.output[0])
            self.assertTrue(all(r["knowledge_base_id"] == kb for r in results))
            self.assertEqual([r["rank"] for r in results], list(range(1, 6)))
            self.assertEqual([r["score"] for r in results], [1, 0, -3, -8, -15])
            self.assertNotIn("distance", results[0])
            with patch.object(db.vectors, "config", SearchConfig(enabled=False)):
                with self.assertLogs("knowledge.vector_search") as logs:
                    self.assertEqual(search(), results)
                self.assertIn("requested_path=exact", logs.output[0])
            self.assertEqual(db.vector_search(kb, [0.] * 384, "legacy", 1)[0]["content"], "old")
            with self.assertLogs("knowledge.vector_search") as logs:
                self.assertEqual(len(db.vector_search(small, q, MODEL, 5)), 2)
            self.assertIn("requested_path=exact", logs.output[0])
            # 模拟图扫描预算耗尽，只返回一条，真实精确查询必须替换整个集合。
            with patch("knowledge.vector_search.ANN", ANN.replace("LIMIT %(k)s", "LIMIT 1")):
                with self.assertLogs("knowledge.vector_search") as logs:
                    self.assertEqual(search(), results)
                self.assertIn("fallback=True", logs.output[0])
            with db.connect() as c:
                c.execute("UPDATE chunks SET embedding=%s::vector WHERE id=%s",
                          (vector_literal([20.] * 1024), results[0]["chunk_id"]))
                c.execute("DELETE FROM chunks WHERE id=%s", (results[1]["chunk_id"],))
            self.assertEqual(search()[0]["content"], "3")
            with db.connect() as c:
                c.execute("UPDATE documents SET status='failed' WHERE id=%s", (doc,))
            self.assertEqual(search(), [])

