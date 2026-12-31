{
  inputs = {
    nixpkgs.url = "github:nixos/nixpkgs/nixos-26.05";
    nixos-generators = {
      url = "github:nix-community/nixos-generators";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # lm-server の llama.cpp 用。新しいモデルアーキテクチャへの追従のため unstable を別途ピン留めする。
    nixpkgs-llama-cpp.url = "github:nixos/nixpkgs/nixos-unstable";

    sops-nix = {
      url = "github:Mic92/sops-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # autopilot5 (Orca の窓口エージェントから任された仕事を裏で完走させる autopilot-run と、
    # 全エージェント共通のルール・スキル) を提供する。atelier で使用する。
    autopilot5 = {
      url = "github:k-wa-wa/nuage-autopilot5";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # atelier の nixos ユーザーの環境 (シェル・エディタ・git の設定など) と、エージェントに渡す個人の共通ルールは、
    # Mac と共通の nix-config から読み込む。
    # nix-config を更新したら `nix flake update nix-config --flake ./nix` で取り込む。
    home-manager = {
      url = "github:nix-community/home-manager/release-26.05";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    nix-config = {
      url = "github:k-wa-wa/nix-config";
      inputs.nixpkgs.follows = "nixpkgs";
      inputs.home-manager.follows = "home-manager";
    };

    # メインフレーム (mainframe) で動かす業務アプリ。各リポジトリが MVS に書き込む資材
    # (members/ schedule datasets.json) を出力し、mvs-config が書き込む。
    # アプリを更新したら `nix flake update nuage-usage-ledger --flake ./nix` で取り込む。
    nuage-usage-ledger = {
      url = "github:k-wa-wa/nuage-usage-ledger";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # 3270 端末の画面を案内付きで操作する TUI (汎用のツール)。mainframe ホストでは、基盤と業務アプリの辞書を
    # 足して `ci3270` として入れる (hosts/mainframe/terminal.nix)。
    # 更新したら `nix flake update cicerone3270 --flake ./nix` で取り込む。
    cicerone3270 = {
      url = "github:k-wa-wa/cicerone3270";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # 実機予約・中継システム (nuage-device-farm)。
    # egress-gateway の中継役 (relay) と policy.yaml、atelier の dfarm を提供する。
    # 更新したら `nix flake update nuage-device-farm --flake ./nix` で取り込む。
    nuage-device-farm = {
      url = "github:k-wa-wa/nuage-device-farm";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # vertfx の Pi ログイン鍵 (secrets/pi-login-key.yaml、キー pi_debug_ssh_key) を
    # atelier で再暗号化せずに sops-nix 経由で復号・配置するため flake = false で参照する。
    vertfx = {
      url = "github:k-wa-wa/vertfx";
      flake = false;
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      nixos-generators,
      nixpkgs-llama-cpp,
      sops-nix,
      autopilot5,
      home-manager,
      nix-config,
      nuage-usage-ledger,
      cicerone3270,
      nuage-device-farm,
      vertfx,
      ...
    }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-darwin"
      ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f system);

      mkBaseLxc = nixos-generators.nixosGenerate {
        system = "x86_64-linux";
        format = "proxmox-lxc";
        modules = [
          ./hosts/base-lxc/configuration.nix
        ];
      };

      mkBaseVm = nixos-generators.nixosGenerate {
        system = "x86_64-linux";
        format = "qcow-efi";
        modules = [
          ./hosts/base-vm/configuration.nix
        ];
      };
    in
    {
      nixosConfigurations = {
        base-vm = nixpkgs.lib.nixosSystem {
          system = "x86_64-linux";
          modules = [
            ./hosts/base-vm/configuration.nix
          ];
        };

        # エージェントと一緒に開発する作業場 (Orca サーバー + autopilot5)。
        # base-vm イメージから起動し、cloud-init のホスト名をもとに nixos-bootstrap が本構成を自動適用する。
        atelier = nixpkgs.lib.nixosSystem {
          system = "x86_64-linux";
          specialArgs = {
            homeModule = nix-config.homeModules.atelier;
            # 個人の共通ルール (日本語・失敗を隠さない など)。autopilot5 の共通ルールの後ろに足す。
            agentRules = nix-config.lib.agentRules;
            nuageDeviceFarm = nuage-device-farm;
            inherit vertfx;
          };
          modules = [
            autopilot5.nixosModules.autopilot5
            home-manager.nixosModules.home-manager
            sops-nix.nixosModules.sops
            ./modules/sops.nix
            ./hosts/base-vm/configuration.nix
            ./modules/common.nix
            ./hosts/atelier/configuration.nix
            {
              networking.hostName = "atelier";
            }
          ];
        };

        lb-1 = nixpkgs.lib.nixosSystem {
          system = "x86_64-linux";
          specialArgs = {
            autoUpgradeSchedule = {
              dates = "03:30";
            };
          };
          modules = [
            ./hosts/base-lxc/configuration.nix
            ./modules/common.nix
            ./hosts/loadbalancer/configuration.nix
            sops-nix.nixosModules.sops
            ./modules/sops.nix
            {
              networking.hostName = "lb-1";
            }
          ];
        };

        lb-2 = nixpkgs.lib.nixosSystem {
          system = "x86_64-linux";
          specialArgs = {
            autoUpgradeSchedule = {
              dates = "03:40";
            };
          };
          modules = [
            ./hosts/base-lxc/configuration.nix
            ./modules/common.nix
            ./hosts/loadbalancer/configuration.nix
            sops-nix.nixosModules.sops
            ./modules/sops.nix
            {
              networking.hostName = "lb-2";
            }
          ];
        };

        lb-3 = nixpkgs.lib.nixosSystem {
          system = "x86_64-linux";
          specialArgs = {
            autoUpgradeSchedule = {
              dates = "03:50";
            };
          };
          modules = [
            ./hosts/base-lxc/configuration.nix
            ./modules/common.nix
            ./hosts/loadbalancer/configuration.nix
            sops-nix.nixosModules.sops
            ./modules/sops.nix
            {
              networking.hostName = "lb-3";
            }
          ];
        };

        pg-cluster-1 = nixpkgs.lib.nixosSystem {
          system = "x86_64-linux";
          specialArgs = {
            autoUpgradeSchedule = {
              dates = "03:00";
            };
          };
          modules = [
            ./hosts/base-lxc/configuration.nix
            ./modules/common.nix
            ./hosts/postgres-cluster/configuration.nix
            sops-nix.nixosModules.sops
            ./modules/sops.nix
            {
              networking.hostName = "pg-cluster-1";
            }
          ];
        };

        pg-cluster-2 = nixpkgs.lib.nixosSystem {
          system = "x86_64-linux";
          specialArgs = {
            autoUpgradeSchedule = {
              dates = "03:10";
            };
          };
          modules = [
            ./hosts/base-lxc/configuration.nix
            ./modules/common.nix
            ./hosts/postgres-cluster/configuration.nix
            sops-nix.nixosModules.sops
            ./modules/sops.nix
            {
              networking.hostName = "pg-cluster-2";
            }
          ];
        };

        pg-cluster-3 = nixpkgs.lib.nixosSystem {
          system = "x86_64-linux";
          specialArgs = {
            autoUpgradeSchedule = {
              dates = "03:20";
            };
          };
          modules = [
            ./hosts/base-lxc/configuration.nix
            ./modules/common.nix
            ./hosts/postgres-cluster/configuration.nix
            sops-nix.nixosModules.sops
            ./modules/sops.nix
            {
              networking.hostName = "pg-cluster-3";
            }
          ];
        };

        egress-gateway = nixpkgs.lib.nixosSystem {
          system = "x86_64-linux";
          specialArgs = {
            nuageDeviceFarm = nuage-device-farm;
          };
          modules = [
            ./hosts/base-lxc/configuration.nix
            ./modules/common.nix
            ./hosts/egress-gateway/configuration.nix
            {
              networking.hostName = "egress-gateway";
            }
          ];
        };

        chaos-monitor = nixpkgs.lib.nixosSystem {
          system = "x86_64-linux";
          modules = [
            ./hosts/base-lxc/configuration.nix
            ./modules/common.nix
            ./hosts/chaos-monitor/configuration.nix
            {
              networking.hostName = "chaos-monitor";
            }
          ];
        };

        # MVS 3.8j (MVS/CE) を Hercules 上で常駐させるメインフレーム。
        # autoUpgrade で hercules.service が変わると MVS が再起動 (停止 → IPL) されるため、
        # バッチジョブはこの時刻を避けて組む。
        mainframe = nixpkgs.lib.nixosSystem {
          system = "x86_64-linux";
          specialArgs = {
            autoUpgradeSchedule = {
              dates = "04:50";
            };
            # MVS に載せる業務アプリ (mvs-config.nix が書き込む)
            mainframeApps = [
              nuage-usage-ledger.packages.x86_64-linux.default
            ];
            mainframeJobMetrics = nuage-usage-ledger.packages.x86_64-linux.mainframe-job-metrics;
            cicerone3270 = cicerone3270.packages.x86_64-linux.default;
          };
          modules = [
            ./hosts/base-lxc/configuration.nix
            ./modules/common.nix
            ./hosts/mainframe/configuration.nix
            sops-nix.nixosModules.sops
            ./modules/sops.nix
            {
              networking.hostName = "mainframe";
            }
          ];
        };

        lm-server = nixpkgs.lib.nixosSystem {
          system = "x86_64-linux";
          specialArgs = {
            llamaCppPkgs = nixpkgs-llama-cpp.legacyPackages.x86_64-linux;
          };
          modules = [
            ./hosts/base-vm/configuration.nix
            ./modules/common.nix
            ./hosts/lm-server/configuration.nix
            {
              networking.hostName = "lm-server";
            }
          ];
        };

        # 自動更新は raft の quorum を保つため、10 分ずつずらす
        swfs-cluster-1 = nixpkgs.lib.nixosSystem {
          system = "x86_64-linux";
          specialArgs = {
            autoUpgradeSchedule = {
              dates = "04:20";
            };
          };
          modules = [
            ./hosts/base-lxc/configuration.nix
            ./modules/common.nix
            ./hosts/swfs-cluster/configuration.nix
            sops-nix.nixosModules.sops
            ./modules/sops.nix
            {
              networking.hostName = "swfs-cluster-1";
            }
          ];
        };

        swfs-cluster-2 = nixpkgs.lib.nixosSystem {
          system = "x86_64-linux";
          specialArgs = {
            autoUpgradeSchedule = {
              dates = "04:30";
            };
          };
          modules = [
            ./hosts/base-lxc/configuration.nix
            ./modules/common.nix
            ./hosts/swfs-cluster/configuration.nix
            sops-nix.nixosModules.sops
            ./modules/sops.nix
            {
              networking.hostName = "swfs-cluster-2";
            }
          ];
        };

        swfs-cluster-3 = nixpkgs.lib.nixosSystem {
          system = "x86_64-linux";
          specialArgs = {
            autoUpgradeSchedule = {
              dates = "04:40";
            };
          };
          modules = [
            ./hosts/base-lxc/configuration.nix
            ./modules/common.nix
            ./hosts/swfs-cluster/configuration.nix
            sops-nix.nixosModules.sops
            ./modules/sops.nix
            {
              networking.hostName = "swfs-cluster-3";
            }
          ];
        };

        bluray-extractor = nixpkgs.lib.nixosSystem {
          system = "x86_64-linux";
          modules = [
            ./hosts/base-vm/configuration.nix
            ./modules/common.nix
            ./hosts/bluray-extractor/configuration.nix
            sops-nix.nixosModules.sops
            ./modules/sops.nix
            {
              networking.hostName = "bluray-extractor";
            }
          ];
        };
      };

      packages = forAllSystems (system: {
        base-lxc = mkBaseLxc;
        base-vm = mkBaseVm;
        spiffe-helper = nixpkgs.legacyPackages.${system}.callPackage ./pkgs/spiffe-helper { };
        ai-agent-metrics = nixpkgs.legacyPackages.${system}.callPackage ./pkgs/ai-agent-metrics { };
        agent-runner = nixpkgs.legacyPackages.${system}.callPackage ./pkgs/agent-runner { };
      });

      checks.x86_64-linux =
        let
          pkgs = nixpkgs.legacyPackages.x86_64-linux;
          lib = nixpkgs.lib;
          atelierDefault = self.nixosConfigurations.atelier;
          hasUpstreamCa = builtins.pathExists ./modules/spire-upstream-ca.crt;
          atelierWithTrustBundle = atelierDefault.extendModules {
            modules = [
              {
                services.nuage.spireAgent.trustBundlePath = "/etc/spire/upstream-ca.crt";
              }
            ];
          };
          atelierPreview = atelierDefault.extendModules {
            modules = [
              {
                nuage.atelier.spire.previewPrNumber = 42;
              }
            ];
          };
          atelierTestDefault = atelierDefault.extendModules {
            modules = [
              {
                services.nuage.spiffeHelpers.monitoring-bot-token.outputDir = lib.mkForce "/tmp/spiffe-helper-test";
              }
            ];
          };
          atelierTestPreview = atelierTestDefault.extendModules {
            modules = [
              {
                nuage.atelier.spire.previewPrNumber = 42;
              }
            ];
          };
          execAgent = atelierDefault.config.systemd.services.spire-agent.serviceConfig.ExecStart;
          execAgentWithTrustBundle =
            atelierWithTrustBundle.config.systemd.services.spire-agent.serviceConfig.ExecStart;
          execPreview =
            atelierPreview.config.systemd.services.spiffe-helper-monitoring-bot-token.serviceConfig.ExecStart;
          tmpfilesRules = lib.concatStringsSep "\n" atelierDefault.config.systemd.tmpfiles.rules;
          nixosGroups = atelierDefault.config.users.users.nixos.extraGroups;
          prepDefault =
            atelierTestDefault.config.systemd.services.spiffe-helper-monitoring-bot-token.serviceConfig.ExecStartPre;
          prepPreview =
            atelierTestPreview.config.systemd.services.spiffe-helper-monitoring-bot-token.serviceConfig.ExecStartPre;
          execDeviceFarm =
            atelierDefault.config.systemd.services.spiffe-helper-device-farm-token.serviceConfig.ExecStart;
          atelierDeviceFarmTest = atelierDefault.extendModules {
            modules = [
              {
                services.nuage.spiffeHelpers.device-farm-token.outputDir =
                  lib.mkForce "/tmp/spiffe-helper-device-farm-test";
              }
            ];
          };
          prepDeviceFarm =
            atelierDeviceFarmTest.config.systemd.services.spiffe-helper-device-farm-token.serviceConfig.ExecStartPre;
          deviceFarmEnv = atelierDefault.config.environment.variables;
          deviceFarmUserExtra = atelierDefault.config.systemd.user.extraConfig;
          orcaServeEnv = atelierDefault.config.systemd.user.services.orca-serve.environment;
          atelierSystemPkgs = map (
            p: p.pname or (p.name or "")
          ) atelierDefault.config.environment.systemPackages;
          piDebugSecret = atelierDefault.config.sops.secrets.pi_debug_ssh_key;
          monitoringHelper = atelierDefault.config.services.nuage.spiffeHelpers.monitoring-bot-token;
          deviceFarmHelper = atelierDefault.config.services.nuage.spiffeHelpers.device-farm-token;
          egressGw = self.nixosConfigurations.egress-gateway;
          relaySvc = egressGw.config.systemd.services.device-farm-relay;
          relayEnv = relaySvc.environment;
          relayUnitCfg = relaySvc.unitConfig;
          relaySvcCfg = relaySvc.serviceConfig;
          egressFwExtra = egressGw.config.networking.firewall.extraCommands;
          egressRouteDropIn =
            egressGw.config.environment.etc."systemd/network/eth2.network.d/10-home-wifi-route.conf".text;
          egressHaproxy = egressGw.config.services.haproxy;
          egressNameservers = egressGw.config.networking.nameservers;
          egressRouteScript = egressGw.config.systemd.services.home-wifi-route.script;
        in
        {
          spiffe-helper-pkg = self.packages.x86_64-linux.spiffe-helper;
          ai-agent-metrics-pkg = self.packages.x86_64-linux.ai-agent-metrics;
          atelier-ai-metrics-regression =
            let
              execMetrics =
                atelierDefault.config.systemd.user.services.ai-agent-metrics-collector.serviceConfig.ExecStart;
              hasEtcRates = builtins.hasAttr "ai-agent-metrics/rates.yaml" atelierDefault.config.environment.etc;
              hasLegacyEtcRates = builtins.hasAttr "autopilot5/rates.yaml" atelierDefault.config.environment.etc;
            in
            pkgs.runCommand "atelier-ai-metrics-regression" { } ''
              set -euo pipefail

              case "${execMetrics}" in
                */bin/ai-agent-metrics-collector\ --rates-file\ /etc/ai-agent-metrics/rates.yaml) ;;
                *) echo "unexpected ExecStart: ${execMetrics}" >&2; exit 1 ;;
              esac
              ${lib.optionalString (!hasEtcRates) ''
                echo "environment.etc.\"ai-agent-metrics/rates.yaml\" is missing" >&2
                exit 1
              ''}
              ${lib.optionalString hasLegacyEtcRates ''
                echo "legacy environment.etc.\"autopilot5/rates.yaml\" must not exist" >&2
                exit 1
              ''}

              HOME="$TMPDIR" XDG_DATA_HOME="$TMPDIR/share" \
                ${self.packages.x86_64-linux.ai-agent-metrics}/bin/ai-agent-metrics-collector \
                --rates-file ${./hosts/atelier/rates.yaml} \
                --state-file "$TMPDIR/state.json" \
                --dry-run

              mkdir -p "$out"
              touch "$out/passed"
            '';
          atelier-spire-regression = pkgs.runCommand "atelier-spire-regression" { } ''
            set -euo pipefail

            # 1. spire-agent.conf に unix と systemd の両 WorkloadAttestor が含まれること、
            #    およびルート CA 有無に応じた切り替え (無い間は insecure_bootstrap 維持、有効時は trust_bundle_path)
            agent_conf=$(printf '%s\n' "${execAgent}" | awk '{print $NF}')
            grep -q 'WorkloadAttestor "unix"' "$agent_conf"
            grep -q 'WorkloadAttestor "systemd"' "$agent_conf"
            grep -q 'NodeAttestor "sshpop"' "$agent_conf"
            ${
              if hasUpstreamCa then
                ''
                  if grep -q 'insecure_bootstrap' "$agent_conf"; then
                    echo "insecure_bootstrap must not be present in $agent_conf" >&2
                    exit 1
                  fi
                  grep -q 'trust_bundle_path = "/etc/spire/upstream-ca.crt"' "$agent_conf"
                ''
              else
                ''
                  grep -q 'insecure_bootstrap = true' "$agent_conf"
                ''
            }

            agent_tb_conf=$(printf '%s\n' "${execAgentWithTrustBundle}" | awk '{print $NF}')
            if grep -q 'insecure_bootstrap' "$agent_tb_conf"; then
              echo "insecure_bootstrap must not be present in $agent_tb_conf" >&2
              exit 1
            fi
            grep -q 'trust_bundle_path = "/etc/spire/upstream-ca.crt"' "$agent_tb_conf"
            grep -q 'trust_bundle_format = "pem"' "$agent_tb_conf"
            grep -q 'rebootstrap_mode = "always"' "$agent_tb_conf"

            # 2. spiffe-helper が v0.12.4 を参照し、preview 有効時でも本番と preview の両ファイルが定義されること
            case "${execPreview}" in
              *spiffe-helper-0.12.4/bin/spiffe-helper*) ;;
              *) echo "unexpected spiffe-helper binary: ${execPreview}" >&2; exit 1 ;;
            esac
            helper_conf=$(printf '%s\n' "${execPreview}" | awk '{print $NF}')
            grep -q 'jwt_audience = "monitoring-pwa"' "$helper_conf"
            grep -q 'jwt_svid_file_name = "monitoring-pwa.jwt"' "$helper_conf"
            grep -q 'jwt_audience = "monitoring-pwa.nuage-monitoring-stack-pr-42"' "$helper_conf"
            grep -q 'jwt_svid_file_name = "monitoring-pwa-preview.jwt"' "$helper_conf"

            # 2b. JWT ファイルの読み取りはグループではなく ACL で nixos に許すこと
            #     (長く動いている nixos のユーザーマネージャに、再ログインなしで効かせるため)
            cat > tmpfiles-rules <<'RULES'
            ${tmpfilesRules}
            RULES
            grep -qxF 'a+ /run/monitoring-bot-token - - - - u:nixos:--x,d:u:nixos:r--,d:m::r--' <(sed 's/^ *//' tmpfiles-rules)
            ${lib.optionalString (builtins.elem "monitoring-bot-token" nixosGroups) ''
              echo "nixos must not be in monitoring-bot-token group (use ACL instead)" >&2
              exit 1
            ''}

            # 3. ExecStartPre が有効な本番 JWT を保持し、不要になった preview JWT や無関係なファイルのみ削除すること
            mkdir -p /tmp/spiffe-helper-test
            printf 'PROD_JWT' > /tmp/spiffe-helper-test/monitoring-pwa.jwt
            printf 'PREV_JWT' > /tmp/spiffe-helper-test/monitoring-pwa-preview.jwt
            printf 'STALE_JWT' > /tmp/spiffe-helper-test/stale.jwt

            ${prepPreview}
            [ "$(cat /tmp/spiffe-helper-test/monitoring-pwa.jwt)" = "PROD_JWT" ]
            [ "$(cat /tmp/spiffe-helper-test/monitoring-pwa-preview.jwt)" = "PREV_JWT" ]
            [ ! -e /tmp/spiffe-helper-test/stale.jwt ]

            ${prepDefault}
            [ "$(cat /tmp/spiffe-helper-test/monitoring-pwa.jwt)" = "PROD_JWT" ]
            [ ! -e /tmp/spiffe-helper-test/monitoring-pwa-preview.jwt ]

            # 4. device-farm-token の分離・ACL・ExecStartPre・dfarm・環境変数・pi_debug_ssh_key
            case "${execDeviceFarm}" in
              *spiffe-helper-0.12.4/bin/spiffe-helper*) ;;
              *) echo "unexpected device-farm spiffe-helper binary: ${execDeviceFarm}" >&2; exit 1 ;;
            esac
            df_helper_conf=$(printf '%s\n' "${execDeviceFarm}" | awk '{print $NF}')
            grep -q 'jwt_audience = "device-farm"' "$df_helper_conf"
            grep -q 'jwt_svid_file_name = "device-farm.jwt"' "$df_helper_conf"
            grep -qxF 'a+ /run/device-farm-token - - - - u:nixos:--x,d:u:nixos:r--,d:m::r--' <(sed 's/^ *//' tmpfiles-rules)
            ${lib.optionalString (builtins.elem "device-farm-token" nixosGroups) ''
              echo "nixos must not be in device-farm-token group (use ACL instead)" >&2
              exit 1
            ''}
            ${lib.optionalString (deviceFarmHelper.user == monitoringHelper.user) ''
              echo "device-farm-token user must differ from monitoring-bot-token user" >&2
              exit 1
            ''}
            ${lib.optionalString (deviceFarmHelper.group == monitoringHelper.group) ''
              echo "device-farm-token group must differ from monitoring-bot-token group" >&2
              exit 1
            ''}
            ${lib.optionalString (deviceFarmHelper.outputDir == monitoringHelper.outputDir) ''
              echo "device-farm-token outputDir must differ from monitoring-bot-token outputDir" >&2
              exit 1
            ''}

            mkdir -p /tmp/spiffe-helper-device-farm-test
            printf 'DF_JWT' > /tmp/spiffe-helper-device-farm-test/device-farm.jwt
            printf 'OTHER_JWT' > /tmp/spiffe-helper-device-farm-test/other.jwt
            ${prepDeviceFarm}
            [ "$(cat /tmp/spiffe-helper-device-farm-test/device-farm.jwt)" = "DF_JWT" ]
            [ ! -e /tmp/spiffe-helper-device-farm-test/other.jwt ]

            ${lib.optionalString (deviceFarmEnv.DEVICE_FARM_SERVER_URL != "https://device-farm.wpcapp.net") ''
              echo "unexpected DEVICE_FARM_SERVER_URL: ${deviceFarmEnv.DEVICE_FARM_SERVER_URL}" >&2
              exit 1
            ''}
            ${lib.optionalString
              (deviceFarmEnv.DEVICE_FARM_JWT_FILE != "/run/device-farm-token/device-farm.jwt")
              ''
                echo "unexpected DEVICE_FARM_JWT_FILE: ${deviceFarmEnv.DEVICE_FARM_JWT_FILE}" >&2
                exit 1
              ''
            }
            cat > user-extra <<'USEREXTRA'
            ${deviceFarmUserExtra}
            USEREXTRA
            grep -q 'DEVICE_FARM_SERVER_URL=https://device-farm.wpcapp.net' user-extra
            grep -q 'DEVICE_FARM_JWT_FILE=/run/device-farm-token/device-farm.jwt' user-extra
            ${lib.optionalString (orcaServeEnv.DEVICE_FARM_SERVER_URL != "https://device-farm.wpcapp.net") ''
              echo "orca-serve missing DEVICE_FARM_SERVER_URL" >&2
              exit 1
            ''}
            ${lib.optionalString (orcaServeEnv.DEVICE_FARM_JWT_FILE != "/run/device-farm-token/device-farm.jwt")
              ''
                echo "orca-serve missing DEVICE_FARM_JWT_FILE" >&2
                exit 1
              ''
            }
            ${lib.optionalString (!builtins.elem "dfarm" atelierSystemPkgs) ''
              echo "dfarm package missing from atelier environment.systemPackages" >&2
              exit 1
            ''}
            ${lib.optionalString (piDebugSecret.sopsFile != "${vertfx}/secrets/pi-login-key.yaml") ''
              echo "unexpected pi_debug_ssh_key sopsFile: ${toString piDebugSecret.sopsFile}" >&2
              exit 1
            ''}
            ${lib.optionalString (piDebugSecret.key != "pi_debug_ssh_key") ''
              echo "unexpected pi_debug_ssh_key key: ${piDebugSecret.key}" >&2
              exit 1
            ''}
            ${lib.optionalString (piDebugSecret.owner != "nixos") ''
              echo "unexpected pi_debug_ssh_key owner: ${piDebugSecret.owner}" >&2
              exit 1
            ''}
            ${lib.optionalString (piDebugSecret.mode != "0400") ''
              echo "unexpected pi_debug_ssh_key mode: ${piDebugSecret.mode}" >&2
              exit 1
            ''}

            mkdir -p "$out"
            touch "$out/passed"
          '';
          egress-gateway-device-farm-regression =
            pkgs.runCommand "egress-gateway-device-farm-regression" { }
              ''
                set -euo pipefail

                # 1. device-farm-relay.service の環境変数・POLICY_CONFIG_PATH・ユーザー・StartLimit・権限制限
                ${lib.optionalString (relayEnv.LISTEN_ADDR != "10.20.1.30:8090") ''
                  echo "unexpected LISTEN_ADDR: ${relayEnv.LISTEN_ADDR}" >&2
                  exit 1
                ''}
                ${lib.optionalString (relayEnv.POLICY_CONFIG_PATH != "${nuage-device-farm}/config/policy.yaml") ''
                  echo "unexpected POLICY_CONFIG_PATH: ${relayEnv.POLICY_CONFIG_PATH}" >&2
                  exit 1
                ''}
                ${lib.optionalString (relayEnv.SPIFFE_JWKS_URL != "https://spire-oidc.wpcapp.net/keys") ''
                  echo "unexpected SPIFFE_JWKS_URL: ${relayEnv.SPIFFE_JWKS_URL}" >&2
                  exit 1
                ''}
                ${lib.optionalString (relayEnv.SPIFFE_JWT_AUDIENCE != "device-farm-relay") ''
                  echo "unexpected SPIFFE_JWT_AUDIENCE: ${relayEnv.SPIFFE_JWT_AUDIENCE}" >&2
                  exit 1
                ''}
                ${lib.optionalString
                  (relayEnv.ALLOWED_SERVER_SPIFFE_IDS != "spiffe://nuage/ns/nuage-device-farm/sa/device-farm-server")
                  ''
                    echo "unexpected ALLOWED_SERVER_SPIFFE_IDS: ${relayEnv.ALLOWED_SERVER_SPIFFE_IDS}" >&2
                    exit 1
                  ''
                }
                ${lib.optionalString (relayEnv.MDNS_SCAN_CIDR != "192.168.1.0/24") ''
                  echo "unexpected MDNS_SCAN_CIDR: ${relayEnv.MDNS_SCAN_CIDR}" >&2
                  exit 1
                ''}
                ${lib.optionalString (relayEnv.NETWORK_NAME != "lan") ''
                  echo "unexpected NETWORK_NAME: ${relayEnv.NETWORK_NAME}" >&2
                  exit 1
                ''}
                ${lib.optionalString (relayUnitCfg.StartLimitIntervalSec != 60) ''
                  echo "unexpected StartLimitIntervalSec: ${toString relayUnitCfg.StartLimitIntervalSec}" >&2
                  exit 1
                ''}
                ${lib.optionalString (relayUnitCfg.StartLimitBurst != 5) ''
                  echo "unexpected StartLimitBurst: ${toString relayUnitCfg.StartLimitBurst}" >&2
                  exit 1
                ''}
                ${lib.optionalString
                  (relaySvcCfg.User != "device-farm-relay" || relaySvcCfg.Group != "device-farm-relay")
                  ''
                    echo "unexpected User/Group: ${relaySvcCfg.User}/${relaySvcCfg.Group}" >&2
                    exit 1
                  ''
                }
                ${lib.optionalString
                  (
                    !(relaySvcCfg.NoNewPrivileges or false)
                    || (relaySvcCfg.ProtectSystem or "") != "strict"
                    || !(relaySvcCfg.ProtectHome or false)
                    || !(relaySvcCfg.PrivateTmp or false)
                    || !(relaySvcCfg.PrivateDevices or false)
                    || !(relaySvcCfg.ProtectKernelTunables or false)
                    || !(relaySvcCfg.ProtectKernelModules or false)
                    || !(relaySvcCfg.ProtectControlGroups or false)
                    || (relaySvcCfg.ProtectProc or "") != "invisible"
                    || (relaySvcCfg.ProcSubset or "") != "pid"
                    || !(relaySvcCfg.MemoryDenyWriteExecute or false)
                    || (relaySvcCfg.CapabilityBoundingSet or null) != ""
                    || (relaySvcCfg.AmbientCapabilities or null) != ""
                    || (relaySvcCfg.UMask or "") != "0077"
                  )
                  ''
                    echo "device-farm-relay hardening settings mismatch" >&2
                    exit 1
                  ''
                }

                # 2. iptables 規則 (k8s 全 6 ノード -> 10.20.1.30:8090 と mDNS 応答の 7 行のみ許可、無制限開放なし)
                cat > fw-extra <<'FWEXTRA'
                ${egressFwExtra}
                FWEXTRA
                cat > fw-expected <<'FWEXPECTED'
                iptables -A nixos-fw -p tcp -s 10.20.1.11 -d 10.20.1.30 --dport 8090 -j nixos-fw-accept
                iptables -A nixos-fw -p tcp -s 10.20.1.12 -d 10.20.1.30 --dport 8090 -j nixos-fw-accept
                iptables -A nixos-fw -p tcp -s 10.20.1.13 -d 10.20.1.30 --dport 8090 -j nixos-fw-accept
                iptables -A nixos-fw -p tcp -s 10.20.1.16 -d 10.20.1.30 --dport 8090 -j nixos-fw-accept
                iptables -A nixos-fw -p tcp -s 10.20.1.17 -d 10.20.1.30 --dport 8090 -j nixos-fw-accept
                iptables -A nixos-fw -p tcp -s 10.20.1.18 -d 10.20.1.30 --dport 8090 -j nixos-fw-accept
                iptables -A nixos-fw -p udp -s 192.168.1.0/24 --sport 5353 -d 192.168.5.220 --dport 32768:60999 -j nixos-fw-accept
                FWEXPECTED
                sed 's/^ *//' fw-extra | grep -E '8090|5353' | sort > fw-actual-sorted
                sed 's/^ *//' fw-expected | sort > fw-expected-sorted
                diff -u fw-expected-sorted fw-actual-sorted
                ${lib.optionalString (builtins.elem 8090 egressGw.config.networking.firewall.allowedTCPPorts) ''
                  echo "port 8090 must not be globally opened in allowedTCPPorts" >&2
                  exit 1
                ''}
                ${lib.optionalString (builtins.elem 5353 egressGw.config.networking.firewall.allowedUDPPorts) ''
                  echo "port 5353 must not be globally opened in allowedUDPPorts" >&2
                  exit 1
                ''}
                ${lib.optionalString (egressGw.config.networking.firewall.allowedTCPPortRanges != [ ]) ''
                  echo "allowedTCPPortRanges must be empty" >&2
                  exit 1
                ''}
                ${lib.optionalString (egressGw.config.networking.firewall.allowedUDPPortRanges != [ ]) ''
                  echo "allowedUDPPortRanges must be empty" >&2
                  exit 1
                ''}
                ${lib.optionalString (egressGw.config.networking.firewall.trustedInterfaces != [ "lo" ]) ''
                  echo "unexpected trustedInterfaces: ${toString egressGw.config.networking.firewall.trustedInterfaces}" >&2
                  exit 1
                ''}
                ${lib.optionalString (egressGw.config.networking.firewall.interfaces != { }) ''
                  echo "firewall.interfaces must be empty" >&2
                  exit 1
                ''}

                # 3. home-wifi-route の drop-in 先と内容
                cat > route-dropin <<'DROPIN'
                ${egressRouteDropIn}
                DROPIN
                grep -qxF 'Destination=192.168.1.0/24' route-dropin
                grep -qxF 'Gateway=192.168.5.1' route-dropin
                cat > route-script <<'ROUTESCRIPT'
                ${egressRouteScript}
                ROUTESCRIPT
                grep -q '/etc/systemd/network/eth2.network' route-script
                grep -q 'dev eth2' route-script

                # 4. haproxy と nameservers が変更されていないこと
                ${lib.optionalString (!egressHaproxy.enable) ''
                  echo "haproxy must remain enabled" >&2
                  exit 1
                ''}
                ${lib.optionalString (egressHaproxy.config != builtins.readFile ./hosts/egress-gateway/haproxy.cfg)
                  ''
                    echo "haproxy config must not change" >&2
                    exit 1
                  ''
                }
                ${lib.optionalString (egressNameservers != [ "8.8.8.8" ]) ''
                  echo "egress-gateway nameservers must remain [ \"8.8.8.8\" ]" >&2
                  exit 1
                ''}

                mkdir -p "$out"
                touch "$out/passed"
              '';
        };

      # CI ランナーの KVM 有無に依存させないため、NixOS VM 試験は checks 外に置く。
      legacyPackages.x86_64-linux.egress-gateway-device-farm-vm-test =
        let
          pkgs = nixpkgs.legacyPackages.x86_64-linux;
          lib = nixpkgs.lib;
        in
        pkgs.testers.runNixOSTest {
          name = "egress-gateway-device-farm-vm-test";
          nodes = {
            gw = {
              imports = [
                ./hosts/egress-gateway/device-farm-relay.nix
                ./hosts/egress-gateway/home-wifi-route.nix
              ];
              _module.args.nuageDeviceFarm = nuage-device-farm;
              networking = {
                useDHCP = false;
                useNetworkd = true;
                firewall = {
                  enable = true;
                  checkReversePath = "strict";
                };
                nftables.enable = false;
                # runNixOSTest が作る 40-eth*.network を外し、PVE と同じ eth*.network だけで検証する。
                interfaces = lib.mkForce { };
              };
              environment.etc = {
                "systemd/network/eth1.network".text = ''
                  [Match]
                  Name=eth1

                  [Network]
                  Address=10.20.1.30/24
                '';
                "systemd/network/eth2.network".text = ''
                  [Match]
                  Name=eth2

                  [Network]
                  Address=192.168.5.220/24
                '';
              };
              # networking.useNetworkd = true が有効化する systemd-resolved の mDNS (5353/udp) と
              # テスト用 UDP 受信ソケットの衝突を避ける。
              services.resolved.enable = false;
              boot.kernel.sysctl."net.ipv4.ip_nonlocal_bind" = 1;
              virtualisation.vlans = [
                1
                2
              ];
              environment.systemPackages = [ pkgs.python3 ];
            };

            client = {
              networking = {
                useDHCP = false;
                firewall.enable = false;
                interfaces = {
                  eth1.ipv4.addresses = lib.mkForce [
                    {
                      address = "10.20.1.16";
                      prefixLength = 24;
                    }
                    {
                      address = "10.20.1.52";
                      prefixLength = 24;
                    }
                    {
                      address = "10.20.1.21";
                      prefixLength = 24;
                    }
                  ];
                  eth2.ipv4.addresses = lib.mkForce [
                    {
                      address = "192.168.5.100";
                      prefixLength = 24;
                    }
                    {
                      address = "192.168.5.1";
                      prefixLength = 24;
                    }
                    {
                      address = "192.168.5.222";
                      prefixLength = 24;
                    }
                  ];
                };
              };
              # 192.168.5.100 -> 10.20.1.30 を eth2 経由で送ったとき、誤って firewall を開けていれば
              # 応答 (src 10.20.1.30, in eth2) も client 側 rp_filter で落ちないようにする。
              boot.kernel.sysctl = {
                "net.ipv4.conf.all.rp_filter" = 0;
                "net.ipv4.conf.eth2.rp_filter" = 0;
              };
              virtualisation.vlans = [
                1
                2
              ];
              environment.systemPackages = [ pkgs.python3 ];
            };
          };

          testScript = ''
            start_all()
            gw.wait_for_unit("multi-user.target")
            client.wait_for_unit("multi-user.target")
            gw.wait_for_unit("home-wifi-route.service")
            gw.wait_for_unit("device-farm-relay.service")
            gw.wait_for_open_port(8090, "10.20.1.30")

            # 0. home-wifi-route と networkctl reload で確立済み TCP (eth2 -> 192.168.5.222:8080) が切れないこと
            gw.succeed("ip -4 route show 192.168.1.0/24 | grep -q 'via 192.168.5.1 dev eth2'")
            client.succeed(
                "cat > /tmp/echo8080.py <<'EOF'\n"
                "import socket\n"
                "srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
                "srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
                "srv.bind(('192.168.5.222', 8080))\n"
                "srv.listen(1)\n"
                "with open('/tmp/echo_ready', 'w') as f: f.write('ok')\n"
                "conn, _ = srv.accept()\n"
                "while True:\n"
                "    data = conn.recv(1024)\n"
                "    if not data:\n"
                "        break\n"
                "    conn.sendall(data)\n"
                "conn.close()\n"
                "srv.close()\n"
                "EOF\n"
                "rm -f /tmp/echo_ready\n"
                "python3 /tmp/echo8080.py >/tmp/echo.log 2>&1 </dev/null &\n"
            )
            client.wait_for_file("/tmp/echo_ready")
            gw.succeed(
                "cat > /tmp/tcp_keep.py <<'EOF'\n"
                "import socket, time, os\n"
                "s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
                "s.settimeout(5)\n"
                "s.connect(('192.168.5.222', 8080))\n"
                "s.sendall(b'before')\n"
                "assert s.recv(64) == b'before'\n"
                "with open('/tmp/tcp_ready', 'w') as f: f.write('ok')\n"
                "while not os.path.exists('/tmp/tcp_go'):\n"
                "    time.sleep(0.1)\n"
                "s.sendall(b'after')\n"
                "assert s.recv(64) == b'after'\n"
                "s.close()\n"
                "with open('/tmp/tcp_result', 'w') as f: f.write('OK')\n"
                "EOF\n"
                "rm -f /tmp/tcp_ready /tmp/tcp_go /tmp/tcp_result\n"
                "python3 /tmp/tcp_keep.py >/tmp/tcp.log 2>&1 </dev/null &\n"
            )
            gw.wait_for_file("/tmp/tcp_ready")
            gw.succeed("networkctl reload")
            gw.succeed("systemctl restart home-wifi-route.service")
            gw.succeed("touch /tmp/tcp_go")
            gw.wait_for_file("/tmp/tcp_result")
            assert gw.succeed("cat /tmp/tcp_result").strip() == "OK"
            gw.succeed("ip -4 route show 192.168.1.0/24 | grep -q 'via 192.168.5.1 dev eth2'")

            # 1. device-farm-relay.service の実行ユーザーと権限制限を確認する
            user = gw.succeed("systemctl show -p User --value device-farm-relay.service").strip()
            assert user == "device-farm-relay", f"unexpected user: {user}"
            props = gw.succeed(
                "systemctl show device-farm-relay.service "
                "-p NoNewPrivileges -p ProtectSystem -p ProtectProc -p ProcSubset "
                "-p MemoryDenyWriteExecute -p CapabilityBoundingSet -p AmbientCapabilities "
                "-p StartLimitIntervalUSec -p StartLimitBurst"
            )
            for expected in [
                "NoNewPrivileges=yes",
                "ProtectSystem=strict",
                "ProtectProc=invisible",
                "ProcSubset=pid",
                "MemoryDenyWriteExecute=yes",
                "CapabilityBoundingSet=",
                "AmbientCapabilities=",
                "StartLimitIntervalUSec=1min",
                "StartLimitBurst=5",
            ]:
              assert expected in props, f"missing {expected} in:\n{props}"

            # 2. TCP 8090: k8s ノード (10.20.1.16) からのみ到達でき、他 SDN/LAN からは firewall で落ちる
            client.succeed(
                "python3 - <<'EOF'\n"
                "import socket\n"
                "s = socket.socket()\n"
                "s.settimeout(3)\n"
                "s.bind(('10.20.1.16', 0))\n"
                "s.connect(('10.20.1.30', 8090))\n"
                "s.sendall(b'GET / HTTP/1.0\\r\\nHost: test\\r\\n\\r\\n')\n"
                "data = s.recv(128)\n"
                "assert data.startswith(b'HTTP/'), data\n"
                "s.close()\n"
                "EOF\n"
            )
            # 192.168.5.100 からは eth2 (192.168.5.220) 経由で送り、rp_filter ではなく firewall で落ちることを確かめる。
            client.succeed(
                "ip route replace 10.20.1.30/32 via 192.168.5.220 dev eth2 table 100 && "
                "ip rule add from 192.168.5.100/32 to 10.20.1.30/32 table 100"
            )
            lan_route = client.succeed("ip -4 route get 10.20.1.30 from 192.168.5.100")
            assert "via 192.168.5.220" in lan_route and "dev eth2" in lan_route, lan_route

            def refuse_pkts():
              out = gw.succeed("iptables -L nixos-fw -nvx | awk '$3 == \"nixos-fw-log-refuse\" { print $1 }'").strip()
              return int(out)

            for blocked_src in ["10.20.1.52", "10.20.1.21", "192.168.5.100"]:
              before_drop = refuse_pkts()
              client.succeed(
                  "python3 - <<'EOF'\n"
                  "import socket\n"
                  "s = socket.socket()\n"
                  "s.settimeout(2)\n"
                  f"s.bind(('{blocked_src}', 0))\n"
                  "failed = False\n"
                  "try:\n"
                  "    s.connect(('10.20.1.30', 8090))\n"
                  "except OSError:\n"
                  "    failed = True\n"
                  f"assert failed, 'unexpectedly connected from {blocked_src}'\n"
                  "EOF\n"
              )
              after_drop = refuse_pkts()
              assert after_drop > before_drop, (
                  f"{blocked_src} was not dropped by nixos-fw (before={before_drop}, after={after_drop})"
              )

            # 3. UDP mDNS 応答 (conntrack なし): 192.168.1.125:5353 -> 192.168.5.220:40000 のみ通過
            gw.succeed(
                "cat > /tmp/udp_recv.py <<'EOF'\n"
                "import socket, time\n"
                "s40000 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
                "s40000.bind(('192.168.5.220', 40000))\n"
                "s40000.settimeout(3.0)\n"
                "s5353 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
                "s5353.bind(('192.168.5.220', 5353))\n"
                "s5353.settimeout(1.5)\n"
                "with open('/tmp/udp_ready', 'w') as f: f.write('ok')\n"
                "def recv_one(sock, timeout=None):\n"
                "    if timeout is not None:\n"
                "        sock.settimeout(timeout)\n"
                "    try:\n"
                "        data, addr = sock.recvfrom(1024)\n"
                "        return f'{addr[0]}:{addr[1]}:{data.decode()}'\n"
                "    except socket.timeout:\n"
                "        return 'TIMEOUT'\n"
                "with open('/tmp/udp_results', 'w') as f:\n"
                "    f.write('40000_allowed=' + recv_one(s40000, 3.0) + '\\n')\n"
                "    f.write('40000_blocked=' + recv_one(s40000, 1.5) + '\\n')\n"
                "    f.write('5353_blocked=' + recv_one(s5353, 1.5) + '\\n')\n"
                "EOF\n"
                "rm -f /tmp/udp_ready /tmp/udp_results\n"
                "python3 /tmp/udp_recv.py >/tmp/udp.log 2>&1 </dev/null &\n"
            )
            try:
              gw.wait_for_file("/tmp/udp_ready", timeout=10)
            except Exception:
              print("UDP_LOG:\n" + gw.succeed("cat /tmp/udp.log || true"))
              print("SS_UDP:\n" + gw.succeed("ss -ulnp || true"))
              raise

            # client -> gw への 192.168.5.220 向け送信が eth2 を通ることを確認し、3 パケット送る
            client.succeed("ip addr replace 192.168.1.125/32 dev lo")
            client.succeed(
                "python3 - <<'EOF'\n"
                "import socket, time\n"
                "def send(src_ip, src_port, dst_port, payload):\n"
                "    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
                "    s.bind((src_ip, src_port))\n"
                "    s.sendto(payload, ('192.168.5.220', dst_port))\n"
                "    s.close()\n"
                "send('192.168.1.125', 5353, 40000, b'allow')\n"
                "time.sleep(0.3)\n"
                "send('192.168.5.100', 5353, 40000, b'deny_src')\n"
                "time.sleep(0.3)\n"
                "send('192.168.1.125', 5353, 5353, b'deny_dst')\n"
                "EOF\n"
            )

            gw.wait_until_succeeds("grep -q 5353_blocked /tmp/udp_results", timeout=15)
            results = gw.succeed("cat /tmp/udp_results")
            assert "40000_allowed=192.168.1.125:5353:allow" in results, results
            assert "40000_blocked=TIMEOUT" in results, results
            assert "5353_blocked=TIMEOUT" in results, results

            # 4. 必須環境変数の欠落時に非 0 終了し、StartLimit (60s/5回) 到達で failed かつ degraded になる
            gw.succeed(
                "mkdir -p /run/systemd/system/device-farm-relay.service.d\n"
                "cat > /run/systemd/system/device-farm-relay.service.d/missing-env.conf <<'EOF'\n"
                "[Service]\n"
                "UnsetEnvironment=POLICY_CONFIG_PATH\n"
                "EOF\n"
                "systemctl daemon-reload\n"
                "systemctl reset-failed device-farm-relay.service\n"
                "systemctl restart --no-block device-farm-relay.service\n"
            )
            gw.wait_until_succeeds(
                "test \"$(systemctl show -p ActiveState --value device-farm-relay.service)\" = failed",
                timeout=60,
            )
            fail_props = gw.succeed(
                "systemctl show device-farm-relay.service -p ActiveState -p SubState -p Result -p ExecMainStatus -p NRestarts"
            )
            assert "ActiveState=failed" in fail_props, fail_props
            assert "Result=start-limit-hit" in fail_props, fail_props
            assert "ExecMainStatus=1" in fail_props, fail_props
            state = gw.succeed("systemctl is-system-running || true").strip()
            assert state == "degraded", f"expected degraded, got: {state}"
          '';
        };

      formatter = forAllSystems (system: nixpkgs.legacyPackages.${system}.nixfmt-tree);
    };
}
