#!/usr/bin/env bash
# Prepare the host for the base stack, or switch the staging vhosts on/off.
#
#   sudo ./setup.sh                    network, directories, .env permissions
#   sudo ./setup.sh --enable-staging   install conf.d/staging.caddy, reload Caddy
#   sudo ./setup.sh --disable-staging  remove it again, reload Caddy
#   sudo ./setup.sh --create-whatsapp-instance
#                                      create the empty Baja Bot instance in
#                                      Evolution, ready to be paired (once)
#   sudo ./setup.sh --point-webhook-at-gateway
#                                      point Evolution's instance webhook at the
#                                      WhatsApp gateway (once)
#
# Safe to re-run: every step checks before it changes anything.
# INSTALL.md has the order for a first installation; README §2 (setup), §5
# (staging vhosts) and §7 (WhatsApp gateway) explain.
set -euo pipefail

STACK_DIR="${STACK_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
# Overridable for tests only; the compose file hard-codes these paths.
CADDY_DIR="${CADDY_DIR:-/srv/caddy}"
PIPELINE_DIR="${PIPELINE_DIR:-/srv/pipeline}"
GATEWAY_DIR="${GATEWAY_DIR:-/srv/whatsapp-gateway}"
# The user the whatsapp-gateway image runs as. Tests run unprivileged and
# set these to their own ids; nothing else should.
GATEWAY_UID="${GATEWAY_UID:-10002}"
GATEWAY_GID="${GATEWAY_GID:-10002}"
# shellcheck source=lib/common.sh
. "$STACK_DIR/lib/common.sh"

STAGING_FILE="$CADDY_DIR/conf.d/staging.caddy"
GATEWAY_CONFIG="$GATEWAY_DIR/config/config.yaml"
# Where Evolution posts every event: the gateway, on baja-edge.
GATEWAY_WEBHOOK_URL=http://whatsapp-gateway:8080/evolution/webhook
# What the gateway's services consume today (the video pipeline: new
# messages, a sender's edits and deletions, and session changes).
GATEWAY_WEBHOOK_EVENTS='"MESSAGES_UPSERT","MESSAGES_EDITED","MESSAGES_DELETE","CONNECTION_UPDATE"'

# a.b.c.d -> integer.
ip4_to_int() {
	local a b c d
	IFS=. read -r a b c d <<<"$1"
	echo $(((a << 24) | (b << 16) | (c << 8) | d))
}

# cidr4_overlap <a.b.c.d/n> <e.f.g.h/m>: true if the two ranges share an
# address, i.e. they agree on the shorter prefix. A bare address is a /32.
cidr4_overlap() {
	local a="${1%/*}" b="${2%/*}" la lb len mask
	la=32 lb=32
	[[ "$1" == */* ]] && la="${1#*/}"
	[[ "$2" == */* ]] && lb="${2#*/}"
	len=$((la < lb ? la : lb))
	mask=$(((0xFFFFFFFF << (32 - len)) & 0xFFFFFFFF))
	[ $(($(ip4_to_int "$a") & mask)) -eq $(($(ip4_to_int "$b") & mask)) ]
}

# Every IPv4 destination the host routes (all tables, so Tailscale's table
# 52 and local addresses count too), one per line. `default` is skipped: it
# overlaps everything by definition.
host_routes() {
	ip -4 route show table all | while read -r first second _; do
		case "$first" in
		unicast | local | broadcast | multicast | throw | unreachable | prohibit | blackhole | anycast | nat) first="$second" ;;
		esac
		if [[ "$first" =~ ^[0-9]+(\.[0-9]+){3}(/[0-9]+)?$ ]]; then
			echo "$first"
		fi
	done
}

# "<network> <subnet>" for every IPv4 subnet of every Docker network.
docker_subnets() {
	local ids
	ids="$(docker network ls -q)"
	[ -n "$ids" ] || return 0
	# shellcheck disable=SC2086
	docker network inspect -f '{{.Name}}{{range .IPAM.Config}} {{.Subnet}}{{end}}' $ids |
		while read -r name subnets; do
			for subnet in $subnets; do
				if [[ "$subnet" != *:* ]]; then
					echo "$name $subnet"
				fi
			done
		done
}

# Refuse to create baja-edge if 10.201.0.0/24 is already in use anywhere:
# a clash would silently misroute traffic or break the proxy trust.
check_subnet_free() {
	local routes nets route name subnet clashes=()
	# Captured first so a failing `ip` or `docker` stops us, rather than
	# reading as "nothing in use".
	routes="$(host_routes)" || die "could not list host routes (ip -4 route show table all)"
	nets="$(docker_subnets)" || die "could not list Docker networks"
	while read -r route; do
		if [ -n "$route" ] && cidr4_overlap "$route" "$EDGE_SUBNET"; then
			clashes+=("route $route")
		fi
	done <<<"$routes"
	while read -r name subnet; do
		if [ -n "$subnet" ] && cidr4_overlap "$subnet" "$EDGE_SUBNET"; then
			clashes+=("docker network $name ($subnet)")
		fi
	done <<<"$nets"
	if [ "${#clashes[@]}" -gt 0 ]; then
		log "ERROR: $EDGE_SUBNET overlaps:" >&2
		printf '         %s\n' "${clashes[@]}" >&2
		die "not creating $EDGE_NETWORK. Free that range (README §2.3); it cannot be moved without changing every stack that uses it"
	fi
}

# Create baja-edge with the fixed subnet. An existing one must already have
# it: never recreate it here, that would detach every running stack.
ensure_network() {
	local subnet
	if subnet=$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}} {{end}}' "$EDGE_NETWORK" 2>/dev/null); then
		subnet="${subnet% }"
		[ "$subnet" = "$EDGE_SUBNET" ] ||
			die "$EDGE_NETWORK exists with subnet '$subnet', must be $EDGE_SUBNET. Recreate it in a maintenance window (README §11)"
		log "network $EDGE_NETWORK exists ($subnet)"
		return 0
	fi
	check_subnet_free
	docker network create --driver bridge --subnet "$EDGE_SUBNET" "$EDGE_NETWORK" >/dev/null
	log "created network $EDGE_NETWORK ($EDGE_SUBNET)"
}

# Directories the compose file bind-mounts, plus the backup target.
# Run as root, so `install -d` leaves them root-owned.
ensure_dirs() {
	install -d -m 755 "$CADDY_DIR" "$CADDY_DIR/conf.d"
	# The pipeline owns /srv/pipeline (uid 10001, mode 750) and creates it
	# properly when it is installed. Off-season it may not exist; create it
	# empty so Caddy's read-only mount has something to point at, but never
	# touch an existing one.
	if [ ! -d "$PIPELINE_DIR" ]; then
		install -d -m 755 "$PIPELINE_DIR"
		log "created empty $PIPELINE_DIR (the pipeline takes it over later)"
	fi
	# Dumps hold the WhatsApp private keys.
	install -d -m 700 "$BACKUP_DIR"
	log "directories ready: $CADDY_DIR/conf.d, $PIPELINE_DIR, $BACKUP_DIR"
}

# The example config with a new secret in each of its two REPLACE_ME values.
# Both belong to the video pipeline, which is installed later and must then be
# given the same ones (README §7.2). Done with bash alone, so that no secret is
# ever on a command line.
gateway_config_with_new_secrets() {
	local config name
	config="$(<"$STACK_DIR/whatsapp-gateway/config.example.yaml")"
	for name in forward_secret token; do
		[[ "$config" == *"    $name: REPLACE_ME"* ]] || die "whatsapp-gateway/config.example.yaml has no '$name: REPLACE_ME'"
		config="${config/"    $name: REPLACE_ME"/"    $name: $(openssl rand -hex 24)"}"
	done
	printf '%s\n' "$config"
}

# The WhatsApp gateway's folders and its config file (README §7.2). The
# config holds the services' secrets: readable by the gateway's user only.
# An existing config is never touched.
ensure_gateway_files() {
	install -d -m 755 "$GATEWAY_DIR"
	# chown, not `install -o`: the user exists only inside the image, and
	# Ubuntu 26.04's install refuses the number of a user it does not know.
	install -d -m 700 "$GATEWAY_DIR/config" "$GATEWAY_DIR/data"
	chown "$GATEWAY_UID:$GATEWAY_GID" "$GATEWAY_DIR/config" "$GATEWAY_DIR/data"
	if [ -e "$GATEWAY_CONFIG" ]; then
		log "$GATEWAY_CONFIG exists; left as it is"
		return 0
	fi
	# Mode 600 from the first byte, and in place only when whole.
	(umask 077 && gateway_config_with_new_secrets >"$GATEWAY_CONFIG.new")
	chown "$GATEWAY_UID:$GATEWAY_GID" "$GATEWAY_CONFIG.new"
	mv "$GATEWAY_CONFIG.new" "$GATEWAY_CONFIG"
	log "installed $GATEWAY_CONFIG with new secrets for the video pipeline (its installation needs them: README §7.2)"
}

caddy_running() {
	[ "$(docker inspect -f '{{.State.Running}}' caddy 2>/dev/null)" = true ]
}

reload_caddy() {
	docker exec caddy caddy reload --config /etc/caddy/Caddyfile
}

base_setup() {
	require_vars TAILSCALE_IP
	# An .env from before the subnet was fixed may still set it.
	[ -z "${BAJA_EDGE_SUBNET:-}" ] || [ "$BAJA_EDGE_SUBNET" = "$EDGE_SUBNET" ] ||
		die "BAJA_EDGE_SUBNET=$BAJA_EDGE_SUBNET in .env: the subnet is fixed at $EDGE_SUBNET now; delete that line"
	BACKUP_DIR="${BACKUP_DIR:-/var/backups/baja-evolution}"
	chmod 600 "$STACK_DIR/.env"
	ensure_network
	ensure_dirs
	ensure_gateway_files
	log "done. First installation? Next is INSTALL.md step 4."
}

enable_staging() {
	require_vars BAJA_DOMAIN FORMULA_DOMAIN CLOUDFLARE_API_TOKEN CLOUDFLARE_API_TOKEN_FORMULA
	case "$BAJA_DOMAIN $FORMULA_DOMAIN" in
	*example.*) die "BAJA_DOMAIN / FORMULA_DOMAIN still hold example values" ;;
	esac
	# Caddy refuses a config whose DNS provider has no usable token, and then
	# would not start at all after a restart (Evolution's route included).
	[ "$CLOUDFLARE_API_TOKEN" != REPLACE_ME ] ||
		die "CLOUDFLARE_API_TOKEN still holds the example value (README §5.3)"
	[ "$CLOUDFLARE_API_TOKEN_FORMULA" != REPLACE_ME ] ||
		die "CLOUDFLARE_API_TOKEN_FORMULA still holds the example value (README §5.3)"
	[ -d "$CADDY_DIR/conf.d" ] || die "$CADDY_DIR/conf.d missing; run ./setup.sh first"

	install -m 644 "$STACK_DIR/conf.d/staging.caddy" "$STAGING_FILE"
	log "installed $STAGING_FILE"

	if ! caddy_running; then
		log "caddy is not running; the vhosts load when it starts."
		return 0
	fi
	# Recreates Caddy only if its environment changed (e.g. BAJA_DOMAIN was
	# just filled in); a reload alone would not see new values.
	compose up -d caddy
	if ! reload_caddy; then
		# Leave the running config as it was, and don't leave a file behind
		# that would stop Caddy on its next restart.
		rm -f "$STAGING_FILE"
		die "Caddy rejected the staging vhosts; file removed, old config still active"
	fi
	log "staging vhosts enabled for $BAJA_DOMAIN and $FORMULA_DOMAIN"
}

disable_staging() {
	rm -f "$STAGING_FILE"
	log "removed $STAGING_FILE"
	if caddy_running; then
		reload_caddy
	fi
}

# Create the Baja Bot's instance in Evolution, not connected to any phone yet:
# pairing is done by a person, on the Manager page. An existing instance is
# left alone, whatever its state.
create_whatsapp_instance() {
	require_vars TAILSCALE_IP EVOLUTION_API_KEY EVOLUTION_INSTANCE
	[[ "$EVOLUTION_INSTANCE" =~ ^[A-Za-z0-9_-]+$ ]] ||
		die "EVOLUTION_INSTANCE may hold only letters, digits, dash and underscore"

	local base="http://$TAILSCALE_IP:8081" code answer
	code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 -H "apikey: $EVOLUTION_API_KEY" \
		"$base/instance/connectionState/$EVOLUTION_INSTANCE" || true)"
	case "$code" in
	200)
		log "instance $EVOLUTION_INSTANCE already exists; left as it is"
		return 0
		;;
	404) ;; # Evolution answers, and knows no such instance.
	*) die "Evolution did not answer as expected on $base (HTTP $code). Is it healthy? docker compose ps" ;;
	esac

	answer="$(mktemp)"
	# Every setting is written out, so nothing depends on Evolution's defaults:
	# group messages are wanted (Bajabot works in groups), and the account
	# neither marks messages as read nor shows itself as online.
	# "qrcode": false because a code expires within a minute: the Manager page
	# asks for one when somebody is there to scan it.
	code="$(curl -s -o "$answer" -w '%{http_code}' --max-time 30 -X POST \
		-H "apikey: $EVOLUTION_API_KEY" -H 'content-type: application/json' \
		--data-binary '{"instanceName":"'"$EVOLUTION_INSTANCE"'","integration":"WHATSAPP-BAILEYS","qrcode":false,"groupsIgnore":false,"rejectCall":false,"alwaysOnline":false,"readMessages":false,"readStatus":false,"syncFullHistory":false}' \
		"$base/instance/create" || true)"
	if [[ "$code" != 2?? ]]; then
		log "ERROR: Evolution answered HTTP $code to instance/create: $(head -c 300 "$answer")" >&2
		rm -f "$answer"
		die "the instance was not created"
	fi
	# The answer holds the instance's own token, so it is not shown.
	rm -f "$answer"
	log "created instance $EVOLUTION_INSTANCE, not paired yet: open $base/manager and scan its QR code"
}

# Point Evolution's instance webhook at the WhatsApp gateway, with the shared
# secret header. Done once; from then on nobody else sets this webhook
# (README §7). Refuses unless the gateway answers, so Evolution is never
# pointed at nothing.
point_webhook_at_gateway() {
	require_vars TAILSCALE_IP EVOLUTION_API_KEY EVOLUTION_INSTANCE GATEWAY_WEBHOOK_SECRET
	[ "$GATEWAY_WEBHOOK_SECRET" != REPLACE_ME_HEX ] ||
		die "GATEWAY_WEBHOOK_SECRET still holds the example value (openssl rand -hex 24)"
	# It goes into a JSON string below, so nothing that would need escaping.
	[[ "$GATEWAY_WEBHOOK_SECRET" =~ ^[A-Za-z0-9._-]+$ ]] ||
		die "GATEWAY_WEBHOOK_SECRET may hold only letters, digits, dot, dash and underscore (openssl rand -hex 24)"

	local code request answer
	code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "http://$TAILSCALE_IP:8082/health" || true)"
	[ "$code" = 200 ] ||
		die "the WhatsApp gateway does not answer on $TAILSCALE_IP:8082 (HTTP $code). Start it first: docker compose up -d whatsapp-gateway caddy"

	request="$(mktemp)"
	answer="$(mktemp)"
	# The body goes through a file, so the secret is never on a command line.
	# Nested under "webhook" with byEvents/base64: what Evolution v2.3.7
	# validates. base64 stays off (a 2 GB document would be buffered in RAM).
	printf '{"webhook":{"enabled":true,"url":"%s","headers":{"X-Gateway-Webhook-Secret":"%s"},"byEvents":false,"base64":false,"events":[%s]}}' \
		"$GATEWAY_WEBHOOK_URL" "$GATEWAY_WEBHOOK_SECRET" "$GATEWAY_WEBHOOK_EVENTS" >"$request"
	code="$(curl -s -o "$answer" -w '%{http_code}' --max-time 15 -X POST \
		-H "apikey: $EVOLUTION_API_KEY" -H 'content-type: application/json' \
		--data-binary "@$request" \
		"http://$TAILSCALE_IP:8081/webhook/set/$EVOLUTION_INSTANCE" || true)"
	rm -f "$request"
	case "$code" in
	2??) ;;
	*)
		log "ERROR: Evolution answered HTTP $code to webhook/set: $(head -c 300 "$answer")" >&2
		rm -f "$answer"
		die "the webhook was not changed"
		;;
	esac
	rm -f "$answer"
	log "Evolution's instance webhook now points at $GATEWAY_WEBHOOK_URL"
	log "check with ./smoke.sh; the gateway delivers to a service only while that service is up (README §7)"
}

main() {
	require_root
	load_env
	case "${1:-}" in
	"") base_setup ;;
	--enable-staging) enable_staging ;;
	--disable-staging) disable_staging ;;
	--create-whatsapp-instance) create_whatsapp_instance ;;
	--point-webhook-at-gateway) point_webhook_at_gateway ;;
	*) die "usage: $0 [--enable-staging | --disable-staging | --create-whatsapp-instance | --point-webhook-at-gateway]" ;;
	esac
}

main "$@"
