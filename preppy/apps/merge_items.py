"""Merge separately-built catalogs into one.

Two input shapes, auto-detected:

* **output directories** (or their ``index.json``) — each per-object
  subdirectory is copied into the output directory and the ``index.json``
  catalog trees are merged into one. The object id is the merge key; groups
  with the same title merge.
  ``--update`` merges into an existing catalog in place (only the named
  sources move); ``--index-only`` merges the listings and copies nothing;
  ``--remove`` takes objects out.
* **legacy ``items.json`` files** — the deprecated Voyager document list, merged
  and de-duplicated in place (no assets involved).
"""

import argparse
import json
import shutil
from collections import OrderedDict
from operator import itemgetter
from pathlib import Path, PurePosixPath

from natsort import natsorted

from preppy import manifest

#: Stable name of the top-level archive listing in an output directory.
INDEX_NAME = 'index.json'


def merge_document_lists(a, b):
    """Merge two lists of documents"""
    return list(OrderedDict((frozenset(i.items()), i) for i in a + b).values())


def merge_duplicates(data, sort_key=None):
    """Remove duplicates from a mixed list of documents and document groups"""
    keyed = OrderedDict()
    for d in data:
        # Get the merge key
        is_group = 'subitems' in d.keys()
        key = f'{d["title"]}G' if is_group else f'{d["title"]}S'

        # Simple case, we've not seen this key before
        if key not in keyed.keys():
            if is_group:
                keyed[key] = d
            else:
                keyed[key] = [d]
            continue

        entry = keyed[key]
        # merge d['subitems] into entry['subitems']
        if is_group:
            entry['subitems'] = merge_document_lists(entry['subitems'],
                                                     d['subitems'])

        # remove duplicate single items
        else:
            keyed[key] = merge_document_lists(entry, [d])

    # Merge everything back into a mixed list
    data = []
    for item in keyed.values():
        if isinstance(item, list):
            if sort_key is not None:
                item = natsorted(item, key=itemgetter(*[sort_key]))
            data.extend(item)
        else:
            if sort_key is not None:
                item['subitems'] = natsorted(item['subitems'],
                                             key=itemgetter(*[sort_key]))
            data.append(item)
    return data


def get_num_docs(data):
    """Get the number of documents and groups in the mixed document list"""
    num_docs = 0
    num_groups = 0
    for d in data:
        if 'subitems' in d.keys():
            num_groups += 1
            num_docs += len(d['subitems'])
        else:
            num_docs += 1
    return num_docs, num_groups


def is_index_input(path):
    """True if ``path`` looks like an output directory (or its index.json)."""
    path = Path(path)
    return path.is_dir() or path.name == INDEX_NAME


def index_root(path):
    """The directory an index's ``manifest``/``thumb`` URIs resolve against.

    Accepts either the output directory or its ``index.json``.
    """
    path = Path(path)
    return path.parent if path.name == INDEX_NAME else path


def _count(n, singular):
    """``1 object`` / ``2 objects``."""
    return f'{n} {singular}{"" if n == 1 else "s"}'


def load_index(path):
    """Load an output directory's catalog; return ``(root_dir, placed)``.

    ``path`` is either the directory holding ``index.json`` or the file itself;
    ``root_dir`` is the directory the leaves' ``manifest``/``thumb`` URIs are
    relative to. ``placed`` lists each object leaf with its group path. The
    flat ``{"objects": [...]}`` index of earlier preppy releases is read as
    ungrouped objects.
    """
    root = index_root(path)
    index = root / INDEX_NAME
    if not index.is_file():
        raise FileNotFoundError(f"no {INDEX_NAME} in '{root}': give a folder "
                                f'preppy wrote, or its {INDEX_NAME}')

    try:
        with index.open(encoding='utf8') as f:
            data = json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ValueError(f"can't read '{index}': not valid JSON ({e})") \
            from None
    if isinstance(data, dict) and isinstance(data.get('objects'), list):
        data = [manifest.index_entry(o.get('id'), o.get('title') or o.get('id'),
                                     o.get('manifest'), thumb=o.get('thumb'))
                for o in data['objects']]
    if not isinstance(data, list):
        raise ValueError(f"'{index}' is not an index.json written by preppy "
                         f'(expected a list of groups and objects)')
    try:
        return index.parent, list(manifest.index_leaves(data))
    except ValueError as e:
        raise ValueError(f"'{index}': {e}") from None


def object_subdir(entry):
    """The per-object subdirectory a catalog leaf lives in.

    Only a plain relative folder name is accepted: the merge copies into and
    deletes this directory, so it must stay inside the catalog.
    """
    manifest_uri = entry['manifest']
    parts = PurePosixPath(manifest_uri).parts
    if (len(parts) < 2 or '://' in manifest_uri or parts[0] in ('/', '.', '..')
            or '..' in parts or '\\' in parts[0] or ':' in parts[0]):
        oid = entry.get('object')
        raise ValueError(
            f"can't merge object '{oid}': its manifest '{manifest_uri}' isn't "
            f"in an object folder of the catalog, such as "
            f"'{oid}/manifest.json'")
    return parts[0]


def plan_merge(sources, *, overwrite=False, base=None, remove=()):
    """Resolve the merge; return ``(planned, removed_dirs)``.

    ``planned`` lists ``(src_dir, subdir_name, path, leaf)`` for every object
    to list; each leaf keeps its group path. Duplicate object ids across
    sources are an error unless ``overwrite``, in which case the last source
    wins. Two different objects claiming the same subdirectory is always an
    error — one would clobber the other's assets. Folder names compare
    ignoring case, as they do on macOS and Windows.

    ``base`` is an existing catalog seeding the merge (an incremental update):
    its objects are planned with a ``src_dir`` of ``None`` — already in place,
    nothing to copy — and keep their position in the listing. A source
    redeclaring one replaces it without ``overwrite``; that is the point. A
    base that itself lists an id twice is an error.

    Objects whose id is in ``remove`` are left out; an id found nowhere is an
    error, and so is one a source provides in an update (adding and removing
    it at once). ``removed_dirs`` names the base's subdirectories left
    behind, unless a kept object uses the same one.
    """
    remove = set(remove)
    planned = OrderedDict()
    replaceable = set()
    found = set()
    vacated = []

    stages = [(base, True)] if base is not None else []
    stages += [(source, False) for source in sources]
    for source, is_base in stages:
        root, placed = load_index(source)
        for path, leaf in placed:
            oid = leaf['object']
            subdir = object_subdir(leaf)
            if oid in remove:
                if base is not None and not is_base:
                    raise ValueError(
                        f"'{oid}' is both in '{root}' and in --remove. To "
                        f"replace it with that copy, leave out --remove {oid}")
                found.add(oid)
                if is_base:
                    vacated.append(subdir)
                continue

            if is_base and oid in planned:
                raise ValueError(
                    f"the catalog in '{root}' lists object '{oid}' twice. "
                    f"Delete one of the entries from its {INDEX_NAME} first")
            if oid in planned and oid not in replaceable and not overwrite:
                raise ValueError(
                    f"duplicate object '{oid}': '{root}' has it too. Add "
                    f"--overwrite to keep the last source's copy")

            # A replaced object that moved folders frees its old one.
            prev = planned.get(oid)
            if (prev is not None and prev[0] is None
                    and prev[1].casefold() != subdir.casefold()):
                vacated.append(prev[1])
            src = None if is_base else root / subdir
            planned[oid] = (src, subdir, path, leaf)
            if is_base:
                replaceable.add(oid)
            else:
                replaceable.discard(oid)

    missing = sorted(remove - found)
    if missing:
        raise ValueError(f"can't remove {', '.join(map(repr, missing))}: no "
                         f'object has that ID in the catalog or the sources')
    # Compare the final folders, so one object can take over a folder another
    # moved out of, whichever is listed first.
    claimed = {}  # folder name, casefolded -> object id
    for oid, (_, subdir, _, _) in planned.items():
        owner = claimed.setdefault(subdir.casefold(), oid)
        if owner != oid:
            raise ValueError(f"objects '{owner}' and '{oid}' both use folder "
                             f"'{subdir}'")
    # Keep a folder a kept object uses, even under other capitalization:
    # on macOS and Windows it's the same folder.
    removed_dirs = [d for d in dict.fromkeys(vacated)
                    if d.casefold() not in claimed]
    return list(planned.values()), removed_dirs


def _check_sources_outside(sources, folders):
    """Refuse to replace or delete a folder that holds one of the sources."""
    for folder in filter(Path.exists, folders):
        for source in sources:
            root = index_root(source).resolve()
            if any(p.samefile(folder) for p in (root, *root.parents)):
                raise ValueError(
                    f"can't merge '{root}' here: object folder '{folder}' "
                    f'would replace it. Write to another folder')


def copy_object_dir(src, dst):
    """Copy an object's asset directory, replacing any existing one."""
    # Copy beside it first, so a failed copy leaves the old assets in place.
    tmp = dst.with_name(dst.name + '.merge-tmp')
    if tmp.exists():
        shutil.rmtree(tmp)
    try:
        shutil.copytree(src, tmp)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    if dst.exists():
        shutil.rmtree(dst)
    tmp.rename(dst)


def merge_output_dirs(sources, out_dir, *, overwrite=False, sort=False,
                      base=None, index_only=False, remove=()):
    """Merge output directories into ``out_dir``; return the merged tree.

    Copies every object's subdirectory, then writes the combined
    ``index.json``. Groups with the same title at the same level merge; with
    ``sort`` every level is natural-sorted by title, otherwise objects keep
    their source order. The plan is resolved up front, so a collision fails
    before anything is copied.

    ``base`` (normally ``out_dir`` itself) makes this an incremental update:
    only the sources' objects are copied and the rest of the catalog is left
    alone. ``index_only`` merges the listings and copies nothing, for a catalog
    whose assets are not reachable from here.

    ``remove`` lists object ids to take out: they are left out of the listing,
    and a base object's directory is deleted (not with ``index_only``).
    """
    out_dir = Path(out_dir)
    planned, removed_dirs = plan_merge(sources, overwrite=overwrite,
                                       base=base, remove=remove)

    out_dir.mkdir(parents=True, exist_ok=True)
    if not index_only:
        for src, subdir, _, _ in planned:
            if src is not None and not src.is_dir():
                raise FileNotFoundError(f"can't find object folder '{src}' "
                                        f'listed in its {INDEX_NAME}')
        # A source that is the output itself is already in place.
        copies = [(src, out_dir / subdir) for src, subdir, _, _ in planned
                  if src is not None
                  and src.resolve() != (out_dir / subdir).resolve()]
        _check_sources_outside(sources, [dst for _, dst in copies]
                               + [out_dir / d for d in removed_dirs])
        for src, dst in copies:
            copy_object_dir(src, dst)

    tree = manifest.build_index((path, leaf) for _, _, path, leaf in planned)
    if sort:
        tree = manifest.sort_index(tree)
    manifest.write_json(tree, out_dir / INDEX_NAME)
    # Delete last, so the listing never names a folder that's already gone.
    failed = []
    for folder in [] if index_only else [out_dir / d for d in removed_dirs]:
        try:
            if folder.exists():
                shutil.rmtree(folder)
        except OSError as e:
            failed.append(f"'{folder}' ({e.strerror or e})")
    if failed:
        raise OSError("the catalog's listing was updated, but these folders "
                      "couldn't be deleted, so delete them yourself: "
                      + ', '.join(failed))
    return tree


def merge_indexes(args):
    """``main`` handler for the output-directory merge."""
    base = args.update
    out_dir = index_root(base) if base else Path(args.output_file or 'merged')
    remove = args.remove or ()
    tree = merge_output_dirs(args.items, out_dir, overwrite=args.overwrite,
                             sort=args.sort, base=base,
                             index_only=args.index_only, remove=remove)
    count = sum(1 for _ in manifest.index_leaves(tree))
    target = out_dir / INDEX_NAME if args.index_only else out_dir
    done = [f'merged {_count(len(args.items), "source")}'] if args.items else []
    if remove:
        done.append(f'removed {_count(len(set(remove)), "object")}')
    print(f"{' and '.join(done).capitalize()}. The catalog in '{target}' now "
          f'lists {_count(count, "object")}.')


def merge_legacy_items(args):
    """``main`` handler for the deprecated items.json merge."""
    # Load everything into one list
    data = []
    for i in args.items:
        with Path(i).open() as in_file:
            new_data = json.load(in_file)
            if isinstance(new_data, list):
                data.extend(new_data)
            else:
                print(f'Warning: \'{i}\' is not a list. Ignoring.')

    num_docs, num_groups = get_num_docs(data)
    print(f'Loaded: {num_groups} group(s), {num_docs} documents(s)')

    # Sort the list
    sort_key = None
    if args.sort:
        sort_key = args.sort_key or 'title'
        print(f'Sorting by \'{sort_key}\'')
        data = natsorted(data, key=itemgetter(*[sort_key]))

    # Remove duplicates
    if args.merge_duplicates:
        print('Merging duplicates')
        data = merge_duplicates(data, sort_key)

    num_docs, num_groups = get_num_docs(data)
    print(f'Result: {num_groups} group(s), {num_docs} documents(s)')

    # Save the output
    output = args.output_file or 'merged.json'
    print(f'Writing to \'{output}\'')
    with Path(output).open('w', encoding='utf8') as of:
        json.dump(data, of, indent=2)
    print('Done')


EXAMPLES = '''\
examples:
  preppy-merge-items run1/ run2/ -o catalog/       # merge two builds into a new catalog
  preppy-merge-items new/ --update catalog/        # add or replace objects
  preppy-merge-items rebuilt/ --update catalog/ --remove frag01   # after renaming frag01
  preppy-merge-items --update catalog/ --remove frag01            # take an object out
'''


def main():
    parser = argparse.ArgumentParser(
        prog='preppy-merge-items',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description='Merge preppy output folders into one catalog for the '
                    'website, or add\nobjects to an existing catalog and remove '
                    'them. Also merges legacy\nitems.json files.',
        epilog=EXAMPLES)
    parser.add_argument('items', metavar='PATH', type=str, nargs='*',
                        help='preppy output folders (or their index.json) to '
                             'merge, or legacy items.json files. Leave them '
                             'out to only remove objects with --update and '
                             '--remove')
    parser.add_argument('-o', '--output-file', metavar='PATH', type=str,
                        default=None,
                        help='Folder to write the merged catalog to (default: '
                             'merged). Its index.json is replaced, so use '
                             '--update to add to an existing catalog. For '
                             'items.json files, the file to write (default: '
                             'merged.json)')
    parser.add_argument('--sort', default=True,
                        action=argparse.BooleanOptionalAction,
                        help='Sort the merged catalog by title within each '
                             'group, with numbers in order (P.Herc. 2 before '
                             'P.Herc. 10). items.json files are sorted by '
                             '--sort-key instead (default: on)')
    parser.add_argument('--sort-key', default=None, type=str,
                        choices=['title', 'document'],
                        help='items.json files only: the key to sort by '
                             '(default: title)')
    parser.add_argument('--overwrite', default=False, action='store_true',
                        help='When two sources have the same object ID, keep '
                             'the last source\'s copy instead of stopping')
    parser.add_argument('--update', metavar='CATALOG', type=str, default=None,
                        help='Add the sources\' objects to an existing catalog '
                             '(a folder or its index.json), replacing any with '
                             'the same ID and removing their old folders. '
                             'Other objects\' folders are kept as they are')
    parser.add_argument('--index-only', default=False, action='store_true',
                        help='Only merge the index.json listings; copy and '
                             'delete no object folders. Use it for a catalog '
                             'on another machine: point --update at a copy of '
                             'its index.json')
    parser.add_argument('--remove', metavar='ID', action='append',
                        help='Leave the object with this ID out of the merged '
                             'catalog; repeat for more. With --update, its '
                             'folder is deleted from the catalog too (not '
                             'with --index-only). Use it to drop an object\'s '
                             'old ID after renaming it')
    parser.add_argument('--merge-duplicates', default=True,
                        action=argparse.BooleanOptionalAction,
                        help='items.json files only: merge duplicate entries '
                             '(title and document match)')
    args = parser.parse_args()

    if args.update and args.output_file:
        parser.error('--update writes into the catalog you name, so leave '
                     'out -o')
    if not args.items and not (args.update and args.remove):
        parser.error('give the output folders to merge, or --update CATALOG '
                     'with --remove ID to only remove objects')
    missing = [i for i in args.items if not Path(i).exists()]
    if missing:
        parser.error(f"can't find {', '.join(repr(i) for i in missing)}")

    dir_only = (('--update', args.update), ('--index-only', args.index_only),
                ('--remove', args.remove))
    dir_flags = [flag for flag, given in dir_only if given]
    index_inputs = [is_index_input(i) for i in args.items]
    if all(index_inputs):
        if args.sort_key:
            parser.error('--sort-key only applies to items.json files; output '
                         'folders are sorted by title')
        try:
            merge_indexes(args)
        except (ValueError, OSError) as e:
            parser.error(str(e))
    elif any(index_inputs):
        parser.error("can't merge output folders and items.json files "
                     'together; merge each kind separately')
    elif dir_flags:
        verb = 'applies' if len(dir_flags) == 1 else 'apply'
        parser.error(f'{" and ".join(dir_flags)} only {verb} when merging '
                     f'output folders, not items.json files')
    else:
        merge_legacy_items(args)


if __name__ == '__main__':
    main()
