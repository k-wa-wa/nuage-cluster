import { lookup } from "node:dns/promises";
import { createServer, type Server } from "node:http";
import { BlockList, connect, type Socket } from "node:net";

const inside = new BlockList();
for (const [ip, bits] of [["0.0.0.0", 8], ["10.0.0.0", 8], ["100.64.0.0", 10], ["127.0.0.0", 8], ["169.254.0.0", 16], ["172.16.0.0", 12], ["192.0.0.0", 24], ["192.168.0.0", 16], ["198.18.0.0", 15], ["224.0.0.0", 3]] as const) inside.addSubnet(ip, bits);

export const isPublic = (ip: string): boolean => !inside.check(ip);

/**
 * 箱の中から外へ出る唯一の口。公開インターネットの HTTPS だけを通し、LAN・クラスタ・atelier 自身には届かせない。
 * 名前を引いた結果の IP を調べ、その IP へつなぐので、後から名前の指す先を替えられても抜けられない。
 */
export function egress(resolve = async (host: string) => (await lookup(host, { family: 4 })).address): Server {
  const server = createServer((_, res) => { res.writeHead(405).end(); });
  server.on("connect", async (req, client: Socket, head) => {
    client.on("error", () => client.destroy());
    const refuse = (why: string) => {
      console.warn(`[egress] ${req.url} を拒否: ${why}`);
      client.end("HTTP/1.1 403 Forbidden\r\n\r\n");
    };
    const m = /^([a-z0-9.-]+):443$/i.exec(req.url ?? "");
    if (!m) return refuse("公開サイトの 443 番だけを許している");
    let ip: string;
    try {
      ip = await resolve(m[1]);
    } catch {
      return refuse("名前を引けない");
    }
    if (!isPublic(ip)) return refuse(`内部のアドレス ${ip}`);
    const up = connect(443, ip, () => {
      client.write("HTTP/1.1 200 Connection Established\r\n\r\n");
      up.write(head);
      up.pipe(client).pipe(up);
    });
    up.on("error", () => client.destroy());
    up.on("close", () => client.destroy());
    client.on("close", () => up.destroy());
  });
  return server;
}
