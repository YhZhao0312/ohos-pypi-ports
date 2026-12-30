"""Render a Markdown hash-consistency report from accept.json files and compare_wheels.py --json files.

Every cell is derived from fields recorded in the inputs. The only value computed here is the
SHA-256 of each input file, listed in the header. Nothing is built, signed or compared again.
Exit 0: report written. Exit 2: an input is missing or malformed; no report is written.
"""
import argparse
from datetime import datetime
import getpass
import hashlib
import json
import os
import platform
import re
import socket
import sys
import tempfile
from pathlib import Path, PurePosixPath


MAX_BYTES = 128 << 20
HEX = re.compile('[0-9a-f]{64}')
ACCEPT_SCHEMA = ('accept/v1', 'accept/v2')
COMPARE_STATUS = {'byte_identical': '字节一致', 'different': '字节不同', 'baseline_mismatch': '基准不符',
                  'not_comparable': '无法比较', 'error': '出错'}
GATE = {'passed': '通过', 'failed': '未通过'}
CONTAINER_FIELDS = ('mode', 'external_attr', 'timestamp', 'compression')
# ELF aspects and the member fields compare_wheels.py records for each of them.
ELF_FIELDS = {'text': ('text_sha256',), 'exported': ('exported',), 'needed': ('needed',),
              'search': ('runpath', 'rpath'), 'signature': ('codesign_sha256', 'codesign_neutral_sha256')}
LAYERS = (('container', '容器'), ('record', 'RECORD'), ('metadata', '元数据'), ('text', 'ELF .text'),
          ('exported', 'ELF 导出符号'), ('needed', 'ELF 依赖'), ('search', 'ELF 搜索路径'), ('signature', '签名'))
SAME, DIFF, NA, UNKNOWN = '一致', '不一致', '不适用', '无法判断'
HOME = re.compile(r'''(?<![\w.-])/(?:home|Users)/[^/\s"'\\]+|(?<![\w.-])/root(?=/|$)''')
READ_TIMEOUT = re.compile(r'read operation timed out', re.IGNORECASE)
TIMEOUT = re.compile(r'timed?\s?out|timeout', re.IGNORECASE)


class InputError(Exception):
    """A missing or malformed input; the message names the file and the problem."""


def read_json(path, kind):
    if not path.exists():
        raise InputError(f'{kind} file not found: {path}')
    if path.is_symlink() or not path.is_file():
        raise InputError(f'{kind} file is not a regular file: {path}')
    with path.open('rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise InputError(f'{kind} file exceeds {MAX_BYTES >> 20} MiB: {path}')

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'duplicate JSON key {key!r}')
            result[key] = value
        return result

    def constant(name):
        raise ValueError(f'invalid JSON constant {name}')

    try:
        doc = json.loads(raw.decode('utf-8'), object_pairs_hook=unique, parse_constant=constant)
    except (UnicodeDecodeError, ValueError) as exc:
        raise InputError(f'{kind} file is not valid JSON: {path}: {exc}') from None
    if not isinstance(doc, dict):
        raise InputError(f'{kind} file must contain one JSON object: {path}')
    return doc, hashlib.sha256(raw).hexdigest(), len(raw)


def expect(condition, source, message):
    if not condition:
        raise InputError(f'{source}: {message}')


def digest(value, source, where):
    expect(isinstance(value, str) and HEX.fullmatch(value), source, f'{where} is not a SHA-256 digest')
    return value


def identity(doc):
    """Recipe name and version, from whichever field the report shape provides."""
    for holder in (doc.get('port'), doc.get('summary')):
        if (isinstance(holder, dict) and isinstance(holder.get('name'), str) and holder['name']
                and isinstance(holder.get('version'), str) and holder['version']):
            return holder['name'], holder['version']
    recipe = doc.get('recipe')
    if isinstance(recipe, str) and len(PurePosixPath(recipe).parts) >= 2:
        return PurePosixPath(recipe).parts[-2:]
    for item in doc.get('rounds') or []:
        summary = item.get('local_summary') if isinstance(item, dict) else None
        if isinstance(summary, dict) and isinstance(summary.get('name'), str) and isinstance(summary.get('version'), str):
            return summary['name'], summary['version']
    return None, None


def accept_row(doc, source):
    expect(doc.get('schema') in ACCEPT_SCHEMA, source,
           f'unsupported schema {doc.get("schema")!r}; expected one of {", ".join(ACCEPT_SCHEMA)}')
    expect(isinstance(doc.get('status'), str), source, 'status must be a string')
    rounds = doc.get('rounds')
    expect(isinstance(rounds, list), source, 'rounds must be a list')
    pre, post, raws, hashes = [], [], [], []
    for item in rounds:
        expect(isinstance(item, dict) and isinstance(item.get('round'), str) and isinstance(item.get('status'), str),
               source, 'every round must be an object with string "round" and "status"')
        artifacts = item.get('artifacts')
        expect(artifacts is None or isinstance(artifacts, dict), source, f'{item["round"]}: artifacts must be an object')
        row = {'round': item['round'], 'status': item['status']}
        for field, column in (('wheel', pre), ('self_signed_wheel', post)):
            value = None
            if artifacts and field in artifacts:
                record = artifacts[field]
                expect(isinstance(record, dict), source, f'{item["round"]}: artifacts.{field} must be an object')
                value = digest(record.get('sha256'), source, f'{item["round"]}: artifacts.{field}.sha256')
                column.append(value)
            row[field] = value or '—'
        raw = item.get('raw_wheel')
        if raw is not None:
            expect(isinstance(raw, dict), source, f'{item["round"]}: raw_wheel must be an object')
            raw = digest(raw.get('sha256'), source, f'{item["round"]}: raw_wheel.sha256')
            raws.append(raw)
        row['raw'] = raw or '—'
        if item['status'] == 'failed' and isinstance(item.get('failure'), str):
            row['failure'] = item['failure']
        hashes.append(row)
    name, version = identity(doc)
    environment = doc.get('environment')
    interpreter = environment.get('interpreter') if isinstance(environment, dict) else None
    python = interpreter.get('python') if isinstance(interpreter, dict) else None
    expect(python is None or isinstance(python, str), source, 'environment.interpreter.python must be a string')
    requested = doc.get('rounds_requested')
    if isinstance(requested, int) and not isinstance(requested, bool) and requested != len(rounds):
        count = f'{len(rounds)}（要求 {requested}）'
    else:
        count = str(len(rounds))
    failure = doc.get('failure')
    if not (isinstance(failure, str) and failure):
        failure = next((r['failure'] for r in hashes if 'failure' in r), None)
    if pre or post:
        cause = None
    elif doc['status'] == 'passed':
        cause = '门禁通过，但没有记录任何 wheel'
    else:
        # Classified from the recorded failure text only; the tool does not decide why a build failed.
        kind = ('环境原因：网络读超时' if READ_TIMEOUT.search(failure or '') else
                '超时' if TIMEOUT.search(failure or '') else '失败')
        cause = kind + '，构建未开始产出'
    overall = doc.get('summary')
    completed = overall.get('rounds_completed') if isinstance(overall, dict) else None
    return {'name': name, 'version': version, 'count': count, 'python': python,
            'pre': consistency(pre), 'post': consistency(post), 'raw': consistency(raws), 'produced': bool(pre or post),
            'gate': GATE.get(doc['status'], f'未知（{doc["status"]}）'),
            'failure': failure or ('未记录' if doc['status'] != 'passed' else None), 'out': doc.get('out'),
            'cause': cause, 'hashes': hashes,
            'completed': completed if isinstance(completed, int) and not isinstance(completed, bool) else None}


def completed_nothing(row):
    """A gate record that finished no round has nothing to compare: it is named in the remarks, not tabulated."""
    return not row['produced'] and (row['completed'] == 0 or (row['completed'] is None and not row['hashes']))


def consistency(values):
    if not values:
        return UNKNOWN
    return SAME if len(values) > 1 and len(set(values)) == 1 else (DIFF if len(set(values)) > 1 else UNKNOWN)


def members(doc, source, key):
    value = doc.get(key)
    expect(isinstance(value, dict) and all(isinstance(name, str) and isinstance(entry, dict)
                                           for name, entry in value.items()), source, f'{key} must map member names to objects')
    return value


def names(items, limit=3):
    items = list(items)
    return ', '.join(items[:limit]) + (f' 等 {len(items)} 个' if len(items) > limit else '')


def short(value):
    if isinstance(value, list):
        return '+'.join(str(item) for item in value) or '（空）'
    if isinstance(value, str) and HEX.fullmatch(value):
        return value[:8] + '…'
    return repr(value)


def elf_layer(left, right, changed, moved, elves, fields, extra=None):
    """One ELF aspect, judged on the members where both sides record it."""
    if moved:
        return DIFF, 'ELF 成员仅在一方存在：' + names(moved)
    differing = [name for name in elves if any(field in changed.get(name, {}) for field in fields)]
    if differing:
        text = []
        for name in differing:
            parts = []
            for field in fields:
                if field in changed[name]:
                    old, new = changed[name][field]['old'], changed[name][field]['new']
                    label = f'{field}: ' if len(fields) > 1 else ''
                    parts.append(label + ('仅一方记录' if old is None or new is None else f'{short(old)} → {short(new)}'))
            text.append(f'{name}（{", ".join(parts)}）')
        return DIFF, names(text) + ('；' + extra if extra else '')
    comparable = [name for name in elves if name in left and name in right
                  and any(field in left[name] and field in right[name] for field in fields)]
    if comparable:
        return SAME, f'{len(comparable)} 个 ELF 的该字段相同'
    one_sided = [name for name in elves if name in left and name in right
                 and any((field in left[name]) != (field in right[name]) for field in fields)]
    if one_sided:
        return NA, '仅一方记录该字段，无法比较'
    return NA, '对照结果未记录该字段' if elves else 'wheel 中没有 ELF 成员'


def text_sequence_note(report, differing):
    """What compare_wheels.py recorded about the .text instruction sequence of the differing members."""
    parts = []
    for name in differing:
        item = report.get(name)
        if not isinstance(item, dict):
            continue
        member = name.rsplit('/', 1)[-1]
        if item.get('status') == 'same':
            parts.append(f'{member} 的指令序列相同（忽略地址与立即数，各 {item.get("old_instructions")} 条）')
        elif item.get('reason'):
            parts.append(f'{member} 的指令序列未能比较：{item["reason"]}')
        else:
            parts.append(f'{member} 的指令序列不同（{item.get("old_instructions")} 条 → {item.get("new_instructions")} 条）')
    return '；'.join(parts) or None


def layers(doc, source):
    left, right = members(doc, source, 'old_members'), members(doc, source, 'new_members')
    changed = doc.get('changed')
    expect(isinstance(changed, dict), source, 'changed must be an object')
    removed, added = doc.get('removed'), doc.get('added')
    expect(isinstance(removed, list) and isinstance(added, list), source, 'removed and added must be lists')
    expect(isinstance(doc.get('order_changed'), bool) and isinstance(doc.get('byte_identical'), bool), source,
           'order_changed and byte_identical must be booleans')
    for name, fields in changed.items():
        expect(name in left and name in right and isinstance(fields, dict) and all(
            isinstance(change, dict) and {'old', 'new'} <= change.keys() for change in fields.values()), source,
            f'changed[{name!r}] must list old/new values of a common member')
    sequence = doc.get('text_sequence')
    expect(sequence is None or isinstance(sequence, dict), source, 'text_sequence must be an object')
    union = sorted(left.keys() | right.keys())
    legacy = doc.get('baseline_kind') == 'legacy_template'
    result = {}
    # Permissions, timestamps and compression belong to the container layer; every other field is content.
    content = {}
    for name, fields in changed.items():
        remaining = {field: change for field, change in fields.items() if field not in CONTAINER_FIELDS}
        if remaining:
            content[name] = remaining

    notes = []
    if doc['order_changed']:
        notes.append('成员顺序不同')
    if removed:
        notes.append('仅旧件有：' + names(removed))
    if added:
        notes.append('仅新件有：' + names(added))
    attrs = [name for name, fields in changed.items() if CONTAINER_FIELDS & fields.keys()]
    if attrs:
        notes.append('权限、时间戳或压缩方式不同：' + names(attrs))
    if notes:
        result['container'] = DIFF, '；'.join(notes)
    elif doc['byte_identical']:
        result['container'] = SAME, '成员、顺序与属性相同'
    elif content:
        result['container'] = (NA, '成员顺序与集合相同；模板未记录时间戳、权限和压缩参数，无法判断') if legacy else (
            SAME, '成员顺序与属性相同，差异在成员内容')
    elif legacy:
        result['container'] = DIFF, '模板记录的字段全部相同，但整包字节不同；模板未记录时间戳、权限和压缩参数，无法细分'
    else:
        result['container'] = DIFF, '成员记录相同，但整包字节不同：差异在归档注释、扩展字段或头部'

    records = [name for name in union if name.endswith('.dist-info/RECORD')]
    if [name for name in records if name in removed or name in added]:
        result['record'] = DIFF, 'RECORD 仅在一方存在'
    elif [name for name in records if name in content]:
        result['record'] = DIFF, '内容不同' + ('（随其他成员的摘要变化）' if len(content) > 1 else '')
    elif records and all(name in left and name in right for name in records):
        result['record'] = SAME, 'RECORD 内容相同'
    else:
        result['record'] = NA, '未找到 RECORD'

    metadata = [name for name in union if '.dist-info/' in name and name not in records]
    touched = [name for name in metadata if name in content or name in removed or name in added]
    if touched:
        result['metadata'] = DIFF, names(touched)
    elif metadata:
        result['metadata'] = SAME, f'{len(metadata)} 个元数据文件内容相同'
    else:
        result['metadata'] = NA, '没有 .dist-info 元数据成员'

    def is_elf(entry):
        return any(key in entry for key in ('needed', 'text_sha256', 'exported', 'section_sha256', 'text_opcodes_sha256'))

    elves = [name for name in union if name.endswith('.so') or is_elf(left.get(name, {})) or is_elf(right.get(name, {}))]
    moved = [name for name in elves if name in removed or name in added]
    for layer, fields in ELF_FIELDS.items():
        extra = None
        if layer == 'text' and sequence is not None:
            extra = text_sequence_note(sequence, [name for name in elves if 'text_sha256' in changed.get(name, {})])
        result[layer] = elf_layer(left, right, changed, moved, elves, fields, extra)
    return result


def wheel_identity(filename):
    stem = filename[:-4] if filename.endswith('.whl') else ''
    parts = stem.split('-')
    if len(parts) not in (5, 6) or not all(parts):
        return None
    return f'{re.sub(r"[-_.]+", "-", parts[0]).lower()}=={parts[1]}'


def compare_row(doc, source):
    status = doc.get('status')
    expect(status in COMPARE_STATUS, source, f'unsupported compare status {status!r}')
    package = None
    for key in ('new', 'old'):
        value = doc.get(key)
        if isinstance(value, str):
            package = wheel_identity(PurePosixPath(value).name)
        if package:
            break
    package = package or (doc['package'] if isinstance(doc.get('package'), str) and doc['package'] else None)
    if status in ('baseline_mismatch', 'error', 'not_comparable'):
        reason = doc.get('reason') or doc.get('note') if status == 'not_comparable' else doc.get('error')
        expect(isinstance(reason, str) and reason, source, f'{status} report must explain why nothing was compared')
        return {'package': package, 'overall': COMPARE_STATUS[status], 'layers': {key: (NA, '未比较') for key, _ in LAYERS},
                'note': reason}
    result = layers(doc, source)
    differences = '；'.join(f'{label}：{result[key][1]}' for key, label in LAYERS if result[key][0] == DIFF)
    return {'package': package, 'overall': COMPARE_STATUS[status], 'layers': result, 'note': differences or None}


class Redactor:
    """Removes personal directory prefixes, the user name as a path segment and this machine's name."""

    def __init__(self):
        hostnames = {platform.node(), socket.gethostname(), os.uname().nodename}
        self.hosts = [re.compile(r'(?<![\w-])' + re.escape(host) + r'(?![\w-])') for host in hostnames
                      if host and len(host) >= 4]
        try:
            self.user = getpass.getuser()
        except Exception:
            self.user = ''

    def text(self, value):
        text = HOME.sub('~', str(value))
        if len(self.user) >= 3:
            text = text.replace('/' + self.user, '/<用户名>')
        for host in self.hosts:
            text = host.sub('<主机名>', text)
        return text

    def leaks(self, text):
        home = os.path.expanduser('~')
        return (home not in ('/', '') and home in text) or any(host.search(text) for host in self.hosts)


def cell(value, redactor, limit=1200):
    text = redactor.text(value)
    if len(text) > limit:
        text = text[:limit - 1] + '…'
    return text.replace('|', '\\|').replace('\r', ' ').replace('\n', ' ')


def table(headers, rows, redactor):
    lines = ['| ' + ' | '.join(headers) + ' |', '|' + ' --- |' * len(headers)]
    lines.extend('| ' + ' | '.join(cell(value, redactor) for value in row) + ' |' for row in rows)
    return lines


def run_labels(paths):
    """Gate run each accept.json came from: its directory relative to the common ancestor of all accept files."""
    given = [Path(path) for path in paths]
    normalized = [Path(os.path.normpath(path)) for path in given]
    try:
        common = Path(os.path.commonpath(normalized))
    except ValueError:  # mixed absolute and relative spellings have no common ancestor
        common = None
    labels = {}
    for path, item in zip(given, normalized):
        relative = None
        if common is not None:
            try:
                relative = item.parent.relative_to(common)
            except ValueError:
                pass
        labels[path] = str(relative) if relative is not None and str(relative) != '.' else item.parent.name
    return labels


def recipe_label(row):
    return f'{row["name"]}=={row["version"]}' if row['name'] and row['version'] else '未知'


def run_directory(row):
    """The gate run a record belongs to: the first directory of its location below the common ancestor."""
    return Path(row['run']).parts[0]


def summary(pairs):
    """One column of the cross-run table: verdict, then each distinct digest with its rounds and gate runs.

    pairs: (digest, run directory) of every produced round. A digest difference inside one run directory is
    reported as such, not hidden behind the label for differences between run directories.
    """
    if not pairs:
        return '—'
    digests = list(dict.fromkeys(value for value, _ in pairs))
    runs = list(dict.fromkeys(run for _, run in pairs))
    listed = '、'.join(f'{digest[:8]}… × {sum(value == digest for value, _ in pairs)}'
                      f'（{"、".join(dict.fromkeys(run for value, run in pairs if value == digest))}）'
                      for digest in digests)
    verdict = consistency([value for value, _ in pairs])
    if verdict == SAME:
        return f'一致：{listed}'
    if verdict == UNKNOWN:
        return f'无法判断：{listed}'
    # Differing digests inside one run directory exist whenever there is no difference between run directories.
    if any(len({value for value, run in pairs if run == owner}) > 1 for owner in runs):
        return f'不一致（同一运行目录内也有差异）：{listed}'
    return f'不一致（不同运行目录）：{listed}'


def cross_run(records, redactor):
    """Per recipe with more than one gate record that produced wheels, compare every produced round of every record."""
    by_label = dict(records)
    groups = {}
    for label, row in records:
        # A record without a recipe identity cannot be grouped with others; it stands alone.
        key = (row['name'], row['version']) if row['name'] and row['version'] else (None, label)
        groups.setdefault(key, []).append(label)
    lines = ['', '## 跨门禁运行', '',
             '同一配方有两个及以上产出 wheel 的门禁记录时，把这些记录的各轮摘要放在一起比较：全部相同才算一致。'
             '只有一轮留下摘要时写“无法判断”。未产出 wheel 的轮次不计入轮数。各轮摘要见上一节；'
             '记录后括号内是记录所在目录，摘要后括号内是运行目录（记录所在目录的第一级），编号对应“证据来源”表。', '']
    rows, single = [], []
    for (name, version), labels in groups.items():
        if len(labels) < 2:
            single.append(recipe_label({'name': name, 'version': version}))
            continue
        produced = [(item, run_directory(by_label[label])) for label in labels for item in by_label[label]['hashes']
                    if item['wheel'] != '—' or item['self_signed_wheel'] != '—']
        listed = '、'.join(f'{label}（{by_label[label]["run"]}）' for label in labels)
        rows.append([recipe_label({'name': name, 'version': version}), listed, str(len(produced)),
                     *(summary([(item[key], run) for item, run in produced if item[key] != '—'])
                       for key in ('wheel', 'self_signed_wheel', 'raw'))])
    if rows:
        lines += table(['配方', '门禁记录', '产出轮数', '签名前 wheel', '签名后 wheel', '后端原件（dist-raw）'], rows, redactor)
        lines += ['', '不同运行目录之间的摘要差异可能来自构建规则或环境变更，需结合各运行的代码版本判断；'
                        '同一运行目录内各轮摘要一致表示该次运行可复现。']
    else:
        lines.append('没有配方有两个及以上产出 wheel 的门禁记录，本节没有可比较的行。')
    single = list(dict.fromkeys(single))
    if single:
        lines += ['', '只有一个产出 wheel 的门禁记录、未做跨运行比较的配方：' + '、'.join(single) + '。']
    return lines


def remarks(notes, skipped, redactor):
    """Operator notes given on the command line, then the gate records that completed no round."""
    if not notes and not skipped:
        return []
    lines = ['', '## 备注', '']
    if notes:
        lines += ['以下备注由运行本工具时提供，不是从证据文件推导的：', '']
        lines += [f'- {cell(note, redactor)}' for note in notes]
    if skipped:
        named = []
        for label, row in skipped:
            reason = f'：{cell(row["failure"], redactor)}' if row['failure'] else ''
            named.append(f'{label}（{row["run"]}，{row["gate"]}{reason}）')
        lines += ['', '未列入各表的门禁记录（没有完成任何轮次，不参与任何比较）：' + '；'.join(named) + '。']
    return lines


def render(sources, accepts, compares, now, notes=(), skipped=()):
    """sources: (label, kind, path, sha256, size); accepts and compares: (label, row); skipped: accept rows left out."""
    redactor = Redactor()
    lines = ['# 哈希一致性报告', '',
             f'生成时间：{now.strftime("%Y-%m-%d %H:%M:%S %z")}。本报告由 `consistency_report.py` 根据下表证据文件机械生成，'
             '未重新构建、签名或比较任何 wheel。门禁结论取自各 `accept.json` 的 `status`，是本地、非正式记录，不是发布记录。', '',
             '## 证据来源', '']
    lines += table(['编号', '类型', '路径', 'SHA-256', '字节数'], sources, redactor)
    produced = [(label, row) for label, row in accepts if row['produced']]
    barren = [(label, row) for label, row in accepts if not row['produced']]
    lines += ['', '## 各配方多轮一致性', '',
              '每个产出 wheel 的门禁记录一行，同一配方的多份记录各占一行。“运行”是证据文件所在目录相对于全部 `accept.json` '
              '公共上级目录的路径，用来区分门禁运行。“无法判断”表示有产物的轮数不足两轮，不能据此认定一致或不一致。'
              '没有产出任何 wheel 的门禁记录列在下一节，不计入本表；没有完成任何轮次的门禁记录不列入各表，只在文末“备注”中列出。', '']
    rows = [[recipe_label(row), label, row['run'], row['count'], row['python'] or '未知', row['pre'], row['post'], row['gate'],
             row['failure'] or '—',
             row['out'] if isinstance(row['out'], str) and row['out'] else '未记录'] for label, row in produced]
    lines += table(['配方', '证据', '运行', '轮数', '解释器', '签名前各轮 SHA-256', '签名后各轮 SHA-256', '门禁结论', '失败原因',
                    '证据目录'], rows, redactor)
    if barren:
        lines += ['', '### 未产出构建的门禁记录', '',
                  '这些门禁记录没有任何一轮留下 wheel 摘要，不参与一致性判定，也不参与跨门禁运行比较。“轮数”是记录的轮次数，含未产出的轮。'
                  '“说明”一列按失败原因的文本分类：含 “read operation timed out” 记为环境原因（网络读超时），含其他超时字样记为超时，'
                  '其余记为失败；工具不判断失败的真正原因。', '']
        rows = [[recipe_label(row), label, row['run'], row['count'], row['gate'], row['failure'] or '—', row['cause']]
                for label, row in barren]
        lines += table(['配方', '证据', '运行', '轮数', '门禁结论', '失败原因', '说明'], rows, redactor)
    lines += ['', '## 各轮 SHA-256', '',
              '“后端原件”是 `dist-raw/` 中归一化之前的 wheel；该轮没有记录时写“—”。', '']
    rows = [[recipe_label(row), label, item['round'], item['status'], item['wheel'], item['self_signed_wheel'], item['raw']]
            for label, row in produced for item in row['hashes']]
    lines += table(['配方', '证据', '轮次', '该轮状态', '签名前 wheel', '签名后 wheel', '后端原件（dist-raw）'], rows, redactor)
    lines += cross_run(produced, redactor)
    lines += ['', '## 与对照文件的分层比较', '',
              '每个对照文件来自 `compare_wheels.py --json`。“不适用”表示该文件没有可比较的记录（例如旧模板没有记录这一层），'
              '或 wheel 中没有此类成员。对照结果不代表真机验证。', '']
    rows = [[row['package'] or '未知', label, row['overall'], *(row['layers'][key][0] for key, _ in LAYERS), row['note'] or '—']
            for label, row in compares]
    lines += table(['包', '证据', '整包', *(label for _, label in LAYERS), '差异说明'], rows, redactor)
    lines += remarks(notes, skipped, redactor)
    lines.append('')
    return '\n'.join(lines), redactor


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--accept', type=Path, action='append', nargs='+', required=True, metavar='ACCEPT_JSON',
                        help='accept.json written by tools/accept.py; repeat the option or list several files')
    parser.add_argument('--compare', type=Path, action='append', nargs='*', default=[], metavar='COMPARE_JSON',
                        help='stdout of compare_wheels.py --json saved to a file')
    parser.add_argument('--out', type=Path, required=True, help='Markdown report path')
    parser.add_argument('--note', action='append', default=[], metavar='TEXT',
                        help='remark rendered at the end of the report; repeat the option for several remarks')
    args = parser.parse_args(argv)
    try:
        target = args.out
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise InputError(f'--out must be a new or regular file: {target}')
        sources, accepts, compares, skipped = [], [], [], []
        runs = run_labels(path for group in args.accept for path in group)
        for bucket, kind, rows, loader in ((args.accept, 'accept', accepts, accept_row),
                                           (args.compare, 'compare', compares, compare_row)):
            for index, path in enumerate((path for group in bucket or [] for path in group), 1):
                label = ('A' if kind == 'accept' else 'C') + str(index)
                if path.absolute() == target.absolute():
                    raise InputError(f'--out would overwrite an input: {path}')
                try:
                    doc, sha, size = read_json(path, kind)
                    row = loader(doc, label)
                except InputError as exc:
                    raise InputError(str(exc).replace(f'{label}: ', f'{label} ({path}): ', 1)) from None
                if kind == 'accept':
                    row['run'] = runs[path]
                sources.append((label, kind, str(path), sha, size))
                if kind == 'accept' and completed_nothing(row):
                    skipped.append((label, row))
                else:
                    rows.append((label, row))
        text, redactor = render(sources, accepts, compares, datetime.now().astimezone(), args.note, skipped)
        if redactor.leaks(text):
            raise InputError('the report would still contain a personal path or machine name; nothing written')
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=target.parent, prefix='.consistency-', delete=False) as stream:
            stream.write(text)
            temporary = stream.name
        os.replace(temporary, target)
        mask = os.umask(0)  # the temporary file is private; publish the report with ordinary permissions
        os.umask(mask)
        os.chmod(target, 0o666 & ~mask)
    except InputError as exc:
        print(f'consistency_report: {exc}', file=sys.stderr)
        return 2
    except OSError as exc:
        print(f'consistency_report: cannot write the report: {exc}', file=sys.stderr)
        return 2
    passed = sum(row['gate'] == GATE['passed'] for _, row in accepts)
    left_out = f', {len(skipped)} completed no round' if skipped else ''
    print(f'report written: {target} ({len(accepts) + len(skipped)} accept record(s), {passed} passed{left_out}; '
          f'{len(compares)} comparison file(s))')
    return 0


if __name__ == '__main__':
    sys.exit(main())
