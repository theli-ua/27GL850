# Hardware & Firmware Architecture (`27GL850_GN88A` / 2022 Revision)

This document records the hardware and flash/firmware layout reverse-engineered from a live **2022-manufactured LG UltraGear 27GL850-B** unit and its dumped `GD25Q128C` SPI flash.

---

## 1. Monitor Identity & Live Probe Data

### EDID & `ddcutil detect --verbose`
- **Manufacturer ID:** `GSM` (LG Electronics)
- **Model Name (EDID):** `LG ULTRAGEAR`
- **Product Code:** `23423` (`0x5b7f`)
- **Serial Number:** `202NTZNLR093`
- **Manufacture Date:** 2022, Week 2
- **EDID Version:** `1.4` (1 extension block)
- **Video Input:** Digital DisplayPort, 10-bit color depth (`0xb5`), DPMS standby supported
- **MCCS Version:** `2.1`
- **Controller Manufacturer:** `Mstar`
- **Firmware Version (DDC/CI):** `3.3`

### Board Revision Differences (`RTS5411` vs `TUSB8041`)
| Attribute | 2019/2020 Revision (`27GL850.zip`) | 2022 Revision (This Unit) |
| :--- | :--- | :--- |
| **USB 3.0 Hub IC** | TI `TUSB8041` | Realtek `RTS5411` (`0bda:5411` USB 3.0 / `0bda:0411` USB 2.0 via `lsusb`) |
| **Internal Firmware Version** | `V3.18` | `V3.3` (`MS_IMG_INFO` model `27GL850_GN88A`, build `2021-09-07 18:22:00`) |
| **Bootloader String** | — | `MST9U5 BGA D32133e 16 0000000` (`Mar 15 2021 14:32:24` at `0x004fe6`, header tag `14:33:11` at `0x00ffc0`) |
| **SPI Flash IC** | 2 MiB (`25Q16`-class) | GigaDevice `GD25Q128C` (16 MiB = `0x1000000` bytes) |

> [!NOTE]
> Even on this 2022 `RTS5411` board, the unified MStar SDK firmware image (`MAIN_00031080.bin`) retains shared strings/drivers for sibling LG boards, including `TUSB8041`, `LP8860` (LED backlight driver), `PS8742` (Parade mux), and `NTP7515` (audio amp).

---

## 2. Scaler & CPU Architecture (`MST9U5`)

- **SoC / Scaler:** MStar `MST9U5` BGA (`0x00ff00`: `MST9U5 BGA D32133e 16 0000000`).
- **Dual-CPU Design:**
  - **AEON 32-bit little-endian RISC core** (OpenRISC-derived variable-length 16/24/32/48-bit ISA; executes `MAIN_00031080.bin` at DRAM base `0x00200000`).
  - **8051 co-processor** (PM/standby stub stored at flash `0x000000..0x001fff` and PM51 standby firmware at `0x011080..0x022029`).

### I2C DDC Bus Architecture
Probing the DisplayPort AUX-to-I2C bridge (`/dev/i2c-9`) with `i2cdetect -y 9`—**even while the monitor's active input is switched away to HDMI**—shows all three standard DDC targets responding:

```text
     0  1  2  3  4  5  6  7  8  9  a  b  c  d  e  f
...
30: 30 -- -- -- -- -- -- 37 -- -- -- -- -- -- -- --
40: -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- --
50: 50 -- -- -- -- -- -- -- -- -- -- -- -- -- -- --
```

| 7-bit I2C Addr | Function |
| :--- | :--- |
| `0x30` | E-DDC segment pointer |
| `0x37` | Standard DDC/CI (`MCCS`, source-address byte `0x51`) **and** LG proprietary OnScreen Control (`0x50` source-address byte via `ddcutil --i2c-source-addr=0x50`; dispatched by `FUN_00295f5b` -> `FUN_00299c26`) |
| `0x49` | MStar ISP / SPI flash bridge (unlocked by writing `"MSTAR"`; used by `flashrom -p mstarddc_spi` over HDMI/VGA/DVI DDC) |
| `0x50` | EDID EEPROM (read-only 256-byte EDID; *not* the LG `0x50` command address — `0x50` is DDC packet byte 0 on I2C slave `0x37`) |

---

## 3. SPI Flash Memory Map (`GD25Q128C`, 16 MiB)

The main firmware image occupies **`0x000000..0x1e36b3`** (1,980,084 bytes). Both static analysis of `MAIN_00031080.bin` (`DAT_003e61a8 == 1`, `FUN_0028b7fd`, `FUN_0028ba33`, `FUN_0028c1c2`, `FUN_0028be0e`, `FUN_0028bff8`, `FUN_0028e5fc`, `FUN_00273a9f`, and `FUN_00299c26` `case 0xf8`) and a live dual-verified HDMI SPI dump confirm that **factory calibration LUTs (`0x3d4000..0x3d4fff`), wear-leveled NVRAM (`0x3fa000..0x3fcfff`), factory data (`0x3fe000..0x3fefff`), and secondary OSD/user NVRAM (`0x3ff000..0x3fffff`) reside in `0x3d0000..0x3fffff` (192 KiB, just below 4 MiB)**—a range missed by coarse upper-flash spot checks.

On live hardware (`flashrom --wp-status`), the `GD25Q128C` also ships with **hardware write protection (`SRP0=1`, `#WP` pin asserted)** covering only the **upper 1/16 (`0x00f00000..0x00ffffff`, 1 MiB)**. The lower 15 MiB (`0x000000..0xefffff`)—containing firmware, the `0x200000` canary sector, and `0x3d0000..0x3fffff`—is outside that protected range.

> [!CAUTION]
> **Never full-erase the `GD25Q128C` or flash without explicit per-region `-i` flags.** In `flashrom`, passing `-l <layout>` alone (without `-i <region>[:<file>]` and `-N`) still erases and writes the entire 16 MiB chip. Always use the dynamically generated `--region-dir` layout (`dump/flash_regions/flash_patch.layout`), per-region `-i patchN:patchN.bin` flags, and `-N` as documented in [docs/PATCH_AND_FLASH_PLAN.md](PATCH_AND_FLASH_PLAN.md)—erasing `0x3d0000..0x3fffff` destroys factory color-calibration LUTs, factory data (`0x3fe000`), and OSD NVRAM.

| Flash Offset Range | Size | Description |
| :--- | :--- | :--- |
| `0x000000 .. 0x001fff` | 8 KiB | 8051 standby/boot stub |
| `0x002000 .. 0x00ff1f` | ~55.8 KiB | AEON Stage-1 (`FUN_00002376` / `FUN_00002000`) + Stage-2 (`0x005c1d..0x00aad8`, size `0x4ebc`) bootloader; chip string at `0x00ff00..0x00ff1f` |
| `0x00ff20 .. 0x00ffff` | 224 B | Zero-padded (`0x00`) bootloader header trailer with build date/time (`Mar 15 2021` / `14:33:11`) at `0x00ffc0..0x00ffd4` |
| `0x010000 .. 0x010fdf` | ~4 KiB | `CodaTag` / dual-image slot header (`0x010000`: `0x00` in stock; valid values `0x00`/`0x01`/`0x10`/`0x11`, where `(tag & 0xf) == 1` selects backup slot `0xbf0000` and `0` selects primary `0x000000`) |
| `0x010fe0 .. 0x010fff` | 32 B | Build tags: `MSVC0000S3` + `SBT_YYMMDD00536735000` |
| `0x011000 .. 0x01107f` | 128 B | **Chunk & CRC table** (`0x011000..0x01102f`, see §4) + flags (`0x011060..0x011067`) |
| `0x011080 .. 0x022029` | ~68 KiB | 8051 PM51 standby firmware (shares the `0x011000..0x011fff` 4 KiB erase sector with the chunk table; base `0x011080` programmed by Stage-1 `FUN_00002000`) |
| `0x02202a .. 0x03107f` | ~60 KiB | Reserved / `0xFF` padding |
| `0x031080 .. 0x03307f` | 8 KiB | Uncompressed AP prefix (contains `MS_IMG_INFO` at `0x032180`) |
| `0x033080 .. 0x03487f` | 6 KiB | `BIN_PACKAGE` table (`count = 10`, magic `54 45 4c 09 58 33 69 00`) |
| `0x034880 .. 0x174ed4` | ~1,282 KiB | **Raw DEFLATE stream** (`wbits=-15`) of `MAIN_00031080.bin[0x3800:]` |
| `0x174ed5 .. 0x174eda` | 6 B | 4-byte LE uncompressed body length (`0x002d2b40`) + 2 trailing bytes (`51 ff` in stock; `00 00` valid and unread by Stage-2) |
| `0x174edb .. 0x19ffff` | ~172 KiB | Zero-filled slack space before `BIN_PACKAGE` assets (`0x00`) |
| `0x1a0000 .. 0x1e36af` | ~270 KiB | `BIN_PACKAGE` header (`0x1a0000..0x1a0007`) + 10 asset blobs (`0x1a0008..0x1e36af`: SECU R2/HDCP coprocessor firmware, `tNoF` font tables, `MST` OSD graphics/resources, and end marker `55 aa ab cd 00 00 bb b7` at `0x1e36a8`; embedded EDID tables reside inside `MAIN_00031080.bin`) |
| `0x1e36b0 .. 0x1e36b3` | 4 B | **Full-image CRC-32** (`0xd286e7fe`, **big-endian** MSB-first over `0x000000..0x1e36af`) |
| `0x1e36b4 .. 0x3cffff` | ~1.9 MiB | Unused flash (`0xFF`) |
| `0x3d0000 .. 0x3effff` | 128 KiB | Factory calibration / LUT slots `0..8` (`FUN_00273a9f`, `FUN_0028e5fc`) |
| `0x3f0000 .. 0x3f5fff` | 24 KiB | Calibration gamma / color-matrix tables (`FUN_0028e5fc` slots `0xc..0xe`) |
| `0x3fa000 .. 0x3fbfff` | 8 KiB | Wear-leveled primary NVRAM bank (`8 × 0x400` slots, magic `0x74`, checksum at `+0x3fe`) |
| `0x3fc000 .. 0x3fcfff` | 4 KiB | NVRAM backup bank (`FUN_0028be0e`: `0x3fc000` + `0x3fc800`) |
| `0x3fd000 .. 0x3fdfff` | 4 KiB | Direct NVRAM region (`0x680..0x7ff` -> `0x3fd000..0x3fd17f`) |
| `0x3fe000 .. 0x3fefff` | 4 KiB | Factory data block (readable via LG `0x50` subcommand `0xF8`) |
| `0x3ff000 .. 0x3fffff` | 4 KiB | Wear-leveled secondary NVRAM bank (`8 × 0x80` slots, magic `0x74`, checksum at `+0x7e`) |
| `0x400000 .. 0xffffff` | 12 MiB | Unused flash (`0xFF`; dual-image backup slot offset `0xbf0000` unused on stock) |

---

## 4. Headers, Compression & Dual Checksums

### Chunk Table (`0x011000`)
All fields in `0x011000..0x01102f` are **32-bit little-endian**:

| Offset | Stock Value | Meaning |
| :--- | :--- | :--- |
| `0x011000` | `0x00031080` | `AP_START` — flash offset of main AEON application |
| `0x011004` | `0x00200000` | `DRAM_BASE` — target DRAM load address |
| `0x011008` | `0x00343e5b` | `DRAM_BASE + AP_LEN` (`0x200000 + 0x143e5b`) |
| `0x01100c` | `0x00174edb` | `AP_END` (`AP_START + AP_LEN`) |
| `0x011010` | `0x00000000` | Reserved |
| `0x011014` | `0x9f590597` | **AP CRC-32 (little-endian)** over flash `[0x031080 : AP_END]` |
| `0x011020` | `0x001e36b0` | `MERGE_END` — byte offset where full-image CRC-32 trailer sits |
| `0x011024` | `0x00011000` | Chunk table self-offset |

### `MS_IMG_INFO` (`0x032180`, mirrors DRAM `0x00201100`)
- `0x032180`: `0x55aa5678` (`u32Magic`)
- `0x03218c`: `0x000014b9` (build/customer ID)
- `0x03219c`: `0x0052` (`u16BoardType`)
- `0x03219e`: `"27GL850_GN88A"` (`u8ModelName`)
- `0x0321b2`: `"PANEL_NAME"`
- `0x0321c7`: `be ad de` (`CompressMagicNum` — checked by Stage-2 bootloader)
- `0x0321ca`: `0x00143e5b` (`u32CompressedLength` = `AP_LEN`, little-endian)
- `0x0321ce`: `0x00003800` (uncompressed AP prefix length: `0x031080..0x03487f`, copied directly into DRAM `0x00200000..0x002037ff`)

### CRC-32 Algorithm (Exact Hardware BDMA Match)
Unlike standard Ethernet/zlib CRC-32 (which is reflected/LSB-first with `init=0xFFFFFFFF` and `xorout=0xFFFFFFFF`), the `MST9U5` hardware BDMA CRC engine computes a **non-reflected (MSB-first)** CRC-32:

- **Polynomial:** `0x04c11db7`
- **Initial value:** `0x00000000`
- **Final XOR:** `0x00000000`
- **No input/output bit reflection**

Note the **endianness difference** between the two stored CRCs:
1. **AP CRC (`0x011014`):** Stored **little-endian**, calculated over `fw[0x031080 : AP_END]`.
2. **Full-Image CRC (`0x1e36b0`):** Stored **big-endian**, calculated over `fw[0x000000 : 0x1e36b0]`. Appending this big-endian 4-byte word causes `crc32_msb(fw[0x000000 : 0x1e36b4]) == 0`.

### Bootloader Verification Flow (`0x002000..0x00aad8`)
1. **Stage-1 (`FUN_00002376` -> `FUN_00002000`):** Reads `CodaTag` at `0x10000` twice to pick active flash base (`0x000000` for `0x00`/`0x10` or backup `0xbf0000` for `0x01`/`0x11`). When `CodaTag` is valid (`0x00` in stock), Stage-1 skips the dual-image fallback full-CRC check (`FUN_00003e06` over `[0 : MERGE_END + 4]` expecting `0`), configures the PM51 8051 base (`0x011080`), copies Stage-2 (`0x005c1d`, size `0x4ebc`) to DRAM `0x01000100`, and jumps to it. Keeping the full-image CRC at `0x1e36b0` valid is still required so the fallback CRC path passes if ever invoked.
2. **Stage-2 (`0x005c1d` -> `FUN_00005e80`):**
   - Verifies compression magic `be ad de` at `AP_START + 0x1147` (`0x321c7`).
   - Runs BDMA CRC-32 over `[AP_START : AP_END]` and compares against the LE value at `0x11014` (**retries infinitely on mismatch**).
   - Copies `[AP_START : AP_START + 0x3800]` directly into DRAM `0x00200000..0x002037ff` and copies `align_up(AP_LEN - 0x3800, 16)` bytes from `AP_START + 0x3800` into scratch DRAM `0x01100000`.
   - Reads `AP_LEN` from DRAM `0x0020114a` (`MS_IMG_INFO`), reads the 4-byte LE uncompressed length from `AP_END - 6` (`0x002d2b40`; the final 2 bytes at `AP_END - 2` are never read), raw-inflates (`wbits = -15`, `Z_FINISH`, using 10 MiB scratch heap `0x02100000..0x02b00000`) into DRAM `0x00203800..0x004d633f`, and jumps to `0x00200100` (which invalidates I/D caches, zeros `.bss` `0x004d6340..0x0052fb50`, and boots `FUN_0026d93f`).

### Extracted `BIN_PACKAGE` Assets (`0x033080` / `0x1a0008..0x1e36af`)
Unpacking the stock image yields `MAIN_00031080.bin` (`2,974,528` bytes) plus 10 `BIN_PACKAGE` entries:
- `00_010a_001a0008.bin` (65,544 B)
- `01_0110_001b0010.bin`, `02_0111_001b0030.bin`, `04_0120_001b09a0.bin`, `05_0121_001b09c0.bin` (128 B each)
- `03_0112_001b0050.bin` (9,536 B)
- `06_0122_001b09e0.bin` (18,173 B)
- `07_0817_001b1bb8.bin` (807,424 B decompressed — OSD graphics/fonts)
- `08_0827_001e3038.bin` (4,792 B)
- `09_d000_001e36a8.bin` (8 B — end marker `55 aa ab cd 00 00 bb b7`)
