"""Tests for ``preppy-config``: file grouping, OBJ checks, validation, and the
prompt flow (driven by scripted answers, so no terminal is needed)."""

import json
from argparse import Namespace
from pathlib import Path

import pytest

from preppy import config_builder as cb
from preppy.apps import make_config

TEMPLATES = Path(__file__).resolve().parents[1] / 'templates'


def _mesh(path: Path, texture: bool = True) -> Path:
    """A minimal OBJ + MTL (+ texture file) the material check accepts."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mtl = path.with_suffix('.mtl')
    mtl.write_text(f'newmtl m\nmap_Kd {path.stem}.png\n')
    if texture:
        path.with_suffix('.png').write_bytes(b'png')
    path.write_text(f'mtllib {mtl.name}\nv 0 0 0\n')
    return path


def _args(inputs, tmp_path, **over):
    defaults = dict(inputs=[str(i) for i in inputs],
                    output=str(tmp_path / 'config.json'),
                    data_root=str(tmp_path), group_by='folder', separator='_',
                    yes=True, append=False, force=False, credit=None,
                    date=None, nodata_fill=None, units=None)
    return Namespace(**{**defaults, **over})


def _scripted(answers):
    it = iter(answers)
    return make_config.Prompter(input_fn=lambda _prompt: next(it))


def _yes():
    return make_config.Prompter(assume_yes=True)


def test_slugify():
    assert cb.slugify('P.Herc 1061, Cr 5') == 'P.Herc-1061-Cr-5'
    assert cb.slugify('!!!') == 'item'


def test_group_by_folder_strips_shared_prefix(tmp_path):
    objs = [tmp_path / 'frag01' / 'frag01_rgb.obj',
            tmp_path / 'frag01' / 'frag01_ir.obj',
            tmp_path / 'frag 02' / 'scan.obj']
    groups = cb.group_objs(objs, 'folder')
    assert list(groups) == ['frag01', 'frag-02']
    assert [m['suffix'] for m in groups['frag01']] == ['rgb', 'ir']
    assert [m['suffix'] for m in groups['frag-02']] == ['scan']


def test_group_by_folder_keeps_stems_without_shared_prefix(tmp_path):
    objs = [tmp_path / 'o' / '5_spectral_rgb.obj', tmp_path / 'o' / '2_center.obj']
    assert [m['suffix'] for m in cb.group_objs(objs)['o']] == \
        ['5_spectral_rgb', '2_center']


def test_group_by_name_splits_at_last_separator(tmp_path):
    objs = [tmp_path / 'frag_01_rgb.obj', tmp_path / 'frag_01_ir.obj',
            tmp_path / 'other.obj']
    groups = cb.group_objs(objs, 'name', '_')
    assert {k: [m['suffix'] for m in v] for k, v in groups.items()} == \
        {'frag_01': ['rgb', 'ir'], 'other': ['other']}


def test_duplicate_suffixes_are_numbered(tmp_path):
    objs = [tmp_path / 'a' / 'x y.obj', tmp_path / 'a' / 'x-y.obj']
    assert [m['suffix'] for m in cb.group_objs(objs)['a']] == ['x-y', 'x-y-2']


def test_config_obj_path(tmp_path):
    inside = tmp_path / 'sub' / 'm.obj'
    assert cb.config_obj_path(inside, tmp_path) == 'sub/m.obj'
    outside = tmp_path.parent / 'elsewhere.obj'
    assert cb.config_obj_path(outside, tmp_path) == outside.resolve().as_posix()


def test_expand_inputs_searches_folders(tmp_path):
    a = _mesh(tmp_path / 'd' / 'b.obj')
    b = _mesh(tmp_path / 'd' / 'nested' / 'a.OBJ')
    (tmp_path / 'd' / 'notes.txt').write_text('x')
    assert cb.expand_inputs([tmp_path / 'd', a]) == [a.resolve(), b.resolve()]


def test_check_obj(tmp_path):
    assert cb.check_obj(_mesh(tmp_path / 'ok.obj')) == []
    assert 'texture not found' in cb.check_obj(
        _mesh(tmp_path / 'notex.obj', texture=False))[0]
    bare = tmp_path / 'bare.obj'
    bare.write_text('v 0 0 0\n')
    assert 'no mtllib' in cb.check_obj(bare)[0]
    assert 'not found' in cb.check_obj(tmp_path / 'missing.obj')[0]


def test_validate_config_accepts_shipped_examples():
    for name in ('prep-models-example.json', 'mvs-example.json'):
        assert cb.validate_config(json.loads((TEMPLATES / name).read_text())) == []


def test_validate_config_catches_cross_entry_errors():
    var = {'suffix': 'rgb', 'obj': 'a.obj', 'default': True}
    cfg = [{'id': 'A', 'title': 'T', 'variants': [var, dict(var)]},
           {'id': 'B', 'prefix': 'A', 'title': 'T', 'variants': [var]},
           {'id': 'bad id', 'variants': []}]
    errors = '\n'.join(cb.validate_config(cfg))
    assert 'used twice' in errors
    assert 'more than one variant is marked default' in errors
    assert 'output folder "A"' in errors
    assert '"id" must use only' in errors
    assert 'missing "title"' in errors
    assert 'at least one variant' in errors


def test_validate_config_checks_catalog_group_fields():
    var = {'suffix': 'rgb', 'obj': 'a.obj'}
    good = [{'id': 'A', 'title': 'T', 'group': 'G', 'shortTitle': 'S',
             'variants': [var]},
            {'id': 'B', 'title': 'T', 'group': ['G', 'H'], 'variants': [var]}]
    assert cb.validate_config(good) == []
    bad = [{'id': 'A', 'title': 'T', 'group': ['G', ''], 'shortTitle': '',
            'variants': [var]}]
    errors = '\n'.join(cb.validate_config(bad))
    assert '"group" must be a title or a list of titles' in errors
    assert '"shortTitle" must be non-empty text' in errors


def test_run_with_yes_builds_valid_config(tmp_path):
    _mesh(tmp_path / 'frag01' / 'frag01_rgb.obj')
    _mesh(tmp_path / 'frag01' / 'frag01_ir.obj')
    args = _args([tmp_path], tmp_path, credit='(c) UK', nodata_fill='ff7f00')
    config = make_config.run(args, _yes())
    assert config == [{
        'id': 'frag01', 'title': 'frag01', 'credit': '(c) UK',
        'nodataFill': '#FF7F00',
        'variants': [
            {'suffix': 'ir', 'obj': 'frag01/frag01_ir.obj', 'default': True},
            {'suffix': 'rgb', 'obj': 'frag01/frag01_rgb.obj'}]}]


def test_run_interactive_answers(tmp_path, capsys):
    _mesh(tmp_path / 'frag01' / 'frag01_ir.obj')
    _mesh(tmp_path / 'frag01' / 'frag01_rgb.obj')
    answers = [
        'bad id', 'Frag01',          # id: rejected, then accepted
        'Fragment 1', 'INV-1', '',   # title, inventory, description (skip)
        '', '2026-01-01', 'nope', '-',  # credit default, date, bad color, clear
        '', 'IR',                    # variant 1: suffix default, label
        'color', 'Color',            # variant 2: suffix, label
        '3', '2',                    # default: out of range, then 2
    ]
    args = _args([tmp_path], tmp_path, yes=False, credit='(c) UK',
                 nodata_fill='#FF7F00')
    config = make_config.run(args, _scripted(answers))
    assert config == [{
        'id': 'Frag01', 'title': 'Fragment 1', 'inventory': 'INV-1',
        'credit': '(c) UK', 'date': '2026-01-01',
        'variants': [
            {'suffix': 'ir', 'label': 'IR', 'obj': 'frag01/frag01_ir.obj'},
            {'suffix': 'color', 'label': 'Color',
             'obj': 'frag01/frag01_rgb.obj', 'default': True}]}]
    out = capsys.readouterr().out
    assert 'can only use letters' in out
    assert 'hex color' in out
    assert 'number from 1 to 2' in out


def test_run_refuses_existing_output_without_flag(tmp_path):
    _mesh(tmp_path / 'a' / 'm.obj')
    (tmp_path / 'config.json').write_text('[]')
    with pytest.raises(SystemExit, match='already exists'):
        make_config.run(_args([tmp_path / 'a'], tmp_path),
                        _yes())


def test_run_append_avoids_existing_ids(tmp_path):
    _mesh(tmp_path / 'a' / 'm.obj')
    existing = [{'id': 'a', 'title': 'A',
                 'variants': [{'suffix': 's', 'obj': 'x.obj'}]}]
    (tmp_path / 'config.json').write_text(json.dumps(existing))
    config = make_config.run(_args([tmp_path / 'a'], tmp_path, append=True),
                             _yes())
    assert [o['id'] for o in config] == ['a', 'a-2']


def test_run_warns_about_broken_material_chain(tmp_path, capsys):
    _mesh(tmp_path / 'a' / 'm.obj', texture=False)
    make_config.run(_args([tmp_path / 'a'], tmp_path),
                    _yes())
    assert 'texture not found' in capsys.readouterr().err


def test_expand_inputs_rejects_missing_and_non_obj(tmp_path):
    mtl = tmp_path / 'a.mtl'
    mtl.write_text('')
    with pytest.raises(ValueError) as e:
        cb.expand_inputs([tmp_path / 'nothing', mtl])
    assert 'nothing: no such file or folder' in str(e.value)
    assert 'a.mtl: not an OBJ file' in str(e.value)


def test_run_stops_on_missing_input(tmp_path):
    with pytest.raises(SystemExit, match='no such file or folder'):
        make_config.run(_args([tmp_path / 'nothing'], tmp_path),
                        _yes())
    assert not (tmp_path / 'config.json').exists()


def test_ids_differing_only_in_case_collide(tmp_path):
    assert cb.unused_name('IR', ['ir']) == 'IR-2'
    objs = [tmp_path / 'a' / 'IR.obj', tmp_path / 'a' / 'ir.obj']
    assert [m['suffix'] for m in cb.group_objs(objs)['a']] == ['IR', 'ir-2']

    var = {'suffix': 'ir', 'obj': 'a.obj'}
    cfg = [{'id': 'A', 'title': 'T', 'variants': [var, {**var, 'suffix': 'IR'}]},
           {'id': 'a', 'title': 'T', 'variants': [var]}]
    errors = '\n'.join(cb.validate_config(cfg))
    assert 'suffix "IR" is used twice (as "ir"' in errors
    assert 'output folder "a" is already used by object 1 ("A")' in errors


def test_prompt_rejects_case_only_variant_id(tmp_path, capsys):
    _mesh(tmp_path / 'f' / 'f_ir.obj')
    _mesh(tmp_path / 'f' / 'f_rgb.obj')
    answers = ['', '', '', '', '', '', '',   # object fields: accept defaults
               '', '',                       # variant 1: ir, no name
               'IR', 'rgb', '',              # variant 2: case clash, then rgb
               '']                           # default variant
    config = make_config.run(_args([tmp_path], tmp_path, yes=False),
                             _scripted(answers))
    assert [v['suffix'] for v in config[0]['variants']] == ['ir', 'rgb']
    assert 'only in capitalization' in capsys.readouterr().out


# Regression tests for PR #7 review findings.

def test_validate_survives_missing_suffix_before_a_valid_one():
    cfg = [{'id': 'A', 'title': 'T', 'variants': [
        {'obj': 'a.obj'}, {'suffix': 'ir', 'obj': 'b.obj'}]}]
    assert any('"suffix" is missing' in e for e in cb.validate_config(cfg))


def test_validate_rejects_duplicate_object_ids():
    var = [{'suffix': 's', 'obj': 'a.obj'}]
    cfg = [{'id': 'A', 'prefix': 'p1', 'title': 'T', 'variants': var},
           {'id': 'a', 'prefix': 'p2', 'title': 'T', 'variants': var}]
    assert any('"id" is already used by object 1' in e
               for e in cb.validate_config(cfg))


def test_append_steps_around_existing_prefix(tmp_path):
    _mesh(tmp_path / 'frag01' / 'm.obj')
    existing = [{'id': 'A1', 'prefix': 'frag01', 'title': 'A',
                 'variants': [{'suffix': 's', 'obj': 'x.obj'}]}]
    (tmp_path / 'config.json').write_text(json.dumps(existing))
    config = make_config.run(_args([tmp_path / 'frag01'], tmp_path,
                                   append=True),
                             _yes())
    assert [o['id'] for o in config] == ['A1', 'frag01-2']


def test_group_by_folder_keeps_same_named_folders_apart(tmp_path):
    objs = [tmp_path / 'fragA' / 'textured' / 'mesh.obj',
            tmp_path / 'fragB' / 'textured' / 'mesh.obj',
            tmp_path / 'frag 01' / 'a.obj', tmp_path / 'frag-01' / 'b.obj']
    groups = cb.group_objs(objs, 'folder')
    assert list(groups) == ['textured', 'textured-2', 'frag-01', 'frag-01-2']
    assert all(len(m) == 1 for m in groups.values())


def test_config_round_trips_non_ascii_as_utf8(tmp_path, monkeypatch):
    _mesh(tmp_path / 'a' / 'm.obj')
    out = tmp_path / 'config.json'
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr('sys.argv', ['preppy-config', 'a', '-o', str(out),
                                     '--yes', '--credit', 'Ἀθῆναι'])
    assert make_config.main() == 0
    assert json.loads(out.read_bytes().decode('utf-8'))[0]['credit'] == 'Ἀθῆναι'


def test_run_stops_before_prompting_when_output_folder_missing(tmp_path):
    _mesh(tmp_path / 'a' / 'm.obj')
    args = _args([tmp_path / 'a'], tmp_path, yes=False,
                 output=str(tmp_path / 'nope' / 'config.json'))
    prompter = make_config.Prompter(input_fn=lambda _p: pytest.fail('asked'))
    with pytest.raises(SystemExit, match="doesn't exist"):
        make_config.run(args, prompter)


def test_expand_inputs_skips_hidden_files_and_obj_folders(tmp_path):
    real = _mesh(tmp_path / 'd' / 'frag.obj')
    (tmp_path / 'd' / '._frag.obj').write_bytes(b'\x00\x05')
    _mesh(tmp_path / 'd' / '.cache' / 'x.obj')
    (tmp_path / 'd' / 'weird.obj').mkdir()
    assert cb.expand_inputs([tmp_path / 'd']) == [real.resolve()]


def test_check_obj_reports_undecodable_mtllib(tmp_path):
    obj = tmp_path / 'm.obj'
    obj.write_bytes(b'mtllib Fragment_\xe9.mtl\n')
    assert "can't read" in cb.check_obj(obj)[0]


def test_clear_at_required_prompt_reasks_and_dot_ids_rejected(capsys):
    value = _scripted(['-', '..', 'ok']).ask(
        'Object ID', None, required=True,
        convert=make_config._url_safe({}, 'Object ID', ''))
    assert value == 'ok'
    out = capsys.readouterr().out
    assert 'Object ID is required.' in out
    assert "can't be only dots" in out
    assert not cb.is_url_safe('..') and cb.slugify('..') == 'item'


def test_validate_checks_nodata_fill():
    cfg = [{'id': 'A', 'title': 'T', 'nodataFill': 'orange', 'variants': [
        {'suffix': 's', 'obj': 'a.obj', 'nodataFill': None},
        {'suffix': 't', 'obj': 'b.obj', 'nodataFill': 'ff7f00'}]}]
    errors = cb.validate_config(cfg)
    assert len(errors) == 1 and '"nodataFill" must be a hex color' in errors[0]
