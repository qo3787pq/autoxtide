#!/usr/bin/env python3
"""
Zero-dependency WebAssembly binary builder for AutoXTIDE.

Generates a spec-compliant WebAssembly module (`xtide_rom.wasm`) that implements:
  - init_crc32()                                  : initializes IEEE 802.3 CRC-32 table
  - calc_crc32(ptr, len) -> i32                   : computes IEEE CRC-32
  - calc_sum8(ptr, len) -> i32                    : computes 8-bit additive checksum (mod 256)
  - calc_sum32(ptr, len) -> i32                   : computes 32-bit additive byte sum (XGPro/TL866 style)
  - next_pow2(n) -> i32                           : returns smallest power of 2 >= n (min 512)
  - inspect_rom(in_ptr, in_len) -> i32            : validates 0x55AA option ROM header & writes info[0..6]
  - check_fit(in_len, decl_sz, chip_sz, mode)->i32: checks whether ROM fits chip under selected mode
  - build_rom_image(in_ptr, in_len, out_ptr, chip_sz, pad_byte, mode) -> i32
                                                  : pads, aligns/mirrors, checksums, and verifies image

Linear memory layout (26 pages = 1,703,936 bytes initial):
  0x000000 .. 0x07FFFF (512 KB) : Input ROM buffer
  0x080000 .. 0x17FFFF (1 MB)   : Output chip image buffer (up to 27C080 / 1024 KB)
  0x180000 .. 0x1803FF (1 KB)   : Structured i32 result/info buffer (INFO_OFFSET)
  0x180400 .. 0x1807FF (1 KB)   : CRC-32 lookup table (256 x u32)
"""

from __future__ import annotations

IN_OFFSET = 0x000000
OUT_OFFSET = 0x080000
INFO_OFFSET = 0x180000
CRC_TABLE_OFFSET = 0x180400
MEM_MIN_PAGES = 26
MEM_MAX_PAGES = 64

I32 = 0x7F


def uleb128(val: int) -> bytes:
    if val < 0:
        raise ValueError(f"uleb128 requires non-negative int, got {val}")
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def sleb128(val: int) -> bytes:
    # Normalize unsigned 32-bit literals (e.g. 0xEDB88320) to signed i32 range
    if val > 0x7FFFFFFF:
        val -= 0x100000000
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        done = (val == 0 and (b & 0x40) == 0) or (val == -1 and (b & 0x40) != 0)
        if done:
            out.append(b)
            break
        out.append(b | 0x80)
    return bytes(out)


def section(sec_id: int, payload: bytes) -> bytes:
    return bytes([sec_id]) + uleb128(len(payload)) + payload


def vec(items: list[bytes]) -> bytes:
    return uleb128(len(items)) + b"".join(items)


def encode_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return uleb128(len(b)) + b


class Code:
    """Minimal structured WebAssembly bytecode emitter."""

    def __init__(self) -> None:
        self.buf = bytearray()

    def raw(self, *bs: int) -> "Code":
        self.buf.extend(bs)
        return self

    def block(self) -> "Code":
        return self.raw(0x02, 0x40)

    def loop(self) -> "Code":
        return self.raw(0x03, 0x40)

    def if_(self) -> "Code":
        return self.raw(0x04, 0x40)

    def else_(self) -> "Code":
        return self.raw(0x05)

    def end(self) -> "Code":
        return self.raw(0x0B)

    def br(self, depth: int) -> "Code":
        self.buf.append(0x0C)
        self.buf.extend(uleb128(depth))
        return self

    def br_if(self, depth: int) -> "Code":
        self.buf.append(0x0D)
        self.buf.extend(uleb128(depth))
        return self

    def ret(self) -> "Code":
        return self.raw(0x0F)

    def call(self, func_idx: int) -> "Code":
        self.buf.append(0x10)
        self.buf.extend(uleb128(func_idx))
        return self

    def drop(self) -> "Code":
        return self.raw(0x1A)

    def lget(self, idx: int) -> "Code":
        self.buf.append(0x20)
        self.buf.extend(uleb128(idx))
        return self

    def lset(self, idx: int) -> "Code":
        self.buf.append(0x21)
        self.buf.extend(uleb128(idx))
        return self

    def ltee(self, idx: int) -> "Code":
        self.buf.append(0x22)
        self.buf.extend(uleb128(idx))
        return self

    def i32_load(self, offset: int = 0) -> "Code":
        self.buf.extend(b"\x28\x02")
        self.buf.extend(uleb128(offset))
        return self

    def i32_load8_u(self, offset: int = 0) -> "Code":
        self.buf.extend(b"\x2d\x00")
        self.buf.extend(uleb128(offset))
        return self

    def i32_store(self, offset: int = 0) -> "Code":
        self.buf.extend(b"\x36\x02")
        self.buf.extend(uleb128(offset))
        return self

    def i32_store8(self, offset: int = 0) -> "Code":
        self.buf.extend(b"\x3a\x00")
        self.buf.extend(uleb128(offset))
        return self

    def const(self, val: int) -> "Code":
        self.buf.append(0x41)
        self.buf.extend(sleb128(val))
        return self

    def eqz(self) -> "Code": return self.raw(0x45)
    def eq(self) -> "Code": return self.raw(0x46)
    def ne(self) -> "Code": return self.raw(0x47)
    def lt_s(self) -> "Code": return self.raw(0x48)
    def lt_u(self) -> "Code": return self.raw(0x49)
    def gt_s(self) -> "Code": return self.raw(0x4A)
    def gt_u(self) -> "Code": return self.raw(0x4B)
    def le_s(self) -> "Code": return self.raw(0x4C)
    def le_u(self) -> "Code": return self.raw(0x4D)
    def ge_s(self) -> "Code": return self.raw(0x4E)
    def ge_u(self) -> "Code": return self.raw(0x4F)

    def add(self) -> "Code": return self.raw(0x6A)
    def sub(self) -> "Code": return self.raw(0x6B)
    def mul(self) -> "Code": return self.raw(0x6C)
    def div_u(self) -> "Code": return self.raw(0x6E)
    def rem_u(self) -> "Code": return self.raw(0x70)
    def and_(self) -> "Code": return self.raw(0x71)
    def or_(self) -> "Code": return self.raw(0x72)
    def xor(self) -> "Code": return self.raw(0x73)
    def shl(self) -> "Code": return self.raw(0x74)
    def shr_u(self) -> "Code": return self.raw(0x76)

    def build_func(self, num_i32_locals: int = 0) -> bytes:
        locals_enc = vec([uleb128(num_i32_locals) + bytes([I32])]) if num_i32_locals > 0 else b"\x00"
        body = locals_enc + bytes(self.buf) + b"\x0b"
        return uleb128(len(body)) + body


def build_wasm_module() -> bytes:
    """Compile the AutoXTIDE ROM processor into a standalone .wasm binary."""

    # Function indices:
    FN_INIT_CRC32 = 0
    FN_CALC_CRC32 = 1
    FN_CALC_SUM8 = 2
    FN_CALC_SUM32 = 3
    FN_NEXT_POW2 = 4
    FN_INSPECT_ROM = 5
    FN_CHECK_FIT = 6
    FN_BUILD_ROM_IMAGE = 7

    # Function type signatures:
    # type 0: () -> ()
    # type 1: (i32, i32) -> i32
    # type 2: (i32) -> i32
    # type 3: (i32, i32, i32, i32) -> i32
    # type 4: (i32, i32, i32, i32, i32, i32) -> i32
    def func_type(params: list[int], results: list[int]) -> bytes:
        return b"\x60" + uleb128(len(params)) + bytes(params) + uleb128(len(results)) + bytes(results)

    types = [
        func_type([], []),
        func_type([I32, I32], [I32]),
        func_type([I32], [I32]),
        func_type([I32, I32, I32, I32], [I32]),
        func_type([I32, I32, I32, I32, I32, I32], [I32]),
    ]

    func_type_indices = [
        0,  # init_crc32
        1,  # calc_crc32
        1,  # calc_sum8
        1,  # calc_sum32
        2,  # next_pow2
        1,  # inspect_rom
        3,  # check_fit
        4,  # build_rom_image
    ]

    # ------------------------------------------------------------------
    # 0. init_crc32()
    # Locals: 0=i, 1=c, 2=k
    # ------------------------------------------------------------------
    c = Code()
    c.const(0).lset(0)
    c.block().loop()
    c.lget(0).const(256).ge_u().br_if(1)
    c.lget(0).lset(1)  # c = i
    c.const(0).lset(2)  # k = 0
    c.block().loop()
    c.lget(2).const(8).ge_u().br_if(1)
    # if (c & 1) c = (c >>> 1) ^ 0xEDB88320 else c = c >>> 1
    c.lget(1).const(1).and_().if_()
    c.lget(1).const(1).shr_u().const(0xEDB88320).xor().lset(1)
    c.else_()
    c.lget(1).const(1).shr_u().lset(1)
    c.end()
    c.lget(2).const(1).add().lset(2)
    c.br(0)
    c.end().end()
    # store table[i] = c at CRC_TABLE_OFFSET + (i << 2)
    c.const(CRC_TABLE_OFFSET).lget(0).const(2).shl().add().lget(1).i32_store(0)
    c.lget(0).const(1).add().lset(0)
    c.br(0)
    c.end().end()
    f_init_crc32 = c.build_func(num_i32_locals=3)

    # ------------------------------------------------------------------
    # 1. calc_crc32(ptr: 0, len: 1) -> i32
    # Locals: 2=i, 3=crc, 4=idx
    # ------------------------------------------------------------------
    c = Code()
    c.const(0xFFFFFFFF).lset(3)  # crc = ~0
    c.const(0).lset(2)           # i = 0
    c.block().loop()
    c.lget(2).lget(1).ge_u().br_if(1)
    # idx = (crc ^ mem[ptr + i]) & 0xFF
    c.lget(3).lget(0).lget(2).add().i32_load8_u(0).xor().const(0xFF).and_().lset(4)
    # crc = (crc >>> 8) ^ table[idx]
    c.lget(3).const(8).shr_u()
    c.const(CRC_TABLE_OFFSET).lget(4).const(2).shl().add().i32_load(0)
    c.xor().lset(3)
    c.lget(2).const(1).add().lset(2)
    c.br(0)
    c.end().end()
    c.lget(3).const(0xFFFFFFFF).xor()
    f_calc_crc32 = c.build_func(num_i32_locals=3)

    # ------------------------------------------------------------------
    # 2. calc_sum8(ptr: 0, len: 1) -> i32
    # Locals: 2=i, 3=acc
    # ------------------------------------------------------------------
    c = Code()
    c.const(0).lset(2).const(0).lset(3)
    c.block().loop()
    c.lget(2).lget(1).ge_u().br_if(1)
    c.lget(3).lget(0).lget(2).add().i32_load8_u(0).add().lset(3)
    c.lget(2).const(1).add().lset(2)
    c.br(0)
    c.end().end()
    c.lget(3).const(0xFF).and_()
    f_calc_sum8 = c.build_func(num_i32_locals=2)

    # ------------------------------------------------------------------
    # 3. calc_sum32(ptr: 0, len: 1) -> i32
    # Locals: 2=i, 3=acc
    # ------------------------------------------------------------------
    c = Code()
    c.const(0).lset(2).const(0).lset(3)
    c.block().loop()
    c.lget(2).lget(1).ge_u().br_if(1)
    c.lget(3).lget(0).lget(2).add().i32_load8_u(0).add().lset(3)
    c.lget(2).const(1).add().lset(2)
    c.br(0)
    c.end().end()
    c.lget(3)
    f_calc_sum32 = c.build_func(num_i32_locals=2)

    # ------------------------------------------------------------------
    # 4. next_pow2(n: 0) -> i32   (minimum 512)
    # Locals: 1=p
    # ------------------------------------------------------------------
    c = Code()
    c.const(512).lset(1)
    c.block().loop()
    c.lget(1).lget(0).ge_u().br_if(1)
    c.lget(1).const(1).shl().lset(1)
    c.br(0)
    c.end().end()
    c.lget(1)
    f_next_pow2 = c.build_func(num_i32_locals=1)

    # ------------------------------------------------------------------
    # 5. inspect_rom(in_ptr: 0, in_len: 1) -> i32 (has_valid_sig)
    # Writes INFO_OFFSET[0..6]:
    #   [0] has_valid_sig (0 or 1)
    #   [1] hdr_blocks    (byte[2] or 0)
    #   [2] declared_size (hdr_blocks * 512)
    #   [3] raw_sum8      (sum of in_ptr[0..in_len-1] & 0xFF)
    #   [4] declared_sum8 (sum of in_ptr[0..declared_size-1] & 0xFF, or -1 if in_len < declared_size or decl==0)
    #   [5] min_rom_size  (effective minimum option ROM size in bytes, multiple of 512)
    #   [6] raw_crc32     (CRC-32 of raw input)
    # Locals: 2=has_sig, 3=hdr_blocks, 4=decl_size, 5=decl_sum8, 6=min_rom
    # ------------------------------------------------------------------
    c = Code()
    c.const(0).lset(2)
    c.const(0).lset(3)
    c.const(0).lset(4)
    c.const(-1).lset(5)
    c.const(0).lset(6)

    # if (in_len >= 3)
    c.lget(1).const(3).ge_u().if_()
    # check 0x55 0xAA
    c.lget(0).i32_load8_u(0).const(0x55).eq()
    c.lget(0).i32_load8_u(1).const(0xAA).eq()
    c.and_().if_()
    c.const(1).lset(2)
    c.lget(0).i32_load8_u(2).lset(3)
    c.lget(3).const(9).shl().lset(4)  # hdr_blocks * 512
    c.end()
    c.end()

    # if (has_sig && decl_size > 0 && in_len >= decl_size) decl_sum8 = calc_sum8(in_ptr, decl_size)
    c.lget(2).lget(4).const(0).gt_u().and_().lget(1).lget(4).ge_u().and_().if_()
    c.lget(0).lget(4).call(FN_CALC_SUM8).lset(5)
    c.end()

    # min_rom_size:
    # if (in_len == 0) min_rom = 0
    # else if (has_sig && decl_size >= in_len && decl_size > 0) min_rom = decl_size
    # else min_rom = ((in_len + 511) & ~511)
    c.lget(1).const(0).gt_u().if_()
    c.lget(2).lget(4).lget(1).ge_u().and_().lget(4).const(0).gt_u().and_().if_()
    c.lget(4).lset(6)
    c.else_()
    c.lget(1).const(511).add().const(-512).and_().lset(6)
    c.end()
    c.end()

    # Store results at INFO_OFFSET
    c.const(INFO_OFFSET).lget(2).i32_store(0)
    c.const(INFO_OFFSET).lget(3).i32_store(4)
    c.const(INFO_OFFSET).lget(4).i32_store(8)
    c.const(INFO_OFFSET).lget(0).lget(1).call(FN_CALC_SUM8).i32_store(12)
    c.const(INFO_OFFSET).lget(5).i32_store(16)
    c.const(INFO_OFFSET).lget(6).i32_store(20)
    c.const(INFO_OFFSET).lget(0).lget(1).call(FN_CALC_CRC32).i32_store(24)

    c.lget(2)
    f_inspect_rom = c.build_func(num_i32_locals=5)

    # ------------------------------------------------------------------
    # 6. check_fit(in_len: 0, decl_sz: 1, chip_sz: 2, mode: 3) -> i32
    # Return codes:
    #   0 = OK (fits)
    #   1 = raw binary exceeds chip_sz
    #   2 = declared option ROM header size exceeds chip_sz
    #   3 = mode 3 (expand header) requires chip_sz <= 65536 and multiple of 512
    #   4 = invalid input (in_len == 0 or chip_sz < 512 or chip_sz > 1048576)
    # Locals: 4=min_aligned
    # ------------------------------------------------------------------
    c = Code()
    # Validate basics
    c.lget(0).const(0).eq()
    c.lget(0).const(524288).gt_u().or_()
    c.lget(2).const(512).lt_u().or_()
    c.lget(2).const(1048576).gt_u().or_()
    c.if_()
    c.const(4).ret()
    c.end()

    # Raw length > chip_sz
    c.lget(0).lget(2).gt_u().if_()
    c.const(1).ret()
    c.end()

    # Mode 3 constraints: chip_sz <= 65536 && (chip_sz & 511) == 0
    c.lget(3).const(3).eq().if_()
    c.lget(2).const(65536).gt_u()
    c.lget(2).const(511).and_().const(0).ne().or_()
    c.if_()
    c.const(3).ret()
    c.end()
    c.const(0).ret()
    c.end()

    # For modes 0, 1, 2: effective ROM size must fit inside chip_sz
    # If decl_sz > 0 and decl_sz > chip_sz -> code 2
    c.lget(1).const(0).gt_u().lget(1).lget(2).gt_u().and_().if_()
    c.const(2).ret()
    c.end()

    # Also rounded 512-byte size of raw input must fit chip_sz
    c.lget(0).const(511).add().const(-512).and_().lset(4)
    c.lget(4).lget(2).gt_u().if_()
    c.const(1).ret()
    c.end()

    c.const(0)
    f_check_fit = c.build_func(num_i32_locals=1)

    # ------------------------------------------------------------------
    # 7. build_rom_image(in_ptr:0, in_len:1, out_ptr:2, chip_sz:3, pad_byte:4, mode:5) -> i32
    #
    # Modes:
    #   0 = Bottom-aligned, preserve header ROM size, pad remainder
    #   1 = Mirror / repeat checksummed ROM on power-of-2 stride across chip
    #   2 = Top-aligned (start = chip_sz - stride), pad leading area
    #   3 = Expand header byte[2] = chip_sz / 512 (<= 64 KB), checksum full chip
    #
    # Writes INFO_OFFSET[8..15] (byte offsets 32..60):
    #   [8]  out_rom_start
    #   [9]  out_rom_size
    #   [10] out_checksum_offset
    #   [11] out_checksum_byte
    #   [12] out_rom_sum8      (verified 8-bit sum over primary ROM, must be 0)
    #   [13] out_chip_sum32    (32-bit additive sum of entire output buffer)
    #   [14] out_chip_crc32    (IEEE CRC-32 of entire output buffer)
    #   [15] out_copies        (number of ROM copies placed)
    #
    # Locals:
    #   6 = has_sig
    #   7 = decl_sz
    #   8 = fit_err
    #   9 = rom_size
    #   10 = stride
    #   11 = rom_start
    #   12 = i
    #   13 = sum8
    #   14 = cksum_byte
    #   15 = copies
    #   16 = dest_off
    #   17 = need_hdr_update
    # ------------------------------------------------------------------
    c = Code()
    # First inspect input ROM
    c.lget(0).lget(1).call(FN_INSPECT_ROM).lset(6)
    c.const(INFO_OFFSET).i32_load(8).lset(7)  # decl_sz

    # Check fit
    c.lget(1).lget(7).lget(3).lget(5).call(FN_CHECK_FIT).ltee(8)
    c.const(0).ne().if_()
    c.lget(8).ret()
    c.end()

    # Determine rom_size & whether byte[2] should be updated
    c.const(0).lset(17)
    c.lget(5).const(3).eq().if_()
    # Mode 3: expand header to full chip_sz
    c.lget(3).lset(9)
    c.const(1).lset(17)
    c.else_()
    # Use min_rom_size computed by inspect_rom (INFO_OFFSET[5] at +20)
    c.const(INFO_OFFSET).i32_load(20).lset(9)
    # If rom_size != decl_sz (e.g. raw ROM had undersized/missing header) and has_sig, update byte[2]
    c.lget(6).lget(9).lget(7).ne().and_().if_()
    c.const(1).lset(17)
    c.end()
    c.end()

    # Compute power-of-2 hardware bank stride (capped to chip_sz)
    c.lget(9).call(FN_NEXT_POW2).lset(10)
    c.lget(10).lget(3).gt_u().if_()
    c.lget(3).lset(10)
    c.end()

    # Determine rom_start (0 for modes 0,1,3; chip_sz - stride for mode 2)
    c.const(0).lset(11)
    c.lget(5).const(2).eq().if_()
    c.lget(3).lget(10).sub().lset(11)
    c.end()

    # Step 1: Fill entire output chip buffer [out_ptr .. out_ptr + chip_sz - 1] with pad_byte
    c.const(0).lset(12)
    c.block().loop()
    c.lget(12).lget(3).ge_u().br_if(1)
    c.lget(2).lget(12).add().lget(4).i32_store8(0)
    c.lget(12).const(1).add().lset(12)
    c.br(0)
    c.end().end()

    # Step 2: Copy raw input [0..in_len-1] to out_ptr + rom_start
    c.const(0).lset(12)
    c.block().loop()
    c.lget(12).lget(1).ge_u().br_if(1)
    c.lget(2).lget(11).add().lget(12).add()
    c.lget(0).lget(12).add().i32_load8_u(0)
    c.i32_store8(0)
    c.lget(12).const(1).add().lset(12)
    c.br(0)
    c.end().end()

    # Step 3: If need_hdr_update and rom_size >= 512 and (rom_size >> 9) <= 255, update byte[2]
    c.lget(17).lget(6).and_().if_()
    c.lget(2).lget(11).add().const(2).add()
    c.lget(9).const(9).shr_u()
    c.i32_store8(0)
    c.end()

    # Step 4: Compute 8-bit sum over [out_ptr + rom_start .. out_ptr + rom_start + rom_size - 2]
    c.lget(2).lget(11).add()
    c.lget(9).const(1).sub()
    c.call(FN_CALC_SUM8).lset(13)

    # cksum_byte = (256 - sum8) & 0xFF
    c.const(256).lget(13).sub().const(0xFF).and_().lset(14)

    # Store cksum_byte at out_ptr + rom_start + rom_size - 1
    c.lget(2).lget(11).add().lget(9).add().const(1).sub()
    c.lget(14).i32_store8(0)

    # Step 5: If mode == 1 (Mirror), repeat [0..rom_size-1] at every stride offset while dest_off + rom_size <= chip_sz
    c.const(1).lset(15)  # copies = 1
    c.lget(5).const(1).eq().if_()
    c.lget(10).lset(16)  # dest_off = stride
    c.block().loop()
    c.lget(16).lget(9).add().lget(3).gt_u().br_if(1)
    # copy [0..rom_size-1] to [dest_off .. dest_off + rom_size - 1]
    c.const(0).lset(12)
    c.block().loop()
    c.lget(12).lget(9).ge_u().br_if(1)
    c.lget(2).lget(16).add().lget(12).add()
    c.lget(2).lget(12).add().i32_load8_u(0)
    c.i32_store8(0)
    c.lget(12).const(1).add().lset(12)
    c.br(0)
    c.end().end()
    c.lget(15).const(1).add().lset(15)
    c.lget(16).lget(10).add().lset(16)
    c.br(0)
    c.end().end()
    c.end()

    # Step 6: Verification metrics -> INFO_OFFSET[8..15]
    # [8] out_rom_start (+32)
    c.const(INFO_OFFSET).lget(11).i32_store(32)
    # [9] out_rom_size (+36)
    c.const(INFO_OFFSET).lget(9).i32_store(36)
    # [10] out_checksum_offset (+40) = rom_start + rom_size - 1
    c.const(INFO_OFFSET).lget(11).lget(9).add().const(1).sub().i32_store(40)
    # [11] out_checksum_byte (+44)
    c.const(INFO_OFFSET).lget(14).i32_store(44)
    # [12] out_rom_sum8 (+48) = calc_sum8(out_ptr + rom_start, rom_size)
    c.const(INFO_OFFSET)
    c.lget(2).lget(11).add().lget(9).call(FN_CALC_SUM8)
    c.i32_store(48)
    # [13] out_chip_sum32 (+52) = calc_sum32(out_ptr, chip_sz)
    c.const(INFO_OFFSET)
    c.lget(2).lget(3).call(FN_CALC_SUM32)
    c.i32_store(52)
    # [14] out_chip_crc32 (+56) = calc_crc32(out_ptr, chip_sz)
    c.const(INFO_OFFSET)
    c.lget(2).lget(3).call(FN_CALC_CRC32)
    c.i32_store(56)
    # [15] out_copies (+60)
    c.const(INFO_OFFSET).lget(15).i32_store(60)

    c.const(0)
    f_build_rom_image = c.build_func(num_i32_locals=12)

    # Assemble all sections
    sec_type = section(1, vec(types))
    sec_func = section(3, vec([uleb128(idx) for idx in func_type_indices]))
    sec_mem = section(5, vec([b"\x01" + uleb128(MEM_MIN_PAGES) + uleb128(MEM_MAX_PAGES)]))

    exports = [
        encode_str("memory") + b"\x02" + uleb128(0),
        encode_str("init_crc32") + b"\x00" + uleb128(FN_INIT_CRC32),
        encode_str("calc_crc32") + b"\x00" + uleb128(FN_CALC_CRC32),
        encode_str("calc_sum8") + b"\x00" + uleb128(FN_CALC_SUM8),
        encode_str("calc_sum32") + b"\x00" + uleb128(FN_CALC_SUM32),
        encode_str("next_pow2") + b"\x00" + uleb128(FN_NEXT_POW2),
        encode_str("inspect_rom") + b"\x00" + uleb128(FN_INSPECT_ROM),
        encode_str("check_fit") + b"\x00" + uleb128(FN_CHECK_FIT),
        encode_str("build_rom_image") + b"\x00" + uleb128(FN_BUILD_ROM_IMAGE),
    ]
    sec_export = section(7, vec(exports))

    codes = [
        f_init_crc32,
        f_calc_crc32,
        f_calc_sum8,
        f_calc_sum32,
        f_next_pow2,
        f_inspect_rom,
        f_check_fit,
        f_build_rom_image,
    ]
    sec_code = section(10, vec(codes))

    return b"\x00asm\x01\x00\x00\x00" + sec_type + sec_func + sec_mem + sec_export + sec_code


if __name__ == "__main__":
    wasm = build_wasm_module()
    with open("xtide_rom.wasm", "wb") as f:
        f.write(wasm)
    print(f"Built xtide_rom.wasm ({len(wasm)} bytes)")
