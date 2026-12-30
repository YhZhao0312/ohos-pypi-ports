"""Statically preview a legacy GitCode Python recipe in a new staging directory."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit


DEFAULT_REPO = Path(__file__).resolve().parents[2] / 'ohos-pypi-port'
MANIFEST = 'build/manifest.yaml'
SCRIPT = 'build/build.sh'
SHA = r'[0-9a-f]{64}'
NAME = r'[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?'
BACKENDS = {'setuptools', 'meson-python', 'scikit-build-core', 'maturin', 'cffi', 'hatchling'}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_file(root, relative, limit):
    path = root / relative
    if path.resolve() != path or not path.is_file():
        raise ValueError(f'expected a regular file without symlinks: {relative}')
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f'file too large: {relative}')
    return data


def load_manifest(data, review):
    try:
        import yaml
    except ImportError as exc:
        raise ValueError('PyYAML 6 is required; use an isolated interpreter with PyYAML installed') from exc

    class RestrictedLoader(yaml.SafeLoader):
        depth = 0
        count = 0

        def compose_node(self, parent, index):
            event = self.peek_event()
            if event.anchor or getattr(event, 'tag', None) or isinstance(event, yaml.AliasEvent):
                raise ValueError('YAML tags, anchors and aliases are not supported')
            self.depth += 1
            self.count += 1
            if self.depth > 40 or self.count > 30000:
                raise ValueError('YAML nesting or node limit exceeded')
            node = super().compose_node(parent, index)
            self.depth -= 1
            return node

    # Compose only: never invoke YAML constructors. Preserve version and digest spellings.
    def unpack(node, path):
        if isinstance(node, yaml.ScalarNode):
            return None if node.tag.endswith(':null') else node.value
        if isinstance(node, yaml.SequenceNode):
            return [unpack(item, f'{path}[{i}]') for i, item in enumerate(node.value)]
        result, lines = {}, {}
        for key, value in node.value:
            if not isinstance(key, yaml.ScalarNode) or key.value == '<<':
                raise ValueError('expected simple YAML keys without merges')
            field = key.value
            line = key.start_mark.line + 1
            if field in lines:
                review('duplicate', path + field, f'YAML 第 {lines[field]}、{line} 行重复，未选用任一值', True)
                result.pop(field, None)
            else:
                lines[field] = line
                result[field] = unpack(value, path + field + '.')
        return result

    try:
        root = yaml.compose(data.decode('utf-8'), Loader=RestrictedLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f'invalid manifest YAML: {exc}') from exc
    if not isinstance(root, yaml.MappingNode):
        raise ValueError('manifest must contain one YAML mapping')
    return unpack(root, '')


def get(mapping, path):
    for key in path.split('.'):
        if not isinstance(mapping, dict):
            return None
        mapping = mapping.get(key)
    return mapping


def scan_script(data, review):
    # Only standalone literal assignments; even text in heredocs is just evidence.
    fields = {'PACKAGE', 'pkgname', 'VERSION', 'pkgver', 'SOURCE_KIND', 'SOURCE_URL', 'source',
              'SOURCE_SHA256', 'EXPECTED_WHEEL', 'EXPECTED_WHEEL_SHA256', 'buildsystem',
              'PATCHES', 'makedepends', 'SOURCE_COMMIT', 'SOURCE_FALLBACK_URL'}
    values, resources = {}, []
    for number, line in enumerate(data.decode('utf-8').split('\n'), 1):
        # Lowercase recipe fields are flush left; embedded Python also uses local `source`.
        match = re.match(r'^(?:export\s+)?(\w+)=(.*)$', line)
        if match and match[1] in fields:
            key, raw = match[1], match[2].strip()
            literal = re.fullmatch(r'''(['"]?)([a-zA-Z0-9_./:+%@=,!~-]*)\1''', raw)
            if key in ('PATCHES', 'makedepends') and re.fullmatch(r'\([\w./+ -]*\)', raw):
                value = raw[1:-1].split()
            elif literal:
                value = literal[2]
            else:
                review('dynamic', key, f'脚本第 {number} 行非简单字面量，未解析')
                value = None
            values.setdefault(key, []).append({'line': number, 'value': value})
        if re.search(r'\bsources/[\w.-]|https?://\S+\.(?:zip|tar\.gz|tar\.xz|tgz)\b', line):
            if not re.match(r'^(?:source|SOURCE_URL)=', line):
                resources.append({'line': number, 'excerpt': line.strip()[:1000]})
    if resources:
        review('resources', SCRIPT, '检查脚本中额外下载、缓存、覆盖及测试输入，逐项核对来源和摘要')
    return values, resources


def collect_patches(root, declared, review):
    folder = root / 'patches'
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise ValueError('patches must be a real directory')
    available = set()
    if folder.exists():
        for path in folder.rglob('*'):
            if path.is_symlink():
                raise ValueError('symlink under patches/')
            if not path.is_dir():
                available.add(path.relative_to(root).as_posix())
    if not isinstance(declared, list) or not all(isinstance(item, str) for item in declared):
        review('missing', 'patches_applied', '缺少可信补丁顺序，不推断应用清单', True)
        declared = None
    files, mapping = {}, []
    total = 0
    for old in declared or []:
        if old not in available or not re.fullmatch(r'patches/(?:[\w.-]+/)*[A-Za-z0-9_.-]+\.(?:patch|diff)', old):
            review('patch', 'patches_applied', f'文件缺失、重复或路径不安全：{old}', True)
            continue
        available.remove(old)
        data = read_file(root, old, 8 << 20)
        total += len(data)
        if total > 32 << 20:
            raise ValueError('total patch size exceeds 32 MiB')
        stem = re.sub(r'^\d+-', '', Path(old).stem).lstrip('._-')
        if not data or not stem:
            review('patch', old, '补丁为空或名称不可用', True)
            continue
        new = f'patches/{len(mapping) + 1:04d}-{stem}.patch'
        files[new] = data
        mapping.append({'legacy': old, 'file': new, 'sha256': digest(data)})
    for old in sorted(available):
        review('unlisted', old, '目录中存在但清单未声明，未复制')
    if mapping:
        review('metadata', 'patches', '核对顺序、-p1 适用性；逐个补 origin、forwarded、applied_upstream、bug、description')
    return files, mapping


def preview(root, flat):
    issues = []

    def review(code, field, message, blocking=False):
        issues.append({'code': code, 'field': field, 'message': message, 'blocking': blocking})

    manifest, script = (('build_manifest.yaml', 'build_build.sh') if flat else (MANIFEST, SCRIPT))
    raw = read_file(root, manifest, 4 << 20)
    doc = load_manifest(raw, review)
    inputs = {manifest: digest(raw)}
    if (root / script).exists() or (root / script).is_symlink():
        body = read_file(root, script, 16 << 20)
        inputs[script] = digest(body)
        expected = get(doc, 'replay.build_sh_sha256')
        if expected and expected != inputs[script]:
            review('conflict', 'replay.build_sh_sha256', '与实际 build.sh 摘要不符', True)
        script_values, resources = scan_script(body, review)
    else:
        script_values, resources = {}, []
        review('missing', script, '缺少构建脚本，无法交叉比对', True)

    def checked(field, *keys, aliases=(), required=True):
        value = get(doc, field)
        if value is None or value == '':
            if required:
                review('missing', field, '清单缺项，未从脚本反推', True)
            return None
        comparisons = [(alias, get(doc, alias)) for alias in aliases if get(doc, alias) is not None]
        for key in keys:
            for item in script_values.get(key, []):
                comparisons.append((f"{key}:{item['line']}", item['value']))
        inconsistent = False
        for where, other in comparisons:
            if other != value:
                review('conflict', field, f'{str(value)[:240]} 与 {where} 的 {str(other)[:240]} 不一致', True)
                inconsistent = True
        return None if inconsistent else value

    port = {'schema_version': 1, 'kind': 'port', 'ecosystem': {'name': 'python'}}
    name = checked('software', 'PACKAGE', 'pkgname', aliases=('name',))
    version = checked('version', 'VERSION', 'pkgver')
    if isinstance(name, str) and re.fullmatch(NAME, name):
        port['name'] = re.sub(r'[-_.]+', '-', name.lower())
    elif name is not None:
        review('invalid', 'software', '包名格式异常', True)
    if isinstance(version, str) and re.fullmatch(r'[0-9][A-Za-z0-9_.+!-]*', version):
        port['version'] = version
    elif version is not None:
        review('invalid', 'version', '版本格式异常', True)
    backend = checked('build.system', 'buildsystem')
    if isinstance(backend, str) and backend in BACKENDS:
        port['ecosystem']['backend'] = backend
    elif backend is not None:
        review('unsupported', 'build.system', f'需人工确定后端：{backend}', True)

    kind = checked('source.kind', 'SOURCE_KIND', aliases=('source.type',))
    url = checked('source.url', 'SOURCE_URL', 'source')
    sha = checked('source.sha256', 'SOURCE_SHA256')
    if kind != 'sdist':
        review('unsupported', 'source.kind', f'仅自动映射 sdist，未转换 {kind!r}，禁止猜测来源类型', True)
    elif not (isinstance(url, str) and re.fullmatch(r'https://[^\s]+', url) and urlsplit(url).hostname
              and not urlsplit(url).username and isinstance(sha, str) and re.fullmatch(SHA, sha)):
        review('invalid', 'source', '需一致的 HTTPS 地址和 64 位小写 SHA256；未填写 source', True)
    else:
        port['source'] = {'type': kind, 'url': url, 'sha256': sha}
        review('verify', 'source', '保留旧镜像与声明摘要，未下载；核对上游发布和实际内容')
    for key in ('source.commit', 'source.archive_repo_path', 'source.archive_repo_file', 'source.overlays',
                'source.overlay_member_appends', 'source.submodules', 'replay.cargo_source',
                'replay.native_deps.entries', 'replay.native_deps.snapshots', 'build.configure_options'):
        if get(doc, key):
            review('complex', key, '存在额外输入或构建条件，需人工拆解，不自动生成构建操作')
    for key in ('SOURCE_COMMIT', 'SOURCE_FALLBACK_URL'):
        if any(item['value'] for item in script_values.get(key, [])):
            review('complex', key, '脚本存在额外来源声明')

    def artifact(field, fallback, key):
        primary = 'replay.expected_artifact.' + field
        return checked(primary if get(doc, primary) else fallback, key, aliases=(fallback,), required=False)

    wheel = artifact('wheel_filename', 'wheel.filename', 'EXPECTED_WHEEL')
    artifact('sha256', 'wheel.sha256', 'EXPECTED_WHEEL_SHA256')
    tag = re.fullmatch(r'([\w.]+)-([^-]+)-(cp\d+)-(cp\d+|abi3)-(ohos_aarch64)\.whl',
                       wheel if isinstance(wheel, str) else '')
    if (tag and tag[1].replace('_', '-').lower() == port.get('name') and tag[2] == port.get('version')
            and tag[4] in (tag[3], 'abi3')):
        port['platform_tag'] = tag[5]
        port['ecosystem']['abi'] = 'abi3' if tag[4] == 'abi3' else 'cp'
    else:
        review('wheel', 'platform_tag', '缺少一致的历史 Wheel 身份和 ABI，需人工核实')

    dependencies = get(doc, 'build.dependencies')
    replay = get(doc, 'replay.deps.build')
    if isinstance(replay, list) and [get(d, 'name') for d in replay] != dependencies:
        review('conflict', 'build.dependencies', '与 replay.deps.build 不一致，未选择依赖清单', True)
    elif isinstance(dependencies, list) and all(isinstance(d, str) and re.fullmatch(NAME, d) for d in dependencies):
        port['requirements'] = {'build': dependencies}
    else:
        review('missing', 'requirements.build', '缺失或包含复杂依赖声明，未自动映射')
    for item in script_values.get('makedepends', []):
        if item['value'] != get(doc, 'build.makedepends'):
            review('difference', 'build.makedepends', f"脚本第 {item['line']} 行与清单不同，未合并")
    review('dependencies', 'requirements', '区分重放工具和实际构建依赖，核对版本并补充 host、run；不推断空列表')
    declared = checked('patches_applied', 'PATCHES')
    files, patches = collect_patches(root, declared, review)
    if isinstance(declared, list) and len(declared) == len(patches):
        port['patches'] = [{'file': p['file'], 'sha256': p['sha256']} for p in patches]
    for field in ('test.commands', 'provides', 'requires_runtime', 'release_date'):
        review('missing', field, '需从上游或实际测试补充证据，不从历史构建状态推断')
    review('provenance', 'migration', '确认仓库所有者、固定提交和迁移日期；build_date 不是发布日期或迁移日期')
    review('manual', script, '仅检查文本线索；人工审查嵌入代码、环境、依赖、资源和测试差异，未执行或验证')
    evidence = {key: get(doc, key) for key in ('software', 'version', 'repository_name', 'status', 'source',
                'build.system', 'build.makedepends', 'build.dependencies', 'replay.deps.build', 'replay.build_sh_sha256',
                'wheel', 'replay.expected_artifact', 'replay.generation_warnings', 'patches_applied')}
    report = {'status': 'blocked' if any(i['blocking'] for i in issues) else 'needs_review',
              'validated': False, 'inputs_sha256': inputs, 'legacy': evidence, 'script_literals': script_values,
              'resource_hints': resources, 'patches': patches, 'review': issues}
    for filename, content in [('port.json', port), ('review.json', report)]:
        files[filename] = (json.dumps(content, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode()
    return files, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=DEFAULT_REPO,
                        help='target recipe repository (default: sibling ohos-pypi-port)')
    parser.add_argument('legacy', type=Path, help='local legacy repository root')
    parser.add_argument('--out', type=Path, required=True, help='new staging directory outside archives and input')
    parser.add_argument('--flat', action='store_true', help='PR snapshot: build_manifest.yaml and build_build.sh')
    args = parser.parse_args()
    try:
        root = args.legacy.resolve(strict=True)
        out = args.out.resolve()
        if not root.is_dir() or (root / 'build').is_symlink():
            raise ValueError('expected a legacy directory with no build symlink')
        if (args.out.is_symlink() or out.exists() or out.is_relative_to(root)
                or out.is_relative_to((args.repo / 'archives').resolve())):
            raise ValueError('--out must be new and outside archives/ and the legacy input')
        files, report = preview(root, args.flat)
        out.mkdir(parents=True, mode=0o700)
        for filename, data in files.items():
            path = out / filename
            path.parent.mkdir(exist_ok=True)
            with path.open('xb') as stream:
                stream.write(data)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    print(f"{report['status']}: {out / 'review.json'} ({len(report['review'])} items; not validated)")
    return int(report['status'] == 'blocked')


if __name__ == '__main__':
    sys.exit(main())
