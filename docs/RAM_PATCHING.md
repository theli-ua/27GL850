# Volatile RAM Patching Over HDMI DDC/CI (`0xCC` `0xF6`/`0xF4`)

Instead of flashing modified firmware to the `GD25Q128C` SPI flash chip, the LG `27GL850_GN88A` (`V3.3`) scaler firmware exposes an MStar DDC/CI staging command (`0xCC` subcommands `0xF6` and `0xF4`) that writes arbitrary bytes directly into AEON DRAM over HDMI I2C (`0x37`).

Because the bootloader decompresses `MAIN_00031080.bin` into DRAM at `0x00200000..0x004d633f`, all firmware code and data patches in [docs/PATCH_AND_FLASH_PLAN.md](PATCH_AND_FLASH_PLAN.md) can be injected directly into RAM with **zero SPI flash writes and zero brick risk** — an AC power cycle immediately restores stock firmware from SPI flash.

**Prior art:** This MStar `0xCC` (`0xF6`/`0xF4`) RAM-write technique was originally discovered on the LG DualUp (`28MQ780`, MStar `MST9W00V4`) by `shinyquagsire23` ([`lg_display_manager`](https://github.com/shinyquagsire23/lg_display_manager), [Blur Busters thread](https://forums.blurbusters.com/viewtopic.php?f=7&t=11593)). The analysis below verifies the exact code paths, addresses, and port constraints in `27GL850_GN88A` (`V3.3`, `MAIN_00031080.bin`).

---

## 1. Firmware Verification (`MAIN_00031080.bin`)

### Call Chain
When a standard DDC/CI packet (source byte `0x51`) arrives with opcode `0xCC` (`-0x34`):

1. `FUN_00295f5b(ch)` reads the received packet via `FUN_002737bd(ch)` (`DAT_004d8c5a`), checks `buf[0] == 0x51` and `buf[2] == 0xCC`, and calls `FUN_0028c37a(ch)`.
2. `FUN_0028c37a(ch)` tail-calls `FUN_0027332d(ch)`.
3. `FUN_0027332d(ch)` computes the port buffer index `slot = *(uint32_t*)(0x003cf014 + ch * 0xac) - 1` (remapped through `FUN_0020dccc` when `flags & 0x20` is set) and calls:
   ```c
   FUN_002721f9(slot & 0xff, (&DAT_0051daf5)[slot * 0x80]);
   ```
4. `FUN_002721f9(slot, opcode)` checks `opcode == 0xCC`, reads the subcommand byte `sub = (&DAT_0051daf6)[slot * 0x80]`, and checks `FUN_002713f6(sub)` against a 41-entry allowlist at `0x003617bc..0x003617e5` (which includes `0xF0..0xFE`, including `0xF4` and `0xF6`). On match it dispatches to `FUN_0027169c(slot)`.

### `0xCC 0xF6` (Set Offset) and `0xCC 0xF4` (Write Bytes) in `FUN_0027169c`
Verified directly from AEON disassembly (`0x00271a42..0x00271b3d`):

- **Subcommand `0xF6` (`0x00271afc..0x00271b3d`):** Reads 4 unsigned bytes at `DAT_0051daf7..DAT_0051dafa` (`offset +3..+6` of the per-port RX buffer `DAT_0051daf4 + slot * 0x80`) as a **32-bit little-endian** integer and stores it in `DAT_004d8c3c` (clearing `DAT_004d6170 = 0`).
- **Subcommand `0xF4` (`0x00271a42..0x00271aaa`):** Computes payload length `count = (DAT_0051daf4[slot * 0x80] & 0x7f) - 2`. If `count > 0`, it copies `count` bytes starting at `DAT_0051daf7` via `bn.sbz` to:
  ```c
  *(uint8_t *)(DAT_003dc0c8 + DAT_004d8c3c + i) = payload[i];
  ```
  and advances `DAT_004d8c3c += count`.
- **Why writes hit arbitrary AEON DRAM:** `0xCC 0xF2`/`0xF4`/`0xF6`/`0xF7` is MStar's OTA staging protocol, where `0xF2` sets the staging base pointer `DAT_003dc0c8 = DAT_003dc0a4` (`0x80f60000`, stored little-endian `00 00 f6 80` at file offset `0x1dc0a4`). However, `DAT_003dc0c8` (file offset `0x1dc0c8`) is initialized to **`0x00000000`** and is only ever written by `case 0xf2` (`0x002719d3`) and `case 0xfa` (`0x00271bb7`). Leaving `0xF2` and `0xFA` unused keeps `DAT_003dc0c8 == 0x00000000`, so `0xF6` sets the exact 32-bit AEON address and `0xF4` writes bytes straight into DRAM.

---

## 2. I2C Wire Format (Raw `/dev/i2c-<N>`)

Unlike the LG DualUp (`28MQ780`), which tunnels I2C over an NXP USB HID bridge, the `27GL850` exposes I2C address `0x37` directly on its HDMI DDC bus (`/dev/i2c-<N>` on Linux).

Standard `ddcutil setvcp` cannot send `0xCC` because it always prefixes VCP writes with opcode `0x03`. Send raw I2C write transactions to slave address **`0x37`**:

```text
[0x51, 0x80 | N, 0xCC, subcmd, payload..., chk]
```

Where:
- `N = 2 + len(payload)` (`0xCC`, `subcmd`, plus payload bytes).
- `chk = 0x6E ^ 0x51 ^ (0x80 | N) ^ 0xCC ^ subcmd ^ XOR(payload)` (`0x6E = 0x37 << 1`).

Concrete packet examples:
- **Set target address `addr` (`0xF6`, `N = 6`):**
  ```text
  [0x51, 0x86, 0xCC, 0xF6, addr & 0xFF, (addr >> 8) & 0xFF, (addr >> 16) & 0xFF, (addr >> 24) & 0xFF, chk]
  ```
- **Write `K` bytes at current `DAT_004d8c3c` (`0xF4`, `N = 2 + K`):**
  ```text
  [0x51, 0x80 | (2 + K), 0xCC, 0xF4, b0, b1, ..., b(K-1), chk]
  ```

Keep each `0xF4` write small (e.g., `K <= 16` or `<= 32` bytes; the per-port RX buffer `DAT_0051daf4` is `0x80` bytes and standard DDC/CI hosts limit packets to ~32 bytes). Note that `FUN_0020c3e6` masks the length byte with `& 0x7f` (so `0x80 | N` follows the DDC/CI framing convention expected by `FUN_002737bd`).

> [!CAUTION]
> **Never send `0xCC 0xF2`, `0xCC 0xF7`, or `0xCC 0xFA`.** Those subcommands initialize OTA staging (`DAT_003dc0c8 = 0x80f60000`) and invoke SPI flash programming (`FUN_00260de5` / `FUN_00271525`). Stick strictly to `0xCC 0xF6` and `0xCC 0xF4`.

---

## 3. Critical 27GL850-Specific Constraints

### 1. Works Over HDMI (`HDMI-1` / `HDMI-2`) Only — NOT DisplayPort (`DP-1`)
This is a firmware RX-buffer layout difference verified in `FUN_0020c3e6`, `FUN_002737bd`, and `FUN_0027332d`:

- **HDMI (`ch = 1, 2`; `DAT_003cf018 = 0x00000408`, bit `0x20` clear):** `FUN_0020c3e6` stores byte 0 (`0x51`) in `DAT_004d6661[slot]` and copies starting at the length byte into `DAT_0051daf4[slot * 0x80]`. Therefore `DAT_0051daf5` holds opcode `0xCC` and `DAT_0051daf6` holds the subcommand (`0xF6`/`0xF4`), matching `FUN_0027332d` -> `FUN_002721f9`.
- **DisplayPort (`ch = 0`; `DAT_003cf018 = 0x00000120`, bit `0x20` set):** The DP AUX RX path stores the `0x51` source byte at `DAT_0051daf4`, shifting the length byte to `DAT_0051daf5` and `0xCC` to `DAT_0051daf6` (compensated inside `FUN_002737bd`, but **not** in `FUN_0027332d`). Because `FUN_0027332d` unconditionally passes `DAT_0051daf5` to `FUN_002721f9`, DP packets fail the `opcode == 0xCC` check (and even if the length byte equaled `0xCC`, `0xCC` is absent from all three subcommand allowlists: `0x003617bc..0x003617e5`, `0x00316748..0x00316761`, and `0x003174ec..0x003174f8`).
- **Active-port prerequisite on stock firmware:** Until the inactive-DDC patch (`0x00203800` + `0x002ac764`) is injected, `FUN_002ac721` only polls the currently active input, so the HDMI port must be active when injecting the initial RAM patches.

### 2. Fire-and-Forget (No DDC/CI Reply)
`FUN_0027332d` discards the return value of `FUN_002721f9` and never queues a DDC/CI TX reply. Following `lg_display_manager`, you may send `0xCC 0xF6 <addr>` twice before `0xCC 0xF4 <data>` with a short inter-packet delay (e.g., 10–20 ms), and verify that the patch took effect either:
- **By observable behavior:** e.g., patching byte `0x0029949e` (`0xbf -> 0xff`) and confirming `ddcutil --i2c-source-addr=0x50 --noverify setvcp F4 ...` switches inputs, or testing `ddcutil` on inactive `DP-1` after injecting the `0x00203800` / `0x002ac764` patch.
- **By installing a RAM-read helper:** as `display_manager.py` does, an unused `0x50` subcommand in `FUN_00299c26` can be patched in RAM to return `*(uint8_t *)addr` in its `0x50` reply buffer (`thunk_FUN_0027337a`), enabling byte-exact readback verification.

### 3. Write Ordering, Instruction Atomicity, and Cache Coherency
- **Write code caves before hooks:** Always populate the stub memory (`0x00203800..0x0020381f` and `0x00203820..0x00203875`) *before* overwriting the 4-byte `bg.jal` callsites (`0x002ac764` and `0x00297412`).
- **Keep each callsite hook in a single `0xF4` write:** Write all 4 bytes of `0x002ac764` (or `0x00297412`) in one `0xCC 0xF4` packet. Because `FUN_0027169c` runs synchronously inside `FUN_002ac721` on the single AEON core, neither callsite is mid-execution during the write.
- **D-cache / I-cache coherency:** `case 0xf4` writes via plain `bn.sbz` stores without explicit D-cache writeback or I-cache invalidation. Hot instructions (especially `0x002ac764`, which runs every main-loop iteration) may continue executing stale I-cache lines until evicted by subsequent code/DDC activity (the same cache behavior observed in `lg_display_manager`).

### 4. Volatility Across Power Cycles & Standby
- **AC power cycle:** Immediately clears DRAM; the bootloader reloads stock `MAIN_00031080.bin` from SPI flash.
- **Deep sleep / DPMS standby (CONFIRMED on hardware):** After the monitor entered deep sleep overnight, all RAM patches were gone (stock behavior restored). The PM51 8051 cold-restarts AEON on wake and the bootloader re-inflates stock firmware from SPI. Re-inject after every deep-sleep wake or power cycle (e.g. from a udev/DRM hotplug or resume hook that runs [scripts/ram_patch.py](../scripts/ram_patch.py) over the HDMI bus).
- **Choosing between RAM patching and SPI flashing:**
  - **Live testbed (recommended first step):** Test the exact binary patches from [docs/PATCH_AND_FLASH_PLAN.md](PATCH_AND_FLASH_PLAN.md) in DRAM over HDMI first, with zero risk of bricking.
  - **Permanent flashless operation:** Works without touching SPI flash if a host maintains an HDMI DDC connection to re-inject the patches after power cycles/wakes.
  - **DisplayPort-only hosts:** Because `0xCC` cannot be delivered over DP AUX, a DP-only host cannot re-inject RAM patches after a power cycle; persistent operation on a DP-only setup still requires SPI flashing ([docs/PATCH_AND_FLASH_PLAN.md](PATCH_AND_FLASH_PLAN.md)).

---

## 3b. Hardware-Verified Status

| Patch | Applied via RAM over HDMI | Result |
| :--- | :--- | :--- |
| Inactive-DDC polling (`0x00203800` cave + `0x002ac764` hook) | yes | **Works** - DDC/CI is answered on inactive input channels |
| `0x50` `0xF4` direct source switch (`0x0029949e` `bf` -> `ff`) | yes | **Works** - `ddcutil --i2c-source-addr=0x50 --noverify setvcp F4 0x90/0x91/0xd0` switches input |
| `VCP 0x60` stub (`0x00203820` + `0x00297412`) | no | untested |

Caveats: `getvcp 60` queried over an inactive-capable bus (e.g. DP while the monitor shows HDMI) can report that bus's own port rather than the displayed one, so `status` in switch scripts is unreliable in that case. All of the above is volatile (see section 3.4). [scripts/ram_patch.py](../scripts/ram_patch.py) injects the inactive-DDC patch; the 1-byte patch is one `0xF6` (twice) + one `0xF4` packet to `0x0029949e`.

## 4. Mapping Existing 27GL850 Patches to RAM Injection Order

All target addresses below are AEON DRAM addresses inside `MAIN_00031080.bin` (loaded at `0x00200000`). Full disassembly and rationale are in [docs/PATCH_AND_FLASH_PLAN.md](PATCH_AND_FLASH_PLAN.md) (§2 and §6).

| Step | Feature | DRAM Address | Size | Bytes to Write (`0xCC 0xF6` + `0xCC 0xF4`) |
| :--- | :--- | :--- | :--- | :--- |
| 1 | Inactive-DDC code cave | `0x00203800` | 32 B | 32-byte stub from [PATCH_AND_FLASH_PLAN.md §2](PATCH_AND_FLASH_PLAN.md#2-exact-patch-specification) (send in 1–2 chunks) |
| 2 | Inactive-DDC hook (`FUN_002ac721`) | `0x002ac764` | 4 B | `e7 ea e1 38` (`bg.jal 0x00203800`, replaces `e7 fb 82 08`) |
| 3 | *(Optional)* Enable `0x50` `0xF4` (`FUN_00299470`) | `0x0029949e` | 1 B | `ff` (changes `0x0029949c` `c8 c6 bf fe` -> `c8 c6 ff fe`, setting bit `14` in model mask) |
| 4 | *(Optional)* `VCP 0x60` code cave | `0x00203820` | 86 B | 86-byte stub from [PATCH_AND_FLASH_PLAN.md §6](PATCH_AND_FLASH_PLAN.md#6-research-immediate-input-switch-patch-extensions-0x50-0xf4--vcp-0x60) (send in `<= 32` B chunks) |
| 5 | *(Optional)* `VCP 0x60` hook (`FUN_002971e3`) | `0x00297412` | 4 B | `e7 ed 88 1c` (`bg.jal 0x00203820`, replaces `e7 ff e8 42`) |
