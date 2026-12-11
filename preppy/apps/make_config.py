"""``preppy-config`` — build a ``preppy`` input config from a list of OBJ files.

Groups the OBJs into objects, then asks for each object's id, title and
metadata and each variant's suffix and label, proposing a default for every
answer. ``--yes`` accepts all the proposals without asking.
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set

from preppy import config_builder as cb

CLEAR = '-'

INTRO = f'''\
Each OBJ file becomes one variant of its object (such as RGB or IR) that the
viewer can switch between. Press Enter to accept the value in [brackets], or
type "{CLEAR}" to leave an optional field empty.'''

EXAMPLES = '''\
examples:
  preppy-config meshes/ -o config.json --credit "(c) University of Kentucky"
  preppy-config meshes/*.obj --group-by name   # frag01_rgb.obj -> frag01 / rgb
  preppy-config new-meshes/ --append           # add to config.json
'''


def _count(n: int, singular: str, plural: Optional[str] = None) -> str:
    """``1 OBJ file`` / ``2 OBJ files``."""
    return f'{n} {singular if n == 1 else plural or singular + "s"}'


def _warn(message: str) -> None:
    print(message, file=sys.stderr)


class Prompter:
    """Line-oriented prompts with proposed defaults.

    Enter accepts the default shown in brackets; ``-`` clears an optional
    field. ``convert`` normalizes an answer or raises ``ValueError`` to re-ask.
    """

    def __init__(self, assume_yes: bool = False,
                 input_fn: Callable[[str], str] = input):
        self.assume_yes = assume_yes
        self.input_fn = input_fn

    def ask(self, label: str, default: Optional[str] = None, *,
            note: Optional[str] = None, required: bool = False,
            convert: Optional[Callable[[str], str]] = None,
            indent: int = 2) -> Optional[str]:
        """Ask for one field. ``note`` says what the value is used for; it is
        shown in parentheses after ``label``, along with "optional"."""
        if self.assume_yes:
            if required and not default:
                raise SystemExit(f'error: {label} has no proposed value; '
                                 'run without --yes to enter it')
            return default
        notes = ', '.join(n for n in (note, None if required else 'optional')
                          if n)
        prompt = (' ' * indent + label + (f' ({notes})' if notes else '')
                  + (f' [{default}]' if default else '') + ': ')
        pad = ' ' * (indent + 2)
        while True:
            answer = self.input_fn(prompt).strip()
            if not answer:
                answer = default
            elif answer == CLEAR:
                if not required:
                    return None
                answer = None
            if not answer:
                if not required:
                    return None
                print(f'{pad}{label} is required.')
                continue
            if convert is None:
                return answer
            try:
                return convert(answer)
            except ValueError as e:
                print(f'{pad}{e}')


def _url_safe(taken: Set[str], what: str,
              where: str) -> Callable[[str], str]:
    def convert(value: str) -> str:
        if not value.strip('.'):
            raise ValueError(f"{what} can't be only dots.")
        if not cb.is_url_safe(value):
            raise ValueError(f'{what} can only use letters, digits, ".", "_" '
                             f'and "-". Try "{cb.slugify(value)}".')
        clash = cb.find_same_name(value, taken)
        if clash == value:
            raise ValueError(f'{what} "{value}" is already used {where}.')
        if clash is not None:
            raise ValueError(f'{what} "{value}" differs from "{clash}" only in '
                             'capitalization, so their output files would '
                             'collide on macOS and Windows.')
        return value
    return convert


def _hex_color(value: str) -> str:
    try:
        return cb.normalize_hex(value)
    except ValueError:
        raise ValueError('Enter a hex color such as #FF7F00.') from None


def _choose_default(prompter: Prompter, variants: List[Dict]) -> int:
    if len(variants) == 1:
        return 0
    if not prompter.assume_yes:
        print('\n  Variants:')
        for n, var in enumerate(variants, 1):
            print(f'    {n}) {var["suffix"]} ({var["file"]})')

    def convert(value: str) -> str:
        if not value.isdigit() or not 1 <= int(value) <= len(variants):
            raise ValueError(f'Enter a number from 1 to {len(variants)}.')
        return value

    return int(prompter.ask('Variant the viewer opens first', '1',
                            note=f'1-{len(variants)}', required=True,
                            convert=convert)) - 1


def prompt_object(prompter: Prompter, proposed_id: str, members: List[Dict], *,
                  data_root: Path, taken_ids: Set[str],
                  carried: Dict[str, Optional[str]]) -> Dict:
    """Ask for one object's fields and its variants; returns the config entry.

    ``carried`` holds credit/date/nodataFill answers, offered as the defaults
    for the next object and updated in place.
    """
    ask = prompter.ask
    object_id = ask('Object ID', proposed_id,
                    note='output folder and file names', required=True,
                    convert=_url_safe(taken_ids, 'Object ID',
                                      'by another object'))
    taken_ids.add(object_id)
    title = ask('Title', object_id, note='shown in the viewer', required=True)
    fields = {
        'inventory': ask('Inventory number', note='shown under the title'),
        'description': ask('Description'),
    }
    for key, label, note, convert in (
            ('credit', 'Credit line', 'copyright or attribution', None),
            ('date', 'Capture date', 'e.g. 2026-01-31', None),
            ('nodataFill', 'Texture background color to paint over', 'hex',
             _hex_color)):
        carried[key] = ask(label, carried.get(key), note=note,
                           convert=convert)
        fields[key] = carried[key]
    fields['units'] = carried.get('units')

    variants = []
    suffixes: Set[str] = set()
    for n, member in enumerate(members, 1):
        name = member['path'].name
        if not prompter.assume_yes:
            print(f'\n  Variant {n} of {len(members)}: {name}')
        suffix = ask('Variant ID', member['suffix'],
                     note='used in file names and links', required=True,
                     convert=_url_safe(suffixes, 'Variant ID',
                                       'in this object'),
                     indent=4)
        suffixes.add(suffix)
        label = ask('Variant name', note='shown in the viewer', indent=4)
        variants.append({'suffix': suffix, 'label': label, 'file': name,
                         'obj': cb.config_obj_path(member['path'], data_root)})

    default = _choose_default(prompter, variants)
    built = [cb.build_variant(v['suffix'], v['obj'], label=v['label'],
                              default=i == default)
             for i, v in enumerate(variants)]
    return cb.build_object(object_id, title, built, **fields)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='preppy-config',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description='''\
Create a preppy input config from OBJ files.

Groups the files into objects (by default, one object per folder) and makes
each OBJ file a variant of its object, such as RGB or IR. Then asks for each
object's ID, title and details and each variant's ID and name, proposing a
value for every answer. Press Enter to accept the value in [brackets], or
type "-" to leave an optional field empty.''',
        epilog=EXAMPLES)
    parser.add_argument('inputs', nargs='+', metavar='OBJ',
                        help='OBJ files, or folders to search for OBJ files')
    parser.add_argument('-o', '--output', default='config.json', metavar='FILE',
                        help='Config file to write. Stops if it exists, unless '
                             'you add --append or --force (default: '
                             'config.json)')
    parser.add_argument('--data-root', default=None, metavar='DIR',
                        help='Folder you will pass to preppy --data-root; OBJ '
                             'paths are written relative to it (default: the '
                             'current folder)')
    parser.add_argument('--group-by', choices=['folder', 'name'],
                        default='folder',
                        help="How to group files into objects: 'folder' makes "
                             "one object per folder; 'name' splits each file "
                             'name at the last --separator into object and '
                             'variant, e.g. frag01_ir.obj -> frag01 / ir '
                             '(default: folder)')
    parser.add_argument('--separator', default='_', metavar='TEXT',
                        help="Separator for --group-by name (default: '_')")
    parser.add_argument('-y', '--yes', action='store_true',
                        help='Accept every proposed value without asking')

    existing = parser.add_mutually_exclusive_group()
    existing.add_argument('--append', action='store_true',
                          help='Add the new objects to an existing config file')
    existing.add_argument('--force', action='store_true',
                          help='Replace an existing config file')

    defaults = parser.add_argument_group(
        'object details',
        'Proposed answers for the first object; each answer you give is then\n'
        'proposed for the next one. --units is set for every object.')
    defaults.add_argument('--credit', metavar='TEXT',
                          help='Credit or copyright line')
    defaults.add_argument('--date',
                          help='Capture date, e.g. 2026-01-31')
    defaults.add_argument('--nodata-fill', metavar='COLOR',
                          help='Background color around the imaged areas of '
                               'each texture, e.g. #FF7F00. preppy paints over '
                               "it so it doesn't bleed into the edges")
    defaults.add_argument('--units', metavar='UNIT',
                          help='Units the meshes are measured in, set for '
                               'every object without asking (default: preppy '
                               'assumes cm)')
    return parser


def _load_existing(path: Path, append: bool, force: bool) -> List[Dict]:
    if not path.exists() or force:
        return []
    if not append:
        raise SystemExit(f'error: {path} already exists. Use --append to add '
                         'to it or --force to replace it.')
    try:
        config = json.loads(path.read_text(encoding='utf-8'))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise SystemExit(f"error: can't read {path}: not valid UTF-8 JSON "
                         f'({e})')
    errors = cb.validate_config(config)
    if errors:
        raise SystemExit(f"error: can't append to {path} until these problems "
                         'are fixed:\n  ' + '\n  '.join(errors))
    return config


def _check_writable(output: Path) -> None:
    """Stop before any prompt if the config can't be saved where asked."""
    folder = output.parent
    if not folder.is_dir():
        raise SystemExit(f"error: can't write {output}: folder {folder} "
                         "doesn't exist")
    target = output if output.exists() else folder
    if not os.access(target, os.W_OK):
        raise SystemExit(f"error: can't write {output}: permission denied")


def _source(members: List[Dict], group_by: str, proposed_id: str,
            data_root: Path) -> str:
    """Where an object's files came from, for its header line."""
    files = _count(len(members), 'OBJ file')
    if group_by == 'folder':
        folder = cb.config_obj_path(members[0]['path'].parent, data_root)
        return f'{folder}/ ({files})'
    return f'{proposed_id} ({files})'


def run(args: argparse.Namespace, prompter: Prompter) -> List[Dict]:
    """Build and return the full config (existing objects first)."""
    data_root = Path(args.data_root or '.').resolve()
    output = Path(args.output)
    _check_writable(output)
    config = _load_existing(output, args.append, args.force)

    try:
        objs = cb.expand_inputs(args.inputs)
    except ValueError as e:
        raise SystemExit(f"error: can't use these inputs:\n  "
                         + str(e).replace('\n', '\n  '))
    if not objs:
        raise SystemExit('error: no OBJ files found in '
                         + ', '.join(args.inputs))

    problems = [p for obj in objs for p in cb.check_obj(obj)]
    if problems:
        _warn("Warning: preppy will fail on these files until they're fixed:")
        _warn('\n'.join(f'  {p}' for p in problems))
    outside = [o for o in objs if not o.is_relative_to(data_root)]
    if outside:
        if len(outside) == 1:
            _warn(f'Note: 1 OBJ file is outside {data_root}, so its full '
                  'path is written to the config.')
        else:
            _warn(f'Note: {len(outside)} OBJ files are outside {data_root}, '
                  'so their full paths are written to the config.')

    groups = cb.group_objs(objs, args.group_by, args.separator)
    print(f'Found {_count(len(objs), "OBJ file")} in '
          f'{_count(len(groups), "object")}.')
    if not prompter.assume_yes:
        print(INTRO)

    carried = {'credit': args.credit, 'date': args.date, 'units': args.units,
               'nodataFill': (cb.normalize_hex(args.nodata_fill)
                              if args.nodata_fill else None)}
    # Existing objects' output folders (prefix, else id) are taken too.
    taken_ids = {o['id'] for o in config}
    taken_ids |= {o['prefix'] for o in config if o.get('prefix')}
    for n, (proposed_id, members) in enumerate(groups.items(), 1):
        if not prompter.assume_yes:
            print(f'\nObject {n} of {len(groups)}: '
                  f'{_source(members, args.group_by, proposed_id, data_root)}')
        config.append(prompt_object(
            prompter, cb.unused_name(proposed_id, taken_ids), members,
            data_root=data_root, taken_ids=taken_ids, carried=carried))

    errors = cb.validate_config(config)
    if errors:
        raise SystemExit('error: the config has problems, so nothing was '
                         'written:\n  ' + '\n  '.join(errors))
    return config


def main():
    parser = _build_parser()
    args = parser.parse_args()
    if args.nodata_fill:
        try:
            cb.normalize_hex(args.nodata_fill)
        except ValueError:
            parser.error(f'--nodata-fill: {args.nodata_fill!r} is not a hex '
                         'color such as #FF7F00')
    try:
        config = run(args, Prompter(assume_yes=args.yes))
    except (KeyboardInterrupt, EOFError):
        print('\nCancelled. Nothing was written.', file=sys.stderr)
        return 1

    output = Path(args.output)
    text = json.dumps(config, indent=2, ensure_ascii=False) + '\n'
    try:
        output.write_text(text, encoding='utf-8')
    except OSError as e:
        print(f"error: can't write {output} ({e.strerror}). The config is "
              'printed below so your answers aren\'t lost:', file=sys.stderr)
        print(text, end='')
        return 1
    root = f' --data-root {args.data_root}' if args.data_root else ''
    gap = '' if args.yes else '\n'
    print(f'{gap}Wrote {output} ({_count(len(config), "object")}). To build '
          f'the viewer files, run:\n  preppy -i {output} -o out/{root}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
