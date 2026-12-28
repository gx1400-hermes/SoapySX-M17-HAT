# AllStar on the FM channel

These settings come from a working station: a Raspberry Pi 4 with an
SXceiver-profile SX1255 HAT (38.4 MHz reference) running seven channels, with
channel 7 in FM linked over USRP to an AllStarLink 3 node on another machine.
They are starting points for your own station, not calibration values.

## 1. The AllStarLink node

Install ASL3 and register a node number, then add the stanzas in
[`rpt.conf.example`](rpt.conf.example) to `/etc/asterisk/rpt.conf`. The
`rxchannel` line is the only link between the node and FMGateway. Keep your
`iax.conf` and `extensions.conf` as ASL3 sets them up; they hold your node's
passwords and stay out of Git.

## 2. FMGateway

Set `usrp = yes` in the FM channel's section of `station.ini`, then run
`dixiedmr-configure`. With the node on the same machine, nothing else is
needed: FMGateway listens on UDP 34001 and sends to UDP 32001 on 127.0.0.1.

With the node on another machine, edit `[USRP Network]` in
`/etc/mmdvm/FMGateway-<n>.ini` after each `dixiedmr-configure` run, because the
generator writes local addresses:

```ini
[USRP Network]
LocalAddress=<this machine's address>
LocalPort=32001
RemoteAddress=<the ASL3 machine's address>
RemotePort=34001
```

and write the node's line as `rxchannel = USRP/<this machine's address>:32001:34001`.
Allow UDP 32001 and 34001 between the two machines.

## 3. FM channel settings in MMDVM-Host

These values in the FM channel's `MMDVM-Host-<n>.ini` made the link sound
clean on the working station. The templates in `templates/MMDVM-Host.ini`
ship upstream defaults, so change them there to use them on every run.

| Section | Key | Template | Working station | Effect |
|---|---|---:|---:|---|
| `[FM]` | `AccessMode` | `1` | `2` | CTCSS access with COS |
| `[FM]` | `LinkMode` | `0` | `1` | turns off most of MMDVM-Host's repeater logic |
| `[FM]` | `ExtAudioBoost` | `1` | `2` | louder audio from AllStar onto RF |
| `[FM]` | `CTCSSFrequency` | `88.4` | `107.2` | set by `ctcss` in `station.ini` |
| `[FM Network]` | `TXAudioGain` | `1.0` | `2.0` | louder RF audio towards AllStar |
| `[FM Network]` | `RXAudioGain` | `1.0` | `1.0` | unchanged |
| `[General]` | `RFModeHang`, `NetModeHang` | `10`, `3` | `20`, `20` | stays in FM longer between overs |

The working station's modem levels, in `[Modem]` of the same file, were
`TXDelay=50`, `TXLevel=83` and `FMTXLevel=80`.

## 4. SX1255 gains for a 38.4 MHz HAT

The same station ran MMDVM-Multi at `sample_rate = 300000` with RX LNA 24 dB,
RX PGA 10 dB, TX DAC 3 dB, TX mixer 28 dB and `DigitalGain=35`. In
`station.ini` that is:

```ini
sample_rate = 300000
rx_lna_gain_db = 24
rx_pga_gain_db = 10
tx_dac_gain_db = 3
tx_mixer_gain_db = 28
```
