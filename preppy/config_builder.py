"""Pure helpers for building a ``preppy`` input config from a list of OBJ files.

Groups OBJs into objects (by parent folder, or by splitting the filename),
proposes URL-safe ids/suffixes, sanity-checks each OBJ's material chain, and
validates the finished config against the same rules as
``templates/prep-models.schema.json``. The interactive layer lives in
``preppy.apps.make_config``.
"""

import os
import re
from pathlib import Path
from typing import (Container, Dict, Iterable, List, Mapping, Optional,
                    Sequence, Tuple)

from natsort import natsorted

from preppy.manifest import group_path, object_prefix
from preppy.obj_helpers import _mtllibs, parse_material_textures
from preppy.texture import parse_hex_color

# Same as the schema's urlSafe pattern (tests/test_schema.py checks). Dot-only
# names are refused: "." or ".." would make preppy write outside its output.
URL_SAFE = re.compile(r'^(?!\.+$)[A-Za-z0-9._-]+$')
ALLOWED_CHARS = 'letters, digits, ".", "_" and "-"'
_UNSAFE_RUN = re.compile(r'[^A-Za-z0-9._-]+')
_BOUNDARY = '_-. '

OBJECT_KEYS = {'id', 'prefix', 'title', 'titles', 'subtitle', 'inventory',
               'group', 'shortTitle', 'description', 'credit', 'date',
               'units', 'nodataFill', 'variants'}
VARIANT_KEYS = {'suffix', 'label', 'obj', 'default', 'nodataFill', 'credit',
                'date', 'method', 'description'}


def slugify(name: str, fallback: str = 'item') -> str:
    """Make ``name`` URL-safe by collapsing disallowed runs to ``-``."""
    slug = _UNSAFE_RUN.sub('-', name).strip('-')
    return slug if URL_SAFE.match(slug) else fallback


def is_url_safe(value) -> bool:
    return isinstance(value, str) and bool(URL_SAFE.match(value))


def _is_obj(path: Path) -> bool:
    return path.suffix.lower() == '.obj'


def expand_inputs(paths: Iterable) -> List[Path]:
    """Resolve the CLI's inputs to OBJ files; directories contribute every
    ``*.obj`` beneath them. Order is natural-sorted and de-duplicated.

    Raises ``ValueError`` naming every input that doesn't exist or isn't an
    OBJ file, so a typo stops the run instead of landing in the config.
    """
    found, bad = [], []
    for p in map(Path, paths):
        if p.is_dir():
            # Skip hidden entries, e.g. macOS ._name.obj files on exFAT/SMB.
            found.extend(q for q in p.rglob('*')
                         if _is_obj(q) and q.is_file() and not any(
                             part.startswith('.')
                             for part in q.relative_to(p).parts))
        elif not p.exists():
            bad.append(f'{p}: no such file or folder')
        elif not _is_obj(p):
            bad.append(f'{p}: not an OBJ file')
        else:
            found.append(p)
    if bad:
        raise ValueError('\n'.join(bad))
    unique = {p.resolve(): None for p in found}
    return natsorted(unique, key=str)


def _split_name(stem: str, separator: str):
    """Split a filename stem at its last ``separator`` -> (object, variant)."""
    head, sep, tail = stem.rpartition(separator)
    if not sep or not head or not tail:
        return stem, stem
    return head, tail


def strip_shared_prefix(stems: Sequence[str]) -> List[str]:
    """Drop a prefix shared by every stem, cut back to a word boundary, so
    ``obj01_rgb`` / ``obj01_ir`` propose ``rgb`` / ``ir``."""
    if len(stems) < 2:
        return list(stems)
    common = os.path.commonprefix(list(stems))
    cut = max((i + 1 for i, c in enumerate(common) if c in _BOUNDARY),
              default=0)
    stripped = [s[cut:] for s in stems]
    return stripped if all(stripped) else list(stems)


def name_key(name: str) -> str:
    """Key for comparing IDs. Case-insensitive, because ``ir`` and ``IR`` name
    the same file on macOS and Windows."""
    return name.casefold()


def unused_name(proposed: str, taken: Container[str]) -> str:
    """``proposed``, or ``proposed-2``, ``-3``…, whichever ``name_key`` isn't
    in ``taken``."""
    candidate, n = proposed, 1
    while name_key(candidate) in taken:
        n += 1
        candidate = f'{proposed}-{n}'
    return candidate


def _dedupe(names: Sequence[str]) -> List[str]:
    taken: set = set()
    out = []
    for name in names:
        name = unused_name(name, taken)
        taken.add(name_key(name))
        out.append(name)
    return out


def group_objs(objs: Sequence[Path], group_by: str = 'folder',
               separator: str = '_') -> Dict[str, List[Dict]]:
    """Group OBJs into ``{object_id: [{'path', 'suffix'}, ...]}``.

    ``folder``: one object per parent directory; suffixes come from the file
    stems, minus any prefix they all share. ``name``: split each stem at the
    last ``separator`` into object id and suffix (all files may share a folder).
    Object order follows the first appearance of each id.
    """
    if group_by not in ('folder', 'name'):
        raise ValueError(f'unknown group_by {group_by!r}')

    # Group by the folder's full path (or the raw name), so different folders
    # that share a name stay separate objects with distinct IDs.
    groups: Dict[object, tuple] = {}
    for path in objs:
        if group_by == 'folder':
            raw, name, suffix = path.parent, path.parent.name, path.stem
        else:
            name, suffix = _split_name(path.stem, separator)
            raw = name
        groups.setdefault(raw, (name, []))[1].append((path, suffix))

    result: Dict[str, List[Dict]] = {}
    taken: set = set()
    for name, members in groups.values():
        key = unused_name(slugify(name, 'object'), taken)
        taken.add(name_key(key))
        suffixes = [s for _, s in members]
        if group_by == 'folder':
            suffixes = strip_shared_prefix(suffixes)
        suffixes = _dedupe([slugify(s, 'variant') for s in suffixes])
        result[key] = [{'path': p, 'suffix': s}
                       for (p, _), s in zip(members, suffixes)]
    return result


def propose_suffixes(objs: Sequence[Path], beside: Sequence[Path],
                     taken: Iterable[str]) -> List[str]:
    """Variant suffixes for ``objs`` joining an object that has the files in
    ``beside`` and the suffixes in ``taken``: their file names, minus any
    prefix they all share."""
    stems = strip_shared_prefix([p.stem for p in [*objs, *beside]])
    names = [slugify(s, 'variant') for s in stems[:len(objs)]]
    return _dedupe([*taken, *names])[-len(names):]


def config_obj_path(obj: Path, data_root: Path) -> str:
    """The ``obj`` value to write: relative to ``data_root`` when the file lives
    under it (how ``preppy`` resolves it), else absolute. Always POSIX-style."""
    obj, data_root = Path(obj).resolve(), Path(data_root).resolve()
    try:
        return obj.relative_to(data_root).as_posix()
    except ValueError:
        return obj.as_posix()


def check_obj(obj: Path) -> List[str]:
    """Problems that would stop ``preppy`` resolving this OBJ's texture(s).
    Empty when the OBJ -> mtllib -> map_Kd chain is intact."""
    obj = Path(obj)
    if not obj.is_file():
        return [f'{obj}: file not found']
    if obj.stat().st_size == 0:
        return [f'{obj}: file is empty']

    try:
        return _check_materials(obj)
    except (OSError, UnicodeDecodeError) as e:
        return [f"{obj.name}: can't read it or its material files ({e})"]


def _check_materials(obj: Path) -> List[str]:
    mtls = list(_mtllibs(obj))
    if not mtls:
        return [f"{obj.name}: no mtllib line, so preppy can't find its "
                'texture']
    missing = [m for m in mtls if not m.is_file()]
    if missing:
        return [f'{obj.name}: material file not found: {m}' for m in missing]

    textures = parse_material_textures(obj, mtllibs=mtls)
    if not textures:
        files = 'file has' if len(mtls) == 1 else 'files have'
        return [f'{obj.name}: its material {files} no map_Kd texture']
    return [f'{obj.name}: texture not found: {t}'
            for t in textures.values() if not t.is_file()]


def normalize_hex(color: str) -> str:
    """Validate a hex color and return it as ``#RRGGBB``."""
    r, g, b = parse_hex_color(color)
    return f'#{r:02X}{g:02X}{b:02X}'


def _first_use(seen: Dict[str, Tuple[int, str]], name: str,
               index: int) -> Optional[Tuple[int, str]]:
    """Record ``name`` as used by entry ``index``. If a same-named entry came
    first, return its ``(index, name)`` instead."""
    first = seen.setdefault(name_key(name), (index, name))
    return first if first[0] != index else None


def check_fill(where: str, entry: Mapping) -> List[str]:
    """The problem with an entry's ``nodataFill``, if any, as a list."""
    fill = entry.get('nodataFill')
    if fill is None:
        return []
    try:
        normalize_hex(fill)
        return []
    except (ValueError, AttributeError):
        return [f'{where}: "nodataFill" must be a hex color such as #FF7F00, '
                'or null']


def validate_config(config) -> List[str]:
    """Check a config's keys, IDs and colors against the schema, plus the
    cross-entry rules the schema can't express (unique object IDs and output
    folders, unique suffixes, at most one default per object; names compare
    ignoring case). Returns human-readable errors; empty means valid."""
    if not isinstance(config, list) or not config:
        return ['config must be a non-empty JSON array of objects']

    errors = []
    ids: Dict[str, Tuple[int, str]] = {}
    prefixes: Dict[str, Tuple[int, str]] = {}
    for i, obj in enumerate(config, 1):
        where = f'object {i}'
        if not isinstance(obj, Mapping):
            errors.append(f'{where}: must be a JSON object')
            continue
        where = f'object {i} ({obj.get("id", "?")})'
        errors += [f'{where}: unknown field "{k}"'
                   for k in obj if k not in OBJECT_KEYS]
        for key in ('id', 'prefix'):
            if key in obj and not is_url_safe(obj[key]):
                errors.append(f'{where}: "{key}" must use only '
                              f'{ALLOWED_CHARS}, and not only dots')
        if not obj.get('id'):
            errors.append(f'{where}: missing "id"')
        elif is_url_safe(obj['id']) and (first := _first_use(ids, obj['id'],
                                                             i)):
            errors.append(f'{where}: "id" is already used by object '
                          f'{first[0]}')
        if not isinstance(obj.get('title'), str) or not obj['title']:
            errors.append(f'{where}: missing "title"')
        try:
            group_path(obj)
        except ValueError:
            errors.append(f'{where}: "group" must be a title or a list of '
                          f'titles, none of them empty')
        if 'shortTitle' in obj and (not isinstance(obj['shortTitle'], str)
                                    or not obj['shortTitle']):
            errors.append(f'{where}: "shortTitle" must be non-empty text; '
                          f'leave it out to list the object by its title')
        errors += check_fill(where, obj)

        prefix = object_prefix(obj)
        if is_url_safe(prefix) and (first := _first_use(prefixes, prefix, i)):
            errors.append(f'{where}: output folder "{prefix}" is already used '
                          f'by object {first[0]}'
                          + ('' if first[1] == prefix else f' ("{first[1]}")')
                          + '; give one of them a different "id" or "prefix"')

        variants = obj.get('variants')
        if not isinstance(variants, list) or not variants:
            errors.append(f'{where}: needs at least one variant')
            continue
        errors += _validate_variants(where, variants)
    return errors


def _validate_variants(where: str, variants: list) -> List[str]:
    errors = []
    suffixes: Dict[str, Tuple[int, str]] = {}
    defaults = 0
    for j, var in enumerate(variants, 1):
        vwhere = f'{where}, variant {j}'
        if not isinstance(var, Mapping):
            errors.append(f'{vwhere}: must be a JSON object')
            continue
        errors += [f'{vwhere}: unknown field "{k}"'
                   for k in var if k not in VARIANT_KEYS]
        suffix = var.get('suffix')
        if not is_url_safe(suffix):
            errors.append(f'{vwhere}: "suffix" is missing, uses characters '
                          f'other than {ALLOWED_CHARS}, or is only dots')
        elif first := _first_use(suffixes, suffix, j):
            errors.append(f'{vwhere}: suffix "{suffix}" is used twice'
                          + ('' if first[1] == suffix else
                             f' (as "{first[1]}"; output file names ignore '
                             'case on macOS and Windows)'))
        if not isinstance(var.get('obj'), str) or not var['obj']:
            errors.append(f'{vwhere}: missing "obj" (the OBJ file path)')
        errors += check_fill(vwhere, var)
        defaults += var.get('default') is True
    if defaults > 1:
        errors.append(f'{where}: more than one variant is marked default')
    return errors


#: Object keys in the order the schema documents them; others follow.
OBJECT_KEY_ORDER = ('id', 'prefix', 'title', 'titles', 'subtitle', 'inventory',
                    'group', 'shortTitle', 'description', 'credit', 'date',
                    'units', 'nodataFill', 'variants')
VARIANT_KEY_ORDER = ('suffix', 'label', 'obj', 'default', 'nodataFill',
                     'credit', 'date', 'method', 'description')

#: Separates nested catalog groups when one is typed as text.
GROUP_SEP = '>'


def without_nulls(entry: Mapping) -> Dict:
    """``entry`` without its null fields, which mean the same as leaving them
    out; except for ``nodataFill``, where null turns off an inherited color."""
    return {k: v for k, v in entry.items()
            if v is not None or k == 'nodataFill'}


def _ordered(entry: Mapping, order: Sequence[str]) -> Dict:
    """``entry`` without nulls (see :func:`without_nulls`), with known keys in
    ``order``, then any others."""
    keys = [k for k in order if k in entry]
    keys += [k for k in entry if k not in order]
    return without_nulls({k: entry[k] for k in keys})


def ordered_object(obj: Mapping) -> Dict:
    """An object entry with keys in schema order; None values dropped."""
    return _ordered(obj, OBJECT_KEY_ORDER)


def ordered_variant(var: Mapping) -> Dict:
    """A variant entry with keys in schema order; None values dropped."""
    return _ordered(var, VARIANT_KEY_ORDER)


def format_group(group) -> Optional[str]:
    """A config ``group`` as typed text: ``"Collection > P.Herc. 118"``."""
    if not group:
        return None
    path = [group] if isinstance(group, str) else group
    return f' {GROUP_SEP} '.join(path)


def parse_group(text: Optional[str]):
    """Typed group text as a config ``group``: a title, a list of titles when
    nested, or None. Raises ``ValueError`` on an empty level."""
    if not text:
        return None
    path = [t.strip() for t in text.split(GROUP_SEP)]
    if not all(path):
        raise ValueError(f'Each group needs a title on both sides of '
                         f'"{GROUP_SEP}", e.g. "Collection {GROUP_SEP} '
                         f'P.Herc. 118".')
    return path[0] if len(path) == 1 else path


def propose_short_title(title: str, group) -> str:
    """An object's proposed name within its group: its title without a
    leading group title, so "P.Herc. 118, Cr. 1" under "P.Herc. 118" is
    "Cr. 1". Otherwise the title itself."""
    if group:
        inner = group if isinstance(group, str) else group[-1]
        if title.startswith(inner):
            rest = title[len(inner):]
            name = rest.lstrip(' ,;:-/\u2013\u2014')
            # Without a separator, "P.Herc. 11" would cut "P.Herc. 118" short.
            if name and name != rest:
                return name
    return title


def short_title(title: str, group) -> Optional[str]:
    """The name proposed for an object titled ``title`` in ``group``, or None
    when that's the title itself or there is no group."""
    if not group:
        return None
    short = propose_short_title(title, group)
    return None if short == title else short


def build_variant(suffix: str, obj: str, *, label: Optional[str] = None,
                  default: bool = False) -> Dict:
    """A variant entry with keys in the documented order; empty fields omitted."""
    return ordered_variant({'suffix': suffix, 'label': label or None,
                            'obj': obj, 'default': True if default else None})


def build_object(object_id: str, title: str, variants: List[Dict],
                 **fields) -> Dict:
    """An object entry; ``fields`` holds optional metadata (empty ones dropped)."""
    keep = {k: v for k, v in fields.items()
            if k in OBJECT_KEY_ORDER and v}
    return ordered_object({'id': object_id, 'title': title, **keep,
                           'variants': variants})


def propose_object(proposed_id: str, members: List[Dict], *, data_root: Path,
                   defaults: Optional[Mapping] = None) -> Dict:
    """A new object built from proposed values alone: its ID as the title,
    each OBJ a variant (the first opens first), and ``defaults`` (group,
    credit, date, nodataFill, units) for the rest."""
    defaults = defaults or {}
    group = defaults.get('group')
    variants = [build_variant(m['suffix'],
                              config_obj_path(m['path'], data_root),
                              default=(i == 0))
                for i, m in enumerate(members)]
    return build_object(
        proposed_id, proposed_id, variants, group=group,
        shortTitle=short_title(proposed_id, group),
        **{k: defaults.get(k) for k in ('credit', 'date', 'nodataFill',
                                        'units')})
