"""``preppy-config`` — build or edit a ``preppy`` input config.

Groups OBJ files into objects, then asks for each object's id, title, catalog
group and metadata and each variant's suffix and label, proposing a default for
every answer. ``--edit`` reviews the objects already in a config the same way.
``--yes`` accepts all the proposals without asking.

In a terminal the prompts are interactive (``questionary``: editable values,
menus, completion); otherwise, and in tests, they read plain lines.
"""

import argparse
import json
import os
import sys
import textwrap
from pathlib import Path
from typing import (Callable, Container, Dict, List, Mapping, Optional,
                    Sequence)

from preppy import config_builder as cb
from preppy import manifest

CLEAR = '-'

INTRO = '''\
Each OBJ file becomes one variant of its object (such as RGB or IR) that the
viewer can switch between.'''

EXAMPLES = '''\
examples:
  preppy-config meshes/ -o config.json --credit "(c) University of Kentucky"
  preppy-config meshes/*.obj --group-by name   # frag01_rgb.obj -> frag01 / rgb
  preppy-config new-meshes/ --append           # add to config.json
  preppy-config PHerc0118/ --catalog-group "P.Herc. 118"   # list them under P.Herc. 118 on the website
  preppy-config --edit -o config.json          # review objects already there
'''

#: Field sets ``--edit`` can review, as (key, menu label).
SECTIONS = (
    ('id', 'Object ID and output folder'),
    ('title', 'Title and subtitle'),
    ('group', 'Catalog group and name in group'),
    ('details', 'Inventory number and description'),
    ('provenance', 'Credit line, capture date and texture background color'),
    ('variants', 'Variant IDs and names, and which opens first'),
)


def _count(n: int, singular: str) -> str:
    """``1 OBJ file`` / ``2 OBJ files``."""
    return f'{n} {singular}{"" if n == 1 else "s"}'


def _warn(message: str) -> None:
    print(message, file=sys.stderr)


class Prompter:
    """Line-oriented prompts with proposed defaults.

    Enter accepts the default shown in brackets; ``-`` clears an optional
    field. ``convert`` normalizes an answer or raises ``ValueError`` to re-ask.
    """

    hint = (f'Press Enter to accept the value in [brackets], or type '
            f'"{CLEAR}" to clear an optional field.')

    def __init__(self, assume_yes: bool = False,
                 input_fn: Callable[[str], str] = input):
        self.assume_yes = assume_yes
        self.input_fn = input_fn

    def ask(self, label: str, default: Optional[str] = None, *,
            note: Optional[str] = None, required: bool = False,
            convert: Optional[Callable[[str], str]] = None,
            indent: int = 2,
            suggestions: Sequence[str] = ()) -> Optional[str]:
        """Ask for one field. ``note`` says what the value is used for; it is
        shown in parentheses after ``label``, along with "optional".
        ``suggestions`` are offered for completion where the terminal can."""
        if self.assume_yes:
            if required and not default:
                raise SystemExit(f'error: {label} has no proposed value; '
                                 'run without --yes to enter it')
            return default
        notes = ', '.join(n for n in (note, None if required else 'optional')
                          if n)
        message = ' ' * indent + label + (f' ({notes})' if notes else '')
        pad = ' ' * (indent + 2)
        while True:
            answer = self._read(message, default, suggestions).strip()
            if answer == CLEAR:
                answer = ''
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

    def _read(self, message: str, default: Optional[str],
              suggestions: Sequence[str]) -> str:
        """One raw answer; an empty line takes ``default``."""
        answer = self.input_fn(
            message + (f' [{default}]' if default else '') + ': ').strip()
        return answer or default or ''

    def choose(self, label: str, options: Sequence[str],
               default: int = 0) -> int:
        """Index of one of ``options``."""
        if self.assume_yes or len(options) == 1:
            return default
        print(f'\n  {label}:')
        for n, option in enumerate(options, 1):
            print(f'    {n}) {option}')

        def convert(value: str) -> str:
            if not value.isdigit() or not 1 <= int(value) <= len(options):
                raise ValueError(f'Enter a number from 1 to {len(options)}.')
            return value

        return int(self.ask(label, str(default + 1),
                            note=f'1-{len(options)}', required=True,
                            convert=convert)) - 1

    def choose_many(self, label: str, options: Sequence[str]) -> List[int]:
        """Indexes of the ``options`` picked; all of them by default."""
        if self.assume_yes:
            return list(range(len(options)))
        print(f'\n  {label}:')
        for n, option in enumerate(options, 1):
            print(f'    {n}) {option}')
        answer = self.ask(label, 'all', note='numbers such as 1,3-5',
                          required=True,
                          convert=lambda v: _parse_picks(v, len(options)))
        return answer


def _parse_picks(value: str, count: int) -> List[int]:
    """``all`` or ``1,3-5`` as 0-based indexes; ``ValueError`` if out of range."""
    if value.strip().lower() == 'all':
        return list(range(count))
    picks = []
    for part in value.replace(' ', '').split(','):
        first, _, last = part.partition('-')
        if not first.isdigit() or (last and not last.isdigit()):
            raise ValueError('Enter numbers such as 1,3-5, or "all".')
        lo, hi = int(first), int(last or first)
        if not 1 <= lo <= hi <= count:
            raise ValueError(f'Enter numbers from 1 to {count}.')
        picks += [i - 1 for i in range(lo, hi + 1) if i - 1 not in picks]
    return sorted(picks)


class TerminalPrompter(Prompter):
    """The same prompts as editable ``questionary`` fields and menus.

    A proposed value is pre-filled: Enter keeps it, and deleting it leaves an
    optional field empty.
    """

    hint = ('Press Enter to keep a proposed value or edit it first; delete it '
            'to leave an optional field empty.')

    def __init__(self):
        super().__init__()
        import questionary
        self.q = questionary

    def _read(self, message, default, suggestions):
        if suggestions:
            question = self.q.autocomplete(message.strip(), list(suggestions),
                                           default=default or '',
                                           match_middle=True)
        else:
            question = self.q.text(message.strip(), default=default or '')
        return question.unsafe_ask() or ''

    def choose(self, label, options, default=0):
        if len(options) == 1:
            return default
        choices = [self.q.Choice(o, value=i) for i, o in enumerate(options)]
        return self.q.select(label, choices,
                             default=choices[default]).unsafe_ask()

    def choose_many(self, label, options):
        choices = [self.q.Choice(o, value=i, checked=True)
                   for i, o in enumerate(options)]
        return self.q.checkbox(label, choices).unsafe_ask()


def make_prompter(assume_yes: bool) -> Prompter:
    """Interactive prompts in a terminal, plain lines otherwise."""
    if assume_yes:
        return Prompter(assume_yes=True)
    if sys.stdin.isatty() and sys.stdout.isatty():
        try:
            return TerminalPrompter()
        except ImportError:
            pass
    return Prompter()


def _url_safe(taken: Dict[str, str], what: str,
              where: str) -> Callable[[str], str]:
    """Converter accepting a URL-safe name whose ``name_key`` isn't a key of
    ``taken`` (which maps each key to the name as entered)."""
    def convert(value: str) -> str:
        if not cb.is_url_safe(value):
            if not value.strip('.'):
                raise ValueError(f"{what} can't be only dots.")
            raise ValueError(f'{what} can only use {cb.ALLOWED_CHARS}. Try '
                             f'"{cb.slugify(value)}".')
        clash = taken.get(cb.name_key(value))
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


def _group_text(text: str) -> str:
    """Converter: normalized group text, refusing an empty nested level."""
    return cb.format_group(cb.parse_group(text))


def _ask_names(prompter: Prompter, current: Mapping, *, title: str,
               carried: Dict, known_groups: List[str]) -> Dict:
    """Ask for the catalog group and the object's name within it.

    The group proposed is the object's own, else the last one entered.
    """
    own = cb.format_group(current.get('group'))
    text = prompter.ask('Catalog group', own or carried.get('group'),
                        note=f'groups objects on the website; nest with '
                             f'"{cb.GROUP_SEP}"',
                        convert=_group_text, suggestions=known_groups)
    # Keeping an object's own group isn't entering one to carry forward.
    if not own or text != own:
        carried['group'] = text
    group = cb.parse_group(text)
    if not group:
        return {'group': None, 'shortTitle': None}
    if text not in known_groups:
        known_groups.append(text)
    # An object already in this group without a shortTitle is listed by title.
    short_default = current.get('shortTitle') or (
        title if own and text == own
        else cb.propose_short_title(title, group))
    short = prompter.ask('Name in group', short_default,
                         note="how it's listed under the group",
                         required=True)
    return {'group': group, 'shortTitle': None if short == title else short}


def _ask_fields(prompter: Prompter, current: Mapping, sections: Container[str],
                *, title_default: str, carried: Dict,
                known_groups: List[str], carry_provenance: bool) -> Dict:
    """Ask for an object's fields in ``sections``; returns the answers by key.

    Each proposal is the object's current value. ``carry_provenance`` (a new
    object) proposes the last credit, date and color entered instead.
    """
    ask = prompter.ask
    out: Dict = {}
    if 'title' in sections:
        out['title'] = ask('Title', current.get('title') or title_default,
                           note='shown in the viewer', required=True)
        out['subtitle'] = ask('Subtitle', current.get('subtitle'),
                              note='shown under the title')
    title = out.get('title') or current.get('title') or title_default
    if 'group' in sections:
        out.update(_ask_names(prompter, current, title=title,
                              carried=carried, known_groups=known_groups))
    if 'details' in sections:
        out['inventory'] = ask('Inventory number', current.get('inventory'))
        if isinstance(current.get('description'), Mapping):
            print('  Description has a translation per language; edit it in '
                  'the file.')
        else:
            out['description'] = ask('Description',
                                     current.get('description'))
    if 'provenance' in sections:
        for key, label, note, convert in (
                ('credit', 'Credit line', 'copyright or attribution', None),
                ('date', 'Capture date', 'e.g. 2026-01-31', None),
                ('nodataFill', 'Texture background color to paint over',
                 'hex', _hex_color)):
            proposed = (carried.get(key) if carry_provenance
                        else current.get(key))
            out[key] = ask(label, proposed, note=note, convert=convert)
            if carry_provenance:
                carried[key] = out[key]
    return out


def _ask_variants(prompter: Prompter, variants: List[Dict],
                  names: List[str], default: int, *,
                  folder: Optional[str] = None) -> List[Dict]:
    """Ask for each variant's ID and name, then which opens first.

    ``names`` labels each variant (its OBJ file name); ``default`` is the index
    proposed to open first. Other variant fields are kept as they are. With
    ``folder`` (the object's output folder, when editing) a renamed variant
    gets a note on what changes.
    """
    out, choices = [], []
    suffixes: Dict[str, str] = {}
    for n, (var, name) in enumerate(zip(variants, names), 1):
        if not prompter.assume_yes:
            print(f'\n  Variant {n} of {len(variants)}: {name}')
        suffix = prompter.ask('Variant ID', var.get('suffix'),
                              note='used in file names and links',
                              required=True,
                              convert=_url_safe(suffixes, 'Variant ID',
                                                'in this object'),
                              indent=4)
        suffixes[cb.name_key(suffix)] = suffix
        old = var.get('suffix')
        if folder and old and suffix != old and not prompter.assume_yes:
            print(f"      Note: this changes the variant's\n"
                  f'        - files: {folder}_{old}.* -> {folder}_{suffix}.*\n'
                  f'        - viewer links: &variant={old} -> '
                  f'&variant={suffix}\n'
                  f'      After rebuilding, preppy --prune removes the old '
                  f'files (unless you\n'
                  f'      build with --no-hash-names). To update a catalog, '
                  f'merge the rebuilt\n'
                  f'      output into it with preppy-merge-items --update.')
        label = prompter.ask('Variant name', var.get('label'),
                             note='shown in the viewer', indent=4)
        out.append({**var, 'suffix': suffix, 'label': label, 'default': None})
        choices.append(f'{suffix} ({name})')
    out[prompter.choose('Variant the viewer opens first', choices,
                        default)]['default'] = True
    return [cb.ordered_variant(v) for v in out]


def prompt_object(prompter: Prompter, proposed_id: str, members: List[Dict], *,
                  data_root: Path, taken_ids: Dict[str, str],
                  carried: Dict[str, Optional[str]],
                  known_groups: Optional[List[str]] = None) -> Dict:
    """Ask for a new object's fields and its variants; returns the config entry.

    ``taken_ids`` maps each used ID's ``name_key`` to the ID; this object's is
    added. ``carried`` holds the last group, credit, date and nodataFill
    entered (plus units), proposed for the next object and updated in place.
    """
    object_id = prompter.ask('Object ID', proposed_id,
                             note='output folder, file names and links',
                             required=True,
                             convert=_url_safe(taken_ids, 'Object ID',
                                               'by another object'))
    taken_ids[cb.name_key(object_id)] = object_id
    fields = _ask_fields(prompter, {}, [key for key, _ in SECTIONS],
                         title_default=object_id, carried=carried,
                         known_groups=known_groups if known_groups is not None
                         else [], carry_provenance=True)
    title = fields.pop('title')
    found = [{'suffix': m['suffix'],
              'obj': cb.config_obj_path(m['path'], data_root)}
             for m in members]
    variants = _ask_variants(prompter, found,
                             [m['path'].name for m in members], 0)
    return cb.build_object(object_id, title, variants, **fields,
                           units=carried.get('units'))


def _ask_id(prompter: Prompter, obj: Mapping,
            taken_ids: Dict[str, str]) -> Dict:
    """Ask for an existing object's ID, and its output folder when it sets
    one (``prefix``); note what a rename changes.

    ``taken_ids`` holds the other objects' IDs and folders by ``name_key``.
    """
    old_id, old_prefix = obj['id'], obj.get('prefix')
    new_id = prompter.ask(
        'Object ID', old_id, required=True,
        note='used in links' if old_prefix else
             'output folder, file names and links',
        convert=_url_safe(taken_ids, 'Object ID', 'by another object'))
    out = {'id': new_id}
    if old_prefix:
        out['prefix'] = prompter.ask(
            'Output folder', old_prefix, required=True,
            note='also used in file names',
            convert=_url_safe(taken_ids, 'Output folder', 'by another object'))

    old_folder, new_folder = old_prefix or old_id, out.get('prefix') or new_id
    changes = []
    if new_folder != old_folder:
        changes.append(f'output folder and files: {old_folder}/ -> '
                       f'{new_folder}/')
    if new_id != old_id:
        changes.append(f'viewer links: ?object={old_id} -> ?object={new_id}')
    if changes and not prompter.assume_yes:
        print("    Note: this changes the object's\n"
              + ''.join(f'      - {c}\n' for c in changes)
              + _rename_steps(old_id, new_id, old_folder, new_folder))
    return out


def _rename_steps(old_id: str, new_id: str, old_folder: str,
                  new_folder: str) -> str:
    """What to do after renaming an object, for its rename note."""
    # A change of capitalization only is the same folder on macOS and
    # Windows, so deleting the "old" one would delete the new one.
    moved = old_folder.casefold() != new_folder.casefold()
    steps = 'After rebuilding, '
    if moved:
        steps += f'delete {old_folder}/ from your output, and '
    command = 'preppy-merge-items <rebuilt output>/ --update <catalog>/'
    if new_id != old_id:
        steps += 'replace the object in a catalog with:'
        command += f' --remove {old_id}'
    else:
        steps += 'update a catalog with:'
    text = ('Output you already built, and any catalog you merged it into, '
            'still use the old name. ' + steps)
    return (textwrap.fill(text, 76, initial_indent='    ',
                          subsequent_indent='    ')
            + f'\n      {command}')


def review_object(prompter: Prompter, obj: Mapping,
                  sections: Container[str], *, carried: Dict,
                  known_groups: List[str], units: Optional[str] = None,
                  taken_ids: Optional[Dict[str, str]] = None) -> Dict:
    """Ask again for an existing object's fields in ``sections``, proposing
    its current values; returns the updated entry. Fields not asked about are
    kept. ``taken_ids`` (the other objects' IDs and folders) is needed to
    rename it."""
    updated = dict(obj)
    if 'id' in sections:
        updated.update(_ask_id(prompter, obj, taken_ids or {}))
    updated.update(_ask_fields(prompter, obj, sections,
                               title_default=updated['id'], carried=carried,
                               known_groups=known_groups,
                               carry_provenance=False))
    if units:
        updated['units'] = units
    if 'variants' in sections:
        variants = obj['variants']
        default = next((i for i, v in enumerate(variants)
                        if v.get('default')), 0)
        updated['variants'] = _ask_variants(
            prompter, variants, [Path(v['obj']).name for v in variants],
            default, folder=manifest.object_prefix(updated))
    return cb.ordered_object(updated)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='preppy-config',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description='''\
Create a preppy input config from OBJ files, or edit one.

Groups the files into objects (by default, one object per folder) and makes
each OBJ file a variant of its object, such as RGB or IR. Then asks for each
object's ID, title, catalog group and details and each variant's ID and name,
proposing a value for every answer. --edit asks again about objects already
in the config file.''',
        epilog=EXAMPLES)
    parser.add_argument('inputs', nargs='*', metavar='OBJ',
                        help='OBJ files, or folders to search for OBJ files '
                             '(optional with --edit)')
    parser.add_argument('-o', '--output', default='config.json', metavar='FILE',
                        help='Config file to write, or to change with --edit. '
                             'Stops if it exists, unless you add --append or '
                             '--force (default: config.json)')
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
    existing.add_argument('--edit', action='store_true',
                          help='Review objects already in the config file: '
                               'pick which objects and which of their fields '
                               'to change. New OBJ files are added after them')
    existing.add_argument('--force', action='store_true',
                          help='Replace an existing config file')

    defaults = parser.add_argument_group(
        'object details',
        'Proposed answers for the first new object; each answer you give is\n'
        'then proposed for the next one. --units is set for every object.\n'
        'With --edit, objects already in the config are offered their own\n'
        'values instead; --catalog-group is offered to those without a group.')
    defaults.add_argument('--catalog-group', metavar='TITLE',
                          help='Group objects are listed under on the website, '
                               'e.g. "P.Herc. 118"; nest groups with ">", e.g. '
                               '"Collection > P.Herc. 118". Not to be confused '
                               'with --group-by, which groups files into '
                               'objects')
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


def _load_existing(path: Path, append: bool, force: bool,
                   edit: bool = False) -> List[Dict]:
    if edit and not path.exists():
        raise SystemExit(f"error: {path} doesn't exist, so there is nothing "
                         'to edit.')
    if not path.exists() or force:
        return []
    if not (append or edit):
        raise SystemExit(f'error: {path} already exists. Use --append to add '
                         'to it, --edit to change it, or --force to replace '
                         'it.')
    try:
        config = json.loads(path.read_text(encoding='utf-8'))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise SystemExit(f"error: can't read {path}: not valid UTF-8 JSON "
                         f'({e})')
    errors = cb.validate_config(config)
    if errors:
        raise SystemExit(f"error: can't change {path} until these problems "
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


def _find_objs(args: argparse.Namespace, data_root: Path) -> Dict:
    """The input OBJs grouped into objects, after reporting any problems."""
    try:
        objs = cb.expand_inputs(args.inputs)
    except ValueError as e:
        raise SystemExit("error: can't use these inputs:\n  "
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
        one = len(outside) == 1
        _warn(f'Note: {_count(len(outside), "OBJ file")} '
              f'{"is" if one else "are"} outside {data_root}, so '
              f'{"its full path is" if one else "their full paths are"} '
              'written to the config.')

    groups = cb.group_objs(objs, args.group_by, args.separator)
    print(f'Found {_count(len(objs), "OBJ file")} in '
          f'{_count(len(groups), "object")}.')
    return groups


def _review(config: List[Dict], prompter: Prompter, *, carried: Dict,
            known_groups: List[str], units: Optional[str]) -> None:
    """``--edit``: ask again about the picked objects' picked fields."""
    if not config:
        print('The config has no objects to review.')
        return
    picked = prompter.choose_many(
        'Objects to review', [f'{o["id"]}: {o.get("title", "")}'
                              for o in config])
    if not picked:
        return
    sections = [SECTIONS[i][0] for i in prompter.choose_many(
        'Fields to review', [label for _, label in SECTIONS])]
    if not sections and not units:
        return
    for n, i in enumerate(picked, 1):
        if not prompter.assume_yes:
            print(f'\nObject {n} of {len(picked)}: {config[i]["id"]}')
        # Names the other objects use now, earlier renames included.
        taken = {cb.name_key(name): name
                 for j, o in enumerate(config) if j != i
                 for name in (o['id'], manifest.object_prefix(o))}
        config[i] = review_object(prompter, config[i], sections,
                                  carried=carried, known_groups=known_groups,
                                  units=units, taken_ids=taken)


def run(args: argparse.Namespace, prompter: Prompter) -> List[Dict]:
    """Build and return the full config (existing objects first)."""
    edit = getattr(args, 'edit', False)
    if not args.inputs and not edit:
        raise SystemExit('error: give OBJ files or folders, or --edit to '
                         'change an existing config')
    data_root = Path(args.data_root or '.').resolve()
    output = Path(args.output)
    _check_writable(output)
    config = _load_existing(output, args.append, args.force, edit)
    groups = _find_objs(args, data_root) if args.inputs else {}

    if not prompter.assume_yes:
        print(f'{INTRO}\n{prompter.hint}' if groups else prompter.hint)

    group = getattr(args, 'catalog_group', None)
    carried = {'credit': args.credit, 'date': args.date, 'units': args.units,
               'group': _group_text(group) if group else None,
               'nodataFill': (cb.normalize_hex(args.nodata_fill)
                              if args.nodata_fill else None)}
    known_groups = list(dict.fromkeys(
        cb.format_group(o['group']) for o in config if o.get('group')))
    if edit:
        _review(config, prompter, carried=carried, known_groups=known_groups,
                units=args.units)

    # Existing objects' output folders (prefix, else id) are taken too.
    taken_ids = {cb.name_key(name): name for o in config
                 for name in (o['id'], manifest.object_prefix(o))}
    for n, (proposed_id, members) in enumerate(groups.items(), 1):
        if not prompter.assume_yes:
            print(f'\nObject {n} of {len(groups)}: '
                  f'{_source(members, args.group_by, proposed_id, data_root)}')
        config.append(prompt_object(
            prompter, cb.unused_name(proposed_id, taken_ids), members,
            data_root=data_root, taken_ids=taken_ids, carried=carried,
            known_groups=known_groups))

    errors = cb.validate_config(config)
    if errors:
        raise SystemExit('error: the config has problems, so nothing was '
                         'written:\n  ' + '\n  '.join(errors))
    return config


def main():
    parser = _build_parser()
    args = parser.parse_args()
    if not args.inputs and not args.edit:
        parser.error('give OBJ files or folders, or --edit to change an '
                     'existing config')
    if args.nodata_fill:
        try:
            cb.normalize_hex(args.nodata_fill)
        except ValueError:
            parser.error(f'--nodata-fill: {args.nodata_fill!r} is not a hex '
                         'color such as #FF7F00')
    if args.catalog_group:
        try:
            _group_text(args.catalog_group)
        except ValueError as e:
            parser.error(f'--catalog-group: {e}')
    try:
        config = run(args, make_prompter(args.yes))
    except (KeyboardInterrupt, EOFError):
        _warn('\nCancelled. Nothing was written.')
        return 1

    output = Path(args.output)
    try:
        manifest.write_json(config, output)
    except OSError as e:
        _warn(f"error: can't write {output} ({e.strerror}). The config is "
              "printed below so your answers aren't lost:")
        print(json.dumps(config, indent=2, ensure_ascii=False))
        return 1
    root = f' --data-root {args.data_root}' if args.data_root else ''
    gap = '' if args.yes else '\n'
    print(f'{gap}Wrote {output} ({_count(len(config), "object")}). To build '
          f'the viewer files, run:\n  preppy -i {output} -o out/{root}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
