#!/usr/bin/env python3
"""Generate ChatVolt XLSX reports from JSONL conversation logs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from openpyxl import Workbook

EXCEL_CELL_CHAR_LIMIT = 32767
EXCLUDED_COLUMNS = {
    "tagFragmentArea",
    "tagFragmentTheme",
    "lastActivityAt",
    "categoryIds",
}
DEFAULT_COLUMNS = [
    "id",
    "abstract",
    "m",
    "pathFragment",
]
COLUMN_LABELS = {
    "id": "id",
    "abstract": "assunto",
    "m": "conversa",
    "pathFragment": "id da conversa",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Converts a JSONL file to XLSX for ChatVolt conversations."
    )
    parser.add_argument(
        "-i",
        "--input",
        default="logs/chatvolt_conversations.jsonl",
        help="Input JSONL path (default: logs/chatvolt_conversations.jsonl)",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="logs/chatvolt_conversations.xlsx",
        help="Output XLSX path (default: logs/chatvolt_conversations.xlsx)",
    )
    parser.add_argument(
        "--sheet",
        default="chatvolt",
        help="Worksheet name (default: chatvolt)",
    )
    return parser.parse_args()


def load_jsonl(path: Path) -> tuple[list[dict[str, Any]], set[str]]:
    rows: list[dict[str, Any]] = []
    all_keys: set[str] = set()

    with path.open("r", encoding="utf-8") as file:
        for line_number, line in enumerate(file, start=1):
            text = line.strip()
            if not text:
                continue

            try:
                item = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON at line {line_number}: {exc}") from exc

            if not isinstance(item, dict):
                raise ValueError(f"Line {line_number} must be a JSON object")

            rows.append(item)
            all_keys.update(item.keys())

    return rows, all_keys


def normalize_value(value: Any) -> str:
    if value is None:
        normalized = ""
    elif isinstance(value, (list, dict)):
        normalized = json.dumps(value, ensure_ascii=False)
    else:
        normalized = str(value)

    return normalized[:EXCEL_CELL_CHAR_LIMIT]


def resolve_columns(all_keys: set[str]) -> list[str]:
    filtered_keys = all_keys - EXCLUDED_COLUMNS
    fixed = [column for column in DEFAULT_COLUMNS if column in filtered_keys]
    remaining = sorted(column for column in filtered_keys if column not in DEFAULT_COLUMNS)
    return fixed + remaining


def get_display_name(column_name: str) -> str:
    return COLUMN_LABELS.get(column_name, column_name)


def write_xlsx(rows: list[dict[str, Any]], columns: list[str], output: Path, sheet_name: str) -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = sheet_name[:31] if sheet_name else "chatvolt"

    worksheet.append([get_display_name(col) for col in columns])

    for record in rows:
        worksheet.append([normalize_value(record.get(column)) for column in columns])

    worksheet.freeze_panes = "A2"
    workbook.save(output)


def main() -> int:
    args = parse_args()

    input_path = Path(args.input)
    output_path = Path(args.output)

    if not input_path.exists():
        print(f"[ERRO] arquivo de entrada não encontrado: {input_path}")
        return 1

    rows, all_keys = load_jsonl(input_path)

    if not rows:
        print("[ERRO] arquivo JSONL vazio")
        return 1

    columns = resolve_columns(all_keys)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    write_xlsx(rows, columns, output_path, args.sheet)

    print(f"[OK] Relatório gerado: {output_path}")
    print(f"[OK] Registros: {len(rows)} | Colunas: {len(columns)}")
    print("[OK] Colunas ignoradas: tagFragmentArea, tagFragmentTheme, lastActivityAt, categoryIds")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
