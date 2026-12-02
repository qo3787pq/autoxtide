#!/usr/bin/env python3
"""
Build script for AutoXTIDE single-file WebAssembly HTML tool.

Usage:
  python3 build.py                          # Build autoxtide.html using binaries/
  python3 build.py --rom-dir ./rom          # Bake custom ROMs from ./rom/
  python3 build.py --output dist/xtide.html # Write to custom output path
  python3 build.py --emit-wasm              # Also write xtide_rom.wasm to disk
"""

from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path

from wasm_builder import build_wasm_module


def collect_roms(rom_dir: Path) -> list[dict[str, str]]:
    if not rom_dir.is_dir():
        raise SystemExit(f"Error: ROM directory not found: {rom_dir}")
    bins = sorted(p for p in rom_dir.iterdir() if p.is_file() and p.suffix.lower() == ".bin")
    if not bins:
        raise SystemExit(f"Error: No .bin files found in {rom_dir}")
    entries = []
    for p in bins:
        raw = p.read_bytes()
        entries.append({
            "name": p.name,
            "b64": base64.b64encode(raw).decode("ascii"),
        })
    return entries


def main() -> None:
    parser = argparse.ArgumentParser(description="Build single-file AutoXTIDE WebAssembly HTML tool.")
    parser.add_argument("--rom-dir", type=Path, default=Path("binaries"), help="Directory containing XTIDE .bin files to embed (default: binaries)")
    parser.add_argument("--template", type=Path, default=Path("src/template.html"), help="HTML template path")
    parser.add_argument("--license", type=Path, default=Path("LICENSE"), help="License file to embed in the License tab (default: LICENSE)")
    parser.add_argument("--output", type=Path, default=Path("autoxtide.html"), help="Output single HTML file path")
    parser.add_argument("--emit-wasm", action="store_true", help="Also emit standalone xtide_rom.wasm alongside output")
    args = parser.parse_args()

    if not args.license.is_file():
        raise SystemExit(f"Error: License file not found: {args.license}")

    wasm_bytes = build_wasm_module()
    wasm_b64 = base64.b64encode(wasm_bytes).decode("ascii")

    rom_entries = collect_roms(args.rom_dir)
    template = args.template.read_text(encoding="utf-8")
    license_text = args.license.read_text(encoding="utf-8")

    required = ("__WASM_BASE64__", "__BUILTIN_ROMS_JSON__", "__LICENSE_JSON__")
    if any(tok not in template for tok in required):
        raise SystemExit("Error: Template is missing required injection placeholders.")

    license_json = json.dumps(license_text).replace("</", "<\\/")

    html = template.replace("__WASM_BASE64__", wasm_b64, 1)
    html = html.replace("__BUILTIN_ROMS_JSON__", json.dumps(rom_entries, separators=(",", ":")), 1)
    html = html.replace("__LICENSE_JSON__", license_json, 1)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(html, encoding="utf-8")

    if args.emit_wasm:
        wasm_path = args.output.parent / "xtide_rom.wasm"
        wasm_path.write_bytes(wasm_bytes)
        print(f"Wrote {wasm_path} ({len(wasm_bytes):,} bytes)")

    total_rom_bytes = sum(len(base64.b64decode(r["b64"])) for r in rom_entries)
    print(f"Embedded {len(rom_entries)} ROM(s) ({total_rom_bytes:,} bytes raw) + WASM ({len(wasm_bytes):,} bytes)")
    print(f"Built {args.output} ({args.output.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
