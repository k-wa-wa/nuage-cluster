/** 検索が返す、Google の転送用 URL。中身は Google が決めるので、手元の内容を載せて外へ送る手段にならない。 */
const SEARCH = /^https:\/\/vertexaisearch\.cloud\.google\.com\/grounding-api-redirect\/[\w=-]+$/;

/**
 * 開いてよい URL。読んだページに仕込まれた指示で、手元の内容を載せた URL を開かされないよう、
 * 呼び出し元が渡した文章にある URL と、検索で出たものだけに絞る。
 */
export class KnownUrls {
  #keys = new Set<string>();
  add(text: string): void {
    // URL の終わりは文章からは決めきれない（空白なしで文が続く、パスに日本語が入る、括弧で囲まれる）。
    // そこで切り方の候補をすべて載せる。どの候補も、渡された文章にある文字だけでできている。
    const starts = [...text.matchAll(/https?:\/\//gi)].map((m) => m.index);
    for (const s of starts) {
      const raw = /^[^\s<>"]+/.exec(text.slice(s, s + 2000))![0];
      const nested = raw.slice(8).search(/https?:\/\//i);
      for (const u of nested < 0 ? [raw] : [raw, raw.slice(0, nested + 8)]) {
        for (const v of [u, u.replace(/[^\x21-\x7e].*$/, ""), u.replace(/[（）「」『』【】、。，．・].*$/, "")]) {
          for (const w of [v, v.replace(/[)\]},.!?'*;:]+$/, "")]) {
            const k = key(w);
            if (k) this.#keys.add(k);
          }
        }
      }
    }
  }
  has = (url: string): boolean => SEARCH.test(url) || this.#keys.has(key(url) ?? "");
}

function key(raw: string): string | null {
  const u = URL.parse(raw);
  return u?.host ? `${u.host}${u.pathname}${u.search}` : null;
}
