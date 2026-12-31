# atelier: エージェントと一緒に開発する作業場。
#
# Orca サーバー (orca serve) を常駐させ、スマホや PC の Orca から同じワークスペースに入る。
# 窓口エージェント (claude / agy / codex / opencode) が人間と話し、任された仕事は autopilot5 の
# autopilot-run が裏で完走させる。
#
# nix では変わりにくいもの (ツール・ライブラリ・常駐ユニット) だけを定義する。
# 更新の速い Orca 本体とエージェント CLI は setup.sh が ~/.local に入れる。
{
  config,
  lib,
  agentRules,
  ...
}:

{
  imports = [
    ./agent-runner.nix
    ./ai-metrics.nix
    ./dev-ports.nix
    ./device-farm.nix
    ./devtools.nix
    ./home.nix
    ./home-wifi-route.nix
    ./orca.nix
    ./slack-bots.nix
    ./spire.nix
    ./tasks.nix
  ];

  networking = {
    hostName = "atelier";
    useDHCP = false;

    # LB の CoreDNS は SDN 内のクライアントに *.wpcapp.net を SDN 側 VIP (10.20.1.20) で返す。
    # これにより PR プレビュー (bwproxy-pr-N.wpcapp.net 等) へ到達できる。
    # 8.8.8.8 は LB の DNS 停止時に外部名前解決だけを維持するためのフォールバックで、
    # wpcapp.net を引くと到達不能な 192.168.5.200 が返る。
    nameservers = [
      "10.20.1.20"
      "8.8.8.8"
    ];
  };

  # エージェントは Mac と同じ `ssh <host>` で各ホストに入る。ホスト一覧はリポジトリの .ssh/ssh_config を Include して共有し、
  # 入る先のユーザーは agent (modules/agent-user.nix、権限は Mac の nixos と同じ)、鍵は atelier 用のもの (下の sops.secrets.agent_ed25519) にする。
  # ssh_config は先に得た値が勝つので、Include より前に書いて User・鍵・ProxyJump を上書きする。
  # agent の鍵は転送を禁じている (restrict) ため lb-1 を踏み台にできず、atelier は SDN にも LAN にも直接届くので ProxyJump は使わない。
  programs.ssh.extraConfig = ''
    Host *
        User agent
        IdentityFile ${config.sops.secrets.agent_ed25519.path}
        IdentitiesOnly yes
        ProxyJump none
    Include /home/nixos/ghq/github.com/k-wa-wa/nuage-cluster/.ssh/ssh_config
  '';

  # SSH のホスト鍵は Terraform の cloud-config (terraform/vpc/zone-dev/atelier.tf) が置く。中身は terraform/pve/hosts-secrets/host-keys.yaml の atelier。
  # 公開鍵は .ssh/known_hosts にある。sops-nix の復号は modules/sops.nix により sops-age-key.txt のみを使う。
  services.openssh.hostKeys = [
    {
      path = "/var/lib/nix-provisioning/ssh_host_ed25519_key";
      type = "ed25519";
    }
  ];

  # agent ユーザーで入る鍵。秘密鍵は scripts/gen-atelier-agent-key.sh が作り、atelier 自身のホスト鍵で開く。
  # ssh は nixos ユーザーで動くので、所有者を nixos にする。
  sops.secrets.agent_ed25519 = {
    sopsFile = ./secrets.yaml;
    owner = "nixos";
  };

  # setup.sh が入れる Orca・エージェント CLI と autopilot のスキルが呼ぶコマンドを通す。
  environment.localBinInPath = true;

  # 未ログインの無料枠と lm-server を許可するシステム設定で、NixOS が読み取り専用で配布する。
  # 個人設定は ~/.config/opencode/ に置かれ、システムのポリシーが優先する。
  # カスタムプロバイダにも provider.use と integration.use の両方が評価されるため、双方を許可する。
  environment.etc."opencode/opencode.json".text = builtins.toJSON {
    update = "disable";
    policies = [
      {
        action = "integration.connect";
        resource = "*";
        effect = "deny";
      }
      {
        action = "integration.use";
        resource = "*";
        effect = "deny";
      }
      {
        action = "integration.use";
        resource = "opencode";
        effect = "allow";
      }
      {
        action = "integration.use";
        resource = "lm-server";
        effect = "allow";
      }
      {
        action = "provider.use";
        resource = "*";
        effect = "deny";
      }
      {
        action = "provider.use";
        resource = "opencode";
        effect = "allow";
      }
      {
        action = "provider.use";
        resource = "lm-server";
        effect = "allow";
      }
    ];
    providers = {
      "lm-server" = {
        name = "lm-server (llama.cpp)";
        package = "@ai-sdk/openai-compatible";
        settings = {
          baseURL = "http://192.168.5.222:8080/v1";
          apiKey = "dummy";
          headerTimeout = 600000;
        };
        models = {
          "qwen3.8-27b" = {
            name = "Qwen3.8 27B (lm-server)";
            capabilities = {
              tools = true;
              temperature = true;
              input = [ "text" ];
              output = [ "text" ];
              reasoning = {
                supported = true;
                effort = [
                  "low"
                  "medium"
                  "high"
                ];
              };
            };
            limit = {
              context = 65536;
              output = 16384;
            };
            cost = {
              input = 0;
              output = 0;
              cache = {
                read = 0;
                write = 0;
              };
            };
          };
        };
      };
    };
  };

  # 全エージェント共通のルールとスキルを置き、autopilot-run を入れる。
  programs.autopilot5 = {
    enable = true;
    user = "nixos";
    # 担当 CLI の優先順と段階ごとのモデル。担当・モデルの更新はこのファイルだけで行う。
    models = ./models.yaml;
    # Mac と共通の個人のルール (nix-config の rules.md)。Mac だけのルール (git は人間が扱う) は入れない。
    extraRules = [ agentRules ];
  };

  # GitHub への書き込みはすべて bot (bot-wa-wa) として行う。git は gh 経由で GH_TOKEN を使う。
  # 名前とメールは token から引くため setup.sh が設定する。
  programs.git = {
    enable = true;
    config.credential."https://github.com".helper = "!gh auth git-credential";
  };

  # bot の token (GH_TOKEN) を置く。SOPS では配らず、VM 起動後に手で置く。
  # 万一の流出時の影響が大きいため、bluray-extractor のように cloud-config へは書かない。
  systemd.tmpfiles.rules = [
    "d /var/lib/atelier 0700 nixos users -"
  ];

  system.activationScripts.atelierSetupScript = lib.stringAfter [ "users" ] ''
    install -D -m 0755 -o nixos ${./setup.sh} /home/nixos/setup.sh
  '';
}
