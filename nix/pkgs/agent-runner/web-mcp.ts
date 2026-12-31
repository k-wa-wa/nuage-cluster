// 箱の中で動く、ページを読む道具 (MCP の stdio サーバー)。agy の非対話モードには URL を開く道具が無い。
// 誰が書いたか分からないページの解析も、箱の中で済ませる。
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { createInterface } from "node:readline";
import { KnownUrls } from "./urls.ts";

const CHARS = 12_000;
const MAX_BYTES = 5_000_000;
const W3M = process.env.W3M!;
const known = new KnownUrls();
for (const s of JSON.parse(readFileSync(process.env.SOURCES!, "utf8"))) known.add(s);

const TOOL = {
  name: "read",
  description: "Web ページの本文を読む。開けるのは、投稿された URL と、検索結果に付く URL (一字も変えずに渡す) だけである。URL は 4 つまで一度に渡せる。長いページは from (文字の位置) を付けて続きを読む。",
  inputSchema: {
    type: "object",
    properties: { urls: { type: "array", items: { type: "string" }, minItems: 1, maxItems: 4 }, from: { type: "integer", minimum: 0 } },
    required: ["urls"],
  },
};

function toText(html: Buffer, charset: string): Promise<string> {
  return new Promise((ok, ng) => {
    const p = spawn(W3M, ["-dump", "-T", "text/html", "-I", charset, "-O", "UTF-8", "-cols", "160"], { timeout: 10_000, killSignal: "SIGKILL", stdio: ["pipe", "pipe", "ignore"] });
    const out: Buffer[] = [];
    p.stdout.on("data", (d) => out.push(d));
    p.on("error", ng);
    p.on("close", (code) => (code === 0 ? ok(Buffer.concat(out).toString()) : ng(new Error("本文を取り出せない"))));
    p.stdin.on("error", () => {});
    p.stdin.end(html);
  });
}

async function read(raw: string, from: number): Promise<string> {
  try {
    const url = new URL(raw);
    if (url.protocol === "http:") url.protocol = "https:";
    if (url.protocol !== "https:") throw new Error("開けるのは https の URL だけである");
    if (!known.has(url.href)) throw new Error("開けるのは、投稿された URL と検索結果に付く URL だけである。ほかは検索で調べる");
    const res = await fetch(url, { signal: AbortSignal.timeout(20_000), headers: { "accept-language": "ja,en;q=0.5", "user-agent": "Mozilla/5.0 (compatible; agent-runner)" } });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const type = res.headers.get("content-type") ?? "";
    if (!/html|text|json|xml/.test(type)) throw new Error(`文章のページではない (${type || "種類が不明"})`);
    const parts: Uint8Array[] = [];
    let size = 0;
    for await (const chunk of res.body!) {
      parts.push(chunk);
      if ((size += chunk.length) > MAX_BYTES) break;
    }
    const body = Buffer.concat(parts);
    const charset = /charset=["']?([\w-]+)/i.exec(type)?.[1] ?? /charset=["']?([\w-]+)/i.exec(body.subarray(0, 2048).toString("latin1"))?.[1] ?? "utf-8";
    const text = /html/.test(type) ? (await toText(body, charset)).replace(/[ \t]{3,}/g, "  ").replace(/\n{3,}/g, "\n\n") : body.toString();
    const part = text.slice(from, from + CHARS);
    if (!part.trim()) return `${res.url}\n(本文が無い。JavaScript で表示するページの可能性がある。別のページを探す)`;
    const rest = text.length - from - part.length;
    return `${res.url}\n${part}${rest > 0 ? `\n(続きが ${rest} 文字ある。from=${from + part.length} で読める)` : ""}`;
  } catch (e) {
    const err = e as Error & { cause?: Error };
    return `開けない: ${raw.slice(0, 200)} ${err.message}${err.cause ? ` (${err.cause.message})` : ""}`;
  }
}

async function handle(method: string, params: any): Promise<unknown> {
  if (method === "initialize") return { protocolVersion: params.protocolVersion, capabilities: { tools: {} }, serverInfo: { name: "web", version: "1" } };
  if (method === "tools/list") return { tools: [TOOL] };
  if (method === "ping") return {};
  if (method === "tools/call" && params.name === "read") {
    const { urls, from } = params.arguments ?? {};
    if (!Array.isArray(urls) || !urls.length) throw new Error("urls が要る");
    const pages = await Promise.all(urls.slice(0, 4).map((u) => read(String(u), Number(from) || 0)));
    return { content: [{ type: "text", text: pages.join("\n\n----\n\n") }] };
  }
  throw new Error(`知らない操作: ${method}`);
}

for await (const line of createInterface({ input: process.stdin })) {
  if (!line.trim()) continue;
  const { id, method, params } = JSON.parse(line);
  if (id === undefined) continue;
  const reply = (r: object) => process.stdout.write(`${JSON.stringify({ jsonrpc: "2.0", id, ...r })}\n`);
  void handle(method, params).then((result) => reply({ result }), (e) => reply({ error: { code: -32000, message: e.message } }));
}
