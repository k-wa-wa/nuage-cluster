// docs 検査スクリプトの正常系・異常系の回帰テスト。

import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { after, before, describe, it } from "node:test";
import { fileURLToPath } from "node:url";
import { runDocsCheck } from "./check.ts";

const PACKAGE_DIR = path.dirname(fileURLToPath(import.meta.url));
const MAIN_PATH = path.join(PACKAGE_DIR, "main.ts");
const REPO_ROOT = path.resolve(PACKAGE_DIR, "..", "..");

let tmpRoot = "";

before(() => {
  tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), "check-docs-test-"));
});

after(() => {
  if (tmpRoot.length > 0) {
    fs.rmSync(tmpRoot, { recursive: true, force: true });
  }
});

/** テスト用の正常なリポジトリ雛形を一時ディレクトリ配下に作成する。 */
function setupValidRepo(name: string): string {
  const dir = path.join(tmpRoot, name);
  fs.mkdirSync(path.join(dir, "docs", "decisions", "2026-01-01-sample"), {
    recursive: true,
  });
  fs.mkdirSync(path.join(dir, "docs", "operations"), { recursive: true });
  fs.mkdirSync(path.join(dir, ".agents", "skills", "sample"), { recursive: true });
  fs.mkdirSync(path.join(dir, "manifests", "apps", "app-a", "overlays", "prod"), {
    recursive: true,
  });
  fs.mkdirSync(path.join(dir, "terraform", "cloudflare"), { recursive: true });

  fs.writeFileSync(path.join(dir, "docs", "decisions", "README.md"), "# 検討の記録\n");
  fs.writeFileSync(
    path.join(dir, "docs", "decisions", "2026-01-01-sample", "README.md"),
    "---\nstatus: unverified\n---\n\n# Sample\n",
  );
  fs.writeFileSync(path.join(dir, "docs", "operations", "README.md"), "# 運用記録\n");
  fs.writeFileSync(
    path.join(dir, "docs", "operations", "2026-01-01-sample-op.md"),
    "# Sample Operation\n",
  );
  fs.writeFileSync(path.join(dir, ".sops.yaml"), "keys: []\n");
  fs.writeFileSync(
    path.join(dir, ".agents", "skills", "sample", "SKILL.md"),
    "---\nname: sample\ndescription: Sample skill.\n---\n\n# Sample\n\n- `.sops.yaml`\n- `manifests/apps/<app>/overlays/prod`\n",
  );
  return dir;
}

/** 検査が失敗し、期待する文言がエラーに含まれることを検証する。 */
function assertCheckFailsWith(dir: string, expectedMessage: string): void {
  const result = runDocsCheck(dir);
  assert.ok(
    result.errors.length > 0,
    `エラー '${expectedMessage}' が返るはずが合格した: ${dir}`,
  );
  assert.ok(
    result.errors.some((err) => err.includes(expectedMessage)),
    `エラーに '${expectedMessage}' が含まれない。実際の内容:\n${result.errors.join("\n")}`,
  );
}

describe("docs 構成・命名・フロントマター検査", () => {
  it("正常なリポジトリ構成は合格する", () => {
    const dir = setupValidRepo("valid");
    const result = runDocsCheck(dir);
    assert.deepEqual(result.errors, []);
    assert.equal(result.itemCount, 1);
    assert.equal(result.opCount, 1);
    assert.equal(result.skillCount, 1);
  });

  it("status が superseded で superseded-by がある場合は合格する", () => {
    const dir = setupValidRepo("superseded_ok");
    fs.writeFileSync(
      path.join(dir, "docs", "decisions", "2026-01-01-sample", "README.md"),
      "---\nstatus: superseded\nsuperseded-by: docs/decisions/2026-02-01-newer/README.md\n---\n\n# Sample\n",
    );
    const result = runDocsCheck(dir);
    assert.deepEqual(result.errors, []);
  });

  it("docs/decisions/ 直下に README.md 以外のファイルがあると失敗する", () => {
    const dir = setupValidRepo("extra_file");
    fs.writeFileSync(path.join(dir, "docs", "decisions", "stray.md"), "memo\n");
    assertCheckFailsWith(dir, "README.md 以外のファイルは置けない");
  });

  it("docs/decisions/ 配下のフォルダ名に YYYY-MM-DD- 接頭辞がないと失敗する", () => {
    const dir = setupValidRepo("bad_dir_name");
    const badDir = path.join(dir, "docs", "decisions", "no-date");
    fs.mkdirSync(badDir, { recursive: true });
    fs.writeFileSync(path.join(badDir, "README.md"), "---\nstatus: proposed\n---\n");
    assertCheckFailsWith(dir, "フォルダ名が YYYY-MM-DD-<slug>");
  });

  it("docs/decisions/ 配下のフォルダ名の日付が暦上不正だと失敗する", () => {
    const dir = setupValidRepo("bad_date");
    const badDir = path.join(dir, "docs", "decisions", "2026-02-30-impossible");
    fs.mkdirSync(badDir, { recursive: true });
    fs.writeFileSync(path.join(badDir, "README.md"), "---\nstatus: proposed\n---\n");
    assertCheckFailsWith(dir, "フォルダ名が YYYY-MM-DD-<slug>");
  });

  it("docs/decisions/ 配下のフォルダに README.md がないと失敗する", () => {
    const dir = setupValidRepo("missing_readme");
    fs.mkdirSync(path.join(dir, "docs", "decisions", "2026-01-02-empty"), {
      recursive: true,
    });
    assertCheckFailsWith(dir, "README.md が無いため");
  });

  it("README.md の先頭にフロントマターがないと失敗する", () => {
    const dir = setupValidRepo("missing_fm");
    fs.writeFileSync(
      path.join(dir, "docs", "decisions", "2026-01-01-sample", "README.md"),
      "# No frontmatter\n",
    );
    assertCheckFailsWith(dir, "先頭に YAML フロントマター");
  });

  it("status が許可された値でないと失敗する", () => {
    const dir = setupValidRepo("bad_status");
    fs.writeFileSync(
      path.join(dir, "docs", "decisions", "2026-01-01-sample", "README.md"),
      "---\nstatus: draft\n---\n",
    );
    assertCheckFailsWith(dir, "決められた値ではない");
  });

  it("status が superseded なのに superseded-by がないと失敗する", () => {
    const dir = setupValidRepo("missing_superseded_by");
    fs.writeFileSync(
      path.join(dir, "docs", "decisions", "2026-01-01-sample", "README.md"),
      "---\nstatus: superseded\n---\n",
    );
    assertCheckFailsWith(dir, "superseded-by が無いため");
  });

  it("status が superseded 以外なのに superseded-by があると失敗する", () => {
    const dir = setupValidRepo("stray_superseded_by");
    fs.writeFileSync(
      path.join(dir, "docs", "decisions", "2026-01-01-sample", "README.md"),
      "---\nstatus: accepted\nsuperseded-by: docs/decisions/2026-02-01-newer/README.md\n---\n",
    );
    assertCheckFailsWith(dir, "status が superseded ではないのに superseded-by");
  });

  it("docs/operations/ 配下の md に日付接頭辞がないと失敗する", () => {
    const dir = setupValidRepo("bad_op_name");
    fs.writeFileSync(path.join(dir, "docs", "operations", "manual-note.md"), "# No date\n");
    assertCheckFailsWith(dir, "ファイル名が YYYY-MM-DD-*.md ではない");
  });

  it("行末コメント付きの status は合格する", () => {
    const dir = setupValidRepo("inline_comment");
    fs.writeFileSync(
      path.join(dir, "docs", "decisions", "2026-01-01-sample", "README.md"),
      "---\nstatus: unverified   # proposed | accepted | rejected | superseded | unverified\n---\n\n# Sample\n",
    );
    const result = runDocsCheck(dir);
    assert.deepEqual(result.errors, []);
  });

  it("引用符で囲まれた status と superseded-by は合格する", () => {
    const dir = setupValidRepo("quoted_values");
    fs.writeFileSync(
      path.join(dir, "docs", "decisions", "2026-01-01-sample", "README.md"),
      "---\nstatus: \"superseded\" # 後継へ移行済み\nsuperseded-by: 'docs/decisions/2026-02-01-newer/README.md'\n---\n\n# Sample\n",
    );
    const result = runDocsCheck(dir);
    assert.deepEqual(result.errors, []);
  });

  it("フロントマターに status キーがないと失敗する", () => {
    const dir = setupValidRepo("missing_status_key");
    fs.writeFileSync(
      path.join(dir, "docs", "decisions", "2026-01-01-sample", "README.md"),
      "---\ntitle: Sample\n---\n",
    );
    assertCheckFailsWith(dir, "フロントマターに status が無いため");
  });

  it("フロントマターの終端 --- がないと失敗する", () => {
    const dir = setupValidRepo("unclosed_fm");
    fs.writeFileSync(
      path.join(dir, "docs", "decisions", "2026-01-01-sample", "README.md"),
      "---\nstatus: unverified\n# Sample\n",
    );
    assertCheckFailsWith(dir, "YAML フロントマターの終端（---）が見つからない");
  });

  it("docs/decisions/ ディレクトリが存在しないと失敗する", () => {
    const dir = setupValidRepo("missing_decisions_dir");
    fs.rmSync(path.join(dir, "docs", "decisions"), { recursive: true, force: true });
    assertCheckFailsWith(dir, "docs/decisions/: ディレクトリが存在しない");
  });

  it("docs/operations/ ディレクトリが存在しないと失敗する", () => {
    const dir = setupValidRepo("missing_operations_dir");
    fs.rmSync(path.join(dir, "docs", "operations"), { recursive: true, force: true });
    assertCheckFailsWith(dir, "docs/operations/: ディレクトリが存在しない");
  });

  it("docs/operations/ のサブディレクトリ配下も検証し README.md は許容する", () => {
    const dir = setupValidRepo("ops_subdir");
    const subDir = path.join(dir, "docs", "operations", "archive");
    fs.mkdirSync(subDir, { recursive: true });
    fs.writeFileSync(path.join(subDir, "README.md"), "# Archive\n");
    fs.writeFileSync(path.join(subDir, "bad-name.md"), "# Invalid\n");
    assertCheckFailsWith(dir, "docs/operations/archive/bad-name.md");
  });

  it("docs/operations/ の日付が暦上不正だと失敗する", () => {
    const dir = setupValidRepo("ops_bad_date");
    fs.writeFileSync(
      path.join(dir, "docs", "operations", "2026-02-29-leap-error.md"),
      "# Invalid date\n",
    );
    assertCheckFailsWith(dir, "ファイル名が YYYY-MM-DD-*.md ではない");
  });

  it("フロントマターの行が key: value 形式でないと失敗する", () => {
    const dir = setupValidRepo("bad_fm_line");
    fs.writeFileSync(
      path.join(dir, "docs", "decisions", "2026-01-01-sample", "README.md"),
      "---\ninvalid_line_without_colon\nstatus: unverified\n---\n",
    );
    assertCheckFailsWith(dir, "フロントマターの行を解釈できない");
  });

  it("UTF-8 として不正なバイト列を含む README.md は失敗する", () => {
    const dir = setupValidRepo("invalid_utf8");
    fs.writeFileSync(
      path.join(dir, "docs", "decisions", "2026-01-01-sample", "README.md"),
      Buffer.from([0x2d, 0x2d, 0x2d, 0x0a, 0xff, 0xfe, 0x0a, 0x2d, 0x2d, 0x2d, 0x0a]),
    );
    assertCheckFailsWith(dir, "UTF-8 として読み取れないため検証できない");
  });

  it("UTF-8 BOM が付いた README.md は先頭にフロントマターが無いとして失敗する", () => {
    const dir = setupValidRepo("utf8_bom");
    fs.writeFileSync(
      path.join(dir, "docs", "decisions", "2026-01-01-sample", "README.md"),
      Buffer.concat([
        Buffer.from([0xef, 0xbb, 0xbf]),
        Buffer.from("---\nstatus: accepted\n---\n", "utf8"),
      ]),
    );
    assertCheckFailsWith(dir, "先頭に YAML フロントマター（---）が無いため状態を判別できない");
  });

  it("git 管理下で .gitignore 対象の未追跡ドットファイルは無視し未無視ファイルは検出する", () => {
    const dir = setupValidRepo("git_ignored_dotfile");
    execFileSync("git", ["init"], { cwd: dir, stdio: "ignore" });
    fs.writeFileSync(path.join(dir, ".gitignore"), ".DS_Store\n");
    fs.writeFileSync(path.join(dir, "docs", "decisions", ".DS_Store"), "mac\n");
    fs.writeFileSync(path.join(dir, "docs", "operations", ".DS_Store"), "mac\n");

    const okResult = runDocsCheck(dir);
    assert.deepEqual(okResult.errors, []);

    fs.writeFileSync(path.join(dir, "docs", "decisions", ".stray-unignored"), "x\n");
    assertCheckFailsWith(dir, "docs/decisions/.stray-unignored");
  });

  it("実際のリポジトリで CLI を実行すると終了コード 0 で stdout に合格を出力する", () => {
    const proc = spawnSync(process.execPath, [MAIN_PATH, "--root", REPO_ROOT], {
      encoding: "utf8",
    });
    assert.equal(proc.status, 0, `stderr:\n${proc.stderr}`);
    assert.match(
      proc.stdout,
      /^docs の検査に合格した（検討項目 \d+ 件、運用記録 \d+ 件、スキル \d+ 件を検証）。\n$/,
    );
    assert.equal(proc.stderr, "");
  });

  it("検査失敗時の CLI 実行は終了コード 1 で stderr に失敗を出力し stdout は空になる", () => {
    const dir = setupValidRepo("cli_fail");
    fs.writeFileSync(path.join(dir, "docs", "decisions", "stray.md"), "memo\n");
    const proc = spawnSync(process.execPath, [MAIN_PATH, "--root", dir], {
      encoding: "utf8",
    });
    assert.equal(proc.status, 1);
    assert.equal(proc.stdout, "");
    assert.match(proc.stderr, /\[FAIL\] docs\/decisions\/stray\.md:/);
    assert.match(
      proc.stderr,
      /docs の検査に失敗した（エラー 1 件、検討項目 1 件、運用記録 1 件、スキル 1 件を検証）。\n$/,
    );
  });
});

describe("SKILL.md 内のパス実在検査", () => {
  it("対象外の語と参照元のスキルに付属するスクリプトは検査しない", () => {
    const dir = setupValidRepo("skill_out_of_scope");
    const skill = path.join(dir, ".agents", "skills", "sample");
    fs.mkdirSync(path.join(skill, "scripts"));
    fs.writeFileSync(path.join(skill, "scripts", "local.sh"), "");
    fs.writeFileSync(
      path.join(skill, "SKILL.md"),
      [
        ".x.y .sops.yaml ghost-dir/config.yaml ./ghost-tool ./ghost-dir/config.yaml",
        "k8s/overlays/prod ~/ghq/github.com/k-wa-wa/pechka/nix/flake.nix ../pechka",
        "deploy/argocd-repo-server 10.20.1.0/24 MASTER/BACKUP .tf .nix /tmp/nix/",
        "host:nix/missing.yaml registry/app:v1 manifests/image:v2 docs/file.md:42",
        "scripts/local.sh ./scripts/local.sh scripts/*.sh",
      ].join("\n"),
    );
    assert.deepEqual(runDocsCheck(dir).errors, []);
  });

  it("実在するパスとプレースホルダ、親ディレクトリがある生成物は合格する", () => {
    const dir = setupValidRepo("skill_valid_paths");
    fs.mkdirSync(path.join(dir, "nix", "hosts", "lb-1"), { recursive: true });
    fs.writeFileSync(path.join(dir, "nix", "flake.nix"), "{}\n");
    fs.writeFileSync(path.join(dir, "nix", "hosts", "lb-1", "secrets.yaml"), "sops: {}\n");
    fs.writeFileSync(
      path.join(dir, ".agents", "skills", "sample", "SKILL.md"),
      [
        "nix/flake.nix ./nix#nixosConfigurations.<host> nix/hosts/<name>/secrets.yaml",
        "terraform/cloudflare/secrets.local.yaml KUBECONFIG=terraform/cloudflare/kubeconfig",
      ].join("\n"),
    );
    assert.deepEqual(runDocsCheck(dir).errors, []);
  });

  const missingPaths = [
    ["`nix/hosts/unknown`", "nix/hosts/unknown"],
    ["./manifests/lint.sh", "manifests/lint.sh"],
    ["terraform/vpc/cloudflare", "terraform/vpc/cloudflare"],
    ["bash scripts/missing.sh", "scripts/missing.sh"],
    ["[参照](docs/missing.md#section)", "docs/missing.md"],
    [".agents/skills/missing/SKILL.md", ".agents/skills/missing/SKILL.md"],
    ["./nix#nixosConfigurations.<host>", "nix"],
    ["manifests/apps/<app>/nonexistent/prod", "manifests/apps/<app>/nonexistent/prod"],
    ["CONFIG=terraform/vpc/cloudflare/secrets.local.yaml", "terraform/vpc/cloudflare/secrets.local.yaml"],
  ] as const;

  for (const [index, [input, expected]] of missingPaths.entries()) {
    it(`不在の ${input} は失敗し、理由と対処法を出す`, () => {
      const dir = setupValidRepo(`skill_missing_${index}`);
      const skill = path.join(dir, ".agents", "skills", "sample");
      fs.mkdirSync(path.join(skill, "scripts"));
      fs.writeFileSync(path.join(skill, "SKILL.md"), input);
      const { errors } = runDocsCheck(dir);
      assert.equal(errors.length, 1);
      assert.ok(errors[0]);
      assert.ok(errors[0].includes(`記載されたパス '${expected}' がリポジトリ内に存在しない`));
      assert.match(errors[0], /実在するパスへ修正するか/);
    });
  }

  it(".agents/skills/ ディレクトリが存在しないと失敗する", () => {
    const dir = setupValidRepo("missing_skills_dir");
    fs.rmSync(path.join(dir, ".agents", "skills"), { recursive: true, force: true });
    assertCheckFailsWith(dir, ".agents/skills/: ディレクトリが存在しない");
  });

  it("UTF-8 として不正なバイト列を含む SKILL.md は失敗する", () => {
    const dir = setupValidRepo("skill_invalid_utf8");
    fs.writeFileSync(
      path.join(dir, ".agents", "skills", "sample", "SKILL.md"),
      Buffer.from([0x23, 0x20, 0xff, 0xfe, 0x0a]),
    );
    assertCheckFailsWith(dir, "UTF-8 として読み取れないため検証できない");
  });
});
