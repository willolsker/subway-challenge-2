"""Deterministic serialization and atomic artifact writes."""
import hashlib
import json
import tempfile


def write_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = type(path)(handle.name)
        try:
            handle.write(data)
            handle.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def write_text(path, text):
    write_bytes(path, text.encode("utf-8"))


def jsonl(path, rows):
    write_text(path, "".join(compact(row) + "\n" for row in rows))


