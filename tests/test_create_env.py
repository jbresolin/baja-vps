"""create-env.sh: the settings file (.env) of a first installation.

.env holds this server's settings, one NAME=value per line. The script fills
in .env.example, so João has nothing to edit by hand.
"""
import re
import stat

from harness import REPO, ScriptTestCase

EMAIL = "someone@example.org"
CONNECTED = {"tailscale_ip": "100.64.0.9"}
SECRETS = ["EVOLUTION_API_KEY", "GATEWAY_WEBHOOK_SECRET", "GATEWAY_ADMIN_TOKEN", "POSTGRES_PASSWORD"]


def settings(text):
    """The NAME=value lines of an .env file, as a dictionary."""
    return dict(re.findall(r"(?m)^([A-Z_]+)=(.*)$", text))


def shown_login(output):
    """The user and the made-up password of the Manager page, as shown on the
    screen in a line that ends with "user <name>, password <value>"."""
    line = next(line for line in output.splitlines() if "the browser asks" in line)
    words = line.split()
    return words[-3].rstrip(","), words[-1]


class CreateEnvTest(ScriptTestCase):
    def setUp(self):
        super().setUp()
        self.env_file = self.stack / ".env"
        # The other tests need an .env; a new server has none.
        self.env_file.unlink()
        self.set_scenario(CONNECTED)

    def create(self):
        result = self.run_script("create-env.sh", EMAIL)
        self.assertSucceeded(result)
        return result, settings(self.env_file.read_text())

    def test_fills_in_everything_a_first_installation_needs(self):
        _, env = self.create()
        self.assertEqual(env["TAILSCALE_IP"], "100.64.0.9")
        self.assertEqual(env["ACME_EMAIL"], EMAIL)
        self.assertEqual(env["EVOLUTION_INSTANCE"], "bajabot")
        # The only placeholders left belong to the scoring app's staging
        # sites, which move to this server later.
        left = [name for name, value in env.items() if "REPLACE" in value or "example.org" in value]
        self.assertEqual(sorted(set(left) - {"ACME_EMAIL"}),
                         ["CLOUDFLARE_API_TOKEN", "CLOUDFLARE_API_TOKEN_FORMULA", "FORMULA_DOMAIN"])

    def test_every_secret_is_random_and_different(self):
        _, env = self.create()
        first = [env[name] for name in SECRETS]
        for value in first:
            self.assertRegex(value, r"^[0-9a-f]{48}$")
        self.env_file.unlink()
        _, env = self.create()
        second = [env[name] for name in SECRETS]
        self.assertEqual(len(set(first + second)), 2 * len(SECRETS))

    def test_all_other_lines_are_those_of_the_example(self):
        _, env = self.create()
        example = settings((REPO / ".env.example").read_text())
        filled_in = {*SECRETS, "TAILSCALE_IP", "ACME_EMAIL", "MANAGER_BASIC_AUTH_HASH"}
        self.assertEqual({name for name in example if env[name] != example[name]}, filled_in)
        self.assertEqual(env.keys(), example.keys())

    def test_only_root_can_read_the_file(self):
        self.create()
        self.assertEqual(stat.S_IMODE(self.env_file.stat().st_mode), 0o600)

    def test_shows_the_manager_password_once_and_stores_only_its_hash(self):
        result, env = self.create()
        user, made_up = shown_login(result.stdout)
        self.assertEqual(user, env["MANAGER_BASIC_AUTH_USER"])
        self.assertRegex(made_up, r"^[0-9a-f]{48}$")
        # The password that was shown is the one that was hashed.
        self.assertIn(["hashed", made_up + "\n"], self.calls())
        self.assertNotIn(made_up, self.env_file.read_text())
        # Single quotes, or bash and Docker would read the $ signs as variables.
        self.assertEqual(env["MANAGER_BASIC_AUTH_HASH"], "'$2a$14$fake/hash.made.by.the.tests'")
        # The Manager's second question is answered by the API key.
        self.assertIn(f"API key {env['EVOLUTION_API_KEY']}", result.stdout)

    def test_no_secret_is_ever_on_a_command_line(self):
        # Every user of a machine can see the command lines of running programs.
        result, env = self.create()
        _, made_up = shown_login(result.stdout)
        commands = " ".join(" ".join(c) for c in self.calls() if c[0] != "hashed")
        for secret in [made_up, *(env[name] for name in SECRETS)]:
            self.assertNotIn(secret, commands)

    def test_asks_for_the_email_when_it_is_not_given(self):
        result = self.run_script("create-env.sh", typed=EMAIL + "\n")
        self.assertSucceeded(result)
        self.assertEqual(settings(self.env_file.read_text())["ACME_EMAIL"], EMAIL)

    def test_never_replaces_an_existing_file(self):
        self.env_file.write_text("EVOLUTION_API_KEY=in-use\n")
        result = self.run_script("create-env.sh", EMAIL)
        self.assertFailed(result)
        self.assertIn("already exists; nothing was changed", result.stderr)
        self.assertEqual(self.env_file.read_text(), "EVOLUTION_API_KEY=in-use\n")

    def test_every_problem_stops_it_before_a_file_exists(self):
        cases = {
            "Tailscale not connected": ({}, EMAIL, "connect this machine first"),
            "not an e-mail address": (CONNECTED, "someone", "is not an e-mail address"),
            "a character bash would act on": (CONNECTED, "a$(id)@example.org", "is not an e-mail address"),
            "Docker does not work": ({**CONNECTED, "fail_on": ["hash-password"]}, EMAIL, "could not hash"),
            "a strange hash": ({**CONNECTED, "password_hash": "oops"}, EMAIL, "unexpected answer"),
        }
        for name, (scenario, email, message) in cases.items():
            with self.subTest(name):
                self.set_scenario(scenario)
                result = self.run_script("create-env.sh", email)
                self.assertFailed(result)
                self.assertIn(message, result.stderr)
                self.assertEqual([p.name for p in self.stack.glob(".env*")], [".env.example"])

    def test_the_result_is_enough_for_setup(self):
        # The next step of INSTALL.md reads the new file straight away.
        self.create()
        # The one change: this test must not create the real backup folder.
        text = self.env_file.read_text()
        self.assertIn("BACKUP_DIR=/var/backups/baja-evolution\n", text)
        self.env_file.write_text(text.replace("/var/backups/baja-evolution", str(self.backup_dir)))
        self.set_scenario({"networks": {"bridge": "172.17.0.0/16"}})
        self.assertSucceeded(self.run_script("setup.sh"))
