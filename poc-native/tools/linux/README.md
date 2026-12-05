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

## Setup (once)

1. Allow your user to open the controller without sudo:

   ```bash
   sudo cp 60-steel-battalion-controller.rules /etc/udev/rules.d/
   sudo udevadm control --reload-rules && sudo udevadm trigger
   ```

   Then unplug the controller's USB adapter and plug it back in.

2. Check that the controller is seen (press buttons, move the sticks; Ctrl+C to stop):

   ```bash
   python3 sbc-bridge.py --monitor
   ```

   If it says `libusb-1.0 not found`: `sudo apt install libusb-1.0-0`.

3. In the Steelbound launcher, turn on the original controller (setting `sbc_usb=1`).

## Playing

Start the bridge before (or while) Steelbound runs:

```bash
python3 sbc-bridge.py
```

Steelbound finds it on its own when it runs under Wine/Proton. The controller can be unplugged
and plugged in again during play, as on Windows.

To start it automatically with the game, add this line to your launch script before the line
that starts Proton/Wine (`--idle-exit` keeps it running while Steelbound runs, quits it a minute after Steelbound closes, and does nothing
if a bridge is already running):

```bash
setsid python3 /path/to/sbc-bridge.py --idle-exit >/dev/null 2>&1 </dev/null &
```

## Options

| Environment variable | Where | Meaning |
|---|---|---|
| `STEELBOUND_SBC_BRIDGE` | Steelbound (Wine side) | unset: bridge used automatically under Wine only. `0`/`off`: never. `1`/`on`: also on Windows. `<port>` or `<a.b.c.d>:<port>`: other address. |
| `STEELBOUND_SBC_BRIDGE_PORT` | sbc-bridge.py | listening port (default 47321) |

`sbc-bridge.py --fake` sends a synthetic controller (cycles through the buttons, tuner and gears)
for testing without hardware.
