# AutoXTIDE

Single-file, zero-dependency **WebAssembly** tool to pad and checksum XTIDE Universal BIOS (`.bin`) option ROMs for common 8-bit EPROM / EEPROM / Flash chips (`27C32` through `27C080`, `28C64/256`, `W27C512`, `SST39SF010A/020A/040`, or custom sizes).

## Quick Start

Open **`autoxtide.html`** directly in any modern browser (Chrome, Firefox, Edge, Safari) — no server, runtime, or internet connection required. All 11 XTIDE binaries from `binaries/` and the WebAssembly processor are embedded inside the single HTML file.

## Features

- **WebAssembly ROM Engine** (~1.3 KB embedded `.wasm`): performs PC Option ROM (`0x55 0xAA`) header inspection, fit checking, padding, mirroring/alignment, 8-bit Option ROM checksumming (`sum mod 256 == 0`), IEEE CRC-32, and 32-bit additive checksum (matching XGPro / TL866).
- **Chip Catalog & Live Fit Detection**:
  - `27C32` (4 KB), `27C64 / 28C64` (8 KB), `27C128` (16 KB), `27C256 / 28C256` (32 KB), `27C512 / W27C512` (64 KB), `27C010 / SST39SF010A` (128 KB), `27C020 / SST39SF020A` (256 KB), `27C040 / SST39SF040` (512 KB), `27C080` (1024 KB), plus Custom KB sizes.
  - Prevents flashing an oversized ROM onto a too-small chip and suggests the smallest compatible chip with one click.
- **Padding & Layout Modes**:
  - **Bottom-Aligned (Recommended)**: Preserves `byte[2]` (minimal UMB memory footprint), writes the checksum at the end of the declared Option ROM, and pads the rest of the chip with `0xFF` (or `0x00`).
  - **Mirror / Repeat Across Chip**: Repeats the checksummed ROM on power-of-2 hardware banks across the chip (helpful when upper address pins float or are tied high).
  - **Top-Aligned**: Places the ROM in the highest power-of-2 bank (`chipSize - bankSize`).
  - **Expand Header to Full Chip (≤ 64 KB)**: Updates `byte[2] = chipSize / 512` and places the checksum at the very last byte of the chip.
- **Export Formats**: Flash-ready `.bin` and Intel HEX (`.hex`).

## Updating the ROM Set via `/rom`

- **Over HTTP** (e.g. `python3 -m http.server` in the project root): drop updated `.bin` files into `./rom/`. AutoXTIDE automatically discovers `./rom/manifest.json` or `./rom/` directory listings on startup.
- **Directly via `file://`**: click **Load /rom Folder** in the header (or drag-and-drop your `rom/` folder onto the page).
- **Re-embedding into `autoxtide.html`**:
  ```bash
  python3 build.py                  # rebuild from binaries/
  python3 build.py --rom-dir ./rom  # rebuild from rom/
  ```

## Running Tests

```bash
node test_wasm.mjs
```

## License

This project and the bundled **XTIDE Universal BIOS** ROM binaries ([xtideuniversalbios.org](https://www.xtideuniversalbios.org/)) are licensed under the **GNU General Public License, version 2 (GPLv2)**. See [LICENSE](LICENSE) or the **License (GPL v2)** tab inside `autoxtide.html` for the full license text.

