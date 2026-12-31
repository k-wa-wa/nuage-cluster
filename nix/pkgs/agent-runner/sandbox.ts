import { spawn } from "node:child_process";
import { lstat, mkdir, mkdtemp, readdir, readFile, rm, writeFile } from "node:fs/promises";
import { basename, dirname, join } from "node:path";
import { createInterface } from "node:readline";
import { resolveLinks } from "./links.ts";

/** 箱の中から見えるもの。Nix のパッケージが、必要な部品のパスを環境変数で渡す。 */
export type Tools = { bwrap: string; node: string; w3m: string; glibc: string; ca: string; scripts: string; storePaths: string[] };
export type Settings = { agy: string; tokenFile: string; model: string; timeoutSec: number; workRoot: string; egressSocket: string };
export type File = { path: string; content: string };
export type Request = { instructions?: string; prompt: string; sources: string[]; files: File[] };
export type Event =
  | { type: "step"; kind: "search" | "open" | "read" | "write"; detail: string }
  | { type: "text"; step: number; delta: string }
  | { type: "done"; reply: string; files: File[] }
  | { type: "error"; error: string };

const HOME = "/home/agent";
const TOKEN = ".gemini/antigravity-cli/antigravity-oauth-token";
const MAX_FILES = 300;
const MAX_OUT = 20_000_000;
// agy はまれに何も出さないまま止まる。動いているときの途切れは、測った範囲で最長 23 秒だった。
const STALL_MS = 60_000;

/** 作業場所の中だけを指す、素直な相対パスか。 */
export const safePath = (p: string): boolean =>
  p.length > 0 && p.length < 300 && !p.startsWith("/") && !/[\0\\]/.test(p) && p.split("/").every((s) => s !== "" && s !== "." && s !== "..");

export const permissions = {
  // シェルは渡さない。箱の中にも agy 自身のログイン情報はあるので、作業場所の外は読ませも書かせもしない。
  // フォルダを書くと、その下すべてに効く (`/**` を付けると効かない)。
  deny: ["command(*)", `read_file(${HOME})`, `write_file(${HOME})`, "read_file(/proc)", "read_file(/run)"],
  allow: ["write_file(/work)", "mcp(web/read)"],
};

export function bwrapArgs(t: Tools, s: Settings, run: string): string[] {
  const ro = (from: string, to = from) => ["--ro-bind", from, to];
  return [
    "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent", "--new-session", "--clearenv",
    "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", HOME,
    ...t.storePaths.flatMap((p) => ro(p)),
    "--symlink", `${t.glibc}/lib/ld-linux-x86-64.so.2`, "/lib64/ld-linux-x86-64.so.2",
    ...ro(t.ca, "/etc/ssl/certs/ca-certificates.crt"),
    ...ro(s.agy, "/opt/agy"),
    ...ro(s.egressSocket, "/run/egress.sock"),
    ...ro(join(run, "sources.json"), "/run/sources.json"),
    ...ro(join(run, "settings.json"), `${HOME}/.gemini/antigravity-cli/settings.json`),
    ...ro(join(run, "mcp.json"), `${HOME}/.gemini/config/mcp_config.json`),
    ...ro(s.tokenFile, `${HOME}/${TOKEN}`),
    "--bind", join(run, "work"), "/work", "--chdir", "/work",
    ...Object.entries({
      HOME, PATH: "/opt", LANG: "C.UTF-8", TZ: "Asia/Tokyo", SSL_CERT_FILE: "/etc/ssl/certs/ca-certificates.crt",
      HTTPS_PROXY: "http://127.0.0.1:3128", HTTP_PROXY: "http://127.0.0.1:3128",
    }).flatMap(([k, v]) => ["--setenv", k, v]),
    "--", t.node, `${t.scripts}/init.ts`, "/run/egress.sock", "/opt/agy",
  ];
}

/** agy の stream-json の 1 行を、呼び出し元に見せる出来事に直す。見せるものが無ければ null を返す。 */
export function toEvent(e: any): Event | null {
  const s = e.step_update;
  if (!s) return null;
  if (s.text_delta) return { type: "text", step: s.step_index, delta: s.text_delta };
  if (s.step_type !== "tool" || s.state !== "ACTIVE") return null;
  const p = s.tool_info?.parameters ?? {};
  const file = basename(String(p.Path ?? p.TargetFile ?? ""));
  if (s.tool_name === "search_web") return { type: "step", kind: "search", detail: String(p.query ?? "") };
  if (s.tool_name === "call_mcp_tool" || String(s.tool_name).startsWith("mcp")) {
    const hosts = [...JSON.stringify(p).matchAll(/https?:\/\/([a-z0-9.-]+)/gi)].map((m) => m[1]);
    return hosts.length ? { type: "step", kind: "open", detail: [...new Set(hosts)].join("、") } : null;
  }
  if (["write_file", "edit_file", "sed_file", "multi_replace_file_content"].includes(s.tool_name)) return { type: "step", kind: "write", detail: file };
  // 道具の説明など、作業場所の外を読むのは agy の内部の都合である。
  if (s.tool_name === "read_file" && String(p.Path).startsWith("/work/")) return { type: "step", kind: "read", detail: file };
  return null;
}

async function collect(root: string): Promise<File[]> {
  const out: File[] = [];
  let size = 0;
  const walk = async (dir: string): Promise<void> => {
    for (const name of (await readdir(join(root, dir))).sort()) {
      const path = join(dir, name);
      // シンボリックリンクを辿ると、箱の外のファイルを読んで返してしまう。
      const st = await lstat(join(root, path));
      if (st.isDirectory()) { await walk(path); continue; }
      if (!st.isFile()) continue;
      if (out.length >= MAX_FILES || (size += st.size) > MAX_OUT) throw new Error("できたファイルが多すぎるか大きすぎる");
      out.push({ path, content: (await readFile(join(root, path))).toString("base64") });
    }
  };
  await walk("");
  return out;
}

export async function run(t: Tools, s: Settings, req: Request, emit: (e: Event) => void, signal: AbortSignal): Promise<void> {
  const dir = await mkdtemp(join(s.workRoot, "run-"));
  try {
    const work = join(dir, "work");
    await mkdir(work);
    for (const f of req.files) {
      await mkdir(dirname(join(work, f.path)), { recursive: true });
      await writeFile(join(work, f.path), Buffer.from(f.content, "base64"));
    }
    await writeFile(join(dir, "settings.json"), JSON.stringify({ permissions }));
    await writeFile(join(dir, "sources.json"), JSON.stringify(req.sources));
    await writeFile(join(dir, "mcp.json"), JSON.stringify({
      mcpServers: { web: { command: t.node, args: [`${t.scripts}/web-mcp.ts`], env: { W3M: t.w3m, SOURCES: "/run/sources.json", NODE_USE_ENV_PROXY: "1", HTTPS_PROXY: "http://127.0.0.1:3128", SSL_CERT_FILE: "/etc/ssl/certs/ca-certificates.crt", NODE_EXTRA_CA_CERTS: "/etc/ssl/certs/ca-certificates.crt" } } },
    }));
    const prompt = [req.instructions, req.prompt].filter(Boolean).join("\n\n----\n\n");
    const child = spawn(t.bwrap, [...bwrapArgs(t, s, dir), "-p", prompt, "--model", s.model, "--output-format", "stream-json", "--print-timeout", `${s.timeoutSec}s`],
      { stdio: ["ignore", "pipe", "pipe"], env: {} });
    const kill = () => child.kill("SIGKILL");
    // agy 自身の時間切れが効かないときの備え。
    const timer = setTimeout(kill, (s.timeoutSec + 15) * 1000);
    let stalled = false;
    const stall = setTimeout(() => { stalled = true; kill(); }, STALL_MS);
    signal.addEventListener("abort", kill);
    if (signal.aborted) kill();
    let stderr = "";
    child.stderr.on("data", (d) => { stderr = (stderr + d).slice(-2000); });
    const closed = new Promise<void>((ok, ng) => { child.on("close", () => ok()); child.on("error", ng); });
    closed.catch(() => {});
    let result: { status?: string; response?: string; error?: string } | undefined;
    for await (const line of createInterface({ input: child.stdout })) {
      stall.refresh();
      let e: any;
      try { e = JSON.parse(line); } catch { continue; }
      if (e.event === "result") result = e.result;
      const ev = toEvent(e);
      if (ev) emit(ev);
    }
    await closed.finally(() => { clearTimeout(timer); clearTimeout(stall); signal.removeEventListener("abort", kill); });
    if (signal.aborted) return;
    if (result?.status !== "SUCCESS" || !result.response?.trim()) {
      const error = result?.error ?? (stalled ? `agy が ${STALL_MS / 1000} 秒間なにも出さずに止まった` : "agy が結果を返さずに終わった");
      console.error(`[run] 失敗: ${error} ${stderr}`);
      return emit({ type: "error", error });
    }
    emit({ type: "done", ...(await resolveLinks(result.response, await collect(work))) });
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
}
