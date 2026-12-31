# 旅行サポートアプリ (tabi) の一般画面を公開する Cloudflare Tunnel。
# ハニーポットの Tunnel とは分ける。トークンや転送先を共有すると、片方の漏えい・設定ミスがもう片方に及ぶためである。
# admin 画面 (ルーム作成) はここに載せない。ワイルドカード A レコード経由で LAN・Tailscale からだけ届く。
locals {
  tabi_hostname = "tabi"
  tabi_fqdn     = "${local.tabi_hostname}.${local.zone_name}"
}

resource "random_id" "tabi_tunnel_secret" {
  byte_length = 35
}

resource "cloudflare_zero_trust_tunnel_cloudflared" "tabi" {
  account_id    = local.account_id
  name          = "tabi"
  config_src    = "cloudflare"
  tunnel_secret = random_id.tabi_tunnel_secret.b64_std
}

# 転送先は tabi リポジトリの k8s/ が作る一般画面用の Service。admin 用のポートはここから参照しない。
resource "cloudflare_zero_trust_tunnel_cloudflared_config" "tabi" {
  account_id = local.account_id
  tunnel_id  = cloudflare_zero_trust_tunnel_cloudflared.tabi.id

  config = {
    ingress = [
      {
        hostname = local.tabi_fqdn
        service  = "http://tabi.tabi.svc.cluster.local:80"
      },
      {
        service = "http_status:404"
      }
    ]
  }
}

data "cloudflare_zero_trust_tunnel_cloudflared_token" "tabi" {
  account_id = local.account_id
  tunnel_id  = cloudflare_zero_trust_tunnel_cloudflared.tabi.id
}

output "tabi_tunnel_token" {
  value     = data.cloudflare_zero_trust_tunnel_cloudflared_token.tabi.token
  sensitive = true
}

# 個別の CNAME はワイルドカード A レコード (*.wpcapp.net) より優先される
resource "cloudflare_dns_record" "tabi_cname" {
  zone_id = local.zone_id
  name    = local.tabi_hostname
  content = "${cloudflare_zero_trust_tunnel_cloudflared.tabi.id}.cfargotunnel.com"
  type    = "CNAME"
  ttl     = 1
  proxied = true
  comment = "Cloudflare Tunnel CNAME for tabi"
}
