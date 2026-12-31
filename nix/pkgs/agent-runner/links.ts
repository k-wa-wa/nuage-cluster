import type { File } from "./sandbox.ts";

const REDIRECT = /https:\/\/vertexaisearch\.cloud\.google\.com\/grounding-api-redirect\/[\w=-]+/g;

/** 転送先を 1 段だけ聞く。転送先そのものは開かない。 */
async function target(url: string): Promise<string | null> {
  const res = await fetch(url, { method: "HEAD", redirect: "manual", signal: AbortSignal.timeout(8000) });
  const to = URL.parse(res.headers.get("location") ?? "");
  // Markdown のリンクの途中で切れないよう、括弧も書き換える。
  return to && /^https?:$/.test(to.protocol) ? to.href.replace(/[()]/g, (c) => (c === "(" ? "%28" : "%29")) : null;
}

/**
 * agy の検索は、出典を Google の転送用 URL で返す。長いうえ、いつまで開けるか分からないので、本来の URL に直す。
 * 直せなかったものはそのまま残す。
 */
export async function resolveLinks(reply: string, files: File[], ask = target): Promise<{ reply: string; files: File[] }> {
  // URL は ASCII なので、latin1 で扱えば文字の途中を壊さず、画像などもそのまま戻せる。
  const bodies = files.map((f) => Buffer.from(f.content, "base64").toString("latin1"));
  const found = new Set([reply, ...bodies].flatMap((s) => s.match(REDIRECT) ?? []));
  const map = new Map(await Promise.all([...found].slice(0, 200).map(async (u) => [u, (await ask(u).catch(() => null)) ?? u] as const)));
  const fix = (s: string) => s.replace(REDIRECT, (u) => map.get(u) ?? u);
  return { reply: fix(reply), files: files.map((f, i) => ({ path: f.path, content: Buffer.from(fix(bodies[i]), "latin1").toString("base64") })) };
}
