"""Minimal offline workbooks. No Excel, device or network access."""

import unittest
import zipfile
from unittest.mock import patch

from test_jobs_support import scratch
from engine.storage import device_rows, read_list


def cell(ref, text):
    return f'<c r="{ref}" t="inlineStr"><is><t>{text}</t></is></c>'


class XlsxTests(unittest.TestCase):
    def setUp(self):
        self.path = scratch(self) / "终端 名单.XLSX"

    def book(
        self, rows, target="worksheets/sheet2.xml", extra="", shared="", preface=""
    ):
        # Workbook order may differ from ZIP order and sheet part numbers.
        with zipfile.ZipFile(self.path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(
                "xl/workbook.xml",
                '<workbook xmlns:r="urn:relationships"><sheets>'
                '<sheet r:id="rId2"/><sheet r:id="rId1"/></sheets></workbook>',
            )
            archive.writestr(
                "xl/_rels/workbook.xml.rels",
                '<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
                f'<Relationship Id="rId2" Target="{target}" {extra}/></Relationships>',
            )
            archive.writestr("xl/worksheets/sheet1.xml", "<unused/>")
            contents = "".join(f'<row r="{i}">{s}</row>' for i, s in enumerate(rows, 1))
            archive.writestr(
                "xl/worksheets/sheet2.xml",
                preface
                + '<worksheet xmlns="urn:sheet"><sheetData>'
                + contents
                + "</sheetData></worksheet>",
            )
            if shared:
                archive.writestr("xl/sharedStrings.xml", f"<sst>{shared}</sst>")

    def test_column_three_by_default_dedup_and_blanks(self):
        self.book(
            [
                cell("A1", "No. 1") + cell("C1", "192.0.2.10:5555"),
                "",
                cell("C3", "192.0.2.11"),
                cell("C4", "192.0.2.10"),
            ]
        )
        self.assertEqual(read_list(self.path), "192.0.2.10\n192.0.2.11")

    def test_headers_names_and_groups_in_any_order(self):
        self.book(
            [
                cell("A1", "分组") + cell("B1", "设备IP地址") + cell("C1", "名称"),
                cell("A2", "一楼") + cell("B2", "10.0.2.20") + cell("C2", "门口,东"),
                cell("B3", "10.0.2.21") + cell("C3", "会议屏"),
            ]
        )
        self.assertEqual(
            device_rows(read_list(self.path), "默认"),
            [
                dict(ip="10.0.2.20", name="门口,东", group="一楼"),
                dict(ip="10.0.2.21", name="会议屏", group="默认"),
            ],
        )

    def test_shared_strings_first_sheet_and_rich_text(self):
        self.book(
            ['<c r="A1" t="s"><v>0</v></c>', '<c r="A2" t="s"><v>1</v></c>'],
            target="/xl/worksheets/sheet2.xml",
            shared="<si><t>IP</t></si><si><r><t>192.0.</t></r><r><t>2.80</t></r></si>",
        )
        self.assertEqual(read_list(self.path), "192.0.2.80")

    def test_workbook_cannot_add_a_public_address_with_a_private_one(self):
        self.book([cell("C1", "10.0.0.1"), cell("C2", "8.8.4.4:5555")])
        with self.assertRaisesRegex(ValueError, "私网"):
            device_rows(read_list(self.path), "")

    def test_invalid_row_blocks_the_entire_list(self):
        for bad in (
            cell("C2", "invalid"),
            cell("B2", "192.0.2.11"),
            '<c r="C2" t="s"><v>-1</v></c>',
            cell("C2", "192.0.2.10") * 2,
        ):
            with self.subTest(bad=bad):
                self.book([cell("C1", "192.0.2.10"), bad])
                with self.assertRaisesRegex(ValueError, "第 2 行"):
                    read_list(self.path)

    def test_reject_cached_formula_and_ambiguous_header(self):
        self.book(
            [cell("C1", "IP"), '<c r="C2" t="str"><f>A2</f><v>192.0.2.11</v></c>']
        )
        with self.assertRaisesRegex(ValueError, "公式"):
            read_list(self.path)
        self.book([cell("A1", "IP") + cell("B1", "终端IP"), cell("A2", "192.0.2.11")])
        with self.assertRaisesRegex(ValueError, "重复"):
            read_list(self.path)

    def test_external_or_unexpected_sheet_target_is_rejected(self):
        for target, extra in [
            ("worksheets/sheet2.xml", 'TargetMode="External"'),
            ("https://example.invalid/list", ""),
            ("../list.xml", ""),
        ]:
            self.book([cell("C1", "192.0.2.11")], target, extra)
            with patch(
                "socket.socket.connect", side_effect=AssertionError("network access")
            ):
                with self.assertRaisesRegex(ValueError, "工作表"):
                    read_list(self.path)

    def test_reject_broken_workbook_and_document_type(self):
        self.path.write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "XLSX"):
            read_list(self.path)
        self.book([cell("C1", "192.0.2.11")], preface="<!DOCTYPE worksheet>")
        with self.assertRaisesRegex(ValueError, "XLSX"):
            read_list(self.path)

    def test_empty_sheet_or_header_without_addresses(self):
        for rows in ([], [""], [cell("A1", "IP")]):
            self.book(rows)
            with self.assertRaisesRegex(ValueError, "没有可用设备"):
                read_list(self.path)

    def test_member_count_limit(self):
        self.book([cell("C1", "192.0.2.11")])
        with zipfile.ZipFile(self.path, "a") as z:
            for index in range(253):
                z.writestr(f"unused/{index}.xml", "<unused/>")
        with self.assertRaisesRegex(ValueError, "256"):
            read_list(self.path)

    def test_archive_and_expansion_limits(self):
        self.path.write_bytes(bytes(512001))
        with self.assertRaisesRegex(ValueError, "500 KB"):
            read_list(self.path)
        self.book([cell("C1", "192.0.2.11")])
        with zipfile.ZipFile(self.path, "a", zipfile.ZIP_DEFLATED) as z:
            z.writestr("unused.xml", bytes(8 * 1024 * 1024))
        with patch.object(
            zipfile.ZipFile, "read", side_effect=AssertionError("expanded")
        ):
            with self.assertRaisesRegex(ValueError, "8 MiB"):
                read_list(self.path)
