"""Manifest builder: the viewer-native, per-object descriptor that replaces the
Voyager ``items.json`` + ``*.svx.json`` pair (ADR-0002, amended).

The ``<dri-viewer>`` widget consumes **one manifest per object** (one scene):
object-level metadata (``title``, ``subtitle``, ``inventory``,
``description``, ``credit``, ``date``, ``units``) plus a flat ``variants[]``, each a self-contained glb
referenced by ``uri`` with a stable ``id`` (the variant ``suffix``, used for
deep-linking) and a display ``label``. Exactly one variant is flagged
``default``. Variants may carry per-variant provenance overrides (``credit``,
``date``, ``method``, ``description``).

An optional ``index.json`` lists objects for a host archive UI as a catalog
tree: groups (``{title, subitems}``) holding object leaves (``{title, object,
manifest, thumb}``), the shape the host sites build their sidebars from. The
widget does not require it.

Builders are pure dict factories (no I/O) so they unit-test without the
toolchain; :func:`write_json` is the only side-effecting helper.
"""

import contextlib
import json
import os
import shutil
from pathlib import Path
from typing import (Dict, Iterable, Iterator, List, Mapping, Optional,
                    Sequence, Tuple, Union)

from natsort import natsorted

PathLike = Union[str, Path]
#: An object's catalog groups, outermost first.
GroupPath = Tuple[str, ...]

#: Default measurement units for a scene (spike: geometry is in cm).
DEFAULT_UNITS = 'cm'

#: Object-level metadata copied verbatim into the manifest, in manifest order.
#: ``id`` and ``units`` are handled explicitly; ``variants`` is appended last.
OBJECT_META_FIELDS = ('title', 'titles', 'subtitle', 'inventory',
                      'description', 'credit', 'date')

#: Optional per-variant provenance overrides copied into a variant entry.
VARIANT_OVERRIDE_FIELDS = ('credit', 'date', 'method', 'description')


def object_units(object_cfg: Mapping) -> str:
    """The units an object is measured in."""
    return object_cfg.get('units') or DEFAULT_UNITS


def default_variant_index(variants: Sequence[Mapping]) -> int:
    """Return the index of the variant to mark ``default``.

    The first variant whose config sets ``"default": true`` wins; if none do,
    the first variant is the default. Raises if ``variants`` is empty.
    """
    if not variants:
        raise ValueError('an object must declare at least one variant')
    for i, v in enumerate(variants):
        if v.get('default'):
            return i
    return 0


def variant_entry(variant_cfg: Mapping, uri: str, *,
                  default: bool = False) -> Dict:
    """Build one manifest ``variants[]`` entry.

    ``id`` is the variant's stable ``suffix`` (deep-link / selection key),
    ``label`` its display name (falls back to the suffix), ``uri`` the emitted
    self-contained glb. ``default`` adds ``"default": true`` only when set (the
    non-default entries omit the key). Present, non-null override fields
    (:data:`VARIANT_OVERRIDE_FIELDS`) are copied through.
    """
    try:
        vid = variant_cfg['suffix']
    except KeyError:
        raise KeyError("variant config requires a 'suffix'")

    entry: Dict = {
        'id': vid,
        'label': variant_cfg.get('label', vid),
        'uri': uri,
    }
    if default:
        entry['default'] = True
    for field in VARIANT_OVERRIDE_FIELDS:
        val = variant_cfg.get(field)
        if val is not None:
            entry[field] = val
    return entry


def build_manifest(object_cfg: Mapping,
                   variant_entries: Sequence[Mapping]) -> Dict:
    """Assemble the per-object manifest dict.

    Copies present, non-null object metadata (:data:`OBJECT_META_FIELDS`) from
    ``object_cfg``, defaults ``units`` to :data:`DEFAULT_UNITS`, and appends the
    already-built ``variant_entries``. Requires an ``id`` and at least one
    variant; exactly one variant should be flagged ``default`` (see
    :func:`default_variant_index`).
    """
    try:
        oid = object_cfg['id']
    except KeyError:
        raise KeyError("object config requires an 'id'")
    if not variant_entries:
        raise ValueError(f"object {oid!r} has no variant entries")

    manifest: Dict = {'id': oid}
    for field in OBJECT_META_FIELDS:
        val = object_cfg.get(field)
        if val is not None:
            manifest[field] = val
    manifest['units'] = object_units(object_cfg)
    manifest['variants'] = list(variant_entries)

    defaults = [v for v in variant_entries if v.get('default')]
    if len(defaults) != 1:
        raise ValueError(
            f"object {oid!r} must have exactly one default variant, "
            f"got {len(defaults)}")
    return manifest


def index_entry(object_id: str, title: str, manifest_uri: str, *,
                thumb: Optional[str] = None) -> Dict:
    """Build one object leaf of the ``index.json`` catalog tree.

    ``title`` is the object's name within its group (``shortTitle``, else its
    full title); a host shows the group titles and this joined as one label.
    """
    entry: Dict = {'title': title, 'object': object_id,
                   'manifest': manifest_uri}
    if thumb is not None:
        entry['thumb'] = thumb
    return entry


def group_path(object_cfg: Mapping) -> GroupPath:
    """An object's catalog groups, outermost first; ``()`` when ungrouped.

    ``group`` is one group title or a list of them for nested groups.
    """
    group = object_cfg.get('group')
    if group is None:
        return ()
    path = (group,) if isinstance(group, str) else group
    if (not isinstance(path, (list, tuple)) or not path
            or not all(isinstance(t, str) and t for t in path)):
        raise ValueError(f"object {object_cfg.get('id')!r} has an invalid "
                         f"group {group!r}: use a title or a list of titles, "
                         f"none of them empty")
    return tuple(path)


def build_index(placed: Iterable[Tuple[GroupPath, Optional[Mapping]]], *,
                group_fields: Optional[Mapping[GroupPath, Mapping]] = None
                ) -> List[Dict]:
    """Build the ``index.json`` catalog tree from ``(group path, leaf)`` pairs.

    Groups are ``{title, subitems}`` and appear where their first object does;
    objects keep their given order within each group. A leaf of ``None`` only
    adds its group, empty if nothing else is in it. ``group_fields`` gives
    groups other fields, by path.
    """
    tree: List[Dict] = []
    groups: Dict[GroupPath, Dict] = {}
    for path, leaf in placed:
        nodes = tree
        for depth in range(len(path)):
            key = path[:depth + 1]
            if key not in groups:
                groups[key] = {'title': path[depth],
                               **(group_fields or {}).get(key, {}),
                               'subitems': []}
                nodes.append(groups[key])
            nodes = groups[key]['subitems']
        if leaf is not None:
            nodes.append(dict(leaf))
    return tree


def index_leaves(tree: Sequence[Mapping],
                 path: GroupPath = ()) -> Iterator[Tuple[GroupPath, Dict]]:
    """Walk a catalog tree, yielding each object leaf with its group path."""
    for node in tree:
        if not isinstance(node, Mapping):
            raise ValueError(f'catalog entry {node!r} is not a group or an '
                             f'object listing')
        if 'subitems' in node:
            title = node.get('title')
            if not isinstance(title, str) or not title:
                raise ValueError('catalog group without a title')
            if 'object' in node:
                raise ValueError(f'catalog group {title!r} is also an object '
                                 f'({node["object"]!r}): list the object '
                                 f'separately, inside the group')
            if not isinstance(node['subitems'], list):
                raise ValueError(f'catalog group {title!r} needs a list of '
                                 f'"subitems"')
            yield from index_leaves(node['subitems'], path + (title,))
        elif not all(isinstance(node.get(k), str) and node[k]
                     for k in ('object', 'manifest', 'title')):
            raise ValueError(f'catalog entry {dict(node)!r} needs an '
                             f'"object", a "manifest" and a "title"')
        else:
            yield path, dict(node)


def sort_index(tree: Sequence[Mapping]) -> List[Dict]:
    """Natural-sort a catalog tree by title at every level ("P.Herc. 2" before
    "P.Herc. 10"), objects with the same title by id."""
    nodes = [dict(n, subitems=sort_index(n['subitems'])) if 'subitems' in n
             else dict(n) for n in tree]
    return natsorted(nodes, key=lambda n: (n['title'], n.get('object', '')))


def object_prefix(object_cfg: Mapping) -> Optional[str]:
    """An object's output folder and file-name prefix: ``prefix``, else ``id``."""
    return object_cfg.get('prefix') or object_cfg.get('id')


def write_json(data: Mapping, path: PathLike, *, indent: int = 2) -> Path:
    """Write ``data`` as UTF-8 JSON to ``path`` (creating parents); return it.

    An existing file is replaced only once the new one is fully written.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    target = path.resolve()  # write through a symlink, don't replace it
    tmp = target.with_name(target.name + '.tmp')
    try:
        with tmp.open('w', encoding='utf8') as f:
            json.dump(data, f, indent=indent, ensure_ascii=False)
            f.write('\n')
        if target.exists():
            with contextlib.suppress(OSError):  # e.g. some network shares
                shutil.copymode(target, tmp)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return path
