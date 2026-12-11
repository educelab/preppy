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
                    yes=True, append=False, force=False, edit=False,
                    catalog_group=None, credit=None, date=None,
                    nodata_fill=None, units=None)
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
        'Fragment 1', '', '',        # title, subtitle, catalog group (skip)
        'INV-1', '',                 # inventory, description (skip)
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
    answers = ['', '', '', '', '', '', '', '', '',  # object fields: defaults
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


# Catalog groups, --edit, and the terminal prompts.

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
    for bad in ('0', '5', 'x', '2-1'):
        with pytest.raises(ValueError):
            make_config._parse_picks(bad, 4)


def test_run_asks_for_group_and_carries_it_forward(tmp_path):
    _mesh(tmp_path / 'c1' / 'c1.obj')
    _mesh(tmp_path / 'c2' / 'c2.obj')
    answers = [
        '', 'P.Herc. 118, Cr. 1', '',  # id, title, subtitle
        'Coll > ', 'P.Herc. 118',      # group: empty level refused, then set
        '',                            # name in group: proposed "Cr. 1"
        '', '', '', '', '',            # inventory .. color
        '', '',                        # variant ID, name
        '', 'P.Herc. 118, Cr. 2', '',  # object 2: id, title, subtitle
        '', '',                        # group carried forward, name proposed
        '', '', '', '', '', '', '',
    ]
    config = make_config.run(_args([tmp_path], tmp_path, yes=False),
                             _scripted(answers))
    assert [(o['group'], o['shortTitle']) for o in config] == [
        ('P.Herc. 118', 'Cr. 1'), ('P.Herc. 118', 'Cr. 2')]
    assert list(config[0]) == ['id', 'title', 'group', 'shortTitle',
                               'variants']


def test_run_catalog_group_default_with_yes(tmp_path):
    _mesh(tmp_path / 'c1' / 'c1.obj')
    config = make_config.run(
        _args([tmp_path], tmp_path, catalog_group='Coll > P.Herc. 118'),
        _yes())
    # The title (the id) doesn't start with the group, so no shortTitle.
    assert config[0]['group'] == ['Coll', 'P.Herc. 118']
    assert 'shortTitle' not in config[0]


def _existing(tmp_path, objects):
    (tmp_path / 'config.json').write_text(json.dumps(objects))


def test_edit_reviews_picked_objects_and_fields(tmp_path):
    var = {'suffix': 'rgb', 'obj': 'a/rgb.obj', 'default': True,
           'method': 'RTI'}
    _existing(tmp_path, [
        {'id': 'A', 'prefix': 'pa', 'title': 'P.Herc. 1, Cr. 1',
         'credit': 'C', 'variants': [var]},
        {'id': 'B', 'title': 'P.Herc. 1, Cr. 2', 'variants': [var]}])
    answers = ['all',        # objects to review
               '3',          # fields: catalog group only
               'P.Herc. 1', '',   # A: group, name in group (proposed)
               '', '']            # B: group carried forward, name proposed
    config = make_config.run(_args([], tmp_path, yes=False, edit=True),
                             _scripted(answers))
    assert config[0] == {'id': 'A', 'prefix': 'pa',
                         'title': 'P.Herc. 1, Cr. 1', 'group': 'P.Herc. 1',
                         'shortTitle': 'Cr. 1', 'credit': 'C',
                         'variants': [var]}
    assert (config[1]['group'], config[1]['shortTitle']) == ('P.Herc. 1',
                                                             'Cr. 2')


def test_edit_keeps_values_and_variant_fields_on_enter(tmp_path):
    var = {'suffix': 'rgb', 'label': 'RGB', 'obj': 'a/rgb.obj',
           'default': True, 'method': 'RTI'}
    obj = {'id': 'A', 'title': 'T', 'subtitle': 'S', 'group': ['G', 'H'],
           'shortTitle': 'Short', 'inventory': 'I', 'credit': 'C',
           'variants': [var]}
    _existing(tmp_path, [obj])
    answers = ['1', 'all'] + [''] * 20
    config = make_config.run(_args([], tmp_path, yes=False, edit=True),
                             _scripted(answers))
    assert config == [obj]


def test_edit_with_yes_groups_only_ungrouped_objects(tmp_path):
    var = {'suffix': 'rgb', 'obj': 'a.obj'}
    _existing(tmp_path, [
        {'id': 'A', 'title': 'A', 'variants': [var]},
        {'id': 'B', 'title': 'B', 'group': 'Kept', 'variants': [var]}])
    config = make_config.run(
        _args([], tmp_path, edit=True, catalog_group='New'), _yes())
    assert [o['group'] for o in config] == ['New', 'Kept']


def test_edit_then_add_new_objects(tmp_path):
    _existing(tmp_path, [{'id': 'A', 'title': 'A',
                          'variants': [{'suffix': 's', 'obj': 'x.obj'}]}])
    _mesh(tmp_path / 'b' / 'm.obj')
    config = make_config.run(_args([tmp_path / 'b'], tmp_path, edit=True),
                             _yes())
    assert [o['id'] for o in config] == ['A', 'b']


def test_edit_needs_an_existing_config(tmp_path):
    with pytest.raises(SystemExit, match='nothing to edit'):
        make_config.run(_args([], tmp_path, edit=True), _yes())
    with pytest.raises(SystemExit, match='or --edit'):
        make_config.run(_args([], tmp_path), _yes())


class _FakeQuestion:
    def __init__(self, answer):
        self.answer = answer

    def unsafe_ask(self):
        return self.answer


class _FakeQuestionary:
    """Records each questionary call and answers from a script."""

    def __init__(self, answers):
        self.answers = iter(answers)
        self.calls = []

    def Choice(self, title, value=None, checked=False):
        return (title, value, checked)

    def _question(self, kind, *args, **kwargs):
        self.calls.append((kind, args, kwargs))
        return _FakeQuestion(next(self.answers))

    def text(self, *args, **kwargs):
        return self._question('text', *args, **kwargs)

    def autocomplete(self, *args, **kwargs):
        return self._question('autocomplete', *args, **kwargs)

    def select(self, *args, **kwargs):
        return self._question('select', *args, **kwargs)

    def checkbox(self, *args, **kwargs):
        return self._question('checkbox', *args, **kwargs)


def test_terminal_prompter_uses_questionary_widgets(tmp_path):
    pytest.importorskip('questionary')
    prompter = make_config.TerminalPrompter()
    fake = prompter.q = _FakeQuestionary(['edited', '', 'G', 1, [0]])

    assert prompter.ask('Title', 'proposed', required=True) == 'edited'
    assert prompter.ask('Subtitle', 'proposed') is None  # deleted: cleared
    assert prompter.ask('Catalog group', suggestions=['G']) == 'G'
    assert prompter.choose('Opens first', ['a', 'b']) == 1
    assert prompter.choose_many('Objects', ['a', 'b']) == [0]

    kinds = [kind for kind, _, _ in fake.calls]
    assert kinds == ['text', 'text', 'autocomplete', 'select', 'checkbox']
    assert fake.calls[0][2]['default'] == 'proposed'  # pre-filled, editable
    assert fake.calls[2][1][1] == ['G']               # completion choices


def test_make_prompter_plain_when_not_a_terminal(monkeypatch):
    monkeypatch.setattr('sys.stdin.isatty', lambda: False, raising=False)
    assert type(make_config.make_prompter(False)) is make_config.Prompter
    assert make_config.make_prompter(True).assume_yes


def test_edit_renames_an_object_and_notes_what_changes(tmp_path, capsys):
    var = {'suffix': 'ir', 'obj': 'a/ir.obj', 'default': True}
    _existing(tmp_path, [{'id': 'frag01', 'title': 'F', 'variants': [var]},
                         {'id': 'B', 'title': 'B', 'variants': [var]}])
    answers = ['1', '1, 6',            # object 1; ID and variants
               'B', 'b', 'fragment-01',  # taken, case clash, then accepted
               'IR', 'infrared', '']   # variant: renamed, name
    config = make_config.run(_args([], tmp_path, yes=False, edit=True),
                             _scripted(answers))
    assert config[0]['id'] == 'fragment-01'
    assert config[0]['variants'] == [{'suffix': 'IR', 'label': 'infrared',
                                      'obj': 'a/ir.obj', 'default': True}]
    out = capsys.readouterr().out
    assert 'already used by another object' in out
    assert 'only in capitalization' in out
    assert 'frag01/ -> fragment-01/' in out
    assert '?object=frag01 -> ?object=fragment-01' in out
    assert '--remove frag01' in out
    assert 'fragment-01_ir.* -> fragment-01_IR.*' in out
    assert '&variant=ir -> &variant=IR' in out


def test_edit_rename_with_prefix_asks_for_the_folder(tmp_path, capsys):
    var = {'suffix': 'ir', 'obj': 'a.obj'}
    _existing(tmp_path, [{'id': 'A', 'prefix': 'pa', 'title': 'A',
                          'variants': [var]},
                         {'id': 'B', 'title': 'B', 'variants': [var]}])
    answers = ['1', '1',
               'A2',          # new ID; the folder is set by prefix
               'B', 'pa2']    # folder: B's is taken, then accepted
    config = make_config.run(_args([], tmp_path, yes=False, edit=True),
                             _scripted(answers))
    assert (config[0]['id'], config[0]['prefix']) == ('A2', 'pa2')
    out = capsys.readouterr().out
    assert 'pa/ -> pa2/' in out and '?object=A -> ?object=A2' in out


def test_edit_keeping_the_id_prints_no_note(tmp_path, capsys):
    _existing(tmp_path, [{'id': 'A', 'title': 'A',
                          'variants': [{'suffix': 'ir', 'obj': 'a.obj'}]}])
    make_config.run(_args([], tmp_path, yes=False, edit=True),
                    _scripted(['1', '1', '']))
    assert 'Note:' not in capsys.readouterr().out


# Regression tests for the PR #4 code review findings.

def test_edit_yes_catalog_group_is_not_replaced_by_a_kept_group(tmp_path):
    var = {'suffix': 'rgb', 'obj': 'a.obj'}
    _existing(tmp_path, [
        {'id': 'A', 'title': 'A', 'group': 'X', 'variants': [var]},
        {'id': 'B', 'title': 'B', 'variants': [var]}])
    config = make_config.run(
        _args([], tmp_path, edit=True, catalog_group='P.Herc. 118'), _yes())
    assert [o['group'] for o in config] == ['X', 'P.Herc. 118']


def test_edit_keeps_the_listing_name_of_a_grouped_object(tmp_path):
    obj = {'id': 'A', 'title': 'X, Cr. 1', 'group': 'X',
           'variants': [{'suffix': 'rgb', 'obj': 'a.obj'}]}
    _existing(tmp_path, [obj])
    config = make_config.run(_args([], tmp_path, edit=True), _yes())
    assert 'shortTitle' not in config[0]


# UX review findings: the rename note's next steps.

def test_rename_steps_match_what_changed():
    steps = make_config._rename_steps
    folder_only = steps('A', 'A', 'pa', 'pb')
    assert 'delete pa/ from your output' in folder_only
    assert '--remove' not in folder_only and '--update <catalog>/' in folder_only

    id_only = steps('A', 'A2', 'pa', 'pa')
    assert 'delete' not in id_only and '--remove A' in id_only

    case_only = steps('frag01', 'Frag01', 'frag01', 'Frag01')
    assert 'delete' not in case_only and '--remove frag01' in case_only
