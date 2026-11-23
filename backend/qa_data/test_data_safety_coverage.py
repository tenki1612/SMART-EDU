import os, sys, io, tempfile, unittest, contextlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import sqlalchemy as sa
sys.path.insert(0, r"D:\OOAD\backend")
from qa_data.safety_guard import extract_sqlite_path, validate_test_database_target, redact_database_url
import migrate_sqlite_to_pg as mig
import sync_to_postgres as s2p
import sync_from_postgres as sfp
import sync_pg_to_sqlite as s2s
PG = "postgresql://qa_user:qa_secret@127.0.0.1:5432/language_center_test"

def base_env(**extra):
    env = {"DATABASE_URL": PG, "CANONICAL_POSTGRES_VERIFIED": "1", "SMART_EDU_TEST_DB": "1", "TESTING": "", "ALLOW_PG_TO_SQLITE_SYNC": "1", "ALLOW_REVERSE_SYNC_TO_TEST_SQLITE": "1"}
    env.update(extra)
    return env

class _Ctx:
    def __init__(self, obj): self.obj = obj
    def __enter__(self): return self.obj
    def __exit__(self, *args): return False

class FakePgConnection:
    def __init__(self, fail_on=None): self.executed = []; self.fail_on = fail_on
    def execute(self, sql, params=None):
        self.executed.append(str(sql))
        if self.fail_on and self.fail_on in str(sql).upper(): raise RuntimeError("injected PG failure")

class FakePgEngine:
    def __init__(self, connect_fail=False, fail_on=None):
        self.connect_conn = FakePgConnection("SELECT 1" if connect_fail else None)
        self.begin_conn = FakePgConnection(fail_on)
        self.connect_calls = 0
    def connect(self):
        self.connect_calls += 1
        return _Ctx(self.connect_conn)
    def begin(self): return _Ctx(self.begin_conn)

class FakeSQLiteCursor:
    def __init__(self, table_rows=None, fail_table=None):
        self.table_rows = table_rows or {}; self.fail_table = fail_table
        self.executed = []; self._description = []; self._table = None
    def execute(self, sql, params=None):
        text = str(sql); self.executed.append(text)
        if text.upper().startswith("SELECT * FROM"):
            self._table = text.split(chr(34))[1]
            if self._table == self.fail_table: raise RuntimeError("injected SQLite failure")
            self._description = [(c,) for c in self.table_rows.get(self._table, {}).get("cols", [])]
    def fetchall(self): return self.table_rows.get(self._table, {}).get("rows", [])
    def get_description(self): return self._description
    description = property(get_description)

class FakeSQLiteConn:
    def __init__(self, cursor): self._cursor = cursor; self.closed = False
    def cursor(self): return self._cursor
    def close(self): self.closed = True

def sa_table(name, cols):
    md = sa.MetaData()
    return sa.Table(name, md, *[sa.Column(c, sa.String) for c in cols])

class TestSqliteCanonicalPath(unittest.TestCase):
    def test_exact_protected_path_resolution(self):
        resolved = Path(r"D:\OOAD\backend\language_center.db").resolve()
        self.assertEqual(resolved.parent.name.lower(), "backend")
        self.assertEqual(resolved.name.lower(), "language_center.db")

    def test_relative_and_alias_paths_in_temp_root(self):
        with tempfile.TemporaryDirectory(dir=r"C:\Users\x1-admin\AppData\Local\Temp\opencode") as d:
            root = Path(d); (root / "backend").mkdir()
            fake = root / "backend" / "language_center.db"; fake.touch()
            old = os.getcwd()
            try:
                os.chdir(root)
                urls = ["sqlite:///./backend/language_center.db", "sqlite:///./backend/../backend/language_center.db", "sqlite:///./backend/LANGUAGE_CENTER.DB"]
                for url in urls:
                    resolved = extract_sqlite_path(url)
                    self.assertIsNotNone(resolved)
                    self.assertEqual(resolved.name.lower(), "language_center.db")
                    with self.assertRaises(RuntimeError): validate_test_database_target(db_url=url)
            finally: os.chdir(old)

    def test_symlink_to_protected_name_is_resolved(self):
        with tempfile.TemporaryDirectory(dir=r"C:\Users\x1-admin\AppData\Local\Temp\opencode") as d:
            root = Path(d); fake = root / "language_center.db"; fake.touch(); alias = root / "alias.db"
            try: alias.symlink_to(fake)
            except (OSError, NotImplementedError): self.skipTest("symlink creation not permitted")
            resolved = extract_sqlite_path("sqlite:///./alias.db")
            self.assertIsNotNone(resolved)
            self.assertEqual(resolved.name.lower(), "language_center.db")
            with self.assertRaises(RuntimeError): validate_test_database_target(db_url="sqlite:///./alias.db")

class TestBug057MigrationCoverage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.sqlite_path = Path(self.tmp.name)

    def tearDown(self):
        self.sqlite_path.unlink(missing_ok=True)

    def _run(self, mapping, protected, tables, cursor, engine, dry_run=False):
        buf = io.StringIO()
        with patch.dict(os.environ, base_env(), clear=True), \
             patch.object(mig, "REQUIRED_MIGRATION_MAPPING", mapping), \
             patch.object(mig, "PROTECTED_LEGACY_TABLES", frozenset(protected)), \
             patch.object(mig, "create_engine", return_value=engine), \
             patch.object(mig.sqlite3, "connect", return_value=FakeSQLiteConn(cursor)), \
             patch.object(mig, "_DEFAULT_DB", self.sqlite_path), \
             patch.object(mig, "Base", SimpleNamespace(metadata=SimpleNamespace(tables=tables))), \
             contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            result = mig.migrate_data(target_url=PG, dry_run=dry_run)
        return result, buf.getvalue()

    def test_b04_missing_required_mapping(self):
        with self.assertRaises(RuntimeError) as ctx:
            self._run(("MISSING_TABLE",), (), {}, FakeSQLiteCursor(), FakePgEngine())
        self.assertIn("missing required mappings", str(ctx.exception))

    def test_b04_incomplete_required_mapping(self):
        table = sa_table("A", ["id"])
        with self.assertRaises(RuntimeError) as ctx:
            self._run(("A", "B"), (), {"A": table}, FakeSQLiteCursor(), FakePgEngine())
        self.assertIn("missing required mappings: B", str(ctx.exception))

    def test_b04_valid_mapping_empty_source_is_success(self):
        table = sa_table("VALID", ["id"])
        result, out = self._run(("VALID",), (), {"VALID": table}, FakeSQLiteCursor(), FakePgEngine())
        self.assertIs(result, True)
        self.assertIn("Migration completed safely: 0 rows transferred", out)

    def test_b05_exception_propagated(self):
        table = sa_table("VALID", ["id"])
        with self.assertRaises(RuntimeError):
            self._run(("VALID",), (), {"VALID": table}, FakeSQLiteCursor(), FakePgEngine(connect_fail=True))

    def test_b07_midway_failure_no_false_success(self):
        table = sa_table("users", ["id", "TenDangNhap"])
        rows = {"users": {"cols": ["id", "TenDangNhap"], "rows": [{"id": 1, "TenDangNhap": "u1"}]}}
        pg = FakePgEngine(fail_on="INSERT INTO")
        with self.assertRaises(RuntimeError):
            self._run(("users",), (), {"users": table}, FakeSQLiteCursor(rows), pg)
        self.assertTrue(any("INSERT INTO" in c for c in pg.begin_conn.executed))

    def test_b08_protected_users_rejected(self):
        table = sa_table("users", ["id"])
        pg = FakePgEngine()
        with self.assertRaises(RuntimeError) as ctx:
            self._run(("users",), ("users",), {"users": table}, FakeSQLiteCursor(), pg)
        self.assertIn("protected legacy table", str(ctx.exception))
        self.assertEqual(pg.begin_conn.executed, [])

    def test_b08_all_twelve_protected_tables_rejected(self):
        for name in mig.LEGACY_TABLE_NAMES:
            table = sa_table(name, ["id"])
            pg = FakePgEngine()
            with self.assertRaises(RuntimeError) as ctx:
                self._run((name,), mig.PROTECTED_LEGACY_TABLES, {name: table}, FakeSQLiteCursor(), pg)
            self.assertIn(name, str(ctx.exception))
            self.assertEqual(pg.begin_conn.executed, [])

    def test_success_only_after_completion(self):
        table = sa_table("VALID", ["id"])
        rows = {"VALID": {"cols": ["id"], "rows": [{"id": 1}]}}
        result, out = self._run(("VALID",), (), {"VALID": table}, FakeSQLiteCursor(rows), FakePgEngine())
        self.assertIs(result, True)
        self.assertTrue(out.strip().endswith("rows transferred."))


class TestBug061SyncCoverage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.sqlite_path = Path(self.tmp.name)

    def tearDown(self):
        self.sqlite_path.unlink(missing_ok=True)

    def _sync(self, rows, existing):
        table = sa_table("NGUOI_DUNG", ["MaNguoiDung", "TenDangNhap"])
        pg = FakePgEngine()
        self.last_pg = pg
        buf = io.StringIO()
        with patch.dict(os.environ, base_env(), clear=True), \
             patch.object(s2p, "create_engine", return_value=pg), \
             patch.object(s2p, "validate_test_database_target", return_value=True), \
             patch.object(s2p.sqlite3, "connect", return_value=FakeSQLiteConn(FakeSQLiteCursor(rows))), \
             patch.object(s2p, "_DEFAULT_DB", self.sqlite_path), \
             patch.object(s2p, "Base", SimpleNamespace(metadata=SimpleNamespace(tables={"NGUOI_DUNG": table}))), \
             contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            result = s2p.sync_to_postgres(target_url=PG, existing_identity_lookup=lambda: existing)
        return result, pg, buf.getvalue()

    def test_c08_duplicate_identity_in_batch_rejected(self):
        rows = {"NGUOI_DUNG": {"cols": ["MaNguoiDung", "TenDangNhap"], "rows": [
            {"MaNguoiDung": 1, "TenDangNhap": "dup"}, {"MaNguoiDung": 2, "TenDangNhap": "dup"}]}}
        with self.assertRaises(RuntimeError) as ctx:
            self._sync(rows, set())
        self.assertIn("duplicate_in_batch=1", str(ctx.exception))

    def test_c08_existing_identity_conflict_rejected(self):
        rows = {"NGUOI_DUNG": {"cols": ["MaNguoiDung", "TenDangNhap"], "rows": [
            {"MaNguoiDung": 1, "TenDangNhap": "u1"}]}}
        with self.assertRaises(RuntimeError) as ctx:
            self._sync(rows, {"u1"})
        self.assertIn("existing_conflicts=1", str(ctx.exception))

    def test_c08_multiple_conflicting_records_no_insert(self):
        rows = {"NGUOI_DUNG": {"cols": ["MaNguoiDung", "TenDangNhap"], "rows": [
            {"MaNguoiDung": 1, "TenDangNhap": "a"}, {"MaNguoiDung": 2, "TenDangNhap": "a"},
            {"MaNguoiDung": 3, "TenDangNhap": "b"}]}}
        with self.assertRaises(RuntimeError) as ctx:
            self._sync(rows, set())
        self.assertIn("duplicate_in_batch=1", str(ctx.exception))
        self.assertEqual(self.last_pg.begin_conn.executed, [], "conflicting batch issued INSERT")

    def test_c08_valid_non_conflicting_records_inserted(self):
        rows = {"NGUOI_DUNG": {"cols": ["MaNguoiDung", "TenDangNhap"], "rows": [
            {"MaNguoiDung": 1, "TenDangNhap": "u1"}]}}
        result, pg, out = self._sync(rows, set())
        self.assertIs(result, True)
        self.assertEqual(len([c for c in pg.begin_conn.executed if c.upper().startswith("INSERT INTO")]), 1)

    def test_c09_protected_target_rejected(self):
        with self.assertRaises(RuntimeError):
            sfp.sync_from_postgres(target_sqlite=r"D:\OOAD\backend\language_center.db")

    def test_c09_disabled_stub_raises(self):
        with patch.dict(os.environ, base_env(), clear=True):
            with self.assertRaises(s2s.SynchronizationDisabledError):
                s2s.sync(target_sqlite=self.sqlite_path, pg_url=PG)

    def test_c09_blocked_target_raises_blocked_error(self):
        with self.assertRaises(s2s.SynchronizationBlockedError):
            s2s.sync(target_sqlite=r"D:\OOAD\backend\language_center.db", pg_url=PG)


class TestApprovedQaPath(unittest.TestCase):
    def test_guard_runs_before_engine_and_dry_run_does_not_connect(self):
        table = sa_table("VALID", ["id"])
        with patch.dict(os.environ, base_env(), clear=True), \
             patch.object(mig, "REQUIRED_MIGRATION_MAPPING", ("VALID",)), \
             patch.object(mig, "PROTECTED_LEGACY_TABLES", frozenset()), \
             patch.object(mig, "validate_test_database_target", return_value=True) as guard, \
             patch.object(mig, "create_engine") as engine, \
             patch.object(mig, "Base", SimpleNamespace(metadata=SimpleNamespace(tables={"VALID": table}))):
            result = mig.migrate_data(target_url=PG, dry_run=True)
        self.assertTrue(result)
        guard.assert_called_once()
        engine.assert_not_called()

    def test_no_credentials_in_redacted_output(self):
        self.assertNotIn("qa_secret", redact_database_url(PG))
        self.assertIn("qa_user:***@", redact_database_url(PG))


if __name__ == "__main__":
    unittest.main()
