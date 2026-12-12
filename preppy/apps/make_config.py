"""``preppy-config`` — build and edit a ``preppy`` input config from a menu.

Opens the config file (if it exists), adds any OBJ files given as new objects
with proposed values, then shows a menu: the config's objects, numbered, and
actions to add, edit, group, remove and save them. ``--yes`` adds the OBJ files
and saves without the menu.

All I/O goes through a small UI: ``LineUI`` reads plain lines (pipes and the
tests); ``TerminalUI`` uses prompt_toolkit for pre-filled, editable answers,
completion and checkbox lists.
"""

import argparse
import copy
import importlib.util
import json
import os
import shlex
import sys
import textwrap
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Sequence

from preppy import config_builder as cb
from preppy import manifest

CLEAR = '-'

EXAMPLES = '''\
examples:
  preppy-config meshes/ -o config.json --credit "(c) University of Kentucky"
  preppy-config meshes/*.obj --group-by name   # frag01_rgb.obj -> frag01 / rgb
  preppy-config PHerc0118/ --catalog-group "P.Herc. 118"   # list them under P.Herc. 118 on the website
  preppy-config -o config.json                 # change a config you already have
  preppy-config meshes/ --yes                  # add with the proposed values and save, no menu
'''

MAIN_MENU = '[A]dd OBJ files, [E]dit, [G]roup, [R]emove, [S]ave, or [Q]uit? '


def _count(n: int, singular: str) -> str:
    """``1 OBJ file`` / ``2 OBJ files``."""
    return f'{n} {singular}{"" if n == 1 else "s"}'


def _warn(message: str) -> None:
    print(message, file=sys.stderr)


def _heading(text: str) -> None:
    print(f'\n{text}\n{"-" * len(text)}')


# --- Input ------------------------------------------------------------------

class LineUI:
    """Plain-line input: the proposed value is shown in brackets, Enter takes
    it, and ``-`` clears an optional field. Scriptable through ``input_fn``.

    ``ask`` re-asks until ``convert`` accepts the answer (it raises
    ``ValueError`` with the message to show).
    """

    hint = (f'Press Enter to keep the value in [brackets], or type "{CLEAR}" '
            f'to clear an optional field.')

    def __init__(self, input_fn: Callable[[str], str] = input):
        self.input_fn = input_fn

    def ask(self, label: str, default: Optional[str] = None, *,
            required: bool = False,
            convert: Optional[Callable[[str], object]] = None,
            completions: Sequence[str] = ()):
        """Ask for one value; returns it converted, or None when left empty."""
        while True:
            answer = self._read(label, default, completions).strip()
            if answer == CLEAR:
                answer = ''
            if not answer:
                if not required:
                    return None
                print(f'  {label.rstrip(": ?")} is required.')
                continue
            if convert is None:
                return answer
            try:
                return convert(answer)
            except ValueError as e:
                print(f'  {e}')

    def _read(self, label: str, default: Optional[str],
              completions: Sequence[str]) -> str:
        prompt = label if label.endswith(' ') else f'{label}: '
        if default:
            prompt = f'{prompt.rstrip(": ")} [{default}]: '
        return self.input_fn(prompt).strip() or default or ''

    def pick_many(self, title: str, options: Sequence[str]) -> List[int]:
        """Indexes of the ``options`` picked; none to go back."""
        print(f'\n{title}')
        for n, option in enumerate(options, 1):
            print(f'  {n:>3}) {option}')
        return self.ask('Numbers, such as 1,3-5, or "all" (leave empty to go '
                        'back)',
                        convert=lambda v: _parse_picks(v, len(options))) or []


class TerminalUI(LineUI):
    """The same input through prompt_toolkit: the proposed value is pre-filled
    and editable, groups complete as you type, and picking several objects is
    a checkbox list."""

    hint = ('Enter keeps the value shown; edit it first to change it, or '
            'delete it to clear an optional field.')

    def _read(self, label, default, completions):
        from prompt_toolkit import prompt
        from prompt_toolkit.completion import WordCompleter
        completer = (WordCompleter(list(completions), sentence=True,
                                   match_middle=True)
                     if completions else None)
        message = label if label.endswith(' ') else f'{label}: '
        return prompt(message, default=default or '', completer=completer)

    def pick_many(self, title, options):
        return _checkbox_list(f'{title} [Space selects, Enter accepts]:',
                              list(enumerate(options)))


def _checkbox_list(title: str, values) -> List[int]:
    """An inline checkbox list; Enter accepts, Ctrl-C raises KeyboardInterrupt."""
    from prompt_toolkit.application import Application
    from prompt_toolkit.key_binding import KeyBindings, merge_key_bindings
    from prompt_toolkit.key_binding.defaults import load_key_bindings
    from prompt_toolkit.layout import Layout
    from prompt_toolkit.layout.containers import HSplit
    from prompt_toolkit.widgets import CheckboxList, Label

    checkboxes = CheckboxList(values)
    checkboxes.control.key_bindings.remove('enter')
    bindings = KeyBindings()

    @bindings.add('enter')
    def _accept(event):
        event.app.exit(result=checkboxes.current_values)

    @bindings.add('c-c')
    def _interrupt(event):
        event.app.exit(exception=KeyboardInterrupt)

    app = Application(layout=Layout(HSplit([Label(title), checkboxes])),
                      key_bindings=merge_key_bindings([load_key_bindings(),
                                                       bindings]),
                      full_screen=False)
    return sorted(app.run())


def make_ui() -> LineUI:
    """prompt_toolkit in a terminal, plain lines otherwise."""
    if (sys.stdin.isatty() and sys.stdout.isatty()
            and importlib.util.find_spec('prompt_toolkit')):
        return TerminalUI()
    return LineUI()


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


def _number(count: int) -> Callable[[str], int]:
    """Converter: a number from 1 to ``count``, as a 0-based index."""
    def convert(value: str) -> int:
        if not value.isdigit() or not 1 <= int(value) <= count:
            raise ValueError(f'Enter a number from 1 to {count}.')
        return int(value) - 1
    return convert


def _choice(letters: str, numbers: bool = False) -> Callable[[str], str]:
    """Converter: one of a menu's ``letters``, or with ``numbers`` an item
    number (returned as typed)."""
    def convert(value: str) -> str:
        value = value.strip().lower()
        if numbers and value.isdigit():
            return value
        if value[:1] and value[0] in letters:
            return value[0]
        raise ValueError('Type one of the letters in brackets'
                         + (', or a number.' if numbers else '.'))
    return convert


def _yes(ui: LineUI, question: str) -> bool:
    return ui.ask(f'{question} (y/N)? ', convert=lambda v: v.lower()) in (
        'y', 'yes')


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


# --- The config being edited -------------------------------------------------

@dataclass
class Entry:
    """One object in the config, with how it looked when the file was loaded
    (None for an object added this session), for the rename notes."""
    obj: Dict
    original: Optional[Dict] = None


@dataclass
class Session:
    """The config being edited, and what new objects are built from."""
    path: Path
    data_root: Path
    group_by: str = 'folder'
    separator: str = '_'
    defaults: Dict = field(default_factory=dict)
    entries: List[Entry] = field(default_factory=list)
    changed: bool = False

    @property
    def config(self) -> List[Dict]:
        return [e.obj for e in self.entries]

    def taken(self, skip: Optional[int] = None) -> Dict[str, str]:
        """Every object's ID and output folder by ``name_key``, except
        object ``skip``'s."""
        return {cb.name_key(name): name
                for i, e in enumerate(self.entries) if i != skip
                for name in (e.obj.get('id'), manifest.object_prefix(e.obj))
                if name}

    def known_groups(self) -> List[str]:
        return list(dict.fromkeys(cb.format_group(e.obj['group'])
                                  for e in self.entries if e.obj.get('group')))

    def add_objs(self, inputs: Sequence[str]) -> int:
        """Add the OBJ files in ``inputs`` as new objects with proposed
        values; returns how many objects were added."""
        groups = _find_objs(inputs, self, self.data_root)
        taken = self.taken()
        for proposed_id, members in groups.items():
            object_id = cb.unused_name(proposed_id, taken)
            taken[cb.name_key(object_id)] = object_id
            self.entries.append(Entry(cb.propose_object(
                object_id, members, data_root=self.data_root,
                defaults=self.defaults)))
        self.changed = self.changed or bool(groups)
        return len(groups)


def load(path: Path, *, force: bool = False) -> List[Entry]:
    """The objects in the config at ``path`` (none if it doesn't exist or
    ``force``). Problems the menu can fix are reported, not refused."""
    if force or not path.exists():
        return []
    try:
        config = json.loads(path.read_text(encoding='utf-8'))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise SystemExit(f"error: can't read {path}: not valid UTF-8 JSON "
                         f'({e})')
    shape_ok = isinstance(config, list) and all(
        isinstance(o, Mapping) and isinstance(o.get('variants'), list)
        and all(isinstance(v, Mapping) for v in o['variants'])
        for o in config)
    if not shape_ok:
        raise SystemExit(f"error: can't open {path}: it should be a list of "
                         'objects, each with a list of variants. Fix it in a '
                         'text editor, or use --force to start over.')
    errors = cb.validate_config(config) if config else []
    if errors:
        _warn(f'Note: {path} has problems to fix before it can be saved:\n  '
              + '\n  '.join(errors))
    return [Entry(dict(o), copy.deepcopy(dict(o))) for o in config]


def _find_objs(inputs: Sequence[str], session: Session,
               data_root: Path) -> Dict:
    """The OBJs in ``inputs`` grouped into objects, after reporting problems.
    Raises ``ValueError`` when an input can't be used."""
    objs = cb.expand_inputs(inputs)
    if not objs:
        raise ValueError('no OBJ files found in ' + ', '.join(inputs))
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
    groups = cb.group_objs(objs, session.group_by, session.separator)
    print(f'Found {_count(len(objs), "OBJ file")} in '
          f'{_count(len(groups), "object")}.')
    return groups


def save(session: Session) -> bool:
    """Write the config if it's valid; returns whether it was written."""
    errors = cb.validate_config(session.config)
    if errors:
        print('The config has problems, so it was not saved:\n  '
              + '\n  '.join(errors))
        return False
    try:
        manifest.write_json(session.config, session.path)
    except OSError as e:
        print(f"Can't write {session.path} ({e.strerror}).")
        return False
    session.changed = False
    root = (f' --data-root {session.data_root}'
            if session.data_root != Path.cwd() else '')
    print(f'Saved {session.path} ({_count(len(session.entries), "object")}). '
          f'To build the viewer files, run:\n'
          f'  preppy -i {session.path} -o out/{root}')
    return True


# --- Main menu ----------------------------------------------------------------

def _listing_name(obj: Mapping) -> str:
    """How an object is listed on the website: ``P.Herc. 118 > Cr. 1``."""
    group = cb.format_group(obj.get('group'))
    name = obj.get('shortTitle') or obj.get('title') or ''
    return f'{group} > {name}' if group else f'{name} (no group)'


def _catalog(session: Session) -> List[Dict]:
    """The objects as the website's catalog tree, each leaf holding its
    entry index. An object whose group is invalid is listed ungrouped."""
    return manifest.build_index((manifest.group_path(e.obj)
                                 if _group_ok(e.obj) else (), {'entry': i})
                                for i, e in enumerate(session.entries))


def _group_ok(obj: Mapping) -> bool:
    try:
        manifest.group_path(obj)
        return True
    except ValueError:
        return False


def display_order(session: Session) -> List[int]:
    """Entry indexes in the order the menu numbers them."""
    return [leaf['entry'] for _, leaf in manifest.index_leaves(
        [_titled(n) for n in _catalog(session)])]


def _titled(node: Dict) -> Dict:
    """``node`` with the fields ``index_leaves`` checks filled in."""
    if 'subitems' in node:
        return {**node, 'subitems': [_titled(n) for n in node['subitems']]}
    return {**node, 'title': '-', 'object': '-', 'manifest': '-'}


def show_objects(session: Session) -> None:
    """The objects as a tree of catalog groups, numbered in that order."""
    _heading(f'{session.path}: {_count(len(session.entries), "object")}')
    if not session.entries:
        print('  (none yet: add OBJ files with A)')
        return
    rows = []  # (indent, group title) or (indent, object entry index)

    def walk(nodes, pad):
        for node in nodes:
            if 'subitems' in node:
                rows.append((pad, node['title']))
                walk(node['subitems'], pad + '  ')
            else:
                rows.append((pad, node['entry']))
    walk(_catalog(session), '')

    # Numbers get a column of their own, so indentation shows only depth;
    # IDs are padded so names line up at every depth.
    gutter = len(f'{len(session.entries)})')
    width = max(len(pad) + len(str(session.entries[i].obj.get('id', '')))
                for pad, i in rows if isinstance(i, int))
    number = 0
    for pad, item in rows:
        if not isinstance(item, int):
            print(f'  {"":{gutter}} {pad}{item}')
            continue
        number += 1
        obj = session.entries[item].obj
        name = obj.get('shortTitle') or obj.get('title') or ''
        if obj.get('group') and not _group_ok(obj):
            name += ' (invalid group: fix it with E)'
        variants = _count(len(obj.get('variants') or []), 'variant')
        print(f'  {f"{number})":>{gutter}} {pad}'
              f'{str(obj.get("id", "?")):<{width - len(pad)}}  {name}  '
              f'({variants})')


def menu(session: Session, ui: LineUI) -> bool:
    """Run the main menu until the config is saved or the user quits;
    returns whether it was saved."""
    print(ui.hint)
    while True:
        show_objects(session)
        action = ui.ask(MAIN_MENU, convert=_choice('aegrsq'))
        if action is None:
            continue
        if action == 'a':
            _menu_add(session, ui)
        elif action == 'e' and session.entries:
            n = ui.ask(f'Object to edit [1-{len(session.entries)}]',
                       convert=_number(len(session.entries)))
            if n is not None:
                edit_object(session, display_order(session)[n], ui)
        elif action == 'g' and session.entries:
            group_objects(session, ui)
        elif action == 'r' and session.entries:
            _menu_remove(session, ui)
        elif action == 's':
            if save(session):
                return True
        elif action == 'q':
            if not session.changed or _yes(ui, 'Quit without saving'):
                return False
        elif action in 'egr':
            print('There are no objects yet: add OBJ files with A.')


def _menu_add(session: Session, ui: LineUI) -> None:
    text = ui.ask('OBJ files or folders to add (separate them with spaces)')
    if not text:
        return
    try:
        added = session.add_objs(shlex.split(text))
    except ValueError as e:
        print("Can't add these:\n  " + str(e).replace('\n', '\n  '))
        return
    print(f'Added {_count(added, "object")} with proposed values. Edit them '
          'with E.')


def _pick_objects(session: Session, ui: LineUI, title: str) -> List[int]:
    """Entry indexes of the objects picked, offered in the menu's order."""
    order = display_order(session)
    picked = ui.pick_many(title, [_summary(session.entries[i].obj)
                                  for i in order])
    return [order[n] for n in picked]


def _menu_remove(session: Session, ui: LineUI) -> None:
    picked = _pick_objects(session, ui, 'Objects to remove from the config')
    if not picked:
        return
    names = ', '.join(session.entries[i].obj.get('id', '?') for i in picked)
    if _yes(ui, f'Remove {names}'):
        session.entries = [e for i, e in enumerate(session.entries)
                           if i not in picked]
        session.changed = True
        print(f'Removed {_count(len(picked), "object")}.')


def _summary(obj: Mapping) -> str:
    return f'{obj.get("id", "?")}: {_listing_name(obj)}'


def group_objects(session: Session, ui: LineUI) -> None:
    """Put several objects in one catalog group, proposing each one's name in
    the group from its title."""
    picked = _pick_objects(session, ui, 'Objects to put in one catalog group')
    if not picked:
        return
    first = session.entries[picked[0]].obj
    text = ui.ask(f'Catalog group (nest with "{cb.GROUP_SEP}"; leave empty to '
                  f'list them ungrouped)',
                  cb.format_group(first.get('group'))
                  or session.defaults.get('group'),
                  convert=_group_text, completions=session.known_groups())
    group = cb.parse_group(text)
    for i in picked:
        obj = session.entries[i].obj
        same = cb.format_group(obj.get('group')) == text
        _set(obj, 'group', group)
        if not group:
            obj.pop('shortTitle', None)
        elif not same:
            short = cb.propose_short_title(obj['title'], group)
            _set(obj, 'shortTitle', None if short == obj['title'] else short)
        session.entries[i].obj = cb.ordered_object(obj)
        print(f'  {obj["id"]}: {_listing_name(session.entries[i].obj)}')
    session.changed = True


# --- Object editor --------------------------------------------------------------

#: The editor's fields, numbered from 1: (key, label, note, required).
FIELDS = (
    ('id', 'Object ID', 'links, and output names unless the folder is set',
     True),
    ('prefix', 'Output folder', 'output folder and file names', False),
    ('title', 'Title', 'shown in the viewer', True),
    ('subtitle', 'Subtitle', 'shown under the title', False),
    ('group', 'Catalog group', f'groups objects on the website; nest with '
                               f'"{cb.GROUP_SEP}"', False),
    ('shortTitle', 'Name in group', "how it's listed under the group", False),
    ('inventory', 'Inventory number', None, False),
    ('description', 'Description', None, False),
    ('credit', 'Credit line', 'copyright or attribution', False),
    ('date', 'Capture date', 'e.g. 2026-01-31', False),
    ('nodataFill', 'Texture background color', 'hex; painted over so it '
                                               "doesn't bleed into the edges",
     False),
)


def _shown(obj: Mapping, key: str) -> str:
    """A field's value as the editor shows it."""
    value = obj.get(key)
    if key == 'prefix' and not value:
        return f'{obj.get("id", "")} (same as the ID)'
    if key == 'group':
        return cb.format_group(value) or '-'
    if key == 'shortTitle' and not value and obj.get('group'):
        return f'{obj.get("title", "")} (same as the title)'
    if isinstance(value, Mapping):
        return '(a translation per language; edit it in the file)'
    return str(value) if value else '-'


def show_object(obj: Mapping) -> None:
    _heading(f'Editing {obj.get("id", "?")}')
    width = max(len(label) for _, label, _, _ in FIELDS)
    for n, (key, label, _, _) in enumerate(FIELDS, 1):
        print(f'  {n:>2}) {label:<{width}}  {_shown(obj, key)}')
    print('Variants (* opens first):')
    _show_variants(obj)


def _show_variants(obj: Mapping) -> None:
    variants = obj.get('variants') or []
    sw = max((len(v.get('suffix', '')) for v in variants), default=0)
    lw = max((len(v.get('label') or '-') for v in variants), default=0)
    for n, v in enumerate(variants, 1):
        mark = '*' if v.get('default') else ' '
        print(f'  {n:>2}) [{mark}] {v.get("suffix", ""):<{sw}}  '
              f'{v.get("label") or "-":<{lw}}  {v.get("obj", "")}')


def edit_object(session: Session, index: int, ui: LineUI) -> None:
    """The editor for object ``index``: edits a copy, kept on Accept."""
    entry = session.entries[index]
    obj = copy.deepcopy(entry.obj)
    prompt = (f'Field to edit [1-{len(FIELDS)}], [V]ariants, [A]ccept, or '
              f'[C]ancel? ')
    while True:
        show_object(obj)
        action = ui.ask(prompt, convert=_choice('vac', numbers=True))
        if action is None:
            continue
        if action == 'c':
            print('Discarded your changes to this object.')
            return
        if action == 'a':
            trial = [obj if i == index else e.obj
                     for i, e in enumerate(session.entries)]
            errors = [e for e in cb.validate_config(trial)
                      if e.startswith(f'object {index + 1} ')]
            if errors:
                print('Fix these first:\n  ' + '\n  '.join(errors))
                continue
            if obj != entry.obj:
                entry.obj = cb.ordered_object(obj)
                session.changed = True
            return
        if action == 'v':
            _edit_variants(obj, entry.original, ui)
        elif int(action) - 1 in range(len(FIELDS)):
            _edit_field(session, index, obj, FIELDS[int(action) - 1], ui)
        else:
            print(f'Enter a field number from 1 to {len(FIELDS)}.')


def _edit_field(session: Session, index: int, obj: Dict, spec, ui: LineUI):
    key, label, note, required = spec
    message = f'{label} ({note})' if note else label
    current = obj.get(key)
    if isinstance(current, Mapping):
        print(f'{label} has a translation per language; edit it in the file.')
        return
    convert, completions = None, ()
    default = str(current) if current else None
    taken = session.taken(skip=index)
    if key == 'id':
        convert = _url_safe(taken, 'Object ID', 'by another object')
    elif key == 'prefix':
        convert = _url_safe(taken, 'Output folder', 'by another object')
        default = manifest.object_prefix(obj)
    elif key == 'group':
        convert, completions = _group_text, session.known_groups()
        default = cb.format_group(current)
    elif key == 'shortTitle':
        default = current or (cb.propose_short_title(obj['title'],
                                                     obj.get('group'))
                              if obj.get('group') else None)
    elif key == 'nodataFill':
        convert = _hex_color

    value = ui.ask(message, default, required=required, convert=convert,
                   completions=completions)
    if key == 'group':
        value = cb.parse_group(value)
    if key == 'prefix' and value == obj['id']:
        value = None  # the same as the ID: no prefix needed
    if key == 'shortTitle' and value == obj.get('title'):
        value = None
    _set(obj, key, value)
    if key in ('id', 'prefix'):
        _note_rename(session.entries[index].original, obj)


def _set(d: Dict, key: str, value) -> None:
    """Set ``d[key]``, or leave the key out when ``value`` is empty."""
    if value in (None, [], ''):
        d.pop(key, None)
    else:
        d[key] = value


def _note_rename(original: Optional[Mapping], obj: Mapping) -> None:
    """For an object loaded from the file, say what its new ID or output
    folder changes. A new object hasn't been built, so nothing changes."""
    if original is None:
        return
    old_id, new_id = original['id'], obj['id']
    old_folder = manifest.object_prefix(original)
    new_folder = manifest.object_prefix(obj)
    changes = []
    if new_folder != old_folder:
        changes.append(f'output folder and files: {old_folder}/ -> '
                       f'{new_folder}/')
    if new_id != old_id:
        changes.append(f'viewer links: ?object={old_id} -> ?object={new_id}')
    if changes:
        print("  Note: this changes the object's\n"
              + ''.join(f'    - {c}\n' for c in changes)
              + _rename_steps(old_id, new_id, old_folder, new_folder))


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
    return (textwrap.fill(text, 76, initial_indent='  ',
                          subsequent_indent='  ')
            + f'\n    {command}')


def _edit_variants(obj: Dict, original: Optional[Mapping], ui: LineUI):
    variants = obj['variants']
    before = (original or {}).get('variants') or []
    prompt = (f'Variant to edit [1-{len(variants)}], [D]efault (which opens '
              f'first), or [B]ack? ')
    while True:
        _heading(f'Variants of {obj["id"]} (* opens first)')
        _show_variants(obj)
        action = ui.ask(prompt, convert=_choice('db', numbers=True))
        if action is None:
            continue
        if action == 'b':
            return
        if action == 'd':
            if len(variants) == 1:
                print('It has only one variant, which opens first.')
                continue
            pick = ui.ask(f'Variant that opens first [1-{len(variants)}]',
                          required=True, convert=_number(len(variants)))
            for n, v in enumerate(variants):
                _set(v, 'default', n == pick or None)
                variants[n] = cb.ordered_variant(v)
            continue
        n = int(action) - 1
        if n not in range(len(variants)):
            print(f'Enter a variant number from 1 to {len(variants)}.')
            continue
        var = variants[n]
        taken = {cb.name_key(v['suffix']): v['suffix']
                 for i, v in enumerate(variants) if i != n}
        var['suffix'] = ui.ask('Variant ID (used in file names and links)',
                               var['suffix'], required=True,
                               convert=_url_safe(taken, 'Variant ID',
                                                 'in this object'))
        _set(var, 'label', ui.ask("Variant name (shown in the viewer's "
                                  "switcher)", var.get('label')))
        variants[n] = cb.ordered_variant(var)
        old = before[n].get('suffix') if n < len(before) else None
        if old and old != var['suffix']:
            folder = manifest.object_prefix(obj)
            print(f"  Note: this changes the variant's\n"
                  f'    - files: {folder}_{old}.* -> {folder}_{var["suffix"]}.*\n'
                  f'    - viewer links: &variant={old} -> '
                  f'&variant={var["suffix"]}\n'
                  f'  After rebuilding, preppy --prune removes the old files '
                  f'(unless you\n'
                  f'  build with --no-hash-names). To update a catalog, merge '
                  f'the rebuilt\n'
                  f'  output into it with preppy-merge-items --update.')


# --- Command line -------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='preppy-config',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description='''\
Create or change a preppy input config.

Opens the config file (-o) if it exists, and adds any OBJ files you give as new
objects: by default, one object per folder, with each OBJ file a variant such
as RGB or IR. Every new object gets proposed values (its ID, title, variant IDs
and so on). Then a menu lists the objects, so you can edit them, put them in
catalog groups, remove them, and save.''',
        epilog=EXAMPLES)
    parser.add_argument('inputs', nargs='*', metavar='OBJ',
                        help='OBJ files, or folders to search for OBJ files, '
                             'to add as new objects')
    parser.add_argument('-o', '--output', default='config.json', metavar='FILE',
                        help='Config file to open and save (default: '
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
                        help='Add the OBJ files with the proposed values and '
                             'save, without the menu')
    parser.add_argument('--force', action='store_true',
                        help='Start from an empty config, replacing the file '
                             'when you save')

    defaults = parser.add_argument_group(
        'new objects',
        'Values given to the objects added from OBJ files. --units is set for\n'
        'every new object.')
    defaults.add_argument('--catalog-group', metavar='TITLE',
                          help='Group they are listed under on the website, '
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
                          help='Units the meshes are measured in (default: '
                               'preppy assumes cm)')
    return parser


def _check_writable(output: Path) -> None:
    """Stop before anything else if the config can't be saved where asked."""
    folder = output.parent
    if not folder.is_dir():
        raise SystemExit(f"error: can't write {output}: folder {folder} "
                         "doesn't exist")
    target = output if output.exists() else folder
    if not os.access(target, os.W_OK):
        raise SystemExit(f"error: can't write {output}: permission denied")


def start(args: argparse.Namespace) -> Session:
    """Open the config and add the OBJ files named on the command line."""
    output = Path(args.output)
    _check_writable(output)
    defaults = {'credit': args.credit, 'date': args.date, 'units': args.units,
                'group': args.catalog_group,
                'nodataFill': (cb.normalize_hex(args.nodata_fill)
                               if args.nodata_fill else None)}
    session = Session(output, Path(args.data_root or '.').resolve(),
                      args.group_by, args.separator, defaults,
                      load(output, force=args.force))
    session.changed = args.force and output.exists()
    if args.inputs:
        try:
            session.add_objs(args.inputs)
        except ValueError as e:
            raise SystemExit("error: can't use these inputs:\n  "
                             + str(e).replace('\n', '\n  '))
    return session


def main(argv: Optional[Sequence[str]] = None,
         ui: Optional[LineUI] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.yes and not args.inputs:
        parser.error('--yes adds OBJ files without the menu, so give some')
    if args.nodata_fill:
        try:
            cb.normalize_hex(args.nodata_fill)
        except ValueError:
            parser.error(f'--nodata-fill: {args.nodata_fill!r} is not a hex '
                         'color such as #FF7F00')
    if args.catalog_group:
        try:
            args.catalog_group = _group_text(args.catalog_group)
        except ValueError as e:
            parser.error(f'--catalog-group: {e}')
    try:
        session = start(args)
        if args.yes:
            return 0 if save(session) else 1
        menu(session, ui or make_ui())
        return 0
    except (KeyboardInterrupt, EOFError):
        _warn('\nCancelled. Nothing was saved.')
        return 1


if __name__ == '__main__':
    sys.exit(main())
