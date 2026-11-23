"""Migration runner (core.database.run_migrations). Every test gets its own throw-away database on the LOCAL test
Postgres and drops it afterwards. config.py guarantees DATABASE_URL is local in test mode."""
import tempfile
import unittest
import uuid
from pathlib import Path
from urllib.parse import urlparse

import psycopg2

from config import DATABASE_URL
from core.database import MIGRATIONS_DIR, run_migrations

URL = urlparse(DATABASE_URL)


def connect(dbname):
    return psycopg2.connect(host=URL.hostname, port=URL.port, user=URL.username, password=URL.password,
                            dbname=dbname, sslmode="disable")


def one(conn, sql):
    cur = conn.cursor()
    cur.execute(sql)
    return cur.fetchone()[0]


def tables(conn):
    cur = conn.cursor()
    cur.execute("select table_name from information_schema.tables where table_schema='public'")
    return {r[0] for r in cur.fetchall()}


class MigrationTestCase(unittest.TestCase):
    def setUp(self):
        self.name = "mig_test_" + uuid.uuid4().hex[:8]
        admin = connect("postgres")
        admin.autocommit = True
        admin.cursor().execute(f"CREATE DATABASE {self.name}")
        admin.close()
        self.conn = connect(self.name)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()
        admin = connect("postgres")
        admin.autocommit = True
        admin.cursor().execute(f"DROP DATABASE {self.name} WITH (FORCE)")
        admin.close()

    def write(self, name, sql):
        (self.dir / name).write_text(sql, encoding="utf-8")


class RealMigrations(MigrationTestCase):
    def test_fresh_database_gets_everything_and_second_run_does_nothing(self):
        applied = run_migrations(self.conn)
        self.assertEqual(applied, sorted(p.stem for p in MIGRATIONS_DIR.glob("*.sql")))
        self.assertTrue({"users", "recurring_items", "recurring_log_time", "reminders", "weekly_reminders",
                         "schema_migrations"} <= tables(self.conn))
        self.assertEqual(run_migrations(self.conn), [])

    def test_existing_database_with_data_is_left_alone(self):
        """Production already has the five tables (created by the old init_db). The baseline must not touch them."""
        cur = self.conn.cursor()
        cur.execute((MIGRATIONS_DIR / "001_baseline.sql").read_text(encoding="utf-8"))  # same DDL as the old init_db
        cur.execute("INSERT INTO users VALUES (1, 'a', 'A', true, 'sheet')")
        cur.execute("INSERT INTO recurring_items (telegram_id, name, amount, day) VALUES (1, 'gym', 108, 1)")
        cur.execute("INSERT INTO reminders (id, telegram_id, description, date) VALUES ('r1', 1, 'x', '2099-01-01')")
        cur.execute("INSERT INTO weekly_reminders (id, telegram_id, message, weekdays, hour_utc, minute_utc) "
                    "VALUES ('w1', 1, 'y', '{0,1}', 1, 30)")
        self.conn.commit()
        before = tables(self.conn)

        run_migrations(self.conn)

        self.assertTrue(before <= tables(self.conn))
        for table, rows in (("users", 1), ("recurring_items", 1), ("reminders", 1), ("weekly_reminders", 1)):
            self.assertEqual(one(self.conn, f"select count(*) from {table}"), rows, table)
        self.assertEqual(one(self.conn, "select count(*) from schema_migrations where version = '001_baseline'"), 1)

    def test_file_names_are_numbered_and_unique(self):
        names = [p.stem for p in MIGRATIONS_DIR.glob("*.sql")]
        self.assertTrue(names)
        for name in names:
            self.assertRegex(name, r"^\d{3}_[a-z0-9_]+$")
        prefixes = [n[:3] for n in names]
        self.assertEqual(len(prefixes), len(set(prefixes)), "two migrations share a number")


class RunnerBehaviour(MigrationTestCase):
    def test_applies_in_file_name_order(self):
        self.write("002_b.sql", "CREATE TABLE b (a_id INT REFERENCES a(id));")  # needs table a from 001
        self.write("001_a.sql", "CREATE TABLE a (id INT PRIMARY KEY);")
        self.assertEqual(run_migrations(self.conn, self.dir), ["001_a", "002_b"])

    def test_failing_migration_is_rolled_back_and_can_be_retried(self):
        self.write("001_ok.sql", "CREATE TABLE a (id INT);")
        self.write("002_bad.sql", "CREATE TABLE b (id INT); SELECT * FROM table_that_does_not_exist;")
        with self.assertRaises(psycopg2.Error):
            run_migrations(self.conn, self.dir)
        self.assertIn("a", tables(self.conn))           # the good one stays
        self.assertNotIn("b", tables(self.conn))        # nothing of the bad file is kept
        self.assertEqual(one(self.conn, "select count(*) from schema_migrations"), 1)

        self.write("002_bad.sql", "CREATE TABLE b (id INT);")  # fix the file and run again
        self.assertEqual(run_migrations(self.conn, self.dir), ["002_bad"])
        self.assertIn("b", tables(self.conn))


if __name__ == "__main__":
    unittest.main()
