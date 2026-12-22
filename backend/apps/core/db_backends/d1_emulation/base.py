"""SQLite backend that mimics Cloudflare D1 semantics, for local tests and CI.

* every statement commits immediately (no BEGIN/COMMIT, no savepoints);
* ``transaction.atomic`` therefore cannot roll anything back;
* ``SELECT ... FOR UPDATE`` is emitted (as django-cf does) and fails, so any
  code path that still relies on row locks is caught by the test suite;
* UPDATE row counts include index writes and are never a plain 0 or 1.
"""

from django.db.backends.sqlite3 import base as sqlite_base
from django.db.backends.sqlite3.features import DatabaseFeatures as SQLiteFeatures
from django.db.backends.sqlite3.operations import DatabaseOperations as SQLiteOperations


class DatabaseFeatures(SQLiteFeatures):
    supports_transactions = False
    atomic_transactions = False
    uses_savepoints = False
    can_release_savepoints = False
    can_rollback_ddl = False
    has_select_for_update = True
    is_d1_emulation = True


class DatabaseOperations(SQLiteOperations):
    def sql_flush(self, style, tables, *, reset_sequences=False, allow_cascade=False):
        # Test-database flush only: without a transaction, FK checks must be paused.
        statements = super().sql_flush(style, tables, reset_sequences=reset_sequences, allow_cascade=allow_cascade)
        return ["PRAGMA foreign_keys = OFF", *statements, "PRAGMA foreign_keys = ON"] if statements else statements


class CursorWrapper(sqlite_base.SQLiteCursorWrapper):
    @property
    def rowcount(self):
        n = super().rowcount
        return n * 3 if n > 0 else -1


class DatabaseWrapper(sqlite_base.DatabaseWrapper):
    features_class = DatabaseFeatures
    ops_class = DatabaseOperations
    display_name = "D1 (emulated)"

    def get_new_connection(self, conn_params):
        conn = super().get_new_connection(conn_params)
        conn.isolation_level = None  # true autocommit, like D1
        return conn

    def create_cursor(self, name=None):
        return self.connection.cursor(factory=CursorWrapper)

    def _set_autocommit(self, autocommit):
        return

    def _start_transaction_under_autocommit(self):
        return

    def _savepoint_allowed(self):
        return False
