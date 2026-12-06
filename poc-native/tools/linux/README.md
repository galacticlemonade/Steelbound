# Steel Battalion Controller on Linux (Wine / Proton)

Under Wine the original controller cannot be opened through WinUSB, because Wine's `winusb.dll`
is only a stub. `sbc-bridge.py` reads the controller on the Linux side with libusb instead and
passes its raw reports to Steelbound over UDP on `127.0.0.1:47321`. Steelbound decodes them
exactly as on Windows, so every control works: all buttons and toggle switches, the gear lever,
the tuner dial, the pedals, both sticks and the LEDs.

The bridge also takes the controller away from the kernel's `xpad` driver while it runs (that
driver would otherwise treat it as an ordinary gamepad with only a few buttons) and gives it back
when it exits.

No Zadig, no driver install, nothing to compile: Python 3 and the system libusb-1.0 only.

How to run Steelbound itself under Proton/Wine (Steam, umu-launcher, Lutris, Heroic, Bottles) and what its
start diagnostics record: [PROTON.md](PROTON.md).

> **Unofficial.** This is a community contribution by
> [galacticlemonade](https://github.com/galacticlemonade) (GPL-3.0-or-later, like the rest of
> Steelbound). It is not part of the release package and not officially supported; it lives
> here so it does not get lost. Feedback and fixes are welcome.

## Setup (once)

1. Get the files. The release ZIP does not include them, so download them from this folder into
   a folder of your own (any place works; the commands below use `~/.local/share/steelbound-sbc`):

   ```bash
   mkdir -p ~/.local/share/steelbound-sbc && cd ~/.local/share/steelbound-sbc
   for f in sbc-bridge.py 60-steel-battalion-controller.rules README.md; do
     curl -fLO "https://raw.githubusercontent.com/Greevee-Lab/Steelbound/main/poc-native/tools/linux/$f"
   done
   ```

   Run the next commands in that folder. To update later, run the same commands again.

2. Allow your user to open the controller without sudo:

   ```bash
   sudo cp 60-steel-battalion-controller.rules /etc/udev/rules.d/
   sudo udevadm control --reload-rules && sudo udevadm trigger
   ```

   Then unplug the controller's USB adapter and plug it back in.

3. Check that the controller is seen (press buttons, move the sticks; Ctrl+C to stop):

   ```bash
   python3 sbc-bridge.py --monitor
   ```

   If it says `libusb-1.0 not found`: `sudo apt install libusb-1.0-0`. Every 10 seconds it also
   prints a summary line (reports, errors, Steelbound connections); see "Troubleshooting" below.

4. In the Steelbound launcher, turn on **Original controller (USB)** (setting `sbc_usb=1`).

## Playing

The bridge has to run while Steelbound runs. Steelbound finds it on its own under Wine/Proton,
and the launcher and the game can both use it at the same time. The controller can be unplugged
and plugged in again during play, as on Windows. Pick one way to start it:

**A. With every login (simplest; works with Steam, umu, Lutris, Heroic, Bottles, ...).**
The bridge then always runs in the background and waits for the controller and for Steelbound:

```bash
mkdir -p ~/.config/autostart
cat > ~/.config/autostart/steelbound-sbc-bridge.desktop <<EOF
[Desktop Entry]
Type=Application
Name=Steelbound controller bridge
Exec=python3 $HOME/.local/share/steelbound-sbc/sbc-bridge.py
NoDisplay=true
EOF
setsid python3 ~/.local/share/steelbound-sbc/sbc-bridge.py >/dev/null 2>&1 </dev/null &
```

The last line starts it right away, so you don't have to log out first. While it runs, other
programs don't see the controller as a gamepad. To turn this off, delete
`~/.config/autostart/steelbound-sbc-bridge.desktop` and log out and back in.

**B. From your own launch script.** Add this line before the line that starts Proton/Wine:

```bash
setsid python3 ~/.local/share/steelbound-sbc/sbc-bridge.py --idle-exit >/dev/null 2>&1 </dev/null &
```

`--idle-exit` keeps the bridge running while the launcher or the game is open (even on the
launcher's menus), quits it a minute after both have closed, and does nothing if a bridge is
already running.

**C. By hand:** `python3 sbc-bridge.py` in a terminal, before or while Steelbound runs.

## Options

| Environment variable | Where | Meaning |
|---|---|---|
| `STEELBOUND_SBC_BRIDGE` | Steelbound (Wine side) | unset: bridge used automatically under Wine only. `0`/`off`: never. `1`/`on`: also on Windows. `<port>` or `127.x.y.z:<port>`: other loopback address (other addresses are refused; the bridge only listens on 127.0.0.1). |
| `STEELBOUND_SBC_BRIDGE_PORT` | sbc-bridge.py | listening port (default 47321) |

`sbc-bridge.py --fake` sends a synthetic controller (cycles through the buttons, tuner and gears)
for testing without hardware.

## Checking it

With the original controller turned on, the in-game feedback report (F11) contains a line
`controller bridge: ...` (in the log: `CTRL: SBC-Bridge ...`), for example
`bridge=auto (wine) target=127.0.0.1:47321 state=connected opens=1`. `state=no answer` means the
bridge is not running; `helper running, no controller` means it runs but sees no controller.

## Troubleshooting

Stop a running bridge first (`pkill -f sbc-bridge.py`), then run `python3 sbc-bridge.py --monitor`:

| It prints | Meaning / what to do |
|---|---|
| `waiting for the controller (0A7B:D000) ...` | Linux does not see the controller. Check the USB adapter; `lsusb` should list `0a7b:d000`. |
| `controller found but cannot be opened: no permission?` | Install the udev rule (setup step 2), then unplug and replug the adapter. |
| `port 47321 is in use - is sbc-bridge already running?` | Another bridge is running (for example from autostart). Stop it as above. |
| buttons and axes appear, but Steelbound does not react | Turn on **Original controller (USB)** in the launcher, and check the `controller bridge:` line above. |
| `USB read error ... (still reading)` or short packets in the summary | Usually harmless glitches of the USB adapter; the bridge keeps reading. If input stops, try another USB port. |
