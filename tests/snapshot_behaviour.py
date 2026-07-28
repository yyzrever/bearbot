import ast
import json
import os
import sqlite3
import sys
import tempfile

ROOT    = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCES = ("main.py", "utils", "cogs", "scripts")

TEXT_KWARGS = {
    "label", "placeholder", "title", "description", "content", "name", "value",
    "prize", "reason", "text", "url", "emoji", "custom_id",
}
SEND_METHODS = {
    "send", "reply", "send_message", "edit_message", "edit", "followup",
    "ephemeral_send", "set_footer", "set_author", "add_field", "respond",
    "notify", "require_giveaway",
}
COMMAND_DECORATORS = {"command", "describe", "rename", "choices", "default_permissions"}
USER_TEXT_MARKERS = ("ERROR", "USAGE", "MESSAGE", "TITLE", "FOOTER", "NOTICE", "PROMPT", "_MSG")


def iter_files():
    for entry in SOURCES:
        path = os.path.join(ROOT, entry)
        if os.path.isfile(path):
            yield path
            continue
        for dirpath, _dirs, files in os.walk(path):
            if "__pycache__" in dirpath:
                continue
            for name in sorted(files):
                if name.endswith(".py"):
                    yield os.path.join(dirpath, name)


def as_text(node) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            else:
                parts.append("{}")
        return "".join(parts)
    return None


def call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return getattr(node.func, "id", "")


def collect(tree, bucket):
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if not any(marker in name for name in names for marker in USER_TEXT_MARKERS):
            continue
        text = as_text(node.value)
        if text and text.strip():
            bucket["messages"].add(text.strip())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = call_name(node)
            if name in SEND_METHODS:
                for arg in node.args:
                    text = as_text(arg)
                    if text and text.strip():
                        bucket["messages"].add(text.strip())
            for keyword in node.keywords:
                if keyword.arg in TEXT_KWARGS:
                    text = as_text(keyword.value)
                    if text and text.strip():
                        bucket["labels"].add(f"{keyword.arg}={text.strip()}")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for default in list(node.args.defaults) + list(node.args.kw_defaults):
                text = as_text(default) if default is not None else None
                if text and text.strip() and " " in text:
                    bucket["messages"].add(text.strip())
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call):
                    continue
                if call_name(decorator) not in COMMAND_DECORATORS:
                    continue
                for keyword in decorator.keywords:
                    if isinstance(keyword.value, ast.Constant):
                        bucket["commands"].add(
                            f"{call_name(decorator)}.{keyword.arg}={keyword.value.value}"
                        )


def static_schema(module_name: str) -> list[str]:
    path = os.path.join(ROOT, module_name.replace(".", os.sep) + ".py")
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    found = []
    for node in ast.walk(tree):
        text = as_text(node) if isinstance(node, (ast.Constant, ast.JoinedStr)) else None
        if not text:
            continue
        stripped = text.strip()
        if stripped.upper().startswith(("CREATE TABLE", "CREATE INDEX", "ALTER TABLE")):
            found.append(f"{module_name}:static: {' '.join(stripped.split())}")
    return sorted(found)


def schema_snapshot() -> list[str]:
    statements: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["DATA_DIR"] = tmp
        for module_name in ("cogs.giveaway", "cogs.tickets", "cogs.crypto_sender"):
            for cached in [key for key in sys.modules if key.startswith(("cogs.", "utils."))]:
                sys.modules.pop(cached, None)
            try:
                module = __import__(module_name, fromlist=["init_db"])
                init = getattr(module, "init_db", None)
                if init:
                    init()
            except Exception:
                statements.extend(static_schema(module_name))
        for filename in sorted(os.listdir(tmp)):
            if not filename.endswith(".db"):
                continue
            with sqlite3.connect(os.path.join(tmp, filename)) as connection:
                rows = connection.execute(
                    "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type, name"
                ).fetchall()
            for kind, name, sql in rows:
                normalised = " ".join(sql.split())
                statements.append(f"{filename}:{kind}:{name}: {normalised}")
    return statements


def snapshot() -> dict:
    bucket = {"messages": set(), "labels": set(), "commands": set()}
    for path in iter_files():
        if os.path.basename(path).startswith(("snapshot_", "test_")):
            continue
        with open(path, encoding="utf-8") as handle:
            collect(ast.parse(handle.read()), bucket)
    data = {key: sorted(values) for key, values in bucket.items()}
    data["schema"] = schema_snapshot()
    return data


def main() -> int:
    target = os.path.join(ROOT, "tests", "behaviour_baseline.json")
    current = snapshot()
    if "--check" in sys.argv:
        with open(target, encoding="utf-8") as handle:
            baseline = json.load(handle)
        drifted = False
        for key in sorted(current):
            lost  = [v for v in baseline.get(key, []) if v not in current[key]]
            added = [v for v in current[key] if v not in baseline.get(key, [])]
            if lost or added:
                drifted = True
                print(f"\n### {key}")
                for value in lost:
                    print(f"  REMOVED  {value}")
                for value in added:
                    print(f"  ADDED    {value}")
        print("\nBEHAVIOUR DRIFT" if drifted else "\nno drift")
        return 1 if drifted else 0
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(current, handle, indent=1, ensure_ascii=False)
    for key in sorted(current):
        print(f"{key:10} {len(current[key])}")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, ROOT)
    raise SystemExit(main())
