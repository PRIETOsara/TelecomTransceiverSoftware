#!/usr/bin/env python3
# QSFP (SFF-8636) live monitor + control for the BBB.
# Usage: sudo python3 qsfp_rw.py
# The screen refreshes every second. Type a command and press Enter to change a value.
# Press ESC (or Ctrl+C) to quit.

import smbus
import math
import time
import curses
import threading

BUS = 2
ADDRESS = 0x50
PAGE_SELECT = 127   # byte 127 selects which upper page (128-255) is visible
REFRESH = 1.0       # seconds between readings
I2C_TIMEOUT = 2.0   # seconds before an I2C operation is considered stuck

RX_AMP = {0: "100-400mV", 1: "300-600mV", 2: "400-800mV", 3: "600-1200mV"}

# Per-lane on/off controls: name -> (page, byte, bit of lane 1, inverted, description)
#   inverted=True means the bit in memory is a "disable" bit (1 = function OFF)
CONTROLS = {
    'txdis': (0, 86,  0, False, "Tx disable"),
    'rxdis': (3, 241, 4, False, "Rx output disable"),
    'txsq':  (3, 240, 0, True,  "Tx squelch"),
    'rxsq':  (3, 240, 4, True,  "Rx squelch"),
    'txcdr': (0, 98,  4, False, "Tx CDR"),
    'rxcdr': (0, 98,  0, False, "Rx CDR"),
}

HELP = [
    "Commands (lane = 1-4, a list like 1,3, or 'all'):",
    "  txdis|rxdis|txsq|rxsq|txcdr|rxcdr <lane> on|off     e.g. txdis 1 on",
    "  rxamp <lane> 0-3      0=100-400 1=300-600 2=400-800 3=600-1200 mV",
    "  swreset yes           software reset (Page 00h byte 93 bit 7)",
    "  r <page> <byte>       w <page> <byte> <value>       dump       help",
    "  ESC or Ctrl+C = quit",
]


# ---------------------------------------------------------------- I2C timeout guard
# smbus calls can block inside the kernel if the bus gets stuck (SDA held low).
# Each I2C operation runs in a worker thread; if it does not finish in time the
# screen keeps working and shows a warning. Only one worker runs at a time, so a
# stuck call does not pile up more blocked threads behind it.
_worker = None

def i2c_call(func, *args, timeout=I2C_TIMEOUT):
    global _worker
    if _worker is not None and _worker.is_alive():
        raise IOError("I2C still stuck from a previous call (check module / bus)")
    result = {}

    def run():
        try:
            result['value'] = func(*args)
        except Exception as e:
            result['error'] = e

    _worker = threading.Thread(target=run, daemon=True)
    _worker.start()
    _worker.join(timeout)
    if _worker.is_alive():
        raise IOError("I2C not responding after %.1f s (bus stuck?)" % timeout)
    if 'error' in result:
        raise result['error']
    return result['value']


# ---------------------------------------------------------------- low-level I2C
def read_bytes(bus, offset, length):
    data = []
    while length > 0:
        count = min(length, 32)
        chunk = bus.read_i2c_block_data(ADDRESS, offset, count)
        data.extend(chunk)
        offset += count
        length -= count
    return data

def read_page(bus, page, offset, length):
    """Read from an upper page (offset >= 128). Always returns to page 0."""
    if offset >= 128 and page != 0:
        bus.write_byte_data(ADDRESS, PAGE_SELECT, page)
        time.sleep(0.01)
    try:
        return read_bytes(bus, offset, length)
    finally:
        if offset >= 128 and page != 0:
            bus.write_byte_data(ADDRESS, PAGE_SELECT, 0)

def write_byte(bus, page, offset, value):
    """Write one byte and read it back to check it was applied."""
    if offset >= 128 and page != 0:
        bus.write_byte_data(ADDRESS, PAGE_SELECT, page)
        time.sleep(0.01)
    try:
        bus.write_byte_data(ADDRESS, offset, value & 0xFF)
        time.sleep(0.05)                       # give the module time to apply it
        readback = bus.read_byte_data(ADDRESS, offset)
    finally:
        if offset >= 128 and page != 0:
            bus.write_byte_data(ADDRESS, PAGE_SELECT, 0)
    return readback

def modify_bits(bus, page, offset, mask, bits):
    """Change only the bits in 'mask', keep the rest of the byte as it was."""
    old = read_page(bus, page, offset, 1)[0]
    new = (old & ~mask & 0xFF) | (bits & mask)
    readback = write_byte(bus, page, offset, new)
    result = "OK" if readback == new else "NOT APPLIED (read back 0x%02X)" % readback
    return "page %02Xh byte %d: 0x%02X -> 0x%02X %s" % (page, offset, old, new, result)


# ---------------------------------------------------------------- helpers
def u16(data, offset):
    return (data[offset] << 8) | data[offset + 1]

def ascii_field(data, start, length):
    # EEPROM text fields can contain NUL or other non-printable padding.
    raw = data[start:start+length]
    return ''.join(chr(x) if 32 <= x <= 126 else ' ' for x in raw).strip()

def parse_lanes(text):
    if text == 'all':
        return [0, 1, 2, 3]
    lanes = [int(x) - 1 for x in text.split(',')]
    if any(l < 0 or l > 3 for l in lanes):
        raise ValueError("lane must be 1-4")
    return lanes

def on_off(v):
    return "ON" if v else "off"


# ---------------------------------------------------------------- read
def status_lines(bus):
    lower = read_bytes(bus, 0, 128)
    upper = read_bytes(bus, 128, 128)
    p3 = read_page(bus, 3, 234, 8)              # page 03h bytes 234-241 (controls)

    temp = u16(lower, 22)
    if temp >= 32768:
        temp -= 65536

    lines = [
        "%s  %s  rev %s  SN %s  date %s      %s" % (
            ascii_field(upper, 20, 16), ascii_field(upper, 40, 16), ascii_field(upper, 56, 2),
            ascii_field(upper, 68, 16), ascii_field(upper, 84, 8), time.strftime("%H:%M:%S")),
        "Temperature: %.2f C    Supply voltage: %.4f V    LOS=0x%02X  Tx fault=0x%02X" % (
            temp / 256.0, u16(lower, 26) * 0.0001, lower[3], lower[4]),
        "",
        "Lane  RX power             TX bias    TxDis RxDis TxSq  RxSq  TxCDR RxCDR RxAmp",
    ]
    for lane in range(4):
        mw = u16(lower, 34 + lane * 2) * 0.0001
        dbm = "%6.2f dBm" % (10 * math.log10(mw)) if mw > 0 else "  no light"
        bias = u16(lower, 42 + lane * 2) * 0.002
        amp_byte = p3[4 + lane // 2]                       # bytes 238-239
        amp = (amp_byte >> 4) & 0xF if lane % 2 == 0 else amp_byte & 0xF
        lines.append("  %d   %.4f mW %s  %6.3f mA   %-5s %-5s %-5s %-5s %-5s %-5s %d %s" % (
            lane + 1, mw, dbm, bias,
            on_off((lower[86] >> lane) & 1),               # Tx disable
            on_off((p3[7] >> (4 + lane)) & 1),             # Rx output disable
            on_off(not (p3[6] >> lane) & 1),               # Tx squelch (stored as "disable")
            on_off(not (p3[6] >> (4 + lane)) & 1),         # Rx squelch (stored as "disable")
            on_off((lower[98] >> (4 + lane)) & 1),         # Tx CDR
            on_off((lower[98] >> lane) & 1),               # Rx CDR
            amp, RX_AMP.get(amp, "custom")))

    o193, o194 = upper[65], upper[66]                      # option bytes 193-194
    yn = lambda v: "yes" if v else "NO"
    lines += ["", "Module supports: TxSq=%s RxSq=%s RxDis=%s RxAmp=%s TxCDR=%s RxCDR=%s" % (
        yn(o194 & 0x02), yn(o194 & 0x08), yn(o194 & 0x04), yn(o193 & 0x01),
        yn(o194 & 0x80), yn(o194 & 0x40))]
    return lines


# ---------------------------------------------------------------- write
def set_control(bus, name, lanes, turn_on):
    page, offset, first_bit, inverted, desc = CONTROLS[name]
    mask = 0
    for lane in lanes:
        mask |= 1 << (first_bit + lane)
    bit_value = turn_on != inverted          # for "disable" bits, ON means writing 0
    return "%s %s: %s" % (desc, on_off(turn_on), modify_bits(bus, page, offset, mask, mask if bit_value else 0))

def set_rx_amp(bus, lanes, value):
    if not 0 <= value <= 15:
        raise ValueError("value must be 0-15 (normally 0-3)")
    for lane in lanes:
        offset = 238 + lane // 2                 # lanes 1,2 in byte 238; lanes 3,4 in 239
        if lane % 2 == 0:
            msg = modify_bits(bus, 3, offset, 0xF0, value << 4)   # lanes 1 and 3: upper nibble
        else:
            msg = modify_bits(bus, 3, offset, 0x0F, value)        # lanes 2 and 4: lower nibble
    return "Rx amplitude %d: %s" % (value, msg)

def run_command(bus, line):
    a = line.split()
    cmd = a[0].lower()
    if cmd in CONTROLS:
        return set_control(bus, cmd, parse_lanes(a[1]), a[2].lower() == 'on')
    if cmd == 'rxamp':
        return set_rx_amp(bus, parse_lanes(a[1]), int(a[2], 0))
    if cmd == 'swreset':
        if len(a) != 2 or a[1].lower() != 'yes':
            return "Software reset not run. Type: swreset yes"
        bus.write_byte_data(ADDRESS, PAGE_SELECT, 0)
        time.sleep(0.01)
        old = bus.read_byte_data(ADDRESS, 93)
        new = old | 0x80
        bus.write_byte_data(ADDRESS, 93, new)
        time.sleep(2.0)
        return "Software-reset bit requested (byte 93: 0x%02X -> 0x%02X). Check module status." % (old, new)
    if cmd == 'r':
        page, offset = int(a[1], 0), int(a[2], 0)
        return "page %02Xh byte %d = 0x%02X" % (page, offset, read_page(bus, page, offset, 1)[0])
    if cmd == 'w':
        page, offset, value = int(a[1], 0), int(a[2], 0), int(a[3], 0)
        return "written 0x%02X, read back 0x%02X" % (value, write_byte(bus, page, offset, value))
    if cmd == 'dump':
        data = read_bytes(bus, 0, 128) + read_bytes(bus, 128, 128) + read_page(bus, 3, 128, 128)
        with open("qsfp_dump.bin", "wb") as f:
            f.write(bytearray(data))
        return "Saved qsfp_dump.bin (%d bytes)" % len(data)
    return "Unknown command. Type 'help'."


# ---------------------------------------------------------------- live screen
def main(screen):
    bus = None
    try:
        bus = smbus.SMBus(BUS)
    except Exception as e:
        # Keep the terminal UI alive even if the adapter is unavailable at startup.
        startup_error = str(e)
    else:
        startup_error = None
    screen.timeout(100)              # check the keyboard every 100 ms
    typed, message, show_help = "", "Type a command and press Enter. ESC = quit.", False
    lines, next_read = [], 0
    if startup_error:
        lines = ["I2C unavailable: %s" % startup_error, "Check adapter / module; restart script to reconnect."]

    while True:
        # 1) read the module once per second
        if time.time() >= next_read:
            try:
                if bus is None:
                    raise IOError("I2C adapter is not open; restart the script after reconnecting")
                lines = i2c_call(status_lines, bus)
            except IOError as e:
                lines = ["I2C error: %s  (is the module inserted?)" % e,
                         "  last read: %s" % time.strftime("%H:%M:%S")]
            next_read = time.time() + REFRESH

        # 2) draw the screen
        screen.erase()
        height, width = screen.getmaxyx()
        visible_lines = lines + ([""] + HELP if show_help else [])
        for y, line_text in enumerate(visible_lines[:max(0, height - 3)]):
            safe_text = ''.join(ch if ch.isprintable() else ' ' for ch in str(line_text))
            try:
                screen.addnstr(y, 0, safe_text, max(0, width - 1))
            except curses.error:
                pass  # Ignore terminal resize / bottom-right-cell drawing errors.
        try:
            screen.addnstr(height - 2, 0, str(message), max(0, width - 1), curses.A_BOLD)
            screen.addnstr(height - 1, 0, "qsfp> " + typed, max(0, width - 1))
        except curses.error:
            pass
        screen.refresh()

        # 3) handle the keyboard
        key = screen.getch()
        if key == 27:                                  # ESC -> quit
            break
        elif key in (10, 13):                          # Enter -> run the command
            if typed.strip() == 'help':
                show_help = not show_help
            elif typed.strip():
                try:
                    if bus is None:
                        raise IOError("I2C adapter is not open; restart the script after reconnecting")
                    message = i2c_call(run_command, bus, typed.strip())
                except (ValueError, IndexError) as e:
                    message = "Bad command (%s). Type 'help'." % e
                except IOError as e:
                    message = "I2C error: %s" % e
                next_read = 0                          # refresh now to show the new value
            typed = ""
        elif key in (8, 127, curses.KEY_BACKSPACE):    # Backspace
            typed = typed[:-1]
        elif 32 <= key < 127:                          # normal character
            typed += chr(key)

    # Do not block on close if a worker is still stuck in the kernel
    if bus is not None and (_worker is None or not _worker.is_alive()):
        bus.close()

if __name__ == "__main__":
    try:
        curses.wrapper(main)
    except KeyboardInterrupt:
        pass