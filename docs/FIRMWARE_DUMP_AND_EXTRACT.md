# Dumping & Extracting the SPI Firmware (`GD25Q128C`)

This document explains how to safely dump the 16 MiB `GD25Q128C` SPI flash from the LG 27GL850 over I2C using `flashrom`, verify its integrity, and extract `MAIN_00031080.bin` and its `BIN_PACKAGE` assets.

---

## 1. Prerequisites & Transport Selection

### Build `flashrom` with `mstarddc_spi`
Use a `flashrom` build that includes the `mstarddc_spi` programmer (Linux I2C-to-SPI bridge targeting MStar's `0x49` ISP address). Because `sudo` resets `PATH` via `secure_path`, set an explicit `FLASHROM` path (either `$(command -v flashrom)` if installed system-wide or `/path/to/flashrom/builddir/flashrom`):

```bash
FLASHROM=/path/to/flashrom   # e.g. /usr/sbin/flashrom or .../flashrom/builddir/flashrom

# Verify programmer & chip support
"$FLASHROM" --version
"$FLASHROM" -L | grep -i -E "mstar|GD25Q128C"
```

Ensure `i2c-dev` is loaded (`sudo modprobe i2c-dev`) and you have read/write permissions on `/dev/i2c-*`.

### Why Use HDMI DDC (Not DisplayPort AUX) for Flashing/Dumping
- MStar scalers expose their SPI flash ISP bridge at **I2C address `0x49`** (unlocked by sending the `"MSTAR"` magic sequence).
- Over **DisplayPort AUX-to-I2C**, GPU AUX adapters frequently stall or timeout on bulk `mstarddc_spi` transfers, and `0x49` is often hidden or unreliable on AUX.
- Over **HDMI** (e.g. `/dev/i2c-8` on `card0-HDMI-A-1`), `mstarddc_spi` talks directly to the hardware I2C slave pins cleanly and deterministically.
- **Note:** During `mstarddc_spi` ISP access, the scaler enters ISP mode (display output may blank temporarily until the bridge closes or monitor is power-cycled).

---

## 2. Probing the Flash Chip & Checking Write Protection

Before touching `/dev/i2c-*` with `mstarddc_spi`, **stop any desktop services that poll DDC/CI** (e.g. KDE PowerDevil DDC brightness helper, `ddcutil-service`, `ddccontrol`, or monitor control widgets) so concurrent I2C traffic cannot interrupt ISP mode.

Probe first without reading or writing, and check SPI write-protection status (replace `8` with your HDMI I2C bus number from `ddcutil detect` or `i2cdetect -l`):

```bash
sudo "$FLASHROM" -p mstarddc_spi:dev=/dev/i2c-8:49 -c "GD25Q128C" --wp-status
```

Expected detection on this 2022 `27GL850_GN88A` unit:
- Chip detected: **`GigaDevice GD25Q128C`** (`16384 KiB`, `SPI`).
- Observed live write-protection state:
  - `Protection range: start=0x00f00000 length=0x00100000 (upper 1/16)`
  - `Protection mode: hardware` (because `#WP` is hardware-asserted with `SRP0=1`, `flashrom` prints `Unsetting lock bit(s) failed.` during reads/writes; this is harmless when target regions do not overlap `0x00f00000..0x00ffffff`).
- Confirm the protected range does **not** overlap your target write regions (`0x000000..0x200fff`). On units where software block protection covers the lower firmware range (with `#WP` deasserted), clear both mode and range with `--wp-disable --wp-range=0,0` before attempting any write (`--wp-disable` alone only clears status-register lock mode, not the BP range).

---

## 3. Chunked Dumping Strategy (Recommended)

Dumping all 16 MiB in one command over 100 kHz DDC I2C would take ~25+ minutes and risk transient I2C NACKs. Instead:
1. Dump the **first 2 MiB (`0x000000..0x1fffff`)** in 4 chunks using [layouts/dump_first2mb.layout](../layouts/dump_first2mb.layout).
2. Back up the **factory calibration & NVRAM block (`0x3d0000..0x3fffff`, 192 KiB)** using [layouts/dump_nvram_calib.layout](../layouts/dump_nvram_calib.layout).
3. Optionally spot-check remaining upper sectors (`0x200000..0xffffff`, outside `0x3d0000..0x3fffff`) using [layouts/dump_probe_upper.layout](../layouts/dump_probe_upper.layout) to confirm they are erased (`0xFF`).

### Step 1: Dump First 2 MiB (`0x000000..0x1fffff`)
Using `flashrom` `-l ... -i <region>:<output_file> -r` (without a global output filename on `flashrom` v2.0+) reads **only** the specified region and writes its exact byte length to `<output_file>`. Passing `noreset=1` keeps the scaler in ISP mode between chunks so it does not reboot 4 times; omit `noreset=1` on the final probe to exit ISP mode cleanly:

```bash
mkdir -p dump && cd dump

for spec in \
  "chunk0:c0_000000_04ffff.bin" \
  "chunk1:c1_050000_0bffff.bin" \
  "chunk2:c2_0c0000_15ffff.bin" \
  "chunk3:c3_160000_1fffff.bin"; do
  region="${spec%%:*}"
  out="${spec#*:}"
  sudo "$FLASHROM" -p mstarddc_spi:dev=/dev/i2c-8:49,noreset=1 -c "GD25Q128C" \
    -l ../layouts/dump_first2mb.layout -i "${region}:${out}" -r
done

cat c0_000000_04ffff.bin c1_050000_0bffff.bin c2_0c0000_15ffff.bin c3_160000_1fffff.bin > first2mb.bin
ls -lh first2mb.bin  # Must be exact 2097152 bytes (0x200000)
sha256sum first2mb.bin
```

> [!TIP]
> - Always take a **second independent read** of `first2mb.bin` (dump `chunk0..chunk3` into `verify/` and compare `sha256sum`) before trusting a backup.
> - If an older `flashrom` build rejects `-r` without a filename when `-i region:file` is used, pass `-r /dev/null`.

### Step 2: Back Up Factory Calibration LUTs & NVRAM (`0x3d0000..0x3fffff`)
Firmware reverse-engineering and live dual-verified dumps confirm that factory calibration LUTs (`0x3d4000..0x3d4fff` active within `0x3d0000..0x3f5fff`), wear-leveled OSD NVRAM (`0x3fa000..0x3fcfff` and `0x3ff000..0x3fffff`), and factory data (`0x3fe000..0x3fefff`) live in upper SPI flash just below 4 MiB. Back up these 192 KiB while still in ISP mode (take a second read and compare `sha256sum`), then exit ISP mode cleanly:

```bash
sudo "$FLASHROM" -p mstarddc_spi:dev=/dev/i2c-8:49,noreset=1 -c "GD25Q128C" \
  -l ../layouts/dump_nvram_calib.layout -i nvram_calib:nvram_calib_3d0000_3fffff.bin -r

# Release ISP mode and reset scaler (no noreset=1)
sudo "$FLASHROM" -p mstarddc_spi:dev=/dev/i2c-8:49 -c "GD25Q128C"
```

### Step 3: Optional Upper-Flash Spot Check (`0x200000..0xffffff`)
Representative 4 KiB pages outside `0x3d0000..0x3fffff` (including the dual-image slot at `0xbf0000`) can be checked with [layouts/dump_probe_upper.layout](../layouts/dump_probe_upper.layout). All probed pages outside `0x3d0000..0x3fffff` on stock `27GL850_GN88A` are `0xFF`.

---

## 4. Verifying Dump Integrity (Bootloader CRC-32 Check)

Run a quick Python check on `first2mb.bin` to confirm both MStar MSB-first CRC-32 checksums pass before extracting or modifying anything:

```bash
python3 - << 'EOF'
import struct

fw = open("first2mb.bin", "rb").read()
assert len(fw) == 0x200000

def crc32_msb(data, init=0, poly=0x04c11db7):
    crc = init
    for b in data:
        crc ^= b << 24
        for _ in range(8):
            crc = ((crc << 1) ^ poly) & 0xffffffff if (crc & 0x80000000) else ((crc << 1) & 0xffffffff)
    return crc

ap_start, dram_base, dram_end, ap_end = struct.unpack_from("<4I", fw, 0x11000)
ap_crc = struct.unpack_from("<I", fw, 0x11014)[0]
merge_end = struct.unpack_from("<I", fw, 0x11020)[0]

print(f"AP_START=0x{ap_start:06x} AP_END=0x{ap_end:06x} MERGE_END=0x{merge_end:06x}")
print(f"Model: {fw[0x3219e:0x321b2].split(b'\x00', 1)[0].decode()}")
assert crc32_msb(fw[ap_start:ap_end]) == ap_crc, "AP CRC mismatch!"
assert crc32_msb(fw[:merge_end + 4]) == 0, "Full-image CRC mismatch!"
assert all(b == 0xff for b in fw[merge_end + 4:]), "Unexpected non-FF bytes after MERGE_END!"
print("ALL STOCK DUMP CHECKS PASSED!")
EOF
```

Expected stock values for `27GL850_GN88A` (`V3.3`):
- `AP_START = 0x031080`, `AP_END = 0x174edb`, `MERGE_END = 0x1e36b0`
- `AP CRC (0x11014)` = `0x9f590597` (little-endian)
- `Full CRC (0x1e36b0)` = `0xd286e7fe` (big-endian; total `crc32_msb(fw[:0x1e36b4]) == 0`)

Trim to the exact occupied firmware image (`1,980,084` bytes) if convenient:
```bash
head -c $((0x1e36b4)) first2mb.bin > 27gl850_fw_0x000000_0x1e36b3.bin
```

---

## 5. Extracting `MAIN_00031080.bin` & `BIN_PACKAGE` Assets

### Method A: Using `mstar_extract_decompress` (`extract_mstar`)
Clone and build [mstar_extract_decompress](https://github.com/shinyquagsire23/mstar_extract_decompress) in a separate build directory (e.g. `/tmp`):

```bash
git clone https://github.com/shinyquagsire23/mstar_extract_decompress.git /tmp/mstar_extract_decompress
(cd /tmp/mstar_extract_decompress && clang -g -o extract_mstar 7alloc.c lzmadec.c ms_decompress.c zlib.c main_extract.c)
```

From `dump/`, run extraction inside a dedicated output directory (`extract_mstar` creates `extract/` in the current working directory):

```bash
mkdir -p unpacked && (cd unpacked && /tmp/mstar_extract_decompress/extract_mstar ../27gl850_fw_0x000000_0x1e36b3.bin)
```

Outputs in `unpacked/extract/`:
- `MAIN_00031080.bin` (`2,974,528` bytes = `0x2d6340`, loaded at DRAM `0x00200000..0x004d633f`)
- `00_010a_001a0008.bin` .. `09_d000_001e36a8.bin` (10 `BIN_PACKAGE` assets)

### Method B: Pure Python Extraction of `MAIN_00031080.bin`
Because `27GL850_GN88A` uses standard raw DEFLATE (`wbits=-15`, magic `be ad de` at `0x321c7`) after the `0x3800`-byte uncompressed prefix, [scripts/patch_and_repack.py](../scripts/patch_and_repack.py) can decompress `MAIN_00031080.bin` directly in Python without external binaries:

```python
import struct, zlib
fw = open("first2mb.bin", "rb").read()
ap_start, _, _, ap_end = struct.unpack_from("<4I", fw, 0x11000)
main_bin = fw[ap_start : ap_start + 0x3800] + zlib.decompress(fw[ap_start + 0x3800 : ap_end - 6], -15)
assert len(main_bin) == 0x2d6340
```
