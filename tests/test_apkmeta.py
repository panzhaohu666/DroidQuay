import io
import unittest
import zipfile
from struct import pack


def encode_string(s, utf8):
    units = len(s.encode("utf-16le")) // 2
    if utf8:

        def length(n):
            return bytes([n]) if n < 128 else bytes([128 | (n >> 8), n & 255])

        raw = s.encode("utf-8")
        return length(units) + length(len(raw)) + raw + b"\0"
    length = pack("<H", units) if units < 32768 else pack("<HH", 32768 | (units >> 16), units & 65535)
    return length + s.encode("utf-16le") + b"\0\0"


def manifest(
    utf8=False,
    package="org.example.app",
    ver="版本 1.2.3",
    major=None,
    resource=False,
    omit_code=False,
    wrong_ns=False,
    bad_index=False,
    root="manifest",
    split=False,
):
    x = 0xFFFFFFFF
    strings = [
        root,
        "package",
        package,
        "versionCode",
        "versionName",
        ver,
        "versionCodeMajor",
        "http://schemas.android.com/apk/res/android",
        "split",
        "config.arm64_v8a",
    ]
    offsets = data = b""
    for s in strings:
        offsets += pack("<I", len(data))
        data += encode_string(s, utf8)
    data += b"\0" * (-len(data) % 4)
    start = 28 + len(offsets)
    pool = (
        pack("<HHIIIIII", 1, 28, start + len(data), len(strings), 0, 256 if utf8 else 0, start, 0)
        + offsets
        + data
    )
    attrs = [(x, 1, 3, 200 if bad_index else 2)]
    if split:
        attrs.append((x, 8, 3, 9))
    if not omit_code:
        attrs.append((4 if wrong_ns else 7, 3, 16, 31))
    if major is not None:
        attrs.append((7, 6, 17, major))
    attrs.append((7, 4, 1 if resource else 3, 0x7F010011 if resource else 5))
    fields = b"".join(pack("<IIIHBBI", ns, name, x, 8, 0, typ, val) for ns, name, typ, val in attrs)
    start_tag = pack(
        "<HHIIIIIHHHHHH", 258, 16, 36 + len(fields), 1, x, x, 0, 20, 20, len(attrs), 0, 0, 0
    )
    end_tag = pack("<HHIIIII", 259, 16, 24, 1, x, x, 0)
    body = pool + start_tag + fields + end_tag
    return pack("<HHI", 3, 8, 8 + len(body)) + body


def apk(xml):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as z:
        if xml is not None:
            z.writestr("AndroidManifest.xml", xml)
    stream.seek(0)
    return stream


class ApkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from engine.apkmeta import read_apk

        cls.read = staticmethod(read_apk)

    def test_utf16(self):
        self.assertEqual(self.read(apk(manifest())), ("org.example.app", 31, "版本 1.2.3"))

    def test_utf8_long_unicode_and_major(self):
        ver = "版本" * 80
        self.assertEqual(
            self.read(apk(manifest(True, ver=ver, major=2))), ("org.example.app", 8589934623, ver)
        )

    def test_resource(self):
        self.assertEqual(self.read(apk(manifest(resource=True))), ("org.example.app", 31, ""))

    def test_split_not_installable_alone(self):
        with self.assertRaisesRegex(ValueError, "拆分"):
            self.read(apk(manifest(split=True)))

    def test_bad_input(self):
        doc = manifest()
        cases = [
            None,
            b"",
            b"wrong",
            doc[:-1],
            doc[:8] + b"\x01\0\x1c\0\0\0\0\0" + doc[16:],
            manifest(omit_code=True),
            manifest(bad_index=True),
            manifest(wrong_ns=True),
            manifest(root="activity"),
            b"\0" * (8 * 1024 * 1024 + 1),
        ]
        cases += [
            manifest(package=p)
            for p in ["", "example", "bad;.name", "ok.test\n", ".bad", "x.-o", "x..y"]
        ]
        for i, xml in enumerate(cases):
            with self.subTest(i=i):
                with self.assertRaisesRegex(ValueError, "[一-龥]"):
                    self.read(apk(xml))

    def test_not_zip(self):
        with self.assertRaisesRegex(ValueError, "[一-龥]"):
            self.read(io.BytesIO(b"not a zip"))

    def test_missing_path(self):
        with self.assertRaisesRegex(ValueError, "[一-龥]"):
            self.read("missing_000001.apk")


if __name__ == "__main__":
    unittest.main()
