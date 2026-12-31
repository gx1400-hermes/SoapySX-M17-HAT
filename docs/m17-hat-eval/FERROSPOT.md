# How this stack could slot into FerroSpot

[FerroSpot](https://github.com/gx1400/FerroSpot) is a containerised hotspot
appliance (one rootless Podman container per radio, s6 services inside, web
UI). Today the M17 SX1255 HAT runs **M17 only**, on jancona's m17-gateway
(`[modem] kind = "sx1255"`, FerroSpot decision 51). Its MMDVM rigs run the
pinned G4KLX MMDVM-Host for DMR, YSF and D-Star, and m17-gateway
(`Type=mmdvm`) when M17 is on (decision 137). MMDVM-IQ on the SX1255 is
tracked as a later option (FerroSpot #277).

This is an assessment, not a FerroSpot decision. Any change to FerroSpot's
decisions is made there.

## What this stack fixes compared with decision 51

Decision 51 gave three reasons MMDVM-IQ couldn't run on the HAT yet:

| Blocker in decision 51 | Status with this repository |
| --- | --- |
| The Soapy `sx` type targets the SXceiver (reset on GPIO5, GPIO22/23 driven, reversed ALSA order, EEPROM read) | `board=m17` profile fixes it; on EEPROM boards it still needs `SOAPY_SX_WIRING_DIR` or the SoapySX change in [EEPROM_BOARDS.md](EEPROM_BOARDS.md) |
| 150 kSa/s can't be derived from 32 MHz; the HAT runs 125 kSa/s | MMDVM-Multi channelises 250 kSa/s (32 MHz / 128) into 25 kHz channels and feeds MMDVM-IQ with `Driver=Multi`, so MMDVM-IQ no longer needs its own SDR rate |
| MMDVM-IQ has no M17 | The `m17-integration` MMDVM-IQ has `M17RX`/`M17TX` |

## Which modes MMDVM-IQ adds on the SX1255

MMDVM-IQ is the MMDVM modem firmware run as a host process, so a channel gets
the firmware's modes: **DMR (duplex and DMO), D-Star, YSF, P25, NXDN, FM and
POCSAG**, plus **M17** in the `m17-integration` branch. As on MMDVM firmware,
the receivers for every enabled mode listen at once, so one channel can hear
several modes and MMDVM-Host switches on what it hears.

FerroSpot's pinned G4KLX MMDVM-Host already speaks the MMDVM protocol over UDP
(`[Modem] Protocol=udp`, `ModemAddress`, `ModemPort`; FerroSpot's
architecture already sketches `udp: 127.0.0.1:3334 <-> MMDVM-IQ`), so **DMR,
YSF and D-Star**, the modes FerroSpot runs today, would work on the HAT with the
existing host and gateways and no host fork. P25, NXDN, FM and POCSAG come
with MMDVM-IQ too but aren't FerroSpot modes yet.

Limits:

- **M17 isn't in G4KLX MMDVM-Host** (removed upstream in 2025). M17 next to
  other modes on one channel needs a host that does both, such as this
  repository's `m17-integration` MMDVM-Host. That would mean a second
  MMDVM-Host fork, which FerroSpot has chosen not to carry.
- One channel is half the HAT's story. MMDVM-Multi can run up to seven
  channels on a 25 kHz grid, and each channel is a separate
  MMDVM-IQ + host pair (see below for how M17 gets its own channel).
- DMR duplex depends on fixed TX/RX latency over ALSA. kg5iru measured 0.0 %
  DMR BER with seven channels at 250 kSa/s on one installation; it needs
  measuring on a Pi 5, CM4 and Zero 2 W (the [test plan](TEST_PLAN.md)).

## Keeping m17-gateway

FerroSpot wants m17-gateway to stay its one M17 stack (live link control, MQTT
feed, the fork's socket API). Two ways to keep it on the SX1255:

1. **As now: m17-gateway owns the HAT directly** (`kind = "sx1255"`). This
   stack doesn't change that path. m17-gateway selects the ALSA devices by
   direction on the `SX1255` card and doesn't read the HAT EEPROM, so it works
   with either overlay and either product ID ([HAT_ID.md](HAT_ID.md)). The
   one rule: only one of m17-gateway and MMDVM-Multi may own the HAT at a
   time, the same rule decision 51 already sets.
2. **m17-gateway as the M17 host on an MMDVM-IQ channel.** m17-gateway's
   `Type=mmdvm` modem speaks the MMDVM protocol, as MMDVM-IQ does, but only
   over a serial port (`go.bug.st/serial`). MMDVM-IQ listens on UDP. Options:
   - **Bridge**: `socat PTY,raw,link=/run/m17-mmdvm UDP:127.0.0.1:<iq port>,sourceport=<host port>`.
     MMDVM-IQ parses host bytes as a stream (`SerialPort.cpp` reads byte by
     byte from the socket), so datagram boundaries shouldn't matter. To be
     verified on hardware.
   - **Upstream**: a small m17-gateway change adding a UDP transport to its
     MMDVM modem (for example `Port=udp://127.0.0.1:3334`). That is cleaner
     and testable, and it also gives FerroSpot's remote-modem spike
     (decision 130) a native path. It goes upstream through jancona/m17's
     contribution process.

   Either way, frequencies are owned by MMDVM-Multi in this layout, so
   m17-gateway's frequency settings would have to match the channel or be
   ignored. Check how MMDVM-IQ answers `SET_FREQ` with `Driver=Multi`.

With option 2, one HAT could carry **M17 on m17-gateway on one channel and
DMR/YSF/D-Star on G4KLX MMDVM-Host on another**, with no host fork and both
FerroSpot stacks unchanged. That is the most attractive end state, and the
one to prove.

## Fitting the container model

- **Radio owner.** MMDVM-Multi is the only program that opens the SX1255, the
  way m17-gateway is today. It would be a new FerroSpot service started for a
  new radio kind (for example `kind = "sx1255-iq"`), with
  `SOAPY_SX_WIRING_DIR` set when the HAT booted from its EEPROM.
- **Channels.** With `Channels=1` the container shape stays as it is: one
  radio, one MMDVM-IQ, one host (G4KLX MMDVM-Host or m17-gateway). Several
  channels are several logical radios sharing one physical owner. That
  doesn't fit "one container per radio" (decision 130) cleanly: either the
  container runs N channel stacks (against decision 130's intent), or a
  radio-owner container runs MMDVM-Multi and each channel is its own FerroSpot
  node talking UDP to it (closer to decision 130 and the fleet hub). Start
  with one channel; decide multi-channel separately.
- **Packaging.** SoapySDR, SoapySX (MIT), MMDVM-Multi and MMDVM-IQ (GPLv2)
  would be pinned submodules built into the artifact image, like the G4KLX
  programs. SoapySX needs libgpiod and ALSA; MMDVM-Multi needs liquid-dsp.
  Size and build time to be measured.
- **Devices.** Same as `kind = "sx1255"`: `/dev/spidev0.0`, `/dev/snd/*`,
  `/dev/gpiochip0`, with no new privileges. The wiring directory is a
  read-only file in the image.
- **Board detection.** FerroSpot already reads `/proc/device-tree/hat` (bound
  read-only into the container) for its Radio card. The same reading can choose
  the SoapySX wiring automatically: `vendor == "M17 Foundation"` → M17 HAT
  wiring; no HAT data plus the `m17-sx1255-hat` marker → `board=auto`.

## Risks and open questions

| Risk | What decides it |
| --- | --- |
| CPU on the Zero 2 W (FerroSpot's floor board). m17-gateway receives at ~21 % of one core; MMDVM-Multi + MMDVM-IQ + host at 250 kSa/s is likely more | Phase 3 measurements |
| DMR duplex timing in a rootless container without real-time scheduling | Phase 4 duplex DMR runs, with and without CPU pinning |
| TX carrier: MMDVM-Multi places the LO 12.5 kHz below channel 1; neither stack corrects TX DC | Phase 4 spectrum comparison |
| Maintenance: `m17-integration` branches of MMDVM-Multi/IQ/Host are kg5iru forks; G4KLX upstream doesn't carry M17 | Use only MMDVM-Multi and MMDVM-IQ from the forks; keep G4KLX MMDVM-Host and m17-gateway as the hosts |
| Mode capability reporting: FerroSpot derives modes from the modem; MMDVM-IQ reports protocol 2 capabilities | Check its `GET_VERSION` capability bits against FerroSpot's mode model |

## Suggested order

1. Run the [test plan](TEST_PLAN.md) phases 1–3 on one channel with the
   `m17-integration` MMDVM-Host, to prove the radio path on EEPROM and
   no-EEPROM boards.
2. Swap the host for FerroSpot's pinned G4KLX MMDVM-Host over UDP for DMR and
   YSF (receive, then TX with the licensee's go).
3. Prove m17-gateway on an MMDVM-IQ channel (socat bridge first; propose the
   UDP transport upstream if it works).
4. Only then open a FerroSpot decision for `kind = "sx1255-iq"`.
