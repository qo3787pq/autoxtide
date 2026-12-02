#!/usr/bin/env node
/**
 * Comprehensive verification test suite for AutoXTIDE.
 * Extracts the embedded WebAssembly binary & ROMs directly from autoxtide.html
 * and validates every ROM x chip x mode x padByte combination.
 */

import fs from "node:fs";
import path from "node:path";
import assert from "node:assert/strict";

const IN_OFFSET = 0x000000;
const OUT_OFFSET = 0x080000;
const INFO_OFFSET = 0x180000;

const CHIPS = [
  { id: "27C32",  size: 4096 },
  { id: "27C64",  size: 8192 },
  { id: "27C128", size: 16384 },
  { id: "27C256", size: 32768 },
  { id: "27C512", size: 65536 },
  { id: "27C010", size: 131072 },
  { id: "27C020", size: 262144 },
  { id: "27C040", size: 524288 },
  { id: "27C080", size: 1048576 },
];

// Independent JS IEEE 802.3 CRC-32 for cross-checking WASM
const crcTable = new Uint32Array(256);
for (let i = 0; i < 256; i++) {
  let c = i;
  for (let k = 0; k < 8; k++) c = (c & 1) ? (0xEDB88320 ^ (c >>> 1)) : (c >>> 1);
  crcTable[i] = c >>> 0;
}
function jsCrc32(buf) {
  let crc = 0xFFFFFFFF;
  for (let i = 0; i < buf.length; i++) {
    crc = (crc >>> 8) ^ crcTable[(crc ^ buf[i]) & 0xFF];
  }
  return (crc ^ 0xFFFFFFFF) >>> 0;
}

function jsSum8(buf, start = 0, len = buf.length - start) {
  let s = 0;
  for (let i = 0; i < len; i++) s += buf[start + i];
  return s & 0xFF;
}

function jsSum32(buf) {
  let s = 0;
  for (let i = 0; i < buf.length; i++) s = (s + buf[i]) >>> 0;
  return s >>> 0;
}

function nextPow2(n) {
  let p = 512;
  while (p < n) p <<= 1;
  return p;
}

// 1. Load & parse built autoxtide.html
const html = fs.readFileSync("autoxtide.html", "utf8");
assert.ok(!html.includes("__WASM_BASE64__"), "WASM placeholder was not replaced");
assert.ok(!html.includes("__BUILTIN_ROMS_JSON__"), "ROMs placeholder was not replaced");
assert.ok(!html.includes("__LICENSE_JSON__"), "License placeholder was not replaced");

const licMatch = html.match(/const LICENSE_TEXT = ("(?:[^"\\]|\\.)*");/);
assert.ok(licMatch, "Could not extract embedded LICENSE_TEXT from autoxtide.html");
const embeddedLicense = JSON.parse(licMatch[1]);
const diskLicense = fs.readFileSync("LICENSE", "utf8");
assert.equal(embeddedLicense, diskLicense, "Embedded LICENSE_TEXT does not match LICENSE file");
assert.ok(embeddedLicense.includes("GNU GENERAL PUBLIC LICENSE") && embeddedLicense.includes("Version 2, June 1991"));

const wasmMatch = html.match(/const WASM_B64 = "([A-Za-z0-9+/=]+)";/);
assert.ok(wasmMatch, "Could not extract embedded WASM_B64 from autoxtide.html");
const wasmBytes = Buffer.from(wasmMatch[1], "base64");
assert.equal(WebAssembly.validate(wasmBytes), true, "Embedded WASM failed WebAssembly.validate");

const romsMatch = html.match(/const BUILTIN_ROMS = (\[[\s\S]*?\]);/);
assert.ok(romsMatch, "Could not extract embedded BUILTIN_ROMS from autoxtide.html");
const embeddedRoms = JSON.parse(romsMatch[1]);

// Verify embedded ROMs match binaries/*.bin byte-for-byte
const diskBins = fs.readdirSync("binaries").filter(f => f.endsWith(".bin")).sort();
assert.equal(embeddedRoms.length, diskBins.length, "Embedded ROM count mismatch");

for (let i = 0; i < diskBins.length; i++) {
  assert.equal(embeddedRoms[i].name, diskBins[i]);
  const diskBytes = fs.readFileSync(path.join("binaries", diskBins[i]));
  const embBytes = Buffer.from(embeddedRoms[i].b64, "base64");
  assert.ok(diskBytes.equals(embBytes), `Embedded bytes mismatch for ${diskBins[i]}`);
}

// 2. Instantiate embedded WASM module
const { instance } = await WebAssembly.instantiate(wasmBytes, {});
const wasm = instance.exports;
wasm.init_crc32();
const mem = new Uint8Array(wasm.memory.buffer);
const info = new Int32Array(wasm.memory.buffer, INFO_OFFSET, 16);

let buildCount = 0;
let rejectCount = 0;

// 3. Exhaustive matrix: all 11 ROMs x 9 chips x 4 modes x 2 pad bytes = 792 cases
for (const entry of embeddedRoms) {
  const raw = Buffer.from(entry.b64, "base64");
  mem.set(raw, IN_OFFSET);
  const hasSig = wasm.inspect_rom(IN_OFFSET, raw.length);
  assert.equal(hasSig, 1, `${entry.name} should have valid 55 AA signature`);

  const hdrBlocks = info[1];
  const declSize = info[2];
  const rawCrc32 = info[6] >>> 0;
  assert.equal(declSize, hdrBlocks * 512);
  assert.equal(rawCrc32, jsCrc32(raw), `CRC-32 mismatch for raw ${entry.name}`);

  for (const chip of CHIPS) {
    for (const mode of [0, 1, 2, 3]) {
      for (const padByte of [0xFF, 0x00]) {
        const expectedFits =
          raw.length <= chip.size &&
          (mode === 3 ? (chip.size <= 65536 && chip.size % 512 === 0) : declSize <= chip.size);

        const fitCode = wasm.check_fit(raw.length, declSize, chip.size, mode);
        if (!expectedFits) {
          assert.notEqual(fitCode, 0, `${entry.name} should NOT fit ${chip.id} in mode ${mode}`);
          const rc = wasm.build_rom_image(IN_OFFSET, raw.length, OUT_OFFSET, chip.size, padByte, mode);
          assert.equal(rc, fitCode);
          rejectCount++;
          continue;
        }

        assert.equal(fitCode, 0, `${entry.name} SHOULD fit ${chip.id} in mode ${mode} (got ${fitCode})`);
        mem.set(raw, IN_OFFSET);
        const rc = wasm.build_rom_image(IN_OFFSET, raw.length, OUT_OFFSET, chip.size, padByte, mode);
        assert.equal(rc, 0, `build_rom_image failed for ${entry.name} on ${chip.id} mode ${mode}`);

        const outStart = info[8];
        const outRomSize = info[9];
        const outCksumOff = info[10];
        const outCksumByte = info[11];
        const outRomSum8 = info[12];
        const outChipSum32 = info[13] >>> 0;
        const outChipCrc32 = info[14] >>> 0;
        const outCopies = info[15];

        const out = mem.slice(OUT_OFFSET, OUT_OFFSET + chip.size);

        // Verify Option ROM 8-bit sum == 0
        assert.equal(outRomSum8, 0, `WASM sum8 != 0 for ${entry.name} ${chip.id} mode ${mode}`);
        assert.equal(jsSum8(out, outStart, outRomSize), 0, `JS sum8 != 0 for ${entry.name} ${chip.id} mode ${mode}`);
        assert.equal(out[outCksumOff], outCksumByte);
        assert.equal(outCksumOff, outStart + outRomSize - 1);

        // Verify original code bytes preserved intact
        for (let j = 0; j < raw.length; j++) {
          if (mode === 3 && j === 2) {
            assert.equal(out[outStart + 2], chip.size / 512, "Mode 3 header byte[2] mismatch");
          } else {
            assert.equal(out[outStart + j], raw[j], `Code byte ${j} altered in ${entry.name} ${chip.id} mode ${mode}`);
          }
        }

        // Verify padding bytes inside ROM before checksum
        for (let j = raw.length; j < outRomSize - 1; j++) {
          assert.equal(out[outStart + j], padByte, `Internal pad byte ${j} wrong`);
        }

        // Mode-specific checks
        const stride = Math.min(chip.size, nextPow2(outRomSize));
        if (mode === 0) {
          assert.equal(outStart, 0);
          assert.equal(outRomSize, declSize);
          assert.equal(outCopies, 1);
          for (let j = outRomSize; j < chip.size; j++) {
            assert.equal(out[j], padByte, `Trailing pad byte ${j} wrong`);
          }
        } else if (mode === 1) {
          const expectedCopies = Math.floor(chip.size / stride);
          assert.equal(outCopies, expectedCopies);
          for (let c = 0; c < expectedCopies; c++) {
            const base = c * stride;
            assert.equal(out[base], 0x55);
            assert.equal(out[base + 1], 0xAA);
            assert.equal(jsSum8(out, base, outRomSize), 0, `Mirror copy ${c} bad checksum`);
            assert.deepEqual(out.slice(base, base + outRomSize), out.slice(0, outRomSize));
          }
        } else if (mode === 2) {
          assert.equal(outStart, chip.size - stride);
          assert.equal(outCopies, 1);
          for (let j = 0; j < outStart; j++) {
            assert.equal(out[j], padByte, `Leading pad byte ${j} wrong in top-aligned mode`);
          }
        } else if (mode === 3) {
          assert.equal(outStart, 0);
          assert.equal(outRomSize, chip.size);
          assert.equal(outCopies, 1);
          assert.equal(jsSum8(out, 0, chip.size), 0);
        }

        // Cross-check CRC-32 and Sum32 against independent JS implementations
        assert.equal(outChipCrc32, jsCrc32(out), `Chip CRC-32 mismatch for ${entry.name} ${chip.id} mode ${mode}`);
        assert.equal(outChipSum32, jsSum32(out), `Chip Sum32 mismatch for ${entry.name} ${chip.id} mode ${mode}`);

        buildCount++;
      }
    }
  }
}

// 4. Edge-case tests
// 4a. Already-padded 8192-byte ROM re-checksummed in-place
{
  const rawXt = Buffer.from(embeddedRoms.find(r => r.name === "ide_xt.bin").b64, "base64");
  mem.set(rawXt, IN_OFFSET);
  assert.equal(wasm.build_rom_image(IN_OFFSET, rawXt.length, OUT_OFFSET, 8192, 0xFF, 0), 0);
  const padded8k = mem.slice(OUT_OFFSET, OUT_OFFSET + 8192);

  // Feed padded 8192B back in as input
  mem.set(padded8k, IN_OFFSET);
  assert.equal(wasm.inspect_rom(IN_OFFSET, 8192), 1);
  assert.equal(info[4], 0, "Already-padded ROM should report declared_sum8 == 0");

  // Mutate one byte inside padded ROM (simulating xtidecfg edit without checksum) and rebuild
  const edited = padded8k.slice();
  edited[0x45] ^= 0x01;
  mem.set(edited, IN_OFFSET);
  assert.equal(wasm.inspect_rom(IN_OFFSET, 8192), 1);
  assert.notEqual(info[4], 0);
  assert.equal(wasm.build_rom_image(IN_OFFSET, 8192, OUT_OFFSET, 8192, 0xFF, 0), 0);
  const fixed = mem.slice(OUT_OFFSET, OUT_OFFSET + 8192);
  assert.equal(jsSum8(fixed, 0, 8192), 0, "Re-checksummed 8KB ROM must sum to 0");
}

// 4b. Non-option-ROM raw binary (no 55 AA header)
{
  const dummy = new Uint8Array([0x01, 0x02, 0x03, 0x04, 0x05]);
  mem.set(dummy, IN_OFFSET);
  assert.equal(wasm.inspect_rom(IN_OFFSET, dummy.length), 0);
  assert.equal(info[5], 512);
  assert.equal(wasm.build_rom_image(IN_OFFSET, dummy.length, OUT_OFFSET, 4096, 0xFF, 0), 0);
  const out = mem.slice(OUT_OFFSET, OUT_OFFSET + 4096);
  assert.equal(jsSum8(out, 0, 512), 0);
}

// 4c. Empty / oversize input guards
assert.equal(wasm.check_fit(0, 0, 8192, 0), 4);
assert.equal(wasm.check_fit(600000, 0, 1048576, 0), 4);
assert.equal(wasm.check_fit(4096, 4096, 256, 0), 4);

console.log(`ALL TESTS PASSED!`);
console.log(`- Embedded WASM validated (${wasmBytes.length} bytes)`);
console.log(`- Verified ${embeddedRoms.length} embedded XTIDE ROMs match binaries/*.bin`);
console.log(`- Passed ${buildCount} build & checksum verifications + ${rejectCount} fit-rejection checks + edge cases`);
