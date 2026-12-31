// 箱の中で最初に動く。中には自分だけの loopback しか無いので、外への口 (unix ソケット) を HTTP プロキシとして見せてから本体を起動する。
import { spawn } from "node:child_process";
import { connect, createServer } from "node:net";

const [sock, cmd, ...args] = process.argv.slice(2);
const bridge = createServer((c) => {
  const up = connect(sock);
  c.on("error", () => up.destroy());
  up.on("error", () => c.destroy());
  c.pipe(up).pipe(c);
});
bridge.listen(3128, "127.0.0.1", () => {
  spawn(cmd, args, { stdio: "inherit" })
    .on("error", (e) => { console.error(e.message); process.exit(127); })
    .on("exit", (code) => process.exit(code ?? 1));
});
