# Inactive-Input DDC Patch & Flashing Plan

This document details the firmware root-cause analysis, the exact byte-level patch to keep DDC/CI active on all inputs simultaneously, dry-run verification results, the minimal sector-level flashing procedure, and hardware recovery options.

> [!TIP]
> **Zero-risk RAM alternative (HDMI only):** Before writing SPI flash, the exact same DRAM patches (`0x00203800`, `0x002ac764`, `0x0029949e`, `0x00203820`, `0x00297412`) can be injected directly into volatile AEON RAM over HDMI DDC/CI using MStar opcode `0xCC` (`0xF6`/`0xF4`), with zero SPI writes and automatic reset on power cycle. See [docs/RAM_PATCHING.md](RAM_PATCHING.md).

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

Channel mapping in `DAT_003cf014` (stride `0xac`, assigned by port config `DAT_003e421c` `model_idx = 7` from `DAT_003e420c = 0xc987`):

| Channel (`param_1`) | Physical Port | `DAT_003cf014` (`word0`, `word1`) | Hardware Slot |
| :--- | :--- | :--- | :--- |
| `0` | **DisplayPort (DP-1)** | `0x00000003`, `0x00000120` (AUX bit `0x20`) | Slot `3` (`FUN_0020dccc`) |
| `1` | **HDMI 1** (`slot 0`, `port_idx 0`) | `0x00000002`, `0x00000408` | Slot `1` (`FUN_0020c3e6(1)`) |
| `2` | **HDMI 2** (`slot 1`, `port_idx 1`) | `0x00000001`, `0x00000408` | Slot `0` (`FUN_0020c3e6(0)`) |
| `3` | Unused / DP-2 | `0x00000004`, `0x00040020` | Slot `4` |
| `4` | Unused HID / I2C | `0x00000003`, `0x00000004` | Slot `2` (`FUN_0020c3e6(2)`) |

Because `FUN_00295f5b(ch)` immediately checks the per-channel RX-ready flag (`FUN_0028c3a6(ch)` -> `FUN_002732d9(ch)` -> `DAT_004d6020[slot] == 5`) and returns with zero bus or buffer side effects when idle, polling `ch = 0, 1, 2` unconditionally is safe in both active and standby/no-signal states. When a packet arrives on any inactive port (HDMI ISR `FUN_0020cc4c` -> `FUN_0020c3e6`, DP AUX ISR `FUN_00221f38` -> `FUN_002218fa`), `FUN_00295f5b(ch)` reads that channel's buffer (`FUN_002737bd(ch)`), processes DDC/CI (`0x51`) or LG `0x50` (`FUN_00299c26`), replies on the **same `ch`**, and clears that channel's flag (`FUN_0027373b(1, ch)`).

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
0020380b: 98 61        bt.movi r3, 1         ; channel 1 (HDMI-1)
0020380d: e4 12 4e 9c  bg.jal  0x00295f5b
00203811: 98 62        bt.movi r3, 2         ; channel 2 (HDMI-2)
00203813: e4 12 4e 90  bg.jal  0x00295f5b
00203817: 0d 21 02     bn.lwz  r9, 0x0(r1)   ; pop lr
0020381a: 9c 24        bt.addi r1, 0x4
0020381c: 98 64        bt.movi r3, 4         ; preserve original r3 = 4 for 0x002ac768
0020381e: 85 29        bt.jr   r9
```

> [!TIP]
> **AEON `bg.jal` Encoding Note:** `bg.jal` encodes a signed 25-bit byte offset (`-0x1000000..+0x0ffffff`) with `(target - pc) << 1` stored in bits 25:1 (`0xe4000000 | ((disp << 1) & 0x03fffffe)`), where bit 0 = `0` selects `bg.jal` (vs bit 0 = `1` for `bg.j`). Depending on bits 25:24 of the shifted offset, the top opcode byte is `0xe4..0xe7` (`0xe7` for negative offsets like `0x002ac764 -> 0x00203800`, and `0xe4` for positive offsets like `0x00203807 -> 0x00295f5b`).

---

## 3. Repacking & Dry-Run Verification

Run [scripts/patch_and_repack.py](../scripts/patch_and_repack.py) from the **repository root** (if you ran `cd dump` during dumping, run `cd ..` first) on your verified stock dump:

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
- **`extract_mstar` round-trip:** Unpacking `first2mb_patched_allports.bin` yields a decompressed `MAIN_00031080.bin[0x3800:]` matching byte-for-byte.
- **Ghidra 12.2 AEON audit (`pyghidra`):**
  - Disassembled & decompiled `0x00203800` cleanly (`FUN_00295f5b(0); FUN_00295f5b(1); FUN_00295f5b(2); return 4;`), matching stock AEON 4-byte stack-frame prologue/epilogue (`FUN_00223675`).
  - Confirmed zero real xrefs into `0x00203800..0x00203fff` (Ghidra's lone speculative xref at `0x0036ebc3` is the ASCII string `" > \0"` = `0x00203e20`).
  - Confirmed Stage-1 (`FUN_00002376` / `FUN_00002000`) and Stage-2 (`0x005c1d` / `FUN_00005e80`) bootloader behavior, including `CodaTag == 0x00`, BDMA CRC-32 checks, raw DEFLATE (`wbits = -15`, `Z_FINISH`), and unused 2-byte trailer at `AP_END - 2`.
  - Confirmed message-queue callback `FUN_002ae7a6` (`DAT_004db99c`) synchronously copies all 4 payload bytes into the 20-entry ring buffer at `0x004dbbfc` (safe for stack buffers).
- **Bootloader Stage-1 & Stage-2 simulation:** Verified both `crc32_msb(fw[:0x1e36b4]) == 0` and `crc32_msb(fw[0x31080:ap_end]) == ap_crc`, `be ad de` magic, clean raw `inflate` EOF, and byte-for-byte preservation of bootloader (`0x000000..0x010fff`), `BIN_PACKAGE` (`0x1a0000..0x1e36af`), and upper flash (`0x1e36b4..`).

---

## 4. Partial Sector-Level Flashing Plan

Comparing the stock 2 MiB dump against `first2mb_patched_allports.bin` shows only **4 contiguous 4 KiB erase-sector ranges** differ (**1,296 KiB total**), listed in [layouts/flash_patch.layout](../layouts/flash_patch.layout):

```text
011000:011fff patch0    (4 KiB   — chunk table + CRC header at 0x11000; preserves PM51 8051 code at 0x11080..0x11fff)
032000:032fff patch1    (4 KiB   — MS_IMG_INFO u32CompressedLength at 0x321ca)
034000:174fff patch2    (1284 KiB — compressed AP body + slack up to 0x174fff)
1e3000:1e3fff patch3    (4 KiB   — full-image CRC-32 trailer at 0x1e36b0)
```

Crucially:
- **`0x000000..0x010fff` (8051 boot stub + AEON Stage-1/Stage-2 bootloader + `CodaTag`) is never erased or written.**
- **`0x3d0000..0x3fffff` (factory color-calibration LUTs, factory data `0x3fe000`, and OSD NVRAM) is never erased or written.**

### Pre-Flash Safety Checklist
> [!CAUTION]
> **Do NOT flash over DisplayPort AUX, and NEVER omit `-l`, `-i`, or `-N`.**
> 1. **Use HDMI DDC only & set explicit binary path:** Connect an HDMI cable from your Linux host to **HDMI 1** or **HDMI 2**, switch the monitor to that HDMI input, and identify its bus (`/dev/i2c-X`) via `ddcutil detect`. Because `sudo` resets `PATH` via `secure_path`, set `FLASHROM` to the full path of your `mstarddc_spi`-enabled `flashrom` binary:
>    ```bash
>    FLASHROM=/path/to/flashrom   # e.g. /usr/sbin/flashrom or .../flashrom/builddir/flashrom
>    I2C_DEV=/dev/i2c-8           # replace with your HDMI DDC bus
>    ```
> 2. **Stop DDC polling daemons & disable host power management:** Stop KDE PowerDevil DDC brightness service, `ddcutil-service`, `ddccontrol`, or any background scripts touching `/dev/i2c-*`. Disable host suspend, screen-lock DPMS sleep, and GPU runtime PM for the full **~10–15+ minute** flashing window, and do not hotplug displays or open display settings.
> 3. **Verify dual-read backups off-box:** Confirm you have two identical SHA-256 reads of `dump/first2mb.bin` (passing both CRC-32 checks) **plus** `dump/nvram_calib_3d0000_3fffff.bin` stored safely off the machine.
> 4. **Generate per-region patched & stock rollback slices (no 16 MiB `0xFF`-padded image needed):**
>    Using `--region-dir` emits a dynamically computed `flash_patch.layout` (safe across different `zlib` implementations whose compressed size could shift `patch2`'s upper bound or change region count) plus exact `patchN.bin` and `stock_patchN.bin` slices. Because `-w` is invoked with **no** global 16 MiB image file, `flashrom` aborts immediately if `-l` is ever accidentally omitted—eliminating the risk of overwriting `0x3d0000..0x3fffff` with `0xFF`.
>    ```bash
>    python3 scripts/patch_and_repack.py \
>      dump/first2mb.bin \
>      dump/first2mb_patched_allports.bin \
>      --region-dir dump/flash_regions
>
>    # Inspect whether the generated layout matches the reference layout (patch2 upper bound can vary slightly by zlib version)
>    diff -u layouts/flash_patch.layout dump/flash_regions/flash_patch.layout || true
>
>    # Build dynamic -i region arrays from the generated layout (handles any region count safely)
>    PATCH_ARGS=()
>    STOCK_ARGS=()
>    while read -r _ region; do
>      [[ -n "$region" ]] || continue
>      PATCH_ARGS+=(-i "${region}:dump/flash_regions/${region}.bin")
>      STOCK_ARGS+=(-i "${region}:dump/flash_regions/stock_${region}.bin")
>    done < dump/flash_regions/flash_patch.layout
>    printf 'Regions to flash: %s\n' "${PATCH_ARGS[*]}"
>    ```
>    *(If your workflow requires a 16 MiB full image for an external programmer, pass `--pad-size 0x1000000` only when paired with `-l`, or splice `dump/nvram_calib_3d0000_3fffff.bin` into `0x3d0000..0x3fffff`.)*

### Step-by-Step Flashing Procedure (`-N` + `noreset=1` + 4 KiB Canary Workflow)

> [!IMPORTANT]
> **Why `-N`, `noreset=1`, and the 4 KiB canary test are mandatory:**
> - **Without `-N`**, `flashrom` reads the **entire 16 MiB chip** before writing AND reads the **entire 16 MiB chip again** after writing (~50+ minutes over 100 kHz I2C). With `-N`, `flashrom` operates only on the 4 included regions (`1,296 KiB`), which still performs **4 passes** (pre-read + post-erase blank-check readback + page writes + post-write verify ≈ **5.1 MiB** of I2C traffic, plus **1.27 MiB** in Step 3 `-v`) taking **~10–15+ minutes** at 100 kHz I2C.
> - **With `noreset=1`**, `flashrom` keeps the scaler halted in ISP mode between commands (and `mstarddc_spi` auto-disables reset on any I2C error), allowing independent verification and immediate in-ISP rollback before ever rebooting.
> - **Why run the 4 KiB canary first:** Dumping only uses 5-byte I2C writes (`default_spi_read`), whereas flashing uses `default_spi_write_256` (`max_data_write = 256`), sending **261-byte** I2C writes (`0x10` + `0x02` + 3-byte addr + 256 data). Testing a single unused erased 4 KiB sector (`0x200000:0x200fff`, safely between the 2 MiB firmware and `0x3d0000` calibration/NVRAM) proves 261-byte page programming and 4 KiB erase work on your GPU HDMI I2C controller *before* erasing `patch0` (`0x011000`).

1. **Enter ISP mode and verify SPI write protection does not overlap target regions (`noreset=1` avoids a reset right before writing):**
   ```bash
   sudo "$FLASHROM" -p "mstarddc_spi:dev=${I2C_DEV}:49,noreset=1" -c "GD25Q128C" --wp-status
   ```
   On this `27GL850_GN88A` unit, live `--wp-status` reports:
   - `Protection range: start=0x00f00000 length=0x00100000 (upper 1/16)`
   - `Protection mode: hardware`

   Because `#WP` is hardware-asserted (`SRP0=1`), `flashrom` prints `Unsetting lock bit(s) failed.` and ignores the fallback unlock failure (`flashrom.c`), then verifies via `can_change_target_regions()` that none of the included `-i` layout regions overlap `0x00f00000..0x00ffffff`. Since `patch0..patch3` (`0x011000..0x1e3fff`) and the canary (`0x200000..0x200fff`) are well below `0x00f00000`, per-region writes proceed normally (and full-chip writes without `-i` are blocked by `flashrom` as an extra safeguard).
   - **Abort before writing** if `--wp-status` shows a protected range overlapping `0x000000..0x200fff`. If a software-only BP range (`Protection mode: disabled`, non-zero range) overlaps `0x000000..0x200fff`, clear both mode and range with `--wp-disable --wp-range=0,0` (keeping `noreset=1`):
   ```bash
   sudo "$FLASHROM" -p "mstarddc_spi:dev=${I2C_DEV}:49,noreset=1" -c "GD25Q128C" --wp-disable --wp-range=0,0
   ```

2. **4 KiB 261-byte I2C write/erase canary test on unused `0x200000:0x200fff` (recommended):**
   ```bash
   # 2a. Read 0x200000..0x200fff and verify it is 100% erased (0xFF) before touching it
   sudo "$FLASHROM" -p "mstarddc_spi:dev=${I2C_DEV}:49,noreset=1" -c "GD25Q128C" \
     -l layouts/canary_test.layout -i canary:dump/canary_orig.bin -r
   python3 -c 'd = open("dump/canary_orig.bin", "rb").read(); assert d == b"\xff" * 0x1000, "0x200000 is not erased 0xFF — abort canary!"'

   # 2b. Program a 4 KiB pattern (proves 261-byte I2C page write + verify on your HDMI adapter)
   python3 -c 'open("dump/canary_pattern.bin", "wb").write(bytes([i & 0xff for i in range(0x1000)]))'
   sudo "$FLASHROM" -p "mstarddc_spi:dev=${I2C_DEV}:49,noreset=1" -c "GD25Q128C" \
     -l layouts/canary_test.layout -i canary:dump/canary_pattern.bin -N -w

   # 2c. Restore 0x200000..0x200fff back to 0xFF (proves 4 KiB 0x20 erase + clean restoration)
   sudo "$FLASHROM" -p "mstarddc_spi:dev=${I2C_DEV}:49,noreset=1" -c "GD25Q128C" \
     -l layouts/canary_test.layout -i canary:dump/canary_orig.bin -N -w
   ```
   If Step 2b fails (e.g. GPU I2C controller rejects 261-byte writes), **stop here** and release ISP mode cleanly (Step 5)—zero firmware sectors were touched! If Step 2c fails, retry Step 2c until `VERIFIED.` before proceeding or releasing ISP.

3. **Write ONLY the patched regions while holding ISP mode (`-N` + `noreset=1`, per-region slices):**
   ```bash
   sudo "$FLASHROM" -p "mstarddc_spi:dev=${I2C_DEV}:49,noreset=1" -c "GD25Q128C" \
     -l dump/flash_regions/flash_patch.layout "${PATCH_ARGS[@]}" -N -w
   ```
   `flashrom` reads only the included regions, erases modified blocks (4 KiB `0x20` on `patch0`/`patch1`/`patch3`; aligned 4/32/64 KiB `0x20`/`0x52`/`0xD8` strictly clipped inside `patch2`), writes, and verifies before exiting with the scaler still halted in ISP mode.

4. **Independent post-write verification (still in ISP mode — DO NOT power-cycle yet):**
   Run an explicit verify pass (`-v` verifies only included layout regions):
   ```bash
   sudo "$FLASHROM" -p "mstarddc_spi:dev=${I2C_DEV}:49,noreset=1" -c "GD25Q128C" \
     -l dump/flash_regions/flash_patch.layout "${PATCH_ARGS[@]}" -v
   ```
   - **If Step 3 or Step 4 reports ANY error (NACK, erase failure, or verify mismatch):**
     **DO NOT power-cycle the monitor!** The scaler is still in ISP mode and reachable on `0x49`. Either retry Step 3 or immediately roll back to stock using the per-region stock slices:
     ```bash
     sudo "$FLASHROM" -p "mstarddc_spi:dev=${I2C_DEV}:49,noreset=1" -c "GD25Q128C" \
       -l dump/flash_regions/flash_patch.layout "${STOCK_ARGS[@]}" -N -w
     ```
     Confirm `VERIFIED.` before releasing ISP mode.

5. **Release ISP mode and cold-boot the monitor (only after `VERIFIED.`):**
   Send a clean probe without `noreset=1` (triggers `MSTARDDC_SPI_RESET`), then unplug AC power (or turn off at the power brick) for 10 seconds so both the 8051 PM51 controller and AEON scaler cold-boot from SPI flash:
   ```bash
   sudo "$FLASHROM" -p "mstarddc_spi:dev=${I2C_DEV}:49" -c "GD25Q128C"
   ```

6. **Post-flash functional verification:**
   - Confirm monitor boots normally and OSD displays properly.
   - Switch monitor to HDMI, then from the Linux host connected on DP (`/dev/i2c-9`):
     ```bash
     ddcutil --bus=9 getvcp 60                     # Should now return 0x11 or 0x12 instead of timing out!
     # Base FUN_002ac721-only patch: switch via VCP 0xF0 Quick-Select (e.g. HDMI-1 -> DP-1 = 1 step up)
     ddcutil --bus=9 --noverify setvcp F0 0x0000   # Close any open OSD first
     ddcutil --bus=9 --noverify setvcp F0 0x040B
     ddcutil --bus=9 --noverify setvcp F0 0x0407
     ddcutil --bus=9 --noverify setvcp F0 0x0444
     # Or, if the §6 immediate-switch extensions are applied:
     ddcutil --bus=9 --noverify setvcp 60 0x0f
     ```

---

## 5. Risk Assessment & Recovery (Unbricking)

- **Main risk:** If power is lost mid-write or the monitor is power-cycled while `0x11014`/`0x1e36b0` fails verification, Stage-2 bootloader (`FUN_00005e80`) retries infinitely before starting the main application (meaning no display output and no `0x49` DDC ISP bridge if ISP init runs in AP). Keeping `noreset=1` until `VERIFIED.` eliminates rebooting into a bad flash on any recoverable I2C error.
- **Why hardware recovery is straightforward:** Because `0x000000..0x010fff` (bootloader) and `0x3d0000..0x3fffff` (calibration/NVRAM) are untouched and you have verified stock backups (`first2mb.bin` and `nvram_calib_3d0000_3fffff.bin`), unbricking only requires opening the monitor rear shell, clipping a **CH341A** (3.3 V!) SPI programmer onto the **`GD25Q128C`** IC, and flashing back the per-region stock slices (`dump/flash_regions/flash_patch.layout` + `-i patchN:stock_patchN.bin -N -w`)—never full-erasing `0x3d0000..0x3fffff`.
- **Voltage warning:** `GD25Q128C` is a **3.3 V** SPI flash chip (ensure any CH341A programmer has the 3.3 V mod or level shifter, and disconnect AC power while clipped in-circuit; desolder/lift VCC or use low-drive mode if the board back-powers the scaler rail).

---

## 6. Research: Immediate Input-Switch Patch Extensions (`0x50` `0xF4` & `VCP 0x60`)

The following two extensions have been reverse-engineered and verified via Ghidra AEON disassembly/decompilation and full repack dry-run, though they are **not yet enabled in [scripts/patch_and_repack.py](../scripts/patch_and_repack.py)** (SPI repack builds the inactive-DDC patch **and Extension A**; `verify_only_intended_diffs` asserts MAIN differs from stock only at `0x002ac764`, `0x00203800..1f` and `0x0029949e`. Dry run: ap_len `0x143535`, ap_crc `0xc21b13b7`, full_crc `0xfa069631`, same 4 sector ranges / 1296 KiB. Extension B is not included). **Extension A (`0x50` `0xF4`) has been verified working on hardware via RAM injection** ([RAM_PATCHING.md](RAM_PATCHING.md)); Extension B is still untested.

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
- **No-op OSD dismissal:** `FUN_002971e3` queues Close OSD (`msg 0x80`, `sub=0`) *before* dispatching `case 0x60`, so sending `setvcp 60` for the already-active port skips `FUN_002a8001` modeset/blanking as intended but still closes an open OSD.
- **Asynchronous queue timing:** `FUN_002ae667` drains queued OSD/system messages (`FUN_002ae55b`) *before* polling DDC (`FUN_002ac721`), so message `0x60` executes on the next main-loop iteration.
- **Recommended `ddcutil` flag (`--noverify`):** `ddcutil setvcp 60` sends a verification `getvcp 60` (`FUN_0029759e` -> `FUN_002a4265`) ~50 ms after writing; pass `--noverify` in case `FUN_002a4265` has not yet updated or the host's active DP link retrains during switch.
- **15 s no-signal auto-switch timer:** `FUN_002a8001` -> `FUN_002a7e38` arms 15 s timer `0xe` (`&LAB_002ae946` -> `0x002ad245` -> `FUN_002a19a3`), which auto-switches away if the target port has no active video signal and Auto Input Switch is enabled.
- **Combined dry-run repack (all-ports + Extension A + Extension B):**
  - `ap_len = 0x143588`, `ap_end = 0x174608`, `ap_crc = 0x44d8768f`, `full_crc = 0x92a2e2a4`.
  - Bootloader Stage-1/Stage-2 CRC simulation passes, and changed 4 KiB flash sectors stay **identical** to [layouts/flash_patch.layout](../layouts/flash_patch.layout) (`011000:011fff`, `032000:032fff`, `034000:174fff`, `1e3000:1e3fff`; `1,296 KiB` total).
