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
| **Bootloader String** | — | `MST9U5 BGA D32133e 16 0000000` (`Mar 15 2021 14:32:24`) |
| **SPI Flash IC** | 2 MiB (`25Q16`-class) | GigaDevice `GD25Q128C` (16 MiB = `0x1000000` bytes) |

> [!NOTE]
> Even on this 2022 `RTS5411` board, the unified MStar SDK firmware image (`MAIN_00031080.bin`) retains shared strings/drivers for sibling LG boards, including `TUSB8041`, `LP8860` (LED backlight driver), `PS8742` (Parade mux), and `NTP7515` (audio amp).

---

## 2. Scaler & CPU Architecture (`MST9U5`)

- **SoC / Scaler:** MStar `MST9U5` BGA (`0x00ff00`: `MST9U5 BGA D32133e 16 0000000`).
- **Dual-CPU Design:**
  - **AEON 32-bit little-endian RISC core** (OpenRISC-derived variable-length 16/24/32/48-bit ISA; executes `MAIN_00031080.bin` at DRAM base `0x00200000`).
  - **8051 co-processor** (PM/standby stub stored at flash `0x000000..0x001fff` and helper blocks at `0x011030..0x022030`).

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

Only the first **1,980,084 bytes (`0x000000..0x1e36b3`)** contain firmware data. Spot checks across 24 sectors from `0x200000` to `0xffffff` confirmed the entire remaining 14 MiB is erased `0xFF`.

| Flash Offset Range | Size | Description |
| :--- | :--- | :--- |
| `0x000000 .. 0x001fff` | 8 KiB | 8051 standby/boot stub |
| `0x002000 .. 0x00ff3f` | ~55.8 KiB | AEON Stage-1 (`FUN_00002000`) + Stage-2 (`0x005c1c..0x0063b3`) bootloader; version/chip string at `0x00ff00` |
| `0x00ff40 .. 0x00ffff` | 192 B | Bootloader padding (`0xFF`) |
| `0x010000 .. 0x010fdf` | ~4 KiB | `CodaTag` / dual-image slot header (`0x010000`: checked by `FUN_00002000` for value `0x11` or `1` to select backup offset `0xbf0000`, otherwise `0x000000`) |
| `0x010fe0 .. 0x010fff` | 32 B | Build tags: `MSVC0000S3` + `SBT_YYMMDD00536735000` |
| `0x011000 .. 0x01102f` | 48 B | **Chunk & CRC table** (see §4) |
| `0x011030 .. 0x022030` | ~68 KiB | Additional 8051 co-processor code blocks |
| `0x022031 .. 0x03107f` | ~60 KiB | Reserved / `0xFF` padding |
| `0x031080 .. 0x03307f` | 8 KiB | Uncompressed AP prefix (contains `MS_IMG_INFO` at `0x032180`) |
| `0x033080 .. 0x03487f` | 6 KiB | `BIN_PACKAGE` table (`count = 10`, magic `54 45 4c 09 58 33 69 00`) |
| `0x034880 .. 0x174ed4` | ~1,282 KiB | **Raw DEFLATE stream** (`wbits=-15`) of `MAIN_00031080.bin[0x3800:]` |
| `0x174ed5 .. 0x174eda` | 6 B | 4-byte LE uncompressed body length (`0x002d2b40`) + 2 trailing bytes (`51 ff` in stock; `00 00` valid) |
| `0x174edb .. 0x19ffff` | ~172 KiB | Zero-filled slack space before `BIN_PACKAGE` assets (`0x00`) |
| `0x1a0008 .. 0x1e36af` | ~270 KiB | 10 `BIN_PACKAGE` asset blobs (fonts/icons/EDIDs/OSD resources; ends with `55 aa ab cd 00 00 bb b7` at `0x1e36a8`) |
| `0x1e36b0 .. 0x1e36b3` | 4 B | **Full-image CRC-32** (`0xd286e7fe`, **big-endian** MSB-first over `0x000000..0x1e36af`) |
| `0x1e36b4 .. 0xffffff` | ~14 MiB | Unused flash (`0xFF`) |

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

### Bootloader Verification Flow (`0x002000..0x0063b3`)
1. **Stage-1 (`FUN_00002000`):** Reads `CodaTag` at `0x10000` to pick active flash base (`0x000000` or backup `0xbf0000`). Reads `MERGE_END` (`0x11020`), runs BDMA CRC-32 over `[0 : MERGE_END + 4]` expecting `0`, and jumps to Stage-2 (`0x005c1d`).
2. **Stage-2 (`0x005e80..0x0063b3`):**
   - Verifies compression magic `be ad de` at `AP_START + 0x1147` (`0x321c7`).
   - Runs BDMA CRC-32 over `[AP_START : AP_END]` and compares against LE value at `0x11014` (**infinite-loops on mismatch**).
   - Copies `[AP_START : AP_END]` into DRAM (`0x00200000..0x002037ff` + compressed payload at `0x00203800` or scratch DRAM), reads 4-byte uncompressed length at `AP_END - 6` (`0x002d2b40`), raw-inflates the DEFLATE stream into DRAM `0x00203800..0x004d633f`, and jumps to `0x00200100` (which zeros `.bss` `0x004d6340..0x0052fb50` and boots the firmware).

### Extracted `BIN_PACKAGE` Assets (`0x033080` / `0x1a0008..0x1e36af`)
Unpacking the stock image yields `MAIN_00031080.bin` (`2,974,528` bytes) plus 10 `BIN_PACKAGE` entries:
- `00_010a_001a0008.bin` (65,544 B)
- `01_0110_001b0010.bin` .. `05_0121_001b09c0.bin` (128 B each)
- `03_0112_001b0050.bin` (9,536 B)
- `06_0122_001b09e0.bin` (18,173 B)
- `07_0817_001b1bb8.bin` (807,424 B — OSD graphics/fonts)
- `08_0827_001e3038.bin` (4,792 B)
- `09_d000_001e36a8.bin` (8 B — end marker `55 aa ab cd 00 00 bb b7`)
