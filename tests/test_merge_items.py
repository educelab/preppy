"""Unit tests for the catalog merge tool. The directory merge moves real assets
around, so the collision rules (duplicate ids, shared subdirectories) and the
up-front plan — nothing is copied until the whole merge is known to be valid —
are what's covered here.
"""

import json
from pathlib import Path

import pytest

from preppy import manifest
from preppy.apps import merge_items


def make_output_dir(root, object_id, title=None, subdir=None, group=()):
    """Build a minimal preppy output directory with one object."""
    subdir = subdir or object_id
    obj_dir = root / subdir
    obj_dir.mkdir(parents=True)
    (obj_dir / 'manifest.json').write_text(json.dumps({'id': object_id}))
    (obj_dir / f'{object_id}_rgb.abc12345.glb').write_bytes(b'glb')
    leaf = manifest.index_entry(object_id, title or object_id,
                                f'{subdir}/manifest.json',
                                thumb=f'{subdir}/{object_id}_thumb.jpg')
    tree = manifest.build_index([(tuple(group), leaf)])
    (root / 'index.json').write_text(json.dumps(tree))
    return root


def ids(tree):
    """A catalog tree's object ids, in order."""
    return [leaf['object'] for _, leaf in manifest.index_leaves(tree)]


def titles(tree):
    """A catalog tree's object leaves as group-qualified titles, in order."""
    return [', '.join(path + (leaf['title'],))
            for path, leaf in manifest.index_leaves(tree)]


def test_is_index_input(tmp_path):
    d = tmp_path / 'out'
    d.mkdir()
    assert merge_items.is_index_input(d)
    assert merge_items.is_index_input(d / 'index.json')
    assert not merge_items.is_index_input(tmp_path / 'items.json')


def test_load_index_accepts_dir_or_file(tmp_path):
    make_output_dir(tmp_path / 'a', 'OBJ', group=['G'])
    root, placed = merge_items.load_index(tmp_path / 'a')
    assert root == tmp_path / 'a'
    assert placed[0][0] == ('G',) and placed[0][1]['object'] == 'OBJ'
    # The index.json itself resolves to the same root.
    assert merge_items.load_index(tmp_path / 'a' / 'index.json')[0] == root


def test_load_index_reads_the_old_flat_format(tmp_path):
    (tmp_path / 'index.json').write_text(json.dumps({'objects': [
        {'id': 'OBJ', 'title': 'Old', 'manifest': 'OBJ/manifest.json',
         'thumb': 'OBJ/OBJ_thumb.jpg'}]}))
    _, placed = merge_items.load_index(tmp_path)
    assert placed == [((), {'title': 'Old', 'object': 'OBJ',
                            'manifest': 'OBJ/manifest.json',
                            'thumb': 'OBJ/OBJ_thumb.jpg'})]


def test_load_index_rejects_missing_and_malformed(tmp_path):
    (tmp_path / 'empty').mkdir()
    with pytest.raises(FileNotFoundError, match='index.json'):
        merge_items.load_index(tmp_path / 'empty')

    bad = tmp_path / 'bad'
    bad.mkdir()
    (bad / 'index.json').write_text(json.dumps({'id': 'OBJ'}))
    with pytest.raises(ValueError, match='not an index.json'):
        merge_items.load_index(bad)
    (bad / 'index.json').write_text(json.dumps([{'title': 'OBJ'}]))
    with pytest.raises(ValueError, match='needs an "object"'):
        merge_items.load_index(bad)


def test_object_subdir_requires_a_subdirectory():
    assert merge_items.object_subdir({'manifest': 'OBJ/manifest.json'}) == 'OBJ'
    assert merge_items.object_subdir(
        {'manifest': 'voyager/OBJ/manifest.json'}) == 'voyager/OBJ'
    # The merge copies into and deletes this folder: it must stay inside.
    for outside in ('../OBJ/manifest.json', '/abs/OBJ/manifest.json',
                    'OBJ/../../x/manifest.json', '//host/OBJ/manifest.json',
                    'https://host/OBJ/manifest.json',
                    '..\\..\\x/manifest.json', 'C:foo/manifest.json'):
        with pytest.raises(ValueError, match="isn't in an object folder"):
            merge_items.object_subdir({'object': 'O', 'manifest': outside})
    with pytest.raises(ValueError, match="isn't in an object folder"):
        merge_items.object_subdir({'object': 'OBJ',
                                   'manifest': 'manifest.json'})


def test_merge_output_dirs_copies_assets_and_merges_index(tmp_path):
    a = make_output_dir(tmp_path / 'a', 'PHerc10Cr1', 'P.Herc. 10')
    b = make_output_dir(tmp_path / 'b', 'PHerc2Cr1', 'P.Herc. 2')
    out = tmp_path / 'merged'

    tree = merge_items.merge_output_dirs([a, b], out, sort=True)

    # Natural sort: 2 before 10.
    assert ids(tree) == ['PHerc2Cr1', 'PHerc10Cr1']
    assert json.loads((out / 'index.json').read_text()) == tree
    # Assets came along, and the relative uris still resolve.
    for _, leaf in manifest.index_leaves(tree):
        assert (out / leaf['manifest']).is_file()
        assert list((out / leaf['object']).glob('*.glb'))


def test_merge_output_dirs_unsorted_keeps_source_order(tmp_path):
    a = make_output_dir(tmp_path / 'a', 'B')
    b = make_output_dir(tmp_path / 'b', 'A')
    tree = merge_items.merge_output_dirs([a, b], tmp_path / 'out')
    assert ids(tree) == ['B', 'A']


def test_merge_output_dirs_merges_groups_by_title(tmp_path):
    a = make_output_dir(tmp_path / 'a', 'H118C2', 'Cr. 2', group=['P.Herc. 118'])
    b = make_output_dir(tmp_path / 'b', 'H10C1', 'Cr. 1', group=['P.Herc. 10'])
    c = make_output_dir(tmp_path / 'c', 'H118C1', 'Cr. 1', group=['P.Herc. 118'])
    d = make_output_dir(tmp_path / 'd', 'Loose')

    tree = merge_items.merge_output_dirs([a, b, c, d], tmp_path / 'out',
                                         sort=True)

    assert [n['title'] for n in tree] == ['Loose', 'P.Herc. 10',
                                          'P.Herc. 118']
    assert titles(tree) == ['Loose', 'P.Herc. 10, Cr. 1',
                            'P.Herc. 118, Cr. 1', 'P.Herc. 118, Cr. 2']


def test_merge_output_dirs_refuses_duplicate_ids(tmp_path):
    a = make_output_dir(tmp_path / 'a', 'OBJ')
    b = make_output_dir(tmp_path / 'b', 'OBJ')
    out = tmp_path / 'merged'
    with pytest.raises(ValueError, match='duplicate object'):
        merge_items.merge_output_dirs([a, b], out)
    assert not out.exists()  # planned up front: nothing was copied


def test_merge_output_dirs_overwrite_takes_last_source(tmp_path):
    a = make_output_dir(tmp_path / 'a', 'OBJ', 'Old')
    b = make_output_dir(tmp_path / 'b', 'OBJ', 'New')
    (b / 'OBJ' / 'OBJ_rgb.abc12345.glb').write_bytes(b'newer')
    out = tmp_path / 'merged'

    tree = merge_items.merge_output_dirs([a, b], out, overwrite=True)

    assert titles(tree) == ['New']
    assert (out / 'OBJ' / 'OBJ_rgb.abc12345.glb').read_bytes() == b'newer'


def test_merge_output_dirs_refuses_shared_subdir(tmp_path):
    a = make_output_dir(tmp_path / 'a', 'ONE', subdir='shared')
    b = make_output_dir(tmp_path / 'b', 'TWO', subdir='shared')
    with pytest.raises(ValueError, match='both use folder'):
        merge_items.merge_output_dirs([a, b], tmp_path / 'merged')


def test_merge_output_dirs_replaces_stale_object_dir(tmp_path):
    a = make_output_dir(tmp_path / 'a', 'OBJ')
    out = tmp_path / 'merged'
    stale = out / 'OBJ'
    stale.mkdir(parents=True)
    (stale / 'OBJ_rgb.deadbeef.glb').write_bytes(b'old generation')

    merge_items.merge_output_dirs([a], out)

    assert not (stale / 'OBJ_rgb.deadbeef.glb').exists()
    assert (stale / 'OBJ_rgb.abc12345.glb').is_file()


def test_index_root_accepts_dir_or_index_file(tmp_path):
    assert merge_items.index_root(tmp_path / 'cat') == tmp_path / 'cat'
    assert merge_items.index_root(tmp_path / 'cat' / 'index.json') == \
        tmp_path / 'cat'


def make_catalog(root, ids):
    """Build a merged catalog holding one object per id."""
    sources = [make_output_dir(root / f'src_{oid}', oid) for oid in ids]
    merge_items.merge_output_dirs(sources, root / 'catalog')
    return root / 'catalog'


def test_update_replaces_only_the_named_object(tmp_path):
    catalog = make_catalog(tmp_path, ['KEEP', 'STALE'])
    (catalog / 'KEEP' / 'untouched.txt').write_text('still here')
    new = make_output_dir(tmp_path / 'new', 'STALE', 'Rebuilt')
    (new / 'STALE' / 'STALE_rgb.abc12345.glb').write_bytes(b'newer')

    tree = merge_items.merge_output_dirs([new], catalog, base=catalog)

    # The base object keeps its entry, its position, and its assets.
    assert ids(tree) == ['KEEP', 'STALE']
    assert (catalog / 'KEEP' / 'untouched.txt').is_file()
    # The redeclared object was replaced without --overwrite.
    assert titles(tree) == ['KEEP', 'Rebuilt']
    assert (catalog / 'STALE' / 'STALE_rgb.abc12345.glb').read_bytes() == \
        b'newer'
    assert json.loads((catalog / 'index.json').read_text()) == tree


def test_update_moves_a_regrouped_object(tmp_path):
    catalog = make_catalog(tmp_path, ['A', 'B'])
    new = make_output_dir(tmp_path / 'new', 'B', group=['G'])

    tree = merge_items.merge_output_dirs([new], catalog, base=catalog)

    assert titles(tree) == ['A', 'G, B']


def test_update_appends_new_objects(tmp_path):
    catalog = make_catalog(tmp_path, ['A'])
    new = make_output_dir(tmp_path / 'new', 'B')

    tree = merge_items.merge_output_dirs([new], catalog, base=catalog)

    assert ids(tree) == ['A', 'B']
    assert (catalog / 'B' / 'manifest.json').is_file()


def test_update_still_refuses_duplicates_among_sources(tmp_path):
    catalog = make_catalog(tmp_path, ['OBJ'])
    a = make_output_dir(tmp_path / 'a', 'OBJ')
    b = make_output_dir(tmp_path / 'b', 'OBJ')
    with pytest.raises(ValueError, match='duplicate object'):
        merge_items.merge_output_dirs([a, b], catalog, base=catalog)


def test_update_refuses_subdir_claimed_by_another_object(tmp_path):
    catalog = make_catalog(tmp_path, ['ONE'])
    other = make_output_dir(tmp_path / 'other', 'TWO', subdir='ONE')
    with pytest.raises(ValueError, match='both use folder'):
        merge_items.merge_output_dirs([other], catalog, base=catalog)


def test_index_only_merges_listings_without_assets(tmp_path):
    # A catalog whose assets are elsewhere (a remote host): only its index.json
    # is reachable, and no source directory is copied.
    remote = tmp_path / 'remote'
    remote.mkdir()
    (remote / 'index.json').write_text(json.dumps(
        [{'title': 'A', 'object': 'A', 'manifest': 'A/manifest.json'}]))
    new = make_output_dir(tmp_path / 'new', 'B')

    tree = merge_items.merge_output_dirs([new], remote, base=remote,
                                         index_only=True)

    assert ids(tree) == ['A', 'B']
    assert not (remote / 'B').exists()
    assert json.loads((remote / 'index.json').read_text()) == tree


def test_index_only_accepts_an_index_file_as_the_source(tmp_path):
    a = make_output_dir(tmp_path / 'a', 'A')
    out = tmp_path / 'listing'
    tree = merge_items.merge_output_dirs([a / 'index.json'], out,
                                         index_only=True)
    assert ids(tree) == ['A']
    assert not (out / 'A').exists()


def test_merge_duplicates_legacy_items():
    data = [{'title': 'A', 'document': 'a.json'},
            {'title': 'A', 'document': 'a.json'},
            {'title': 'G', 'subitems': [{'title': 'S', 'document': 's.json'}]},
            {'title': 'G', 'subitems': [{'title': 'T', 'document': 't.json'}]}]
    merged = merge_items.merge_duplicates(data, 'title')
    assert merge_items.get_num_docs(merged) == (3, 1)


def test_remove_deletes_the_object_and_its_listing(tmp_path):
    catalog = make_catalog(tmp_path, ['KEEP', 'GONE'])
    tree = merge_items.merge_output_dirs([], catalog, base=catalog,
                                         remove=['GONE'])
    assert ids(tree) == ['KEEP']
    assert not (catalog / 'GONE').exists()
    assert (catalog / 'KEEP' / 'manifest.json').is_file()
    assert ids(json.loads((catalog / 'index.json').read_text())) == ['KEEP']


def test_remove_old_id_after_a_rename(tmp_path):
    catalog = make_catalog(tmp_path, ['frag01'])
    new = make_output_dir(tmp_path / 'new', 'fragment-01')
    tree = merge_items.merge_output_dirs([new], catalog, base=catalog,
                                         remove=['frag01'])
    assert ids(tree) == ['fragment-01']
    assert not (catalog / 'frag01').exists()
    assert (catalog / 'fragment-01' / 'manifest.json').is_file()


def test_remove_keeps_a_folder_the_renamed_object_still_uses(tmp_path):
    # Renaming an object with a prefix keeps its folder: the new id claims
    # it, so removing the old id must not be a collision or delete it.
    catalog = make_output_dir(tmp_path / 'catalog', 'OLD', subdir='pa')
    new = make_output_dir(tmp_path / 'new', 'NEW', subdir='pa')
    (new / 'pa' / 'pa_rgb.abc12345.glb').write_bytes(b'rebuilt')
    tree = merge_items.merge_output_dirs([new], catalog, base=catalog,
                                         remove=['OLD'])
    assert ids(tree) == ['NEW']
    assert (catalog / 'pa' / 'pa_rgb.abc12345.glb').read_bytes() == b'rebuilt'


def test_remove_unknown_id_changes_nothing(tmp_path):
    catalog = make_catalog(tmp_path, ['A', 'B'])
    before = (catalog / 'index.json').read_text()
    new = make_output_dir(tmp_path / 'new', 'C')
    with pytest.raises(ValueError, match="can't remove 'TYPO'"):
        merge_items.merge_output_dirs([new], catalog, base=catalog,
                                      remove=['A', 'TYPO'])
    assert (catalog / 'A').is_dir() and not (catalog / 'C').exists()
    assert (catalog / 'index.json').read_text() == before


def test_remove_with_index_only_keeps_assets(tmp_path):
    catalog = make_catalog(tmp_path, ['A', 'B'])
    tree = merge_items.merge_output_dirs([], catalog, base=catalog,
                                         remove=['B'], index_only=True)
    assert ids(tree) == ['A']
    assert (catalog / 'B').is_dir()


def test_remove_in_a_fresh_merge_leaves_the_source_out(tmp_path):
    a = make_output_dir(tmp_path / 'a', 'A')
    b = make_output_dir(tmp_path / 'b', 'B')
    out = tmp_path / 'out'
    tree = merge_items.merge_output_dirs([a, b], out, remove=['B'])
    assert ids(tree) == ['A']
    assert not (out / 'B').exists()
    assert (b / 'B').is_dir()  # sources are never touched


def _cli(monkeypatch, *argv):
    monkeypatch.setattr('sys.argv', ['preppy-merge-items', *map(str, argv)])
    merge_items.main()


def test_cli_remove_without_sources(tmp_path, monkeypatch, capsys):
    catalog = make_catalog(tmp_path, ['A', 'B'])
    _cli(monkeypatch, '--update', catalog, '--remove', 'B')
    assert capsys.readouterr().out.startswith(
        "Removed 1 object. The catalog in '")
    assert ids(json.loads((catalog / 'index.json').read_text())) == ['A']


def test_cli_remove_errors(tmp_path, monkeypatch, capsys):
    catalog = make_catalog(tmp_path, ['A'])
    (tmp_path / 'items.json').write_text('[]')
    for argv, message in (
            ((), 'or --update CATALOG with --remove'),
            (('--update', catalog), 'or --update CATALOG with --remove'),
            (('--update', catalog, '--remove', 'Z'), "can't remove 'Z'"),
            ((tmp_path / 'items.json', '--remove', 'A'),
             '--remove only applies when merging output folders'),
            ((catalog, tmp_path / 'buidl'), "can't find"),
            ((tmp_path / 'items.json', '--update', catalog, '--index-only'),
             '--update and --index-only only apply')):
        with pytest.raises(SystemExit):
            _cli(monkeypatch, *argv)
        assert message in capsys.readouterr().err


# Regression tests for the PR #4 code review findings.

def test_merge_into_one_of_its_sources_keeps_its_objects(tmp_path):
    a = make_output_dir(tmp_path / 'run1', 'A')
    b = make_output_dir(tmp_path / 'run2', 'B')
    tree = merge_items.merge_output_dirs([a, b], a)
    assert ids(tree) == ['A', 'B']
    assert (a / 'A' / 'manifest.json').is_file()
    assert (a / 'B' / 'manifest.json').is_file()


def test_update_frees_the_folder_of_an_object_that_moved(tmp_path):
    catalog = make_output_dir(tmp_path / 'catalog', 'A', subdir='X')
    moved = make_output_dir(tmp_path / 'moved', 'A', subdir='Y')
    tree = merge_items.merge_output_dirs([moved], catalog, base=catalog)
    assert [l['manifest'] for _, l in manifest.index_leaves(tree)] == [
        'Y/manifest.json']
    assert not (catalog / 'X').exists()

    # The freed folder can be claimed by another object.
    other = make_output_dir(tmp_path / 'other', 'C', subdir='X')
    tree = merge_items.merge_output_dirs([other], catalog, base=catalog)
    assert ids(tree) == ['A', 'C'] and (catalog / 'X').is_dir()


def test_failed_copy_leaves_the_old_assets(tmp_path, monkeypatch):
    catalog = make_catalog(tmp_path, ['A'])
    new = make_output_dir(tmp_path / 'new', 'A', 'Rebuilt')

    def full_disk(src, dst):
        (dst / 'partial').mkdir(parents=True)
        raise OSError('No space left on device')

    monkeypatch.setattr(merge_items.shutil, 'copytree', full_disk)
    with pytest.raises(OSError, match='No space'):
        merge_items.merge_output_dirs([new], catalog, base=catalog)
    assert (catalog / 'A' / 'manifest.json').is_file()
    assert sorted(p.name for p in catalog.iterdir()) == ['A', 'index.json']


# UX review findings.

def test_update_refuses_to_add_and_remove_the_same_id(tmp_path):
    # Removing an ID a source provides would drop the rebuilt copy too.
    catalog = make_output_dir(tmp_path / 'catalog', 'A', subdir='pa')
    moved = make_output_dir(tmp_path / 'moved', 'A', subdir='pb')
    with pytest.raises(ValueError, match='leave out --remove A'):
        merge_items.merge_output_dirs([moved], catalog, base=catalog,
                                      remove=['A'])
    assert (catalog / 'pa').is_dir()


def test_case_only_rename_keeps_the_new_folder(tmp_path):
    catalog = make_catalog(tmp_path, ['frag01'])
    new = make_output_dir(tmp_path / 'new', 'Frag01')
    tree = merge_items.merge_output_dirs([new], catalog, base=catalog,
                                         remove=['frag01'])
    assert [l['manifest'] for _, l in manifest.index_leaves(tree)] == [
        'Frag01/manifest.json']
    # Where names are case-sensitive, the old folder is another one: deleted.
    assert folders(catalog) == ['Frag01']


def test_folders_differing_only_in_case_collide(tmp_path):
    a = make_output_dir(tmp_path / 'a', 'ONE', subdir='obj')
    b = make_output_dir(tmp_path / 'b', 'TWO', subdir='OBJ')
    with pytest.raises(ValueError, match='both use folder'):
        merge_items.merge_output_dirs([a, b], tmp_path / 'merged')


def test_load_index_names_a_file_that_is_not_json(tmp_path):
    (tmp_path / 'index.json').write_text('{not json')
    with pytest.raises(ValueError, match="can't read .*index.json.*not valid"):
        merge_items.load_index(tmp_path)


def test_summary_uses_plurals(tmp_path, monkeypatch, capsys):
    a = make_output_dir(tmp_path / 'a', 'A')
    b = make_output_dir(tmp_path / 'b', 'B')
    _cli(monkeypatch, a, b, '-o', tmp_path / 'out')
    out = capsys.readouterr().out
    assert out.startswith('Merged 2 sources. The catalog in')
    assert out.rstrip().endswith('now lists 2 objects.')


def test_source_inside_a_replaced_folder_is_refused(tmp_path):
    # ./frag01 is the whole build, but also where object frag01 would go.
    run = make_output_dir(tmp_path / 'frag01', 'frag01')
    with pytest.raises(ValueError, match='would replace it'):
        merge_items.merge_output_dirs([run], tmp_path)
    assert (run / 'index.json').is_file()
    assert (run / 'frag01' / 'manifest.json').is_file()


def test_update_refuses_a_catalog_listing_an_id_twice(tmp_path):
    catalog = make_output_dir(tmp_path / 'catalog', 'A', subdir='p1')
    make_output_dir(catalog / 'x', 'A', subdir='p2')
    (catalog / 'x' / 'p2').rename(catalog / 'p2')
    tree = [json.loads((d / 'index.json').read_text())[0]
            for d in (catalog, catalog / 'x')]
    (catalog / 'index.json').write_text(json.dumps(tree))
    new = make_output_dir(tmp_path / 'new', 'B')
    with pytest.raises(ValueError, match="lists object 'A' twice"):
        merge_items.merge_output_dirs([new], catalog, base=catalog)
    assert (catalog / 'p1').is_dir() and (catalog / 'p2').is_dir()


@pytest.mark.parametrize('mover_first', [True, False])
def test_update_hands_a_folder_over_in_either_order(tmp_path, mover_first):
    catalog = make_output_dir(tmp_path / 'catalog', 'A', subdir='X')
    moved = make_output_dir(tmp_path / 'moved', 'A', subdir='Y')
    other = make_output_dir(tmp_path / 'other', 'C', subdir='X')
    sources = [moved, other] if mover_first else [other, moved]
    merge_items.merge_output_dirs(sources, catalog, base=catalog)
    assert json.loads((catalog / 'X' / 'manifest.json').read_text()) == {
        'id': 'C'}
    assert json.loads((catalog / 'Y' / 'manifest.json').read_text()) == {
        'id': 'A'}


def test_untitled_entry_stops_before_anything_is_copied(tmp_path):
    catalog = make_catalog(tmp_path, ['A'])
    (catalog / 'index.json').write_text(json.dumps(
        [{'object': 'A', 'manifest': 'A/manifest.json'}]))
    new = make_output_dir(tmp_path / 'new', 'B')
    with pytest.raises(ValueError, match='a "title"'):
        merge_items.merge_output_dirs([new], catalog, base=catalog, sort=True)
    assert not (catalog / 'B').exists()


def test_failed_delete_is_reported(tmp_path, monkeypatch):
    catalog = make_catalog(tmp_path, ['A', 'B'])

    def denied(path, ignore_errors=False):
        if not ignore_errors:
            raise PermissionError(13, 'Permission denied', str(path))

    monkeypatch.setattr(merge_items.shutil, 'rmtree', denied)
    with pytest.raises(OSError, match="couldn't be deleted.*Permission"):
        merge_items.merge_output_dirs([], catalog, base=catalog, remove=['B'])
    assert ids(json.loads((catalog / 'index.json').read_text())) == ['A']


# --- Catalogs laid out like herc-website's, and interrupted replacements -------

def make_site(root, ids):
    """A catalog that keeps its objects in voyager/<id>/."""
    sources = [make_output_dir(root / f'site_{oid}', oid,
                               subdir=f'voyager/{oid}') for oid in ids]
    merge_items.merge_output_dirs(sources, root / 'site')
    return root / 'site'


def folders(root):
    return sorted(str(p.parent.relative_to(root))
                  for p in root.rglob('manifest.json'))


def test_nested_catalog_update_touches_only_the_named_objects(tmp_path):
    site = make_site(tmp_path, ['A', 'B', 'C'])
    make_output_dir(site / 'voyager', 'unlisted')
    new = make_output_dir(tmp_path / 'new', 'A', 'Rebuilt',
                          subdir='voyager/A')
    tree = merge_items.merge_output_dirs([new], site, base=site, remove=['B'])
    assert titles(tree) == ['Rebuilt', 'C']
    assert folders(site) == ['voyager/A', 'voyager/C', 'voyager/unlisted']


def test_removing_the_only_listed_object_keeps_its_neighbors(tmp_path):
    site = make_site(tmp_path, ['A'])
    make_output_dir(site / 'voyager', 'unlisted')
    merge_items.merge_output_dirs([], site, base=site, remove=['A'])
    assert folders(site) == ['voyager/unlisted']


def test_an_object_inside_anothers_folder_is_refused(tmp_path):
    catalog = make_catalog(tmp_path, ['A'])
    inner = make_output_dir(tmp_path / 'new', 'B', subdir='a/B')
    with pytest.raises(ValueError, match="'B' is inside the folder of "
                                         "object 'A'"):
        merge_items.merge_output_dirs([inner], catalog, base=catalog)


def test_moving_into_its_own_old_folder_keeps_it(tmp_path):
    catalog = make_catalog(tmp_path, ['A'])
    inner = make_output_dir(tmp_path / 'new', 'A', subdir='A/v2')
    merge_items.merge_output_dirs([inner], catalog, base=catalog)
    assert (catalog / 'A' / 'v2' / 'manifest.json').is_file()


def test_update_deletes_the_old_folder_after_two_replacements(tmp_path):
    catalog = make_catalog(tmp_path, ['X'])
    same = make_output_dir(tmp_path / 'run1', 'X')
    moved = make_output_dir(tmp_path / 'run2', 'X', subdir='x2')
    merge_items.merge_output_dirs([same, moved], catalog, base=catalog,
                                  overwrite=True)
    assert folders(catalog) == ['x2']


def _host_elsewhere(catalog, object_id):
    """List ``object_id`` at a full URL."""
    index = catalog / 'index.json'
    tree = json.loads(index.read_text())
    for leaf in tree:
        if leaf['object'] == object_id:
            leaf['manifest'] = f'https://host/{object_id}/manifest.json'
    index.write_text(json.dumps(tree))


@pytest.mark.parametrize('index_only', [True, False])
def test_catalog_objects_at_full_urls_are_left_alone(tmp_path, index_only):
    catalog = make_catalog(tmp_path, ['A', 'B', 'C'])
    _host_elsewhere(catalog, 'A')
    _host_elsewhere(catalog, 'B')
    new = make_output_dir(tmp_path / 'new', 'D')
    tree = merge_items.merge_output_dirs([new], catalog, base=catalog,
                                         remove=['B'], index_only=index_only)
    assert ids(tree) == ['A', 'C', 'D']
    assert tree[0]['manifest'] == 'https://host/A/manifest.json'
    assert folders(catalog) == ['A', 'B', 'C'] + ['D'] * (not index_only)


def test_sources_at_full_urls_need_index_only(tmp_path):
    catalog = make_catalog(tmp_path, ['A'])
    new = make_output_dir(tmp_path / 'new', 'B')
    _host_elsewhere(new, 'B')
    with pytest.raises(ValueError, match="can't merge object 'B'"):
        merge_items.merge_output_dirs([new], catalog, base=catalog)
    tree = merge_items.merge_output_dirs([new], catalog, base=catalog,
                                         index_only=True)
    assert ids(tree) == ['A', 'B']


def test_replacing_survives_a_folder_that_cannot_be_deleted(tmp_path,
                                                            monkeypatch):
    catalog = make_catalog(tmp_path, ['A'])
    new = make_output_dir(tmp_path / 'new', 'A', 'Rebuilt')
    real = merge_items.shutil.rmtree

    def file_in_use(path, *args, **kwargs):
        (path / 'manifest.json').unlink()
        raise PermissionError(13, 'In use', str(path))

    monkeypatch.setattr(merge_items.shutil, 'rmtree', file_in_use)
    with pytest.raises(OSError, match="A.merge-old' .In use"):
        merge_items.merge_output_dirs([new], catalog, base=catalog)
    index = json.loads((catalog / 'index.json').read_text())
    assert titles(index) == ['Rebuilt'] and folders(catalog) == ['A']

    # The next merge clears what was left.
    monkeypatch.setattr(merge_items.shutil, 'rmtree', real)
    merge_items.merge_output_dirs([new], catalog, base=catalog)
    assert sorted(p.name for p in catalog.iterdir()) == ['A', 'index.json']


def test_old_assets_return_if_the_new_ones_cannot_move_in(tmp_path,
                                                          monkeypatch):
    catalog = make_catalog(tmp_path, ['A'])
    (catalog / 'A' / 'old.glb').write_bytes(b'old')
    new = make_output_dir(tmp_path / 'new', 'A')
    real = Path.rename

    def locked(self, target):
        if self.name.endswith('.merge-tmp'):
            raise PermissionError(13, 'In use', str(self))
        return real(self, target)

    monkeypatch.setattr(Path, 'rename', locked)
    with pytest.raises(PermissionError):
        merge_items.merge_output_dirs([new], catalog, base=catalog)
    assert (catalog / 'A' / 'old.glb').is_file()
    assert sorted(p.name for p in catalog.iterdir()) == ['A', 'index.json']


def test_replacing_or_removing_a_symlink_keeps_what_it_points_to(tmp_path):
    catalog = make_catalog(tmp_path, ['A', 'B'])
    for name in 'AB':
        (catalog / name).rename(tmp_path / f'store_{name}')
        (catalog / name).symlink_to(tmp_path / f'store_{name}')
    new = make_output_dir(tmp_path / 'new', 'A')
    merge_items.merge_output_dirs([new], catalog, base=catalog, remove=['B'])
    assert not (catalog / 'A').is_symlink() and folders(catalog) == ['A']
    assert not (catalog / 'B').is_symlink()
    for name in 'AB':
        assert (tmp_path / f'store_{name}' / 'manifest.json').is_file()


# --- Catalogs edited by hand ----------------------------------------------------

def test_update_keeps_fields_added_to_groups(tmp_path):
    catalog = make_catalog(tmp_path, ['A'])
    leaf = json.loads((catalog / 'index.json').read_text())[0]
    (catalog / 'index.json').write_text(json.dumps([
        {'title': 'Naples', 'note': 'outer', 'subitems': [
            {'title': 'P.Herc. 118', 'note': 'inner', 'subitems': [leaf]}]}]))
    new = make_output_dir(tmp_path / 'new', 'B', group=['Naples'])
    tree = merge_items.merge_output_dirs([new], catalog, base=catalog,
                                         sort=True)
    assert titles(tree) == ['Naples, B', 'Naples, P.Herc. 118, A']
    assert tree[0]['note'] == 'outer'
    assert tree[0]['subitems'][1]['note'] == 'inner'


def test_group_that_is_also_an_object_is_refused(tmp_path):
    catalog = make_catalog(tmp_path, ['A', 'B'])
    parent, child = json.loads((catalog / 'index.json').read_text())
    before = json.dumps([{**parent, 'subitems': [child]}])
    (catalog / 'index.json').write_text(before)
    new = make_output_dir(tmp_path / 'new', 'C')
    with pytest.raises(ValueError, match="'A' is also an object"):
        merge_items.merge_output_dirs([new], catalog, base=catalog)
    assert (catalog / 'index.json').read_text() == before


def test_remove_leaves_out_a_source_object_at_a_full_url(tmp_path):
    a = make_output_dir(tmp_path / 'a', 'A')
    b = make_output_dir(tmp_path / 'b', 'B')
    _host_elsewhere(b, 'B')
    tree = merge_items.merge_output_dirs([a, b], tmp_path / 'out',
                                         remove=['B'])
    assert ids(tree) == ['A']


@pytest.mark.parametrize('thumb, warns', [
    ('thumbs/A.jpg', True), ('A/A_thumb.jpg', False),
    ('https://host/A.jpg', False)])
def test_thumbnail_outside_the_object_folder_is_reported(tmp_path, capsys,
                                                         thumb, warns):
    a = make_output_dir(tmp_path / 'a', 'A')
    leaf = json.loads((a / 'index.json').read_text())[0]
    (a / 'index.json').write_text(json.dumps([{**leaf, 'thumb': thumb}]))
    merge_items.merge_output_dirs([a], tmp_path / 'out')
    assert ("weren't copied" in capsys.readouterr().err) is warns


def test_output_can_be_named_by_its_index_file(tmp_path, monkeypatch):
    a = make_output_dir(tmp_path / 'a', 'A')
    out = tmp_path / 'catalog'
    for _ in range(2):  # new, then existing
        _cli(monkeypatch, a, '-o', out / 'index.json')
        assert ids(json.loads((out / 'index.json').read_text())) == ['A']
        assert folders(out) == ['A']


def test_failed_copy_changes_no_other_object(tmp_path, monkeypatch):
    # C takes over A's old folder, but D doesn't fit: A must still be there.
    catalog = make_output_dir(tmp_path / 'catalog', 'A', subdir='X')
    sources = [make_output_dir(tmp_path / 'moved', 'A', subdir='Y'),
               make_output_dir(tmp_path / 'other', 'C', subdir='X'),
               make_output_dir(tmp_path / 'last', 'D')]
    real = merge_items.shutil.copytree

    def full_disk(src, dst):
        if src.name == 'D':
            raise OSError(28, 'No space left on device')
        return real(src, dst)

    monkeypatch.setattr(merge_items.shutil, 'copytree', full_disk)
    with pytest.raises(OSError, match='No space'):
        merge_items.merge_output_dirs(sources, catalog, base=catalog)
    assert json.loads((catalog / 'X' / 'manifest.json').read_text()) == {
        'id': 'A'}
    assert sorted(p.name for p in catalog.iterdir()) == ['X', 'index.json']


# --- Fifth review: folders that must survive, and merges that fail late ---------

def test_source_built_inside_the_catalog_is_not_deleted(tmp_path):
    # preppy -o site/voyager, then merged into site/: A would move to site/A.
    site = make_output_dir(tmp_path / 'site', 'A', subdir='voyager/A')
    leaf = manifest.index_entry('A', 'A', 'A/manifest.json')
    (site / 'voyager' / 'index.json').write_text(json.dumps([leaf]))
    with pytest.raises(ValueError, match='would replace it or delete it'):
        merge_items.merge_output_dirs([site / 'voyager'], site, base=site)
    assert folders(site) == ['voyager/A']


def test_a_folder_of_scans_is_not_replaced(tmp_path):
    # An object's ID is by default the name of the folder its scans are in.
    scan = tmp_path / 'frag01' / 'frag01_rgb.obj'
    scan.parent.mkdir()
    scan.write_text('v 0 0 0')
    run = make_output_dir(tmp_path / 'out', 'frag01')
    with pytest.raises(ValueError, match='it holds OBJ files'):
        merge_items.merge_output_dirs([run], tmp_path)
    assert scan.is_file() and not (tmp_path / 'index.json').exists()


def test_update_replaces_a_listed_folder_without_a_manifest(tmp_path):
    catalog = make_catalog(tmp_path, ['A'])
    (catalog / 'A' / 'manifest.json').rename(catalog / 'A' / 'scene.json')
    new = make_output_dir(tmp_path / 'new', 'A')
    merge_items.merge_output_dirs([new], catalog, base=catalog)
    assert folders(catalog) == ['A']


def test_writing_inside_a_source_object_is_refused(tmp_path):
    run = make_output_dir(tmp_path / 'run', 'A')
    with pytest.raises(ValueError, match='the folder to copy'):
        merge_items.merge_output_dirs([run], run / 'A' / 'merged')
    assert not (run / 'A' / 'merged').exists()


def test_source_object_without_its_manifest_is_refused(tmp_path):
    catalog = make_catalog(tmp_path, ['A'])
    new = make_output_dir(tmp_path / 'new', 'A')
    (new / 'A' / 'manifest.json').unlink()
    with pytest.raises(FileNotFoundError, match="can't find .*manifest.json"):
        merge_items.merge_output_dirs([new], catalog, base=catalog)
    assert folders(catalog) == ['A']


@pytest.mark.parametrize('failure', ['replace B', 'write the listing'])
def test_a_merge_that_fails_late_puts_everything_back(tmp_path, monkeypatch,
                                                      failure):
    catalog = make_catalog(tmp_path, ['A', 'B'])
    before = (catalog / 'index.json').read_text()
    sources = [make_output_dir(tmp_path / f'new_{oid}', oid, 'Rebuilt')
               for oid in ('A', 'B', 'C')]
    for oid in 'AB':
        (catalog / oid / 'old.glb').write_bytes(b'old')
    real = Path.rename

    def locked(self, target):
        if self == catalog / 'B':
            raise PermissionError(13, 'In use', str(self))
        return real(self, target)

    def full_disk(*_):
        raise OSError(28, 'No space left on device')

    if failure == 'replace B':
        monkeypatch.setattr(Path, 'rename', locked)
    else:
        monkeypatch.setattr(merge_items.manifest, 'write_json', full_disk)
    with pytest.raises(OSError):
        merge_items.merge_output_dirs(sources, catalog, base=catalog)
    assert (catalog / 'index.json').read_text() == before
    assert all((catalog / oid / 'old.glb').is_file() for oid in 'AB')
    assert sorted(p.name for p in catalog.iterdir()) == ['A', 'B',
                                                         'index.json']


def test_update_keeps_fields_added_to_objects(tmp_path):
    catalog = make_catalog(tmp_path, ['A'])
    leaf = json.loads((catalog / 'index.json').read_text())[0]
    (catalog / 'index.json').write_text(json.dumps([{**leaf, 'note': 'mine'}]))
    new = make_output_dir(tmp_path / 'new', 'A', 'Rebuilt')
    leaf = json.loads((new / 'index.json').read_text())[0]
    del leaf['thumb']
    (new / 'index.json').write_text(json.dumps([leaf]))
    tree = merge_items.merge_output_dirs([new], catalog, base=catalog)
    # The rebuilt object has no thumbnail, so the old one isn't listed.
    assert tree == [{**leaf, 'note': 'mine'}]


def test_update_keeps_empty_groups(tmp_path):
    catalog = make_catalog(tmp_path, ['A'])
    leaf = json.loads((catalog / 'index.json').read_text())[0]
    empty = {'title': 'Paris', 'note': 'soon', 'subitems': []}
    (catalog / 'index.json').write_text(json.dumps(
        [{'title': 'Naples', 'subitems': [leaf, empty]}]))
    new = make_output_dir(tmp_path / 'new', 'B', group=['Naples'])
    tree = merge_items.merge_output_dirs([new], catalog, base=catalog)
    assert ids(tree) == ['A', 'B'] and empty in tree[0]['subitems']


@pytest.mark.parametrize('contents', [['IMG_0001.jpg'],
                                      ['manifest.json', 'frag01_rgb.obj']])
def test_scans_are_never_replaced(tmp_path, contents):
    # Photos for photogrammetry, or OBJ files preppy built beside.
    for name in contents:
        (tmp_path / 'frag01').mkdir(exist_ok=True)
        (tmp_path / 'frag01' / name).write_text('{}')
    run = make_output_dir(tmp_path / 'out', 'frag01')
    with pytest.raises(ValueError, match="can't replace or delete"):
        merge_items.merge_output_dirs([run], tmp_path)
    assert sorted(p.name for p in (tmp_path / 'frag01').iterdir()) == sorted(
        contents)


def test_removing_an_object_keeps_scans_in_its_folder(tmp_path):
    catalog = make_catalog(tmp_path, ['A', 'B'])
    (catalog / 'B' / 'B_rgb.obj').write_text('v 0 0 0')
    with pytest.raises(ValueError, match='it holds OBJ files'):
        merge_items.merge_output_dirs([], catalog, base=catalog,
                                      remove=['B'])
    assert (catalog / 'B' / 'B_rgb.obj').is_file()


def test_a_build_with_objects_dir_keeps_the_catalogs_layout(tmp_path):
    # preppy --objects-dir voyager writes voyager/<id>/ and links to it.
    site = make_site(tmp_path, ['A', 'B'])
    new = make_output_dir(tmp_path / 'new', 'A', 'Rebuilt',
                          subdir='voyager/A')
    tree = merge_items.merge_output_dirs([new], site, base=site)
    assert titles(tree) == ['Rebuilt', 'B']
    assert folders(site) == ['voyager/A', 'voyager/B']
