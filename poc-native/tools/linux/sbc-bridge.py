#!/usr/bin/env python3
"""sbc-bridge - Steel Battalion Controller (0A7B:D000) for Steelbound under Wine/Proton.

Wine's winusb.dll is a stub, so Steelbound cannot open the controller through WinUSB there.
This helper reads the controller on the Linux side with libusb and passes its raw reports to
Steelbound over UDP on 127.0.0.1. Steelbound decodes them exactly like on Windows, so all
buttons, the gear lever, the tuner dial, the pedals and the LEDs work. No compile step:
Python 3 + the system libusb-1.0 (libusb-1.0-0, present on Ubuntu/Mint) only.

It also takes the controller away from the kernel's xpad driver (which would otherwise treat
it as a plain gamepad) and gives it back on exit.

Contributed by galacticlemonade (community fork), GPL-3.0-or-later like the rest of Steelbound.
Unofficial: not part of the release package and not covered by official support.

Usage:
  sbc-bridge.py              run the bridge (Ctrl+C to stop)
  sbc-bridge.py --monitor    also print every report (check the controller without the game)
  sbc-bridge.py --idle-exit  quit a minute after the launcher and the game have closed (for launch scripts)
  sbc-bridge.py --fake       no controller: send a synthetic one (testing)

Protocol (datagrams, each "SBC1" + type byte + payload), Steelbound side: input_sbc_usb.c
  game -> bridge  'H'               hello/keepalive (>= 1/s); answered with 'I', 'W' or 'N'
                  'O' + 22 bytes    LED report, sent to the controller unchanged
  bridge -> game  'I' + n bytes     raw IN report (n <= 32), on every change and on 'H'
                  'W'               controller open, no report yet (it only reports changes)
                  'N'               bridge running, but no controller plugged in
"""
import argparse
import ctypes
import ctypes.util
import os
import signal
import socket
import struct
import sys
import threading
import time

VID, PID = 0x0A7B, 0xD000
DEFAULT_PORT = 47321


def env_port():
    """STEELBOUND_SBC_BRIDGE_PORT if it is a valid port, otherwise the default."""
    v = os.environ.get("STEELBOUND_SBC_BRIDGE_PORT", "").strip()
    if v.isdigit() and 0 < int(v) < 65536:
        return int(v)
    return DEFAULT_PORT


PORT = env_port()
MAGIC = b"SBC1"
IN_LEN, OUT_LEN, RAW_MAX = 26, 22, 32
IDLE_EXIT_S = 60          # --idle-exit: quit this long after the last Steelbound process / hello
IDLE_START_S = 300        # --idle-exit: never quit earlier than this after starting (slow Proton start)
STEELBOUND_EXES = {b"steelbound.exe", b"sb_ldr.exe", b"sb_launcher.exe"}

LIBUSB_ERROR_TIMEOUT = -7
LIBUSB_ERROR_NO_DEVICE = -4
LIBUSB_ERROR_ACCESS = -3
LIBUSB_ERROR_BUSY = -6
LIBUSB_ERROR_IO = -1
LIBUSB_ERROR_PIPE = -9
GONE = (LIBUSB_ERROR_NO_DEVICE, LIBUSB_ERROR_IO)  # anything else: log and keep reading
CLIENT_TTL = 3.0          # a Steelbound socket counts as connected this long after its last hello

# Button names bi0..38 (same order as Steelbound's sbc_test.c), for --monitor
BUTTONS = ("MainWeapon Fire LockOn Eject CockpitHatch Ignition Start OpenClose MapZoomInOut ModeSelect "
           "SubMonitor MainMonZoomIn MainMonZoomOut FSS Manipulator LineColorChange Washing Extinguisher "
           "Chaff TankDetach Override NightScope F1 F2 F3 MainWeaponControl SubWeaponControl MagazineChange "
           "Comm1 Comm2 Comm3 Comm4 Comm5 SightChange Tog:FilterControl Tog:OxygenSupply Tog:FuelFlowRate "
           "Tog:BufferMaterial Tog:VTLocation").split()
GEARS = {7: "R", 8: "N", 9: "1", 10: "2", 11: "3", 12: "4", 13: "5"}


def describe(r):
    """Readable summary of one IN report (layout as in Steelbound's sbc_usb_parse_report)."""
    if len(r) < IN_LEN or r[0] != 0 or r[1] != IN_LEN:
        return "UNEXPECTED report (len %d): %s" % (len(r), r.hex(" "))
    bits = r[2] | r[3] << 8 | r[4] << 16 | r[5] << 24 | (r[6] & 0x7F) << 32
    pressed = [n for i, n in enumerate(BUTTONS) if bits >> i & 1]
    sb = lambda v: v - 256 if v > 127 else v
    return ("aim %3d,%3d  rot %4d  sight %4d,%4d  pedals L%3d M%3d R%3d  tuner %2d  gear %s  buttons: %s"
            % (r[9], r[11], sb(r[13]), sb(r[15]), sb(r[17]), r[19], r[21], r[23], r[24] & 15,
               GEARS.get(r[25], "?%d" % r[25]), " ".join(pressed) or "-"))


def steelbound_running():
    """True if a Steelbound launcher or game process runs (Wine shows them as C:\\...\\<name>.exe)."""
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % d, "rb") as f:
                a0 = f.read(1024).split(b"\0", 1)[0]
        except OSError:
            continue
        if a0.replace(b"\\", b"/").rsplit(b"/", 1)[-1].lower() in STEELBOUND_EXES:
            return True
    return False


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


class Usb:
    """Minimal libusb-1.0 wrapper (synchronous API, thread-safe in libusb)."""

    def __init__(self):
        name = ctypes.util.find_library("usb-1.0") or "libusb-1.0.so.0"
        try:
            self.lib = lib = ctypes.CDLL(name)
        except OSError:
            sys.exit("libusb-1.0 not found. Install it:  sudo apt install libusb-1.0-0")
        vp, i, u8p, ip = ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_ubyte), ctypes.POINTER(ctypes.c_int)
        lib.libusb_init.argtypes = [ctypes.POINTER(vp)]
        lib.libusb_open_device_with_vid_pid.argtypes = [vp, ctypes.c_uint16, ctypes.c_uint16]
        lib.libusb_open_device_with_vid_pid.restype = vp
        lib.libusb_close.argtypes = [vp]
        lib.libusb_set_auto_detach_kernel_driver.argtypes = [vp, i]
        lib.libusb_claim_interface.argtypes = [vp, i]
        lib.libusb_release_interface.argtypes = [vp, i]
        lib.libusb_interrupt_transfer.argtypes = [vp, ctypes.c_ubyte, u8p, i, ip, ctypes.c_uint]
        lib.libusb_control_transfer.argtypes = [vp, ctypes.c_uint8, ctypes.c_uint8, ctypes.c_uint16,
                                                ctypes.c_uint16, u8p, ctypes.c_uint16, ctypes.c_uint]
        lib.libusb_clear_halt.argtypes = [vp, ctypes.c_ubyte]
        lib.libusb_error_name.argtypes = [i]
        lib.libusb_error_name.restype = ctypes.c_char_p
        lib.libusb_get_device_list.argtypes = [vp, ctypes.POINTER(ctypes.POINTER(vp))]
        lib.libusb_get_device_list.restype = ctypes.c_ssize_t
        lib.libusb_free_device_list.argtypes = [ctypes.POINTER(vp), i]
        lib.libusb_get_device_descriptor.argtypes = [vp, ctypes.c_char_p]
        self.ctx = vp()
        rc = lib.libusb_init(ctypes.byref(self.ctx))
        if rc:
            sys.exit("libusb_init failed: %s" % self.err(rc))

    def err(self, rc):
        return self.lib.libusb_error_name(rc).decode()

    def present(self):
        """True if a 0A7B:D000 is on the bus (even if it cannot be opened)."""
        lst = ctypes.POINTER(ctypes.c_void_p)()
        n = self.lib.libusb_get_device_list(self.ctx, ctypes.byref(lst))
        found = False
        desc = ctypes.create_string_buffer(18)
        for k in range(max(n, 0)):
            if self.lib.libusb_get_device_descriptor(lst[k], desc) == 0:
                vid, pid = struct.unpack_from("<HH", desc.raw, 8)
                found = found or (vid, pid) == (VID, PID)
        if n >= 0:
            self.lib.libusb_free_device_list(lst, 1)
        return found

    def transfer(self, h, ep, data, length, timeout_ms):
        buf = (ctypes.c_ubyte * length).from_buffer_copy(data.ljust(length, b"\0")) if data else (ctypes.c_ubyte * length)()
        got = ctypes.c_int(0)
        rc = self.lib.libusb_interrupt_transfer(h, ep, buf, length, ctypes.byref(got), timeout_ms)
        return rc, bytes(buf[:got.value])


class Controller:
    def __init__(self, usb):
        self.usb, self.h, self.ep_in, self.ep_out = usb, None, 0x82, 0x01

    def open(self):
        lib = self.usb.lib
        h = lib.libusb_open_device_with_vid_pid(self.usb.ctx, VID, PID)
        if not h:
            return False
        lib.libusb_set_auto_detach_kernel_driver(h, 1)  # take it from xpad, give it back on release
        rc = lib.libusb_claim_interface(h, 0)
        if rc:
            log("cannot claim the controller: %s" % self.usb.err(rc))
            lib.libusb_close(h)
            return False
        self.h = h
        self._find_endpoints()
        self.initial = self._get_report()
        log("initial state via GET_REPORT: %s" % (self.initial.hex(" ") if self.initial else "none (normal)"))
        log("controller opened (IN 0x%02x, OUT 0x%02x)" % (self.ep_in, self.ep_out))
        return True

    def _find_endpoints(self):
        """Interrupt endpoints of interface 0 from the configuration descriptor (like the WinUSB path)."""
        buf = (ctypes.c_ubyte * 512)()
        n = self.usb.lib.libusb_control_transfer(self.h, 0x80, 6, 0x0200, 0, buf, 512, 1000)
        if n <= 0:
            return
        d, pos, iface, ep_in, ep_out = bytes(buf[:n]), 0, -1, 0, 0
        while pos + 2 <= len(d) and d[pos] >= 2:
            ln, typ = d[pos], d[pos + 1]
            if typ == 4 and ln >= 9:
                iface = d[pos + 2] if d[pos + 3] == 0 else -1
            elif typ == 5 and ln >= 7 and iface == 0 and d[pos + 3] & 3 == 3:
                addr, mps = d[pos + 2], struct.unpack_from("<H", d, pos + 4)[0]
                if addr & 0x80 and mps >= IN_LEN and not ep_in:
                    ep_in = addr
                elif not addr & 0x80 and mps >= OUT_LEN and not ep_out:
                    ep_out = addr
            pos += ln
        self.ep_in, self.ep_out = ep_in or self.ep_in, ep_out or self.ep_out

    def _get_report(self):
        """Current state via GET_REPORT (XID class request), so the game gets it before the first change."""
        buf = (ctypes.c_ubyte * RAW_MAX)()
        n = self.usb.lib.libusb_control_transfer(self.h, 0xA1, 0x01, 0x0100, 0, buf, IN_LEN, 200)
        return bytes(buf[:n]) if n >= IN_LEN else b""

    def read(self):
        if getattr(self, "initial", b""):
            data, self.initial = self.initial, b""
            return 0, data
        return self.usb.transfer(self.h, self.ep_in, None, RAW_MAX, 100)

    def write(self, rep):
        if self.h:
            rc, _ = self.usb.transfer(self.h, self.ep_out, rep, OUT_LEN, 500)
            return rc

    def close(self):
        if self.h:
            self.usb.lib.libusb_release_interface(self.h, 0)
            self.usb.lib.libusb_close(self.h)
            self.h = None


class FakeController:
    """Synthetic controller for testing without hardware: walks through the buttons and the gears."""

    def __init__(self):
        self.h, self.t0, self.leds = True, time.monotonic(), b""

    def open(self):
        log("fake controller active")
        return True

    def read(self):
        time.sleep(0.05)
        k = int((time.monotonic() - self.t0) * 2)
        r = bytearray(IN_LEN)
        r[1] = IN_LEN
        bit = k % 39
        r[2 + bit // 8] |= 1 << (bit % 8)
        r[9] = r[11] = 0x80
        r[24] = k % 13
        r[25] = 9 + k % 5
        return 0, bytes(r)

    def write(self, rep):
        if rep != self.leds:
            self.leds = rep
            log("LED report " + rep.hex())
        return 0

    def close(self):
        pass


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--monitor", action="store_true", help="print every controller report")
    ap.add_argument("--idle-exit", action="store_true", help="quit when Steelbound has been gone for a while")
    ap.add_argument("--fake", action="store_true", help="synthetic controller (no hardware)")
    a = ap.parse_args()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("127.0.0.1", PORT))
    except OSError:
        if a.idle_exit:
            return 0  # already running (started by an earlier launch)
        sys.exit("port %d is in use - is sbc-bridge already running?" % PORT)

    usb = None if a.fake else Usb()
    dev = FakeController() if a.fake else Controller(usb)
    lock = threading.Lock()
    st = {"clients": {}, "seen": 0.0, "last": b"", "stop": False}
    stats = {"reports": 0, "timeouts": 0, "odd": 0, "errors": 0}
    started = time.monotonic()

    def to_client(pkt):
        """Send to every Steelbound socket that said hello recently (launcher and game may both listen)."""
        now = time.monotonic()
        with lock:
            cl = [c for c, t in st["clients"].items() if now - t < CLIENT_TTL]
        for c in cl:
            try:
                sock.sendto(pkt, c)
            except OSError:
                pass

    def usb_loop():
        warned = 0
        while not st["stop"]:
            if not dev.h:
                if dev.open():
                    warned = 0
                    continue
                if time.monotonic() - warned > 30:
                    warned = time.monotonic()
                    if usb and usb.present():
                        log("controller found but cannot be opened: no permission? "
                            "Install the udev rule (see README.md) and re-plug it.")
                    else:
                        log("waiting for the controller (0A7B:D000) ...")
                time.sleep(1)
                continue
            rc, data = dev.read()
            if rc == LIBUSB_ERROR_TIMEOUT:
                stats["timeouts"] += 1
                continue
            if rc and rc not in GONE:
                stats["errors"] += 1
                log("USB read error %s (still reading)" % usb.err(rc))
                if rc == LIBUSB_ERROR_PIPE:
                    usb.lib.libusb_clear_halt(dev.h, dev.ep_in)
                time.sleep(0.05)
                continue
            if not rc and len(data) < IN_LEN:
                stats["odd"] += 1
                if a.monitor:
                    log("short packet ignored (len %d): %s" % (len(data), data.hex(" ")))
                continue
            if rc:
                log("controller disconnected (%s)" % usb.err(rc))
                dev.close()
                with lock:
                    st["last"] = b""
                to_client(MAGIC + b"N")
                continue
            with lock:
                changed = data != st["last"]
                st["last"] = data
            stats["reports"] += 1
            if changed:
                to_client(MAGIC + b"I" + data)
                if a.monitor:
                    log(describe(data))

    t = threading.Thread(target=usb_loop, daemon=True)
    t.start()

    def stop(*_):
        st["stop"] = True
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    log("sbc-bridge listening on 127.0.0.1:%d" % PORT)
    sock.settimeout(1.0)
    next_stats = time.monotonic() + 10
    alive, next_check = started, 0.0
    try:
        while True:
            try:
                pkt, addr = sock.recvfrom(64)
            except socket.timeout:
                pkt, addr = b"", None
            now = time.monotonic()
            if pkt[:4] == MAGIC and len(pkt) >= 5:
                typ = pkt[4:5]
                if typ == b"H":
                    with lock:
                        new = now - st["clients"].get(addr, -99.0) > CLIENT_TTL
                        for c in [c for c, t in st["clients"].items() if now - t > 60]:
                            del st["clients"][c]  # sockets of closed launcher/game instances
                        st["clients"][addr] = st["seen"] = now
                        last = st["last"]
                    if new:
                        log("Steelbound connected from %s:%d" % addr)
                    sock.sendto(MAGIC + (b"I" + last if last else b"W" if dev.h else b"N"), addr)
                elif typ == b"O" and len(pkt) >= 5 + OUT_LEN and now - st["clients"].get(addr, -99.0) < CLIENT_TTL:
                    # LED reports only from a client that said hello (no stray local senders)
                    rc = dev.write(pkt[5:5 + OUT_LEN])
                    if rc and a.monitor:
                        log("LED write failed: %s" % usb.err(rc))
            if a.monitor and now >= next_stats:
                next_stats = now + 10
                with lock:
                    ncl = sum(1 for t in st["clients"].values() if now - t < CLIENT_TTL)
                log("last 10 s: %d reports, %d idle polls, %d short packets, %d errors; %d Steelbound connection(s); "
                    "controller %s" % (stats["reports"], stats["timeouts"], stats["odd"], stats["errors"], ncl,
                                       "open" if dev.h else "not open"))
                for k in stats:
                    stats[k] = 0
            if a.idle_exit and now >= next_check:
                # Stay while Steelbound runs, even when it does not talk to the bridge (launcher idle).
                next_check = now + 5
                with lock:
                    seen = st["seen"]
                if now - seen < IDLE_EXIT_S or steelbound_running():
                    alive = now
                if now - alive > IDLE_EXIT_S and now - started > IDLE_START_S:
                    log("Steelbound closed - exiting")
                    break
    except KeyboardInterrupt:
        pass
    st["stop"] = True
    t.join(timeout=1)
    dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
