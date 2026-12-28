# Station layer: systemd services and network gateways

This folder runs the seven-channel stack as a station that starts at boot. Each
channel gets its own MMDVM-IQ, MMDVM-Host and network gateway (M17Gateway,
DMRGateway, P25Gateway, YSFGateway or FMGateway). One settings file,
`/etc/dixiedmr/station.ini`, produces every configuration in `/etc/mmdvm`.

It is the same layer that the DixieDMR image for the Radxa Cubie A7Z installs,
so names and paths keep the `dixiedmr` prefix. It is an alternative to
`tools/run-seven-channel.py`; don't run both at once, because they use the same
radio.

| Path | Purpose |
|---|---|
| `station.example.ini` | the one file you edit: callsign, frequencies, gains and one section per channel |
| `sbin/dixiedmr-configure` | checks `station.ini` and writes every MMDVM and gateway configuration |
| `templates/` | callsign-neutral templates for MMDVM-Multi, MMDVM-IQ, MMDVM-Host and the five gateways |
| `systemd/` | `mmdvm.target` and one unit per program, plus timers for reflector lists, DMR IDs and the stall watchdog |
| `monitor/` | passive MQTT monitor with a dashboard and Prometheus metrics on port 9108 |
| `sbin/` | HAT selection (A7Z only), reflector and DMR ID updaters, stall watchdog |
| `stack.lock` | gateway and MMDVM-Multi revisions this layer was built with |
| `STATION.md` | first-boot guide from the A7Z image |

## Install

1. Build SoapySX, MMDVM-Multi, MMDVM-IQ and MMDVM-Host as the top-level
   README describes, and install the three MMDVM programs in `/usr/local/bin`.
   The dashboard's per-channel power readings need MMDVM-Multi at the
   revision in `stack.lock`, from the `kg5iru/MMDVM-Multi` fork.
2. Install the extra packages:

   ```sh
   sudo apt-get install --no-install-recommends libmd-dev libopus-dev \
     libsamplerate0-dev libssl-dev pkg-config mosquitto \
     python3-paho-mqtt python3-prometheus-client
   ```

3. Build the gateways and install the layer:

   ```sh
   sudo station/build-gateways.sh
   sudo station/install-station.sh
   ```

4. Follow `STATION.md` from step 3: copy `station.example.ini` to
   `/etc/dixiedmr/station.ini`, edit it, then run
   `sudo dixiedmr-configure --check` and `sudo dixiedmr-configure`.
   `mmdvm.target` is the unit that transmits, and it stays disabled until you
   start it.

`station.ini` holds your network passwords. Keep it at mode 600 and out of Git.

## Boards other than the Cubie A7Z

- `dixiedmr-hat` and the overlay step in `STATION.md` are for Armbian on the
  A7Z. On a Raspberry Pi, use the HAT's boot configuration from the top-level
  README instead.
- `mmdvm-multi.service` pins MMDVM-Multi to CPUs 6 and 7, the A7Z's Cortex-A76
  cores, which stopped late TX samples with seven channels. On a board with
  fewer cores, clear it with `sudo systemctl edit mmdvm-multi.service` and add:

  ```ini
  [Service]
  CPUAffinity=
  ```

- Set `sample_rate = 300000` for an SXceiver-profile HAT with a 38.4 MHz
  reference, and `250000` for the M17 Project HAT.

## AllStar on the FM channel

Set `usrp = yes` in the FM channel's section. The first FM channel's FMGateway
then uses the AllStarLink `chan_usrp` defaults on this machine: it listens on
UDP 34001 and sends to UDP 32001 on 127.0.0.1. For the node's `rpt.conf`, a
node on another machine and the FM audio levels from a working station, see
[AllStar on the FM channel](allstar/README.md).

## Status

The A7Z image with this layer built on December 26, 2026, and has not been
booted on hardware yet. The templates hold no callsign, IDs or passwords, and
`tests/test_station.py` checks that.
