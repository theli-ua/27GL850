# Dumping & Extracting the SPI Firmware (`GD25Q128C`)

This document explains how to safely dump the 16 MiB `GD25Q128C` SPI flash from the LG 27GL850 over I2C using `flashrom`, verify its integrity, and extract `MAIN_00031080.bin` and its `BIN_PACKAGE` assets.

---

## 1. Prerequisites & Transport Selection

### Build `flashrom` with `mstarddc_spi`
Use a `flashrom` build that includes the `mstarddc_spi` programmer (Linux I2C-to-SPI bridge targeting MStar's `0x49` ISP address):

```bash
# Verify programmer & chip support
flashrom --version
flashrom -L | grep -i -E "mstar|GD25Q128C"
```

Ensure `i2c-dev` is loaded (`sudo modprobe i2c-dev`) and you have read/write permissions on `/dev/i2c-*`.

### Why Use HDMI DDC (Not DisplayPort AUX) for Flashing/Dumping
- MStar scalers expose their SPI flash ISP bridge at **I2C address `0x49`** (unlocked by sending the `"MSTAR"` magic sequence).
- Over **DisplayPort AUX-to-I2C**, GPU AUX adapters frequently stall or timeout on bulk `mstarddc_spi` transfers, and `0x49` is often hidden or unreliable on AUX.
- Over **HDMI** (e.g. `/dev/i2c-8` on `card0-HDMI-A-1`), `mstarddc_spi` talks directly to the hardware I2C slave pins cleanly and deterministically.
- **Note:** During `mstarddc_spi` ISP access, the scaler enters ISP mode (display output may blank temporarily until the bridge closes or monitor is power-cycled).

---

## 2. Probing the Flash Chip

Probe first without reading or writing (replace `8` with your HDMI I2C bus number from `ddcutil detect` or `i2cdetect -l`):

```bash
sudo flashrom -p mstarddc_spi:dev=/dev/i2c-8:49
```

Expected detection on this 2022 `27GL850_GN88A` unit:
- Chip detected: **`GigaDevice GD25Q128C`** (`16384 KiB`, `SPI`).

If multiple definitions match or you want explicit selection, pass `-c "GD25Q128C"`.

---

## 3. Chunked Dumping Strategy (Recommended)

Dumping all 16 MiB in one command over 100 kHz DDC I2C would take ~25+ minutes and risk transient I2C NACKs. Instead:
1. Dump the **first 2 MiB (`0x000000..0x1fffff`)** in 4 chunks using [layouts/dump_first2mb.layout](../layouts/dump_first2mb.layout).
2. Spot-check the **upper 14 MiB (`0x200000..0xffffff`)** using [layouts/dump_probe_upper.layout](../layouts/dump_probe_upper.layout) to confirm it is empty (`0xFF`).

### Step 1: Dump First 2 MiB (`0x000000..0x1fffff`)
Using `flashrom` `-l ... -i <region>:<output_file>` reads only the specified range (note: older `flashrom` versions still allocate a 16 MiB file when saving full `-r`, whereas `--layout` + `-i region:file` writes just the region or slices cleanly — verify file sizes!):

```bash
mkdir -p dump && cd dump

for spec in \
  "chunk0:c0_000000_04ffff.bin" \
  "chunk1:c1_050000_0bffff.bin" \
  "chunk2:c2_0c0000_15ffff.bin" \
  "chunk3:c3_160000_1fffff.bin"; do
  region="${spec%%:*}"
  out="${spec#*:}"
  sudo flashrom -p mstarddc_spi:dev=/dev/i2c-8:49 -c "GD25Q128C" \
    -l ../layouts/dump_first2mb.layout -i "${region}:${out}" -r /dev/null
done
```

> [!TIP]
> If your `flashrom` version does not accept `-r /dev/null` with `-i region:file`, pass `-r tmp_full.bin` (which only writes the selected region when `-i` is active, or check `-i region` syntax in `flashrom --help`) and assemble `first2mb.bin` from the 4 chunks:
> ```bash
> cat c0_000000_04ffff.bin c1_050000_0bffff.bin c2_0c0000_15ffff.bin c3_160000_1fffff.bin > first2mb.bin
> ls -lh first2mb.bin  # Must be exact 2097152 bytes (0x200000)
> ```
> Always take a **second independent read** of `first2mb.bin` (or re-read `chunk0..chunk3` into `verify/`) and compare `sha256sum` before trusting a dump!

### Step 2: Confirm Upper 14 MiB (`0x200000..0xffffff`) Is Unused
Check representative 4 KiB pages across `0x200000..0xffffff` with [layouts/dump_probe_upper.layout](../layouts/dump_probe_upper.layout). All probed regions on stock `27GL850_GN88A` contain `100% 0xFF`.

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
print(f"Model: {fw[0x3219e:0x321b2].split(b'\\x00', 1)[0].decode()}")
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
dd if=first2mb.bin of=27gl850_fw_0x000000_0x1e36b3.bin bs=1 count=$((0x1e36b4))
```

---

## 5. Extracting `MAIN_00031080.bin` & `BIN_PACKAGE` Assets

### Method A: Using `mstar_extract_decompress` (`extract_mstar`)
Clone and build [mstar_extract_decompress](https://github.com/shinyquagsire23/mstar_extract_decompress):

```bash
git clone https://github.com/shinyquagsire23/mstar_extract_decompress.git
cd mstar_extract_decompress
clang -g -o extract_mstar 7alloc.c lzmadec.c ms_decompress.c zlib.c main_extract.c
```

Run extraction inside a dedicated output directory (it creates `extract/` in the current working directory):

```bash
mkdir -p unpacked && cd unpacked
/path/to/mstar_extract_decompress/extract_mstar ../27gl850_fw_0x000000_0x1e36b3.bin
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
