"""Tests for ``preppy-config``: file grouping, OBJ checks, validation, and the
menu (driven by scripted answers, so no terminal is needed)."""

import itertools
import json
import os
from pathlib import Path

import pytest

from preppy import config_builder as cb
from preppy.apps import make_config
from preppy.apps.file_prep import resolve_nodata_fill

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


def test_expand_inputs_rejects_missing_and_non_obj(tmp_path):
    mtl = tmp_path / 'a.mtl'
    mtl.write_text('')
    with pytest.raises(ValueError) as e:
        cb.expand_inputs([tmp_path / 'nothing', mtl])
    assert 'nothing: no such file or folder' in str(e.value)
    assert 'a.mtl: not an OBJ file' in str(e.value)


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


def test_group_by_folder_keeps_same_named_folders_apart(tmp_path):
    objs = [tmp_path / 'fragA' / 'textured' / 'mesh.obj',
            tmp_path / 'fragB' / 'textured' / 'mesh.obj',
            tmp_path / 'frag 01' / 'a.obj', tmp_path / 'frag-01' / 'b.obj']
    groups = cb.group_objs(objs, 'folder')
    assert list(groups) == ['textured', 'textured-2', 'frag-01', 'frag-01-2']
    assert all(len(m) == 1 for m in groups.values())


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


def test_validate_checks_nodata_fill():
    cfg = [{'id': 'A', 'title': 'T', 'nodataFill': 'orange', 'variants': [
        {'suffix': 's', 'obj': 'a.obj', 'nodataFill': None},
        {'suffix': 't', 'obj': 'b.obj', 'nodataFill': 'ff7f00'}]}]
    errors = cb.validate_config(cfg)
    assert len(errors) == 1 and '"nodataFill" must be a hex color' in errors[0]


def test_group_text_helpers():
    assert cb.parse_group('P.Herc. 118') == 'P.Herc. 118'
    assert cb.parse_group(' Coll >P.Herc. 118 ') == ['Coll', 'P.Herc. 118']
    assert cb.parse_group('') is None
    with pytest.raises(ValueError, match='needs a title'):
        cb.parse_group('Coll > ')
    assert cb.format_group(['Coll', 'P.Herc. 118']) == 'Coll > P.Herc. 118'
    assert cb.format_group('G') == 'G' and cb.format_group(None) is None


def test_propose_short_title():
    assert cb.propose_short_title('P.Herc. 118, Cr. 1', 'P.Herc. 118') == \
        'Cr. 1'
    assert cb.propose_short_title('P.Herc. 118 - Cr. 1',
                                  ['Coll', 'P.Herc. 118']) == 'Cr. 1'
    assert cb.propose_short_title('Avocado', 'Fruit') == 'Avocado'
    assert cb.propose_short_title('P.Herc. 118', 'P.Herc. 118') == \
        'P.Herc. 118'


def test_ordered_object_puts_keys_in_schema_order():
    obj = {'variants': [], 'group': 'G', 'title': 'T', 'id': 'A',
           'extra': 1, 'subtitle': None}
    assert list(cb.ordered_object(obj)) == ['id', 'title', 'group',
                                            'variants', 'extra']


def test_parse_picks():
    assert make_config._parse_picks('all', 3) == [0, 1, 2]
    assert make_config._parse_picks('3, 1-2', 4) == [0, 1, 2]
    assert make_config._parse_picks('1 3 5 - 6', 13) == [0, 2, 4, 5]
    for bad in ('0', '5', 'x', '2-1', '3-'):
        with pytest.raises(ValueError):
            make_config._parse_picks(bad, 4)


def _steps(loaded, final):
    return '\n'.join(make_config._cleanup_steps(loaded, final))


def test_cleanup_steps_match_what_changed():
    a = _obj('A', prefix='pa')
    assert _steps([a], [a, _obj('new')]) == ''
    assert _steps([a], [{**a, 'title': 'Other'}]) == ''

    folder_only = _steps([a], [_obj('A', prefix='pb')])
    assert 'delete from your output: pa/' in folder_only
    assert '--remove' not in folder_only and '--update <catalog>/' in folder_only

    id_only = _steps([a], [_obj('A2', prefix='pa')])
    assert 'delete' not in id_only and '--remove A' in id_only
    assert '?object=A' in id_only

    case_only = _steps([_obj('frag01')], [_obj('Frag01')])
    assert 'Before rebuilding' in case_only and 'After' not in case_only
    assert '--remove frag01' in case_only


def test_cleanup_steps_for_variants():
    def obj(*suffixes):
        return _obj('a', variants=[{'suffix': x, 'obj': f'{x}.obj'}
                                   for x in suffixes])
    removed = _steps([obj('rgb', 'ir')], [obj('rgb')])
    assert '--prune' in removed and 'a/a_ir.*' in removed
    assert '?object=a&variant=ir' in removed and '--remove' not in removed
    recased = _steps([obj('ir')], [obj('IR')])
    assert 'Before rebuilding' in recased and '--prune' not in recased


# --- The menu --------------------------------------------------------------

def _ui(answers):
    """A LineUI answering from ``answers``; running out of them fails. An
    exception class among them is raised, e.g. KeyboardInterrupt for Ctrl-C."""
    feed = iter(answers)

    def read(_prompt):
        answer = next(feed)
        if isinstance(answer, type):
            raise answer
        return answer
    return make_config.LineUI(input_fn=read)


def _run(tmp_path, args, answers=(), config=None):
    """Run preppy-config in ``tmp_path`` and return (exit code, saved config)."""
    out = tmp_path / 'config.json'
    if config is not None:
        out.write_text(json.dumps(config))
    code = make_config.main([*map(str, args), '-o', str(out),
                             '--data-root', str(tmp_path)], _ui(answers))
    return code, (json.loads(out.read_text()) if out.exists() else None)


def _two_objects(tmp_path):
    for name in ('frag01', 'frag02'):
        for v in ('rgb', 'ir'):
            _mesh(tmp_path / name / f'{name}_{v}.obj')
    return [tmp_path / 'frag01', tmp_path / 'frag02']


def test_yes_adds_proposed_objects_and_saves(tmp_path, capsys):
    code, config = _run(tmp_path, [*_two_objects(tmp_path), '--yes',
                                   '--catalog-group', 'P.Herc. 118',
                                   '--credit', 'UK'])
    assert code == 0 and cb.validate_config(config) == []
    assert [o['id'] for o in config] == ['frag01', 'frag02']
    assert config[0]['group'] == 'P.Herc. 118' and config[0]['credit'] == 'UK'
    assert config[0]['variants'][0]['default'] is True
    assert 'preppy -i' in capsys.readouterr().out


def test_menu_edits_fields_and_variants_then_saves(tmp_path):
    answers = ['e', '1',
               '3', 'Fragment 1',       # title
               '5', 'P.Herc. 118',      # group
               '6', '',                 # name in group: accept the proposal
               'v', '2', '1', 'infrared', '2', 'Infrared', 'b',
               'd', '2', 'b',
               'a', 's']
    code, config = _run(tmp_path, _two_objects(tmp_path), answers)
    obj = config[0]
    assert code == 0
    assert obj['title'] == 'Fragment 1' and obj['group'] == 'P.Herc. 118'
    assert 'shortTitle' not in obj       # proposal equals the title
    assert obj['variants'][1] == {'suffix': 'infrared', 'label': 'Infrared',
                                  'obj': 'frag01/frag01_rgb.obj',
                                  'default': True}
    assert 'default' not in obj['variants'][0]


def test_cancel_discards_an_objects_edits(tmp_path):
    answers = ['e', '1', '3', 'Changed', 'c', 'n', 'c', 'y', 's']
    _, config = _run(tmp_path, _two_objects(tmp_path), answers)
    assert config[0]['title'] == 'frag01'


def test_group_puts_several_objects_in_a_group(tmp_path):
    config = [cb.build_object(i, f'P.Herc. 118, Cr. {n}',
                              [cb.build_variant('rgb', f'{i}.obj',
                                                default=True)])
              for n, i in ((1, 'cr1'), (2, 'cr2'))]
    _, config = _run(tmp_path, [], ['g', 'all', 'P.Herc. 118', 's'], config)
    assert [o['group'] for o in config] == ['P.Herc. 118'] * 2
    assert [o['shortTitle'] for o in config] == ['Cr. 1', 'Cr. 2']


def test_remove_and_add_from_the_menu(tmp_path):
    a, b = _two_objects(tmp_path)
    answers = ['r', '1', 'y', 'a', str(b), 's']
    _, config = _run(tmp_path, [a], answers)
    assert [o['id'] for o in config] == ['frag02']


def test_existing_config_opens_and_new_ids_avoid_it(tmp_path):
    a, _ = _two_objects(tmp_path)
    existing = [cb.build_object('frag01', 'Kept', [cb.build_variant(
        'rgb', 'x.obj', default=True)], prefix='frag01')]
    _, config = _run(tmp_path, [a, '--yes'], config=existing)
    assert [o['id'] for o in config] == ['frag01', 'frag01-2']
    assert config[0]['title'] == 'Kept'


def test_quit_asks_before_dropping_changes(tmp_path):
    code, config = _run(tmp_path, _two_objects(tmp_path), ['q', 'n', 'q', 'y'])
    assert code == 0 and config is None


def test_invalid_answers_are_asked_again(tmp_path, capsys):
    answers = ['x', 'e', '9', '1', '1', '..', 'frag02', 'Frag-1', 'a', 's']
    _, config = _run(tmp_path, _two_objects(tmp_path), answers)
    out = capsys.readouterr().out
    assert 'Type one of the letters' in out
    assert 'Enter a number from 1 to 2' in out
    assert "can't be only dots" in out and 'already used' in out
    assert config[0]['id'] == 'Frag-1'


def test_accept_refuses_an_invalid_object(tmp_path, capsys):
    config = [{'id': 'a', 'title': 'A', 'nodataFill': 'orange',
               'variants': [{'suffix': 'rgb', 'obj': 'a.obj'}]}]
    _, saved = _run(tmp_path, [], ['e', '1', 'a', '11', '#ff7f00', 'a', 's'],
                    config)
    assert 'Fix these first' in capsys.readouterr().out
    assert saved[0]['nodataFill'] == '#FF7F00'


def test_renaming_a_loaded_object_notes_what_changes(tmp_path, capsys):
    config = [cb.build_object('frag01', 'F', [cb.build_variant(
        'rgb', 'x.obj', default=True)])]
    _, saved = _run(tmp_path, [], ['e', '1', '1', 'frag1', 'a', 's'], config)
    out = capsys.readouterr().out
    assert 'frag01/ -> frag1/' in out and '?object=frag1' in out
    assert '--remove frag01' in out and saved[0]['id'] == 'frag1'


def test_new_objects_get_no_rename_note(tmp_path, capsys):
    _run(tmp_path, _two_objects(tmp_path), ['e', '1', '1', 'f1', 'a', 's'])
    assert 'Note: this changes' not in capsys.readouterr().out


def test_output_folder_same_as_id_is_left_out(tmp_path):
    config = [cb.build_object('a', 'A', [cb.build_variant(
        'rgb', 'x.obj', default=True)], prefix='old')]
    _, saved = _run(tmp_path, [], ['e', '1', '2', 'a', 'a', 's'], config)
    assert 'prefix' not in saved[0]


def test_unreadable_config_stops_with_a_message(tmp_path):
    (tmp_path / 'config.json').write_text('{"not": "a list"}')
    with pytest.raises(SystemExit, match='list of objects'):
        make_config.main(['-o', str(tmp_path / 'config.json')], _ui([]))


def test_missing_output_folder_is_created_on_save(tmp_path, capsys):
    out = tmp_path / 'new' / 'sub' / 'c.json'
    obj = _mesh(tmp_path / 'm' / 'a.obj')
    assert make_config.main(['-o', str(out), str(obj)], _ui(['q', 'y'])) == 0
    assert "doesn't exist yet" in capsys.readouterr().err
    assert not (tmp_path / 'new').exists()  # nothing is left behind by Quit
    assert make_config.main(['-o', str(out), str(obj), '--yes']) == 0
    assert len(json.loads(out.read_text())) == 1


def test_output_under_a_file_stops_before_the_menu(tmp_path):
    (tmp_path / 'file').write_text('')
    with pytest.raises(SystemExit, match='is a file, not a folder'):
        make_config.main(['-o', str(tmp_path / 'file' / 'c.json')], _ui([]))


def test_missing_input_stops(tmp_path):
    with pytest.raises(SystemExit, match="can't use these inputs"):
        make_config.main([str(tmp_path / 'nothing'), '-o',
                          str(tmp_path / 'c.json')], _ui([]))


def test_config_round_trips_non_ascii_as_utf8(tmp_path):
    config = [cb.build_object('a', 'Ercolano — Papiro', [cb.build_variant(
        'rgb', 'x.obj', default=True)])]
    _, saved = _run(tmp_path, [], ['s'], config)
    assert saved[0]['title'] == 'Ercolano — Papiro'


def test_make_ui_is_plain_when_not_a_terminal(monkeypatch):
    monkeypatch.setattr('sys.stdin.isatty', lambda: False)
    assert type(make_config.make_ui()) is make_config.LineUI


def test_terminal_ui_prefills_and_picks_with_checkboxes():
    pt = pytest.importorskip('prompt_toolkit')
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    ui = make_config.TerminalUI()
    with create_pipe_input() as pipe, pt.application.create_app_session(
            input=pipe, output=DummyOutput()):
        pipe.send_text('\x7f\x7f2\r')  # edit the pre-filled "frag01"
        assert ui.ask('ID', 'frag01') == 'frag2'
        pipe.send_text(' \x1b[B\x1b[B \r')  # tick the first and third
        assert ui.pick_many('Pick', ['a', 'b', 'c']) == [0, 2]


def _grouped_config():
    """Two grouped objects after an ungrouped one, so the menu's tree order
    differs from file order."""
    def obj(i, group=None, short=None):
        return cb.build_object(i, i.upper(), [cb.build_variant(
            'rgb', f'{i}.obj', default=True)], group=group, shortTitle=short)
    return [obj('b', ['Naples', 'P.Herc. 118'], 'Cr. 1'), obj('loose'),
            obj('c', ['Naples', 'P.Herc. 118'], 'Cr. 2'), obj('d', 'Naples')]


def test_menu_lists_objects_as_a_tree(tmp_path, capsys):
    _run(tmp_path, [], ['q'], _grouped_config())
    out = capsys.readouterr().out
    tree = out[out.index('Naples'):].splitlines()
    # Siblings start in the same column: d with P.Herc. 118, loose with Naples.
    assert [line.split('  (')[0].rstrip() for line in tree] == [
        'Naples',
        '       P.Herc. 118',
        '  1)     b  Cr. 1',
        '  2)     c  Cr. 2',
        '  3)   d    D',
        '  4) loose  LOOSE']


def test_menu_numbers_follow_the_tree(tmp_path):
    # 2 is "c" in the tree (third in the file); 4 is "loose" (second).
    answers = ['e', '2', '3', 'Changed', 'a', 'r', '4', 'y', 's']
    _, saved = _run(tmp_path, [], answers, _grouped_config())
    assert [o['id'] for o in saved] == ['b', 'c', 'd']
    assert saved[1]['title'] == 'Changed'


def test_empty_answers_back_out_of_menu_actions(tmp_path):
    answers = ['e', '', 'g', '', 'r', '', 'q']
    code, saved = _run(tmp_path, [], answers, _grouped_config())
    assert code == 0 and saved == _grouped_config()


def test_invalid_group_is_listed_ungrouped_with_a_hint(tmp_path, capsys):
    config = _grouped_config()
    config[3]['group'] = ['Naples', '']
    _run(tmp_path, [], ['q'], config)
    assert 'D (invalid group: fix it with E)' in capsys.readouterr().out


# --- Regression tests for the menu's code review -----------------------------

def _obj(object_id='a', **fields):
    """A valid object entry, with ``fields`` changed (None leaves one out)."""
    obj = {'id': object_id, 'title': object_id.upper(),
           'variants': [{'suffix': 'rgb', 'obj': f'{object_id}.obj',
                         'default': True}], **fields}
    return {k: v for k, v in obj.items() if v is not None}


def test_missing_required_fields_can_be_filled_in(tmp_path):
    config = [_obj(id=None), _obj('b', title=None),
              _obj('c', variants=[{'obj': 'c.obj'}, {'suffix': 'ir',
                                                     'obj': 'd.obj'}])]
    answers = ['g', 'all', 'X',
               'e', '1', '1', 'new-id', 'a',
               'e', '2', '3', 'B', 'a',
               'e', '3', 'v', '2', '1', 'ir2', 'b', '1', '1', 'rgb', 'b', 'b',
               'a', 's']
    code, saved = _run(tmp_path, [], answers, config)
    assert code == 0 and cb.validate_config(saved) == []
    assert [o['id'] for o in saved] == ['new-id', 'b', 'c']
    assert [v['suffix'] for v in saved[2]['variants']] == ['rgb', 'ir2']


@pytest.mark.parametrize('fields, message', [
    ({'group': 118}, '"group" must be'),
    ({'group': ['Naples', 118]}, '"group" must be'),
    ({'title': {'en': 'A'}}, '"title" must be text'),
    ({'creditt': 'x'}, 'unknown field "creditt"'),
    ({'variants': []}, 'at least one variant'),
    ({'variants': [{'suffix': 5, 'obj': 'a.obj'}]}, '"suffix" must be text'),
    ({'variants': [{'suffix': 'rgb'}]}, 'missing "obj"'),
    ({'variants': [{'suffix': 'rgb', 'obj': 'a.obj', 'nodataFill': 'red'}]},
     '"nodataFill" must be'),
])
def test_problems_the_menu_cannot_fix_stop_before_it(tmp_path, fields, message):
    with pytest.raises(SystemExit) as e:
        _run(tmp_path, [], [], [_obj(**fields)])
    assert 'text editor' in str(e.value) and message in str(e.value)


def test_empty_group_list_can_be_cleared(tmp_path):
    _, saved = _run(tmp_path, [], ['e', '1', '5', '', 'a', 's'],
                    [_obj(group=[])])
    assert 'group' not in saved[0]


def test_objs_already_in_the_config_are_skipped(tmp_path, capsys):
    dirs = _two_objects(tmp_path)
    _, first = _run(tmp_path, [*dirs, '--yes'])
    _, again = _run(tmp_path, [*dirs, '--yes'])
    assert again == first
    assert 'Skipped 4 OBJ files' in capsys.readouterr().out


def test_changing_the_group_updates_a_proposed_name(tmp_path):
    config = [_obj(title='P.Herc. 118, Cr. 1', group='P.Herc. 118',
                   shortTitle='Cr. 1')]
    _, moved = _run(tmp_path, [], ['e', '1', '5', 'Naples', 'a', 's'], config)
    assert moved[0]['group'] == 'Naples' and 'shortTitle' not in moved[0]
    _, cleared = _run(tmp_path, [], ['e', '1', '5', '-', 'a', 's'], config)
    assert 'group' not in cleared[0] and 'shortTitle' not in cleared[0]


@pytest.mark.parametrize('answers', [['g', '1', 'B', 's'],
                                     ['e', '1', '5', 'B', 'a', 's']])
def test_changing_the_group_keeps_a_name_set_by_hand(tmp_path, answers):
    config = [_obj(title='Fragment 7', group='A', shortTitle='Recto')]
    _, saved = _run(tmp_path, [], answers, config)
    assert (saved[0]['group'], saved[0]['shortTitle']) == ('B', 'Recto')


def test_short_title_is_not_cut_inside_a_number():
    propose = cb.propose_short_title
    assert propose('P.Herc. 118, Cr. 1', 'P.Herc. 11') == 'P.Herc. 118, Cr. 1'
    assert propose('frag011', 'frag01') == 'frag011'
    assert propose('frag01-1', 'frag01') == '1'


def test_ungrouping_several_objects_asks_first(tmp_path):
    config = [_obj(group='A', shortTitle='x'), _obj('b', group='B')]
    _, kept = _run(tmp_path, [], ['g', 'all', '-', 'n', 'q'], config)
    assert kept == config
    _, saved = _run(tmp_path, [], ['g', 'all', '-', 'y', 's'], config)
    assert not any('group' in o or 'shortTitle' in o for o in saved)


def test_ctrl_c_goes_back_one_step_and_keeps_edits(tmp_path):
    ctrl_c = KeyboardInterrupt
    config = [_obj(), _obj('b')]
    answers = ['e', '1', '3', 'Edited', '4', ctrl_c, 'v', '1', '1', ctrl_c,
               ctrl_c, ctrl_c, 'a', 'r', ctrl_c, 'g', '1', ctrl_c, ctrl_c, 'n', 's']
    code, saved = _run(tmp_path, [], answers, config)
    assert code == 0 and saved[0]['title'] == 'Edited'
    assert saved[0]['variants'] == config[0]['variants']
    assert saved[1] == config[1]


def test_end_of_input_stops_without_saving(tmp_path, capsys):
    code, saved = _run(tmp_path, [], ['e', '1', '3', 'X', 'a', EOFError],
                       [_obj()])
    assert code == 1 and saved == [_obj()]
    assert 'Nothing was saved' in capsys.readouterr().err


def test_actions_need_their_letter_or_whole_word(tmp_path, capsys):
    answers = ['edit', '1', '3', 'Edited', 'credit', '\u00b2', 'accept',
               'save']
    _, saved = _run(tmp_path, [], answers, [_obj()])
    assert saved[0]['title'] == 'Edited'
    assert capsys.readouterr().out.count('Type one of the letters') == 2


def test_choosing_the_default_variant_can_be_backed_out(tmp_path):
    variants = [{'suffix': 'rgb', 'obj': 'a.obj', 'default': True},
                {'suffix': 'ir', 'obj': 'b.obj'}]
    _, saved = _run(tmp_path, [], ['e', '1', 'v', 'd', '', 'b', 'a', 's'],
                    [_obj(variants=variants)])
    assert saved[0]['variants'] == variants


def test_split_paths():
    split = make_config._split_paths
    assert split(r'C:\meshes\frag01 "C:\my meshes\a.obj"', windows=True) == [
        r'C:\meshes\frag01', r'C:\my meshes\a.obj']
    assert split(r'/a/b\ c "/d e"', windows=False) == ['/a/b c', '/d e']


def test_failed_save_offers_another_file(tmp_path, monkeypatch, capsys):
    write, other = make_config.manifest.write_json, tmp_path / 'other.json'

    def fail_on_config(data, path):
        if path.name == 'config.json':
            raise OSError(28, 'No space left on device')
        return write(data, path)
    monkeypatch.setattr(make_config.manifest, 'write_json', fail_on_config)
    answers = ['e', '1', '3', 'Edited', 'a', 's', '', 's', str(other)]
    code, _ = _run(tmp_path, [], answers, [_obj()])
    assert code == 0 and json.loads(other.read_text())[0]['title'] == 'Edited'
    assert 'No space left' in capsys.readouterr().out


def test_editing_keeps_a_null_background_color(tmp_path):
    variants = [{'suffix': 'rgb', 'obj': 'a.obj', 'nodataFill': None,
                 'default': True}]
    config = [{**_obj(variants=variants), 'nodataFill': None}]
    answers = ['e', '1', '11', '', 'v', '1', '7', '', '2', 'RGB', 'b', 'b',
               'a', 's']
    _, saved = _run(tmp_path, [], answers, config)
    assert saved[0]['nodataFill'] is None
    assert saved[0]['variants'][0]['nodataFill'] is None
    assert saved[0]['variants'][0]['label'] == 'RGB'


def test_terminal_ctrl_d_acts_like_ctrl_c():
    pt = pytest.importorskip('prompt_toolkit')
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    with create_pipe_input() as pipe, pt.application.create_app_session(
            input=pipe, output=DummyOutput()):
        pipe.send_text('\x04')
        with pytest.raises(KeyboardInterrupt):
            make_config.TerminalUI().ask('Title')


# --- Adding and removing variants --------------------------------------------

def _suffixes(obj):
    return [v['suffix'] for v in obj['variants']]


@pytest.mark.parametrize('folder_only', [True, False])
def test_new_file_joins_the_object_it_belongs_with(tmp_path, capsys,
                                                   folder_only):
    dirs = _two_objects(tmp_path)
    _, first = _run(tmp_path, [*dirs, '--yes'])
    pgs = _mesh(tmp_path / 'frag01' / 'frag01_pgs.obj')
    _mesh(tmp_path / 'frag03' / 'frag03_rgb.obj')
    inputs = [tmp_path] if folder_only else [pgs, tmp_path / 'frag03']
    _, more = _run(tmp_path, [*inputs, '--yes'])
    assert [o['id'] for o in more] == ['frag01', 'frag02', 'frag03']
    assert _suffixes(more[0]) == ['ir', 'rgb', 'pgs']
    assert more[0]['variants'][:2] == first[0]['variants']
    assert more[1] == first[1] and cb.validate_config(more) == []
    assert 'Added to frag01: variant pgs.' in capsys.readouterr().out


def test_new_file_joins_a_renamed_object_when_grouped_by_name(tmp_path):
    for name in ('a_rgb', 'b_rgb', 'a_ir'):
        _mesh(tmp_path / 'm' / f'{name}.obj')
    config = [_obj('First', variants=[{'suffix': 'rgb', 'obj': 'm/a_rgb.obj'}]),
              _obj('Second', variants=[{'suffix': 'x', 'obj': 'm/b_rgb.obj'}])]
    _, saved = _run(tmp_path, [tmp_path / 'm', '--group-by', 'name', '--yes'],
                    config=config)
    assert [_suffixes(o) for o in saved] == [['rgb', 'ir'], ['x']]


def test_new_file_is_a_new_object_when_its_folder_is_shared(tmp_path):
    for name in ('a', 'b', 'c'):
        _mesh(tmp_path / 'm' / f'{name}.obj')
    config = [_obj('one', variants=[{'suffix': 'x', 'obj': 'm/a.obj'}]),
              _obj('two', variants=[{'suffix': 'x', 'obj': 'm/b.obj'}])]
    _, saved = _run(tmp_path, [tmp_path / 'm', '--yes'], config=config)
    assert saved[:2] == config and [o['id'] for o in saved[2:]] == ['m']
    assert _suffixes(saved[2]) == ['c']


def test_added_variant_id_avoids_the_ones_in_use(tmp_path):
    _mesh(tmp_path / 'f' / 'f_a.obj')
    _mesh(tmp_path / 'f' / 'f_b.obj')
    config = [_obj('f', variants=[{'suffix': 'B', 'obj': 'f/f_a.obj'}])]
    _, saved = _run(tmp_path, [tmp_path / 'f', '--yes'], config=config)
    assert _suffixes(saved[0]) == ['B', 'b-2']


def test_variant_menu_adds_a_file_from_anywhere(tmp_path):
    dirs = _two_objects(tmp_path)
    pgs = _mesh(tmp_path / 'scans' / 'pgs.obj')
    in_use = tmp_path / 'frag02' / 'frag02_ir.obj'
    answers = ['e', '1', 'v', 'a', str(tmp_path / 'nope'),
               'a', f'{pgs} {in_use}', 'b', 'a', 's']
    _, saved = _run(tmp_path, dirs, answers)
    assert _suffixes(saved[0]) == ['ir', 'rgb', 'pgs']
    assert saved[0]['variants'][2]['obj'] == 'scans/pgs.obj'
    assert _suffixes(saved[1]) == ['ir', 'rgb']


def test_variant_changes_are_dropped_on_cancel(tmp_path):
    dirs = _two_objects(tmp_path)
    pgs = _mesh(tmp_path / 'scans' / 'pgs.obj')
    answers = ['e', '1', 'v', 'a', str(pgs), 'r', '1', 'b', 'c', 'y', 's']
    _, saved = _run(tmp_path, dirs, answers)
    assert _suffixes(saved[0]) == ['ir', 'rgb']


def test_removing_variants(tmp_path, capsys):
    config = [_obj(variants=[
        {'suffix': 'rgb', 'obj': 'a.obj', 'default': True},
        {'suffix': 'ir', 'obj': 'b.obj'}, {'suffix': 'uv', 'obj': 'c.obj'}])]
    # Remove the default; then rename "uv", whose position has shifted; then
    # back out of one removal, do another, and fail to remove the last.
    answers = ['e', '1', 'v', 'r', '1', '2', '1', 'uv365', 'b', 'r', '', 'r', '1',
               'r', 'b', 'a', 's']
    _, saved = _run(tmp_path, [], answers, config)
    assert saved[0]['variants'] == [{'suffix': 'uv365', 'obj': 'c.obj',
                                     'default': True}]
    out = capsys.readouterr().out
    assert 'ir now opens first' in out and 'uv365 now opens first' in out
    assert '&variant=uv -> &variant=uv365' in out
    assert 'at least one variant' in out
    assert 'a/a_rgb.*, a/a_ir.*, a/a_uv.*' in out  # cleanup, when saved


def test_removed_file_can_be_added_back(tmp_path):
    dirs = _two_objects(tmp_path)
    ir = dirs[0] / 'frag01_ir.obj'
    answers = ['e', '1', 'v', 'r', '1', 'a', str(ir), 'b', 'a', 's']
    _, saved = _run(tmp_path, dirs, answers)
    assert _suffixes(saved[0]) == ['rgb', 'ir']


def test_second_ctrl_c_leaves_without_the_changes(tmp_path):
    ctrl_c = KeyboardInterrupt
    # Out of the editor, dropping only that object's edits...
    answers = ['e', '1', '3', 'Kept', 'a', 'e', '1', '3', 'Dropped',
               ctrl_c, ctrl_c, 's']
    _, saved = _run(tmp_path, [], answers, [_obj()])
    assert saved[0]['title'] == 'Kept'
    # ...and out of the program.
    code, saved = _run(tmp_path, [], ['e', '1', '3', 'Dropped', 'a',
                                      ctrl_c, ctrl_c], [_obj()])
    assert code == 0 and saved == [_obj()]


def test_ctrl_c_at_a_question_about_an_action_means_no(tmp_path):
    config = [_obj(group='A'), _obj('b')]
    answers = ['r', '1', KeyboardInterrupt, 'g', '1', '-', KeyboardInterrupt,
               's']
    _, saved = _run(tmp_path, [], answers, config)
    assert sorted(saved, key=lambda o: o['id']) == config


@pytest.mark.parametrize('short, expected', [
    ('Cr. 1', 'Cr. 2'), ('Recto', 'Recto'), (None, None)])
def test_changing_the_title_updates_a_proposed_name(tmp_path, short, expected):
    config = [_obj(title='P.Herc. 118, Cr. 1', group='P.Herc. 118',
                   shortTitle=short)]
    _, saved = _run(tmp_path, [], ['e', '1', '3', 'P.Herc. 118, Cr. 2', 'a',
                                   's'], config)
    assert saved[0].get('shortTitle') == expected


def test_titling_a_new_grouped_object_proposes_its_name(tmp_path):
    _, saved = _run(tmp_path, [_two_objects(tmp_path)[0], '--catalog-group',
                               'P.Herc. 118'],
                    ['e', '1', '3', 'P.Herc. 118, Cr. 1', 'a', 's'])
    assert saved[0]['shortTitle'] == 'Cr. 1'


def test_added_paths_expand_the_home_folder(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    _two_objects(tmp_path)
    _, saved = _run(tmp_path, [], ['a', '~/frag01', 's'])
    assert [o['id'] for o in saved] == ['frag01']


def test_output_that_is_a_folder_stops_with_a_message(tmp_path):
    with pytest.raises(SystemExit, match="it's a folder"):
        make_config.main(['-o', str(tmp_path)], _ui([]))


@pytest.mark.parametrize('new, prune', [('IR', False), ('infrared', True)])
def test_variant_rename_note_handles_a_change_of_case(tmp_path, capsys, new,
                                                      prune):
    config = [_obj(variants=[{'suffix': 'ir', 'obj': 'a.obj'}])]
    _run(tmp_path, [], ['e', '1', 'v', '1', '1', new, 'b', 'b', 'a', 's'],
         config)
    out = capsys.readouterr().out
    assert ('preppy --prune' in out) is prune
    assert ('Before rebuilding' in out) is not prune
    assert 'a/a_ir.*' in out


def test_adding_notes_config_files_missing_from_the_data_root(tmp_path, capsys):
    a, b = _two_objects(tmp_path)
    _run(tmp_path, [a, '--yes'])
    _run(tmp_path, [b, '--yes'])
    assert "can't find" not in capsys.readouterr().err
    out = tmp_path / 'config.json'
    make_config.main([str(b), '-o', str(out), '--data-root',
                      str(tmp_path / 'frag02'), '--yes'])
    assert "can't find 4 OBJ files the config" in capsys.readouterr().err


@pytest.mark.skipif(not hasattr(os, 'geteuid') or os.geteuid() == 0,
                    reason='needs folder permissions to apply')
def test_unwritable_folder_stops_before_the_menu(tmp_path):
    folder = tmp_path / 'locked'
    folder.mkdir()
    (folder / 'config.json').write_text(json.dumps([_obj()]))
    folder.chmod(0o555)
    try:
        with pytest.raises(SystemExit, match='permission denied'):
            make_config.main(['-o', str(folder / 'config.json')], _ui([]))
    finally:
        folder.chmod(0o755)


# --- Moving objects into another -----------------------------------------------

@pytest.mark.parametrize('names, args, expected', [
    # One folder per scan: every file has the same name.
    (['frag01_ir/mesh', 'frag01_rgb/mesh', 'frag01_uv/mesh'], [],
     ['mesh', 'ir', 'uv']),
    # The wrong separator: every file is an object of its own.
    (['f/frag01-ir', 'f/frag01-rgb', 'f/frag01-uv'], ['--group-by', 'name'],
     ['frag01-rgb', 'ir', 'uv']),
])
def test_wrongly_grouped_objects_move_into_one(tmp_path, names, args, expected):
    for name in names:
        _mesh(tmp_path / f'{name}.obj')
    _, saved = _run(tmp_path, [tmp_path, *args],
                    ['m', '1,3', '2', '', 'Infrared', '', '', 's'])
    assert len(saved) == 1 and cb.validate_config(saved) == []
    assert _suffixes(saved[0]) == expected
    assert [bool(v.get('default')) for v in saved[0]['variants']] == [
        True, False, False]
    assert [v.get('label') for v in saved[0]['variants']] == [
        None, 'Infrared', None]


def test_moved_variants_keep_their_ids_and_details(tmp_path):
    config = [
        _obj('a', title='a', credit='UK', date='2025'),
        _obj('b', title='b', credit='BnF', date='2025', nodataFill=None,
             variants=[{'suffix': 'rgb', 'obj': 'b.obj', 'default': True},
                       {'suffix': 'uv', 'obj': 'c.obj', 'label': 'UV',
                        'credit': 'Own'}])]
    config[1]['nodataFill'] = None  # off, which isn't the same as not set
    _, saved = _run(tmp_path, [], ['m', '2', '1', '', '', '', '', 's'],
                    config)
    assert saved[0]['variants'][1:] == [
        {'suffix': 'rgb-2', 'obj': 'b.obj', 'nodataFill': None,
         'credit': 'BnF'},
        {'suffix': 'uv', 'label': 'UV', 'obj': 'c.obj', 'nodataFill': None,
         'credit': 'Own'}]


def test_move_asks_before_losing_details(tmp_path, capsys):
    config = [_obj('a'), _obj('b', title='Papyrus', subtitle='Recto')]
    _, kept = _run(tmp_path, [], ['m', '2', '1', 'n', 'q'], config)
    assert kept == config
    out = capsys.readouterr().out
    assert 'b: title' in out and 'b: subtitle' in out
    _, saved = _run(tmp_path, [], ['m', '2', '1', 'y', 'ir', '', 's'], config)
    assert [_suffixes(o) for o in saved] == [['rgb', 'ir']]


def test_move_refuses_mixed_units(tmp_path, capsys):
    config = [_obj('a', title='a'), _obj('b', title='b', units='mm')]
    _, saved = _run(tmp_path, [], ['m', '2', '1', 'q'], config)
    assert saved == config
    assert 'measured in mm and a in cm' in capsys.readouterr().out


def test_move_can_be_backed_out_at_every_question(tmp_path, capsys):
    ctrl_c = KeyboardInterrupt
    config = [_obj('a', title='a'), _obj('b', title='b'), _obj('c', title='c')]
    answers = ['m', '', 'm', '2', '', 'm', '2,3', '1', 'ir', '', ctrl_c,
               'm', '2', '2', ctrl_c, ctrl_c]  # 2 can't move into itself
    code, saved = _run(tmp_path, [], answers, config)
    assert code == 0 and saved == config
    out = capsys.readouterr().out
    assert 'one of the objects being moved' in out
    assert 'Quit without saving' not in out


def test_moving_a_loaded_object_notes_the_cleanup(tmp_path, capsys):
    config = [_obj('a', title='a'), _obj('b', title='b', prefix='b-files')]
    _run(tmp_path, [], ['m', '2', '1', 'ir', '', 's'], config)
    out = capsys.readouterr().out
    assert 'b-files/' in out and '--remove b' in out
    _run(tmp_path, [*_two_objects(tmp_path), '--force'],
         ['m', '2', '1', '', '', '', '', 's'])
    assert '--remove' not in capsys.readouterr().out


def test_move_needs_another_object(tmp_path, capsys):
    _run(tmp_path, [], ['m', 'q'], [_obj()])
    assert 'no other object' in capsys.readouterr().out


# --- Moving variants out into an object of their own ---------------------------

def test_variants_move_out_of_a_wrongly_grouped_folder(tmp_path):
    for name in ('frag01_ir', 'frag01_rgb', 'frag02_ir', 'frag02_rgb'):
        _mesh(tmp_path / 'flat' / f'{name}.obj')
    answers = ['e', '1', 'v', 'm', '1-2', '', '', 'Infrared', '', '', 'b', 'a',
               's']
    _, saved = _run(tmp_path, [tmp_path / 'flat', '--catalog-group', 'Naples',
                               '--credit', 'UK', '--units', 'mm'], answers)
    assert cb.validate_config(saved) == []
    assert saved[0]['id'] == 'flat'
    assert saved[0]['variants'] == [
        {'suffix': 'frag02_ir', 'obj': 'flat/frag02_ir.obj', 'default': True},
        {'suffix': 'frag02_rgb', 'obj': 'flat/frag02_rgb.obj'}]
    assert saved[1] == {
        'id': 'frag01', 'title': 'frag01', 'group': 'Naples', 'credit': 'UK',
        'units': 'mm', 'variants': [
            {'suffix': 'ir', 'label': 'Infrared',
             'obj': 'flat/frag01_ir.obj', 'default': True},
            {'suffix': 'rgb', 'obj': 'flat/frag01_rgb.obj'}]}


def test_moving_in_and_back_out_restores_the_object(tmp_path):
    config = [_obj('frag01_rgb', title='frag01_rgb', credit='UK',
                   variants=[{'suffix': 'rgb', 'obj': 'frag01_rgb/m.obj',
                              'default': True}]),
              _obj('frag01_ir', title='frag01_ir', credit='BnF',
                   nodataFill='#FF7F00',
                   variants=[{'suffix': 'ir', 'obj': 'frag01_ir/m.obj',
                              'label': 'IR', 'default': True}])]
    answers = ['m', '2', '1', '', '', 'e', '1', 'v', 'm', '2', '', '', '', 'b',
               'a', 's']
    _, saved = _run(tmp_path, [], answers, config)
    assert saved == config


def test_moving_out_is_dropped_with_the_objects_other_edits(tmp_path):
    variants = [{'suffix': 'rgb', 'obj': 'a.obj', 'default': True},
                {'suffix': 'ir', 'obj': 'b.obj'}]
    config = [_obj(variants=variants)]
    ctrl_c = KeyboardInterrupt
    answers = ['e', '1', 'v', 'm', '2', 'new', '', '', 'b', 'c', 'y',  # cancel
               'e', '1', 'v', 'm', '2', 'new', '', ctrl_c, 'b', 'a',
               'q']
    code, saved = _run(tmp_path, [], answers, config)
    assert code == 0 and saved == config


def test_moved_out_object_id_is_reserved(tmp_path, capsys):
    variants = [{'suffix': s, 'obj': f'{s}.obj'} for s in ('x', 'y', 'z')]
    config = [_obj(variants=variants), _obj('b')]
    answers = ['e', '1', 'v', 'm', '3', 'A', 'b', 'new', '', '',
               'm', '2', 'NEW', 'new2', '', '', 'b', '1', 'new', 'a1', 'a', 's']
    _, saved = _run(tmp_path, [], answers, config)
    assert [o['id'] for o in saved] == ['a1', 'new', 'new2', 'b']
    assert capsys.readouterr().out.count('already used by another object') == 2


def test_an_object_keeps_at_least_one_variant_when_moving_out(tmp_path, capsys):
    variants = [{'suffix': s, 'obj': f'{s}.obj'} for s in ('x', 'y')]
    answers = ['e', '1', 'v', 'm', 'all', 'm', '', 'b', 'c', 'q']
    _, saved = _run(tmp_path, [], answers, [_obj(variants=variants)])
    assert saved == [_obj(variants=variants)]
    assert 'Leave at least one variant' in capsys.readouterr().out


# --- Details that belong to each scan -------------------------------------------

def _scan_details(config):
    """What preppy would use for each OBJ: credit, date and background color."""
    return {v['obj']: (v.get('credit', o.get('credit')),
                       v.get('date', o.get('date')),
                       resolve_nodata_fill(v, o, 'command-line color'))
            for o in config for v in o['variants']}


_UNSET = object()


@pytest.mark.parametrize('color_a, color_b', list(itertools.product(
    [_UNSET, None, '#FF7F00', '#00FF00'], repeat=2)))
@pytest.mark.parametrize('credit_a, credit_b', list(itertools.product(
    [_UNSET, 'UK', 'BnF'], repeat=2)))
def test_moves_never_change_a_scans_details(tmp_path, color_a, color_b,
                                            credit_a, credit_b):
    def obj(name, color, credit):
        fields = {'nodataFill': color, 'credit': credit, 'date': credit}
        return {**_obj(name, title=name),
                **{k: v for k, v in fields.items() if v is not _UNSET}}
    config = [obj('a', color_a, credit_a), obj('b', color_b, credit_b)]
    move_in = ['m', '2', '1', '', '']
    _, together = _run(tmp_path, [], [*move_in, 's'], config)
    assert len(together) == 1 and cb.validate_config(together) == []
    assert _scan_details(together) == _scan_details(config)
    _, apart = _run(tmp_path, [], ['e', '1', 'v', 'm', '2', '', '', '', 'b',
                                   'a', 's'], together)
    assert _scan_details(apart) == _scan_details(config)


def test_the_objects_description_covers_what_moves_in(tmp_path):
    config = [_obj('a', title='a', description='A fragment'),
              _obj('b', title='b')]
    _, saved = _run(tmp_path, [], ['m', '2', '1', '', '', 's'], config)
    assert saved[0]['description'] == 'A fragment'
    assert not any('description' in v for v in saved[0]['variants'])


def test_variant_editor_sets_details_per_variant(tmp_path, capsys):
    config = [_obj(credit='UK', nodataFill='#FF7F00', variants=[
        {'suffix': 'rgb', 'obj': 'a.obj', 'default': True},
        {'suffix': 'ir', 'obj': 'b.obj', 'date': '2020'}])]
    answers = ['e', '1', 'v', '2', '3', 'BnF', '4', '-', '5', 'FLIR', '7',
               'orange', 'OFF', 'b', 'b', 'a', 's']
    _, saved = _run(tmp_path, [], answers, config)
    assert saved[0]['variants'] == [
        {'suffix': 'rgb', 'obj': 'a.obj', 'default': True},
        {'suffix': 'ir', 'obj': 'b.obj', 'nodataFill': None, 'credit': 'BnF',
         'method': 'FLIR'}]
    out = capsys.readouterr().out
    assert "#FF7F00 (the object's)" in out
    assert 'UK (1 variant set separately: see V)' in out


def test_object_background_color_can_be_turned_off(tmp_path):
    _, saved = _run(tmp_path, [], ['e', '1', '11', 'off', 'a', 's'], [_obj()])
    assert saved[0]['nodataFill'] is None


def test_added_variant_takes_the_details_given_for_it(tmp_path, capsys):
    a, _ = _two_objects(tmp_path)
    _run(tmp_path, [a, '--nodata-fill', '#FF7F00', '--credit', 'UK', '--yes'])
    _mesh(a / 'frag01_pgs.obj')
    _run(tmp_path, [a, '--nodata-fill', '#00FF00', '--credit', 'UK', '--yes'])
    capsys.readouterr()
    _mesh(a / 'frag01_uv.obj')
    _, saved = _run(tmp_path, [a, '--yes'])
    pgs, uv = saved[0]['variants'][2:]
    assert pgs['nodataFill'] == '#00FF00' and 'credit' not in pgs
    assert 'nodataFill' not in uv
    assert "Uses frag01's background color, #FF7F00" in capsys.readouterr().out


def test_cleanup_spares_an_id_another_object_took_over(tmp_path, capsys):
    config = [_obj('frag01', title='frag01',
                   variants=[{'suffix': 'ir', 'obj': 'a.obj'}]),
              _obj('frag01_rgb', title='frag01_rgb')]
    answers = ['m', '1', '2', '', '', 'e', '1', '1', 'frag01', 'a', 's']
    _, saved = _run(tmp_path, [], answers, config)
    assert [o['id'] for o in saved] == ['frag01']
    out = capsys.readouterr().out
    assert 'delete from your output: frag01_rgb/' in out
    assert out.rstrip().endswith('--update <catalog>/ --remove frag01_rgb')


def test_removing_an_object_shows_its_cleanup(tmp_path, capsys):
    _run(tmp_path, [], ['r', '2', 'y', 's'], [_obj(), _obj('b')])
    out = capsys.readouterr().out
    assert 'delete from your output: b/' in out and '--remove b' in out


def test_null_fields_are_the_same_as_absent_ones(tmp_path):
    config = [_obj('a', title='a', credit='UK'),
              {**_obj('b', title='b'), 'credit': None, 'nodataFill': None}]
    _, saved = _run(tmp_path, [], ['m', '2', '1', '', '', 's'], config)
    assert _scan_details(saved) == _scan_details(config)


@pytest.mark.parametrize('units, warns', [('mm', True), ('cm', False)])
def test_joining_an_object_in_other_units_warns(tmp_path, capsys, units, warns):
    a, _ = _two_objects(tmp_path)
    _run(tmp_path, [a, '--yes'])
    _mesh(a / 'frag01_pgs.obj')
    _, saved = _run(tmp_path, [a, '--units', units, '--yes'])
    assert len(saved[0]['variants']) == 3
    assert ('measured in cm' in capsys.readouterr().err) is warns


@pytest.mark.parametrize('title', ['A > B', 'A>B'])
def test_group_title_containing_the_separator_is_kept(tmp_path, title):
    config = [_obj('a', group=title), _obj('b')]
    _, saved = _run(tmp_path, [], ['g', 'all', title, 's'], config)
    assert [o['group'] for o in saved] == [title, title]
    _, saved = _run(tmp_path, [], ['e', '1', '5', '', 'a', 's'], config)
    assert saved[0]['group'] == title


def test_command_line_group_reuses_a_title_containing_the_separator(tmp_path):
    config = [_obj('z', group='A>B')]
    _, saved = _run(tmp_path, [_two_objects(tmp_path)[0], '--catalog-group',
                               'A>B', '--yes'], config=config)
    assert [o['group'] for o in saved] == ['A>B', 'A>B']
    _, saved = _run(tmp_path, [tmp_path / 'frag02', '--catalog-group', 'C>D',
                               '--yes'], config=config)
    assert saved[1]['group'] == ['C', 'D']


def test_moving_out_keeps_the_variant_that_opens_first(tmp_path):
    variants = [{'suffix': 'uv', 'obj': 'uv.obj'},
                {'suffix': 'ir', 'obj': 'ir.obj'},
                {'suffix': 'rgb', 'obj': 'rgb.obj', 'default': True}]
    answers = ['e', '1', 'v', 'm', '2-3', 'new', '', '', '', '', 'b', 'a', 's']
    _, saved = _run(tmp_path, [], answers, [_obj(variants=variants)])
    assert [v.get('default') for v in saved[1]['variants']] == [None, True]


def test_files_typed_in_other_capitalization_are_still_skipped(tmp_path):
    _mesh(tmp_path / 'meshes' / 'frag01' / 'a.obj')
    if not (tmp_path / 'MESHES').exists():
        pytest.skip('file names here are case-sensitive')
    _, first = _run(tmp_path, [tmp_path / 'meshes', '--yes'])
    _, again = _run(tmp_path, [tmp_path / 'MESHES', '--yes'])
    assert again == first


def test_odd_paths_do_not_end_the_menu(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    write = make_config.manifest.write_json

    def fail_on_config(data, path):
        if path.name == 'config.json':
            raise OSError(28, 'No space left on device')
        return write(data, path)
    monkeypatch.setattr(make_config.manifest, 'write_json', fail_on_config)
    answers = ['e', '1', '3', 'Edited', 'a', 'a', 'x' * 300,
               's', '~config.json']
    code, _ = _run(tmp_path, [], answers, [_obj()])
    assert code == 0 and "Can't add these" in capsys.readouterr().out
    saved = json.loads((tmp_path / '~config.json').read_text())
    assert saved[0]['title'] == 'Edited'
