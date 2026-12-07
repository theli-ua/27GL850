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
> `FUN_00295f5b` handles both standard `0x51` DDC/CI and LG `0x50` packets on any polled channel. However, on `27GL850_GN88A` (`V3.3`), **neither `setvcp 60` nor `0x50` `0xF4` switches inputs on stock firmware**:
> - `FUN_002971e3` `case 0x60` calls `FUN_00296833`, which sets **Aspect Ratio** (`0..4`) and ignores `0x0f`/`0x11`/`0x12`.
> - `FUN_00299c26` `case 0xf4` calls `FUN_00299470`, which rejects model ID `14` (`0x0e`) via bitmask `0x003dbffe`.
>
> With only the base `FUN_002ac721` patch, use `VCP 0xF0` Quick-Select keys (`0x040B` / `0x0406` / `0x0407` / `0x0444`) over inactive DP-1 to switch back. To support direct immediate switching via `setvcp 60` and `0x50` `setvcp F4`, see **§6** below.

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
     ddcutil --bus=9 getvcp 60                     # Should now return 0x11 or 0x12 instead of timing out!
     # Base FUN_002ac721-only patch: switch via VCP 0xF0 Quick-Select (e.g. HDMI-1 -> DP-1 = 1 step up)
     ddcutil --bus=9 --noverify setvcp F0 0x040B
     ddcutil --bus=9 --noverify setvcp F0 0x0407
     ddcutil --bus=9 --noverify setvcp F0 0x0444
     # Or, if the §6 immediate-switch extensions are applied:
     ddcutil --bus=9 --noverify setvcp 60 0x0f
     ```

---

## 5. Risk Assessment & Recovery (Unbricking)

- **Main risk:** If an I2C transfer drops mid-erase/write or `0x11014`/`0x1e36b0` fails verification on reboot, Stage-1/Stage-2 bootloader halts in an infinite loop before starting the main application (meaning no display output and no `0x49` DDC ISP bridge if ISP init sits in AP or Stage-2 loops before enabling it).
- **Why recovery is straightforward:** Because `0x000000..0x010fff` is untouched and you have a verified stock dump (`first2mb.bin`), unbricking only requires opening the monitor rear shell, clipping a **CH341A** (3.3 V!) SPI programmer onto the **`GD25Q128C`** IC, and flashing back either `first2mb.bin` (`0x000000..0x1fffff`) or just `layouts/flash_patch.layout` from stock `first2mb.bin`.
- **Voltage warning:** `GD25Q128C` is a **3.3 V** SPI flash chip (ensure any CH341A programmer has the 3.3 V mod or level shifter, and disconnect AC power while clipped in-circuit; desolder/lift VCC or use low-drive mode if the board back-powers the scaler rail).

---

## 6. Research: Immediate Input-Switch Patch Extensions (`0x50` `0xF4` & `VCP 0x60`)

The following two extensions have been reverse-engineered and verified via Ghidra AEON disassembly/decompilation and full repack dry-run, though they are **not yet enabled in [scripts/patch_and_repack.py](../scripts/patch_and_repack.py)**.

### Extension A: Enable LG `0x50` `setvcp F4` (2-Byte Mask Fix at `0x0029949c`)
In `FUN_00299470`, the model ID check reads `FUN_00287758()` (`DAT_003e4204 & 0x7f` = `14` / `0x0e`, initialized in `FUN_002891a3` to `0x98e`) and tests `(1 << id) & 0x003dbffe`. Bit `14` (`0x4000`) is `0`, so writes to `0x50` `0xF4` return immediately.

- **Original (`0x0029949c`):** `c8 c6 bf fe` -> `bg.ori r6, r6, 0xbffe` (mask `0x003dbffe`)
- **Patched (`0x0029949c`):** `c8 c6 ff fe` -> `bg.ori r6, r6, 0xfffe` (mask `0x003dfffe`, bit `14` set)

With bit `14` enabled, `FUN_00299079` maps `0x90 -> 0` (HDMI-1), `0x91 -> 1` (HDMI-2), `0xd0 -> 2` (DP-1), and `0xd1/0xd2 -> 3`, queuing message `0x60` (`{0xf4, SH, port}`) into `FUN_002a305c` -> `0x002a5607` -> `FUN_002a6f57` -> `FUN_002a8001`.
- **Command:** `ddcutil --bus=9 --i2c-source-addr=0x50 --noverify setvcp F4 <0x90|0x91|0xd0>`
- **No active-port guard:** `FUN_00299470` queues `0x60` unconditionally; sending `0x50` `0xF4` for the currently active port re-runs `FUN_002a8001` (modeset blanking + 15 s timer).

### Extension B: Fix Standard `0x51` `setvcp 60` (`0x00297412` + 86-Byte Cave at `0x00203820`)
`FUN_002971e3` `case 0x60` (`0x00297412`, the sole caller of `FUN_00296833`, preceded by `bt.mov r3, r13` with zero-extended `SL` and automatic OSD close when `FUN_002989b2() == 0`) can be redirected into the free zero-filled cave immediately following the 32-byte all-ports stub (`0x00203820..0x00203fff` is 100% zero):

- **Callsite (`0x00297412`):** `e7 ff e8 42` (`bg.jal 0x00296833`) -> `e7 ed 88 1c` (`bg.jal 0x00203820`)

**86-byte AEON stub at `0x00203820..0x00203875`:**
- Maps MCCS input codes: `0x11 -> 0` (HDMI-1), `0x12 -> 1` (HDMI-2), `0x0f -> 2` (DP-1).
- Any other value (e.g. `0..4` for Aspect Ratio) tail-calls `0x00296833` (`bg.j 0x00296833`) with `r3` preserved.
- Reads active win0 port byte `*(uint8_t*)0x004dbb5c` (populated by `FUN_002a721e`) and returns immediately if `port` is already active (avoiding redundant re-sync).
- Otherwise writes `{0xf4, 0x00, port, 0x00}` on stack and calls `FUN_002a305c(0x60, sp)`.

```asm
00203820: c0 60 02 20      bg.sfeqi r3, 0x11
00203824: 20 00 55         bn.bf    0x00203839      ; HDMI-1
00203827: c0 60 02 40      bg.sfeqi r3, 0x12
0020382b: 20 00 49         bn.bf    0x0020383d      ; HDMI-2
0020382e: c0 60 01 e0      bg.sfeqi r3, 0x0f
00203832: 20 00 3d         bn.bf    0x00203841      ; DP-1
00203835: e4 12 5f fd      bg.j     0x00296833      ; fallback: Aspect Ratio (0..4)
00203839: 98 e0            bt.movi  r7, 0x0
0020383b: 90 08            bt.j     0x00203843
0020383d: 98 e1            bt.movi  r7, 0x1
0020383f: 90 04            bt.j     0x00203843
00203841: 98 e2            bt.movi  r7, 0x2
00203843: c0 c0 09 c1      bg.movhi r6, 0x4e
00203847: fc c6 bb 5c      bg.addi  r6, r6, -0x44a4 ; r6 = 0x004dbb5c (active win0 port)
0020384b: 10 c6 00         bn.lbz   r6, 0x0(r6)
0020384e: d4 c7 01 32      bg.beq   r6, r7, 0x00203874
00203852: 9c 38            bt.addi  r1, -0x8
00203854: 0d 21 04         bn.sw    0x4(r1), r9
00203857: 50 c0 f4         bn.ori   r6, r0, 0xf4
0020385a: 18 c1 00         bn.sbz   0x0(r1), r6
0020385d: 18 01 01         bn.sbz   0x1(r1), r0
00203860: 18 e1 02         bn.sbz   0x2(r1), r7
00203863: 18 01 03         bn.sbz   0x3(r1), r0
00203866: 50 60 60         bn.ori   r3, r0, 0x60
00203869: 88 81            bt.mov   r4, r1
0020386b: e4 13 ef e2      bg.jal   0x002a305c
0020386f: 0d 21 06         bn.lwz   r9, 0x4(r1)
00203872: 9c 28            bt.addi  r1, 0x8
00203874: 85 29            bt.jr    r9
```

### Runtime Behavior & Repack Dry-Run Impact
- **Asynchronous queue timing:** `FUN_002ae667` drains queued OSD/system messages (`FUN_002ae55b`) *before* polling DDC (`FUN_002ac721`), so message `0x60` executes on the next main-loop iteration.
- **Recommended `ddcutil` flag (`--noverify`):** `ddcutil setvcp 60` sends a verification `getvcp 60` (`FUN_0029759e` -> `FUN_002a4265`) ~50 ms after writing; pass `--noverify` in case `FUN_002a4265` has not yet updated or the host's active DP link retrains during switch.
- **15 s no-signal auto-switch timer:** `FUN_002a8001` -> `FUN_002a7e38` arms 15 s timer `0xe` (`&LAB_002ae946` -> `0x002ad245` -> `FUN_002a19a3`), which auto-switches away if the target port has no active video signal and Auto Input Switch is enabled.
- **Combined dry-run repack (all-ports + Extension A + Extension B):**
  - `ap_len = 0x143588`, `ap_end = 0x174608`, `ap_crc = 0x44d8768f`, `full_crc = 0x92a2e2a4`.
  - Bootloader Stage-1/Stage-2 CRC simulation passes, and changed 4 KiB flash sectors stay **identical** to [layouts/flash_patch.layout](../layouts/flash_patch.layout) (`011000:011fff`, `032000:032fff`, `034000:174fff`, `1e3000:1e3fff`; `1,296 KiB` total).
