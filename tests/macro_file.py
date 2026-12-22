"""Собирает .docm со своим макросом - без Word и без доступа к проекту VBA (он в Office закрыт, и открывать
его ради теста не нужно). Макрос безвредный: AutoOpen и Document_Open пишут метку в указанный файл.
Форматы: [MS-CFB] - контейнер, [MS-OVBA] - проект VBA; Word пересобирает модули из исходного текста."""
import struct
import zipfile

SECTOR, MINI = 512, 64
FREE, END, FAT = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD


def _compress(data):
    """Сжатие MS-OVBA одними литералами: перед каждыми 8 байтами нулевой байт признаков."""
    assert len(data) <= 3600, "один кусок"
    body = b"".join(b"\0" + data[i:i + 8] for i in range(0, len(data), 8))
    return b"\x01" + struct.pack("<H", 0xB000 | (len(body) + 2 - 3)) + body


def _record(kind, data=b""):
    return struct.pack("<HI", kind, len(data)) + data


def _dir_stream(modules):
    u32 = struct.Struct("<I").pack
    out = [_record(1, u32(3)), _record(2, u32(0x409)), _record(0x14, u32(0x409)), _record(3, struct.pack("<H", 1252)),
           _record(4, b"Project"), _record(5), _record(0x40), _record(6), _record(0x3D), _record(7, u32(0)),
           _record(8, u32(0)), struct.pack("<HIIH", 9, 4, 1, 1), _record(0xC), _record(0x3C),
           _record(0xF, struct.pack("<H", len(modules))), _record(0x13, b"\xff\xff")]
    for name, _source, document in modules:
        a, w = name.encode("ascii"), name.encode("utf-16le")
        out += [_record(0x19, a), _record(0x47, w), _record(0x1A, a), _record(0x32, w), _record(0x1C), _record(0x48),
                _record(0x31, u32(0)), _record(0x1E, u32(0)), _record(0x2C, b"\xff\xff"),
                _record(0x22 if document else 0x21), _record(0x2B)]
    return b"".join(out) + _record(0x10)


def _encrypt(data, project_id, seed=0x42):
    key = sum(project_id.encode("ascii")) & 0xFF
    out = [seed, seed ^ 2, seed ^ key]
    plain, last, before = key, out[2], out[1]
    for b in bytes((seed & 6) // 2) + struct.pack("<I", len(data)) + data:
        enc = b ^ ((before + plain) & 0xFF)
        out.append(enc)
        plain, last, before = b, enc, last
    return bytes(out).hex().upper()


def _cfb(tree):
    """tree: {имя: bytes или {имя: bytes}} -> составной файл версии 3."""
    entries = [["Root Entry", 5, None, FREE, FREE, FREE]]   # имя, вид, данные, левый, правый, потомок

    def order(name):
        return len(name), name.upper()

    def add(items):
        ids = []
        for name in sorted(items, key=order):
            entries.append([name, 1 if isinstance(items[name], dict) else 2, items[name], FREE, FREE, FREE])
            ids.append(len(entries) - 1)
        for i in ids:
            if entries[i][1] == 1:
                entries[i][5] = add(entries[i][2])

        def balance(part):
            if not part:
                return FREE
            mid = len(part) // 2
            entries[part[mid]][3], entries[part[mid]][4] = balance(part[:mid]), balance(part[mid + 1:])
            return part[mid]
        return balance(ids)

    entries[0][5] = add(tree)
    mini, minifat, starts = b"", [], {}
    for i, e in enumerate(entries):
        if e[1] == 2:
            assert 0 < len(e[2]) < 4096, "все потоки малые"
            n = -(-len(e[2]) // MINI)
            starts[i] = len(minifat)
            minifat += [len(minifat) + k + 1 for k in range(n - 1)] + [END]
            mini += e[2].ljust(n * MINI, b"\0")
    parts = []   # цепочки секторов подряд: каталог, малая таблица, малый поток
    directory = b""
    dir_sectors = -(-len(entries) * 128 // SECTOR)
    minifat_raw = struct.pack(f"<{len(minifat)}I", *minifat)
    minifat_raw = minifat_raw.ljust(-(-len(minifat_raw) // SECTOR) * SECTOR, b"\xff")
    mini_start = 1 + dir_sectors + len(minifat_raw) // SECTOR
    for i, (name, kind, data, left, right, child) in enumerate(entries):
        raw = (name + "\0").encode("utf-16le")
        start, size = (mini_start, len(mini)) if i == 0 else (starts[i], len(data)) if kind == 2 else (0, 0)
        directory += raw.ljust(64, b"\0") + struct.pack("<HBBIII", len(raw), kind, 1, left, right, child) \
            + bytes(16 + 4 + 16) + struct.pack("<IQ", start, size)
    empty = bytes(64) + struct.pack("<HBBIII", 0, 0, 0, FREE, FREE, FREE) + bytes(48)
    directory += empty * (dir_sectors * 4 - len(entries))
    parts = [directory, minifat_raw, mini.ljust(-(-len(mini) // SECTOR) * SECTOR, b"\0")]
    fat, body = [FAT], b""
    for part in parts:
        n = len(part) // SECTOR
        fat += [len(fat) + k + 1 for k in range(n - 1)] + [END]
        body += part
    assert len(fat) <= SECTOR // 4, "хватает одного сектора таблицы"
    head = bytes.fromhex("D0CF11E0A1B11AE1") + bytes(16) + struct.pack(
        "<HHHHH6xIIIIIIIIII", 0x3E, 3, 0xFFFE, 9, 6, 0, 1, 1, 0, 4096, 1 + dir_sectors, len(minifat_raw) // SECTOR,
        END, 0, 0) + struct.pack("<108I", *[FREE] * 108)
    return head + struct.pack("<128I", *fat, *[FREE] * (128 - len(fat))) + body


def vba_project(mark_path):
    write = f'\r\n  Dim n As Integer\r\n  n = FreeFile\r\n  Open "{mark_path}" For Append As #n\r\n' \
            f'  Print #n, "macro"\r\n  Close #n\r\nEnd Sub\r\n'
    this = ('Attribute VB_Name = "ThisDocument"\r\nAttribute VB_Base = "1Normal.ThisDocument"\r\n'
            "Attribute VB_GlobalNameSpace = False\r\nAttribute VB_Creatable = False\r\n"
            "Attribute VB_PredeclaredId = True\r\nAttribute VB_Exposed = True\r\n"
            "Attribute VB_TemplateDerived = True\r\nAttribute VB_Customizable = True\r\n"
            "Private Sub Document_Open()" + write)
    auto = 'Attribute VB_Name = "Marks"\r\nSub AutoOpen()' + write
    modules = [("ThisDocument", this, True), ("Marks", auto, False)]
    pid = "{6B2F1C5E-3D47-4A8B-9C10-5E7A1D2B3C4F}"
    project = (f'ID="{pid}"\r\nDocument=ThisDocument/&H00000000\r\nModule=Marks\r\nName="Project"\r\n'
               f'HelpContextID="0"\r\nVersionCompatible32="393222000"\r\nCMG="{_encrypt(bytes(4), pid)}"\r\n'
               f'DPB="{_encrypt(bytes(1), pid)}"\r\nGC="{_encrypt(bytes([255]), pid)}"\r\n\r\n[Host Extender Info]\r\n'
               "&H00000001={3832D640-CF90-11CF-8E43-00A0C911005A};VBE;&H00000000\r\n\r\n[Workspace]\r\n"
               "ThisDocument=0, 0, 0, 0, C\r\nMarks=0, 0, 0, 0, C\r\n")
    vba = {"_VBA_PROJECT": bytes.fromhex("CC61FFFF000000"), "dir": _compress(_dir_stream(modules))}
    vba.update({name: _compress(source.encode("cp1252")) for name, source, _doc in modules})
    names = b"".join(n.encode() + b"\0" + n.encode("utf-16le") + b"\0\0" for n, _s, _d in modules) + b"\0\0"
    return _cfb({"PROJECT": project.encode("cp1252"), "PROJECTwm": names, "VBA": vba})


def write_docm(path, mark_path, text="WORDMARKER schedule"):
    types = ('<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
             '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
             '<Default Extension="bin" ContentType="application/vnd.ms-office.vbaProject"/>'
             '<Override PartName="/word/document.xml" '
             'ContentType="application/vnd.ms-word.document.macroEnabled.main+xml"/>'
             '<Override PartName="/word/vbaData.xml" ContentType="application/vnd.ms-word.vbaData+xml"/></Types>')
    # без этого списка событий и имён Word сам макрос при открытии не зовёт
    data = ('<wne:vbaSuppData xmlns:wne="http://schemas.microsoft.com/office/word/2006/wordml"><wne:docEvents>'
            '<wne:eventDocOpen/></wne:docEvents><wne:mcds><wne:mcd wne:macroName="PROJECT.MARKS.AUTOOPEN" '
            'wne:name="Project.Marks.AutoOpen" wne:bEncrypt="00" wne:cmg="56"/></wne:mcds></wne:vbaSuppData>')
    rel = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
           '<Relationship Id="rId1" Type="{}" Target="{}"/></Relationships>')
    body = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r>'
            f"<w:t>{text}</w:t></w:r></w:p></w:body></w:document>")
    head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", head + types)
        z.writestr("_rels/.rels", head + rel.format(
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument", "word/document.xml"))
        z.writestr("word/document.xml", head + body)
        z.writestr("word/_rels/document.xml.rels", head + rel.format(
            "http://schemas.microsoft.com/office/2006/relationships/vbaProject", "vbaProject.bin"))
        z.writestr("word/vbaProject.bin", vba_project(mark_path))
        z.writestr("word/_rels/vbaProject.bin.rels", head + rel.format(
            "http://schemas.microsoft.com/office/2006/relationships/wordVbaData", "vbaData.xml"))
        z.writestr("word/vbaData.xml", head + data)
