#!/usr/bin/env python3
"""Inject the inactive-DDC patch into AEON DRAM over HDMI DDC/CI (0xCC 0xF6/0xF4).

Volatile only: no SPI flash access of any kind. AC power cycle restores stock.
Patch bytes are derived from scripts/patch_and_repack.py and validated against
the stock dump before anything is sent.

Usage: ram_patch.py --dump dump/first2mb.bin --bus /dev/i2c-8 [--apply]
Without --apply it only prints the packets (dry run).
"""
import argparse, fcntl, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import patch_and_repack as p

I2C_SLAVE = 0x0703


def packet(sub, payload):
    n = 2 + len(payload)
    chk = 0x6E ^ 0x51 ^ (0x80 | n) ^ 0xCC ^ sub
    for b in payload:
        chk ^= b
    return bytes([0x51, 0x80 | n, 0xCC, sub, *payload, chk])


def build(dump):
    fw = open(dump, "rb").read()
    p.validate_stock_image(fw)
    stock = p.decompress_main(fw)
    patched = bytearray(stock)
    p.apply_allports_patch(patched)
    writes = []  # (addr, bytes) in safe order: cave first, hook last
    cave = p.CAVE_ADDR - p.DRAM_BASE
    hook = p.PATCH_CALLSITE - p.DRAM_BASE
    writes.append((p.CAVE_ADDR, bytes(patched[cave:cave + 32])))
    writes.append((p.PATCH_CALLSITE, bytes(patched[hook:hook + 4])))
    return writes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dump", required=True)
    ap.add_argument("--bus", default="/dev/i2c-8")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    writes = build(a.dump)
    pkts = []
    for addr, data in writes:
        for off in range(0, len(data), 16):
            chunk = data[off:off + 16]
            ad = addr + off
            f6 = packet(0xF6, list(ad.to_bytes(4, "little")))
            pkts += [f6, f6, packet(0xF4, list(chunk))]  # F6 twice per prior art
    for k in pkts:
        print(k.hex())
    if not a.apply:
        print("dry run only")
        return
    fd = os.open(a.bus, os.O_RDWR)
    fcntl.ioctl(fd, I2C_SLAVE, 0x37)
    for k in pkts:
        os.write(fd, k)
        time.sleep(0.02)
    os.close(fd)
    print("applied to RAM")


if __name__ == "__main__":
    main()
