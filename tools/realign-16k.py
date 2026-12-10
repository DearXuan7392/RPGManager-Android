#!/usr/bin/env python3
"""把 4KB 对齐的预编译 .so 提升为 16KB 对齐（Android 15+ 16KB 页大小要求）。

原理：在 LOAD段前插入零填充，使 p_offset ≡ p_vaddr (mod 16384)，再把 p_align
提升到 16384；节头 sh_offset 与 e_shoff/e_phoff 按插入量同步平移。
段内容、虚拟地址、动态链接信息（全部基于 vaddr）不变，不影响运行时行为。

用法：python realign-16k.py <so文件>...
"""
import struct
import sys

PAGE = 16384
PT_LOAD = 1


def realign(path: str) -> None:
    orig = open(path, "rb").read()
    if orig[:5] != b"\x7fELF\x02":
        sys.exit(f"{path}: 不是 ELF64 文件")
    e_phoff, = struct.unpack_from("<Q", orig, 32)
    e_shoff, = struct.unpack_from("<Q", orig, 40)
    e_phentsize, e_phnum = struct.unpack_from("<HH", orig, 54)
    e_shentsize, e_shnum = struct.unpack_from("<HH", orig, 58)

    # 解析原始 LOAD 段：(phdr表内偏移, p_offset, p_vaddr, p_filesz, p_align)
    loads = []
    for i in range(e_phnum):
        o = e_phoff + i * e_phentsize
        p_type, = struct.unpack_from("<I", orig, o)
        if p_type == PT_LOAD:
            off, va, _, fsz, _ = struct.unpack_from("<QQQQQ", orig, o + 8)
            align, = struct.unpack_from("<Q", orig, o + 48)
            loads.append((o, off, va, fsz, align))
    if not loads:
        print(f"{path}: 无 LOAD 段，跳过")
        return
    if all(a >= PAGE and (off - va) % PAGE == 0 for _, off, va, _, a in loads):
        print(f"{path}: 已是 16KB 对齐，跳过")
        return

    loads.sort(key=lambda x: x[1])
    # 段在文件上重叠时无法安全插填充（会切断前一段内容），直接报错
    for a, b in zip(loads, loads[1:]):
        if a[1] + a[3] > b[1]:
            sys.exit(f"{path}: LOAD 段文件范围重叠，无法安全重对齐")

    # 按文件顺序累计平移量，算出每段前需要插入的填充
    inserts = []  # (原始偏移, 填充长度)
    shift = 0
    for _, off, va, _, _ in loads:
        pad = (-(off + shift - va)) % PAGE
        if pad:
            inserts.append((off, pad))
            shift += pad

    def newoff(x: int) -> int:
        return x + sum(pad for off, pad in inserts if off <= x)

    data = bytearray(orig)
    for off, pad in reversed(inserts):
        data[off:off] = b"\x00" * pad

    # 重写所有 phdr 的 p_offset（含 PT_DYNAMIC 等，保持与节头一致），LOAD 另提升 p_align
    phoff = newoff(e_phoff)
    for i in range(e_phnum):
        o = phoff + i * e_phentsize
        p_type, = struct.unpack_from("<I", orig, e_phoff + i * e_phentsize)
        p_offset, = struct.unpack_from("<Q", orig, e_phoff + i * e_phentsize + 8)
        struct.pack_into("<Q", data, o + 8, newoff(p_offset))
        if p_type == PT_LOAD:
            align, = struct.unpack_from("<Q", orig, e_phoff + i * e_phentsize + 48)
            struct.pack_into("<Q", data, o + 48, max(align, PAGE))

    # 平移节头表与各节 sh_offset，更新 e_phoff / e_shoff
    shoff = newoff(e_shoff)
    for i in range(e_shnum):
        old_o = e_shoff + i * e_shentsize
        new_o = shoff + i * e_shentsize
        data[new_o:new_o + e_shentsize] = orig[old_o:old_o + e_shentsize]
        sh_offset, = struct.unpack_from("<Q", orig, old_o + 24)
        struct.pack_into("<Q", data, new_o + 24, newoff(sh_offset))
    struct.pack_into("<Q", data, 32, phoff)
    struct.pack_into("<Q", data, 40, shoff)

    open(path, "wb").write(data)
    print(f"{path}: 已重对齐到 16KB（插入填充 {shift} 字节，文件 {len(orig)} -> {len(data)}）")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for p in sys.argv[1:]:
        realign(p)