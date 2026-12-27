#!/usr/bin/env bash
# Install the systemd station layer. It leaves the radio unconfigured and disabled.
# Build SoapySX, MMDVM-Multi, MMDVM-IQ and MMDVM-Host first (see the top-level
# README), and the network gateways with build-gateways.sh.
set -euo pipefail
S=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
SHARE=/usr/share/dixiedmr
UNITS=/etc/systemd/system

for group in spi gpio; do getent group "$group" >/dev/null || groupadd --system "$group"; done
id mmdvm >/dev/null 2>&1 || useradd --system --user-group --home-dir /var/lib/mmdvm --shell /usr/sbin/nologin mmdvm
usermod -aG audio,spi,gpio mmdvm
id mmdvm-monitor >/dev/null 2>&1 || useradd --system --user-group --home-dir /var/lib/mmdvm-monitor --shell /usr/sbin/nologin mmdvm-monitor

install -d -o mmdvm -g mmdvm /var/lib/mmdvm
install -d /etc/mmdvm /etc/mmdvm-monitor "$SHARE/templates" /opt/mmdvm-monitor/web
install -d -m 0700 /etc/dixiedmr /etc/update-dmrids
install -m 0644 "$S"/templates/* "$SHARE/templates/"
install -m 0644 "$S/station.example.ini" "$S/STATION.md" "$SHARE/"
install -m 0644 "$S/templates/RSSI.dat" /etc/mmdvm/RSSI.dat
for name in M17 P25; do
  [[ -e /etc/mmdvm/${name}Hosts-private.txt ]] || install -m 0644 /dev/null "/etc/mmdvm/${name}Hosts-private.txt"
done
# An empty ID list, dated 1970 so the first update replaces it.
if [[ ! -e /etc/mmdvm/DMRIds.dat ]]; then
  install -m 0644 /dev/null /etc/mmdvm/DMRIds.dat
  touch -d @0 /etc/mmdvm/DMRIds.dat
fi
for tool in dixiedmr-configure dixiedmr-hat dixiedmr-update-hosts mmdvm-stall-watchdog update-dmrids; do
  install -m 0755 "$S/sbin/$tool" /usr/local/sbin/
done
install -m 0644 "$S"/systemd/* "$UNITS/"
install -m 0644 "$S/90-sx1255-hat.rules" /etc/udev/rules.d/
install -m 0644 "$S"/monitor/*.py /opt/mmdvm-monitor/
install -m 0644 "$S"/monitor/web/* /opt/mmdvm-monitor/web/
systemctl daemon-reload

# These wait until the station is configured. mmdvm.target, which transmits, stays disabled.
systemctl enable mosquitto.service mmdvm-monitor.service mmdvm-stall-watchdog.timer dixiedmr-hosts.timer update-dmrids.timer
[[ $(systemctl is-enabled mmdvm.target || true) == disabled ]] || { echo "mmdvm.target must stay disabled" >&2; exit 1; }
