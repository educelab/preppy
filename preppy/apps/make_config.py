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
import contextlib
import copy
import importlib.util
import json
import os
import re
import shlex
import sys
import textwrap
from dataclasses import dataclass, field
from pathlib import Path
from typing import (Callable, Dict, List, Mapping, Optional, Sequence, Set,
                    Union)

from natsort import natsorted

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
            f'to clear an optional field. Ctrl-C goes back.')
    clear_how = f'type "{CLEAR}"'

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
            'delete it to clear an optional field. Ctrl-C goes back.')
    clear_how = 'delete the text'

    def _read(self, label, default, completions):
        from prompt_toolkit import prompt
        from prompt_toolkit.completion import WordCompleter
        completer = (WordCompleter(list(completions), sentence=True,
                                   match_middle=True)
                     if completions else None)
        message = label if label.endswith(' ') else f'{label}: '
        try:
            return prompt(message, default=default or '', completer=completer)
        except EOFError:  # Ctrl-D: go back, like Ctrl-C
            raise KeyboardInterrupt from None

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
        if not first.isdecimal() or (last and not last.isdecimal()):
            raise ValueError('Enter numbers such as 1,3-5, or "all".')
        lo, hi = int(first), int(last or first)
        if not 1 <= lo <= hi <= count:
            raise ValueError(f'Enter numbers from 1 to {count}.')
        picks += [i - 1 for i in range(lo, hi + 1) if i - 1 not in picks]
    return sorted(picks)


def _number(count: int) -> Callable[[str], int]:
    """Converter: a number from 1 to ``count``, as a 0-based index."""
    def convert(value: str) -> int:
        if not value.isdecimal() or not 1 <= int(value) <= count:
            raise ValueError(f'Enter a number from 1 to {count}.')
        return int(value) - 1
    return convert


def _choice(actions: str, count: int = 0
            ) -> Callable[[str], Union[str, int]]:
    """Converter: one of a menu's ``actions`` (space-separated words), typed
    whole or as its first letter, which is returned. With ``count``, also an
    item number, returned as a 0-based index."""
    def convert(value: str) -> Union[str, int]:
        value = value.lower()
        if count and value.isdecimal():
            return _number(count)(value)
        for action in actions.split():
            if value in (action, action[0]):
                return action[0]
        raise ValueError('Type one of the letters in brackets'
                         + (', or a number.' if count else '.'))
    return convert


def _menu_choice(ui: LineUI, prompt: str, convert: Callable, back: str):
    """The answer to a menu; Ctrl-C counts as ``back``, its way out."""
    try:
        return ui.ask(prompt, convert=convert)
    except KeyboardInterrupt:
        print()
        return back


@contextlib.contextmanager
def _ctrl_c_goes_back():
    """Return to the current menu when Ctrl-C is pressed at a question."""
    try:
        yield
    except KeyboardInterrupt:
        print('\nCancelled.')


def _yes(ui: LineUI, question: str, *, leaving: bool = False) -> bool:
    """Ask a yes/no question. Ctrl-C counts as no, or as yes when the question
    is about ``leaving``: there, a second Ctrl-C means the user is sure."""
    return _menu_choice(ui, f'{question} (y/N)? ', str.lower,
                        'y' if leaving else 'n') in ('y', 'yes')


def _split_paths(text: str, windows: bool = os.name == 'nt') -> List[str]:
    """Typed paths, split at spaces outside quotes. On Windows a backslash
    separates folders, so it can't escape a space as it does elsewhere."""
    if not windows:
        return shlex.split(text)
    return [quoted or bare
            for quoted, bare in re.findall(r'"([^"]*)"|(\S+)', text)]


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
        return list(dict.fromkeys(
            cb.format_group(e.obj['group']) for e in self.entries
            if e.obj.get('group') and _group_ok(e.obj)))

    def files(self, obj: Mapping) -> List[Path]:
        """The OBJ files ``obj``'s variants use."""
        return [(self.data_root / v['obj']).resolve()
                for v in obj['variants']]

    def new_files(self, inputs: Sequence[str], used: Set[Path]) -> List[Path]:
        """The OBJ files in ``inputs`` that aren't in ``used``, after reporting
        any problems. Raises ``ValueError`` when an input can't be used."""
        objs = cb.expand_inputs(inputs)
        if not objs:
            raise ValueError('no OBJ files found in ' + ', '.join(inputs))
        new = [o for o in objs if o not in used]
        if len(new) < len(objs):
            print(f'Skipped {_count(len(objs) - len(new), "OBJ file")} already '
                  'in the config.')
        _report_problems(new, self.data_root)
        return new

    def add_objs(self, inputs: Sequence[str]) -> None:
        """Add the OBJ files in ``inputs`` that aren't in the config yet. Files
        that belong with one object already there become its variants; the rest
        become new objects with proposed values."""
        owners: Dict[Path, Set[int]] = {}
        for i, e in enumerate(self.entries):
            for path in self.files(e.obj):
                owners.setdefault(path, set()).add(i)
        missing = sum(not path.is_file() for path in owners)
        if missing:
            _warn(f"Note: can't find {_count(missing, 'OBJ file')} the config "
                  f'already uses. Its paths are read relative to '
                  f'{self.data_root}; if it was made with another --data-root, '
                  f'quit and use that one, or files may be added twice.')
        new = set(self.new_files(inputs, set(owners)))
        if not new:
            return
        taken, added = self.taken(), 0
        # Group new files together with the config's, to see which belong.
        groups = cb.group_objs(natsorted(new | set(owners), key=str),
                               self.group_by, self.separator)
        for proposed_id, members in groups.items():
            fresh = [m for m in members if m['path'] in new]
            if not fresh:
                continue
            belongs = set().union(*(owners.get(m['path'], ())
                                    for m in members))
            if len(belongs) == 1:
                add_variants(self, self.entries[belongs.pop()].obj,
                             [m['path'] for m in fresh])
                continue
            object_id = cb.unused_name(proposed_id, taken)
            taken[cb.name_key(object_id)] = object_id
            self.entries.append(Entry(cb.propose_object(
                object_id, fresh, data_root=self.data_root,
                defaults=self.defaults)))
            added += 1
        if added:
            print(f'Added {_count(added, "new object")} with proposed values.')
        self.changed = True


def add_variants(session: Session, obj: Dict, paths: Sequence[Path]) -> None:
    """Add OBJ files to ``obj`` as variants with proposed IDs."""
    taken = [v['suffix'] for v in obj['variants'] if v.get('suffix')]
    suffixes = cb.propose_suffixes(paths, session.files(obj), taken)
    obj['variants'] += [
        cb.build_variant(s, cb.config_obj_path(p, session.data_root))
        for s, p in zip(suffixes, paths)]
    print(f'Added to {_id(obj)}: variant{"" if len(paths) == 1 else "s"} '
          f'{", ".join(suffixes)}.')


def load(path: Path, *, force: bool = False) -> List[Entry]:
    """The objects in the config at ``path`` (none if it doesn't exist or
    ``force``). Problems the menu can fix are reported; a file with any other
    is refused, so nobody edits a config they then can't save."""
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
    problems = _file_only_problems(config)
    if problems:
        raise SystemExit(f"error: can't open {path}: fix these in a text "
                         'editor first, or use --force to start over:\n  '
                         + '\n  '.join(problems))
    errors = cb.validate_config(config) if config else []
    if errors:
        _warn(f'Note: {path} has problems to fix before it can be saved:\n  '
              + '\n  '.join(errors))
    return [Entry(dict(o), copy.deepcopy(dict(o))) for o in config]


def _file_only_problems(config: Sequence[Mapping]) -> List[str]:
    """Problems the menu has no way to fix: unknown fields, values of the
    wrong type, and missing variants or OBJ paths."""
    problems = []

    def check_text(where, entry, keys):
        problems.extend(f'{where}: "{k}" must be text in quotes' for k in keys
                        if not isinstance(entry.get(k), (str, type(None))))

    for i, obj in enumerate(config, 1):
        where = f'object {i} ({_id(obj)})'
        problems += [f'{where}: unknown field "{k}"'
                     for k in obj if k not in cb.OBJECT_KEYS]
        check_text(where, obj, ('id', 'prefix', 'title', 'shortTitle'))
        group = obj.get('group')
        if not isinstance(group, (str, type(None))) and not (
                isinstance(group, list)
                and all(isinstance(t, str) for t in group)):
            problems.append(f'{where}: "group" must be a title or a list of '
                            'titles, in quotes')
        if not obj['variants']:
            problems.append(f'{where}: needs at least one variant')
        for j, var in enumerate(obj['variants'], 1):
            vwhere = f'{where}, variant {j}'
            problems += [f'{vwhere}: unknown field "{k}"'
                         for k in var if k not in cb.VARIANT_KEYS]
            check_text(vwhere, var, ('suffix', 'label'))
            if not isinstance(var.get('obj'), str) or not var['obj']:
                problems.append(f'{vwhere}: missing "obj" (the OBJ file path)')
            problems += cb.check_fill(vwhere, var)
    return problems


def _report_problems(objs: Sequence[Path], data_root: Path) -> None:
    """Warn about OBJ files preppy can't build, or that are outside the data
    root."""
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


def save(session: Session, ui: Optional[LineUI] = None) -> bool:
    """Write the config if it's valid; returns whether it was written. With a
    ``ui``, offers another file name when the file can't be written."""
    errors = cb.validate_config(session.config)
    if errors:
        print('The config has problems, so it was not saved:\n  '
              + '\n  '.join(errors))
        return False
    while True:
        try:
            manifest.write_json(session.config, session.path)
            break
        except OSError as e:
            print(f"Can't write {session.path} ({e.strerror or e}).")
        other = ui.ask('Save to another file (leave empty to go back)'
                       ) if ui else None
        if not other:
            return False
        other = Path(other).expanduser()
        if other.exists() and not _yes(ui, f'Replace {other}'):
            return False
        session.path = other
    session.changed = False
    root = (f' --data-root {session.data_root}'
            if session.data_root != Path.cwd() else '')
    print(f'Saved {session.path} ({_count(len(session.entries), "object")}). '
          f'To build the viewer files, run:\n'
          f'  preppy -i {session.path} -o out/{root}')
    return True


# --- Main menu ----------------------------------------------------------------

def _id(obj: Mapping) -> str:
    return str(obj.get('id') or '?')


def _short_title(obj: Mapping, group) -> Optional[str]:
    """The name proposed for ``obj`` in ``group``; None when that's its title."""
    title = obj.get('title') or ''
    short = cb.propose_short_title(title, group)
    return None if short == title else short


def _regroup(obj: Dict, group) -> None:
    """Put ``obj`` in ``group``, or in none. Its name in the group is proposed
    again from its title, unless the name was set by hand."""
    old, name = obj.get('group'), obj.get('shortTitle')
    if old == group or (group and cb.format_group(old)
                        == cb.format_group(group)):
        return
    _set(obj, 'group', group)
    if not group:
        obj.pop('shortTitle', None)
    elif not name or name == _short_title(obj, old):
        _set(obj, 'shortTitle', _short_title(obj, group))


def _retitle(obj: Dict, title: str) -> None:
    """Set ``obj``'s title. Its name in the group is proposed again from it,
    unless the name was set by hand."""
    group = obj.get('group')
    proposed = group and obj.get('shortTitle') == _short_title(obj, group)
    _set(obj, 'title', title)
    if proposed:
        _set(obj, 'shortTitle', _short_title(obj, group))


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
    width = max(len(pad) + len(_id(session.entries[i].obj))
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
              f'{_id(obj):<{width - len(pad)}}  {name}  '
              f'({variants})')


def menu(session: Session, ui: LineUI) -> bool:
    """Run the main menu until the config is saved or the user quits;
    returns whether it was saved."""
    print(ui.hint)
    while True:
        show_objects(session)
        action = _menu_choice(ui, MAIN_MENU,
                              _choice('add edit group remove save quit'), 'q')
        if action == 'q':
            if not session.changed or _yes(
                    ui, 'Quit without saving', leaving=True):
                return False
        elif action in ('e', 'g', 'r') and not session.entries:
            print('There are no objects yet: add OBJ files with A.')
        elif action == 's':
            with _ctrl_c_goes_back():
                if save(session, ui):
                    return True
        elif action:
            with _ctrl_c_goes_back():
                {'a': _menu_add, 'e': _menu_edit, 'g': group_objects,
                 'r': _menu_remove}[action](session, ui)


def _menu_add(session: Session, ui: LineUI) -> None:
    _ask_files(ui, session.add_objs)


def _ask_files(ui: LineUI, add: Callable[[List[str]], None]) -> None:
    """Ask for OBJ files or folders and pass them to ``add``."""
    text = ui.ask('OBJ files or folders to add (separate them with spaces)')
    if not text:
        return
    try:
        add([os.path.expanduser(p) for p in _split_paths(text)])
    except ValueError as e:
        print("Can't add these:\n  " + str(e).replace('\n', '\n  '))


def _menu_edit(session: Session, ui: LineUI) -> None:
    n = ui.ask(f'Object to edit [1-{len(session.entries)}]',
               convert=_number(len(session.entries)))
    if n is not None:
        edit_object(session, display_order(session)[n], ui)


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
    names = ', '.join(_id(session.entries[i].obj) for i in picked)
    if _yes(ui, f'Remove {names}'):
        session.entries = [e for i, e in enumerate(session.entries)
                           if i not in picked]
        session.changed = True
        print(f'Removed {_count(len(picked), "object")}.')


def _summary(obj: Mapping) -> str:
    return f'{_id(obj)}: {_listing_name(obj)}'


def group_objects(session: Session, ui: LineUI) -> None:
    """Put several objects in one catalog group, proposing each one's name in
    the group from its title."""
    picked = _pick_objects(session, ui, 'Objects to put in one catalog group')
    if not picked:
        return
    objs = [session.entries[i].obj for i in picked]
    text = ui.ask(f'Catalog group (nest with "{cb.GROUP_SEP}"; '
                  f'{ui.clear_how} to list them ungrouped)',
                  cb.format_group(objs[0].get('group'))
                  or session.defaults.get('group'),
                  convert=_group_text, completions=session.known_groups())
    grouped = sum(bool(o.get('group')) for o in objs)
    if not text and not (grouped and _yes(
            ui, f'Take {_count(grouped, "object")} out of '
                f'{"its group" if grouped == 1 else "their groups"}')):
        return
    for i, obj in zip(picked, objs):
        _regroup(obj, cb.parse_group(text))
        session.entries[i].obj = cb.ordered_object(obj)
        print(f'  {_summary(obj)}')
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
        return f'{_id(obj)} (same as the ID)'
    if key == 'group':
        return cb.format_group(value) or '-'
    if key == 'shortTitle' and not value and obj.get('group'):
        return f'{obj.get("title", "")} (same as the title)'
    if key == 'nodataFill' and key in obj and value is None:
        return 'off (null in the file)'
    if isinstance(value, Mapping):
        return '(a translation per language; edit it in the file)'
    return str(value) if value else '-'


def show_object(obj: Mapping) -> None:
    _heading(f'Editing {_id(obj)}')
    width = max(len(label) for _, label, _, _ in FIELDS)
    for n, (key, label, _, _) in enumerate(FIELDS, 1):
        print(f'  {n:>2}) {label:<{width}}  {_shown(obj, key)}')
    print('Variants (* opens first):')
    _show_variants(obj)


def _show_variants(obj: Mapping) -> None:
    variants = obj.get('variants') or []
    sw = max((len(v.get('suffix') or '?') for v in variants), default=0)
    lw = max((len(v.get('label') or '-') for v in variants), default=0)
    for n, v in enumerate(variants, 1):
        mark = '*' if v.get('default') else ' '
        print(f'  {n:>2}) [{mark}] {v.get("suffix") or "?":<{sw}}  '
              f'{v.get("label") or "-":<{lw}}  {v.get("obj", "")}')


def edit_object(session: Session, index: int, ui: LineUI) -> None:
    """The editor for object ``index``: edits a copy, kept on Accept."""
    entry = session.entries[index]
    obj = copy.deepcopy(entry.obj)
    prompt = (f'Field to edit [1-{len(FIELDS)}], [V]ariants, [A]ccept, or '
              f'[C]ancel? ')
    while True:
        show_object(obj)
        action = _menu_choice(ui, prompt,
                              _choice('variants accept cancel', len(FIELDS)),
                              'c')
        if action == 'c':
            if obj == entry.obj:
                return
            if _yes(ui, 'Discard your changes to this object', leaving=True):
                return
        elif action == 'a':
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
        elif action == 'v':
            _edit_variants(session, index, obj, ui)
        elif action is not None:
            with _ctrl_c_goes_back():
                _edit_field(session, index, obj, FIELDS[action], ui)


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
        default = current or (cb.propose_short_title(obj.get('title') or '',
                                                     obj.get('group'))
                              if obj.get('group') else None)
    elif key == 'nodataFill':
        convert = _hex_color

    value = ui.ask(message, default, required=required, convert=convert,
                   completions=completions)
    if key == 'group':
        _regroup(obj, cb.parse_group(value))
        return
    if key == 'title':
        _retitle(obj, value)
        return
    if key == 'nodataFill' and value is None and current is None:
        return  # keep a null, which isn't the same as no color set
    if key == 'prefix' and value == obj.get('id'):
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
    folder changes. An object that is new or had no ID hasn't been built, so
    nothing changes."""
    if original is None or not original.get('id'):
        return
    old_id, new_id = original['id'], obj.get('id')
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
    if not moved and old_folder != new_folder:
        steps = (f'Before rebuilding, move {old_folder}/ out of your output, '
                 f'or macOS and Windows keep the old capitalization. '
                 + steps)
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


def _edit_variants(session: Session, index: int, obj: Dict, ui: LineUI):
    variants = obj['variants']
    before = (session.entries[index].original or {}).get('variants') or []

    def loaded_id(var):
        """The ID ``var`` had in the file, or None if it's new."""
        ids = [b.get('suffix') for b in before if b.get('obj') == var['obj']]
        return ids[0] if len(ids) == 1 else None

    while True:
        prompt = (f'Variant to edit [1-{len(variants)}], [A]dd, [R]emove, '
                  f'[D]efault (which opens first), or [B]ack? ')
        _heading(f'Variants of {_id(obj)} (* opens first)')
        _show_variants(obj)
        action = _menu_choice(ui, prompt,
                              _choice('add remove default back',
                                      len(variants)), 'b')
        if action == 'b':
            return
        with _ctrl_c_goes_back():
            if action == 'a':
                used = {p for i, e in enumerate(session.entries)
                        for p in session.files(obj if i == index else e.obj)}

                def add(inputs):
                    new = session.new_files(inputs, used)
                    if new:
                        add_variants(session, obj, new)
                _ask_files(ui, add)
            elif action == 'r':
                _remove_variant(variants, loaded_id, ui)
            elif action == 'd':
                _pick_default(variants, ui)
            elif action is not None:
                _edit_variant(obj, action, loaded_id(variants[action]), ui)


def _remove_variant(variants: List[Dict], loaded_id: Callable,
                    ui: LineUI) -> None:
    if len(variants) < 2:
        print('An object needs at least one variant. To remove the whole '
              'object, use Remove in the main menu.')
        return
    n = ui.ask(f'Variant to remove [1-{len(variants)}]',
               convert=_number(len(variants)))
    if n is None:
        return
    var = variants.pop(n)
    print(f'Removed variant {var.get("suffix") or "?"}.')
    if var.get('default'):
        variants[0] = cb.ordered_variant({**variants[0], 'default': True})
        print(f'{variants[0].get("suffix") or "?"} now opens first.')
    if loaded_id(var):
        print('  Note: output you already built keeps its files. After '
              'rebuilding,\n  preppy --prune removes them (unless you build '
              'with --no-hash-names).')


def _pick_default(variants: List[Dict], ui: LineUI) -> None:
    if len(variants) < 2:
        print('It has only one variant, which opens first.')
        return
    pick = ui.ask(f'Variant that opens first [1-{len(variants)}]',
                  convert=_number(len(variants)))
    if pick is None:
        return
    for n, v in enumerate(variants):
        _set(v, 'default', n == pick or None)
        variants[n] = cb.ordered_variant(v)


def _edit_variant(obj: Dict, n: int, old: Optional[str], ui: LineUI) -> None:
    """Ask for variant ``n``'s ID and name. ``old`` is the ID it was loaded
    with, for the rename note."""
    variants = obj['variants']
    var = variants[n]
    taken = {cb.name_key(v['suffix']): v['suffix']
             for i, v in enumerate(variants) if i != n and v.get('suffix')}
    suffix = ui.ask('Variant ID (used in file names and links)',
                    var.get('suffix'), required=True,
                    convert=_url_safe(taken, 'Variant ID', 'in this object'))
    label = ui.ask("Variant name (shown in the viewer's switcher)",
                   var.get('label'))
    var['suffix'] = suffix
    _set(var, 'label', label)
    variants[n] = cb.ordered_variant(var)
    if old and old != suffix:
        folder = manifest.object_prefix(obj)
        if old.casefold() == suffix.casefold():
            cleanup = (f'Before rebuilding, delete {folder}_{old}.* from your '
                       f'output, or macOS and Windows keep the old '
                       f'capitalization.')
        else:
            cleanup = ('After rebuilding, preppy --prune removes the old files '
                       '(unless you build with --no-hash-names).')
        print(f"  Note: this changes the variant's\n"
              f'    - files: {folder}_{old}.* -> {folder}_{suffix}.*\n'
              f'    - viewer links: &variant={old} -> &variant={suffix}\n'
              + textwrap.fill(f'{cleanup} To update a catalog, merge the '
                              f'rebuilt output into it with '
                              f'preppy-merge-items --update.', 76,
                              initial_indent='  ', subsequent_indent='  '))


# --- Command line -------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='preppy-config',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description='''\
Create or change a preppy input config.

Opens the config file (-o) if it exists, and adds any OBJ files you give as new
objects: by default, one object per folder, with each OBJ file a variant such
as RGB or IR. Files that belong with an object already in the config are added
to it as variants. Every new object gets proposed values (its ID, title, variant IDs
and so on). Then a menu lists the objects, so you can edit them, put them in
catalog groups, remove them, and save.''',
        epilog=EXAMPLES)
    parser.add_argument('inputs', nargs='*', metavar='OBJ',
                        help='OBJ files, or folders to search for OBJ files, '
                             'to add. Files already in the config are '
                             'skipped')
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
    if output.is_dir():
        raise SystemExit(f"error: can't write {output}: it's a folder. Give a "
                         'file name, such as '
                         f"{output / 'config.json'}")
    # Saving writes a new file beside the old one, so it needs the folder too.
    if not (os.access(folder, os.W_OK)
            and (not output.exists() or os.access(output, os.W_OK))):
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
