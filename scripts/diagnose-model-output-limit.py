#!/usr/bin/env python3
"""Read-only diagnostic for AgentMesh model output-token limits.

This script never writes to the database or configuration. It intentionally
avoids printing credentials, prompts, request/response bodies, or raw JSON blobs.
Run from the repository root:
  python3 scripts/diagnose-model-output-limit.py
  python3 scripts/diagnose-model-output-limit.py --model-id <sqlite-model-id>
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from pathlib import Path
from typing import Iterable

DEFAULT_MODEL_ID = "p5-live-model-1795097643-ed6879"
DEFAULT_MODEL_NAME = "glm-5.3-flash"
SAFE_COLUMNS = {
    "id", "model_id", "provider_id", "name", "display_name", "type",
    "kind", "base_url", "enabled", "context_window", "max_output_tokens",
    "max_tokens", "output_token_limit", "max_completion_tokens",
    "supports_streaming", "created_at", "updated_at", "occurred_at",
    "created_at_ms", "status", "request_id", "response_id",
    "input_tokens", "output_tokens", "total_tokens", "prompt_tokens",
    "completion_tokens", "cached_tokens", "reasoning_tokens",
}
SENSITIVE_NAME = re.compile(
    r"(api.?key|secret|password|credential|authorization|access.?token|refresh.?token|prompt|content|"
    r"request|response|payload|body|headers|config_json|metadata_json)",
    re.I,
)


def heading(value: str) -> None:
    print("\n" + "=" * 12 + " " + value + " " + "=" * 12)


def safe_value(value: object) -> str:
    if value is None:
        return "NULL"
    text = str(value).replace("\n", " ").replace("\r", " ")
    return text[:240] + ("..." if len(text) > 240 else "")


def quote_ident(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def read_config(path: Path, model_id: str, model_name: str) -> None:
    heading("CONFIG FILE")
    if not path.is_file():
        print(f"Config not found: {path}")
        return
    print(f"Path: {path}")
    lines = path.read_text(encoding="utf-8").splitlines()
    print("Top-level model section and safe model fields:")
    in_models = False
    current: list[tuple[int, str]] = []
    blocks: list[list[str]] = []

    # A small dependency-free reader for the simple YAML 'models:' sequence.
    # It does not attempt to parse arbitrary YAML or interpolate aliases.
    for line in lines:
        if re.match(r"^models\s*:\s*(#.*)?$", line):
            in_models = True
            continue
        if in_models and line and not line[0].isspace() and not line.lstrip().startswith("#"):
            break
        if not in_models:
            continue
        if re.match(r"^\s{2,}-\s+", line):
            if current:
                blocks.append([item[1] for item in current])
            current = [(len(line) - len(line.lstrip()), line.strip()[2:])]
        elif current and line.strip() and not line.lstrip().startswith("#"):
            current.append((len(line) - len(line.lstrip()), line.strip()))
    if current:
        blocks.append([item[1] for item in current])

    matches = []
    for block in blocks:
        fields = {}
        for item in block:
            if ":" not in item:
                continue
            key, value = item.split(":", 1)
            key = key.strip()
            if key in {"id", "provider_id", "name", "display_name",
                       "context_window", "max_output_tokens", "enabled"}:
                fields[key] = value.strip().strip("'\"")
        if (fields.get("id") == model_id or fields.get("name") == model_name
                or model_name in fields.get("display_name", "").lower()):
            matches.append(fields)

    if not matches:
        print(f"No models: entry matched id={model_id!r} or name={model_name!r}.")
        print("Note: this checks only the YAML models: sequence; DB-backed AI Resource models may be separate.")
    else:
        for index, fields in enumerate(matches, 1):
            print(f"Model entry #{index}:")
            for key in ("id", "provider_id", "name", "display_name",
                        "context_window", "max_output_tokens", "enabled"):
                if key in fields:
                    print(f"  {key}: {fields[key]}")


def table_columns(conn: sqlite3.Connection) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ):
        table = row[0]
        result[table] = [r[1] for r in conn.execute(f"PRAGMA table_info({quote_ident(table)})")]
    return result


def print_safe_rows(conn: sqlite3.Connection, table: str, columns: list[str],
                    where_sql: str, params: tuple[object, ...], limit: int = 8) -> int:
    selected = [c for c in columns if c.lower() in SAFE_COLUMNS and not SENSITIVE_NAME.search(c)]
    if not selected:
        return 0
    sql = (
        "SELECT " + ", ".join(quote_ident(c) for c in selected)
        + " FROM " + quote_ident(table) + " WHERE " + where_sql + f" LIMIT {int(limit)}"
    )
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error as exc:
        print(f"  Query failed for {table}: {exc}")
        return 0
    if not rows:
        return 0
    print(f"  {table} ({len(rows)} row(s); safe columns only):")
    for row in rows:
        print("    " + " | ".join(f"{name}={safe_value(value)}"
                                  for name, value in zip(selected, row)))
    return len(rows)


def inspect_database(path: Path, model_id: str, model_name: str) -> int:
    heading("DATABASE")
    if not path.is_file():
        print(f"Database not found: {path}")
        return 2
    print(f"Path: {path}")
    uri = path.resolve().as_uri() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        print(f"Cannot open database read-only: {exc}")
        return 2
    conn.row_factory = sqlite3.Row
    try:
        print("SQLite mode: read-only (mode=ro)")
        tables = table_columns(conn)
        print(f"Tables discovered: {len(tables)}")

        heading("MODEL / PROVIDER CATALOG")
        found_catalog = 0
        for table, columns in tables.items():
            lower = {c.lower(): c for c in columns}
            if not ({"id", "model_id"} & set(lower)):
                continue
            identity_col = lower.get("id") or lower.get("model_id")
            name_col = lower.get("name")
            predicates = [f"{quote_ident(identity_col)} = ?"]
            params: list[object] = [model_id]
            if name_col:
                predicates.append(f"{quote_ident(name_col)} = ?")
                params.append(model_name)
            found_catalog += print_safe_rows(
                conn, table, columns, "(" + " OR ".join(predicates) + ")",
                tuple(params), limit=10,
            )
        if not found_catalog:
            print("No exact model-id/name rows found in catalog-like tables.")

        heading("TOKEN-LIMIT SCHEMA")
        schema_hits = 0
        for table, columns in tables.items():
            hits = [c for c in columns if re.search(
                r"(max.*token|token.*limit|context.*window|output.*token)", c, re.I
            )]
            if hits:
                schema_hits += 1
                print(f"  {table}: {', '.join(hits)}")
        if not schema_hits:
            print("No token-limit-like columns found.")

        heading("USAGE HISTORY (NO PROMPTS OR BODIES)")
        usage_hits = 0
        for table, columns in tables.items():
            lower = {c.lower(): c for c in columns}
            model_col = lower.get("model_id") or lower.get("model_name")
            output_col = next((lower[k] for k in (
                "output_tokens", "completion_tokens"
            ) if k in lower), None)
            if not model_col or not output_col:
                continue
            try:
                rows = conn.execute(
                    f"SELECT COUNT(*), MAX({quote_ident(output_col)}), "
                    f"MAX({quote_ident(lower.get('input_tokens', output_col))}) "
                    f"FROM {quote_ident(table)} WHERE {quote_ident(model_col)} IN (?, ?)",
                    (model_id, model_name),
                ).fetchone()
            except sqlite3.Error:
                continue
            count, max_output, max_input = rows
            if count:
                usage_hits += 1
                print(f"  {table}: matching_rows={count}, max_output_tokens={max_output}, max_input_tokens={max_input}")
                safe_cols = [c for c in columns if c.lower() in SAFE_COLUMNS and not SENSITIVE_NAME.search(c)]
                order_col = lower.get("occurred_at") or lower.get("created_at") or lower.get("created_at_ms")
                if safe_cols and order_col:
                    print_safe_rows(
                        conn, table, columns,
                        f"{quote_ident(model_col)} IN (?, ?)",
                        (model_id, model_name), limit=5,
                    )
        if not usage_hits:
            print("No usage-history table with matching model and output-token columns found.")

        heading("RELEVANT TABLE SHAPES")
        for table, columns in tables.items():
            if re.search(r"(model|provider|usage|resource|credential)", table, re.I):
                visible = [c for c in columns if not SENSITIVE_NAME.search(c)]
                print(f"  {table}: {', '.join(visible[:50])}")
        return 0
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="data/agentmesh.db", help="SQLite database path")
    parser.add_argument("--config", default="configs/config.yaml", help="YAML config path")
    parser.add_argument("--model-id", default=DEFAULT_MODEL_ID, help="SQLite model ID")
    parser.add_argument("--model-name", default=DEFAULT_MODEL_NAME, help="Provider model name")
    args = parser.parse_args()

    heading("SAFETY")
    print("READ ONLY: no database writes, migrations, API calls, retries, or config edits.")
    print("Sensitive values, prompts, request/response bodies, and raw JSON are not printed.")
    read_config(Path(args.config), args.model_id, args.model_name)
    return inspect_database(Path(args.db), args.model_id, args.model_name)


if __name__ == "__main__":
    sys.exit(main())
