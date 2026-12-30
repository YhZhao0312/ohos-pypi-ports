"""Offline tests for tools/consistency_report.py. Every input is a synthetic JSON file in a temporary directory."""
import hashlib
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / 'tools/consistency_report.py'
A, B, C, D = 'a1' * 32, 'b2' * 32, 'c3' * 32, 'd4' * 32
HOME = '/home/alice'  # a synthetic personal directory that must never reach the report
INIT, ELF = 'aiocsv/__init__.py', 'aiocsv/_parser.cpython-312-aarch64-linux-ohos.so'
WHEEL, RECORD = 'aiocsv-1.4.1.dist-info/WHEEL', 'aiocsv-1.4.1.dist-info/RECORD'
LAYERS = ('容器', 'RECORD', '元数据', 'ELF .text', 'ELF 导出符号', 'ELF 依赖', 'ELF 搜索路径', '签名')


def accept(name='aiocsv', version='1.4.1', pre=(A, A), post=(B, B), raw=None, status='passed', schema='accept/v2',
           python='3.12.9', requested=None, completed=None, failure=None, out=HOME + '/evidence/accept'):
    rounds = []
    for index, (before, after, backend) in enumerate(zip(pre, post, raw or (None,) * len(pre)), 1):
        item = {'round': f'round-{index}', 'work': f'{out}/round-{index}', 'status': 'failed' if before is None else 'passed'}
        if before is None:
            item['failure'] = f'GateError: round-{index}: build exited 1 in {HOME}'
        else:
            item['artifacts'] = {
                'wheel': {'path': f'{out}/round-{index}/dist/x.whl', 'sha256': before, 'bytes': 10},
                'self_signed_wheel': {'path': f'{out}/round-{index}/dist-signed/x.whl', 'sha256': after, 'bytes': 11}}
            if backend:
                item['raw_wheel'] = {'path': f'{out}/round-{index}/dist-raw/x.whl', 'sha256': backend, 'bytes': 9}
        rounds.append(item)
    doc = {'schema': schema, 'official': False, 'status': status, 'recipe': f'{HOME}/repo/archives/a/{name}/{version}',
           'rounds': rounds, 'comparison': None,
           'environment': {'interpreter': {'python': python, 'executable': HOME + '/py/bin/python'}},
           'failure': failure, 'out': out}
    if schema == 'accept/v2':
        doc.update(port={'name': name, 'version': version}, rounds_requested=requested or len(rounds),
                   summary=None if completed is None else {'rounds_completed': completed})
    return doc


def entry(elf=False, **fields):
    item = {'sha256': A, 'mode': '0644', 'size': 10, 'external_attr': 2175008768,
            'timestamp': [1980, 1, 1, 0, 0, 0], 'compression': 0}
    if elf:
        item.update(needed=['libc.so'], text_sha256=C)
    return {**item, **fields}


def compare(status='different', byte_identical=False, left=None, right=None, changed=None, removed=(), added=(), order=False,
            name='aiocsv-1.4.1-cp312-cp312-ohos_aarch64.whl', **extra):
    left = {INIT: entry(), ELF: entry(elf=True), WHEEL: entry(), RECORD: entry()} if left is None else left
    return {'status': status, 'byte_identical': byte_identical, 'expected_old_sha256': None, 'old_sha256': A, 'new_sha256': B,
            'old_members': left, 'new_members': dict(left) if right is None else right, 'order_changed': order,
            'removed': list(removed), 'added': list(added), 'changed': changed or {},
            'old': HOME + '/old/' + name, 'new': name, **extra}


class ReportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.counter = 0

    def write(self, doc, name=None):
        self.counter += 1
        path = self.root / (name or f'input-{self.counter}.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc), encoding='utf-8')
        return path

    def run_cli(self, *args, code=0):
        result = subprocess.run([sys.executable, '-I', '-B', CLI, *map(str, args)], cwd=self.root, text=True,
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return result

    def report(self, *args):
        self.out = self.root / 'report.md'
        result = self.run_cli(*args, '--out', self.out)
        return self.out.read_text(encoding='utf-8'), result

    @staticmethod
    def row(text, *leading):
        """Cells of the first table row whose leading cells equal `leading`."""
        prefix = '| ' + ' | '.join(leading) + ' |'
        for line in text.splitlines():
            if line.startswith(prefix):
                return [cell.strip() for cell in re.split(r'(?<!\\)\|', line)[1:-1]]
        raise AssertionError(f'no table row starting with {prefix!r}')

    def test_passed_recipe_and_evidence_header(self):
        path = self.write(accept(), 'evidence/accept-aiocsv.json')
        raw = path.read_bytes()
        text, result = self.report('--accept', 'evidence/accept-aiocsv.json')
        self.assertRegex(text, r'生成时间：\d{4}-\d\d-\d\d \d\d:\d\d:\d\d [+-]\d{4}')
        self.assertEqual(self.row(text, 'A1'), ['A1', 'accept', 'evidence/accept-aiocsv.json',
                                                hashlib.sha256(raw).hexdigest(), str(len(raw))])
        cells = self.row(text, 'aiocsv==1.4.1', 'A1')
        # A lone evidence file sits in the common ancestor itself; its directory name names the run.
        self.assertEqual(cells, ['aiocsv==1.4.1', 'A1', 'evidence', '2', '3.12.9', '一致', '一致', '通过', '—',
                                 '~/evidence/accept'])
        for index in (1, 2):
            self.assertEqual(self.row(text, 'aiocsv==1.4.1', 'A1', f'round-{index}'),
                             ['aiocsv==1.4.1', 'A1', f'round-{index}', 'passed', A, B, '—'])
        self.assertNotIn(HOME, text)
        self.assertNotIn('alice', text)
        self.assertIn('1 accept record(s), 1 passed; 0 comparison file(s)', result.stdout)

    def test_failed_and_incomplete_recipes(self):
        first = self.write(accept(schema='accept/v1', pre=(A, C), status='failed',
                                  failure='GateError: wheel hashes differ between the two independent builds'),
                           'run-a/aiocsv.json')
        # A crashed round is still recorded, so two rounds exist although only one produced wheels.
        second = self.write(accept(name='apsw', version='3.53.4.0', pre=(A, None), post=(B, None), requested=3, status='failed'),
                            'run-b/apsw.json')
        text, result = self.report('--accept', first, second)
        self.assertEqual(self.row(text, 'aiocsv==1.4.1', 'A1'), [
            'aiocsv==1.4.1', 'A1', 'run-a', '2', '3.12.9', '不一致', '一致', '未通过',
            'GateError: wheel hashes differ between the two independent builds', '~/evidence/accept'])
        self.assertEqual(self.row(text, 'apsw==3.53.4.0', 'A2'), [
            'apsw==3.53.4.0', 'A2', 'run-b', '2（要求 3）', '3.12.9', '无法判断', '无法判断', '未通过',
            'GateError: round-2: build exited 1 in ~', '~/evidence/accept'])
        self.assertEqual(self.row(text, 'apsw==3.53.4.0', 'A2', 'round-2'), ['apsw==3.53.4.0', 'A2', 'round-2', 'failed', '—', '—', '—'])
        self.assertIn('2 accept record(s), 0 passed', result.stdout)

    def test_cross_run_and_records_without_output(self):
        """Gate records of one recipe are compared round by round; records without wheels are listed apart."""
        first, second = 'first/gate/', 'second/gate/'
        paths = [self.write(accept(raw=(C, C)), first + 'aiocsv.json'),
                 # Shape of the device record that failed on the network: one round, failed, no artifacts.
                 self.write(accept(pre=(None,), post=(None,), requested=2, status='failed',
                                   failure='GateError: round-1: build: The read operation timed out in ' + HOME),
                            second + 'aiocsv-failed.json'),
                 self.write(accept(raw=(C, C)), second + 'aiocsv.json'),
                 self.write(accept(name='apsw', version='3.53.4.0', raw=(C, C)), first + 'apsw.json'),
                 self.write(accept(name='apsw', version='3.53.4.0', pre=(), post=(), status='failed'),
                            first + 'apsw-failed.json'),
                 self.write(accept(name='arc4', version='0.5.0', raw=(C, C)), first + 'arc4.json'),
                 self.write(accept(name='arc4', version='0.5.0', pre=(A, D), post=(B, B)), second + 'arc4.json'),
                 self.write(accept(name='x', version='1', pre=(), post=(), requested=0, status='passed'),
                            second + 'x.json'),
                 # Same digest in both run directories; then a digest that changes with the run directory.
                 self.write(accept(name='aiohttp', version='3.13.1'), first + 'aiohttp.json'),
                 self.write(accept(name='aiohttp', version='3.13.1', pre=(C, C)), second + 'aiohttp.json'),
                 # Two records of one run directory that disagree with each other.
                 self.write(accept(name='acefile', version='0.6.14'), first + 'acefile-a.json'),
                 self.write(accept(name='acefile', version='0.6.14', pre=(D, D)), first + 'acefile-b.json')]
        text, result = self.report('--accept', *paths)
        # Every record names the run it came from: its directory below the common ancestor of all accept files.
        self.assertEqual(self.row(text, 'apsw==3.53.4.0', 'A4')[:4], ['apsw==3.53.4.0', 'A4', 'first/gate', '2'])
        # Records without wheels have one row, in their own table only.
        self.assertEqual(self.row(text, 'aiocsv==1.4.1', 'A2'), [
            'aiocsv==1.4.1', 'A2', 'second/gate', '1（要求 2）', '未通过',
            'GateError: round-1: build: The read operation timed out in ~', '环境原因：网络读超时，构建未开始产出'])
        # Records that completed no round at all are not tabulated; the remarks name them instead.
        self.assertEqual(len(re.findall(r'^\| [^|]+ \| A2 \|', text, re.M)), 1)
        for label in ('A5', 'A8'):
            self.assertEqual(len(re.findall(rf'^\| [^|]+ \| {label} \|', text, re.M)), 0, label)
        self.assertIn('未列入各表的门禁记录（没有完成任何轮次，不参与任何比较）：'
                      'A5（first/gate，未通过：未记录）；A8（second/gate，通过）。', text)
        self.assertEqual(self.row(text, 'aiocsv==1.4.1', 'A1', 'round-1'),
                         ['aiocsv==1.4.1', 'A1', 'round-1', 'passed', A, B, C])
        self.assertEqual(self.row(text, 'arc4==0.5.0', 'A7', 'round-2'), ['arc4==0.5.0', 'A7', 'round-2', 'passed', D, B, '—'])
        # Four rounds of two gate records: every digest column is computed over all of them and names the runs.
        records = 'A1（first/gate）、A3（second/gate）'
        self.assertEqual(self.row(text, 'aiocsv==1.4.1', records), [
            'aiocsv==1.4.1', records, '4', f'一致：{A[:8]}… × 4（first、second）',
            f'一致：{B[:8]}… × 4（first、second）', f'一致：{C[:8]}… × 4（first、second）'])
        # Each run directory is internally consistent, but they disagree: a difference between run directories.
        records = 'A9（first/gate）、A10（second/gate）'
        self.assertEqual(self.row(text, 'aiohttp==3.13.1', records), [
            'aiohttp==3.13.1', records, '4', f'不一致（不同运行目录）：{A[:8]}… × 2（first）、{C[:8]}… × 2（second）',
            f'一致：{B[:8]}… × 4（first、second）', '—'])
        # One run directory whose records disagree: reported as such, not as a difference between run directories.
        records = 'A11（first/gate）、A12（first/gate）'
        self.assertEqual(self.row(text, 'acefile==0.6.14', records)[2:], [
            '4', f'不一致（同一运行目录内也有差异）：{A[:8]}… × 2（first）、{D[:8]}… × 2（first）',
            f'一致：{B[:8]}… × 4（first）', '—'])
        self.assertEqual(self.row(text, 'arc4==0.5.0', 'A6（first/gate）、A7（second/gate）')[2:], [
            '4', f'不一致（同一运行目录内也有差异）：{A[:8]}… × 3（first、second）、{D[:8]}… × 1（second）',
            f'一致：{B[:8]}… × 4（first、second）', f'一致：{C[:8]}… × 2（first）'])
        self.assertIn('不同运行目录之间的摘要差异可能来自构建规则或环境变更，需结合各运行的代码版本判断；'
                      '同一运行目录内各轮摘要一致表示该次运行可复现。', text)
        self.assertIn('未做跨运行比较的配方：apsw==3.53.4.0。', text)
        self.assertNotIn('未做跨运行比较的配方：apsw==3.53.4.0、', text)
        self.assertNotIn(HOME, text)
        # A skipped record is not counted as passed, whatever its own status says.
        self.assertIn('12 accept record(s), 9 passed, 2 completed no round; 0 comparison file(s)', result.stdout)

    def test_record_that_completed_no_round_is_a_remark_only(self):
        """A gate record that finished no round (here a failed download) is not tabulated; the remarks carry it."""
        self.write(accept(name='apsw', version='3.53.4.0', raw=(C, C)), 'final/gate/apsw/accept.json')
        # Shape of the device record of the failed first attempt: one failed round, nothing produced, no round completed.
        self.write(accept(name='apsw', version='3.53.4.0', pre=(None,), post=(None,), requested=2, completed=0, status='failed',
                          failure='GateError: round-1: builders/build.py exited 1: build: HTTP Error 503: Server Overload'),
                   'final/gate/apsw-attempt1/accept.json')
        note = 'apsw 首次尝试因源码下载 HTTP 503 失败，重跑使用只读源码缓存后通过'
        text, result = self.report('--accept', 'final/gate/apsw/accept.json', 'final/gate/apsw-attempt1/accept.json',
                                   '--note', note)
        # The file is still evidence, so it keeps its row in the evidence table and none anywhere else.
        self.assertEqual(self.row(text, 'A2')[2], 'final/gate/apsw-attempt1/accept.json')
        self.assertEqual(len(re.findall(r'^\| [^|]+ \| A2 \|', text, re.M)), 0)
        self.assertIn('未列入各表的门禁记录（没有完成任何轮次，不参与任何比较）：A2（apsw-attempt1，未通过：'
                      'GateError: round-1: builders/build.py exited 1: build: HTTP Error 503: Server Overload）。', text)
        self.assertIn('## 备注', text)
        self.assertIn('以下备注由运行本工具时提供，不是从证据文件推导的：', text)
        self.assertIn('- ' + note, text)
        self.assertIn('2 accept record(s), 1 passed, 1 completed no round; 0 comparison file(s)', result.stdout)

    def test_run_column_without_common_ancestor(self):
        """Mixed relative and absolute spellings share no ancestor; the directory name alone then names the run."""
        paths = [self.write(accept(), 'run-a/x.json'), self.write(accept(), 'run-b/y.json')]
        text, _ = self.report('--accept', 'run-a/x.json', paths[1])
        self.assertEqual(self.row(text, 'aiocsv==1.4.1', 'A1')[:3], ['aiocsv==1.4.1', 'A1', 'run-a'])
        self.assertEqual(self.row(text, 'aiocsv==1.4.1', 'A2')[:3], ['aiocsv==1.4.1', 'A2', 'run-b'])
        self.assertEqual(self.row(text, 'aiocsv==1.4.1', 'A1（run-a）、A2（run-b）')[2:],
                         ['4', f'一致：{A[:8]}… × 4（run-a、run-b）', f'一致：{B[:8]}… × 4（run-a、run-b）', '—'])

    def test_compare_layers_that_differ(self):
        right = {INIT: entry(mode='0755'), ELF: entry(elf=True, text_sha256=D, needed=['libc.so', 'libx.so']),
                 WHEEL: entry(sha256=B), RECORD: entry(sha256=B)}
        changed = {INIT: {'mode': {'old': '0644', 'new': '0755'}},
                   ELF: {'text_sha256': {'old': C, 'new': D}, 'needed': {'old': ['libc.so'], 'new': ['libc.so', 'libx.so']}},
                   WHEEL: {'sha256': {'old': A, 'new': B}}, RECORD: {'sha256': {'old': A, 'new': B}}}
        path = self.write(compare(right=right, changed=changed, order=True))
        text, _ = self.report('--accept', self.write(accept()), '--compare', path)
        cells = self.row(text, 'aiocsv==1.4.1', 'C1')
        self.assertEqual(cells[:11], ['aiocsv==1.4.1', 'C1', '字节不同', '不一致', '不一致', '不一致', '不一致',
                                      '不适用', '不一致', '不适用', '不适用'])
        note = cells[11]
        for fragment in ('容器：成员顺序不同', '权限、时间戳或压缩方式不同：' + INIT, 'RECORD：内容不同（随其他成员的摘要变化）',
                         '元数据：' + WHEEL,
                         'ELF .text：' + ELF + '（c3c3c3c3… → d4d4d4d4…）', 'ELF 依赖：' + ELF + '（libc.so → libc.so+libx.so）'):
            self.assertIn(fragment, note)
        self.assertNotIn('导出符号', note)

    def test_identical_legacy_and_uncompared_compares(self):
        same = self.write(compare(status='byte_identical', byte_identical=True))
        template = {INIT: {'sha256': A}, ELF: {'sha256': A, 'needed': ['libc.so'], 'text_sha256': C},
                    WHEEL: {'sha256': A}, RECORD: {'sha256': A}}
        legacy = self.write(compare(left=template, baseline_kind='legacy_template', package='aiocsv'))
        legacy_content = self.write(compare(left=template, right={**template, INIT: {'sha256': B}},
                                            changed={INIT: {'sha256': {'old': A, 'new': B}}},
                                            baseline_kind='legacy_template', package='aiocsv'))
        mismatch = self.write({'status': 'baseline_mismatch', 'error': 'old wheel SHA256 does not match the baseline',
                               'expected_old_sha256': A, 'old_sha256': B, 'old': HOME + '/old/x.whl',
                               'new': 'aiocsv-1.4.1-cp312-cp312-ohos_aarch64.whl'})
        error = self.write({'status': 'error', 'error': 'expected a regular wheel: ' + HOME + '/x.whl', 'old': 'x', 'new': 'y'})
        text, result = self.report('--accept', self.write(accept()), '--compare', same, legacy, legacy_content,
                                   '--compare', mismatch, error)
        self.assertEqual(self.row(text, 'aiocsv==1.4.1', 'C1'),
                         ['aiocsv==1.4.1', 'C1', '字节一致', '一致', '一致', '一致', '一致', '不适用', '一致', '不适用', '不适用', '—'])
        cells = self.row(text, 'aiocsv==1.4.1', 'C2')
        self.assertEqual(cells[2:11], ['字节不同', '不一致', '一致', '一致', '一致', '不适用', '一致', '不适用', '不适用'])
        self.assertIn('模板记录的字段全部相同', cells[11])
        cells = self.row(text, 'aiocsv==1.4.1', 'C3')
        self.assertEqual(cells[3:11], ['不适用', '一致', '一致', '一致', '不适用', '一致', '不适用', '不适用'])
        self.assertEqual(cells[11], '—')
        cells = self.row(text, 'aiocsv==1.4.1', 'C4')
        self.assertEqual(cells[2:11], ['基准不符'] + ['不适用'] * 8)
        self.assertEqual(cells[11], 'old wheel SHA256 does not match the baseline')
        cells = self.row(text, '未知', 'C5')
        self.assertEqual(cells[2:3], ['出错'])
        self.assertEqual(cells[11], 'expected a regular wheel: ~/x.whl')
        self.assertIn('5 comparison file(s)', result.stdout)
        self.assertNotIn(HOME, text)

    def test_legacy_template_with_signature_and_instruction_sequence(self):
        # Shape of the device comparisons: the template records container fields, section digests and
        # the signature digest; only the new wheel records exported symbols and instruction counts.
        old = {INIT: entry(), ELF: entry(elf=True, section_sha256={'.text': C}, codesign_sha256=A, codesign_neutral_sha256=D),
               WHEEL: entry(), RECORD: entry()}
        new = {INIT: entry(mode='0755', timestamp=[2026, 1, 1, 0, 0, 0]),
               ELF: entry(elf=True, text_sha256=B, section_sha256={'.text': B}, exported=['PyInit_x'], codesign_sha256=B),
               WHEEL: entry(mode='0755'), RECORD: entry(sha256=B)}
        changed = {INIT: {'mode': {'old': '0644', 'new': '0755'},
                          'timestamp': {'old': [1980, 1, 1, 0, 0, 0], 'new': [2026, 1, 1, 0, 0, 0]}},
                   ELF: {'text_sha256': {'old': C, 'new': B}, 'codesign_sha256': {'old': A, 'new': B},
                         'codesign_neutral_sha256': {'old': D, 'new': None},
                         'section_sha256': {'old': {'.text': C}, 'new': {'.text': B}}},
                   WHEEL: {'mode': {'old': '0644', 'new': '0755'}}, RECORD: {'sha256': {'old': A, 'new': B}}}
        sequence = {ELF: {'status': 'same', 'old_instructions': 1461, 'new_instructions': 1461}}
        path = self.write(compare(left=old, right=new, changed=changed, order=True, baseline_kind='legacy_template',
                                  package='aiocsv', text_sequence=sequence))
        alone = self.write({'status': 'not_comparable', 'baseline_kind': 'none', 'reason': 'no legacy template for arc4',
                            'note': 'device output only', 'old': None, 'package_in_fixture': False,
                            'new': 'arc4-0.5.0-cp312-cp312-ohos_aarch64.whl', 'new_members': {}, 'new_sha256': A})
        text, _ = self.report('--accept', self.write(accept()), '--compare', path, alone)
        cells = self.row(text, 'aiocsv==1.4.1', 'C1')
        self.assertEqual(cells[2:11], ['字节不同', '不一致', '不一致', '一致', '不一致', '不适用', '一致', '不适用', '不一致'])
        note = cells[11]
        self.assertIn('ELF .text：' + ELF + '（c3c3c3c3… → b2b2b2b2…）；_parser.cpython-312-aarch64-linux-ohos.so '
                      '的指令序列相同（忽略地址与立即数，各 1461 条）', note)
        self.assertIn('签名：' + ELF + '（codesign_sha256: a1a1a1a1… → b2b2b2b2…, codesign_neutral_sha256: 仅一方记录）', note)
        self.assertIn('RECORD：内容不同（随其他成员的摘要变化）', note)
        self.assertNotIn('元数据：', note)
        cells = self.row(text, 'arc4==0.5.0', 'C2')
        self.assertEqual(cells[2:11], ['无法比较'] + ['不适用'] * 8)
        self.assertEqual(cells[11], 'no legacy template for arc4')

    def test_invalid_inputs_write_nothing(self):
        accept_path = self.write(accept())
        accepts = [(self.write({'schema': 'accept/v9', 'status': 'passed', 'rounds': []}), 'unsupported schema'),
                   (self.write({'schema': 'accept/v2', 'status': 'passed', 'rounds': {}}), 'rounds must be a list'),
                   (self.write({'schema': 'accept/v2', 'status': 'passed', 'rounds': [
                       {'round': 'round-1', 'status': 'passed', 'artifacts': {'wheel': {'sha256': 'abc'}}}]}),
                    'is not a SHA-256 digest'),
                   (self.write({'schema': 'accept/v2', 'status': 'passed', 'rounds': [
                       {'round': 'round-1', 'status': 'passed', 'raw_wheel': {'sha256': 'abc'}}]}),
                    'raw_wheel.sha256 is not a SHA-256 digest')]
        compares = [(self.write(compare(status='maybe')), 'unsupported compare status'),
                    (self.write({**compare(), 'old_members': []}), 'old_members')]
        missing = self.root / 'absent.json'
        cases = [('--accept', path, message) for path, message in accepts]
        cases += [('--compare', path, message) for path, message in compares]
        cases += [('--accept', missing, 'not found'), ('--compare', missing, 'not found')]
        out = self.root / 'report.md'
        for option, path, message in cases:
            with self.subTest(option=option, path=path.name):
                arguments = ('--accept', accept_path) if option == '--compare' else ()
                result = self.run_cli(*arguments, option, path, '--out', out, code=2)
                self.assertIn(message, result.stderr)
                self.assertIn(str(path), result.stderr)
                self.assertFalse(out.exists())

    def test_invalid_json_duplicates_and_output_protection(self):
        broken = self.root / 'broken.json'
        broken.write_text('{"schema": "accept/v2", "schema": "accept/v2"}', encoding='utf-8')
        result = self.run_cli('--accept', broken, '--out', self.root / 'r1.md', code=2)
        self.assertIn('duplicate JSON key', result.stderr)
        broken.write_text('{not json', encoding='utf-8')
        result = self.run_cli('--accept', broken, '--out', self.root / 'r2.md', code=2)
        self.assertIn('not valid JSON', result.stderr)
        kept = self.root / 'r4.md'
        kept.write_text('keep', encoding='utf-8')
        self.run_cli('--accept', kept, '--out', kept, code=2)
        self.assertEqual(kept.read_text(encoding='utf-8'), 'keep')
        self.run_cli('--out', self.root / 'r5.md', code=2)
        for name in ('r1.md', 'r2.md', 'r5.md'):
            self.assertFalse((self.root / name).exists())
        # A regenerated report replaces the previous one in place.
        path = self.write(accept())
        self.run_cli('--accept', path, '--out', kept)
        self.assertTrue(kept.read_text(encoding='utf-8').startswith('# 哈希一致性报告'))

    def test_markdown_escaping_and_machine_name(self):
        host = socket.gethostname()
        path = self.write(accept(status='failed', failure='GateError: first | line\nsecond line on ' + host + ' under ' + HOME))
        text, _ = self.report('--accept', path)
        cells = self.row(text, 'aiocsv==1.4.1', 'A1')
        self.assertEqual(len(cells), 10)
        self.assertTrue(cells[8].startswith('GateError: first \\| line second line on'))
        self.assertTrue(cells[8].endswith('under ~'))
        self.assertNotIn(HOME, text)
        if len(host) >= 4 and host != 'localhost':
            self.assertNotIn(host, text)
            self.assertIn('<主机名>', cells[8])
        for label in LAYERS:
            self.assertIn(f'| {label} |', text)


if __name__ == '__main__':
    unittest.main()
