# -*- coding: utf-8 -*-
"""文件类型自动识别：IPQC 测试文件 / 大货生产文件。"""
import os
import tempfile
import unittest

import file_types


class DetectFileTypeTests(unittest.TestCase):
    def test_ipqc_marker(self):
        name = 'J6-6研发线加硬硝酸钾测试结果20261118-IPQC送样_J10-1.xlsx'
        self.assertEqual(file_types.detect_file_type(name), 'ipqc')

    def test_bulk_marker(self):
        name = 'J6-6研发线加硬硝酸钾测试结果20261118-时点分送样_J10-1.xlsx'
        self.assertEqual(file_types.detect_file_type(name), 'bulk')

    def test_ipqc_marker_is_case_insensitive(self):
        self.assertEqual(
            file_types.detect_file_type('J6-1测试-ipqc送样_J10-1.xlsx'), 'ipqc')

    def test_fullwidth_hyphen_and_underscore_are_normalized(self):
        self.assertEqual(
            file_types.detect_file_type('J6-1测试－IPQC送样＿J10-1.xlsx'), 'ipqc')

    def test_marker_at_filename_end_without_nested_suffix(self):
        # 现场非嵌套文件命名：...-IPQC送样.xlsx（标记后直接是扩展名）
        self.assertEqual(
            file_types.detect_file_type('J6-1加硬硝酸钾测试结果20261118-IPQC送样.xlsx'),
            'ipqc')
        self.assertEqual(
            file_types.detect_file_type('J6-1加硬硝酸钾测试结果20261118-时点分送样.xls'),
            'bulk')

    def test_unknown_file_has_no_type(self):
        self.assertEqual(file_types.detect_file_type('普通检测结果.xlsx'), '')
        self.assertEqual(file_types.detect_file_type(''), '')

    def test_ipqc_takes_priority_when_both_markers_present(self):
        name = 'A-IPQC送样_B-时点分送样_C.xlsx'
        self.assertEqual(file_types.detect_file_type(name), 'ipqc')

    def test_labels(self):
        self.assertEqual(file_types.file_type_label('ipqc'), 'IPQC 测试文件')
        self.assertEqual(file_types.file_type_label('bulk'), '大货生产文件')
        self.assertEqual(file_types.file_type_label(''), '')


class FileListTypeTests(unittest.TestCase):
    def test_factory_file_list_includes_detected_type(self):
        import app
        with tempfile.TemporaryDirectory() as folder:
            ipqc = 'J6-1测试20261212-IPQC送样_J10-1.xlsx'
            bulk = 'J6-1测试20261212-时点分送样_J10-1.xlsx'
            other = 'J6-1普通结果.xlsx'
            for name in (ipqc, bulk, other):
                with open(os.path.join(folder, name), 'wb') as handle:
                    handle.write(b'x')
            files = app.list_factory_files(folder, 'J6-1')
        by_name = {item['name']: item for item in files}
        self.assertEqual(by_name[ipqc]['file_type'], 'ipqc')
        self.assertEqual(by_name[ipqc]['file_type_label'], 'IPQC 测试文件')
        self.assertEqual(by_name[bulk]['file_type'], 'bulk')
        self.assertEqual(by_name[bulk]['file_type_label'], '大货生产文件')
        self.assertEqual(by_name[other]['file_type'], '')


if __name__ == '__main__':
    unittest.main()
