"""Unit tests for per-object manifest assembly (the widget's contract). Manifest
shape is easy to get subtly wrong — field pruning, the single-default invariant,
override pass-through — so it is covered thoroughly here.
"""

import json

import pytest

from preppy import manifest


def test_default_variant_index_explicit_and_fallback():
    variants = [{'suffix': 'rgb'}, {'suffix': 'ir', 'default': True}]
    assert manifest.default_variant_index(variants) == 1
    # No explicit default -> first variant.
    assert manifest.default_variant_index([{'suffix': 'rgb'}]) == 0
    # First explicit default wins.
    both = [{'suffix': 'a', 'default': True}, {'suffix': 'b', 'default': True}]
    assert manifest.default_variant_index(both) == 0


def test_default_variant_index_empty():
    with pytest.raises(ValueError, match='at least one variant'):
        manifest.default_variant_index([])


def test_variant_entry_minimal():
    e = manifest.variant_entry({'suffix': 'ir1050'}, 'o_ir1050.glb')
    assert e == {'id': 'ir1050', 'label': 'ir1050', 'uri': 'o_ir1050.glb'}
    assert 'default' not in e  # only present when set


def test_variant_entry_default_and_overrides():
    cfg = {'suffix': 'rgb', 'label': 'Spectral RGB', 'credit': 'X',
           'method': 'PGS', 'date': None}  # None override is dropped
    e = manifest.variant_entry(cfg, 'o_rgb.glb', default=True)
    assert e['id'] == 'rgb' and e['label'] == 'Spectral RGB'
    assert e['default'] is True
    assert e['credit'] == 'X' and e['method'] == 'PGS'
    assert 'date' not in e


def test_variant_entry_requires_suffix():
    with pytest.raises(KeyError, match='suffix'):
        manifest.variant_entry({'label': 'x'}, 'o.glb')


def test_build_manifest_shape_and_field_pruning():
    obj = {'id': 'OBJ', 'title': 'T', 'subtitle': 'Sub', 'inventory': 'INV',
           'description': None, 'units': 'mm', 'group': 'G',
           'shortTitle': 'S'}
    entries = [manifest.variant_entry({'suffix': 'rgb'}, 'OBJ_rgb.glb',
                                      default=True)]
    m = manifest.build_manifest(obj, entries)
    assert m['id'] == 'OBJ'
    assert m['title'] == 'T' and m['inventory'] == 'INV'
    assert m['subtitle'] == 'Sub'
    assert 'description' not in m          # None pruned
    assert 'group' not in m and 'shortTitle' not in m  # index.json only
    assert m['units'] == 'mm'              # honored over default
    assert m['variants'] == entries
    # id first, variants last.
    keys = list(m)
    assert keys[0] == 'id' and keys[-1] == 'variants'


def test_build_manifest_defaults_units_to_cm():
    entries = [manifest.variant_entry({'suffix': 'rgb'}, 'u.glb', default=True)]
    m = manifest.build_manifest({'id': 'OBJ'}, entries)
    assert m['units'] == manifest.DEFAULT_UNITS == 'cm'


def test_build_manifest_requires_exactly_one_default():
    two = [manifest.variant_entry({'suffix': 'a'}, 'a.glb', default=True),
           manifest.variant_entry({'suffix': 'b'}, 'b.glb', default=True)]
    with pytest.raises(ValueError, match='exactly one default'):
        manifest.build_manifest({'id': 'O'}, two)

    none = [manifest.variant_entry({'suffix': 'a'}, 'a.glb')]
    with pytest.raises(ValueError, match='exactly one default'):
        manifest.build_manifest({'id': 'O'}, none)


def test_build_manifest_requires_id_and_variants():
    with pytest.raises(KeyError, match='id'):
        manifest.build_manifest({}, [{'id': 'x', 'default': True}])
    with pytest.raises(ValueError, match='no variant entries'):
        manifest.build_manifest({'id': 'O'}, [])


def test_index_entry():
    e = manifest.index_entry('OBJ', 'Title', 'OBJ/manifest.json',
                             thumb='OBJ/OBJ_thumb.jpg')
    assert e == {'title': 'Title', 'object': 'OBJ',
                 'manifest': 'OBJ/manifest.json', 'thumb': 'OBJ/OBJ_thumb.jpg'}
    assert 'thumb' not in manifest.index_entry('OBJ', 'T', 'OBJ/manifest.json')


def test_group_path():
    assert manifest.group_path({'id': 'O'}) == ()
    assert manifest.group_path({'group': 'P.Herc. 118'}) == ('P.Herc. 118',)
    assert manifest.group_path({'group': ['A', 'B']}) == ('A', 'B')
    for bad in ('', [], ['A', ''], [1], 5):
        with pytest.raises(ValueError, match='invalid group'):
            manifest.group_path({'id': 'O', 'group': bad})


def leaf(oid, title=None):
    return manifest.index_entry(oid, title or oid, f'{oid}/manifest.json')


def test_build_index_groups_in_first_appearance_order():
    tree = manifest.build_index([
        (('P.Herc. 118',), leaf('C2', 'Cr. 2')),
        ((), leaf('Loose')),
        (('P.Herc. 118',), leaf('C1', 'Cr. 1')),
        (('Coll', 'Sub'), leaf('N')),
    ])
    assert tree == [
        {'title': 'P.Herc. 118', 'subitems': [leaf('C2', 'Cr. 2'),
                                             leaf('C1', 'Cr. 1')]},
        leaf('Loose'),
        {'title': 'Coll', 'subitems': [
            {'title': 'Sub', 'subitems': [leaf('N')]}]},
    ]
    # index_leaves walks it back to the same (path, leaf) pairs.
    assert [(p, l['object']) for p, l in manifest.index_leaves(tree)] == [
        (('P.Herc. 118',), 'C2'), (('P.Herc. 118',), 'C1'), ((), 'Loose'),
        (('Coll', 'Sub'), 'N')]


def test_index_leaves_rejects_malformed_nodes():
    with pytest.raises(ValueError, match='needs an "object"'):
        list(manifest.index_leaves([{'title': 'X'}]))
    with pytest.raises(ValueError, match='group without a title'):
        list(manifest.index_leaves([{'subitems': []}]))
    with pytest.raises(ValueError, match='a "title"'):
        list(manifest.index_leaves([{'object': 'A', 'manifest': 'A/m.json'}]))
    with pytest.raises(ValueError, match='list of "subitems"'):
        list(manifest.index_leaves([{'title': 'G', 'subitems': None}]))


def test_sort_index_natural_order_at_every_level():
    tree = manifest.build_index([
        (('P.Herc. 10',), leaf('A10', 'Cr. 10')),
        (('P.Herc. 10',), leaf('A2', 'Cr. 2')),
        (('P.Herc. 2',), leaf('B1', 'Cr. 1')),
    ])
    sorted_tree = manifest.sort_index(tree)
    assert [n['title'] for n in sorted_tree] == ['P.Herc. 2', 'P.Herc. 10']
    assert [l['title'] for l in sorted_tree[1]['subitems']] == ['Cr. 2',
                                                                'Cr. 10']


def test_write_json_roundtrip(tmp_path):
    data = {'id': 'OBJ', 'variants': [{'id': 'rgb'}]}
    out = manifest.write_json(data, tmp_path / 'sub' / 'manifest.json')
    assert out.exists()
    assert json.loads(out.read_text()) == data
    assert out.read_text().endswith('\n')


def test_failed_write_json_keeps_the_old_file(tmp_path):
    path = manifest.write_json({'old': 1}, tmp_path / 'index.json')
    with pytest.raises(TypeError):
        manifest.write_json({'new': 1, 'bad': object()}, path)
    assert json.loads(path.read_text()) == {'old': 1}
    assert [p.name for p in tmp_path.iterdir()] == ['index.json']
