# LG UltraGear 27GL850-B (`27GL850_GN88A`) — DDC/CI Control & Inactive-Input Firmware Patch

This repository documents the hardware, SPI flash layout, DDC/CI & OSD control interface (`ddcutil`), firmware extraction workflow, and a verified firmware patch/flashing plan for the **LG UltraGear 27GL850-B** monitor (specifically the **2022 `RTS5411` board revision**, internal firmware `V3.3` / `27GL850_GN88A`).

## Goal

The primary goal is to **control input sources (`VCP 0x60`) and monitor UI/settings over I2C (`ddcutil`)**, **including when the monitor is currently switched away to a different input**.

By default on stock firmware:
- When you switch away from DisplayPort (e.g. from `DP-1` on Linux to `HDMI-1` on another machine), the MST9U5 DP AUX bridge stays electrically responsive (`0x30`, `0x37`, and `0x50` still ACK on `/dev/i2c-9`), **but the firmware's main DDC polling loop (`FUN_002ac721`) only polls the currently active display input channel** (plus optional PIP and an unused channel 4).
- As a result, `ddcutil` commands sent over an inactive input time out and cannot switch the monitor back.
- **Stock input-switch quirks:** Even on the active input, stock `27GL850_GN88A` (`V3.3`) does **not** switch inputs via standard `setvcp 60` (`FUN_00296833` is miswired to Aspect Ratio `0..4`) or LG `0x50` subcommand `0xF4` (`FUN_00299470` blocks model ID `14` = `0x0e` via bitmask `0x003dbffe`). On stock firmware, input switching requires virtual OSD Quick-Select key injection (`VCP 0xF0`: `0x040B` / `0x0406` / `0x0407` / `0x0444`).

The implemented firmware patch in [scripts/patch_and_repack.py](scripts/patch_and_repack.py) updates `FUN_002ac721` to poll all physical input DDC channels (`0` = DP, `1` = HDMI-2, `2` = HDMI-1, `4` = HID/I2C) regardless of which source is active. See [docs/PATCH_AND_FLASH_PLAN.md](docs/PATCH_AND_FLASH_PLAN.md) for the additional researched immediate-switch patch extensions (`0x50` `0xF4` at `0x0029949c` and `VCP 0x60` at `0x00297412` + `0x00203820`).

> [!WARNING]
> **Hardware Revision Warning:** LG shipped at least two distinct hardware revisions under the `27GL850` name:
> - **2019/2020 revision:** Uses a TI `TUSB8041` USB 3.0 hub and ~2 MB SPI flash (`27GL850.zip`, V3.18).
> - **2022 revision (documented here):** Uses a Realtek `RTS5411` USB 3.0 hub (`0bda:5411` / `0bda:0411`), MStar `MST9U5` scaler, and a `GD25Q128C` 16 MB SPI flash (V3.3, `27GL850_GN88A`).
>
> **Never flash firmware from another revision or model (e.g. `27GL850` V3.18 or `27GP850` V3.6.0).** Always dump and patch your own unit's SPI flash.

## Repository Contents

| Path | Description |
| :--- | :--- |
| [docs/HARDWARE.md](docs/HARDWARE.md) | EDID identity, `MST9U5` scaler, `GD25Q128C` flash layout, USB hub/peripheral notes, `MS_IMG_INFO`, `BIN_PACKAGE`, compression, and dual MSB-first CRC32 checksums. |
| [docs/UI_AND_DDC_CONTROL.md](docs/UI_AND_DDC_CONTROL.md) | Complete guide to controlling the monitor UI and settings with `ddcutil` (input switching `0x60`, brightness/contrast, gamer presets `0x15`, response time `0xF6`, black stabilizer `0xF8`, Adaptive-Sync `0xF7`, 1ms MBR `0xFA`, virtual OSD/joystick keys `0xF0`, firmware version readout `0xAF`, and LG proprietary `0x50` commands). |
| [docs/FIRMWARE_DUMP_AND_EXTRACT.md](docs/FIRMWARE_DUMP_AND_EXTRACT.md) | How to safely dump the 16 MB `GD25Q128C` flash over HDMI DDC (`flashrom -p mstarddc_spi`), verify upper flash `0xFF` padding, and unpack `MAIN_00031080.bin` + assets via `extract_mstar`. |
| [docs/PATCH_AND_FLASH_PLAN.md](docs/PATCH_AND_FLASH_PLAN.md) | Reverse-engineering findings, byte-level patch (`0x002ac764` + `0x00203800` cave), repacking & bootloader CRC verification, partial 4 KB sector flashing plan, and CH341A recovery notes. |
| [scripts/patch_and_repack.py](scripts/patch_and_repack.py) | Standalone Python tool that patches `MAIN_00031080`, recompresses with raw deflate, updates `MS_IMG_INFO` and chunk headers, recomputes both MSB-first CRC32s, simulates bootloader verification, and outputs minimal changed 4 KB flash sectors. |
| [layouts/flash_patch.layout](layouts/flash_patch.layout) | Minimal 4-region `flashrom` layout (1,296 KiB total) touching only modified sectors and leaving the bootloader untouched. |
| [layouts/dump_first2mb.layout](layouts/dump_first2mb.layout) | Chunked `flashrom` read layout for dumping the occupied first 2 MiB (`0x000000..0x1fffff`) reliably over I2C. |
| [layouts/dump_probe_upper.layout](layouts/dump_probe_upper.layout) | Spot-check `flashrom` read layout across `0x200000..0xffffff` to verify the upper 14 MiB of `GD25Q128C` is unused (`0xFF`). |

## Quick Summary of Key Addresses

- **I2C addresses on DDC:** `0x30` (E-DDC segment), `0x37` (DDC/CI `0x51` and LG OnScreen Control `0x50` via source-address byte 0 / `--i2c-source-addr=0x50`), `0x49` (MStar ISP/SPI flash bridge via `"MSTAR"` unlock), `0x50` (EDID EEPROM).
- **Occupied SPI flash:** `0x000000..0x1e36b3` (1,980,084 bytes) on a 16 MiB `GD25Q128C`; `0x1e36b4..0xffffff` is `0xFF`.
- **Decompressed AEON image (`MAIN_00031080.bin`):** Loaded at DRAM `0x00200000` (2,974,528 bytes = `0x2d6340`).
- **Inactive-DDC fix (implemented):** Redirect `bg.jal 0x00288868` at `0x002ac764` to a 32-byte stub at `0x00203800` that calls `FUN_00295f5b` for channels `0`, `1`, `2`, and returns `4` for the original `bg.jal 0x00295f5b` at `0x002ac768`.
- **Immediate input-switch extensions (researched & verified in Ghidra/repack dry-run):**
  - `0x50` `0xF4`: Patch `0x0029949c` (`bf fe` -> `ff fe`) so model ID `14` (`0x0e`) passes `FUN_00299470` (`0x003dbffe` -> `0x003dfffe`).
  - `VCP 0x60`: Redirect `0x00297412` to an 86-byte stub at `0x00203820` mapping `0x11`/`0x12`/`0x0f` -> msg `0x60` (`0xf4`) with active-port guard (`0x004dbb5c`), falling back to `FUN_00296833` for Aspect Ratio (`0..4`).
