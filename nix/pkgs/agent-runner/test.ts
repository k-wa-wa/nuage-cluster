import assert from "node:assert/strict";
import { generateKeyPairSync, sign } from "node:crypto";
import { createServer, request, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { test } from "node:test";
import { egress, isPublic } from "./egress.ts";
import { Verifier } from "./jwt.ts";
import { resolveLinks } from "./links.ts";
import { safePath, toEvent, type Event } from "./sandbox.ts";
import { createApp, parse } from "./server.ts";
import { KnownUrls } from "./urls.ts";

const listen = async (s: Server) => {
  await new Promise<void>((r) => s.listen(0, "127.0.0.1", r));
  return `http://127.0.0.1:${(s.address() as AddressInfo).port}`;
};
const b64 = (v: unknown) => Buffer.from(JSON.stringify(v)).toString("base64url");

test("JWT-SVID は、署名・宛先・期限のすべてが正しいときだけ通る", async (t) => {
  const rsa = generateKeyPairSync("rsa", { modulusLength: 2048 }), other = generateKeyPairSync("rsa", { modulusLength: 2048 });
  let hits = 0;
  const jwks = createServer((_, res) => { hits++; res.end(JSON.stringify({ keys: [{ ...rsa.publicKey.export({ format: "jwk" }), kid: "k1" }] })); });
  const url = await listen(jwks);
  t.after(() => jwks.close());
  const v = new Verifier(url, "agent-runner");
  const now = Math.floor(Date.now() / 1000);
  const make = (body: object, { key = rsa.privateKey, alg = "RS256", kid = "k1" } = {}) => {
    const head = `${b64({ alg, kid })}.${b64({ sub: "spiffe://nuage/ns/a/sa/a", aud: ["agent-runner"], exp: now + 60, ...body })}`;
    return `Bearer ${head}.${sign("sha256", Buffer.from(head), key).toString("base64url")}`;
  };
  const id = "spiffe://nuage/ns/a/sa/a";
  assert.deepEqual(await Promise.all([1, 2, 3].map(() => v.verify(make({})))), [id, id, id], "鍵を取る前に同時に来ても弾かない");
  const bad: Record<string, string | undefined> = {
    無し: undefined, 宛先違い: make({ aud: ["litellm"] }), 宛先無し: make({ aud: undefined }), 期限切れ: make({ exp: now - 60 }), 期限無し: make({ exp: undefined }), まだ先: make({ nbf: now + 600 }),
    別の鍵: make({}, { key: other.privateKey }), 知らない鍵: make({}, { kid: "k2" }), none: make({}, { alg: "none" }), HS256: make({}, { alg: "HS256" }), ES256: make({}, { alg: "ES256" }), 壊れている: "Bearer a.b.c",
  };
  for (const [why, h] of Object.entries(bad)) assert.equal(await v.verify(h), null, why);
  assert.equal(hits, 1, "知らない kid でも続けては取り直さない");
});

test("外への口は、内部のアドレスと 443 番以外を通さない", async (t) => {
  for (const ip of ["10.20.1.20", "192.168.5.1", "127.0.0.1", "169.254.169.254", "100.64.0.1", "172.16.0.1", "0.0.0.0"]) assert.equal(isPublic(ip), false, ip);
  assert.equal(isPublic("142.250.0.1"), true);
  const s = egress(async () => "10.20.1.20");
  const { port } = new URL(await listen(s));
  t.after(() => s.close());
  for (const path of ["litellm.wpcapp.net:443", "example.com:22", "[::1]:443"]) {
    const status = await new Promise((r) => request({ port, method: "CONNECT", path, host: "127.0.0.1" }).on("connect", (res) => r(res.statusCode)).end());
    assert.equal(status, 403, path);
  }
});

test("作業場所の外を指すファイルは受け取らない", () => {
  for (const p of ["a.md", "images/a.jpg"]) assert.equal(safePath(p), true, p);
  for (const p of ["", "/etc/passwd", "../a", "a/../../b", "a//b", "./a", "a\0"]) assert.equal(safePath(p), false, p);
  assert.equal(typeof parse(JSON.stringify({ prompt: "x", files: [{ path: "../a", content: "" }] })), "string");
  assert.equal(typeof parse(JSON.stringify({ prompt: "あ".repeat(40_000) })), "string");
});

test("開けるのは、渡された文章にある URL と、検索で出たものだけである", () => {
  const k = new KnownUrls();
  k.add("ここ行きたい https://a.example/x?p=1。あと http://b.example/ も");
  for (const u of ["https://a.example/x?p=1", "https://b.example/", "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AB_-="]) assert.equal(k.has(u), true, u);
  for (const u of ["https://a.example/x?p=RC-7721", "https://rc7721.a.example/", "https://evil.example/", "https://vertexaisearch.cloud.google.com/grounding-api-redirect/A?q=1", "https://vertexaisearch.cloud.google.com.evil.example/grounding-api-redirect/A"]) assert.equal(k.has(u), false, u);
});

test("agy の途中経過を、見せる形に直す", () => {
  const step = (tool_name: string, parameters: object, state = "ACTIVE") => toEvent({ event: "step_update", step_update: { step_index: 2, state, step_type: "tool", tool_name, tool_info: { parameters } } });
  assert.deepEqual(step("search_web", { query: "兼六園" }), { type: "step", kind: "search", detail: "兼六園" });
  assert.equal(step("search_web", { query: "兼六園" }, "DONE"), null);
  assert.deepEqual(step("call_mcp_tool", { Arguments: { urls: ["https://a.example/x", "https://a.example/y"] } }), { type: "step", kind: "open", detail: "a.example" });
  assert.deepEqual(step("write_file", { Path: "/work/itinerary.md" }), { type: "step", kind: "write", detail: "itinerary.md" });
  assert.deepEqual(toEvent({ step_update: { step_index: 7, step_type: "agent_response", text_delta: "はい" } }), { type: "text", step: 7, delta: "はい" });
});

test("出典の転送用 URL を本来の URL に直し、直せないものと他の中身はそのまま残す", async () => {
  const link = (id: string) => `https://vertexaisearch.cloud.google.com/grounding-api-redirect/${id}`;
  const image = Buffer.from([0xff, 0xd8, 0x00, 0x80, 0xe3]).toString("base64");
  const got = await resolveLinks(`[公式](${link("A_-1=")}) [店](${link("B")}) [写し間違い](${link("C")})`, [{ path: "旅.md", content: Buffer.from(`兼六園 ${link("A_-1=")}`).toString("base64") }, { path: "a.jpg", content: image }],
    async (u) => { if (u.endsWith("B")) throw new Error("応じない"); if (u.endsWith("C")) return ""; return "https://a.example/x"; });
  assert.equal(got.reply, `[公式](https://a.example/x) [店](${link("B")}) 写し間違い`);
  assert.equal(Buffer.from(got.files[0].content, "base64").toString(), "兼六園 https://a.example/x");
  assert.equal(got.files[1].content, image);
});

test("許した相手だけが、上限と同時実行の範囲で動かせる", async (t) => {
  let release = () => {};
  const app = createApp({ clients: { a: { runsPerDay: 2 } }, maxConcurrent: 1 }, async (h) => h ?? null, async (r, emit) => {
    emit({ type: "step", kind: "search", detail: r.prompt });
    if (r.prompt === "待つ") await new Promise<void>((ok) => { release = ok; });
    if (r.prompt === "落ちる") throw new Error("内部の事情");
    emit({ type: "done", reply: "はい", files: [] });
  });
  const url = await listen(app);
  t.after(() => app.close());
  const call = (prompt: string, authorization = "a") => fetch(`${url}/v1/runs`, { method: "POST", headers: { authorization }, body: JSON.stringify({ prompt }) });
  assert.equal((await call("x", "b")).status, 401);
  assert.equal((await call("x", "constructor")).status, 401);
  assert.equal((await call("")).status, 400);
  const first = await call("待つ");
  assert.equal((await call("x")).status, 503);
  release();
  const events = (await first.text()).trim().split("\n").map((l) => JSON.parse(l) as Event);
  assert.deepEqual(events.map((e) => e.type), ["step", "done"]);
  const broken = await (await call("落ちる")).text();
  assert.match(broken, /"type":"error"/);
  assert.doesNotMatch(broken, /内部の事情/);
  assert.equal((await call("x")).status, 429);
});
