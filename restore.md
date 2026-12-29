# Restoring Evolution and the WhatsApp gateway from a backup

How to put a `backup.sh` backup back into this stack, on the same server or on
a fresh one. Lost only the gateway's file? Steps 0 and 6 are enough.

The Evolution part is worth the work only if the Baja Bot phone is not at
hand. With the phone, pairing again by QR code (INSTALL.md step 6) is quicker. Steps 1 to 5 are the migration procedure (README §4.4–§4.7) with the
backup as the source instead of TrueNAS.

> **Golden rule (same as the migration):** never run two Evolutions with the
> same session at once, and never call `logout` or `delete` on the instance.
> Logout unlinks the device in WhatsApp, and then a QR scan is unavoidable.

## What a backup holds

`/var/backups/baja-evolution/evolution-<UTC timestamp>/` (`BACKUP_DIR`), made
daily by the systemd timer, kept 14 days (`BACKUP_KEEP_DAYS`):

| File | Store | Holds |
| --- | --- | --- |
| `evolution.dump` | Postgres (`pg_dump -Fc --no-owner --no-privileges`) | instance row, `Session` (WhatsApp `creds`), instance webhook, saved messages/contacts |
| `evolution.rdb` | Redis snapshot (all DBs) | every other Signal key (pre-keys, sessions, sender keys) |
| `evolution_instances.tgz` | `baja_evolution_instances` volume | per-instance files (only used when Redis is off) |
| `gateway.sqlite3` | the WhatsApp gateway's database | which service each person talks to, service states, delivery log. Missing if the gateway had never started |
| `SHA256SUMS` | | checksums of the files above |

These files contain the WhatsApp private keys. Treat them like a password.
Directories starting with `.` are incomplete runs; never restore from one.

**How stale is a restore?** Up to a day (one backup per day). Identity
(`creds`) rarely changes, so the session reconnects, but some chats may show
"waiting for this message" until keys renegotiate. That clears by itself
after messages flow. If you still have the live data, fix forward instead of
restoring.

## 0. Choose the backup and load the environment

As root on the server:

```bash
cd /opt/baja-vps
set -a; . ./.env; set +a
ls -1 "$BACKUP_DIR"
B="$BACKUP_DIR/evolution-<timestamp>"      # pick one
(cd "$B" && sha256sum -c SHA256SUMS)       # every file must say OK
```

On a fresh server, first do INSTALL.md steps 1 to 4 (the generated `.env` keeps
the names the backup needs; its new secrets do not matter), copy the backup
directory over (`scp -r`), and set `B` to where it landed. Never while another
server still runs with the same session. After step 5, run `./setup.sh
--point-webhook-at-gateway`: the webhook in the backup holds the old secret.

## 1. Stop Evolution

```bash
docker compose stop evolution
docker compose ps evolution        # must show it exited / not running
```

Postgres and Redis keep running for now.

## 2. Postgres: replace the database

The dump replaces everything Evolution stored. Drop and recreate the
database, then restore into it:

```bash
docker compose cp "$B/evolution.dump" postgres:/tmp/evolution.dump
docker compose exec postgres sh -c 'dropdb -U "$POSTGRES_USER" --force "$POSTGRES_DB" && createdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
docker compose exec postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-privileges /tmp/evolution.dump'
docker compose exec postgres rm /tmp/evolution.dump
docker compose exec postgres sh -c "psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -c 'SELECT id, name, \"clientName\" FROM \"$EVOLUTION_DB_SCHEMA\".\"Instance\";'"
```

The last command must show the Baja Bot instance, with `clientName` equal to
`EVOLUTION_CLIENT_NAME`. Note its `id`:

```bash
INSTANCE_ID=<id from the row above>
```

A `schema "public" already exists` complaint from `pg_restore` is harmless.

## 3. Redis: replace the data (RDB, then switch AOF on live)

Our Redis runs with `appendonly yes`. If it starts with AOF on and AOF files
present, it ignores `dump.rdb`. So: stop it, wipe its data, load the RDB with
AOF off, switch AOF on live, then start the normal container. This is the
procedure Redis documents for moving from RDB to AOF.

```bash
docker compose stop redis
docker run --rm -v baja_redis_data:/data -v "$B":/backup:ro alpine:3.22 \
  sh -c 'rm -rf /data/appendonlydir /data/dump.rdb && cp /backup/evolution.rdb /data/dump.rdb'
docker run -d --name redis-import -v baja_redis_data:/data redis:8.10.2-alpine redis-server --appendonly no
docker exec redis-import redis-cli -n "$EVOLUTION_REDIS_DB" HLEN "$EVOLUTION_REDIS_PREFIX:instance:$INSTANCE_ID"
docker exec redis-import redis-cli CONFIG SET appendonly yes
docker exec redis-import redis-cli INFO persistence | grep -E 'aof_rewrite_in_progress|aof_rewrite_scheduled|aof_last_bgrewrite_status'
```

`HLEN` should be in the hundreds (zero means Redis was off on the source and
the keys are in the instances archive, step 4). Repeat the last command until
both `*_in_progress` and `*_scheduled` are `0` and the status is `ok`. Then:

```bash
docker exec redis-import redis-cli SHUTDOWN
docker rm redis-import
docker compose up -d redis
docker compose exec redis redis-cli -n "$EVOLUTION_REDIS_DB" HLEN "$EVOLUTION_REDIS_PREFIX:instance:$INSTANCE_ID"
```

The second `HLEN` must equal the first.

## 4. Instances volume

```bash
docker run --rm -v baja_evolution_instances:/evolution/instances -v "$B":/backup:ro alpine:3.22 \
  sh -c 'find /evolution/instances -mindepth 1 -delete && tar -C /evolution/instances -xzf /backup/evolution_instances.tgz'
docker run --rm -v baja_evolution_instances:/evolution/instances alpine:3.22 ls -la /evolution/instances
```

## 5. Start Evolution and verify

```bash
docker compose up -d evolution
docker compose logs -f evolution         # Ctrl-C once instances have loaded
```

**Do not open the Manager and do not click "connect"/QR.** Then:

```bash
sudo ./smoke.sh
```

`evolution instance …: open` must pass. If it doesn't, work through README
§4.8 ("If the state is not open"). The instance webhook came back with the
dump too; check it still points where it should (README §7):

```bash
curl -sS -H "apikey: $EVOLUTION_API_KEY" "http://$TAILSCALE_IP:8081/webhook/find/$EVOLUTION_INSTANCE" ; echo
```

## 6. The WhatsApp gateway's database

This brings back which service each person talks to (Bajabot or the video
pipeline). Without it everybody is on the default service again. The gateway
must be stopped, and the old database's `-wal` and `-shm` files must go with
it: SQLite would apply them to the restored one. The block keeps the old files
in a folder beside it.

```bash
cd /opt/baja-vps
D=/srv/whatsapp-gateway/data
docker compose stop whatsapp-gateway
mkdir -p -m 700 "$D/before-restore"
mv "$D"/gateway.sqlite3* "$D/before-restore/"
install -m 600 "$B/gateway.sqlite3" "$D/gateway.sqlite3"
chown 10002:10002 "$D/gateway.sqlite3"
docker compose start whatsapp-gateway
sleep 5
docker compose logs --tail 5 whatsapp-gateway
curl -sS "http://$TAILSCALE_IP:8082/status"; echo
```

The log must show `gateway_started`, and `/status` the services with their
states. The video pipeline's state is the one of the backup's day; if that is
wrong now, its `up.sh` or `down.sh` sets it right. When all is well, delete
`/srv/whatsapp-gateway/data/before-restore`.

On a fresh server Bajabot is not in `config.yaml` yet. The assignments are
kept meanwhile, and count again once Bajabot's runbook, step 5, is done.

## 7. Afterwards

If you copied a backup to another machine to do this, delete that copy when
done: it holds the session keys.
