"""setup.sh: network, directories, switching the staging vhosts, and the WhatsApp gateway."""
import json
import stat

from harness import ScriptTestCase

CADDY_RUNNING = {"inspect": {"caddy": "true"}}


CREATE_EDGE = ["network", "create", "--driver", "bridge", "--subnet", "10.201.0.0/24", "baja-edge"]
OTHER_NETWORKS = {"networks": {"bridge": "172.17.0.0/16", "pipeline": "10.202.0.0/24 fd00:1::/64"}}


def created_network(calls):
    return any(c[:2] == ["network", "create"] for c in calls)


class BaseSetupTest(ScriptTestCase):
    def test_creates_network_with_fixed_subnet_and_dirs(self):
        self.set_scenario(OTHER_NETWORKS)
        self.assertSucceeded(self.run_script("setup.sh"))

        calls = self.calls()
        self.assertIn(CREATE_EDGE, calls)
        # Checked for overlaps before creating it.
        self.assertLess(calls.index(["ip", "-4", "route", "show", "table", "all"]), calls.index(CREATE_EDGE))
        self.assertTrue((self.caddy_dir / "conf.d").is_dir())
        self.assertTrue(self.pipeline_dir.is_dir())
        self.assertEqual(stat.S_IMODE(self.backup_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.stack / ".env").stat().st_mode), 0o600)

    def test_existing_network_with_the_fixed_subnet_is_kept(self):
        self.set_scenario({"edge_subnet": "10.201.0.0/24 "})
        self.assertSucceeded(self.run_script("setup.sh"))
        self.assertFalse(created_network(self.calls()))
        self.assertFalse(any(c[:1] == ["ip"] for c in self.calls()))

    def test_existing_network_with_another_subnet_is_refused(self):
        self.set_scenario({"edge_subnet": "10.203.0.0/24 "})
        result = self.run_script("setup.sh")
        self.assertFailed(result)
        self.assertIn("baja-edge exists with subnet '10.203.0.0/24', must be 10.201.0.0/24", result.stderr)
        self.assertFalse(created_network(self.calls()))

    def test_overlapping_docker_network_is_refused(self):
        self.set_scenario({"networks": {"bridge": "172.17.0.0/16", "vpn": "10.200.0.0/15"}})
        result = self.run_script("setup.sh")
        self.assertFailed(result)
        self.assertIn("docker network vpn (10.200.0.0/15)", result.stderr)
        self.assertFalse(created_network(self.calls()))

    def test_overlapping_host_route_is_refused(self):
        cases = {
            "10.201.0.128/25 dev wg0 scope link": "route 10.201.0.128/25",
            "local 10.201.0.9 dev eth1 table local": "route 10.201.0.9",
            "10.0.0.0/8 via 192.168.1.1 dev eth0": "route 10.0.0.0/8",
        }
        for route, expected in cases.items():
            with self.subTest(route=route):
                self.log_file.write_text("")
                self.set_scenario({**OTHER_NETWORKS, "routes": route + "\n"})
                result = self.run_script("setup.sh")
                self.assertFailed(result)
                self.assertIn(expected, result.stderr)
                self.assertFalse(created_network(self.calls()))

    def test_neighbouring_ranges_do_not_count_as_overlap(self):
        routes = "10.200.255.0/24 dev a\n10.202.0.0/24 dev b\n10.201.1.0/24 dev c\ndefault via 10.201.0.1 dev d\n"
        self.set_scenario({**OTHER_NETWORKS, "routes": routes})
        self.assertSucceeded(self.run_script("setup.sh"))
        self.assertIn(CREATE_EDGE, self.calls())

    def test_unreadable_routes_refuse_rather_than_assume_free(self):
        self.set_scenario({**OTHER_NETWORKS, "ip_fails": True})
        result = self.run_script("setup.sh")
        self.assertFailed(result)
        self.assertIn("could not list host routes", result.stderr)
        self.assertFalse(created_network(self.calls()))

    def test_old_subnet_setting_in_env_is_refused(self):
        self.write_env(BAJA_EDGE_SUBNET="10.203.0.0/24")
        result = self.run_script("setup.sh")
        self.assertFailed(result)
        self.assertIn("delete that line", result.stderr)

    def test_never_touches_an_existing_pipeline_dir(self):
        self.pipeline_dir.mkdir(mode=0o750)
        (self.pipeline_dir / "reviewers.txt").write_text("ana hash\n")
        self.assertSucceeded(self.run_script("setup.sh"))
        self.assertEqual(stat.S_IMODE(self.pipeline_dir.stat().st_mode), 0o750)
        self.assertEqual((self.pipeline_dir / "reviewers.txt").read_text(), "ana hash\n")

    def test_missing_tailscale_ip_fails(self):
        self.write_env(TAILSCALE_IP=None)
        result = self.run_script("setup.sh")
        self.assertFailed(result)
        self.assertIn("TAILSCALE_IP", result.stderr)


class StagingSwitchTest(ScriptTestCase):
    def setUp(self):
        super().setUp()
        (self.caddy_dir / "conf.d").mkdir(parents=True)
        self.installed = self.caddy_dir / "conf.d" / "staging.caddy"

    def test_enable_installs_file_and_waits_for_caddy_start(self):
        result = self.run_script("setup.sh", "--enable-staging")
        self.assertSucceeded(result)
        self.assertEqual(self.installed.read_text(), (self.stack / "conf.d/staging.caddy").read_text())
        self.assertFalse(any("reload" in c for c in self.calls()))

    def test_enable_recreates_and_reloads_running_caddy(self):
        self.set_scenario(CADDY_RUNNING)
        self.assertSucceeded(self.run_script("setup.sh", "--enable-staging"))
        calls = self.calls()
        up = calls.index(next(c for c in calls if c[-3:] == ["up", "-d", "caddy"]))
        reload = calls.index(["exec", "caddy", "caddy", "reload", "--config", "/etc/caddy/Caddyfile"])
        self.assertLess(up, reload)

    def test_enable_rolls_back_when_caddy_rejects_config(self):
        self.set_scenario({**CADDY_RUNNING, "reload_rc": 1})
        result = self.run_script("setup.sh", "--enable-staging")
        self.assertFailed(result)
        self.assertFalse(self.installed.exists())

    def test_enable_refuses_example_domains(self):
        self.write_env(FORMULA_DOMAIN="forum.formula.example.org")
        self.assertFailed(self.run_script("setup.sh", "--enable-staging"))
        self.assertFalse(self.installed.exists())

    def test_enable_requires_a_real_cloudflare_token(self):
        # Two zones in two Cloudflare accounts means two tokens. Each one
        # missing, or left at the example value, must stop --enable-staging
        # before anything is installed, and the error must name the variable.
        for variable in ("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_API_TOKEN_FORMULA"):
            for token in (None, "REPLACE_ME"):
                with self.subTest(variable=variable, token=token):
                    self.write_env(**{variable: token})
                    result = self.run_script("setup.sh", "--enable-staging")
                    self.assertFailed(result)
                    self.assertIn(variable, result.stderr)
                    self.assertFalse(self.installed.exists())

    def test_disable_removes_and_reloads(self):
        self.installed.write_text("old")
        self.set_scenario(CADDY_RUNNING)
        self.assertSucceeded(self.run_script("setup.sh", "--disable-staging"))
        self.assertFalse(self.installed.exists())
        self.assertTrue(any("reload" in c for c in self.calls()))


class GatewayFilesTest(ScriptTestCase):
    """Base setup prepares /srv/whatsapp-gateway (README §7.2)."""

    def setUp(self):
        super().setUp()
        self.config = self.gateway_dir / "config" / "config.yaml"

    def test_creates_private_folders_and_installs_the_example_config(self):
        self.set_scenario(OTHER_NETWORKS)
        result = self.run_script("setup.sh")
        self.assertSucceeded(result)
        # The config holds the services' secrets and the data folder the
        # delivery log: both for the gateway's user only.
        self.assertEqual(stat.S_IMODE((self.gateway_dir / "config").stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.gateway_dir / "data").stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)
        self.assertEqual(self.config.read_text(),
                         (self.stack / "whatsapp-gateway/config.example.yaml").read_text())
        # The operator is told the file still needs its secrets.
        self.assertIn("replace its two REPLACE_ME values", result.stdout)

    def test_never_touches_an_existing_config(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text("services: [filled in by hand]\n")
        self.set_scenario(OTHER_NETWORKS)
        result = self.run_script("setup.sh")
        self.assertSucceeded(result)
        self.assertEqual(self.config.read_text(), "services: [filled in by hand]\n")
        self.assertIn("left as it is", result.stdout)

    def test_example_config_is_todays_single_route(self):
        # One service (the video pipeline, down until its up.sh), one
        # catch-all route to it, and no real secret in the repository.
        text = (self.stack / "whatsapp-gateway/config.example.yaml").read_text()
        self.assertEqual(text.count("- name: video-pipeline"), 1)
        self.assertIn("forward_url: http://bvp-orchestrator:8000/intake/evolution-webhook", text)
        self.assertIn("state: down", text)
        self.assertIn("service: video-pipeline", text)
        # The only REPLACE_ME values are those two (plus the comment that says so).
        values = [line for line in text.splitlines() if line.strip().endswith(": REPLACE_ME")]
        self.assertEqual(len(values), 2)
        self.assertRegex(text, r"(?m)^    forward_secret: REPLACE_ME$")
        self.assertRegex(text, r"(?m)^    token: REPLACE_ME$")


TS = "100.64.0.7"
GATEWAY_HEALTHY = {"url": f"http://{TS}:8082/health", "code": "200", "body": '{"status":"ok"}'}
WEBHOOK_SET_OK = {"url": f"http://{TS}:8081/webhook/set/BajaBot", "header": "apikey: k3y",
                  "code": "201", "body": '{"webhook":{"enabled":true}}'}


class PointWebhookAtGatewayTest(ScriptTestCase):
    """`setup.sh --point-webhook-at-gateway` (README §7.2)."""

    def point(self, *rules):
        self.set_scenario({"curl": list(rules)})
        return self.run_script("setup.sh", "--point-webhook-at-gateway")

    def sent_body(self):
        bodies = [c[1] for c in self.calls() if c[0] == "curl-body"]
        self.assertEqual(len(bodies), 1)
        return json.loads(bodies[0])

    def test_sets_the_webhook_evolution_2_3_7_validates(self):
        result = self.point(GATEWAY_HEALTHY, WEBHOOK_SET_OK)
        self.assertSucceeded(result)
        self.assertEqual(self.sent_body(), {"webhook": {
            "enabled": True,
            "url": "http://whatsapp-gateway:8080/evolution/webhook",
            "headers": {"X-Gateway-Webhook-Secret": "fake-gateway-webhook-secret"},
            "byEvents": False,
            # base64 on would buffer every 2 GB document in Evolution's RAM.
            "base64": False,
            "events": ["MESSAGES_UPSERT", "MESSAGES_EDITED", "MESSAGES_DELETE", "CONNECTION_UPDATE"],
        }})
        self.assertIn("now points at http://whatsapp-gateway:8080/evolution/webhook", result.stdout)

    def test_secret_is_never_on_a_command_line(self):
        self.assertSucceeded(self.point(GATEWAY_HEALTHY, WEBHOOK_SET_OK))
        commands = [c for c in self.calls() if c[0] == "curl"]
        self.assertTrue(commands)
        for command in commands:
            self.assertNotIn("fake-gateway-webhook-secret", " ".join(command))

    def test_refuses_while_the_gateway_does_not_answer(self):
        # Pointing Evolution at a gateway that is not running would send
        # every message into nothing.
        result = self.point(WEBHOOK_SET_OK)
        self.assertFailed(result)
        self.assertIn("the WhatsApp gateway does not answer", result.stderr)
        self.assertFalse(any("/webhook/set/" in " ".join(c) for c in self.calls()))

    def test_reports_evolution_refusing_the_change(self):
        refused = {**WEBHOOK_SET_OK, "code": "400", "body": '{"message":["instance requires property url"]}'}
        result = self.point(GATEWAY_HEALTHY, refused)
        self.assertFailed(result)
        self.assertIn("Evolution answered HTTP 400", result.stderr)
        self.assertIn("instance requires property url", result.stderr)
        self.assertIn("the webhook was not changed", result.stderr)

    def test_refuses_the_example_secret_and_one_that_needs_escaping(self):
        for secret, words in (("REPLACE_ME_HEX", "example value"), ('se"cret', "may hold only")):
            with self.subTest(secret=secret):
                self.write_env(GATEWAY_WEBHOOK_SECRET=f"'{secret}'")
                result = self.point(GATEWAY_HEALTHY, WEBHOOK_SET_OK)
                self.assertFailed(result)
                self.assertIn(words, result.stderr)
                self.assertFalse(any(c[0] == "curl-body" for c in self.calls()))

    def test_missing_secret_names_the_variable(self):
        self.write_env(GATEWAY_WEBHOOK_SECRET=None)
        result = self.point(GATEWAY_HEALTHY, WEBHOOK_SET_OK)
        self.assertFailed(result)
        self.assertIn("GATEWAY_WEBHOOK_SECRET", result.stderr)
