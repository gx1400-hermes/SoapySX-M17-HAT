# Setting up a DixieDMR station

The radio image starts with the HAT off, no callsign and no transmitter. Work through this in order, with a rated dummy load on the transmit port until the last step. You need an amateur licence, and frequencies that suit your band plan.

## 1. Network before first boot (optional)

Wired Ethernet uses DHCP without any setup. For Wi-Fi, put the flashed card in a Linux computer, mount its only partition and run, from this repository:

    sudo mount /dev/sdX1 /mnt
    sudo python3 scripts/preload-network.py --root /mnt --ssid "My Wi-Fi" --country US
    sudo umount /mnt

Check the device name with `lsblk` first. The tool also sets a static address; see `--help`. Then boot the card and log in with SSH to finish Armbian's own first-login setup (root password, user). Do that promptly and on a network you trust, since the card has Armbian's default password until then.

## 2. Turn on the HAT

    sudo dixiedmr-hat enable m17          (or sxceiver-v1.0, sxceiver-v1.1)
    sudo poweroff

Fit the HAT with the power off, start the board, then check:

    sudo dixiedmr-hat status
    sudo dixiedmr-preflight

## 3. Describe the station

    sudo cp -n /usr/share/dixiedmr/station.example.ini /etc/dixiedmr/station.ini
    sudo chmod 600 /etc/dixiedmr/station.ini
    sudoedit /etc/dixiedmr/station.ini
    sudo dixiedmr-configure --check
    sudo dixiedmr-configure

It prints the channel plan and the commands to start each part. `mmdvm.target` is the one that transmits.

## 4. Things to know

- The SX1255 radiates a weak carrier 12.5 kHz below channel 1 whenever it transmits. Keep the mixer gain high (28), which keeps that carrier well below the signal, and filter the output.
- Cooling: a bare A733 in a closed case under the HAT reached 85 degrees C with seven channels. Leave air around the gap between the boards, or use a fan and a heatsink.
- Dashboard: port 9108. It has no login. By default it only answers on the board itself; use `ssh -L 9108:127.0.0.1:9108 user@board`.
- `mmdvm-stall-watchdog` restarts the stack if the sample stream freezes, at most three times in six hours. It does nothing while the stack is stopped.
- Reflector lists are downloaded daily (`dixiedmr-hosts.timer`).
- Callsign lookup by DMR ID needs your own RadioID API token, as one line `X-API-Token: <token>` in `/etc/update-dmrids/radioid-header` (mode 600). Without it, IDs are shown as numbers.
- Do not run `tools/run-seven-channel.py` from the source tree at the same time: both use the same radio.
