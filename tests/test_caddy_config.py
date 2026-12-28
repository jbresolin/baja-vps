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
        # then looks the record up itself before going on. The staging VPS's
        # provider blocks that lookup, so without these two settings no new
        # certificate is ever issued. Both site blocks need them.
        staging = (REPO / "conf.d" / "staging.caddy").read_text()
        self.assertEqual(len(re.findall(r"(?m)^\t\tpropagation_delay 30s$", staging)), 2)
        self.assertEqual(len(re.findall(r"(?m)^\t\tpropagation_timeout -1$", staging)), 2)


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

