# atelier 上で常駐稼働する Slack 互換 Socket Mode Bot (programs.autopilot5.slackBots) を定義する。
{
  ...
}:

{
  programs.autopilot5.slackBots.nuage-bot = {
    soul = ./slack-bots/nuage-bot/SOUL.md;
    # 特定の CLI に固定せず、models.yaml の roles.impl 順で実行する。
    agent = null;
    level = "high";
    apiBaseUrl = "https://monitoring.wpcapp.net/slack/api/";
    # spiffe-helper が ACL (nixos 読み取り可) で書き出す JWT-SVID を Bot / App トークンとして使う。
    botTokenFile = "/run/monitoring-bot-token/monitoring-pwa.jwt";
    appTokenFile = "/run/monitoring-bot-token/monitoring-pwa.jwt";
    # ランナーがスレッドごとに用意する専用空ディレクトリを使う。
    workdir = null;
    # GH_TOKEN 等を引き継ぐため、atelier 共通の secrets.env を読み込む。
    envFile = "/var/lib/atelier/secrets.env";
  };
}
