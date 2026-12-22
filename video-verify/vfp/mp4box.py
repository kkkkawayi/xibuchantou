"""纯 Python 的 ISO-BMFF（MP4/MOV）盒结构解析：不依赖 ffmpeg，专门抓“出片流水线笔迹”。

输出：盒树签名、ftyp 品牌、mvhd/mdhd 时基与创建时间、hdlr 名称、编码配置（avcC/hvcC）、
样本数/关键帧/B 帧(ctts)、edit list、uuid 盒（XMP / C2PA）、ilst 文本标签、首帧 SEI 中的编码器字符串。
"""
import hashlib, struct

CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"udta", b"edts", b"dinf",
              b"moof", b"traf", b"mvex", b"ilst", b"sinf", b"schi", b"tref", b"gmhd"}
UUID_XMP = bytes.fromhex("BE7ACFCB97A942E89C71999491E3AFAC")
UUID_C2PA = bytes.fromhex("D8FEC3D61B0E483C92975828877EC481")
UUID_X264_SEI = bytes.fromhex("DC45E9BDE6D948B7962CD820D923EEEF")
MAC_EPOCH = 2082844800  # 1904-01-01 → 1970-01-01


class Box:
    __slots__ = ("type", "start", "size", "hsize", "children", "path")

    def __init__(self, typ, start, size, hsize, path):
        self.type, self.start, self.size, self.hsize, self.path = typ, start, size, hsize, path
        self.children = []

    @property
    def payload_start(self):
        return self.start + self.hsize

    @property
    def end(self):
        return self.start + self.size


def _walk(buf, start, end, path, out, depth=0):
    pos = start
    while pos + 8 <= end:
        size, typ = struct.unpack(">I4s", buf[pos:pos + 8])
        hsize = 8
        if size == 1:
            if pos + 16 > end:
                break
            size = struct.unpack(">Q", buf[pos + 8:pos + 16])[0]
            hsize = 16
        elif size == 0:
            size = end - pos
        if size < hsize or pos + size > end:
            out.append(Box(b"!bad", pos, end - pos, 0, path + "/!bad"))
            break
        if typ == b"uuid":
            hsize += 16
            if size < hsize:
                out.append(Box(b"!bad", pos, end - pos, 0, path + "/!bad"))
                break
        p = path + "/" + typ.decode("latin1")
        b = Box(typ, pos, size, hsize, p)
        out.append(b)
        if depth < 12:
            if typ in CONTAINERS:
                _walk(buf, pos + hsize, pos + size, p, b.children, depth + 1)
            elif typ == b"meta":
                # ISO meta 是 FullBox（多 4 字节），QuickTime meta 不是；看第 5–8 字节是不是 hdlr
                inner = pos + hsize
                off = 4 if buf[inner + 4:inner + 8] != b"hdlr" else 0
                _walk(buf, inner + off, pos + size, p, b.children, depth + 1)
            elif typ == b"stsd":
                _walk(buf, pos + hsize + 8, pos + size, p, b.children, depth + 1)
            elif typ in (b"avc1", b"avc3", b"hvc1", b"hev1", b"mp4v", b"av01", b"vp09", b"apch", b"apcn"):
                _walk(buf, pos + hsize + 78, pos + size, p, b.children, depth + 1)
            elif typ in (b"mp4a", b"lpcm", b"sowt", b"twos", b"ipcm", b"fpcm", b"Opus", b"ac-3", b"ec-3"):
                ver = struct.unpack(">H", buf[pos + hsize + 8:pos + hsize + 10])[0] if pos + hsize + 10 <= end else 0
                skip = 28 + (16 if ver == 1 else 36 if ver == 2 else 0)
                _walk(buf, pos + hsize + skip, pos + size, p, b.children, depth + 1)
        pos += size


def _iter(boxes):
    for b in boxes:
        yield b
        yield from _iter(b.children)


def _find(boxes, typ):
    return [b for b in _iter(boxes) if b.type == typ]


def _u32(buf, o):
    return struct.unpack(">I", buf[o:o + 4])[0]


def _fullbox(buf, b):
    o = b.payload_start
    return buf[o], o + 4


def _parse_mvhd_like(buf, b):
    ver, o = _fullbox(buf, b)
    if ver == 1:
        ct, mt = struct.unpack(">QQ", buf[o:o + 16]); o += 16
        ts = _u32(buf, o); dur = struct.unpack(">Q", buf[o + 4:o + 12])[0]
    else:
        ct, mt, ts, dur = struct.unpack(">IIII", buf[o:o + 16])
    return {"creation_time": (ct - MAC_EPOCH) if ct > MAC_EPOCH else ct,
            "modification_time": (mt - MAC_EPOCH) if mt > MAC_EPOCH else mt,
            "timescale": ts, "duration_units": dur,
            "duration_s": round(dur / ts, 4) if ts else None}


def _parse_hdlr(buf, b):
    _, o = _fullbox(buf, b)
    htype = buf[o + 4:o + 8].decode("latin1")
    raw = buf[o + 20:b.end]
    if raw[:1] and raw[0] == len(raw) - 1:  # QuickTime: Pascal 字符串
        raw = raw[1:]
    return htype, raw.split(b"\x00")[0].decode("utf-8", "replace")


def _parse_avcc(buf, b):
    o = b.payload_start
    return {"codec": "avc", "profile_idc": buf[o + 1], "compat": buf[o + 2], "level_idc": buf[o + 3],
            "nal_length_size": (buf[o + 4] & 3) + 1}


def _parse_hvcc(buf, b):
    o = b.payload_start
    return {"codec": "hevc", "profile_idc": buf[o + 1] & 0x1F, "tier": (buf[o + 1] >> 5) & 1,
            "level_idc": buf[o + 12], "chroma_format": buf[o + 16] & 3,
            "bit_depth_luma": (buf[o + 17] & 7) + 8, "bit_depth_chroma": (buf[o + 18] & 7) + 8,
            "nal_length_size": (buf[o + 21] & 3) + 1}


def _table_count(buf, b):
    _, o = _fullbox(buf, b)
    return _u32(buf, o)


def _stsz(buf, b):
    _, o = _fullbox(buf, b)
    fixed, n = struct.unpack(">II", buf[o:o + 8])
    if fixed:
        return n, [fixed] * min(n, 4)
    return n, [_u32(buf, o + 8 + 4 * i) for i in range(min(n, 4))]


def _chunk_offsets(buf, b):
    _, o = _fullbox(buf, b)
    n = _u32(buf, o)
    if b.type == b"co64":
        return [struct.unpack(">Q", buf[o + 4 + 8 * i:o + 12 + 8 * i])[0] for i in range(min(n, 2))]
    return [_u32(buf, o + 4 + 4 * i) for i in range(min(n, 2))]


def _stts(buf, b):
    _, o = _fullbox(buf, b)
    n = _u32(buf, o)
    return [struct.unpack(">II", buf[o + 4 + 8 * i:o + 12 + 8 * i]) for i in range(min(n, 8))]


def _elst(buf, b):
    ver, o = _fullbox(buf, b)
    n = _u32(buf, o); o += 4
    out = []
    for _ in range(min(n, 4)):
        if ver == 1:
            d, t = struct.unpack(">Qq", buf[o:o + 16]); o += 16
        else:
            d, t = struct.unpack(">Ii", buf[o:o + 8]); o += 8
        rate = struct.unpack(">h", buf[o:o + 2])[0]; o += 4
        out.append({"segment_duration": d, "media_time": t, "rate": rate})
    return out


def _sei_strings(buf, off, size, nal_len, codec):
    """抓首个视频样本里的 SEI user_data_unregistered（x264/x265/厂商自定义）。"""
    found = []
    end = min(off + size, len(buf))
    p = off
    while p + nal_len < end:
        n = int.from_bytes(buf[p:p + nal_len], "big"); p += nal_len
        if n <= 0 or p + n > end:
            break
        nal = buf[p:p + n]
        if codec == "avc":
            is_sei, hdr = (nal[0] & 0x1F) == 6, 1
        else:
            is_sei, hdr = ((nal[0] >> 1) & 0x3F) in (39, 40), 2
        if is_sei:
            q = hdr
            while q < len(nal) - 2:
                pt = 0
                while q < len(nal) and nal[q] == 0xFF:
                    pt += 255; q += 1
                pt += nal[q]; q += 1
                ps = 0
                while q < len(nal) and nal[q] == 0xFF:
                    ps += 255; q += 1
                ps += nal[q]; q += 1
                body = nal[q:q + ps]
                if pt == 5 and len(body) > 16:
                    txt = body[16:].replace(b"\x00\x00\x03", b"\x00\x00").split(b"\x00")[0]
                    found.append({"uuid": body[:16].hex(), "text": txt.decode("latin1", "replace")[:2400]})
                elif pt not in (0, 1, 4, 6, 137, 144, 147):
                    found.append({"payload_type": pt, "size": ps})
                q += ps
                if q < len(nal) and nal[q] == 0x80:
                    break
        p += n
    return found


def parse(path, max_bytes=None):
    try:
        return _parse(path, max_bytes)
    except (IndexError, struct.error, ValueError, UnicodeDecodeError) as e:
        return {"file_size": 0, "top_level": [], "moov_before_mdat": False, "box_paths": [], "structure_hash": "parse-error",
                "tracks": [], "uuid_boxes": [], "xmp_packets": [], "c2pa_present": False, "text_tags": {},
                "free_boxes": 0, "parse_error": repr(e)}


def _parse(path, max_bytes=None):
    with open(path, "rb") as f:
        buf = f.read() if max_bytes is None else f.read(max_bytes)
    roots = []
    _walk(buf, 0, len(buf), "", roots)
    info = {"file_size": len(buf), "top_level": [b.type.decode("latin1") for b in roots]}
    tl = info["top_level"]
    info["moov_before_mdat"] = ("moov" in tl and "mdat" in tl and tl.index("moov") < tl.index("mdat"))
    paths = [b.path for b in _iter(roots)]
    info["box_paths"] = paths
    info["structure_hash"] = hashlib.sha1("\n".join(paths).encode()).hexdigest()[:16]

    ft = _find(roots, b"ftyp")
    if ft:
        o = ft[0].payload_start
        info["major_brand"] = buf[o:o + 4].decode("latin1")
        info["minor_version"] = _u32(buf, o + 4)
        info["compatible_brands"] = [buf[i:i + 4].decode("latin1") for i in range(o + 8, ft[0].end, 4)]
    mv = _find(roots, b"mvhd")
    if mv:
        info["mvhd"] = _parse_mvhd_like(buf, mv[0])

    tracks = []
    for trak in _find(roots, b"trak"):
        t = {}
        sub = trak.children
        for md in _find(sub, b"mdhd"):
            t["mdhd"] = _parse_mvhd_like(buf, md)
            _, o = _fullbox(buf, md)
            lang = struct.unpack(">H", buf[md.end - 4:md.end - 2])[0]
            t["language"] = "".join(chr(((lang >> s) & 0x1F) + 0x60) for s in (10, 5, 0)) if lang else ""
        hd = [h for h in _find(sub, b"hdlr") if "/mdia/hdlr" in h.path]
        if hd:
            t["handler_type"], t["handler_name"] = _parse_hdlr(buf, hd[0])
        stsd = _find(sub, b"stsd")
        if stsd and stsd[0].children:
            e = stsd[0].children[0]
            t["sample_entry"] = e.type.decode("latin1")
            t["sample_entry_children"] = [c.type.decode("latin1") for c in e.children]
            if t.get("handler_type") == "vide" and e.end - e.payload_start > 40:
                o = e.payload_start
                t["entry_width"], t["entry_height"] = struct.unpack(">HH", buf[o + 24:o + 28])
                cn = buf[o + 42]
                t["compressor_name"] = buf[o + 43:o + 43 + min(cn, 31)].decode("latin1", "replace")
            if t.get("handler_type") == "soun" and e.end - e.payload_start > 28:
                o = e.payload_start
                t["audio_channels"], t["audio_sample_size"] = struct.unpack(">HH", buf[o + 16:o + 20])
                t["audio_rate_field"] = _u32(buf, o + 24) >> 16
            for c in e.children:
                if c.type == b"avcC":
                    t["codec_config"] = _parse_avcc(buf, c)
                elif c.type == b"hvcC":
                    t["codec_config"] = _parse_hvcc(buf, c)
                elif c.type == b"colr":
                    t["colr"] = buf[c.payload_start:c.payload_start + 4].decode("latin1")
                elif c.type == b"btrt":
                    o = c.payload_start
                    t["btrt"] = dict(zip(("buffer", "max_bitrate", "avg_bitrate"), struct.unpack(">III", buf[o:o + 12])))
        for st in _find(sub, b"stsz"):
            t["sample_count"], first_sizes = _stsz(buf, st)
            t["first_sample_sizes"] = first_sizes
        for st in _find(sub, b"stss"):
            t["sync_sample_count"] = _table_count(buf, st)
        t["has_ctts"] = bool(_find(sub, b"ctts"))
        t["has_sdtp"] = bool(_find(sub, b"sdtp"))
        t["has_sgpd"] = bool(_find(sub, b"sgpd"))
        for st in _find(sub, b"stts"):
            t["stts"] = _stts(buf, st)
        for el in _find(sub, b"elst"):
            t["elst"] = _elst(buf, el)
        co = _find(sub, b"stco") + _find(sub, b"co64")
        cc = t.get("codec_config")
        if co and cc and t.get("first_sample_sizes"):
            offs = _chunk_offsets(buf, co[0])
            if offs:
                t["sei"] = _sei_strings(buf, offs[0], t["first_sample_sizes"][0], cc["nal_length_size"], cc["codec"])
        tracks.append(t)
    info["tracks"] = tracks

    uu = []
    for b in _iter(roots):
        if b.type == b"uuid":
            ut = buf[b.start + b.hsize - 16:b.start + b.hsize]
            kind = {UUID_XMP: "xmp", UUID_C2PA: "c2pa"}.get(ut, "unknown")
            uu.append({"path": b.path, "uuid": ut.hex(), "kind": kind, "size": b.size,
                       "offset": b.start})
    info["uuid_boxes"] = uu
    xmps = [buf[b["offset"] + 24:b["offset"] + b["size"]].decode("utf-8", "replace")
            for b in uu if b["kind"] == "xmp"]
    # 有的厂商把 XMP 放在 moov/udta/XMP_ 里（QuickTime 规范位置）
    for b in _find(roots, b"XMP_"):
        xmps.append(buf[b.payload_start:b.end].decode("utf-8", "replace"))
    info["xmp_packets"] = xmps
    info["c2pa_present"] = any(b["kind"] == "c2pa" for b in uu) or b"c2pa" in buf[:4096] or _has_jumbf(roots)

    tags = {}
    for il in _find(roots, b"ilst"):
        for item in il.children:
            for d in item.children:
                if d.type == b"data":
                    val = buf[d.payload_start + 8:d.end]
                    tags[item.type.decode("latin1")] = val.decode("utf-8", "replace")[:300]
    # QuickTime udta 直接文本（©too/©swr/©enc 等）
    for b in _iter(roots):
        if "/udta/" in b.path and b.type[:1] == b"\xa9" and not b.children:
            raw = buf[b.payload_start:b.end]
            if len(raw) > 4:
                n = struct.unpack(">H", raw[:2])[0]
                tags.setdefault(b.type.decode("latin1"), raw[4:4 + n].decode("utf-8", "replace")[:300])
    keys = _find(roots, b"keys")
    if keys:
        o = keys[0].payload_start + 4
        n = _u32(buf, o); o += 4
        names = []
        for _ in range(min(n, 64)):
            ks = _u32(buf, o); names.append(buf[o + 8:o + ks].decode("utf-8", "replace")); o += ks
        info["mdta_keys"] = names
    info["text_tags"] = tags
    info["free_boxes"] = sum(1 for b in _iter(roots) if b.type in (b"free", b"skip"))
    return info


def _has_jumbf(roots):
    return any(b.type == b"jumb" for b in _iter(roots))


def find_uuid_box(path, kind):
    """返回 (offset,size) 列表，供造假测试做“元数据移植”。"""
    info = parse(path)
    return [(b["offset"], b["size"]) for b in info["uuid_boxes"] if b["kind"] == kind]
