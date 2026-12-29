"""INSTALL.md: the procedure João pastes into a real server.

These tests cannot know whether the text is good, but they catch what would
make a pasted block fail: a typing mistake in a command, a script or option
that no longer exists, a step number that moved, a version left behind.
"""
import re
import subprocess
import unittest

from harness import REPO

INSTALL = (REPO / "INSTALL.md").read_text()
README = (REPO / "README.md").read_text()
# Everything between a line "```bash" and the next line "```".
BLOCKS = re.findall(r"(?ms)^```bash\n(.*?)^```$", INSTALL)


def step(number):
    """The text of one numbered step, from its heading to the next heading."""
    return re.search(rf"(?ms)^## {number}\. .*?(?=^## )", INSTALL).group(0)


class InstallDocTest(unittest.TestCase):
    def test_every_block_is_valid_bash(self):
        self.assertGreater(len(BLOCKS), 10)
        for block in BLOCKS:
            with self.subTest(block=block.splitlines()[0]):
                # "-n" reads the commands without running any of them.
                check = subprocess.run(["bash", "-n"], input=block, capture_output=True, text=True)
                self.assertEqual(check.returncode, 0, check.stderr)

    def test_scripts_and_options_exist(self):
        for name, option in re.findall(r"\./([a-z-]+\.sh)(?: (--[a-z-]+))?", " ".join(BLOCKS)):
            if name == "down.sh":
                continue  # the video pipeline's, on the old server
            with self.subTest(script=name, option=option):
                self.assertTrue((REPO / name).is_file())
                self.assertIn(f"\t{option})" if option else "", (REPO / name).read_text())

    def test_a_question_is_always_the_last_line_of_its_block(self):
        # A program that asks something would take the next pasted line as the
        # answer. So nothing may follow it in the same block.
        for block in BLOCKS:
            lines = block.strip().splitlines()
            for asks in ("./create-env.sh", "docker login", "tailscale up", "reboot"):
                for line in lines[:-1]:
                    self.assertFalse(line.startswith(asks), f"{line!r} is not the last line of its block")
        self.assertIn("ufw --force enable", INSTALL, "without --force, ufw asks for a yes")

    def test_the_messages_of_the_scripts_name_the_right_steps(self):
        # The scripts say "INSTALL.md step N" when something is missing.
        self.assertIn("tailscale up", step(2))
        self.assertIn("./create-env.sh", step(3))
        self.assertIn("docker compose up -d --wait", step(4))
        self.assertIn("--create-whatsapp-instance", step(6))
        self.assertIn("FRONT_PROXY_IPS=10.7.1.116/32", step(9))

    def test_nobody_is_told_to_take_the_shared_ports(self):
        # Ports 80 and 443 of the public address belong to another machine,
        # which serves other sites. An earlier version of this guide asked for
        # them to be pointed here, which would have taken those sites offline.
        self.assertIn("Never point them at this VM", step(9))
        self.assertNotRegex(INSTALL, r"forward 80/tcp")

    def test_the_old_evolution_is_gone_before_the_new_one_is_paired(self):
        # Two servers must never hold the same WhatsApp session.
        self.assertIn("docker compose rm --stop --force evolution", step(5))
        self.assertIn("Log out", step(5))
        self.assertIn("Get QR Code", step(6))
        self.assertNotIn("Get QR Code", INSTALL[: INSTALL.index("## 5. ")])

    def test_gateway_version_is_the_same_everywhere(self):
        compose = (REPO / "docker-compose.yml").read_text()
        version = re.search(r"whatsapp-gateway:(\d+\.\d+\.\d+)", compose).group(1)
        self.assertIn(f"`...:{version}`", INSTALL)
        # The other pages need not name a version, but may not name another one.
        for page in (INSTALL, README, (REPO / "restore.md").read_text()):
            self.assertLessEqual(set(re.findall(r"whatsapp-gateway:(\d+\.\d+\.\d+)", page)), {version})

    def test_commands_for_the_old_server_leave_its_caddy_alone(self):
        # It keeps serving the scoring app's staging sites.
        for block in re.findall(r"(?ms)^```bash\n(.*?)^```$", step(5)):
            block = re.sub(r"(?m)^#.*$", "", block)  # comments run nothing
            self.assertNotRegex(block, r"docker compose (down|stop|restart|up)\b")
            self.assertNotIn("setup.sh", block)
            for line in block.splitlines():
                if line.startswith("docker compose rm"):
                    self.assertEqual(line, "docker compose rm --stop --force evolution")
