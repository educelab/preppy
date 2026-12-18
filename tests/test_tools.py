"""Unit tests for the pure logic in ``preppy.tools`` — version parsing,
comparison, executable-name resolution, and report formatting. These are the
easy-to-get-wrong bits; the actual subprocess probing is covered by the
``preppy-check-tools`` console script against a real install.
"""

import sys

import pytest

import preppy.tools as tools
from preppy.tools import ToolSpec, ToolStatus


def test_run_captures_output_on_success():
    proc = tools.run([sys.executable, '-c', 'print("hello")'])
    assert proc.returncode == 0
    assert 'hello' in proc.stdout


def test_run_raises_with_stderr_on_failure():
    with pytest.raises(RuntimeError, match='boom'):
        tools.run([sys.executable, '-c',
                   'import sys; sys.stderr.write("boom"); sys.exit(3)'])


def test_run_times_out():
    with pytest.raises(RuntimeError, match='timed out'):
        tools.run([sys.executable, '-c', 'import time; time.sleep(5)'],
                  timeout=0.2)


def test_run_timeout_none_disables_limit():
    # None must not fall back to DEFAULT_TIMEOUT; the process just runs.
    proc = tools.run([sys.executable, '-c', 'print("ok")'], timeout=None)
    assert 'ok' in proc.stdout


def test_parse_version_variants():
    assert tools._parse_version('ktx version: v5.0.0') == (5, 0, 0)
    assert tools._parse_version('gltfpack 0.22') == (0, 22, 0)
    assert tools._parse_version('4.3.2~28') == (4, 3, 2)
    assert tools._parse_version('v1.2.3-alpha') == (1, 2, 3)
    assert tools._parse_version('no version here') is None
    assert tools._parse_version('') is None


def test_version_tuples_compare_numerically():
    # A naive string compare would rank '5' below '10'; tuple compare must not.
    assert (5, 0, 0) < (10, 0, 0)
    assert (4, 9, 9) < (5, 0, 0)


def test_executable_name_node_cli_windows(monkeypatch):
    monkeypatch.setattr(tools, '_IS_WINDOWS', True)
    assert ToolSpec('gltf-transform', node_cli=True).executable == \
        'gltf-transform.cmd'
    # Native binaries are never suffixed, even on Windows.
    assert ToolSpec('ktx', node_cli=False).executable == 'ktx'


def test_executable_name_posix(monkeypatch):
    monkeypatch.setattr(tools, '_IS_WINDOWS', False)
    assert ToolSpec('gltf-transform', node_cli=True).executable == \
        'gltf-transform'
    assert ToolSpec('ktx', node_cli=False).executable == 'ktx'


def test_registry_has_new_toolchain_and_not_legacy():
    assert set(tools.TOOLS) == {
        'magick', 'mogrify', 'ktx', 'gltfpack', 'node'}
    assert 'obj2gltf' not in tools.TOOLS
    assert 'gltf-pipeline' not in tools.TOOLS
    assert tools.TOOLS['ktx'].min_version == (5, 0, 0)
    assert tools.TOOLS['node'].min_version == (20, 0, 0)


def test_status_ok_semantics():
    spec = tools.TOOLS['ktx']
    assert not ToolStatus(spec=spec, found=False).ok
    # Present, version too old.
    assert not ToolStatus(spec=spec, found=True, version_ok=False).ok
    # Present, meets minimum.
    assert ToolStatus(spec=spec, found=True, version_ok=True).ok
    # Present, no minimum applies (version_ok stays None).
    assert ToolStatus(spec=tools.TOOLS['gltfpack'], found=True).ok


def test_check_tool_reports_missing(monkeypatch):
    monkeypatch.setattr(tools.shutil, 'which', lambda _: None)
    st = tools.check_tool(tools.TOOLS['ktx'])
    assert not st.found and not st.ok
    assert 'not found' in st.messages[0]


def test_check_tool_flags_old_ktx(monkeypatch):
    monkeypatch.setattr(tools.shutil, 'which', lambda _: '/usr/bin/ktx')

    class _Proc:
        stdout = 'ktx version: v4.3.2'
        stderr = ''

    monkeypatch.setattr(tools.sp, 'run', lambda *a, **k: _Proc())
    st = tools.check_tool(tools.TOOLS['ktx'])
    assert st.found and st.version == (4, 3, 2)
    assert st.version_ok is False and not st.ok


def test_require_raises_with_all_problems(monkeypatch):
    monkeypatch.setattr(tools.shutil, 'which', lambda _: None)
    try:
        tools.require('ktx', 'gltfpack')
    except RuntimeError as e:
        assert 'ktx' in str(e) and 'gltfpack' in str(e)
    else:  # pragma: no cover
        raise AssertionError('require() should have raised')


def test_ktx_patches_parses_env(monkeypatch):
    # The preppy container declares the KTX-Software patches it built with
    # (preppy#5); the hash and the unpatched-ktx refusal read this.
    monkeypatch.setenv(tools.KTX_PATCHES_ENV, ' b-patch, a-patch  b-patch\n')
    assert tools.ktx_patches() == ('a-patch', 'b-patch')
    monkeypatch.delenv(tools.KTX_PATCHES_ENV)
    assert tools.ktx_patches() == ()


@pytest.mark.parametrize('text, release', [
    ('ktx version: v5.0.0-rc2~3', (5, 0, 0, 2)),
    ('v5.0.0-rc2-66-gc61ff9d', (5, 0, 0, 2)),
    ('ktx version: v5.0.0', (5, 0, 0, tools.KTX_FINAL)),
    ('4.4.2', (4, 4, 2, tools.KTX_FINAL)),
    ('no version here', None),
])
def test_parse_ktx_release(text, release):
    assert tools.parse_ktx_release(text) == release


def test_ktx_releases_sort_in_release_order():
    order = ['v5.0.0-rc2', 'v5.0.0-rc3', 'v5.0.0', 'v5.0.1-rc1', 'v5.0.1']
    parsed = [tools.parse_ktx_release(v) for v in order]
    assert parsed == sorted(parsed)


@pytest.mark.parametrize('declared, mark, code', [
    ('basisu-etc1-optimizer-double-average', 'OK', 0),
    ('', 'NO FIX', 1),
])
def test_check_tools_reports_the_encoder_fix(monkeypatch, capsys, declared, mark, code):
    # A ktx without the fix is refused for ETC1S, so the report must say so
    # instead of showing everything OK (review on #6).
    from preppy.apps import check_tools
    monkeypatch.setenv(tools.KTX_PATCHES_ENV, declared)
    status = ToolStatus(spec=tools.TOOLS['ktx'], found=True, path='/x/ktx',
                        version=(5, 0, 0), version_str='5.0.0', version_ok=True)
    monkeypatch.setattr(tools, 'check_all', lambda names=None: {'ktx': status})
    monkeypatch.setattr(sys, 'argv', ['preppy-check-tools', 'ktx'])
    assert check_tools.main() == code
    out = capsys.readouterr().out
    assert f'[{mark:>7}] ktx ETC1S encoder fix' in out
