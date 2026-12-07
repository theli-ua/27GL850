# Controlling the LG 27GL850 UI & Settings via `ddcutil`

This guide documents all DDC/CI (MCCS) VCP codes, virtual OSD/joystick controls (`VCP 0xF0`), firmware version readout (`VCP 0xAF`), and LG proprietary `0x50` commands reverse-engineered directly from `MAIN_00031080.bin` (`FUN_0029759e`, `FUN_002971e3`, `FUN_00299c26`, `FUN_002ad3e6`, and `f_002a5607`).

---

## 1. Discovering the Monitor & Bus

```bash
# Detect monitor and its assigned I2C bus (example: /dev/i2c-9 for DP-1)
ddcutil detect --verbose

# Query full capabilities string
ddcutil --bus=9 capabilities

# Inspect raw I2C targets (works even when monitor is switched away!)
i2cdetect -y 9
```

> [!NOTE]
> - `detect` does not take `--bus`; run `ddcutil detect --verbose` directly.
> - On **unpatched stock firmware**, DDC/CI (`0x37`, both `0x51` MCCS and `0x50` LG proprietary packets) is only polled by the firmware for the **currently active input** (`FUN_002ac721`). Once patched with [scripts/patch_and_repack.py](../scripts/patch_and_repack.py), commands sent over an inactive DP or HDMI port are accepted normally.

### Firmware Capabilities String (`0x003f563f`)
The monitor's base template at `0x003f563f` starts with `model(WK95U)`. While `FUN_002888d1` constructs `"27GL850/GN88A"` (length `13`), `FUN_002985b9` only overwrites the 5-byte `WK95U` slot if `strlen < 8`, so live `ddcutil capabilities` retains `model(WK95U)` (verified live on `/dev/i2c-9`):

```text
(prot(monitor)type(lcd)model(WK95U)cmds(01 02 03 0C E3 F3)vcp(02 04 05 08 10 12 14(05 08 0B ) 16 18 1A 52 60(03 11 12 0F 10 ) AC AE B2 B6 C0 C6 C8 C9 D6(01 04) DF 62 8D F4 F5(01 02 03 04) F6(00 01 02) 4D 4E 4F 15(01 06 11 13 14 15 18 19 20 22 23 24 28 29 32 48) F7(00 01 02 03) F8(00 01) F9 E4 E5 E6 E7 E8 E9 EA EB EF FA(00 01) FD(00 01) FE(00 01 02) FF)mccs_ver(2.1)mswhql(1))
```

---

## 2. Input Source Switching (`VCP 0x60`)

Reading and writing `VCP 0x60` are asymmetric on stock `27GL850_GN88A` (`V3.3`) firmware:

### Reading Active Input (`getvcp 60` — Works on Stock)
Handled by `case 0x60` in `FUN_0029759e` -> `FUN_002a4265`:

| `getvcp 60` Value | Input Port | `FUN_002a4265` Index |
| :--- | :--- | :--- |
| `0x0f` (`15`) | **DisplayPort (DP-1)** | `4` |
| `0x11` (`17`) | **HDMI 1** | `0` |
| `0x12` (`18`) | **HDMI 2** | `1` |

```bash
ddcutil --bus=9 getvcp 60
```

### Stock Firmware Bug: `setvcp 60` Is Miswired to Aspect Ratio (`FUN_00296833`)
Although `capabilities` advertises `60(03 11 12 0F 10 )`, `FUN_002971e3` `case 0x60` (`0x00297412`) calls `FUN_00296833(SL)`, which **changes Aspect Ratio, not Input Source**:
- Values `0..4` are remapped (`0->4, 1->0, 2->1, 3->2, 4->3`) and written via `FUN_002934df(0, mode)` / `FUN_0028ec1f(0, mode, ...)` (gated on `FUN_002a3dd6() == 0`, factory lock `iVar1 + 0x295 != 1`, and Adaptive-Sync/FreeSync `FUN_0029459f(4)`).
- Any value `>= 5`—including `0x0f` (`15`), `0x11` (`17`), and `0x12` (`18`)—**fails `if (param_1 < 5)` and is silently ignored**.

> [!IMPORTANT]
> - On **stock firmware**, use **OSD Quick-Select key injection (`VCP 0xF0`)** (see §6) to switch inputs over DDC.
> - To make `ddcutil setvcp 60 <0x0f|0x11|0x12>` (or `0x50` `setvcp F4`) switch inputs directly, see the researched immediate-switch patch extensions in [docs/PATCH_AND_FLASH_PLAN.md](PATCH_AND_FLASH_PLAN.md#6-research-immediate-input-switch-patch-extensions-0x50-0xf4--vcp-0x60).

---

## 3. Core Picture, Color, Audio & Power VCPs

### Common Controls
| VCP | Name | Range / Values | Example (`ddcutil`) | Firmware Notes |
| :--- | :--- | :--- | :--- | :--- |
| `0x10` | **Brightness** | `0` – `100` | `ddcutil setvcp 10 50` | Blocked when dynamic brightness/auto-dimming flag `FUN_00293d48() != 0`; calls `FUN_002970b0`. |
| `0x12` | **Contrast** | `0` – `100` | `ddcutil setvcp 12 70` | Dispatches OSD message `0x80` (`sub=5` -> `FUN_00296f9e`). |
| `0x14` | **Color Preset** | `0x05` (6500K / Custom), `0x08` (9300K), `0x0B` (User) | `ddcutil setvcp 14 0x05` | Dispatches OSD message `0x80` (`sub=7` -> `FUN_00296ee6`). |
| `0x16` | **Red Gain** | `0` – `100` | `ddcutil setvcp 16 50` | Dispatches OSD message `0x80` (`sub=9` -> `FUN_00296ae0`). |
| `0x18` | **Green Gain** | `0` – `100` | `ddcutil setvcp 18 50` | Same handler as `0x16`. |
| `0x1A` | **Blue Gain** | `0` – `100` | `ddcutil setvcp 1A 50` | Same handler as `0x16`. |
| `0x69` | **Color Temp (Kelvin)** | `16-bit` (e.g. `0x1964` = `6500` K) | `ddcutil --permit-unknown-feature setvcp 69 0x1964` | Dispatches OSD message `0x80` (`sub=8` -> `FUN_00296d8a`). Step table in `FUN_0029759e` spans `4000K..10000K`. Requires `--permit-unknown-feature` (`0x69` is `< 0xE0` and non-standard in MCCS). |
| `0x62` | **Headphone/Audio Volume** | `0` – `100` | `ddcutil setvcp 62 40` | `FUN_00296a2a`, triggers OSD bar update (`msg 0x80`, `sub=1` -> volume/OSD). |
| `0x8D` | **Audio Mute** | `1` = Mute, `2` = Unmute (`0` re-applies current mute state & shows audio OSD bar) | `ddcutil setvcp 8D 2` | `FUN_002969d6`. |
| `0xD6` | **Power Mode (DPMS)** | `0x01` = On, `0x04` = Standby/Off (`0x05` is ignored by firmware) | `ddcutil setvcp D6 0x04` | `FUN_002969b7` (`case 0xD6` at `0x002972fa`; `0x05` returns early). |

### Resets (`0x04`, `0x05`, `0x08`)
- `ddcutil setvcp 04 1`: **Factory Reset** (`FUN_002958b8` — resets picture, input/PIP, and OSD settings; blocked if `iVar3 + 0x295 != 0`).
- `ddcutil setvcp 05 1`: **Brightness/Contrast Reset** (`FUN_002970e0` — sets brightness `100`, contrast `70`).
- `ddcutil setvcp 08 1`: **Color Reset** (`FUN_00295573` — resets per-mode RGB gains/presets/color settings).

### Read-Only Info & Timing VCPs
| VCP | Meaning | Notes |
| :--- | :--- | :--- |
| `0xAC` | Horizontal Frequency (`Hz`) | Returns `u32` scaled by `100` (`FUN_002a3560() * 100`). |
| `0xAE` | Vertical Refresh Rate (`0.01 Hz`) | Returns `FUN_002a3560() * 10` (e.g. `14400` for 144 Hz). |
| `0xB2` | Flat Panel Sub-pixel Layout | Advertised in `capabilities` but unimplemented in `FUN_0029759e` (returns unsupported). |
| `0xB6` | Display Technology | Fixed `3` (`LCD TFT`). |
| `0xC0` | Display Usage Time | Returns 16-bit backlight/panel hours (`*(uint16_t *)FUN_00293361()`). |
| `0xC6` | Application Enable Key | Returns `0x0068`. |
| `0xC8` | Display Controller Type | Returns `FUN_0028c38a()` (MStar controller ID). |
| `0xC9` | Display Firmware Level | Fixed `0x0303` (`V3.3`). |
| `0xDF` | VCP Version | `0x0201` (`2.1`). |

---

## 4. LG Picture / Game Modes (`VCP 0x15`)

Writing `VCP 0x15` sends OSD message `0x80` (`sub=6`, `SL=value`) to `FUN_002966df`. Reading `VCP 0x15` maps the current internal mode index (`FUN_0029404a(0)`) to the LG mode code:

| `VCP 0x15` Value | Internal Mode Index | Picture / Game Mode (LG Standard Mapping) |
| :--- | :--- | :--- |
| `0x2D` (`45`) | `0` | Gamer 1 |
| `0x31` (`49`) | `1` | Gamer 2 |
| `0x30` (`48`) | `2` | Vivid / Custom |
| `0x01` (`1`) | `3` | Reader |
| `0x0F` (`15`) | `4` | Cinema / Photo |
| `0x19` (`25`) | `5` | Dark Room 1 |
| `0x32` (`50`) | `6` | FPS |
| `0x1E` (`30`) | `7`, `8` | RTS |
| `0x1F` (`31`) | `9` | Color Weakness |
| `0x2E` (`46`) | `10` | sRGB |
| `0x16` (`22`) | `11` | Calibration 1 |
| `0x17` (`23`) | `12` | Calibration 2 |
| `0x18` (`24`) | `13` | Calibration 3 |
| `0x06` (`6`) | `14` | HDR Effect |
| `0x27` (`39`) | `15` | HDR Vivid / Standard HDR |
| `0x2C` (`44`) | `16` | HDR Game / Cinema |
| `0x14` (`20`) | `17` | DCI-P3 / Mode 17 |
| `0x12` (`18`) | `18` | Calibration / Native |
| `0x13` (`19`) | `19` | Mode 19 |
| `0x24` (`36`) | `20` | Mode 20 |

> [!NOTE]
> The exact subset of modes active on `27GL850_GN88A` depends on `capabilities` (`01 06 11 13 14 15 18 19 20 22 23 24 28 29 32 48`) and whether HDR is currently enabled by the host.

```bash
# Example: read current picture mode, switch to Gamer 1 (0x2D) or sRGB (0x2E)
# Note: 0x15 is non-standard (< 0xE0), so ddcutil requires --permit-unknown-feature.
ddcutil --bus=9 --permit-unknown-feature getvcp 15
ddcutil --bus=9 --permit-unknown-feature setvcp 15 0x2d
```

---

## 5. LG Gaming & Hardware VCPs (`0xF4` – `0xFA`)

| VCP | Feature | Values / Behavior | Firmware Handler |
| :--- | :--- | :--- | :--- |
| `0xF4` | **Smart Energy Saving / Screen Refresh** | Any write triggers `FUN_002a45e6(0, 1)` + `FUN_00292286(0)`. | `FUN_002964a4` |
| `0xF5` | **Power LED Indicator** | `0`, `1`, `2` (On / Standby / Off depending on board wiring). | `FUN_002967e9` |
| `0xF6` | **Response Time (Overdrive)** | `0` = Off, `1` = Normal, `2` = Fast, `3` = Faster *(note firmware remaps `1 <-> 3` internally via `FUN_00296625` before writing `FUN_0029d50e`)*. | `FUN_00296625` |
| `0xF7` | **Adaptive-Sync / FreeSync** | `0` = Off, `1` = Basic, `2` = Extended (`3` accepted when `FUN_00288305() != 0`, remapped to `1`). Automatically disables 1ms MBR (`slot 6`) if enabled. | `FUN_00296567` |
| `0xF8` | **Black Stabilizer** | `0` – `20` (firmware scales `val * 5` -> `0..100` in steps of 5). Only active in supported Gamer/FPS/RTS modes. | `FUN_002964bc` |
| `0xFA` | **1ms Motion Blur Reduction** | `2` = Off, `1` = On (read via `FUN_0029635d` returns `1` = On, `2` = Off; write `FUN_002963a9` uses `param ^ 2`, so **`0` enables MBR rather than disabling it**). Requires FreeSync Off (`slot 4 == 0`) and specific refresh-rate windows (100/120/144 Hz). | `FUN_002963a9` |

```bash
# Examples:
ddcutil --bus=9 setvcp F6 2     # Response Time: Fast
ddcutil --bus=9 setvcp F8 10    # Black Stabilizer: 50% (10 * 5)
ddcutil --bus=9 setvcp F7 2     # Adaptive-Sync: Extended
```

---

## 6. Direct OSD & Virtual UI Control (`VCP 0xF0` and `0xCA`)

In `FUN_002971e3`, writing a 16-bit value `0xHHLL` (`SH = high byte`, `SL = low byte`) to **VCP `0xF0`** dispatches `FUN_002a305c(0x80, &local_26)`, which executes **`FUN_002ad3e6(SH, SL, ...)`** on the OSD window manager:

| High Byte (`SH`) | Low Byte (`SL`) | Effect in `FUN_002ad3e6` | `ddcutil` Example (`--noverify` recommended) |
| :--- | :--- | :--- | :--- |
| `0x00` | `0x00` | **Close OSD** (`FUN_002af4d3()`) | `ddcutil --noverify setvcp F0 0x0000` |
| `0x00` | `0x01` | **Close OSD + clear key state** (`0..5`) | `ddcutil --noverify setvcp F0 0x0001` |
| `0x01` | `0x00` | **Open Quick Input / Menu** (`FUN_002c72cf()`) | `ddcutil --noverify setvcp F0 0x0100` |
| `0x02` | `0x00` | **OSD Lock Off** (`FUN_002a53be(0)`) | `ddcutil --noverify setvcp F0 0x0200` |
| `0x03` | `0x00` | **OSD Lock On** (`FUN_002a53be(1)`) | `ddcutil --noverify setvcp F0 0x0300` |
| `0x04` | `key` | **Inject virtual OSD key event** (`msg 0x10`, key code `SL` -> `FUN_002ad532`) | `ddcutil --noverify setvcp F0 0x0443` |
| `0x05` | `val` | Set Contrast (`FUN_00296f9e(SL)`) | `ddcutil --noverify setvcp F0 0x0546` |
| `0x06` | `mode` | Set Picture Mode (`FUN_002966df(SL)`) | — |
| `0x07` | `val` | Set Color Preset (`FUN_00296ee6(SL)`) | — |
| `0x08` | `val` | Set Color Temp (`FUN_00296d8a`) | — |
| `0x09` | `val` | Set RGB Gain (`FUN_00296ae0`) | — |

### Virtual Key Codes (`VCP 0xF0`, `SH = 0x04`, `SL = key` -> `FUN_002ad532`)
When `SH = 0x04`, the firmware posts message `0x10` into the OSD window stack (`FUN_002af4f5` -> active window, or `FUN_002ad532` when OSD is closed):
- `0x0B` (`0x040B`): Open **Quick Input Select** menu (`FUN_002ae7a6(0, 0xa0, &0)` -> `FUN_002c2f14` / `FUN_002c308a`, when no OSD is open)
- `0x06` (`0x0406`): Menu **Down / Next** (in Input Select `FUN_002c308a`: cycles `(cur + 1) % 3` across `0`: HDMI-1 -> `1`: HDMI-2 -> `2`: DP-1)
- `0x07` (`0x0407`): Menu **Up / Prev** (in Input Select `FUN_002c308a`: cycles `(cur - 1) % 3` across `2`: DP-1 -> `1`: HDMI-2 -> `0`: HDMI-1)
- `0x43` (`0x0443`): Open main Settings OSD (`FUN_002b5f1f()`)
- `0x44` (`0x0444`): When OSD is closed: open Joystick Quick Menu (`FUN_002bd3df()`). Inside Input Select (`FUN_002c308a`): **confirm highlighted input** (`FUN_002a8001`) and close OSD (`FUN_002af4d3()`).
- `0x40` / `0x41` (`0x0440` / `0x0441`): Quick action / navigation keys (when OSD closed: Game Mode / Crosshair / Quick Menu depending on model flag `FUN_00288698`; when OSD open: forwarded to focused menu widget)
- `0x08` / `0x09` (`0x0408` / `0x0409`): Power / standby button event
- `0xAA` (`0x04AA`): Toggle / open quick control (`FUN_002c0900(0)`)
- `0x5B` (`0x045B`): Dismiss/exit (`FUN_002af4d3()`)

**Stock Firmware Input-Switching Workaround (`VCP 0xF0` Quick-Select):**
Because `FUN_002971e3` explicitly skips auto-closing an open OSD for `VCP 0xF0` (`sVar6 != -0x10`), send `0x0000` (Close OSD) first so `0x040B` always enters the Quick Input menu cleanly. `FUN_002c2f14` initializes the highlight to the current port (`FUN_002a724e(0, ...)` -> `0`: HDMI-1, `1`: HDMI-2, `2`: DP-1) and `FUN_002c308a` wraps cleanly in both directions (`0x0406` forward, `0x0407` backward), letting you switch from `getvcp 60` (`cur`) to any target input on stock firmware:

```bash
# Example: switch from DP-1 (port 2) to HDMI-1 (port 0) — 1 step forward (wraps 2 -> 0)
ddcutil --bus=9 --noverify setvcp F0 0x0000   # Close any open OSD first (0xF0 does not auto-close OSD)
ddcutil --bus=9 --noverify setvcp F0 0x040B   # Open Input Select menu
ddcutil --bus=9 --noverify setvcp F0 0x0406   # Next input (wraps DP-1 -> HDMI-1)
ddcutil --bus=9 --noverify setvcp F0 0x0444   # Confirm and switch
```

**OSD Lock (`VCP 0xCA`):**
- `ddcutil setvcp CA 1` locks the physical joystick OSD; `ddcutil setvcp CA 2` unlocks it.

---

## 7. Reading Full Model & Firmware String (`VCP 0xAF`)

From `case -0x51` (`0xAF`) in `FUN_0029759e` and `FUN_002971e3` (pass `--permit-unknown-feature` because `0xAF < 0xE0` is non-standard, and `--noverify` on `setvcp` so `ddcutil`'s default post-write verify read does not consume Read 1):
1. Arm the readout pointer by writing `0xAA` to `VCP 0xAF`:
   ```bash
   ddcutil --bus=9 --permit-unknown-feature --noverify setvcp AF 0xAA
   ```
2. Read `VCP 0xAF` repeatedly (`ddcutil --bus=9 --permit-unknown-feature getvcp AF`):
   - **Read 1** returns `high_byte = 0xAA`, `low_byte = string_length`.
   - **Reads 2 .. N** return `high_byte = index`, `low_byte = ASCII byte` of `<Model>-V32` (constructed via `FUN_002888d1(&DAT_004db248)` + `"-V32"`).
   - **Final read** (`index == length`) returns the XOR checksum of all string bytes.

---

## 8. LG Proprietary `0x50` Protocol (`FUN_00299c26`)

When the DDC receiver (`FUN_00295f5b`) reads a packet on I2C slave `0x37` whose **source-address byte (`packet[0]`) is `0x50`** (instead of standard DDC/CI `0x51`), it invokes **`FUN_00299c26`** (used by LG OnScreen Control & factory tools). With `ddcutil`, pass `--i2c-source-addr=0x50 --noverify` (e.g. `ddcutil --bus=9 --i2c-source-addr=0x50 --noverify setvcp ...`, live-verified with `0xE3`). Key subcommands (`packet[3]`):

| Subcmd | Purpose | Details |
| :--- | :--- | :--- |
| `0x10` / `0x12` | Set Brightness (`FUN_00299560`) | Both `0x10` and `0x12` fall through to `FUN_00299560(SL)` (clamped `0..100`, writes backlight/slot `0`) |
| `0x16/0x18/0x1A` | Set RGB Gain (`FUN_00299973`) | — |
| `0x40..0x43` | Audio / Volume / Mute | Read/write |
| `0x68` | Jump directly to OSD page `0x00..0x12` | Lookup table at `0x003fb2e0` (`f_002a5607`) |
| `0xCA` | Query model string | Calls `FUN_002888d1` (`27GL850/GN88A`), sends 10-byte reply |
| `0xCC` | Status / sync flags | Replies with 2-byte status |
| `0xD0..0xDF` | Read/Write Picture Mode NVRAM slots `1..8` | `FUN_00293f59` / `FUN_002939fc` |
| `0xE3` | Read power/lock status | Replies `[0x85, status, 0, 0, 0]` (live-verified on active DP-1) |
| `0xE4` | Save calibration / picture state | Dispatches `msg 0x60` (`0xE4`) |
| `0xE5/0xE6/0xE7` (via VCP `0xE6/0xE7`) | 3D LUT / 1D Gamma upload | `FUN_00298cd0` / `FUN_00298eae` (hardware calibration) |
| `0xF0` | **Factory Reset** (`FUN_002991cc`) | Triggers when `SL == 0` (dispatches `msg 0x60`, `0xF0` -> `FUN_002958b8()`) — avoid sending accidentally! |
| `0xF4` | **Switch Active Input** (**Blocked on stock**) | Calls `FUN_00299470(SL, SH, 0xf4, &buf)` (`0x90`->`0` HDMI-1, `0x91`->`1` HDMI-2, `0xd0`->`2` DP-1 via `FUN_00299079`), queuing `msg 0x60` -> `FUN_002a6f57` -> `FUN_002a8001`. **Returns early on stock `27GL850_GN88A`** because model ID `14` (`0x0e` from `FUN_00287758`) is not in bitmask `0x003dbffe`. *(Note: unlike `27GP850` V3.06 `FUN_002b7c5a`, `27GL850_GN88A` `0x002a5607` does **not** have the stack-overwrite bug.)* |
| `0xF8` | Read factory SPI flash block | Reads `0x50` bytes from `GD25Q128C` at `0x3fe000 + offset` |
| `0xB2` | Full-white burn-in/test pattern | `SL != 0` sets brightness 100 + white screen for 5s |

> [!CAUTION]
> Subcommand `0xF0` on protocol `0x50` triggers a **full factory reset**. Double-check packet framing if scripting raw `0x50` commands over `/dev/i2c-X`.
