#!/usr/bin/env python3
"""Patch and repack LG 27GL850 (MST9U5 / 27GL850_GN88A V3.3) SPI firmware
to keep DDC/CI polling active on all inputs (DP, HDMI-1, HDMI-2) even when
they are not the currently selected display source.
"""

import argparse
import hashlib
import os
import re
import struct
import subprocess
import tempfile
import zlib

DRAM_BASE = 0x00200000
AP_HDR_LEN = 0x3800
EXPECTED_AP_START = 0x00031080
EXPECTED_MERGE_END = 0x001E36B0
BIN_PKG_START = 0x001A0000
MS_IMG_INFO_OFF = 0x00032180
EXPECTED_IMG_MAGIC = 0x55AA5678
EXPECTED_MODEL_NAME = b"27GL850_GN88A"
EXPECTED_CODATAG_OFF = 0x00010000

PATCH_CALLSITE = 0x002AC764
EXPECTED_ORIG_CALL = bytes.fromhex("e7fb8208")  # bg.jal 0x00288868
EXPECTED_NEXT_CALL = bytes.fromhex("e7fd2fe6")  # bg.jal 0x00295f5b
ORIG_HELPER_ADDR = 0x00288868
EXPECTED_ORIG_HELPER = bytes.fromhex("98648529")  # bt.movi r3, 4; bt.jr r9
MODEL_ENUM_ADDR = 0x003E4204
MODEL_IDX_ADDR = 0x003E420C
EXPECTED_MODEL_ENUM = 14
EXPECTED_MODEL_IDX = 7
CAVE_ADDR = 0x00203800
POLL_FN = 0x00295F5B
SLICE_FILENAME_RE = re.compile(r"(?:stock_)?patch\d+\.bin")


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
    """Encode AEON 32-bit `bg.jal` (25-bit signed byte offset `(target - pc) << 1` in bits 25:1, bit 0 = 0)."""
    disp = target - pc
    if not (-0x1000000 <= disp < 0x1000000):
        raise ValueError(f"bg.jal displacement out of range: {pc:#x} -> {target:#x} ({disp:#x})")
    val = 0xE4000000 | ((disp << 1) & 0x03FFFFFE)
    return struct.pack(">I", val)


def validate_stock_image(fw: bytes) -> None:
    """Refuse to patch unless flash headers, revision markers, and CRCs match 27GL850_GN88A V3.3."""
    if len(fw) < EXPECTED_MERGE_END + 4:
        raise ValueError(f"Input image too small ({len(fw):#x} bytes); need >= {EXPECTED_MERGE_END + 4:#x}")

    codatag = fw[EXPECTED_CODATAG_OFF]
    if codatag != 0x00:
        raise ValueError(
            f"Unexpected CodaTag at 0x{EXPECTED_CODATAG_OFF:06x}: 0x{codatag:02x} (expected 0x00 primary slot)"
        )

    img_magic = struct.unpack_from("<I", fw, MS_IMG_INFO_OFF)[0]
    if img_magic != EXPECTED_IMG_MAGIC:
        raise ValueError(f"Unexpected MS_IMG_INFO magic: 0x{img_magic:08x} != 0x{EXPECTED_IMG_MAGIC:08x}")

    model_raw = fw[MS_IMG_INFO_OFF + 0x1E : MS_IMG_INFO_OFF + 0x32].split(b"\x00", 1)[0]
    if model_raw != EXPECTED_MODEL_NAME:
        raise ValueError(
            f"Refusing to patch mismatched monitor model: {model_raw!r} != {EXPECTED_MODEL_NAME!r}"
        )

    ap_start, dram_base, dram_end, ap_end = struct.unpack_from("<4I", fw, 0x11000)
    merge_end = struct.unpack_from("<I", fw, 0x11020)[0]
    if ap_start != EXPECTED_AP_START or dram_base != DRAM_BASE or merge_end != EXPECTED_MERGE_END:
        raise ValueError(
            f"Unexpected chunk table: ap_start={ap_start:#x}, dram_base={dram_base:#x}, merge_end={merge_end:#x}"
        )
    if not (ap_start + AP_HDR_LEN < ap_end <= BIN_PKG_START):
        raise ValueError(f"Invalid AP bounds: ap_start={ap_start:#x}, ap_end={ap_end:#x}")
    ap_len = ap_end - ap_start
    if dram_end != dram_base + ap_len:
        raise ValueError(f"Chunk table dram_end mismatch: {dram_end:#x} != {dram_base + ap_len:#x}")
    if fw[ap_start + 0x1147 : ap_start + 0x114A] != b"\xbe\xad\xde":
        raise ValueError("Missing MStar compression magic 0xDEADBE at 0x321c7")
    img_ap_len = struct.unpack_from("<I", fw, ap_start + 0x114A)[0]
    if img_ap_len != ap_len:
        raise ValueError(f"MS_IMG_INFO compressed length mismatch: {img_ap_len:#x} != {ap_len:#x}")

    orig_ap_crc = struct.unpack_from("<I", fw, 0x11014)[0]
    if crc32_msb(fw[ap_start:ap_end], 0) != orig_ap_crc:
        raise ValueError("Stock AP CRC32 verification failed — refusing to patch")
    if crc32_msb(fw[: merge_end + 4], 0) != 0:
        raise ValueError("Stock full-image CRC32 verification failed — refusing to patch")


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
    if not dec.eof or dec.unused_data:
        raise ValueError(f"Raw DEFLATE stream did not terminate cleanly (eof={dec.eof}, trailing={len(dec.unused_data)})")
    if len(body) != expected_uncomp_len:
        raise ValueError(
            f"Decompressed body length mismatch: got {len(body):#x}, expected {expected_uncomp_len:#x}"
        )
    return bytearray(hdr + body)


def apply_allports_patch(main_bin: bytearray) -> None:
    """Patch FUN_002ac721 callsite and install 32-byte all-ports polling stub at 0x00203800."""
    model_enum = struct.unpack_from("<I", main_bin, MODEL_ENUM_ADDR - DRAM_BASE)[0] & 0x7F
    model_idx = struct.unpack_from("<I", main_bin, MODEL_IDX_ADDR - DRAM_BASE)[0] & 0xF
    if model_enum != EXPECTED_MODEL_ENUM or model_idx != EXPECTED_MODEL_IDX:
        raise ValueError(
            f"Unexpected board/port config in MAIN image: model_enum={model_enum} (want {EXPECTED_MODEL_ENUM}), "
            f"model_idx={model_idx} (want {EXPECTED_MODEL_IDX})"
        )

    helper_off = ORIG_HELPER_ADDR - DRAM_BASE
    helper_ins = bytes(main_bin[helper_off : helper_off + 4])
    if helper_ins != EXPECTED_ORIG_HELPER:
        raise ValueError(
            f"Unexpected FUN_00288868 body at {ORIG_HELPER_ADDR:#x}: {helper_ins.hex()} != {EXPECTED_ORIG_HELPER.hex()}"
        )

    call_off = PATCH_CALLSITE - DRAM_BASE
    orig_ins = bytes(main_bin[call_off : call_off + 4])
    next_ins = bytes(main_bin[call_off + 4 : call_off + 8])
    if orig_ins != EXPECTED_ORIG_CALL:
        raise ValueError(
            f"Unexpected instruction at {PATCH_CALLSITE:#x}: {orig_ins.hex()} != {EXPECTED_ORIG_CALL.hex()}"
        )
    if next_ins != EXPECTED_NEXT_CALL:
        raise ValueError(
            f"Unexpected following instruction at {PATCH_CALLSITE + 4:#x}: {next_ins.hex()} != {EXPECTED_NEXT_CALL.hex()}"
        )

    cave_off = CAVE_ADDR - DRAM_BASE
    if any(b != 0 for b in main_bin[cave_off : cave_off + 64]):
        raise ValueError(f"Code cave at {CAVE_ADDR:#x} is not all zeros!")

    main_bin[call_off : call_off + 4] = encode_bg_jal(PATCH_CALLSITE, CAVE_ADDR)

    # Cave at 0x00203800:
    #   bt.addi r1, -0x4       [9c 3c]
    #   bn.sw   0x0(r1), r9    [0d 21 00]
    #   bt.movi r3, 0          [98 60]  ; ch 0 = DP-1
    #   bg.jal  0x00295f5b
    #   bt.movi r3, 1          [98 61]  ; ch 1 = HDMI-1
    #   bg.jal  0x00295f5b
    #   bt.movi r3, 2          [98 62]  ; ch 2 = HDMI-2
    #   bg.jal  0x00295f5b
    #   bn.lwz  r9, 0x0(r1)    [0d 21 02]
    #   bt.addi r1, 0x4        [9c 24]
    #   bt.movi r3, 4          [98 64]  ; preserve original return value 4 for 0x002ac768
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
    if len(code) != 32:
        raise RuntimeError(f"Unexpected code cave length: {len(code)} != 32")

    main_bin[cave_off : cave_off + len(code)] = code


SWITCH_PATCH_ADDR = 0x0029949E  # byte inside bg.ori r6, r6, 0xbffe at 0x0029949c
EXPECTED_SWITCH_ORIG = bytes.fromhex("c8c6bffe")


def apply_switch_patch(main_bin: bytearray) -> None:
    """Enable LG 0x50 0xF4 direct input switch: model mask 0x003dbffe -> 0x003dfffe (sets bit 14)."""
    base = SWITCH_PATCH_ADDR - 2 - DRAM_BASE
    cur = bytes(main_bin[base : base + 4])
    if cur != EXPECTED_SWITCH_ORIG:
        raise ValueError(f"Unexpected bytes at 0x0029949c: {cur.hex()} != {EXPECTED_SWITCH_ORIG.hex()}")
    main_bin[base + 2] = 0xFF


def verify_only_intended_diffs(stock: bytes, patched: bytes) -> None:
    """Patched MAIN must differ from stock only at the hook, the cave, and the switch byte."""
    allowed = set(range(PATCH_CALLSITE, PATCH_CALLSITE + 4))
    allowed |= set(range(CAVE_ADDR, CAVE_ADDR + 32))
    allowed.add(SWITCH_PATCH_ADDR)
    diffs = {DRAM_BASE + i for i in range(len(stock)) if stock[i] != patched[i]}
    extra = diffs - allowed
    if extra or len(stock) != len(patched):
        raise RuntimeError(f"Unexpected modified addresses: {sorted(hex(a) for a in extra)[:10]}")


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
    if crc32_msb(fw[: merge_end + 4], 0) != 0:
        raise RuntimeError("Stage-1 full CRC32 mismatch")

    ap_start, dram_base, dram_end, ap_end = struct.unpack_from("<4I", fw, 0x11000)
    ap_crc_hdr = struct.unpack_from("<I", fw, 0x11014)[0]
    if ap_start != EXPECTED_AP_START:
        raise RuntimeError(f"Unexpected ap_start: {ap_start:#x} != {EXPECTED_AP_START:#x}")
    if dram_base != DRAM_BASE:
        raise RuntimeError(f"Unexpected dram_base: {dram_base:#x} != {DRAM_BASE:#x}")
    if dram_end - dram_base != ap_end - ap_start:
        raise RuntimeError(
            f"Chunk table dram_end mismatch: {dram_end - dram_base:#x} != {ap_end - ap_start:#x}"
        )
    if struct.unpack_from("<I", fw, ap_start + 0x114A)[0] != ap_end - ap_start:
        raise RuntimeError("MS_IMG_INFO compressed length mismatch")
    if fw[ap_start + 0x1147 : ap_start + 0x114A] != b"\xbe\xad\xde":
        raise RuntimeError("Missing MStar compression magic 0xDEADBE")
    if crc32_msb(fw[ap_start:ap_end], 0) != ap_crc_hdr:
        raise RuntimeError("Stage-2 AP CRC32 mismatch")

    uncomp_size = struct.unpack_from("<I", fw, ap_end - 6)[0]
    dec = zlib.decompressobj(wbits=-15)
    body = dec.decompress(fw[ap_start + AP_HDR_LEN : ap_end - 6]) + dec.flush()
    if not dec.eof or dec.unused_data:
        raise RuntimeError("Repacked DEFLATE stream did not terminate cleanly")
    if len(body) != uncomp_size:
        raise RuntimeError(f"Inflated length mismatch: {len(body):#x} != {uncomp_size:#x}")
    if body != expected_main[AP_HDR_LEN:]:
        raise RuntimeError("Inflated DRAM image mismatch")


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
    parser.add_argument("--allow-modified-main", action="store_true",
                        help="Allow --main-bin whose payload body differs from input_fw (for chaining custom patches)")
    parser.add_argument("--out-main", help="Optional path to save patched MAIN_00031080.bin")
    parser.add_argument("--pad-size", type=lambda x: int(x, 0), default=0,
                        help="Pad output with 0xFF to 4 KiB-aligned size >= input_fw size (default: preserve input_fw size)")
    parser.add_argument("--layout-out", help="Optional path to write flashrom 4KB sector layout for changed regions")
    parser.add_argument("--region-dir",
                        help="Optional directory to emit per-region flash_patch.layout, patchN.bin, and stock_patchN.bin "
                             "(eliminates needing a 16 MiB 0xFF-padded image)")
    parser.add_argument("--extract-mstar", help="Optional path to extract_mstar binary for extra verification")
    args = parser.parse_args()

    with open(args.input_fw, "rb") as f:
        orig_fw = f.read()

    try:
        validate_stock_image(orig_fw)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    if args.pad_size:
        if args.pad_size < 0:
            raise SystemExit(f"--pad-size must be non-negative: {args.pad_size:#x}")
        if args.pad_size < len(orig_fw):
            raise SystemExit(
                f"--pad-size {args.pad_size:#x} is smaller than input_fw size {len(orig_fw):#x}; "
                "refusing to truncate upper flash"
            )
        if args.pad_size % 0x1000 != 0:
            raise SystemExit(f"--pad-size {args.pad_size:#x} must be 4 KiB (0x1000) aligned")
    target_size = args.pad_size if args.pad_size else len(orig_fw)

    if args.main_bin:
        with open(args.main_bin, "rb") as f:
            main_bin = bytearray(f.read())
        expected_main = decompress_main(orig_fw)
        if len(main_bin) != len(expected_main):
            raise SystemExit(
                f"--main-bin size mismatch: got {len(main_bin):#x}, expected {len(expected_main):#x}"
            )
        if bytes(main_bin[:AP_HDR_LEN]) != bytes(expected_main[:AP_HDR_LEN]):
            raise SystemExit(
                "--main-bin 0x3800-byte header does not match input_fw[0x31080:0x34880] — refusing to patch"
            )
        if not args.allow_modified_main and bytes(main_bin) != bytes(expected_main):
            raise SystemExit(
                "--main-bin payload body does not match decompressed input_fw — refusing to patch "
                "(pass --allow-modified-main to allow custom pre-patched MAIN_00031080.bin)"
            )
    else:
        main_bin = decompress_main(orig_fw)

    stock_main = bytes(main_bin)
    apply_allports_patch(main_bin)
    apply_switch_patch(main_bin)
    if not args.allow_modified_main:
        verify_only_intended_diffs(stock_main, bytes(main_bin))

    base_fw, meta = repack_image(orig_fw[:0x1E36B4], bytes(main_bin))
    simulate_bootloader_checks(bytes(base_fw), bytes(main_bin))

    # Safety invariants: bootloader and BIN_PACKAGE must remain byte-for-byte identical.
    if bytes(base_fw[:0x11000]) != orig_fw[:0x11000]:
        raise RuntimeError("Bootloader region 0x000000..0x010fff was modified!")
    if bytes(base_fw[BIN_PKG_START:EXPECTED_MERGE_END]) != orig_fw[BIN_PKG_START:EXPECTED_MERGE_END]:
        raise RuntimeError("BIN_PACKAGE region 0x1a0000..0x1e36af was modified!")

    # Preserve all upper-flash bytes present in input_fw (e.g. NVRAM/calibration at 0x3d0000..0x3fffff
    # in a full 16 MiB dump); only pad with 0xFF beyond len(orig_fw).
    preserved_tail = orig_fw[len(base_fw):]
    pad_len = target_size - len(orig_fw)
    out_bytes = bytes(base_fw) + preserved_tail + (b"\xff" * pad_len)
    if len(out_bytes) != target_size:
        raise RuntimeError(f"Output size mismatch: {len(out_bytes):#x} != {target_size:#x}")

    compare_limit = min(len(orig_fw), len(out_bytes))
    ranges = changed_sector_ranges(orig_fw, out_bytes, limit=compare_limit)

    # Validate all input/output path collisions and --region-dir cleanup safety before writing or deleting anything.
    input_paths = [("input_fw", args.input_fw)]
    if args.main_bin:
        input_paths.append(("--main-bin", args.main_bin))
    input_reals = {os.path.realpath(p): (lbl, p) for lbl, p in input_paths}

    non_region_outputs = [("output_fw", args.output_fw)]
    if args.out_main:
        non_region_outputs.append(("--out-main", args.out_main))
    if args.layout_out:
        non_region_outputs.append(("--layout-out", args.layout_out))

    all_outputs = list(non_region_outputs)
    layout_path = None
    if args.region_dir:
        region_dir_probe = args.region_dir.rstrip(os.sep + (os.altsep or "")) or args.region_dir
        if os.path.lexists(region_dir_probe) and not os.path.isdir(region_dir_probe):
            raise SystemExit(f"--region-dir exists and is not a directory: {args.region_dir}")
        layout_path = os.path.join(args.region_dir, "flash_patch.layout")
        all_outputs.append(("--region-dir flash_patch.layout", layout_path))
        for idx in range(len(ranges)):
            all_outputs.append((f"--region-dir patch{idx}.bin", os.path.join(args.region_dir, f"patch{idx}.bin")))
            all_outputs.append(
                (f"--region-dir stock_patch{idx}.bin", os.path.join(args.region_dir, f"stock_patch{idx}.bin"))
            )

    seen_outputs: dict[str, tuple[str, str]] = {}
    for lbl, path in all_outputs:
        if os.path.isdir(path):
            raise SystemExit(f"Output path {lbl} is an existing directory: {path}")
        real = os.path.realpath(path)
        if real in input_reals:
            in_lbl, in_path = input_reals[real]
            raise SystemExit(f"Refusing to overwrite {in_lbl} ({in_path}) via {lbl}: {path}")
        if real in seen_outputs:
            prev_lbl, prev_path = seen_outputs[real]
            raise SystemExit(f"Refusing to write colliding outputs: {prev_lbl} ({prev_path}) and {lbl} ({path})")
        seen_outputs[real] = (lbl, path)

    protected_reals = dict(input_reals)
    for lbl, path in non_region_outputs:
        protected_reals[os.path.realpath(path)] = (lbl, path)

    stale_region_files: list[str] = []
    if args.region_dir:
        region_dir_real = os.path.realpath(args.region_dir)
        for prot_real, (prot_lbl, prot_path) in protected_reals.items():
            if os.path.dirname(prot_real) == region_dir_real and SLICE_FILENAME_RE.fullmatch(
                os.path.basename(prot_real)
            ):
                raise SystemExit(
                    f"Refusing to place {prot_lbl} ({prot_path}) inside --region-dir with slice filename pattern"
                )
        if os.path.isdir(args.region_dir):
            for existing in os.listdir(args.region_dir):
                if not SLICE_FILENAME_RE.fullmatch(existing):
                    continue
                existing_path = os.path.join(args.region_dir, existing)
                if not (os.path.isfile(existing_path) or os.path.islink(existing_path)):
                    continue
                existing_real = os.path.realpath(existing_path)
                if existing_real in protected_reals:
                    prot_lbl, prot_path = protected_reals[existing_real]
                    raise SystemExit(
                        f"Refusing to delete {prot_lbl} ({prot_path}) inside --region-dir: {existing_path}"
                    )
                stale_region_files.append(existing_path)

    if args.out_main:
        out_main_dir = os.path.dirname(args.out_main)
        if out_main_dir:
            os.makedirs(out_main_dir, exist_ok=True)
        with open(args.out_main, "wb") as f:
            f.write(main_bin)

    out_fw_dir = os.path.dirname(args.output_fw)
    if out_fw_dir:
        os.makedirs(out_fw_dir, exist_ok=True)
    with open(args.output_fw, "wb") as f:
        f.write(out_bytes)

    print(f"Input  SHA-256: {hashlib.sha256(orig_fw).hexdigest()} ({len(orig_fw)} bytes)")
    print(f"Output SHA-256: {hashlib.sha256(out_bytes).hexdigest()} ({len(out_bytes)} bytes)")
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
        layout_dir = os.path.dirname(args.layout_out)
        if layout_dir:
            os.makedirs(layout_dir, exist_ok=True)
        with open(args.layout_out, "w", encoding="ascii") as lf:
            for idx, (s, e) in enumerate(ranges):
                lf.write(f"{s:06x}:{e:06x} patch{idx}\n")

    if args.region_dir:
        os.makedirs(args.region_dir, exist_ok=True)
        for existing_path in stale_region_files:
            if (os.path.isfile(existing_path) or os.path.islink(existing_path)) and os.path.realpath(existing_path) not in protected_reals:
                os.remove(existing_path)
        with open(layout_path, "w", encoding="ascii") as lf:
            for idx, (s, e) in enumerate(ranges):
                lf.write(f"{s:06x}:{e:06x} patch{idx}\n")
                rlen = e - s + 1
                p_slice = out_bytes[s : min(e + 1, len(out_bytes))]
                if len(p_slice) < rlen:
                    p_slice += b"\xff" * (rlen - len(p_slice))
                s_slice = orig_fw[s : min(e + 1, len(orig_fw))]
                if len(s_slice) < rlen:
                    s_slice += b"\xff" * (rlen - len(s_slice))
                if len(p_slice) != rlen or len(s_slice) != rlen:
                    raise RuntimeError(
                        f"Region slice length mismatch for patch{idx}: {len(p_slice):#x}/{len(s_slice):#x} != {rlen:#x}"
                    )
                with open(os.path.join(args.region_dir, f"patch{idx}.bin"), "wb") as pf:
                    pf.write(p_slice)
                with open(os.path.join(args.region_dir, f"stock_patch{idx}.bin"), "wb") as sf:
                    sf.write(s_slice)
        print(f"Wrote per-region layout & {len(ranges)} patch/stock slice pairs to: {args.region_dir}")

    if args.extract_mstar:
        with tempfile.TemporaryDirectory() as tmpd:
            subprocess.run([os.path.abspath(args.extract_mstar), os.path.abspath(args.output_fw)],
                           cwd=tmpd, check=True)
            ext_main = os.path.join(tmpd, "extract", "MAIN_00031080.bin")
            with open(ext_main, "rb") as f:
                re_main = f.read()
            if re_main[AP_HDR_LEN:] != main_bin[AP_HDR_LEN:]:
                raise RuntimeError("extract_mstar body mismatch!")
            print("extract_mstar round-trip check PASSED.")


if __name__ == "__main__":
    main()
