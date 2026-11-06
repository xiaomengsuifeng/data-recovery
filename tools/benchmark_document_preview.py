"""Compare passive document previews with a frozen Git implementation.

Synthetic ZIP/XML inputs measure preview computation, excluding recovery I/O
and Qt rendering. A separate excerpt-only case excludes XML parsing. Timing
and traced Python allocation samples are collected separately.
"""
from __future__ import annotations

import argparse
import ast
import gc
import hashlib
import io
import json
from pathlib import Path
import platform
import subprocess
import sys
import tracemalloc
from xml.etree import ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from recovery_core import preview
from benchmark_scan_hotspots import measure


def document(entries):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        for name, raw in entries:
            info = zipfile.ZipInfo(name, date_time=(2000, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, raw)
    return output.getvalue()


def measured(operations, repeats):
    row = measure(operations, repeats)
    peaks, expected = {}, None
    for name, operation in operations.items():
        gc.collect()
        tracemalloc.start()
        try:
            value = operation()
            peaks[name] = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        if expected is not None and value != expected:
            raise RuntimeError('Memory measurement changed preview results')
        expected = value
    row['peak_traced_bytes'] = peaks
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--baseline', default='0cf75f5ea87d2f35c2734967f9509701a17a601e')
    parser.add_argument('--repeats', type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 20:
        parser.error('Repetition count must be between 1 and 20')
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error('Output must be a new file in an existing directory')
    commit = subprocess.check_output(
        ['git', 'rev-parse', '--verify', '--end-of-options', args.baseline + '^{commit}'],
        cwd=ROOT, encoding='utf-8').strip()
    source = subprocess.check_output(['git', 'show', commit + ':src/recovery_core/preview.py'], cwd=ROOT)
    function = next(node for node in ast.parse(source).body
                    if isinstance(node, ast.FunctionDef) and node.name == 'describe')
    namespace = dict(vars(preview))
    exec(compile(ast.Module(body=[function], type_ignores=[]), f'{commit}:preview.py', 'exec'), namespace)
    baseline = namespace['describe']
    append = next(node for node in ast.walk(function) if isinstance(node, ast.Call)
                  and isinstance(node.func, ast.Attribute) and node.func.attr == 'append'
                  and len(node.args) == 1 and isinstance(node.args[0], ast.Subscript))
    excerpt_code = compile(ast.Expression(body=append.args[0]), f'{commit}:preview-excerpt', 'eval')

    xml_cases = {
        'small': b'<doc><t>Quarterly report</t><t>123</t></doc>',
        'single_large_text': b'<doc>' + b'x' * 1500000 + b'</doc>',
        'many_text_nodes': b'<doc>' + b'<t>sample text</t>' * 90000 + b'</doc>',
        'many_unicode_nodes': ('<doc>' + '<t>\u4e2d\u6587\U0001f600</t>' * 75000 + '</doc>').encode(),
        'whitespace_nodes': b'<doc>' + b'<t> </t>' * 180000 + b'</doc>',
    }
    results = []
    for case, raw in xml_cases.items():
        data = document([('word/document.xml', raw)])
        operations = {'baseline': lambda: baseline(data, 'test.docx'),
                      'current': lambda: preview.describe(data, 'test.docx')}
        row = measured(operations, args.repeats)
        row.update(case=case, scope='ZIP read, CRC, XML parse and text excerpt',
                   zip_bytes=len(data), expanded_xml_bytes=len(raw),
                   input_sha256=hashlib.sha256(data).hexdigest())
        results.append(row)
        print(json.dumps(row), flush=True)

    raw = b'<doc>' + b'<t>cell value</t>' * 60000 + b'</doc>'
    data = document([(f'xl/worksheets/sheet{index}.xml', raw) for index in range(1, 13)])
    row = measured({'baseline': lambda: baseline(data, 'test.xlsx'),
                    'current': lambda: preview.describe(data, 'test.xlsx')}, args.repeats)
    row.update(case='twelve_worksheets', scope='ZIP read, CRC, XML parse and text excerpt',
               zip_bytes=len(data), expanded_xml_bytes=12 * len(raw),
               input_sha256=hashlib.sha256(data).hexdigest())
    results.append(row)
    print(json.dumps(row), flush=True)

    raw = xml_cases['many_text_nodes']
    tree = ET.fromstring(raw)
    row = measured({'baseline': lambda: eval(excerpt_code, dict(root=tree, MAX_TEXT=preview.MAX_TEXT)),
                    'current': lambda: preview._text_excerpt(tree, preview.MAX_TEXT)}, args.repeats)
    row.update(case='excerpt_only', scope='Text iteration and joining on an already parsed XML tree',
               expanded_xml_bytes=len(raw), input_sha256=hashlib.sha256(raw).hexdigest())
    results.append(row)
    print(json.dumps(row), flush=True)

    paths = ['src/recovery_core/preview.py', 'tools/benchmark_document_preview.py',
             'tools/benchmark_scan_hotspots.py']
    report = dict(python=sys.version, platform=platform.platform(), baseline_commit=commit,
                  baseline_preview_sha256=hashlib.sha256(source).hexdigest(), repeats=args.repeats,
                  scope='In-memory synthetic document preview; excludes recovery I/O and Qt rendering. '
                        'Tracemalloc peaks are Python allocations, not process memory.',
                  sources={path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in paths},
                  results=results)
    with args.output.open('x', encoding='utf-8') as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write('\n')


if __name__ == '__main__':
    main()
