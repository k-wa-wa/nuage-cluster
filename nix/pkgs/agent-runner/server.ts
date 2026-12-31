// AI (agy) を、使い捨ての箱の中で 1 件ずつ動かす。特定のアプリに依存せず、許した SPIFFE ID なら同じ形で呼べる。
//
//   POST /v1/runs   Authorization: Bearer <JWT-SVID>
//   { "instructions"?: string, "prompt": string, "sources"?: string[], "files"?: [{ "path": string, "content": base64 }] }
//   sources は、AI が開いてよい URL を含む文章 (利用者の投稿など)。ここに無い URL は、検索で出たものしか開かない。
//   → 1 行 1 件の JSON (sandbox.ts の Event)。最後は必ず done か error になる。
import { mkdir, readFile, readdir, rm } from "node:fs/promises";
import { createServer, type IncomingMessage } from "node:http";
import { join } from "node:path";
import { egress } from "./egress.ts";
import { Verifier } from "./jwt.ts";
import { run, safePath, type Event, type Request, type Settings, type Tools } from "./sandbox.ts";

export type Config = Omit<Settings, "egressSocket" | "workRoot"> & {
  listen: string;
  port: number;
  runtimeDir: string;
  jwksUrl: string;
  audience: string;
  maxConcurrent: number;
  /** 呼んでよい相手と、1 日に動かせる件数。 */
  clients: Record<string, { runsPerDay: number }>;
};
type Runner = (req: Request, emit: (e: Event) => void, signal: AbortSignal) => Promise<void>;

const MAX_BODY = 20_000_000;
/** 1 つの引数として渡せる長さ (128 KiB) に収める。 */
const MAX_PROMPT = 100_000;

export function parse(raw: string): Request | string {
  let b: any;
  try { b = JSON.parse(raw); } catch { return "JSON ではない"; }
  if (typeof b?.prompt !== "string" || !b.prompt.trim()) return "prompt が要る";
  if (b.instructions !== undefined && typeof b.instructions !== "string") return "instructions は文字列である";
  if (Buffer.byteLength(b.prompt + (b.instructions ?? "")) > MAX_PROMPT) return "prompt が長すぎる";
  const sources = b.sources ?? [];
  if (!Array.isArray(sources) || sources.some((s) => typeof s !== "string")) return "sources は文字列の配列である";
  const files = b.files ?? [];
  if (!Array.isArray(files) || files.length > 300) return "files は 300 件までの配列である";
  for (const f of files) if (typeof f?.path !== "string" || !safePath(f.path) || typeof f.content !== "string") return "files の path か content が正しくない";
  return { instructions: b.instructions, prompt: b.prompt, sources, files };
}

async function readBody(req: IncomingMessage): Promise<string | null> {
  const parts: Buffer[] = [];
  let size = 0;
  for await (const c of req) {
    if ((size += c.length) > MAX_BODY) return null;
    parts.push(c);
  }
  return Buffer.concat(parts).toString();
}

export function createApp(cfg: Pick<Config, "clients" | "maxConcurrent">, verify: (h?: string) => Promise<string | null>, runner: Runner) {
  const used = new Map<string, number[]>();
  let active = 0;
  return createServer(async (req, res) => {
    const fail = (status: number, error: string) => { res.writeHead(status, { "content-type": "application/json", connection: "close" }).end(JSON.stringify({ error })); };
    try {
      if (req.method === "GET" && req.url === "/healthz") return void res.end("ok");
      if (req.method !== "POST" || req.url !== "/v1/runs") return fail(404, "見つからない");
      const who = await verify(req.headers.authorization);
      const client = who && Object.hasOwn(cfg.clients, who) ? cfg.clients[who] : undefined;
      if (!who || !client) return fail(401, "認証できない");
      const body = await readBody(req);
      if (body === null) return fail(413, "大きすぎる");
      const input = parse(body);
      if (typeof input === "string") return fail(400, input);
      const now = Date.now();
      const runs = (used.get(who) ?? []).filter((t) => t > now - 86400_000);
      if (runs.length >= client.runsPerDay) return fail(429, "今日の上限に達した");
      if (active >= cfg.maxConcurrent) return fail(503, "混み合っている");
      used.set(who, [...runs, now]);
      active++;
      const abort = new AbortController();
      res.on("close", () => abort.abort());
      res.writeHead(200, { "content-type": "application/x-ndjson", "cache-control": "no-store" });
      const emit = (e: Event) => { if (!res.writableEnded) res.write(`${JSON.stringify(e)}\n`); };
      let end = "中断";
      try {
        await runner(input, (e) => { if (e.type === "done" || e.type === "error") end = e.type; emit(e); }, abort.signal);
      } catch (e) {
        console.error("[run]", e);
        end = "error";
        emit({ type: "error", error: "実行できなかった" });
      } finally {
        active--;
        res.end();
        console.log(`[run] ${who} ${end} ${Date.now() - now}ms`);
      }
    } catch (e) {
      console.error(e);
      if (!res.headersSent) fail(500, "サーバーでエラーが起きた");
      else res.destroy();
    }
  });
}

if (import.meta.main) {
  const need = (k: string) => process.env[k] || (() => { throw new Error(`環境変数 ${k} が要る`); })();
  const cfg = JSON.parse(await readFile(process.argv[2], "utf8")) as Config;
  if (process.env.CREDENTIALS_DIRECTORY) cfg.tokenFile = join(process.env.CREDENTIALS_DIRECTORY, "agy-token");
  const tools: Tools = {
    bwrap: need("BWRAP"), node: process.execPath, w3m: need("W3M"), glibc: need("GLIBC"), ca: need("CA_BUNDLE"), scripts: import.meta.dirname,
    storePaths: (await readFile(need("STORE_PATHS"), "utf8")).trim().split("\n"),
  };
  const workRoot = join(cfg.runtimeDir, "runs"), egressSocket = join(cfg.runtimeDir, "egress.sock");
  await mkdir(workRoot, { recursive: true });
  // 前回の停止で残ったもの。
  for (const n of await readdir(workRoot)) await rm(join(workRoot, n), { recursive: true, force: true });
  await rm(egressSocket, { force: true });
  await new Promise<void>((ok, ng) => egress().once("error", ng).listen(egressSocket, ok));
  const verifier = new Verifier(cfg.jwksUrl, cfg.audience);
  const settings: Settings = { ...cfg, workRoot, egressSocket };
  createApp(cfg, (h) => verifier.verify(h), (r, emit, signal) => run(tools, settings, r, emit, signal))
    .listen(cfg.port, cfg.listen, () => console.log(`agent-runner: ${cfg.listen}:${cfg.port} モデル ${cfg.model} 呼び出し元 ${Object.keys(cfg.clients).join(", ")}`));
}
