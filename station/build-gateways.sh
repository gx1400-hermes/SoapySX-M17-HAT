#!/usr/bin/env bash
# Build the G4KLX network gateways at the revisions in stack.lock and install
# them in /usr/local/bin. Run as root.
set -euo pipefail
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
JOBS=${JOBS:-3}
pin() {
  local value
  value=$(sed -n "s/^$1=//p" "$HERE/stack.lock")
  [[ $value =~ ^[a-f0-9]{40}$ ]] || { echo "No valid $1 revision in stack.lock" >&2; return 1; }
  printf '%s\n' "$value"
}

GW=/usr/src/mmdvm-gateways
DATA=/usr/local/share/mmdvm/gateways
install -d "$GW" "$DATA"
gateway() {  # repository, directory inside it, program
  local commit
  commit=$(pin "$1")
  [[ -d $GW/$1/.git ]] || git clone --no-checkout "https://github.com/g4klx/$1.git" "$GW/$1"
  git -C "$GW/$1" fetch origin "$commit"
  git -C "$GW/$1" checkout --detach "$commit"
  make -C "$GW/$1/$2" -j"$JOBS" "$3"
  install -m 0755 "$GW/$1/$2/$3" /usr/local/bin/
  if [[ -d $GW/$1/$2/Audio ]]; then
    install -d "$DATA/$3"
    cp -a "$GW/$1/$2/Audio" "$DATA/$3/"
    chown -R root:root "$DATA/$3"
  fi
}
gateway M17Gateway . M17Gateway
gateway DMRGateway . DMRGateway
gateway P25Clients P25Gateway P25Gateway
gateway YSFClients YSFGateway YSFGateway
gateway FMGateway . FMGateway
install -m 0644 "$GW/DMRGateway/XLXHosts.txt" "$DATA/"
