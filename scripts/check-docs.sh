#!/usr/bin/env bash
# docs/decisions/ と docs/operations/ の構成・命名規約・フロントマターを検証する。

set -euo pipefail

exec python3 - "$@" <<'PY'
import argparse
import datetime
import re
import subprocess
import sys
from pathlib import Path

ALLOWED_STATUSES = ("proposed", "accepted", "rejected", "superseded", "unverified")
DECISION_DIR_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-([a-z0-9]+(?:-[a-z0-9]+)*)$")
OPERATION_MD_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-(.+)\.md$")
KV_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$")


def resolve_default_root() -> Path:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--show-toplevel"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        if out:
            return Path(out)
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass
    return Path.cwd()


def is_valid_date(date_str: str) -> bool:
    try:
        datetime.date.fromisoformat(date_str)
        return True
    except ValueError:
        return False


def strip_yaml_scalar(raw: str) -> str:
    val = raw.strip()
    if not val:
        return ""
    m_dq = re.match(r'^"([^"]*)"(?:\s+#.*)?$', val)
    if m_dq:
        return m_dq.group(1).strip()
    m_sq = re.match(r"^'([^']*)'(?:\s+#.*)?$", val)
    if m_sq:
        return m_sq.group(1).strip()
    val = re.sub(r"\s+#.*$", "", val).strip()
    if val.startswith("#"):
        return ""
    return val


def parse_frontmatter(path: Path) -> tuple[dict[str, str] | None, str | None]:
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None, "UTF-8 として読み取れないため検証できない。UTF-8 で保存すること"

    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        return (
            None,
            "先頭に YAML フロントマター（---）が無いため状態を判別できない。"
            "ファイル先頭に '---\\nstatus: unverified\\n---' 形式でフロントマターを追加すること",
        )

    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() in ("---", "..."):
            end_idx = idx
            break

    if end_idx is None:
        return (
            None,
            "YAML フロントマターの終端（---）が見つからないため状態を検証できない。"
            "フロントマターを '---' で閉じること",
        )

    data: dict[str, str] = {}
    for raw_line in lines[1:end_idx]:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = KV_RE.match(stripped)
        if not m:
            return (
                None,
                f"フロントマターの行を解釈できない（{stripped}）。'key: value' 形式で記載すること",
            )
        key, raw_val = m.group(1), m.group(2)
        data[key] = strip_yaml_scalar(raw_val)

    return data, None


def check_decisions(root: Path) -> tuple[list[str], int]:
    errors: list[str] = []
    decisions_dir = root / "docs" / "decisions"
    if not decisions_dir.is_dir():
        errors.append(
            "[FAIL] docs/decisions/: ディレクトリが存在しない。"
            "検討記録の置き場所として docs/decisions/ を作成すること"
        )
        return errors, 0

    item_count = 0
    for entry in sorted(decisions_dir.iterdir(), key=lambda p: p.name):
        if not entry.is_dir():
            if entry.name != "README.md":
                errors.append(
                    f"[FAIL] docs/decisions/{entry.name}: docs/decisions/ の直下に README.md 以外のファイルは置けない（目次のみ許可）。"
                    f"項目ごとに docs/decisions/YYYY-MM-DD-<slug>/ フォルダを作り、その中へ移して README.md を配置すること"
                )
            continue

        item_count += 1
        m = DECISION_DIR_RE.match(entry.name)
        if not m or not is_valid_date(m.group(1)):
            errors.append(
                f"[FAIL] docs/decisions/{entry.name}/: フォルダ名が YYYY-MM-DD-<slug>（有効な日付 + 英小文字・数字・ハイフン）ではないため項目を整理できない。"
                f"git で最初に追加した日付を先頭に付けた YYYY-MM-DD-<slug> に改名すること"
            )

        readme = entry / "README.md"
        if not readme.is_file():
            errors.append(
                f"[FAIL] docs/decisions/{entry.name}/README.md: README.md が無いため検討の状態と概要が分からない。"
                f"フロントマター（status: ...）付きの README.md を作成すること"
            )
            continue

        fm, parse_err = parse_frontmatter(readme)
        if parse_err is not None or fm is None:
            errors.append(f"[FAIL] docs/decisions/{entry.name}/README.md: {parse_err}")
            continue

        status = fm.get("status", "")
        superseded_by = fm.get("superseded-by", "")
        allowed_str = " | ".join(ALLOWED_STATUSES)

        if not status:
            errors.append(
                f"[FAIL] docs/decisions/{entry.name}/README.md: フロントマターに status が無いため検討状態が判別できない。"
                f"status に {allowed_str} のいずれかを記載すること"
            )
            continue

        if status not in ALLOWED_STATUSES:
            errors.append(
                f"[FAIL] docs/decisions/{entry.name}/README.md: status の値 '{status}' は決められた値ではない。"
                f"{allowed_str} のいずれかを指定すること"
            )
            continue

        if status == "superseded" and not superseded_by:
            errors.append(
                f"[FAIL] docs/decisions/{entry.name}/README.md: status が superseded だが superseded-by が無いため後継の記録を辿れない。"
                f"フロントマターに 'superseded-by: <後継のパス>' を追加すること"
            )
        elif status != "superseded" and superseded_by:
            errors.append(
                f"[FAIL] docs/decisions/{entry.name}/README.md: status が superseded ではないのに superseded-by が書かれている。"
                f"status を superseded に変更するか、superseded-by を削除すること"
            )

    return errors, item_count


def check_operations(root: Path) -> tuple[list[str], int]:
    errors: list[str] = []
    operations_dir = root / "docs" / "operations"
    if not operations_dir.is_dir():
        errors.append(
            "[FAIL] docs/operations/: ディレクトリが存在しない。"
            "運用記録の置き場所として docs/operations/ を作成すること"
        )
        return errors, 0

    op_count = 0
    for path in sorted(operations_dir.rglob("*.md")):
        if path.name == "README.md":
            continue
        op_count += 1
        rel = path.relative_to(operations_dir).as_posix()
        m = OPERATION_MD_RE.match(path.name)
        if not m or not is_valid_date(m.group(1)):
            errors.append(
                f"[FAIL] docs/operations/{rel}: ファイル名が YYYY-MM-DD-*.md ではないため実施日が判別できない（README.md を除く）。"
                f"作業日の日付を先頭に付けた YYYY-MM-DD-<slug>.md へ改名すること"
            )

    return errors, op_count


def main() -> int:
    parser = argparse.ArgumentParser(
        description="docs/decisions/ と docs/operations/ の形式を検証する"
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="検査対象リポジトリのルートディレクトリ",
    )
    args = parser.parse_args()

    root = (args.root if args.root is not None else resolve_default_root()).resolve()
    dec_errors, item_count = check_decisions(root)
    op_errors, op_count = check_operations(root)
    errors = dec_errors + op_errors

    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        print(
            f"Docs check failed ({len(errors)} errors; {item_count} decision items, {op_count} operation docs checked).",
            file=sys.stderr,
        )
        return 1

    print(
        f"All docs checks passed ({item_count} decision items, {op_count} operation docs checked)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
PY
