"""只读取 APK 内的二进制清单，无需安装 aapt。"""


def _apk_pool(chunk, header):
    import struct

    count, styles, flags, start, style_start = struct.unpack_from("<5I", chunk, 8)
    end = style_start or len(chunk)
    if header < 28 or not header + 4 * (count + styles) <= start <= end <= len(chunk):
        raise ValueError("APK 字符串池无效")
    data = chunk[start:end]

    def text(index):
        if index >= count:
            raise ValueError("APK 字符串编号越界")
        p = struct.unpack_from("<I", chunk, header + index * 4)[0]
        if flags & 256:
            # UTF-8 依次记录 UTF-16 码元数和实际字节数。
            for _ in range(2):
                n = data[p]
                p += 1
                if n & 128:
                    n = ((n & 127) << 8) | data[p]
                    p += 1
            codec, terminator = "utf-8", b"\0"
        else:
            n = struct.unpack_from("<H", data, p)[0]
            p += 2
            if n & 32768:
                n = ((n & 32767) << 16) | struct.unpack_from("<H", data, p)[0]
                p += 2
            n *= 2
            codec, terminator = "utf-16le", b"\0\0"
        if n > 131072 or data[p + n : p + n + len(terminator)] != terminator:
            raise ValueError("APK 字符串过长或不完整")
        return data[p : p + n].decode(codec)

    return text


def _apk_root(chunk, header, text):
    import re
    import struct

    _, name, start, stride, count = struct.unpack_from("<IIHHH", chunk, header)
    if header < 16 or text(name) != "manifest" or start < 20 or stride < 20 or count > 256:
        raise ValueError("APK 清单根节点无效")
    if header + start + count * stride > len(chunk):
        raise ValueError("APK 清单属性不完整")
    fields = {}
    for i in range(count):
        namespace, key, _, size, _, kind, data = struct.unpack_from(
            "<IIIHBBI", chunk, header + start + i * stride
        )
        key = text(key)
        if key == "split" and namespace == 0xFFFFFFFF and (kind != 3 or text(data)):
            raise ValueError("无法独立安装拆分 APK，请选择完整应用包。")
        if key == "package":
            if namespace != 0xFFFFFFFF:
                continue
        elif key in ("versionName", "versionCode", "versionCodeMajor"):
            if (
                namespace == 0xFFFFFFFF
                or text(namespace) != "http://schemas.android.com/apk/res/android"
            ):
                continue
        else:
            continue
        if key in fields or size != 8:
            raise ValueError("APK 清单属性重复或格式错误")
        if key in ("versionCode", "versionCodeMajor"):
            if kind not in (16, 17):
                raise ValueError("APK 版本码无效")
            fields[key] = data
        else:
            # versionName 可能指向资源，不能按字符串索引读取。
            fields[key] = text(data) if kind == 3 else ""

    package = fields.get("package", "")
    if len(package) > 223 or not re.fullmatch(
        r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+", package
    ):
        raise ValueError("APK 包名缺失或无效")
    if "versionCode" not in fields:
        raise ValueError("APK 缺少版本码")
    code = (fields.get("versionCodeMajor", 0) << 32) | fields["versionCode"]
    return package, code, fields.get("versionName", "")


def _apk_manifest(xml):
    import struct

    kind, p, total = struct.unpack_from("<HHI", xml)
    if kind != 3 or p != 8 or total != len(xml):
        raise ValueError("APK 清单格式错误或不完整")
    text = None
    while p < total:
        kind, header, size = struct.unpack_from("<HHI", xml, p)
        if header < 8 or size < header or p + size > total:
            raise ValueError("APK 清单块长度无效")
        if kind == 1:
            text = _apk_pool(xml[p : p + size], header)
        if kind == 258 and text is not None:
            return _apk_root(xml[p : p + size], header, text)
        p += size
    raise ValueError("APK 缺少清单根节点")


def read_apk(path):
    """返回包名、完整版本码及版本名。无法直接读取版本名时返回空字符串。"""
    import struct
    import zipfile
    import zlib

    limit = 8 * 1024 * 1024
    try:
        with zipfile.ZipFile(path) as z:
            entries = [f for f in z.infolist() if f.filename == "AndroidManifest.xml"]
            if len(entries) != 1:
                raise ValueError("APK 清单缺失或重复")
            entry = entries[0]
            if not 8 <= entry.file_size <= limit or entry.compress_size > limit:
                raise ValueError("APK 清单不完整或超过 8 MiB")
            return _apk_manifest(z.read(entry))
    except (
        OSError,
        EOFError,
        IndexError,
        UnicodeError,
        struct.error,
        RuntimeError,
        zipfile.BadZipFile,
        zlib.error,
    ) as exc:
        raise ValueError("无法读取 APK，请确认文件完整且可访问") from exc
