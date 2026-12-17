#!/usr/bin/env node
// docs/decisions/・docs/operations/・.agents/skills/ の構成・命名規約・参照パスを検証する。

import path from "node:path";
import { parseArgs } from "node:util";
import { resolveDefaultRoot, runDocsCheck } from "./check.ts";

const HELP_TEXT = [
  "使い方: node scripts/check-docs/main.ts [--root <ディレクトリ>]",
  "",
  "docs/decisions/・docs/operations/ の構成・命名規約・フロントマターと、.agents/skills/*/SKILL.md 内の参照パスを検証する。",
  "",
  "オプション:",
  "  --root <ディレクトリ>  検査対象リポジトリのルートディレクトリ（省略時は git ルートまたは作業ディレクトリ）",
  "  -h, --help             このヘルプを表示する",
].join("\n");

function main(argv: readonly string[]): number {
  let values: { readonly root?: string; readonly help?: boolean };
  let positionals: string[];
  try {
    const parsed = parseArgs({
      args: [...argv],
      options: {
        root: { type: "string" },
        help: { type: "boolean", short: "h" },
      },
      allowPositionals: false,
      strict: true,
    });
    values = parsed.values;
    positionals = parsed.positionals;
  } catch (err: unknown) {
    const message = err instanceof Error ? err.message : String(err);
    console.error(`引数が不正である: ${message}`);
    console.error(HELP_TEXT);
    return 1;
  }

  if (positionals.length > 0) {
    console.error(`不明な位置引数がある: ${positionals.join(" ")}`);
    console.error(HELP_TEXT);
    return 1;
  }

  if (values.help === true) {
    console.log(HELP_TEXT);
    return 0;
  }

  const root = path.resolve(values.root ?? resolveDefaultRoot());
  const { errors, itemCount, opCount, skillCount } = runDocsCheck(root);

  if (errors.length > 0) {
    for (const err of errors) {
      console.error(err);
    }
    console.error(
      `docs の検査に失敗した（エラー ${errors.length} 件、検討項目 ${itemCount} 件、運用記録 ${opCount} 件、スキル ${skillCount} 件を検証）。`,
    );
    return 1;
  }

  console.log(
    `docs の検査に合格した（検討項目 ${itemCount} 件、運用記録 ${opCount} 件、スキル ${skillCount} 件を検証）。`,
  );
  return 0;
}

process.exitCode = main(process.argv.slice(2));
