"""Static checks on the Caddy files, and caddy/refresh-cloudflare-ips.sh.

`caddy validate` itself needs Docker; README §3 has the command. These
tests catch the drift that validate cannot see.
"""
import ipaddress
import re

from harness import REPO, ScriptTestCase

IPS_FILE = REPO / "caddy" / "cloudflare-ips.env"


def cloudflare_ranges(path=IPS_FILE):
    lines = [l for l in path.read_text().splitlines() if l.startswith("CLOUDFLARE_IPS=")]
    assert len(lines) == 1, lines
    return lines[0].split("=", 1)[1].split()


def staging_site_hosts():
    """Every hostname served by staging.caddy, in file order.

    The file has one site block per Cloudflare zone (the Baja zone and the
    Formula zone are in different accounts, so each needs its own token).
    A site block's first line starts with a hostname placeholder and ends
    with "{"; the (staging_proxy) snippet line starts with "(" and is skipped.
    """
    text = (REPO / "conf.d" / "staging.caddy").read_text()
    hosts = []
    for line in text.splitlines():
        if line.startswith("{$") and line.rstrip().endswith("{"):
            hosts += [h.strip() for h in line.rstrip("{ ").split(",")]
    return hosts


class CaddyFilesTest(ScriptTestCase):
    def test_cloudflare_ranges_are_valid_and_cover_both_families(self):
        nets = [ipaddress.ip_network(r) for r in cloudflare_ranges()]
        self.assertTrue(any(n.version == 4 for n in nets))
        self.assertTrue(any(n.version == 6 for n in nets))
        self.assertIn(ipaddress.ip_network("173.245.48.0/20"), nets)

    def test_staging_hosts_match_smoke_list(self):
        # Both site blocks together must list exactly the hostnames smoke.sh
        # probes: the Baja zone's eight, then the Formula forum
        # and the Formula results site.
        self.assertEqual(staging_site_hosts(), [
            "{$BAJA_DOMAIN}", "app.{$BAJA_DOMAIN}", "api.{$BAJA_DOMAIN}", "certificado.{$BAJA_DOMAIN}",
            "fila.{$BAJA_DOMAIN}", "juiz.{$BAJA_DOMAIN}", "resultados.{$BAJA_DOMAIN}",
            "forum.{$BAJA_DOMAIN}", "{$FORMULA_DOMAIN}", "resultados.{$FORMULA_DOMAIN}",
        ])
        smoke = (REPO / "smoke.sh").read_text()
        labels = re.search(r"for label in ([a-z ]+); do", smoke).group(1).split()
        self.assertEqual([l + ".{$BAJA_DOMAIN}" for l in labels], staging_site_hosts()[1:-2])
        self.assertIn('echo "resultados.$FORMULA_DOMAIN"', smoke)

    def test_trust_and_gate_use_the_same_list(self):
        caddyfile = (REPO / "Caddyfile").read_text()
        staging = (REPO / "conf.d" / "staging.caddy").read_text()
        self.assertRegex(caddyfile, r"\n\t\ttrusted_proxies static \{\$CLOUDFLARE_IPS\}\n")
        self.assertRegex(staging, r"\n\t@staging_cloudflare remote_ip \{\$CLOUDFLARE_IPS\}\n")

    def test_only_our_own_front_proxy_may_say_who_the_visitor_is(self):
        # Another proxy of ours can stand in front of this Caddy and announce
        # the real visitor's address at the start of each connection. Whoever
        # is allowed to do that could also claim to be Cloudflare, which would
        # open the staging sites to them. So the list of allowed machines must
        # come from the one setting made for it, and there must be no rule
        # ("fallback_policy") that accepts the announcement from anyone else.
        caddyfile = (REPO / "Caddyfile").read_text()
        self.assertRegex(
            caddyfile,
            r"\n\t\t\tproxy_protocol \{\n\t\t\t\tallow \{\$FRONT_PROXY_IPS\}\n\t\t\t\}\n",
        )
        self.assertNotIn("fallback_policy", caddyfile)

    def test_the_visitor_announcement_is_read_before_the_encryption(self):
        # The announcement comes in plain text, before the encrypted part of
        # the connection. If Caddy started the encryption first, it would
        # stumble over it and every visit through the front proxy would fail.
        caddyfile = (REPO / "Caddyfile").read_text()
        wrappers = caddyfile.split("listener_wrappers {", 1)[1].split("trusted_proxies", 1)[0]
        words = [line.strip() for line in wrappers.splitlines()]
        self.assertLess(words.index("proxy_protocol {"), words.index("tls"))

    def test_without_a_front_proxy_nobody_is_believed(self):
        # Most installations have no front proxy and leave the setting empty.
        # An empty list would be an error in the Caddyfile, so the compose
        # file fills in the container's own address, which never visits.
        compose = (REPO / "docker-compose.yml").read_text()
        self.assertIn("FRONT_PROXY_IPS: ${FRONT_PROXY_IPS:-127.0.0.1/32}", compose)

    def test_dns01_and_gate_stay_out_of_the_global_options(self):
        caddyfile = (REPO / "Caddyfile").read_text()
        self.assertNotRegex(caddyfile, r"(?m)^\s*acme_dns\b")
        self.assertNotRegex(caddyfile, r"(?m)^\s*dns cloudflare\b")
        self.assertNotRegex(caddyfile, r"(?m)^\s*@\S+\s+remote_ip\b")

    def test_cf_connecting_ip_is_never_rewritten(self):
        staging = (REPO / "conf.d" / "staging.caddy").read_text()
        self.assertNotRegex(staging, r"(?m)^\s*header_up\s+-?CF-Connecting-IP")

    def test_both_zones_skip_the_propagation_check(self):
        # To prove we own a hostname, Caddy writes a DNS record. Normally it
        # then looks the record up itself before going on. Some networks block
        # that lookup (KingHost's does, and these sites run there until they
        # move), and then no new certificate is ever issued. With these two
        # settings Caddy just waits instead. Both site blocks need them.
        staging = (REPO / "conf.d" / "staging.caddy").read_text()
        self.assertEqual(len(re.findall(r"(?m)^\t\tpropagation_delay 30s$", staging)), 2)
        self.assertEqual(len(re.findall(r"(?m)^\t\tpropagation_timeout -1$", staging)), 2)


def site_block(caddyfile, address):
    """The text of one site block of the Caddyfile, from its address line to its closing brace."""
    start = caddyfile.index(f"\n{address} {{\n")
    return caddyfile[start:caddyfile.index("\n}\n", start)]


class GatewayListenerTest(ScriptTestCase):
    """The WhatsApp gateway's tailnet listener (README §7.1) and its compose service."""

    def setUp(self):
        super().setUp()
        self.site = site_block((REPO / "Caddyfile").read_text(), "http://:8082")
        self.compose = (REPO / "docker-compose.yml").read_text()

    def test_only_status_health_state_and_the_log_are_let_through(self):
        self.assertRegex(self.site, r"\n\t@gateway_tailnet_routes path /status /health /services/\* /deliveries\n")
        self.assertEqual(self.site.count("reverse_proxy whatsapp-gateway:8080"), 1)
        # Everything else, sending messages included, ends at Caddy.
        self.assertRegex(self.site, r'\n\thandle \{\n\t\trespond "Not available on the tailnet listener" 404\n\t\}')
        for never_proxied in ("/messages", "/evolution/webhook", "/session"):
            self.assertNotIn(never_proxied, re.sub(r"(?m)^#.*$", "", self.site))

    def test_token_routes_need_an_authorization_header_at_the_edge(self):
        self.assertRegex(
            self.site,
            r"\n\t@gateway_no_token \{\n\t\tpath /services/\* /deliveries\n\t\theader !Authorization\n\t\}\n",
        )
        # The refusal comes before the proxying block, or it would never apply.
        self.assertLess(self.site.index("handle @gateway_no_token"),
                        self.site.index("handle @gateway_tailnet_routes"))

    def test_listener_is_published_on_the_tailscale_ip_only(self):
        self.assertIn('      - "${TAILSCALE_IP:?set TAILSCALE_IP in .env}:8082:8082"\n', self.compose)
        self.assertNotRegex(self.compose, r'(?m)^\s*- "8082:8082"')

    def test_gateway_service_is_pinned_unpublished_and_on_the_edge_network_only(self):
        start = self.compose.index("\n  whatsapp-gateway:\n")
        service = self.compose[start:self.compose.index("\n  # ----", start)]
        # A version tag, never `latest` or `main`: upgrades are deliberate.
        self.assertRegex(service, r"\n    image: ghcr\.io/jbresolin/whatsapp-gateway:\d+\.\d+\.\d+\n")
        self.assertNotRegex(service, r"(?m)^    ports:")
        self.assertRegex(service, r"\n    networks:\n(?:      #.*\n)*      - edge\n")
        self.assertNotIn("evolution_db", service)
        # Its config (with the services' secrets) and SQLite file live under /srv.
        self.assertIn("source: /srv/whatsapp-gateway/config\n        target: /config\n        read_only: true", service)
        self.assertIn("source: /srv/whatsapp-gateway/data\n        target: /data", service)
        # The Evolution key and instance are the stack's own, not a second copy.
        self.assertIn("GATEWAY_EVOLUTION_API_KEY: ${EVOLUTION_API_KEY}", service)
        self.assertIn("GATEWAY_EVOLUTION_INSTANCE: ${EVOLUTION_INSTANCE}", service)

    def test_webhook_address_is_the_same_everywhere(self):
        # setup.sh sets it, smoke.sh checks it, and it must be the gateway's
        # service name and port from the compose file.
        line = "GATEWAY_WEBHOOK_URL=http://whatsapp-gateway:8080/evolution/webhook\n"
        self.assertIn(line, (REPO / "setup.sh").read_text())
        self.assertIn(line, (REPO / "smoke.sh").read_text())

    def test_env_example_has_only_placeholders_for_the_gateway(self):
        env = (REPO / ".env.example").read_text()
        self.assertRegex(env, r"(?m)^GATEWAY_WEBHOOK_SECRET=REPLACE_ME_HEX$")
        self.assertRegex(env, r"(?m)^GATEWAY_ADMIN_TOKEN=REPLACE_ME_HEX$")


class RefreshCloudflareIpsTest(ScriptTestCase):
    V4 = "173.245.48.0/20\n103.21.244.0/22\n"
    V6 = "2400:cb00::/32\n"

    def refresh(self, v4, v6):
        self.set_scenario({"curl": [
            {"url": "/ips-v4", "code": "200", "body": v4},
            {"url": "/ips-v6", "code": "200", "body": v6},
        ]})
        return self.run_script("caddy/refresh-cloudflare-ips.sh",
                               extra_env={"CADDY_SRC": str(self.stack / "caddy")})

    def test_rewrites_the_list_and_keeps_the_header(self):
        result = self.refresh(self.V4, self.V6)
        self.assertSucceeded(result)
        out = self.stack / "caddy" / "cloudflare-ips.env"
        self.assertEqual(cloudflare_ranges(out), ["173.245.48.0/20", "103.21.244.0/22", "2400:cb00::/32"])
        self.assertIn("# Never hand-edit the line below.", out.read_text())
        self.assertRegex(out.read_text(), r"# Fetched: \d{4}-\d\d-\d\d\n")
        self.assertIn("RANGES CHANGED", result.stdout)

    def test_same_ranges_need_no_action(self):
        current = cloudflare_ranges()
        v4 = "".join(r + "\n" for r in current if ":" not in r)
        v6 = "".join(r + "\n" for r in current if ":" in r)
        result = self.refresh(v4, v6)
        self.assertSucceeded(result)
        self.assertIn("nothing to apply", result.stdout)
        self.assertEqual(cloudflare_ranges(self.stack / "caddy" / "cloudflare-ips.env"), current)

    def test_refuses_a_non_cidr_body(self):
        before = (self.stack / "caddy" / "cloudflare-ips.env").read_text()
        for v4, v6 in (("<html>captive portal</html>\n", self.V6), (self.V4, ""), (self.V4, "2400:cb00::/32; rm\n")):
            with self.subTest(v4=v4, v6=v6):
                self.assertFailed(self.refresh(v4, v6))
                self.assertEqual((self.stack / "caddy" / "cloudflare-ips.env").read_text(), before)

    def test_each_zone_block_uses_its_own_cloudflare_token(self):
        # The Baja zone and the Formula zone are in different Cloudflare
        # accounts, and an API token is scoped to one account. So the file
        # must have two site blocks, and each must read a different token.
        # If someone merged them back into one block, DNS-01 for one of the
        # zones would silently fail at certificate time.
        text = (REPO / "conf.d" / "staging.caddy").read_text()
        tokens = re.findall(r"dns cloudflare \{env\.([A-Z_]+)\}", text)
        self.assertEqual(tokens, ["CLOUDFLARE_API_TOKEN", "CLOUDFLARE_API_TOKEN_FORMULA"])
        # The Formula block is the one right before the second token.
        formula_block = text.split("dns cloudflare {env.CLOUDFLARE_API_TOKEN_FORMULA}")[0]
        self.assertTrue(formula_block.rstrip().splitlines()[-2].startswith("{$FORMULA_DOMAIN}, "))

