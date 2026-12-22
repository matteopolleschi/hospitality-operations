"""Every row lock must sit inside a transaction: on PostgreSQL it fails otherwise."""

import ast
from pathlib import Path

from django.conf import settings

SCOPES = ("atomic", "named_lock", "worker_schedule")
# Helpers that always run inside their caller's transaction.
CALLED_IN_TRANSACTION = {"_orders_in_progress", "_reopen", "lock_queryset"}


def _is_scope(node) -> bool:
    return any(name in ast.unparse(node) for name in SCOPES)


def _unprotected(node, protected=False, function="<module>"):
    if isinstance(node, ast.FunctionDef):
        function = node.name
        protected = any(_is_scope(d) for d in node.decorator_list) or node.name in CALLED_IN_TRANSACTION
    elif isinstance(node, ast.With) and any(_is_scope(i.context_expr) for i in node.items):
        protected = True
    elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "lock_row" and not protected:
        yield function, node.lineno
    for child in ast.iter_child_nodes(node):
        yield from _unprotected(child, protected, function)


def test_every_row_lock_is_inside_a_transaction():
    found = []
    for path in sorted((Path(settings.BASE_DIR) / "apps").rglob("*.py")):
        if "tests" not in path.parts:
            found += [f"{path.relative_to(settings.BASE_DIR)}:{line} {name}" for name, line in _unprotected(ast.parse(path.read_text()))]
    assert found == []
