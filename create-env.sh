#!/usr/bin/env bash
# Write .env for a first installation (INSTALL.md step 3).
#
#   sudo ./create-env.sh                     asks for the e-mail address
#   sudo ./create-env.sh you@example.org     does not ask
#
# .env is .env.example with these values filled in:
#   * this machine's Tailscale address, asked from Tailscale;
#   * the Let's Encrypt contact address (the only question);
#   * every secret, made up here;
#   * a password for Evolution's Manager page, made up here. .env keeps only
#     its hash, so it is shown once, at the end.
# The scoring app's staging settings stay at their example values: they are
# needed only once those sites move here (README §5).
#
# Refuses if .env already exists, so it can never replace a secret in use.
set -euo pipefail

STACK_DIR="${STACK_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
# shellcheck source=lib/common.sh
. "$STACK_DIR/lib/common.sh"

ENV_FILE="$STACK_DIR/.env"
# Only used to hash the Manager password. The stock image of the same version
# as caddy/Dockerfile: the stack's own image is not built yet at this point.
CADDY_IMAGE=caddy:2.11.7-alpine

# The values to put in, by variable name.
declare -A VALUES

new_secret() {
	openssl rand -hex 24
}

read_tailscale_address() {
	local address
	address="$(tailscale ip -4 2>/dev/null | head -n1)" || true
	[[ "$address" =~ ^100\.[0-9]+\.[0-9]+\.[0-9]+$ ]] ||
		die "Tailscale gives no address ('${address:-none}'): connect this machine first (INSTALL.md step 2)"
	VALUES[TAILSCALE_IP]="$address"
}

read_email() {
	local email="${1:-}"
	[ -n "$email" ] || read -r -p "Your e-mail address, for certificate notices from Let's Encrypt: " email
	# Strict on purpose: the scripts load .env into bash.
	[[ "$email" =~ ^[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+\.[A-Za-z]+$ ]] || die "'$email' is not an e-mail address"
	VALUES[ACME_EMAIL]="$email"
}

# The password goes in through a pipe, so it is never on a command line.
hash_manager_password() {
	local hash
	hash="$(printf '%s\n' "$1" | docker run --rm -i "$CADDY_IMAGE" caddy hash-password)" ||
		die "could not hash the Manager password (does Docker run? can it download $CADDY_IMAGE?)"
	[[ "$hash" =~ ^\$2[aby]\$[0-9]+\$[A-Za-z0-9./]+$ ]] || die "unexpected answer from caddy hash-password"
	# Single quotes: the hash holds $ signs.
	VALUES[MANAGER_BASIC_AUTH_HASH]="'$hash'"
}

# Print .env.example with VALUES in place. Dies if a variable has no line of
# its own there, so the two files cannot drift apart unnoticed.
fill_in_example() {
	local line name
	local -A missing=()
	for name in "${!VALUES[@]}"; do missing[$name]=1; done
	while IFS= read -r line || [ -n "$line" ]; do
		if [[ "$line" =~ ^([A-Z_]+)= ]] && [ -n "${VALUES[${BASH_REMATCH[1]}]:-}" ]; then
			name="${BASH_REMATCH[1]}"
			line="$name=${VALUES[$name]}"
			unset "missing[$name]"
		fi
		printf '%s\n' "$line"
	done <"$STACK_DIR/.env.example"
	[ "${#missing[@]}" -eq 0 ] || die ".env.example has no line for: ${!missing[*]}"
}

main() {
	require_root
	[ ! -e "$ENV_FILE" ] || die "$ENV_FILE already exists; nothing was changed"
	read_tailscale_address
	read_email "${1:-}"

	local manager_password name
	manager_password="$(new_secret)"
	hash_manager_password "$manager_password"
	for name in EVOLUTION_API_KEY GATEWAY_WEBHOOK_SECRET GATEWAY_ADMIN_TOKEN POSTGRES_PASSWORD; do
		VALUES[$name]="$(new_secret)"
	done

	# Readable by root only from the first byte, and in place only when whole.
	umask 077
	trap 'rm -f "$ENV_FILE.partial"' EXIT
	fill_in_example >"$ENV_FILE.partial"
	mv "$ENV_FILE.partial" "$ENV_FILE"

	log "wrote $ENV_FILE"
	cat <<TEXT

Save these three in the password manager now.
The first password is not stored anywhere and is not shown again.

  Evolution's Manager    http://${VALUES[TAILSCALE_IP]}:8081/manager
  1. the browser asks    user baja, password $manager_password
  2. the page asks       API key ${VALUES[EVOLUTION_API_KEY]}

TEXT
}

main "$@"
