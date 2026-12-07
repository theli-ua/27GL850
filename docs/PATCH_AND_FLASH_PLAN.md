# Inactive-Input DDC Patch & Flashing Plan

This document details the firmware root-cause analysis, the exact byte-level patch to keep DDC/CI active on all inputs simultaneously, dry-run verification results, the minimal sector-level flashing procedure, and hardware recovery options.

---

## 1. Root Cause Analysis

### Why Hardware Is Already Ready
1. **Empirical check:** Switching the monitor away to HDMI and probing `/dev/i2c-9` (`card0-DP-1`) with `i2cdetect -y 9` confirms I2C targets `0x30`, `0x37`, and `0x50` continue to ACK over DisplayPort AUX.
2. **Firmware hardware trace (`MAIN_00031080.bin`):**
   - DP AUX bridge initialization (`FUN_00221f38(0)` / `FUN_002218fa(0)` and IRQ handler `FUN_0022427c`) stays enabled across source switches.
   - Input switching (`FUN_0020df2d` / `FUN_00225a19(1)`) swaps the main video link mux without shutting down the DP AUX I2C slave engine.
   - Therefore, **no hardware I2C/AUX register patch is needed**—the gating is purely in the main-loop DDC polling function.

### Where Inactive Inputs Are Ignored (`FUN_002ac721`)
In the main loop's DDC handler (`FUN_002ac721`):

```c
FUN_002a724e(0, auStack_1c);   // Read active win0 port struct (DAT_004dbb50)
FUN_00295f5b(local_f);         // Poll DDC on active win0 channel
iVar1 = FUN_002a3dd6();        // Is PIP/PBP enabled?
if (iVar1 != 0) {
    FUN_002a724e(1, auStack_1c);
    FUN_00295f5b(local_f);     // Poll DDC on PIP win1 channel
}
ch = FUN_00288868();           // Always returns 4 (unused HID/I2C channel)
FUN_00295f5b(ch);              // Poll channel 4
```

Channel mapping in `DAT_003cf014` (stride `0xac`):

| Channel (`param_1`) | Physical Port | `DAT_003cf014` (`word0`, `word1`) | Hardware Slot |
| :--- | :--- | :--- | :--- |
| `0` | **DisplayPort (DP-1)** | `0x00000003`, `0x00000120` (AUX bit `0x20`) | Slot `3` (`FUN_0020dccc`) |
| `1` | **HDMI 2** | `0x00000002`, `0x00000408` | Slot `1` |
| `2` | **HDMI 1** | `0x00000001`, `0x00000408` | Slot `0` |
| `3` | Unused / DP-2 | `0x00000004`, `0x00040020` | — |
| `4` | Unused HID / I2C | `0x00000003`, `0x00000004` | Slot `2` |

Because `FUN_00295f5b(ch)` checks the per-channel RX buffer (`FUN_002737bd(ch)`), processes DDC/CI (`0x51` -> `FUN_0029759e` / `FUN_002971e3` / `FUN_002985b9`) or LG `0x50` (`FUN_00299c26`), replies on the **same `ch`**, and clears that channel's buffer (`FUN_0027373b(1, ch)`), polling `ch = 0, 1, 2` unconditionally makes every port respond even when inactive.

> [!NOTE]
> When `FUN_002971e3` handles `VCP 0x60` (`FUN_00296833`), it always switches the primary display window (`FUN_002934df(0, port)` / `FUN_0029d3f4(0, port)`) regardless of which `ch` delivered the packet. Thus `ddcutil --bus=9 setvcp 60 0x0f` over inactive DP-1 switches the monitor back to DP-1.

---

## 2. Exact Patch Specification

### Patch 1: Callsite Redirect at `0x002ac764`
Inside `FUN_002ac721`:
- **Original (`0x002ac764`):** `e7 fb 82 08` -> `bg.jal 0x00288868` (returns `4` in `r3`)
- **Patched (`0x002ac764`):** `e7 ea e1 38` -> `bg.jal 0x00203800`
- **Followed immediately by (`0x002ac768`):** original `bg.jal 0x00295f5b` (still polls channel `4` using `r3 == 4`)

### Patch 2: 32-Byte Code Cave at `0x00203800 .. 0x0020381f`
The region `0x00203800..0x00203fff` (the first 2 KiB of the inflated `MAIN_00031080.bin[0x3800:]` payload, sitting immediately before `.text` at `0x00204000`) is **100% zero-filled**, has **zero code references**, and sits below `.bss` (`0x004d6340..0x0052fb50` zeroed by `0x0020019b`).

AEON assembly placed at `0x00203800` (32 bytes):

```asm
00203800: 9c 3c        bt.addi r1, -0x4      ; push return addr slot
00203802: 0d 21 00     bn.sw   0x0(r1), r9
00203805: 98 60        bt.movi r3, 0         ; channel 0 (DP-1)
00203807: e4 12 4e a8  bg.jal  0x00295f5b
0020380b: 98 61        bt.movi r3, 1         ; channel 1 (HDMI-2)
0020380d: e4 12 4e 9c  bg.jal  0x00295f5b
00203811: 98 62        bt.movi r3, 2         ; channel 2 (HDMI-1)
00203813: e4 12 4e 90  bg.jal  0x00295f5b
00203817: 0d 21 02     bn.lwz  r9, 0x0(r1)   ; pop lr
0020381a: 9c 24        bt.addi r1, 0x4
0020381c: 98 64        bt.movi r3, 4         ; preserve original r3 = 4 for 0x002ac768
0020381e: 85 29        bt.jr   r9
```

> [!TIP]
> **AEON `bg.jal` Encoding Note:** `bg.jal` encodes a signed 26-bit byte offset `(target - pc) << 1` masked into `0xe4000000 | ((disp << 1) & 0x03fffffe)`. Depending on bits 25:24 of the shifted offset, the top opcode byte is `0xe4..0xe7` (`0xe7` for negative offsets like `0x002ac764 -> 0x00203800`, and `0xe4` for positive offsets like `0x00203807 -> 0x00295f5b`).

---

## 3. Repacking & Dry-Run Verification

Run [scripts/patch_and_repack.py](../scripts/patch_and_repack.py) on your verified stock dump:

```bash
python3 scripts/patch_and_repack.py \
  dump/first2mb.bin \
  dump/first2mb_patched_allports.bin \
  --out-main dump/MAIN_00031080_patched.bin \
  --layout-out dump/flash_patch_verified.layout
```

What the script updates automatically:
1. Recompresses `MAIN_00031080.bin[0x3800:]` with raw DEFLATE (`wbits=-15`, `level=9`), appending the 4-byte LE uncompressed length (`0x002d2b40`) and 2 zero bytes (`0x00 0x00`).
2. Zero-pads `ap_end .. 0x19ffff` cleanly before `BIN_PACKAGE`.
3. Updates `MS_IMG_INFO.u32CompressedLength` at `0x0321ca`.
4. Updates the chunk table at `0x011008` (`DRAM_BASE + ap_len`), `0x01100c` (`AP_END`), and `0x011014` (LE MSB-first CRC-32 over `[0x031080 : AP_END]`).
5. Updates the full-image BE MSB-first CRC-32 trailer at `0x1e36b0`.

### Verified Output Checksums (Exact Match on `27GL850_GN88A` V3.3)
- `ap_len = 0x00143538` (shrinks slightly vs stock `0x00143e5b`)
- `ap_end = 0x001745b8` (leaves ~175 KiB margin before `BIN_PACKAGE` at `0x001a0000`)
- `ap_crc = 0x9fc6132e` (stored LE at `0x011014`)
- `full_crc = 0x92cfc69a` (stored BE at `0x1e36b0`)

### Dry-Run Checks Already Passed
- **`extract_mstar` round-trip:** Unpacking `27gl850_fw_patched_allports.bin` yields a decompressed `MAIN_00031080.bin[0x3800:]` matching byte-for-byte.
- **Ghidra AEON re-analysis (`lg_27gl850_verify_patch`):** Disassembles and decompiles `0x00203800` cleanly to `FUN_00295f5b(0); FUN_00295f5b(1); FUN_00295f5b(2); return 4;` and `FUN_002ac721` cleanly.
- **Bootloader Stage-1 & Stage-2 simulation:** Verified both `crc32_msb(fw[:0x1e36b4]) == 0` and `crc32_msb(fw[0x31080:ap_end]) == ap_crc`, `be ad de` magic, and raw `inflate` size.

---

## 4. Partial Sector-Level Flashing Plan

Comparing the stock 2 MiB dump against `first2mb_patched_allports.bin` shows only **4 contiguous 4 KiB erase-sector ranges** differ (**1,296 KiB total**), listed in [layouts/flash_patch.layout](../layouts/flash_patch.layout):

```text
011000:011fff patch0    (4 KiB   — chunk table + CRC header at 0x11000)
032000:032fff patch1    (4 KiB   — MS_IMG_INFO u32CompressedLength at 0x321ca)
034000:174fff patch2    (1284 KiB — compressed AP body + slack up to 0x174fff)
1e3000:1e3fff patch3    (4 KiB   — full-image CRC-32 trailer at 0x1e36b0)
```

Crucially, **`0x000000..0x010fff` (8051 boot stub + AEON Stage-1/Stage-2 bootloader) is never erased or written.**

### Step-by-Step Flashing Procedure (Do Over HDMI DDC!)
> [!CAUTION]
> **Do NOT flash over DisplayPort AUX.** Connect an HDMI cable from your Linux host to **HDMI 1** or **HDMI 2** on the monitor, switch the monitor to that HDMI input, confirm `flashrom -p mstarddc_spi:dev=/dev/i2c-X:49` detects `GD25Q128C`, and make sure you have a verified `first2mb.bin` backup stored safely off the machine before writing.

1. **Create a 16 MiB padded image** (if your `flashrom` requires `--layout` image size to equal the 16 MiB chip size):
   ```bash
   python3 scripts/patch_and_repack.py \
     dump/first2mb.bin \
     dump/gd25q128c_patched_allports.bin \
     --pad-size 0x1000000
   ```
   *(If you already have a 16 MiB `stock_16mb.bin`, passing it as `<input_fw>` automatically preserves 16 MiB size.)*

2. **Double-check that only `patch0..patch3` differ** between `stock_16mb.bin` and `gd25q128c_patched_allports.bin` (optional sanity check).

3. **Write only the 4 patched regions with `flashrom`:**
   Replace `/dev/i2c-X` with the active HDMI DDC bus:
   ```bash
   sudo flashrom -p mstarddc_spi:dev=/dev/i2c-X:49 -c "GD25Q128C" \
     -l layouts/flash_patch.layout \
     -i patch0 -i patch1 -i patch2 -i patch3 \
     -w dump/gd25q128c_patched_allports.bin
   ```
   `flashrom` automatically performs read-before-erase, sector erase (`4 KiB`), write, and verify on each included region.

4. **Power-cycle the monitor completely:**
   Unplug AC power (or turn off at the power brick) for 10 seconds so both the 8051 PM controller and AEON scaler cold-boot from SPI flash.

5. **Post-flash verification:**
   - Confirm monitor boots normally and OSD displays properly.
   - Switch monitor to HDMI, then from the Linux host connected on DP (`/dev/i2c-9`):
     ```bash
     ddcutil --bus=9 getvcp 60          # Should now return 0x11 or 0x12 instead of timing out!
     ddcutil --bus=9 setvcp 60 0x0f     # Should switch the monitor back to DP-1!
     ```

---

## 5. Risk Assessment & Recovery (Unbricking)

- **Main risk:** If an I2C transfer drops mid-erase/write or `0x11014`/`0x1e36b0` fails verification on reboot, Stage-1/Stage-2 bootloader halts in an infinite loop before starting the main application (meaning no display output and no `0x49` DDC ISP bridge if ISP init sits in AP or Stage-2 loops before enabling it).
- **Why recovery is straightforward:** Because `0x000000..0x010fff` is untouched and you have a verified stock dump (`first2mb.bin`), unbricking only requires opening the monitor rear shell, clipping a **CH341A** (3.3 V!) SPI programmer onto the **`GD25Q128C`** IC, and flashing back either `first2mb.bin` (`0x000000..0x1fffff`) or just `layouts/flash_patch.layout` from stock `first2mb.bin`.
- **Voltage warning:** `GD25Q128C` is a **3.3 V** SPI flash chip (ensure any CH341A programmer has the 3.3 V mod or level shifter, and disconnect AC power while clipped in-circuit; desolder/lift VCC or use low-drive mode if the board back-powers the scaler rail).
