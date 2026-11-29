import struct, sys

def dynamic_needed(path):
    with open(path, 'rb') as f:
        data = f.read()
    if data[:4] != b'\x7fELF':
        return 'not ELF'
    is64 = data[4] == 2
    if not is64:
        return '32-bit not supported'
    e_shoff = struct.unpack_from('<Q', data, 0x28)[0]
    e_shentsize = struct.unpack_from('<H', data, 0x3A)[0]
    e_shnum = struct.unpack_from('<H', data, 0x3C)[0]
    e_shstrndx = struct.unpack_from('<H', data, 0x3E)[0]
    sections = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        sh_name, sh_type = struct.unpack_from('<II', data, off)
        sh_offset, sh_size = struct.unpack_from('<QQ', data, off + 0x18)
        sh_link = struct.unpack_from('<I', data, off + 0x28)[0]
        sh_entsize = struct.unpack_from('<Q', data, off + 0x38)[0]
        sections.append((sh_name, sh_type, sh_offset, sh_size, sh_link, sh_entsize))
    dyn = None
    for s in sections:
        if s[1] == 6:  # SHT_DYNAMIC
            dyn = s
            break
    if not dyn:
        return 'no dynamic section'
    strtab_sec = sections[dyn[4]]
    strtab = data[strtab_sec[2]:strtab_sec[2] + strtab_sec[3]]
    needed = []
    soname = None
    off, size, entsize = dyn[2], dyn[3], dyn[5] or 16
    for i in range(size // entsize):
        d_tag, d_val = struct.unpack_from('<qQ', data, off + i * entsize)
        if d_tag == 1:  # DT_NEEDED
            end = strtab.index(b'\x00', d_val)
            needed.append(strtab[d_val:end].decode())
        elif d_tag == 14:  # DT_SONAME
            end = strtab.index(b'\x00', d_val)
            soname = strtab[d_val:end].decode()
        elif d_tag == 0:
            break
    return {'soname': soname, 'needed': needed}

for p in sys.argv[1:]:
    print(p, '->', dynamic_needed(p))
