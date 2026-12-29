"""smoke.sh: each check passes on a healthy stack and catches its failure."""
import json

from harness import ScriptTestCase

TS = "100.64.0.7"
GATEWAY = f"http://{TS}:8082"
GATEWAY_WEBHOOK_URL = "http://whatsapp-gateway:8080/evolution/webhook"
SERVICES = ("postgres", "redis", "evolution", "whatsapp-gateway", "caddy")


def gateway_status(session_state="open", service_state="up", error=None):
    """The WhatsApp gateway's GET /status body, compact like the real one."""
    return json.dumps({
        "gateway": "whatsapp-gateway",
        "started_at": "2026-12-05T10:00:00Z",
        "session": {"instance": "BajaBot", "state": session_state,
                    "state_since": "2026-12-05T10:00:05Z", "checked_at": "2026-12-05T14:00:00Z",
                    "error": error},
        "last_event_received_at": None,
        "deliveries_waiting_to_retry": 0,
        "services": [{"name": "video-pipeline", "state": service_state,
                      "forward_url": "http://bvp-orchestrator:8000/intake/evolution-webhook",
                      "state_since": None, "last_successful_delivery_at": None,
                      "last_delivery_at": None, "last_delivery_outcome": None}],
    }, separators=(",", ":"))


def webhook_row(url=GATEWAY_WEBHOOK_URL, enabled=True):
    """Evolution's GET /webhook/find answer for the instance webhook."""
    return json.dumps({"enabled": enabled, "url": url,
                       "headers": {"X-Gateway-Webhook-Secret": "fake-gateway-webhook-secret"},
                       "webhookByEvents": False, "webhookBase64": False,
                       "events": ["MESSAGES_UPSERT"]},
                      separators=(",", ":"))


def curl_rule(scenario, url_part):
    """The scenario's curl rule whose "url" contains `url_part` (to change its answer)."""
    return next(rule for rule in scenario["curl"] if url_part in rule["url"])
STAGING_HOSTS = [
    "staging.test", "app.staging.test", "api.staging.test", "certificado.staging.test", "fila.staging.test",
    "juiz.staging.test", "resultados.staging.test",
    "forum.staging.test", "forum.formula.test", "resultados.forum.formula.test",
]


def healthy(**overrides):
    """Scenario for a fully healthy base stack (staging vhosts not enabled)."""
    scenario = {
        "ids": {s: f"id-{s}" for s in SERVICES},
        "inspect": {f"id-{s}": "healthy" for s in SERVICES},
        "network": "baja-base-evolution-1 baja-base-whatsapp-gateway-1 caddy baja-nginx ",
        "edge_subnet": "10.201.0.0/24 ",
        "port": f"{TS}:8081",
        "port_8082": f"{TS}:8082",
        "curl": [
            # The WhatsApp gateway through its tailnet listener. The delivery
            # log needs the admin token; Caddy answers 401 without any, and
            # 404 for everything that is not let through (sending messages).
            {"url": f"{GATEWAY}/status", "code": "200", "body": gateway_status()},
            {"url": f"{GATEWAY}/deliveries", "header": "Authorization: Bearer fake-gateway-admin-token",
             "code": "200"},
            {"url": f"{GATEWAY}/deliveries", "code": "401"},
            {"url": f"{GATEWAY}/messages/text", "code": "404"},
            # Evolution's instance webhook: enabled, pointing at the gateway.
            {"url": "/webhook/find/BajaBot", "header": "apikey: k3y", "code": "200",
             "body": webhook_row()},
            {"url": "http://127.0.0.1/", "code": "308"},
            {"url": "/instance/connectionState/BajaBot", "header": "apikey: k3y", "code": "200",
             "body": '{"instance":{"instanceName":"BajaBot","state":"open"}}'},
            # Rules match by substring, first match wins, so the specific
            # route goes before the bare "/" rule.
            # A real API route without a key must be stopped by Caddy (401);
            # `/` is Evolution's public hello endpoint: 200 even without a key.
            {"url": f"http://{TS}:8081/instance/fetchInstances", "code": "401"},
            {"url": f"http://{TS}:8081/", "header": "apikey: k3y", "code": "200"},
            {"url": f"http://{TS}:8081/", "code": "200"},
        ],
    }
    scenario.update(overrides)
    return scenario


def staging(nginx_up, via_cloudflare, direct="403", **overrides):
    """Healthy stack with staging enabled. Direct-to-origin requests answer
    `direct`, requests through Cloudflare `via_cloudflare`."""
    scenario = healthy(**overrides)
    if nginx_up:
        scenario["inspect"]["baja-nginx"] = "true"
        scenario.setdefault("nginx_log_addr", "203.0.113.10")
    scenario["curl"] = [
        {"url": "https://", "direct": True, "code": direct},
        {"url": "https://", "direct": False, "code": via_cloudflare},
    ] + scenario["curl"]
    return scenario


class SmokeTest(ScriptTestCase):
    def smoke(self, scenario):
        self.set_scenario(scenario)
        return self.run_script("smoke.sh")

    def enable_staging(self):
        (self.caddy_dir / "conf.d").mkdir(parents=True)
        (self.caddy_dir / "conf.d" / "staging.caddy").write_text("")

    def test_healthy_stack_passes(self):
        result = self.smoke(healthy())
        self.assertSucceeded(result)
        self.assertNotIn("FAIL", result.stdout)
        self.assertIn("PASS  network baja-edge: subnet 10.201.0.0/24", result.stdout)
        self.assertIn("PASS  caddy has the Cloudflare DNS plugin", result.stdout)
        self.assertIn("staging vhosts not enabled; skipped", result.stdout)

    def test_wrong_edge_subnet_fails(self):
        result = self.smoke(healthy(edge_subnet="10.203.0.0/24 "))
        self.assertFailed(result)
        self.assertIn("FAIL  network baja-edge: subnet '10.203.0.0/24' (must be 10.201.0.0/24)", result.stdout)

    def test_stock_caddy_image_fails(self):
        result = self.smoke(healthy(modules="http.handlers.reverse_proxy"))
        self.assertFailed(result)
        self.assertIn("FAIL  caddy lacks dns.providers.cloudflare", result.stdout)

    def test_unhealthy_container_fails(self):
        scenario = healthy()
        scenario["inspect"]["id-evolution"] = "starting"
        result = self.smoke(scenario)
        self.assertFailed(result)
        self.assertIn("FAIL  container evolution: starting", result.stdout)

    def test_public_evolution_binding_fails(self):
        result = self.smoke(healthy(port=f"0.0.0.0:8081\n{TS}:8081"))
        self.assertFailed(result)
        self.assertIn("FAIL  evolution listener bindings", result.stdout)

    def test_instance_not_open_fails(self):
        scenario = healthy()
        curl_rule(scenario, "/instance/connectionState/")["body"] = (
            '{"instance":{"instanceName":"BajaBot","state":"connecting"}}')
        result = self.smoke(scenario)
        self.assertFailed(result)
        self.assertIn("FAIL  evolution instance BajaBot: connecting", result.stdout)

    def test_first_install_before_pairing_names_the_missing_step(self):
        # Right after the first start Evolution has no instance at all. The
        # answer below is the one Evolution 2.3.7 gives then.
        scenario = healthy()
        curl_rule(scenario, "/instance/connectionState/")["body"] = (
            '{"status":404,"error":"Not Found","response":'
            '{"message":["The \\"BajaBot\\" instance does not exist"]}}')
        curl_rule(scenario, "/webhook/find/")["body"] = "null"
        result = self.smoke(scenario)
        self.assertFailed(result)
        self.assertIn("FAIL  evolution instance BajaBot: not created yet (INSTALL.md step 6)", result.stdout)
        self.assertIn("FAIL  evolution webhook: not enabled", result.stdout)

    def test_a_server_without_any_public_site_yet_is_healthy(self):
        # Fresh machine: no scoring app, no pipeline, no Bajabot. Caddy then
        # does not listen on ports 80 and 443, which is not a failure.
        scenario = healthy()
        scenario["curl"] = [rule for rule in scenario["curl"] if rule["url"] != "http://127.0.0.1/"]
        result = self.smoke(scenario)
        self.assertSucceeded(result)
        self.assertIn("no conf.d site files yet; :80 probe skipped", result.stdout)

    # --- The WhatsApp gateway (README §7) ---

    def test_healthy_gateway_lines(self):
        result = self.smoke(healthy())
        self.assertSucceeded(result)
        self.assertIn("PASS  container whatsapp-gateway: healthy", result.stdout)
        self.assertIn(f"PASS  gateway listener bound to {TS} only", result.stdout)
        self.assertIn("PASS  gateway /status: WhatsApp session open", result.stdout)
        self.assertIn("PASS  gateway: delivery log without a token -> 401", result.stdout)
        self.assertIn("PASS  gateway: delivery log with the admin token -> 200", result.stdout)
        self.assertIn("PASS  gateway: sending is not reachable from the tailnet -> 404", result.stdout)
        self.assertIn(f"PASS  evolution webhook: enabled, {GATEWAY_WEBHOOK_URL}", result.stdout)
        # The token went in a header to the gateway's tailnet port, nowhere else.
        with_token = [c for c in self.calls()
                      if c[0] == "curl" and "Authorization: Bearer fake-gateway-admin-token" in c]
        self.assertEqual(len(with_token), 1)
        self.assertIn(f"{GATEWAY}/deliveries?limit=1", with_token[0])

    def test_a_down_service_is_reported_but_is_not_a_failure(self):
        # Off-season the pipeline is down at the gateway on purpose (its
        # down.sh): the base stack is still healthy.
        scenario = healthy()
        curl_rule(scenario, "/status")["body"] = gateway_status(service_state="down")
        result = self.smoke(scenario)
        self.assertSucceeded(result)
        self.assertIn("gateway service video-pipeline: down", result.stdout)
        self.assertNotIn("FAIL", result.stdout)

    def test_closed_whatsapp_session_fails_the_gateway_check(self):
        scenario = healthy()
        curl_rule(scenario, "/status")["body"] = gateway_status(session_state="close")
        result = self.smoke(scenario)
        self.assertFailed(result)
        self.assertIn("FAIL  gateway /status: WhatsApp session close", result.stdout)

    def test_gateway_that_cannot_ask_evolution_fails_with_its_reason(self):
        scenario = healthy()
        curl_rule(scenario, "/status")["body"] = gateway_status(
            session_state="unknown", error="Evolution did not answer: connection refused")
        result = self.smoke(scenario)
        self.assertFailed(result)
        self.assertIn("FAIL  gateway /status: WhatsApp session unknown", result.stdout)
        self.assertIn("Evolution did not answer", result.stdout)

    def test_unreachable_gateway_fails(self):
        scenario = healthy()
        scenario["curl"] = [rule for rule in scenario["curl"] if GATEWAY not in rule["url"]]
        result = self.smoke(scenario)
        self.assertFailed(result)
        self.assertIn("FAIL  gateway /status: no answer or no session state", result.stdout)
        self.assertIn("FAIL  gateway: delivery log without a token -> 000 (want 401)", result.stdout)

    def test_unhealthy_gateway_container_fails(self):
        # E.g. a config.yaml with a REPLACE_ME left: the container restarts.
        scenario = healthy()
        scenario["inspect"]["id-whatsapp-gateway"] = "restarting"
        result = self.smoke(scenario)
        self.assertFailed(result)
        self.assertIn("FAIL  container whatsapp-gateway: restarting", result.stdout)

    def test_public_gateway_binding_fails(self):
        result = self.smoke(healthy(port_8082=f"0.0.0.0:8082\n{TS}:8082"))
        self.assertFailed(result)
        self.assertIn("FAIL  gateway listener bindings", result.stdout)

    def test_open_delivery_log_fails(self):
        # Caddy must stop a request without a token before the gateway sees it.
        scenario = healthy()
        scenario["curl"] = [rule for rule in scenario["curl"]
                            if not (rule["url"].endswith("/deliveries") and rule["code"] == "401")]
        scenario["curl"].insert(0, {"url": f"{GATEWAY}/deliveries", "code": "200"})
        result = self.smoke(scenario)
        self.assertFailed(result)
        self.assertIn("FAIL  gateway: delivery log without a token -> 200 (want 401)", result.stdout)

    def test_sending_reachable_from_the_tailnet_fails(self):
        scenario = healthy()
        curl_rule(scenario, "/messages/text")["code"] = "401"
        result = self.smoke(scenario)
        self.assertFailed(result)
        self.assertIn("FAIL  gateway: sending is not reachable from the tailnet -> 401 (want 404)",
                      result.stdout)

    def test_webhook_still_pointing_at_the_orchestrator_fails(self):
        # Before the switch-over (README §7.2), or after someone ran the
        # pipeline's up.sh in direct mode.
        scenario = healthy()
        curl_rule(scenario, "/webhook/find/")["body"] = webhook_row(
            url="http://bvp-orchestrator:8000/intake/evolution-webhook")
        result = self.smoke(scenario)
        self.assertFailed(result)
        self.assertIn("FAIL  evolution webhook: does not point at the gateway "
                      "(url: http://bvp-orchestrator:8000/intake/evolution-webhook;", result.stdout)
        self.assertIn("--point-webhook-at-gateway", result.stdout)

    def test_webhook_secret_is_never_printed(self):
        # Evolution's answer carries the webhook's secret header; whatever
        # the check finds, only the URL may be shown.
        for change in ({}, {"enabled": False}, {"url": "http://elsewhere:1/hook"}):
            with self.subTest(change=change):
                scenario = healthy()
                curl_rule(scenario, "/webhook/find/")["body"] = webhook_row(**change)
                result = self.smoke(scenario)
                self.assertNotIn("fake-gateway-webhook-secret", result.stdout + result.stderr)

    def test_disabled_webhook_fails(self):
        scenario = healthy()
        curl_rule(scenario, "/webhook/find/")["body"] = webhook_row(enabled=False)
        result = self.smoke(scenario)
        self.assertFailed(result)
        self.assertIn("FAIL  evolution webhook: not enabled", result.stdout)

    def test_missing_admin_token_stops_before_any_check(self):
        self.write_env(GATEWAY_ADMIN_TOKEN=None)
        result = self.smoke(healthy())
        self.assertFailed(result)
        self.assertIn("GATEWAY_ADMIN_TOKEN", result.stderr)
        self.assertNotIn("PASS", result.stdout)

    def test_staging_up_passes_every_check(self):
        self.enable_staging()
        result = self.smoke(staging(nginx_up=True, via_cloudflare="200"))
        self.assertSucceeded(result)
        self.assertEqual(result.stdout.count("direct to origin (not Cloudflare) -> 403"), len(STAGING_HOSTS))
        self.assertEqual(result.stdout.count("via Cloudflare: HTTP 200 (baja-nginx running)"), len(STAGING_HOSTS))
        self.assertIn("PASS  CF-Connecting-IP reaches nginx (client 203.0.113.10)", result.stdout)
        curls = [c for c in self.calls() if c[0] == "curl"]
        for host in STAGING_HOSTS:
            self.assertTrue(any(f"{host}:443:127.0.0.1" in c for c in curls), host)
            self.assertTrue(any(f"https://{host}/" in c and "--resolve" not in c for c in curls), host)

    def test_staging_down_expects_403_direct_and_502_via_cloudflare(self):
        self.enable_staging()
        result = self.smoke(staging(nginx_up=False, via_cloudflare="502"))
        self.assertSucceeded(result)
        self.assertEqual(result.stdout.count("direct to origin (not Cloudflare) -> 403"), len(STAGING_HOSTS))
        self.assertEqual(result.stdout.count("(baja-nginx down) -> 502"), len(STAGING_HOSTS))
        self.assertIn("CF-Connecting-IP check skipped", result.stdout)

    def test_open_gate_fails(self):
        # Direct-to-origin requests reaching nginx = the Cloudflare gate is off.
        self.enable_staging()
        result = self.smoke(staging(nginx_up=True, via_cloudflare="200", direct="200"))
        self.assertFailed(result)
        self.assertEqual(result.stdout.count("direct to origin (not Cloudflare) -> 200 (want 403)"),
                         len(STAGING_HOSTS))

    def test_cloudflare_blocked_by_gate_fails(self):
        # e.g. stale Cloudflare ranges: real Cloudflare traffic gets the 403.
        self.enable_staging()
        result = self.smoke(staging(nginx_up=True, via_cloudflare="403"))
        self.assertFailed(result)
        self.assertIn("FAIL  staging staging.test via Cloudflare: HTTP 403 with baja-nginx running", result.stdout)

    def test_staging_up_but_502_fails(self):
        self.enable_staging()
        scenario = staging(nginx_up=True, via_cloudflare="200")
        scenario["curl"].insert(0, {"url": "https://forum.formula.test/", "direct": False, "code": "502"})
        result = self.smoke(scenario)
        self.assertFailed(result)
        self.assertIn("FAIL  staging forum.formula.test via Cloudflare: HTTP 502 with baja-nginx running",
                      result.stdout)
        self.assertEqual(result.stdout.count("via Cloudflare: HTTP 200"), len(STAGING_HOSTS) - 1)

    def test_nginx_logging_caddys_address_fails(self):
        self.enable_staging()
        result = self.smoke(staging(nginx_up=True, via_cloudflare="200", nginx_log_addr="10.201.0.2"))
        self.assertFailed(result)
        self.assertIn("FAIL  CF-Connecting-IP: nginx logged Caddy's address 10.201.0.2", result.stdout)

    def test_marked_request_missing_from_nginx_log_fails(self):
        self.enable_staging()
        scenario = staging(nginx_up=True, via_cloudflare="200")
        del scenario["nginx_log_addr"]
        scenario["inspect"]["baja-nginx"] = "true"
        result = self.smoke(scenario)
        self.assertFailed(result)
        self.assertIn("FAIL  CF-Connecting-IP: marked request never reached baja-nginx's log", result.stdout)
