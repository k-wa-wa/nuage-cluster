import { createPublicKey, verify, type KeyObject } from "node:crypto";

/** 呼び出し元が示す JWT-SVID を検証し、SPIFFE ID を返す。docs は nuage-workspace の service-auth.md にある。 */
export class Verifier {
  #keys = new Map<string, KeyObject>();
  #fetched = 0;
  #fetching?: Promise<void>;
  #jwksUrl: string;
  #audience: string;
  constructor(jwksUrl: string, audience: string) {
    this.#jwksUrl = jwksUrl;
    this.#audience = audience;
  }

  async #key(kid: string): Promise<KeyObject | undefined> {
    // SPIRE Server の再起動で鍵が替わるので、知らない kid なら取り直す。偽の kid を連打されても 5 秒に 1 回に抑える。
    if (!this.#keys.has(kid)) {
      if (!this.#fetching && Date.now() - this.#fetched > 5000) this.#fetching = this.#fetch().finally(() => { this.#fetching = undefined; });
      await this.#fetching;
    }
    return this.#keys.get(kid);
  }

  async #fetch(): Promise<void> {
    this.#fetched = Date.now();
    const res = await fetch(this.#jwksUrl, { signal: AbortSignal.timeout(5000) });
    if (!res.ok) throw new Error(`JWKS を取れない: HTTP ${res.status}`);
    const { keys } = (await res.json()) as { keys: (JsonWebKey & { kid: string })[] };
    this.#keys = new Map(keys.map((k) => [k.kid, createPublicKey({ key: k as never, format: "jwk" })]));
  }

  /** 正しくなければ null を返す。理由は呼び出し元に見せない。 */
  async verify(header: string | undefined): Promise<string | null> {
    const [h, p, s, extra] = /^Bearer ([\w.-]+)$/.exec(header ?? "")?.[1].split(".") ?? [];
    if (!h || !p || !s || extra !== undefined) return null;
    let head: { alg?: string; kid?: string }, body: { sub?: unknown; aud?: unknown; exp?: unknown; nbf?: unknown };
    try {
      head = JSON.parse(Buffer.from(h, "base64url").toString());
      body = JSON.parse(Buffer.from(p, "base64url").toString());
    } catch {
      return null;
    }
    const kind = { RS256: "rsa", ES256: "ec" }[head.alg ?? ""];
    if (!kind || typeof head.kid !== "string") return null;
    const key = await this.#key(head.kid);
    if (key?.asymmetricKeyType !== kind) return null;
    if (!verify("sha256", Buffer.from(`${h}.${p}`), kind === "ec" ? { key, dsaEncoding: "ieee-p1363" } : key, Buffer.from(s, "base64url"))) return null;
    const now = Date.now() / 1000;
    if (typeof body.exp !== "number" || body.exp < now - 30) return null;
    if (body.nbf !== undefined && !(Number(body.nbf) <= now + 30)) return null;
    if (![body.aud].flat().includes(this.#audience)) return null;
    return typeof body.sub === "string" ? body.sub : null;
  }
}
