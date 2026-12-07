#!/usr/bin/env python3
"""Patch and repack LG 27GL850 (MST9U5 / 27GL850_GN88A V3.3) SPI firmware
to keep DDC/CI polling active on all inputs (DP, HDMI-1, HDMI-2) even when
they are not the currently selected display source.
"""

import argparse
import os
import shutil
import struct
import subprocess
import tempfile
import zlib

DRAM_BASE = 0x00200000
AP_HDR_LEN = 0x3800
EXPECTED_AP_START = 0x00031080
EXPECTED_MERGE_END = 0x001E36B0
BIN_PKG_START = 0x001A0000

PATCH_CALLSITE = 0x002AC764
EXPECTED_ORIG_CALL = bytes.fromhex("e7fb8208")  # bg.jal 0x00288868
CAVE_ADDR = 0x00203800
POLL_FN = 0x00295F5B


def crc32_msb(data: bytes, init: int = 0, poly: int = 0x04C11DB7) -> int:
    """MSB-first (non-reflected) CRC-32 matching MStar MST9U5 BDMA CRC engine."""
    table = []
    for i in range(256):
        c = i << 24
        for _ in range(8):
            c = ((c << 1) ^ poly) & 0xFFFFFFFF if (c & 0x80000000) else ((c << 1) & 0xFFFFFFFF)
        table.append(c)
    crc = init
    for b in data:
        crc = ((crc << 8) ^ table[((crc >> 24) ^ b) & 0xFF]) & 0xFFFFFFFF
    return crc


def encode_bg_jal(pc: int, target: int) -> bytes:
    """Encode AEON 32-bit `bg.jal` (26-bit signed byte offset `(target - pc) << 1`)."""
    disp = target - pc
    if not (-0x800000 <= disp < 0x800000):
        raise ValueError(f"bg.jal displacement out of range: {pc:#x} -> {target:#x} ({disp:#x})")
    val = 0xE4000000 | ((disp << 1) & 0x03FFFFFE)
    return struct.pack(">I", val)


def decompress_main(fw: bytes) -> bytearray:
    """Reconstruct MAIN_00031080.bin directly from flash image."""
    ap_start, dram_base, _, ap_end = struct.unpack_from("<4I", fw, 0x11000)
    if ap_start != EXPECTED_AP_START or dram_base != DRAM_BASE:
        raise ValueError(f"Unexpected AP header: ap_start={ap_start:#x}, dram_base={dram_base:#x}")
    if fw[ap_start + 0x1147 : ap_start + 0x114A] != b"\xbe\xad\xde":
        raise ValueError("Missing MStar compression magic 0xDEADBE at 0x321c7")

    hdr = fw[ap_start : ap_start + AP_HDR_LEN]
    expected_uncomp_len = struct.unpack_from("<I", fw, ap_end - 6)[0]
    dec = zlib.decompressobj(wbits=-15)
    body = dec.decompress(fw[ap_start + AP_HDR_LEN : ap_end - 6]) + dec.flush()
    if len(body) != expected_uncomp_len:
        raise ValueError(
            f"Decompressed body length mismatch: got {len(body):#x}, expected {expected_uncomp_len:#x}"
        )
    return bytearray(hdr + body)


def apply_allports_patch(main_bin: bytearray) -> None:
    """Patch FUN_002ac721 callsite and install 32-byte all-ports polling stub at 0x00203800."""
    call_off = PATCH_CALLSITE - DRAM_BASE
    orig_ins = bytes(main_bin[call_off : call_off + 4])
    if orig_ins != EXPECTED_ORIG_CALL:
        raise ValueError(
            f"Unexpected instruction at {PATCH_CALLSITE:#x}: {orig_ins.hex()} != {EXPECTED_ORIG_CALL.hex()}"
        )

    cave_off = CAVE_ADDR - DRAM_BASE
    if any(b != 0 for b in main_bin[cave_off : cave_off + 64]):
        raise ValueError(f"Code cave at {CAVE_ADDR:#x} is not all zeros!")

    main_bin[call_off : call_off + 4] = encode_bg_jal(PATCH_CALLSITE, CAVE_ADDR)

    # Cave at 0x00203800:
    #   bt.addi r1, -0x4       [9c 3c]
    #   bn.sw   0x0(r1), r9    [0d 21 00]
    #   bt.movi r3, 0          [98 60]
    #   bg.jal  0x00295f5b
    #   bt.movi r3, 1          [98 61]
    #   bg.jal  0x00295f5b
    #   bt.movi r3, 2          [98 62]
    #   bg.jal  0x00295f5b
    #   bn.lwz  r9, 0x0(r1)    [0d 21 02]
    #   bt.addi r1, 0x4        [9c 24]
    #   bt.movi r3, 4          [98 64]
    #   bt.jr   r9             [85 29]
    code = bytearray()
    code += bytes.fromhex("9c3c")
    code += bytes.fromhex("0d2100")
    for ch in (0, 1, 2):
        code += bytes([0x98, 0x60 + ch])
        code += encode_bg_jal(CAVE_ADDR + len(code), POLL_FN)
    code += bytes.fromhex("0d2102")
    code += bytes.fromhex("9c24")
    code += bytes.fromhex("9864")
    code += bytes.fromhex("8529")
    assert len(code) == 32

    main_bin[cave_off : cave_off + len(code)] = code


def repack_image(orig_fw: bytes, patched_main: bytes) -> tuple[bytearray, dict]:
    """Recompress AP payload, update headers/chunk table, and recompute dual CRC32s."""
    fw = bytearray(orig_fw)
    ap_start, dram_base, _, _ = struct.unpack_from("<4I", fw, 0x11000)
    merge_end = struct.unpack_from("<I", fw, 0x11020)[0]
    if ap_start != EXPECTED_AP_START or dram_base != DRAM_BASE or merge_end != EXPECTED_MERGE_END:
        raise ValueError("Unexpected flash chunk table parameters")

    fw[ap_start : ap_start + AP_HDR_LEN] = patched_main[:AP_HDR_LEN]

    body = patched_main[AP_HDR_LEN:]
    co = zlib.compressobj(level=9, method=zlib.DEFLATED, wbits=-15, memLevel=8)
    comp = co.compress(body) + co.flush()
    payload = comp + struct.pack("<I", len(body)) + b"\x00\x00"
    ap_len = AP_HDR_LEN + len(payload)
    ap_end = ap_start + ap_len
    if ap_end > BIN_PKG_START:
        raise ValueError(f"Repacked AP overflows BIN_PACKAGE: {ap_end:#x} > {BIN_PKG_START:#x}")

    fw[ap_start + AP_HDR_LEN : ap_end] = payload
    fw[ap_end:BIN_PKG_START] = b"\x00" * (BIN_PKG_START - ap_end)

    struct.pack_into("<I", fw, ap_start + 0x114A, ap_len)
    struct.pack_into("<I", fw, 0x11008, dram_base + ap_len)
    struct.pack_into("<I", fw, 0x1100C, ap_end)

    ap_crc = crc32_msb(fw[ap_start:ap_end], 0)
    struct.pack_into("<I", fw, 0x11014, ap_crc)

    full_crc = crc32_msb(fw[:merge_end], 0)
    struct.pack_into(">I", fw, merge_end, full_crc)
    if crc32_msb(fw[: merge_end + 4], 0) != 0:
        raise RuntimeError("Full-image CRC self-check failed")

    meta = {
        "ap_start": ap_start,
        "ap_len": ap_len,
        "ap_end": ap_end,
        "ap_crc": ap_crc,
        "full_crc": full_crc,
        "merge_end": merge_end,
    }
    return fw, meta


def simulate_bootloader_checks(fw: bytes, expected_main: bytes) -> None:
    """Verify Stage-1 and Stage-2 MST9U5 bootloader checks in pure Python."""
    merge_end = struct.unpack_from("<I", fw, 0x11020)[0]
    assert crc32_msb(fw[: merge_end + 4], 0) == 0, "Stage-1 full CRC32 mismatch"

    ap_start, dram_base, dram_end, ap_end = struct.unpack_from("<4I", fw, 0x11000)
    ap_crc_hdr = struct.unpack_from("<I", fw, 0x11014)[0]
    assert ap_start == EXPECTED_AP_START
    assert dram_base == DRAM_BASE
    assert dram_end - dram_base == ap_end - ap_start
    assert struct.unpack_from("<I", fw, ap_start + 0x114A)[0] == ap_end - ap_start
    assert fw[ap_start + 0x1147 : ap_start + 0x114A] == b"\xbe\xad\xde"
    assert crc32_msb(fw[ap_start:ap_end], 0) == ap_crc_hdr, "Stage-2 AP CRC32 mismatch"

    uncomp_size = struct.unpack_from("<I", fw, ap_end - 6)[0]
    dec = zlib.decompressobj(wbits=-15)
    body = dec.decompress(fw[ap_start + AP_HDR_LEN : ap_end - 6]) + dec.flush()
    assert len(body) == uncomp_size
    assert body == expected_main[AP_HDR_LEN:], "Inflated DRAM image mismatch"


def changed_sector_ranges(orig_fw: bytes, new_fw: bytes, limit: int = 0x1E36B4) -> list[tuple[int, int]]:
    """Compute contiguous 4 KB erase-sector ranges that differ between orig_fw and new_fw."""
    sectors = sorted(
        {
            off // 0x1000
            for off in range(limit)
            if orig_fw[off] != new_fw[off]
        }
    )
    ranges = []
    for s in sectors:
        start = s * 0x1000
        end = start + 0xFFF
        if ranges and start == ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], end)
        else:
            ranges.append((start, end))
    return ranges


def main() -> None:
    parser = argparse.ArgumentParser(description="Patch and repack LG 27GL850 firmware for all-ports DDC polling.")
    parser.add_argument("input_fw", help="Stock SPI dump (trimmed 0x1e36b4, 2MB first2mb.bin, or 16MB gd25q128c.bin)")
    parser.add_argument("output_fw", help="Output patched firmware binary")
    parser.add_argument("--main-bin", help="Optional pre-extracted MAIN_00031080.bin (otherwise decompressed from input_fw)")
    parser.add_argument("--out-main", help="Optional path to save patched MAIN_00031080.bin")
    parser.add_argument("--pad-size", type=lambda x: int(x, 0), default=0,
                        help="Pad output with 0xFF to size (default: preserve input_fw size)")
    parser.add_argument("--layout-out", help="Optional path to write flashrom 4KB sector layout for changed regions")
    parser.add_argument("--extract-mstar", help="Optional path to extract_mstar binary for extra verification")
    args = parser.parse_args()

    with open(args.input_fw, "rb") as f:
        orig_fw = f.read()

    if len(orig_fw) < 0x1E36B4:
        raise SystemExit(f"Input image too small ({len(orig_fw):#x} bytes); need >= 0x1e36b4 bytes")

    ap_start, _, _, ap_end = struct.unpack_from("<4I", orig_fw, 0x11000)
    orig_ap_crc = struct.unpack_from("<I", orig_fw, 0x11014)[0]
    if crc32_msb(orig_fw[ap_start:ap_end], 0) != orig_ap_crc:
        raise SystemExit("Stock AP CRC32 verification failed — refusing to patch")
    if crc32_msb(orig_fw[:0x1E36B4], 0) != 0:
        raise SystemExit("Stock full-image CRC32 verification failed — refusing to patch")

    if args.main_bin:
        with open(args.main_bin, "rb") as f:
            main_bin = bytearray(f.read())
    else:
        main_bin = decompress_main(orig_fw)

    apply_allports_patch(main_bin)
    if args.out_main:
        with open(args.out_main, "wb") as f:
            f.write(main_bin)

    base_fw, meta = repack_image(orig_fw[:0x1E36B4], bytes(main_bin))
    simulate_bootloader_checks(bytes(base_fw), bytes(main_bin))

    target_size = args.pad_size if args.pad_size else len(orig_fw)
    if target_size < len(base_fw):
        raise SystemExit(f"pad-size {target_size:#x} is smaller than occupied firmware {len(base_fw):#x}")
    out_bytes = bytes(base_fw) + b"\xff" * (target_size - len(base_fw))

    with open(args.output_fw, "wb") as f:
        f.write(out_bytes)

    ranges = changed_sector_ranges(orig_fw, out_bytes)
    print(
        f"Patched & repacked: ap_len=0x{meta['ap_len']:x} ap_end=0x{meta['ap_end']:x} "
        f"ap_crc=0x{meta['ap_crc']:08x} full_crc=0x{meta['full_crc']:08x}"
    )
    print("Changed 4KB flash sector ranges:")
    total_bytes = 0
    for idx, (s, e) in enumerate(ranges):
        total_bytes += e - s + 1
        print(f"  {s:06x}:{e:06x} patch{idx}  ({(e - s + 1) // 1024} KiB)")
    print(f"Total to erase/write: {total_bytes // 1024} KiB")

    if args.layout_out:
        with open(args.layout_out, "w", encoding="ascii") as lf:
            for idx, (s, e) in enumerate(ranges):
                lf.write(f"{s:06x}:{e:06x} patch{idx}\n")

    if args.extract_mstar:
        with tempfile.TemporaryDirectory() as tmpd:
            subprocess.run([os.path.abspath(args.extract_mstar), os.path.abspath(args.output_fw)],
                           cwd=tmpd, check=True)
            ext_main = os.path.join(tmpd, "extract", "MAIN_00031080.bin")
            with open(ext_main, "rb") as f:
                re_main = f.read()
            assert re_main[AP_HDR_LEN:] == main_bin[AP_HDR_LEN:], "extract_mstar body mismatch!"
            print("extract_mstar round-trip check PASSED.")


if __name__ == "__main__":
    main()
