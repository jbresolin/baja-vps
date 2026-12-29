# Installing the base stack on the new staging VM

One procedure, from an empty machine to a paired Baja Bot. Paste each block
whole, in order, and compare with **You should see** before going on. At the
end run Bajabot's own runbook (`docs/runbook.md` in jbresolin/bajabot).

Everything runs on the VM as root (`sudo -i`), unless a step names another
place. The reasons behind each piece are in [README.md](README.md).

The machine: `baja-teste1`, a VM on João's backup machine. Ubuntu 26.04, 4
CPUs, 8 GB. Its own address is `10.7.50.10`; the internet reaches it through
a router with the fixed address `38.56.242.13`.

## What you need at hand

* This version of the repository merged into `main`.
* Admin access to the **Baja** tailnet (<https://login.tailscale.com>), and
  your personal Tailscale login.
* A GitHub token (classic) with only `read:packages`: github.com, Settings,
  Developer settings, Personal access tokens, Tokens (classic).
* Root on the old KingHost VPS.
* The Baja Bot phone, unlocked and online.
* A second phone with mobile data, to send a message and to test the router.
* The password manager, to save three values.
* Access to the router in front of the VM, and to Uptime Kuma.

Already done on this VM, nothing to do: Docker with Compose 5.8.1, 3 GB of
swap, time zone and clock, the Tailscale package, ports 80 and 443 routed
here.

---

## 1. Prepare the machine

Stay connected the way you are now (not through Tailscale) until step 2 is
done.

```bash
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q git curl openssl python3 tcpdump ufw nano

# ip_nonlocal_bind: lets Caddy start before Tailscale has its address at boot.
printf 'vm.swappiness=10\nnet.ipv4.ip_nonlocal_bind=1\n' > /etc/sysctl.d/90-baja.conf
sysctl --system > /dev/null

mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nSystemMaxUse=500M\n' > /etc/systemd/journald.conf.d/90-baja.conf
systemctl restart systemd-journald

ufw default deny incoming
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 443/udp
ufw allow in on tailscale0
ufw --force enable

systemctl enable --now docker tailscaled

echo; echo "=== compare from here ==="
sysctl vm.swappiness net.ipv4.ip_nonlocal_bind
ufw status
systemctl is-enabled docker tailscaled
systemctl is-active docker tailscaled
```

**You should see** `vm.swappiness = 10` and `net.ipv4.ip_nonlocal_bind = 1`;
`Status: active` with rules for OpenSSH, 80/tcp, 443/tcp, 443/udp and
`Anywhere on tailscale0`; then `enabled` twice and `active` twice.

## 2. Tailscale

The name must not be `baja-teste1`: the KingHost VPS has it in the tailnet.
This prints a link. Open it and sign in with the **Baja** account, the one
that owns `baja-teste1`, not your personal one:

```bash
tailscale up --hostname=baja-staging-vm --accept-dns=false
```

**You should see** `Success.` If it waits, the machine needs approval: admin
console, Machines, `baja-staging-vm`, Approve. Then:

```bash
tailscale ip -4
tailscale status | head -5
```

**You should see** an address `100.x.y.z`, called THE_VM below, and
`baja-staging-vm` in the first line of the list. Note the address.

**In the admin console** of the Baja tailnet (without this you cannot open the
Manager page in step 6):

1. Machines, `baja-staging-vm`, "...", **Disable key expiry**.
2. Same menu, **Share...**: share it with your personal login and accept the
   link there, as was done for `baja-teste1`.
3. Access controls, JSON editor:
   * in `"hosts"`, add this line with the real address:

     ```
     "baja-staging-vm": "100.x.y.z", // the new staging VM
     ```

   * replace every `["baja-staging"]` (there are four) with:

     ```
     ["baja-staging", "baja-staging-vm"]
     ```

   * in the rule for your personal login, add `"tcp:8082"` to the list that
     starts with `"tcp:22"`.

   Save. Tailscale runs the tests in the file and refuses a mistake. The copy
   of this file in jbresolin/baja-video-pipeline (`infra/tailnet/acl.hujson`)
   must get the same change later.

**Check, on your own computer** (use the VM's user):

```bash
ssh baja@THE_VM
```

From here on you can work through this connection. `sudo -i` again.

## 3. Checkout and settings

```bash
git clone https://github.com/jbresolin/baja-vps.git /opt/baja-vps
cd /opt/baja-vps
./create-env.sh
```

It asks for one thing, your e-mail address (Let's Encrypt writes there about
certificates), and makes up every secret.

**You should see** `wrote /opt/baja-vps/.env` and three values. **Save them in
the password manager now**: the first password is not shown again. Then:

```bash
cd /opt/baja-vps
./setup.sh
docker compose config -q && echo "compose OK"
ls -l .env /srv/whatsapp-gateway/config/config.yaml
```

**You should see**

* `created network baja-edge (10.201.0.0/24)`;
* `directories ready: ...`;
* `installed /srv/whatsapp-gateway/config/config.yaml with new secrets for the
  video pipeline ...` (nothing to do about them now, see "Later" below);
* `compose OK`;
* both files `-rw-------`; the second belongs to `10002`, a number and not a
  name, because that user exists only inside the gateway's image.

## 4. Start everything

The gateway's image comes from a private repository, so Docker must sign in.
This asks for a password: paste the GitHub token (it is not shown).

```bash
docker login ghcr.io -u jbresolin
```

**You should see** `Login Succeeded`. Then (building Caddy takes a while):

```bash
cd /opt/baja-vps
docker compose pull --ignore-buildable
docker compose build caddy
docker compose up -d --wait
docker compose ps --format 'table {{.Service}}\t{{.Image}}\t{{.Status}}'
./smoke.sh
```

**You should see** five services, all `healthy`, the gateway with image
`...:0.4.1`. `smoke.sh` ends with `3 check(s) failed`, and only these three may
fail, because there is no WhatsApp yet:

* `evolution instance bajabot: not created yet`
* `gateway /status: WhatsApp session unknown`
* `evolution webhook: not enabled`

If a container is not healthy: `docker compose logs --tail 30 NAME`, and
README §11.

## 5. Retire the old Evolution (KingHost)

**On the KingHost VPS, as root.** Two servers must never hold the same
WhatsApp session, so the old one goes first. From here until step 7 the Baja
Bot is off, Uptime Kuma's WhatsApp alerts included.

First see what runs there:

```bash
docker ps --format 'table {{.Names}}\t{{.Status}}'
```

If a name contains `orchestrator`, the video pipeline is up. Take it down
while its Evolution still answers. If none does, skip this block:

```bash
cd /opt/baja/infra/vps && ./down.sh
```

Now Evolution. This removes only its container, and tells Compose not to
create it again, whatever is started there later. The scoring app's staging
sites and their Caddy are not touched:

```bash
cd /opt/baja-vps
docker compose rm --stop --force evolution
cat > docker-compose.override.yml <<'YAML'
# Evolution moved to the new staging VM. It must never start here again: two
# servers may not hold the same WhatsApp session. With a profile that nobody
# enables, `docker compose up -d` leaves it out.
services:
  evolution:
    profiles: ["retired"]
YAML
systemctl disable --now baja-evolution-backup.timer
echo "--- services that can still start:"; docker compose config --services
echo "--- containers:"; docker ps -a --format 'table {{.Names}}\t{{.Status}}'
```

**You should see** `caddy`, `postgres` and `redis` among the services and no
`evolution`; among the containers no Evolution, and `caddy` still up since
long before now. The removed container cannot come back with a reboot: there
is nothing left to start. (`... does not exist` for the timer is fine: it was
never installed.)

Do not run `docker compose down` there: it would stop the Caddy that serves
the staging sites. That machine's `./smoke.sh` fails its Evolution lines from
now on.

**On the Baja Bot phone**: WhatsApp, Linked devices, tap the old entry
(`Evolution API`), **Log out**. Nothing of ours may be left in that list.

*Going back* (only before step 6): on KingHost, `rm
docker-compose.override.yml && docker compose up -d evolution`, and pair again
on its own Manager page.

## 6. Create the WhatsApp instance and pair it

**On the new VM:**

```bash
cd /opt/baja-vps
./setup.sh --create-whatsapp-instance
```

**You should see** `created instance bajabot, not paired yet: open
http://100.x.y.z:8081/manager ...`.

**On your computer**, open that address:

1. the browser asks for a user and password: `baja` and the first password of
   step 3;
2. the page asks for the API key: the second value of step 3 (leave the server
   address as it is);
3. open the instance `bajabot`, then **Get QR Code**;
4. **on the Baja Bot phone**: WhatsApp, Linked devices, Link a device, scan.

A code lasts less than a minute; ask for another if it expired. Do not use
Logout or Delete on that page. Then, on the VM:

```bash
cd /opt/baja-vps
set -a; . ./.env; set +a
curl -sS -H "apikey: $EVOLUTION_API_KEY" "http://$TAILSCALE_IP:8081/instance/connectionState/$EVOLUTION_INSTANCE"; echo
```

**You should see** `"state":"open"`. `connecting` means the code was not
scanned yet.

## 7. Point the webhook at the gateway, and test

The minute of waiting is for the gateway, which asks for the session's state
once a minute:

```bash
cd /opt/baja-vps
./setup.sh --point-webhook-at-gateway
sleep 65
./smoke.sh
```

**You should see** `Evolution's instance webhook now points at ...`, then only
`PASS` lines and `all checks passed`. Three lines are information, not
problems: `no conf.d site files yet`, `gateway service video-pipeline: down`
and `staging vhosts not enabled`.

**Receiving.** From the second phone, send `oi` to the Baja Bot. Then:

```bash
cd /opt/baja-vps
set -a; . ./.env; set +a
curl -sS -H "Authorization: Bearer $GATEWAY_ADMIN_TOKEN" "http://$TAILSCALE_IP:8082/deliveries?limit=1" | python3 -m json.tool
```

**You should see** one entry with `"service": "video-pipeline"` and
`"outcome": "service_down"`. That is right: the message arrived, and the
service that everybody talks to by default is not installed yet. Nothing is
kept or retried, and nobody gets an answer until Bajabot is installed.

**Sending**, which also brings the alerts back. In Uptime Kuma, Settings,
Notifications, the one of type Evolution API: address `http://THE_VM:8081`,
instance `bajabot`, the API key of step 3. Press **Test**. **You should see**
its message on WhatsApp.

## 8. Daily backup

```bash
cd /opt/baja-vps
cp systemd/baja-evolution-backup.service systemd/baja-evolution-backup.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now baja-evolution-backup.timer
systemctl start baja-evolution-backup.service
journalctl -u baja-evolution-backup -n 8 --no-pager
ls -l /var/backups/baja-evolution/*/
systemctl list-timers baja-evolution-backup.timer --no-pager
```

**You should see** `backup complete: ...`, a folder with five files
(`evolution.dump`, `evolution.rdb`, `evolution_instances.tgz`,
`gateway.sqlite3`, `SHA256SUMS`), none empty, and the next run at about 03:30.

The backups are on the disk they protect. `.env` and
`/srv/whatsapp-gateway/config/config.yaml` are not in them (README §8).

## 9. The router must keep the visitor's address

The scoring app's staging sites admit only Cloudflare's addresses, and
Bajabot's sign-in counts wrong passwords per address. Both need the router to
change only the *destination* of a connection. If it also puts its own address
as the *source* (called masquerade, SNAT or "NAT loopback for all"), every
visitor looks like `10.7.50.1`, the staging sites refuse everybody, and one
attacker locks everybody out of the sign-in page.

What the router must do:

* forward 80/tcp, 443/tcp and 443/udp from `38.56.242.13` to `10.7.50.10`,
  same ports, **without** masquerading the source;
* forward nothing else to the VM: not 22, 8081 or 8082.

**The test.** On a phone, with **Wi-Fi off**, open <https://api.ipify.org> and
note the address. Start this on the VM, then open `http://38.56.242.13/` on
the phone within a minute. The page fails to load, which is expected: no site
exists yet.

```bash
timeout 60 tcpdump -n -i ens2 -c 3 'tcp[tcpflags] & (tcp-syn|tcp-ack) == tcp-syn and (dst port 80 or dst port 443)'
```

**You should see** lines like `IP 203.0.113.7.51234 > 10.7.50.10.80: Flags
[S]`, where the first address is **the phone's**. (Lines from other addresses
are the internet's usual scanners.)

* The first address is always `10.7.50.1`: the router masquerades. Fix that
  rule before putting any site here.
* Nothing at all: ports 80 and 443 do not reach the VM.

## 10. Restart test

Power is less reliable here than at KingHost, so check that everything comes
back by itself:

```bash
reboot
```

Wait three minutes, connect again, `sudo -i`, then:

```bash
cd /opt/baja-vps && ./smoke.sh
systemctl list-timers baja-evolution-backup.timer --no-pager
```

**You should see** `all checks passed`, without having started anything, and
the timer. Check also that the machine underneath starts this VM when it is
switched on.

The base stack is done. Next: `docs/runbook.md` of jbresolin/bajabot.

---

## Later

### The video pipeline

Its own installation brings it here. It must run in gateway mode and be given
the two secrets that step 3 made. This prints the lines for its `.env`, ready
to paste:

```bash
cd /opt/baja-vps
CONFIG=/srv/whatsapp-gateway/config/config.yaml
echo "BVP_WEBHOOK_SECRET=$(sed -n '/- name: video-pipeline/,/- name: bajabot/s/^    forward_secret: //p' $CONFIG)"
echo "BVP_WHATSAPP_GATEWAY_TOKEN=$(sed -n '/- name: video-pipeline/,/- name: bajabot/s/^    token: //p' $CONFIG)"
echo "BVP_WHATSAPP_GATEWAY_URL=http://whatsapp-gateway:8080"
echo "WHATSAPP_GATEWAY_URL=http://$(tailscale ip -4):8082"
```

Until then the gateway has the pipeline as `down`, and nothing fails or
complains because of it.

### The scoring app's staging sites

They stay on KingHost and **disabled here**: do not run `./setup.sh
--enable-staging` before they move. Then: the scoring stack first (README
§5.1), `BAJA_DOMAIN`, `FORMULA_DOMAIN` and the two Cloudflare tokens in
`.env`, `./setup.sh --enable-staging`, and the DNS records (proxied) changed to
`38.56.242.13`. README §5 has the details.
