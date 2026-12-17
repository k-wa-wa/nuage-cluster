import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

/** 許可される検討状態の値。 */
export const ALLOWED_STATUSES = [
  "proposed",
  "accepted",
  "rejected",
  "superseded",
  "unverified",
] as const;

const DECISION_DIR_RE = /^(\d{4}-\d{2}-\d{2})-([a-z0-9]+(?:-[a-z0-9]+)*)$/;
const OPERATION_MD_RE = /^(\d{4}-\d{2}-\d{2})-(.+)\.md$/;
const KV_RE = /^([A-Za-z0-9_-]+)\s*:\s*(.*)$/;
const CIDR_OR_RATIO_RE = /^\d+(?:\.\d+){0,3}\/\d+$/;
const PLACEHOLDER_SEGMENT_RE = /<[^>]+>|\*/;

/** 他リポジトリのパスとして検査対象外にする先頭ディレクトリ。 */
const EXTERNAL_REPO_TOP_DIRS = new Set(["k8s"]);

/** .gitignore で管理されリポジトリに追跡されないローカル生成物ファイル名（親ディレクトリのみ実在を検証）。 */
const ALLOWED_IGNORED_GENERATED_BASENAMES = new Set([
  "kubeconfig",
  "talosconfig",
  "secrets.local.yaml",
  "terraform.tfstate",
]);

/** "/" を含まないドット始まりトークンのうち、拡張子名ではなくルート設定ファイルとして検査する一覧。 */
const KNOWN_ROOT_DOTFILES = new Set([".gitignore", ".sops.yaml", ".yamllint"]);

/** kubectl 等のリソース指定（<kind>/<name>）として検査対象外にする種別名。 */
const K8S_RESOURCE_KINDS = new Set([
  "app",
  "application",
  "cj",
  "cm",
  "configmap",
  "crd",
  "cronjob",
  "deploy",
  "deployment",
  "ds",
  "daemonset",
  "endpointslice",
  "endpoints",
  "ep",
  "ing",
  "ingress",
  "job",
  "namespace",
  "node",
  "ns",
  "pod",
  "pv",
  "pvc",
  "replicaset",
  "rs",
  "sa",
  "secret",
  "service",
  "serviceaccount",
  "statefulset",
  "sts",
  "svc",
]);

/** ホスト・レジストリ名として URL スキーム無しでも除外する先頭セグメント接尾辞。 */
const DOMAIN_TLDS = [".com", ".net", ".org", ".io", ".dev", ".jp", ".local"];

/** フロントマター解析の結果。 */
export type FrontmatterResult =
  | { readonly data: Map<string, string>; readonly error: null }
  | { readonly data: null; readonly error: string };

/** 文書検査全体の結果。 */
export type CheckResult = {
  readonly errors: readonly string[];
  readonly itemCount: number;
  readonly opCount: number;
  readonly skillCount: number;
};

/** コードポイント順で文字列を比較する。 */
function compareCodePoints(a: string, b: string): number {
  if (a < b) {
    return -1;
  }
  if (a > b) {
    return 1;
  }
  return 0;
}

/** git のルートディレクトリを既定値として解決する。取得できなければ作業ディレクトリを返す。 */
export function resolveDefaultRoot(): string {
  try {
    const out = execFileSync("git", ["rev-parse", "--show-toplevel"], {
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
    }).trim();
    if (out.length > 0) {
      return out;
    }
  } catch {
    // git 管理外または git 未導入時は作業ディレクトリへフォールバックする
  }
  return process.cwd();
}

/** YYYY-MM-DD 形式の日付文字列が実在する日付かを検証する。 */
export function isValidDate(dateStr: string): boolean {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateStr);
  if (!match) {
    return false;
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (year < 1 || year > 9999 || month < 1 || month > 12 || day < 1 || day > 31) {
    return false;
  }
  const date = new Date(0);
  date.setUTCFullYear(year, month - 1, day);
  return (
    date.getUTCFullYear() === year &&
    date.getUTCMonth() === month - 1 &&
    date.getUTCDate() === day
  );
}

/** YAML スカラー値から引用符と行末コメントを取り除く。 */
export function stripYamlScalar(raw: string): string {
  const trimmed = raw.trim();
  if (trimmed.length === 0) {
    return "";
  }
  const doubleQuoted = /^"([^"]*)"(?:\s+#.*)?$/.exec(trimmed);
  if (doubleQuoted) {
    return (doubleQuoted[1] ?? "").trim();
  }
  const singleQuoted = /^'([^']*)'(?:\s+#.*)?$/.exec(trimmed);
  if (singleQuoted) {
    return (singleQuoted[1] ?? "").trim();
  }
  const withoutComment = trimmed.replace(/\s+#.*$/, "").trim();
  if (withoutComment.startsWith("#")) {
    return "";
  }
  return withoutComment;
}

/** U+FEFF（BOM）を残したまま前後の空白を取り除く。 */
function trimPreservingBom(value: string): string {
  return value.replace(/^[^\S\uFEFF]+|[^\S\uFEFF]+$/g, "");
}

/** ファイル先頭の YAML フロントマターを解析する。 */
export function parseFrontmatter(filePath: string): FrontmatterResult {
  const buf = fs.readFileSync(filePath);
  const decoder = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });
  let content: string;
  try {
    content = decoder.decode(buf);
  } catch {
    return {
      data: null,
      error: "UTF-8 として読み取れないため検証できない。UTF-8 で保存すること",
    };
  }

  const lines =
    content.length === 0
      ? []
      : content.replace(/(?:\r\n|\n|\r)$/, "").split(/\r\n|\n|\r/);

  const firstLine = lines[0];
  if (firstLine === undefined || trimPreservingBom(firstLine) !== "---") {
    return {
      data: null,
      error:
        "先頭に YAML フロントマター（---）が無いため状態を判別できない。" +
        "ファイル先頭に '---\\nstatus: unverified\\n---' 形式でフロントマターを追加すること",
    };
  }

  let endIdx: number | null = null;
  for (let idx = 1; idx < lines.length; idx += 1) {
    const line = lines[idx];
    if (line !== undefined) {
      const trimmedLine = trimPreservingBom(line);
      if (trimmedLine === "---" || trimmedLine === "...") {
        endIdx = idx;
        break;
      }
    }
  }

  if (endIdx === null) {
    return {
      data: null,
      error:
        "YAML フロントマターの終端（---）が見つからないため状態を検証できない。" +
        "フロントマターを '---' で閉じること",
    };
  }

  const data = new Map<string, string>();
  for (let idx = 1; idx < endIdx; idx += 1) {
    const rawLine = lines[idx] ?? "";
    const stripped = trimPreservingBom(rawLine);
    if (stripped.length === 0 || stripped.startsWith("#")) {
      continue;
    }
    const match = KV_RE.exec(stripped);
    if (!match) {
      return {
        data: null,
        error: `フロントマターの行を解釈できない（${stripped}）。'key: value' 形式で記載すること`,
      };
    }
    const key = match[1] ?? "";
    const rawVal = match[2] ?? "";
    data.set(key, stripYamlScalar(rawVal));
  }

  return { data, error: null };
}

/** 対象が git リポジトリのルートであれば、未追跡かつ .gitignore された相対パスの集合を返す。 */
function collectIgnoredRelPaths(root: string): Set<string> {
  const ignored = new Set<string>();
  try {
    const toplevel = execFileSync("git", ["-C", root, "rev-parse", "--show-toplevel"], {
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
    }).trim();
    if (toplevel.length === 0) {
      return ignored;
    }
    if (fs.realpathSync(toplevel) !== fs.realpathSync(root)) {
      return ignored;
    }
    const out = execFileSync(
      "git",
      [
        "-C",
        root,
        "ls-files",
        "--others",
        "--ignored",
        "--exclude-standard",
        "--directory",
        "-z",
        "--",
        "docs/decisions",
        "docs/operations",
        ".agents/skills",
      ],
      {
        encoding: "utf8",
        stdio: ["ignore", "pipe", "ignore"],
      },
    );
    for (const entry of out.split("\0")) {
      const normalized = entry.replace(/\/+$/, "");
      if (normalized.length > 0) {
        ignored.add(normalized);
      }
    }
  } catch {
    // git 管理外の一時フォルダ等では無視リストを使わず全ファイルを検証する
  }
  return ignored;
}

/** パスがディレクトリとして存在するかを安全に判定する。 */
function isDirectoryPath(targetPath: string): boolean {
  try {
    return fs.statSync(targetPath).isDirectory();
  } catch {
    return false;
  }
}

/** パスが通常ファイルとして存在するかを安全に判定する。 */
function isFilePath(targetPath: string): boolean {
  try {
    return fs.statSync(targetPath).isFile();
  } catch {
    return false;
  }
}

/** 値が許可された検討状態かを判定する。 */
function isAllowedStatus(value: string): boolean {
  return (ALLOWED_STATUSES as readonly string[]).includes(value);
}

/** docs/decisions/ の構成・フォルダ名・README フロントマターを検証する。 */
export function checkDecisions(
  root: string,
  ignoredRelPaths: ReadonlySet<string> = new Set(),
): { readonly errors: string[]; readonly itemCount: number } {
  const errors: string[] = [];
  const decisionsDir = path.join(root, "docs", "decisions");
  if (!isDirectoryPath(decisionsDir)) {
    errors.push(
      "[FAIL] docs/decisions/: ディレクトリが存在しない。" +
        "検討記録の置き場所として docs/decisions/ を作成すること",
    );
    return { errors, itemCount: 0 };
  }

  const entries = fs
    .readdirSync(decisionsDir, { withFileTypes: true })
    .sort((a, b) => compareCodePoints(a.name, b.name));

  let itemCount = 0;
  const allowedStr = ALLOWED_STATUSES.join(" | ");

  for (const entry of entries) {
    const relFromRoot = `docs/decisions/${entry.name}`;
    if (ignoredRelPaths.has(relFromRoot)) {
      continue;
    }

    const entryPath = path.join(decisionsDir, entry.name);
    if (!isDirectoryPath(entryPath)) {
      if (entry.name !== "README.md") {
        errors.push(
          `[FAIL] docs/decisions/${entry.name}: docs/decisions/ の直下に README.md 以外のファイルは置けない（目次のみ許可）。` +
            "項目ごとに docs/decisions/YYYY-MM-DD-<slug>/ フォルダを作り、その中へ移して README.md を配置すること",
        );
      }
      continue;
    }

    itemCount += 1;
    const dirMatch = DECISION_DIR_RE.exec(entry.name);
    const datePart = dirMatch?.[1] ?? "";
    if (!dirMatch || !isValidDate(datePart)) {
      errors.push(
        `[FAIL] docs/decisions/${entry.name}/: フォルダ名が YYYY-MM-DD-<slug>（有効な日付 + 英小文字・数字・ハイフン）ではないため項目を整理できない。` +
          "git で最初に追加した日付を先頭に付けた YYYY-MM-DD-<slug> に改名すること",
      );
    }

    const readmePath = path.join(entryPath, "README.md");
    if (!isFilePath(readmePath)) {
      errors.push(
        `[FAIL] docs/decisions/${entry.name}/README.md: README.md が無いため検討の状態と概要が分からない。` +
          "フロントマター（status: ...）付きの README.md を作成すること",
      );
      continue;
    }

    const parsed = parseFrontmatter(readmePath);
    if (parsed.error !== null) {
      errors.push(`[FAIL] docs/decisions/${entry.name}/README.md: ${parsed.error}`);
      continue;
    }

    const fm = parsed.data;
    const status = fm.get("status") ?? "";
    const supersededBy = fm.get("superseded-by") ?? "";

    if (status.length === 0) {
      errors.push(
        `[FAIL] docs/decisions/${entry.name}/README.md: フロントマターに status が無いため検討状態が判別できない。` +
          `status に ${allowedStr} のいずれかを記載すること`,
      );
      continue;
    }

    if (!isAllowedStatus(status)) {
      errors.push(
        `[FAIL] docs/decisions/${entry.name}/README.md: status の値 '${status}' は決められた値ではない。` +
          `${allowedStr} のいずれかを指定すること`,
      );
      continue;
    }

    if (status === "superseded" && supersededBy.length === 0) {
      errors.push(
        `[FAIL] docs/decisions/${entry.name}/README.md: status が superseded だが superseded-by が無いため後継の記録を辿れない。` +
          "フロントマターに 'superseded-by: <後継のパス>' を追加すること",
      );
    } else if (status !== "superseded" && supersededBy.length > 0) {
      errors.push(
        `[FAIL] docs/decisions/${entry.name}/README.md: status が superseded ではないのに superseded-by が書かれている。` +
          "status を superseded に変更するか、superseded-by を削除すること",
      );
    }
  }

  return { errors, itemCount };
}

/** ディレクトリ配下の .md ファイルを再帰収集する。 */
function collectMarkdownFiles(
  baseDir: string,
  currentDir: string,
  relPrefix: string,
  ignoredRelPaths: ReadonlySet<string>,
  results: { readonly fullPath: string; readonly relPosix: string; readonly fileName: string }[],
): void {
  const entries = fs
    .readdirSync(currentDir, { withFileTypes: true })
    .sort((a, b) => compareCodePoints(a.name, b.name));

  for (const entry of entries) {
    const relPosix = relPrefix.length === 0 ? entry.name : `${relPrefix}/${entry.name}`;
    if (ignoredRelPaths.has(`docs/operations/${relPosix}`)) {
      continue;
    }
    const fullPath = path.join(currentDir, entry.name);
    if (isDirectoryPath(fullPath)) {
      collectMarkdownFiles(baseDir, fullPath, relPosix, ignoredRelPaths, results);
      continue;
    }
    if (isFilePath(fullPath) && entry.name.endsWith(".md")) {
      results.push({ fullPath, relPosix, fileName: entry.name });
    }
  }
}

/** docs/operations/ 配下のファイル名規約を検証する。 */
export function checkOperations(
  root: string,
  ignoredRelPaths: ReadonlySet<string> = new Set(),
): { readonly errors: string[]; readonly opCount: number } {
  const errors: string[] = [];
  const operationsDir = path.join(root, "docs", "operations");
  if (!isDirectoryPath(operationsDir)) {
    errors.push(
      "[FAIL] docs/operations/: ディレクトリが存在しない。" +
        "運用記録の置き場所として docs/operations/ を作成すること",
    );
    return { errors, opCount: 0 };
  }

  const mdFiles: { readonly fullPath: string; readonly relPosix: string; readonly fileName: string }[] = [];
  collectMarkdownFiles(operationsDir, operationsDir, "", ignoredRelPaths, mdFiles);
  mdFiles.sort((a, b) => compareCodePoints(a.relPosix, b.relPosix));

  let opCount = 0;
  for (const file of mdFiles) {
    if (file.fileName === "README.md") {
      continue;
    }
    opCount += 1;
    const opMatch = OPERATION_MD_RE.exec(file.fileName);
    const datePart = opMatch?.[1] ?? "";
    if (!opMatch || !isValidDate(datePart)) {
      errors.push(
        `[FAIL] docs/operations/${file.relPosix}: ファイル名が YYYY-MM-DD-*.md ではないため実施日が判別できない（README.md を除く）。` +
          "作業日の日付を先頭に付けた YYYY-MM-DD-<slug>.md へ改名すること",
      );
    }
  }

  return { errors, opCount };
}

/** リポジトリルート直下のディレクトリ名一覧を収集する。 */
function collectRootTopDirs(root: string): ReadonlySet<string> {
  const dirs = new Set<string>();
  try {
    for (const entry of fs.readdirSync(root, { withFileTypes: true })) {
      if (isDirectoryPath(path.join(root, entry.name))) {
        dirs.add(entry.name);
      }
    }
  } catch {
    // 読み取れない場合は空集合として扱う
  }
  return dirs;
}

/** 文字列から先頭・末尾の記号類を剥がし、パス候補の配列に分解する。 */
function splitRawTokens(content: string): string[] {
  const out: string[] = [];
  const pieces = content.split(/[\s`"'()\[\],;、。（）「」：・|]+/);
  for (const piece of pieces) {
    if (piece.length === 0) {
      continue;
    }
    if (piece.includes("=")) {
      for (const sub of piece.split("=")) {
        if (sub.length > 0) {
          out.push(sub);
        }
      }
    } else {
      out.push(piece);
    }
  }
  return out;
}

/** 単一トークンを nuage-cluster 内の相対パス候補へ正規化する。対象外なら null を返す。 */
function normalizeRepoPathCandidate(
  rawToken: string,
  rootTopDirs: ReadonlySet<string>,
): string | null {
  const trimmed = rawToken.replace(/[.:?!]+$/, "");
  if (trimmed.length === 0) {
    return null;
  }

  // URL・絶対パス・ホーム・親ディレクトリ・シェル変数・オプション・プレースホルダ始まりは対象外
  if (
    trimmed.includes("://") ||
    trimmed.includes("$") ||
    trimmed.startsWith("/") ||
    trimmed.startsWith("~") ||
    trimmed.startsWith("..") ||
    trimmed.startsWith("-") ||
    trimmed.startsWith("<")
  ) {
    return null;
  }

  const hadDotSlash = trimmed.startsWith("./");
  let candidate = hadDotSlash ? trimmed.slice(2) : trimmed;
  if (candidate.length === 0) {
    return null;
  }

  // flake フラグメントや行番号リンク (#...) を落とす
  const hashIdx = candidate.indexOf("#");
  if (hashIdx >= 0) {
    candidate = candidate.slice(0, hashIdx);
    if (candidate.length === 0) {
      return null;
    }
  }

  // 末尾の "/" を落として正規化する
  candidate = candidate.replace(/\/+$/, "");
  if (candidate.length === 0) {
    return null;
  }

  // "/" を含まない場合: ./ 付きか、ルート直下の既知ドットファイル（.sops.yaml 等）のみ対象にする
  if (!candidate.includes("/")) {
    if (hadDotSlash && !candidate.startsWith("<")) {
      return candidate;
    }
    if (KNOWN_ROOT_DOTFILES.has(candidate)) {
      return candidate;
    }
    if (candidate.startsWith(".") && candidate.slice(1).includes(".")) {
      return candidate;
    }
    return null;
  }

  // CIDR・分数（例: 10.20.1.0/24, 1/3）は対象外
  if (CIDR_OR_RATIO_RE.test(candidate)) {
    return null;
  }

  const segments = candidate.split("/");
  if (segments.some((seg) => seg.length === 0)) {
    return null;
  }

  const firstSeg = segments[0] ?? "";
  const lastSeg = segments[segments.length - 1] ?? "";

  // 他リポジトリのパス（k8s/... 等）は対象外
  if (EXTERNAL_REPO_TOP_DIRS.has(firstSeg)) {
    return null;
  }

  // ドメイン・レジストリ始まり（github.com/..., ghcr.io/... 等）は対象外
  const lowerFirst = firstSeg.toLowerCase();
  if (
    !rootTopDirs.has(firstSeg) &&
    DOMAIN_TLDS.some((tld) => lowerFirst.endsWith(tld))
  ) {
    return null;
  }

  // kubectl のリソース指定（deploy/argocd-repo-server 等）は対象外
  if (
    segments.length === 2 &&
    !rootTopDirs.has(firstSeg) &&
    K8S_RESOURCE_KINDS.has(firstSeg)
  ) {
    return null;
  }

  // 既知トップディレクトリ始まり、./ 始まり、ドットディレクトリ始まり、または拡張子付きのみパスとみなす
  const hasExtension = /\.[a-z0-9]{1,8}$/i.test(lastSeg);
  const startsWithKnownRoot = rootTopDirs.has(firstSeg);
  const startsWithDotDir = firstSeg.startsWith(".") && firstSeg.length > 1;
  if (!startsWithKnownRoot && !hadDotSlash && !startsWithDotDir && !hasExtension) {
    return null;
  }

  return candidate;
}

/** SKILL.md 本文から nuage-cluster 内の相対パス候補を重複なく抽出する。 */
export function extractSkillRepoPaths(
  content: string,
  rootTopDirs: ReadonlySet<string> = new Set(),
): string[] {
  const seen = new Set<string>();
  const results: string[] = [];
  for (const raw of splitRawTokens(content)) {
    const normalized = normalizeRepoPathCandidate(raw, rootTopDirs);
    if (normalized !== null && !seen.has(normalized)) {
      seen.add(normalized);
      results.push(normalized);
    }
  }
  return results;
}

/** プレースホルダ（<...> / *）を含むセグメント配列が実在パスに一致するか再帰探索する。 */
function matchSegmentedPath(
  currentDir: string,
  segments: readonly string[],
  index: number,
): boolean {
  const seg = segments[index];
  if (seg === undefined) {
    return true;
  }
  const isLast = index === segments.length - 1;

  if (!PLACEHOLDER_SEGMENT_RE.test(seg)) {
    const nextPath = path.join(currentDir, seg);
    if (isLast) {
      return fs.existsSync(nextPath);
    }
    if (!isDirectoryPath(nextPath)) {
      return false;
    }
    return matchSegmentedPath(nextPath, segments, index + 1);
  }

  // <...> や * を [^/]+ に変換して現在ディレクトリ配下と照合する
  let pattern = "^";
  let cursor = 0;
  const tokenRe = /<[^>]+>|\*/g;
  for (const m of seg.matchAll(tokenRe)) {
    const matchIdx = m.index ?? 0;
    const literal = seg.slice(cursor, matchIdx);
    pattern += literal.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    pattern += "[^/]+";
    cursor = matchIdx + m[0].length;
  }
  pattern += seg.slice(cursor).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  pattern += "$";
  const segRe = new RegExp(pattern);

  let entries: fs.Dirent[];
  try {
    entries = fs.readdirSync(currentDir, { withFileTypes: true });
  } catch {
    return false;
  }

  for (const entry of entries) {
    if (entry.name === ".git" || entry.name === "node_modules" || entry.name === ".terragrunt-cache") {
      continue;
    }
    if (!segRe.test(entry.name)) {
      continue;
    }
    const nextPath = path.join(currentDir, entry.name);
    if (isLast) {
      if (fs.existsSync(nextPath)) {
        return true;
      }
      continue;
    }
    if (isDirectoryPath(nextPath) && matchSegmentedPath(nextPath, segments, index + 1)) {
      return true;
    }
  }
  return false;
}

/** SKILL.md 内のパス候補がリポジトリ内に実在するかを検証する。 */
export function skillPathExists(root: string, relPosix: string): boolean {
  const segments = relPosix.split("/").filter((seg) => seg.length > 0);
  if (segments.length === 0) {
    return false;
  }

  const hasPlaceholder = segments.some((seg) => PLACEHOLDER_SEGMENT_RE.test(seg));
  if (!hasPlaceholder) {
    const fullPath = path.join(root, ...segments);
    if (fs.existsSync(fullPath)) {
      return true;
    }
    // .gitignore 対象のローカル生成物は親ディレクトリが実在すれば許容する
    const lastSeg = segments[segments.length - 1] ?? "";
    if (ALLOWED_IGNORED_GENERATED_BASENAMES.has(lastSeg)) {
      const parentDir =
        segments.length === 1 ? root : path.join(root, ...segments.slice(0, -1));
      return isDirectoryPath(parentDir);
    }
    return false;
  }

  return matchSegmentedPath(root, segments, 0);
}

/** .agents/skills/ 配下の SKILL.md に記載されたパスが実在するかを検証する。 */
export function checkSkills(
  root: string,
  ignoredRelPaths: ReadonlySet<string> = new Set(),
): { readonly errors: string[]; readonly skillCount: number } {
  const errors: string[] = [];
  const skillsDir = path.join(root, ".agents", "skills");
  if (!isDirectoryPath(skillsDir)) {
    errors.push(
      "[FAIL] .agents/skills/: ディレクトリが存在しない。" +
        "スキルの置き場所として .agents/skills/ を作成すること",
    );
    return { errors, skillCount: 0 };
  }

  const rootTopDirs = collectRootTopDirs(root);
  const entries = fs
    .readdirSync(skillsDir, { withFileTypes: true })
    .sort((a, b) => compareCodePoints(a.name, b.name));

  let skillCount = 0;

  for (const entry of entries) {
    const relSkillDir = `.agents/skills/${entry.name}`;
    if (ignoredRelPaths.has(relSkillDir)) {
      continue;
    }
    const skillDirPath = path.join(skillsDir, entry.name);
    if (!isDirectoryPath(skillDirPath)) {
      continue;
    }

    const skillMdRel = `${relSkillDir}/SKILL.md`;
    if (ignoredRelPaths.has(skillMdRel)) {
      continue;
    }
    const skillMdPath = path.join(skillDirPath, "SKILL.md");
    if (!isFilePath(skillMdPath)) {
      continue;
    }

    skillCount += 1;
    const buf = fs.readFileSync(skillMdPath);
    const decoder = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });
    let content: string;
    try {
      content = decoder.decode(buf);
    } catch {
      errors.push(
        `[FAIL] ${skillMdRel}: UTF-8 として読み取れないため検証できない。UTF-8 で保存すること`,
      );
      continue;
    }

    const repoPaths = extractSkillRepoPaths(content, rootTopDirs);
    for (const relPath of repoPaths) {
      if (!skillPathExists(root, relPath)) {
        errors.push(
          `[FAIL] ${skillMdRel}: 記載されたパス '${relPath}' がリポジトリ内に存在しないため、` +
            "エージェントが誤ったファイルやディレクトリを参照する。" +
            "実在するパスへ修正するか、他リポジトリのパスであれば '~/ghq/github.com/k-wa-wa/<repo>/...' または 'k8s/...' 形式で記載すること",
        );
      }
    }
  }

  return { errors, skillCount };
}

/** 指定したリポジトリルートに対してすべての文書検査を実行する。 */
export function runDocsCheck(root: string): CheckResult {
  const resolvedRoot = path.resolve(root);
  const ignoredRelPaths = collectIgnoredRelPaths(resolvedRoot);
  const dec = checkDecisions(resolvedRoot, ignoredRelPaths);
  const op = checkOperations(resolvedRoot, ignoredRelPaths);
  const skills = checkSkills(resolvedRoot, ignoredRelPaths);
  return {
    errors: [...dec.errors, ...op.errors, ...skills.errors],
    itemCount: dec.itemCount,
    opCount: op.opCount,
    skillCount: skills.skillCount,
  };
}
