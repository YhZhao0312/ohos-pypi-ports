"""Execute a resolved pilot plan. Local results are not CI or release records."""
from importlib import util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from backends.compat import verify_compat
from backends.custom import build_custom
from backends.pep517 import build_wheel, check_backend, check_requirements, config_args
from common.audit import audit
from common.resources import fetch, prepare_inputs, relative, unpack, validate_config, verify
from common.target_link import check_link, check_wheel, target_link
from .context import BuildContext, checked_env, require_tools


ROOT = Path(__file__).resolve().parents[2]
_HOST_TOOLS = {
    'meson-python': ('meson', 'ninja'),
    'scikit-build-core': ('cmake',),
    'maturin': ('maturin', 'cargo', 'rustc'),
}


def check_support(plan):
    """Reject unsupported requests during preview as well as before fetching inputs."""
    port, mode = plan['port'], plan['mode']
    if mode not in ('host', 'cross', 'native'):
        raise ValueError(f'unsupported build mode: {mode}')
    if plan['self_sign'] and mode == 'host':
        raise ValueError('--self-sign requires a cross or native build')
    if not re.fullmatch('[a-z0-9]+(?:-[a-z0-9]+)*', port['name']):
        raise ValueError('invalid distribution name')
    config = plan['build_config']
    validate_config(config)
    test = port['test']
    for key in ('script', 'requires', 'known_failures'):
        if test.get(key):
            raise ValueError(f'test.{key} is not supported')
    timeout = test.get('timeout_sec', 600)
    if type(timeout) is not int or timeout <= 0:
        raise ValueError('invalid test.timeout_sec')
    checked_env(test.get('env', {}))
    if mode in ('host', 'native') and not plan['commands']:
        raise ValueError(f'no applicable {mode} test commands')
    for command in plan['commands']:
        if not re.fullmatch(r'python tests/(?:[\w-]+/)*[\w.-]+\.py', command):
            raise ValueError(f'unsupported test command; expected python tests/<file>.py: {command}')

    ecosystem = port['ecosystem']
    if plan['kind'] == 'compat':
        if mode != 'host' or ecosystem != {'name': 'python', 'install': 'wheel'}:
            raise ValueError('compat supports host-only Python wheel verification')
        if config or plan['patches'] or plan['env'] or test.get('env'):
            raise ValueError('compat does not support build configuration, patches or environment overrides')
        artifacts = port['source']['artifacts']
        if len(artifacts) != 1 or not artifacts[0]['filename'].endswith('-py3-none-any.whl'):
            raise ValueError('compat requires one py3-none-any wheel')
        return
    if plan['kind'] != 'port' or ecosystem.get('name') != 'python':
        raise ValueError('expected a Python port or compat recipe')
    if port.get('blockers') or port['requirements'].get('host'):
        raise ValueError('blockers and Conan host requirements are not supported')
    if port['source'].get('type') != 'sdist':
        raise ValueError('only sdist sources are supported')
    if port.get('retag_from') or port['platform_tag'] != 'ohos_aarch64' or ecosystem.get('abi', 'cp') != 'cp':
        raise ValueError('only CPython ohos_aarch64 ports without retagging are supported')
    backend = ecosystem.get('backend')
    if mode == 'native':
        from .native import preflight, recipe_env
        if backend != 'setuptools' or any(k in ecosystem for k in ('script', 'cross_file', 'config_settings')):
            raise ValueError('native requires a reviewed plain setuptools recipe')
        # The native install test imports provides from the installed wheel, as the host test does.
        provides = port.get('provides')
        if not isinstance(provides, list) or not provides or not all(
                isinstance(name, str) and re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*', name, re.ASCII)
                for name in provides):
            raise ValueError('native verification requires provides to be a non-empty list of valid Python module names')
        # Native recipes may append CFLAGS, CXXFLAGS and CPPFLAGS; the rest of the rules are shared.
        recipe_env(plan['env'])
        plan['native'] = preflight(plan)
        check_requirements(['build', 'setuptools', 'pip'], 'native frontend')
        check_requirements(port['requirements']['build'], 'build')
        check_requirements(port['requirements']['run'], 'run')
        return
    if backend == 'custom':
        if mode != 'host':
            raise ValueError('custom is host-only; cross is not verified')
        if ecosystem.get('script') != 'build/build.py':
            raise ValueError('custom requires ecosystem.script = build/build.py')
        if ecosystem.get('config_settings'):
            raise ValueError('custom does not support PEP 517 config_settings')
    else:
        check_backend(backend, mode)
        if 'script' in ecosystem:
            raise ValueError('ecosystem.script is only supported for custom builds')
        config_args(ecosystem.get('config_settings', {}))
    if 'cross_file' in ecosystem:
        raise ValueError('ecosystem.cross_file is not supported')
    checked_env(plan['env'])
    # Cross plans state their libpython linkage; one without it is an ordinary pilot build.
    # The recipe never owns that linkage in strict link mode.
    link = check_link(plan.get('target_link') or target_link(None, {})) if mode == 'cross' else None
    if link is not None and link['status'] == 'strict' and 'LDFLAGS' in plan['env']:
        raise ValueError('the recipe cannot set LDFLAGS in strict link mode; the executor owns the libpython link flags')
    require_tools(config.get('toolchain', {}).get('requires', []))
    if backend != 'custom':
        check_requirements(['build', backend], 'PEP 517')
        require_tools(_HOST_TOOLS.get(backend, ()))
    # The host interpreter cannot stand in for the target's runtime dependencies.
    check_requirements(port['requirements']['build'], 'build')
    if mode == 'host':
        check_requirements(port['requirements']['run'], 'run')


def _prepare(recipe, plan, work, cache):
    archive = fetch(plan['port']['source'], cache)
    source = unpack(archive, work / 'unpacked')
    (work / 'resources').mkdir()
    prepare_inputs(plan['build_config'], work, source, cache)
    # Apply only selected entries, without renumbering gaps introduced by when.
    # Stay out of the extracted tree so git cannot discover a bundled repository.
    for patch in plan['patches']:
        path = relative(recipe, patch['file'])
        verify(path, patch['sha256'])
        print(f'Patch: {patch["file"]}', flush=True)
        subprocess.run(['git', 'apply', '--no-index', '-p1', f'--directory={source.relative_to(work)}', path],
                       cwd=work, env={'PATH': '/usr/bin:/bin'}, stdin=subprocess.DEVNULL, check=True, timeout=600)
    return source


def _load_sign_tool():
    path = ROOT / 'tools/sign_wheel.py'
    if path.resolve() != path or not path.is_file():
        raise ValueError(f'expected trusted signing tool: {path}')
    spec = util.spec_from_file_location('sign_wheel', path)
    module = util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sign(wheel, work, sdk):
    # The build could have planted a link at the intended output path.
    destination = work / 'dist-signed'
    destination.mkdir()
    tool = _load_sign_tool()
    signer = tool.SdkSigner(sdk)
    try:
        return tool.sign_wheel(wheel, destination, signer)
    finally:
        signer.close()


# Ignore the recipe, current directory and PYTHONPATH during interpreter startup.
# Keep venv dependencies, but never let them stand in for the package under test.
_RUN_TEST = """\
import importlib, runpy, sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root))
for name in sys.argv[3:]:
    module = importlib.import_module(name)
    if not Path(module.__file__).resolve().is_relative_to(root):
        raise ImportError(f'{name} was not imported from {root}')
sys.argv = sys.argv[2:3]
runpy.run_path(sys.argv[0], run_name='__main__')
"""


def _host_tests(ctx, wheel):
    installed = ctx.work / 'installed'
    installed.mkdir()
    ctx.run([sys.executable, '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check', 'install',
             '--no-index', '--no-deps', '--no-cache-dir', '--no-compile', '--target', installed, wheel],
            stage='install')
    port = ctx.plan['port']
    for command in ctx.plan['commands']:
        script = relative(ctx.recipe, command.removeprefix('python '))
        if not script.is_file():
            raise ValueError(f'missing test file: {script}')
        print(f'Test: {command}', flush=True)
        ctx.run([sys.executable, '-I', '-B', '-c', _RUN_TEST, installed, script, *port['provides']],
                stage='test', timeout=port['test'].get('timeout_sec', 600))


def _native_build(ctx, summary):
    from common.reproducible import finalize_native
    from .native import build_setuptools, check_linkage

    plan, work = ctx.plan, ctx.work
    port, sign = plan['port'], plan['self_sign']
    raw = build_setuptools(ctx)
    # The unpacked source root lets finalize_native repair METADATA deterministically; what it
    # reports about the repair (metadata_fix) becomes part of the summary.
    report = {}
    final = finalize_native(raw, port, sign, source=ctx.source, report=report)
    summary.update(report)
    original = work / 'dist' / final.name
    expected = work / ('dist-signed' if sign else 'dist') / final.name
    if final != expected or any(p.resolve() != p or not p.is_file() for p in (original, final)):
        raise ValueError(f'unexpected native wheel output: {final}')

    # audit's third argument selects OHOS ABI checks, not the execution environment.
    summary.update(wheel=str(original.relative_to(work)), audit=audit(original, port, True),
                   patches=[p['file'] for p in plan['patches']], patches_skipped=plan['patches_skipped'],
                   native=plan['native'], self_signed_wheel=None, native_tests=[])
    print(f'{original.name}: {json.dumps(summary["audit"], ensure_ascii=False)}', flush=True)
    print(f'Compiler: {plan["native"]["toolchain"]["clang_version"]}', flush=True)
    if sign:
        summary.update(self_signed_wheel=str(final.relative_to(work)), signed_audit=audit(final, port, True))
        if summary['signed_audit']['sha256'] == summary['audit']['sha256']:
            raise ValueError('native self-sign did not change the wheel')
    summary['target_link'] = check_linkage(plan, original, final)
    selected = summary['signed_audit' if sign else 'audit']
    verify(final, selected['sha256'])
    _host_tests(ctx, final)
    verify(final, selected['sha256'])
    # Native mode has no read-only mount: the test script could have rewritten the unsigned wheel.
    verify(original, summary['audit']['sha256'])
    summary.update(native_tests=list(plan['commands']), tested_wheel=str(final.relative_to(work)),
                   tested_sha256=selected['sha256'], test_status='passed', device_tested=True,
                   signing_status='self-signed' if sign else 'unsigned', status='passed')


def execute(recipe, plan, out, sdk=None, headers=None):
    if plan['mode'] == 'native' and (sdk is not None or headers is not None):
        raise ValueError('native cannot use cross SDK or headers')
    check_support(plan)
    port = plan['port']
    cross = plan['mode'] == 'cross'
    if cross and (sdk is None or headers is None):
        raise ValueError('cross requires SDK and headers')
    cache = out / 'cache'
    cache.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=port['name'] + '-', dir=out))
    print(f'Work: {work}', flush=True)
    summary = {'unofficial': True, 'device_tested': False, 'kind': plan['kind'], 'mode': plan['mode'],
               'name': port['name'], 'version': port['version'], 'runtime': plan['runtime'],
               'source': port['source'], 'host_tests': []}
    if plan['mode'] == 'native':
        from .native import prepare_source
        source = prepare_source(recipe, plan, work, cache)
        _native_build(BuildContext(recipe, work, source, plan, None, None), summary)
        status = 'PASS: native wheel audited, installed and functionally tested on OHOS'
    elif plan['kind'] == 'compat':
        verify_compat(recipe, plan, work, cache)
        summary['host_tests'] = plan['commands']
        status = 'PASS: verified upstream wheel (host only; no wheel built)'
    else:
        link = (plan.get('target_link') or target_link(None, {})) if cross else None
        source = _prepare(recipe, plan, work, cache)
        ctx = BuildContext(recipe, work, source, plan, sdk, headers)
        backend = port['ecosystem']['backend']
        wheel = build_custom(ctx) if backend == 'custom' else build_wheel(ctx)
        summary.update(patches=[p['file'] for p in plan['patches']], patches_skipped=plan['patches_skipped'],
                       wheel=str(wheel.relative_to(work)), audit=audit(wheel, port, cross))
        print(f'{wheel.name}: {json.dumps(summary["audit"], ensure_ascii=False)}', flush=True)
        if link is not None:
            # Before signing: every ELF member must carry the linkage the selected mode allows.
            summary['target_link'] = dict(link, before_sign=check_wheel(wheel, link))
            print(f'Target link: {json.dumps(summary["target_link"]["before_sign"])}', flush=True)
        if cross:
            if plan['self_sign']:
                signed = _sign(wheel, work, sdk)
                summary.update(self_signed_wheel=str(signed.relative_to(work)), signed_audit=audit(signed, port, True))
                if link is not None:
                    # Signing rewrites every ELF; the linkage must survive it unchanged.
                    summary['target_link']['after_sign'] = check_wheel(signed, link)
            if link['status'] == 'strict':
                status = ('Cross-built only: extensions link the validated target libpython; '
                          'not installed or tested on a device, not an equivalence record.')
            else:
                status = ('Cross-built only: pilot linkage without the target libpython, not equivalent; '
                          'not installed or tested on a device.')
        else:
            _host_tests(ctx, wheel)
            summary['host_tests'] = plan['commands']
            status = 'PASS: installed wheel and functional tests'
    path = work / 'local-summary.json'
    with path.open('x', encoding='utf-8') as stream:
        json.dump(summary, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(f'Local summary (unofficial): {path}', flush=True)
    print(status, flush=True)
    return summary
