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
from typing import (Callable, Dict, Iterable, List, Mapping, Optional,
                    Sequence, Set, Union)

from natsort import natsorted

from preppy import config_builder as cb
from preppy import manifest

CLEAR = '-'
OFF = 'off'  # a null nodataFill, which turns off an inherited color

EXAMPLES = '''\
examples:
  preppy-config meshes/ -o config.json --credit "(c) University of Kentucky"
  preppy-config meshes/*.obj --group-by name   # frag01_rgb.obj -> frag01 / rgb
  preppy-config PHerc0118/ --catalog-group "P.Herc. 118"   # list them under P.Herc. 118 on the website
  preppy-config -o config.json                 # change a config you already have
  preppy-config meshes/ --yes                  # add with the proposed values and save, no menu
'''

MAIN_MENU = ('[A]dd OBJ files, [E]dit, [G]roup, [M]ove, [R]emove, [S]ave, or '
             '[Q]uit? ')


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
    """``all``, ``1,3-5`` or ``1 3-5`` as 0-based indexes; ``ValueError`` if
    out of range."""
    if value.strip().lower() == 'all':
        return list(range(count))
    picks = []
    for part in re.split(r'[,\s]+', re.sub(r'\s*-\s*', '-', value.strip())):
        first, dash, last = part.partition('-')
        if not first.isdecimal() or (dash and not last.isdecimal()):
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


def _color(value: str) -> str:
    """Converter: a hex color, or ``off`` for none, even an inherited one."""
    if value.lower() == OFF:
        return OFF
    try:
        return cb.normalize_hex(value)
    except ValueError:
        raise ValueError('Enter a hex color such as #FF7F00, or '
                         f'"{OFF}".') from None


def _file_key(path: Path):
    """Identifies a file even if its path is typed in other capitalization, on
    disks that ignore it."""
    try:
        stat = path.stat()
    except OSError:
        return path
    return str(path).casefold(), stat.st_dev, stat.st_ino


# --- The config being edited -------------------------------------------------

@dataclass
class Entry:
    """One object in the config, with how it looked when the file was loaded
    (None for an object added this session), for the rename notes."""
    obj: Dict
    original: Optional[Dict] = None


def _names_used(objs: Sequence[Mapping]) -> Dict[str, str]:
    return {cb.name_key(name): name for obj in objs
            for name in (obj.get('id'), manifest.object_prefix(obj)) if name}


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
    #: The config as it was opened, for the cleanup steps shown on saving.
    loaded: List[Mapping] = field(default_factory=list)
    #: Objects moved out of the one being edited, added when it's accepted.
    split: List[Dict] = field(default_factory=list)

    @property
    def config(self) -> List[Dict]:
        return [e.obj for e in self.entries]

    def taken(self, skip: Optional[int] = None) -> Dict[str, str]:
        """Every object's ID and output folder by ``name_key``, except
        object ``skip``'s."""
        objs = [e.obj for i, e in enumerate(self.entries) if i != skip]
        return _names_used([*objs, *self.split])

    def known_groups(self) -> List[str]:
        return list(dict.fromkeys(
            cb.format_group(e.obj['group']) for e in self.entries
            if e.obj.get('group') and _group_ok(e.obj)))

    def to_group(self, text: Optional[str]):
        """Converter: typed text as a ``group`` value. A group already in the
        config keeps its form, since its title may contain the separator."""
        known = {cb.format_group(e.obj['group']): e.obj['group']
                 for e in self.entries
                 if e.obj.get('group') and _group_ok(e.obj)}
        return known[text] if text in known else cb.parse_group(text)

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
        used_keys = {_file_key(p) for p in used}
        new = [o for o in objs if _file_key(o) not in used_keys]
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
        defaults = {**self.defaults,
                    'group': self.to_group(self.defaults.get('group'))}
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
                defaults=defaults)))
            added += 1
        if added:
            print(f'Added {_count(added, "new object")} with proposed values.')
        self.changed = True


def add_variants(session: Session, obj: Dict, paths: Sequence[Path]) -> None:
    """Add OBJ files to ``obj`` as variants with proposed IDs, and the credit,
    date and background color given for new files where they differ."""
    taken = [v['suffix'] for v in obj['variants'] if v.get('suffix')]
    suffixes = cb.propose_suffixes(paths, session.files(obj), taken)
    own = {k: session.defaults[k] for k in _SCAN_FIELDS
           if session.defaults.get(k) and session.defaults[k] != obj.get(k)}
    obj['variants'] += [cb.ordered_variant({
        **cb.build_variant(s, cb.config_obj_path(p, session.data_root)), **own})
        for s, p in zip(suffixes, paths)]
    print(f'Added to {_id(obj)}: variant{"" if len(paths) == 1 else "s"} '
          f'{", ".join(suffixes)}.')
    if obj.get('nodataFill') and not session.defaults.get('nodataFill'):
        print(f"  Uses {_id(obj)}'s background color, {obj['nodataFill']}. If "
              "that's wrong for this scan, edit the variant.")
    units = obj.get('units') or manifest.DEFAULT_UNITS
    given = session.defaults.get('units')
    if given and given != units:
        _warn(f'Warning: {_id(obj)} is measured in {units}, so these files will '
              f'be too, not in {given}: an object has only one unit. If they '
              f'are in {given}, move them out into an object of their own (E, '
              'V, then M) and set its "units" in the config file.')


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
    config = [{**_without_nulls(o),
               'variants': [_without_nulls(v) for v in o['variants']]}
              for o in config]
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


def _without_nulls(entry: Mapping) -> Dict:
    """``entry`` without its null fields, which mean the same as leaving them
    out; except for ``nodataFill``, where null turns off an inherited color."""
    return {k: v for k, v in entry.items()
            if v is not None or k == 'nodataFill'}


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
        other = Path(os.path.expanduser(other))
        if os.path.exists(other) and not _yes(ui, f'Replace {other}'):
            return False
        session.path = other
    session.changed = False
    root = (f' --data-root {session.data_root}'
            if session.data_root != Path.cwd() else '')
    print(f'Saved {session.path} ({_count(len(session.entries), "object")}). '
          f'To build the viewer files, run:\n'
          f'  preppy -i {session.path} -o out/{root}')
    steps = _cleanup_steps(session.loaded, session.config)
    if steps:
        print('\nIf you already built this config, some of that output is out '
              'of date:\n' + '\n'.join(steps))
    return True


def _cleanup_steps(loaded: Sequence[Mapping],
                   final: Sequence[Mapping]) -> List[str]:
    """What to do about output built from the config as it was ``loaded``, now
    that it's ``final``. Comparing the two, rather than following each change,
    keeps an ID or folder that another object has taken over."""
    def outputs(config):
        """Object IDs, folders, variant files and variant links."""
        ids, folders, files, links = {}, {}, {}, {}
        for obj in config:
            if not obj.get('id'):
                continue  # never built
            folder = manifest.object_prefix(obj)
            ids[obj['id']] = folders[folder] = None
            for var in obj['variants']:
                files[folder, f'{folder}/{folder}_{var.get("suffix")}.*'] = None
                links[obj['id'], var.get('suffix')] = None
        return ids, folders, files, links

    ids, folders, files, links = outputs(loaded)
    new_ids, new_folders, new_files, new_links = outputs(final)

    # A change of capitalization only is the same file on macOS and Windows,
    # so deleting the "old" one after rebuilding would delete the new one.
    def changed(old, new):
        kept = {n.casefold() for n in new}
        return ([o for o in old if o.casefold() not in kept],
                [o for o in old if o.casefold() in kept and o not in new])

    gone, recased = changed(folders, new_folders)
    gone_files, recased_files = changed(
        [name for folder, name in files if folder in new_folders],
        [name for _, name in new_files])
    gone_ids = [i for i in ids if i not in new_ids]
    dead_links = [f'?object={i}' for i in gone_ids] + [
        f'?object={i}&variant={v}' for i, v in links
        if i in new_ids and (i, v) not in new_links]

    steps = []

    def step(text, names):
        if names:
            steps.append(textwrap.fill(f'{text} {", ".join(names)}', 76,
                                       initial_indent='  - ',
                                       subsequent_indent='    ',
                                       break_on_hyphens=False,
                                       break_long_words=False))
    step('Before rebuilding, move these out of your output, or macOS and '
         'Windows keep the old capitalization:',
         [f'{f}/' for f in recased] + recased_files)
    step('After rebuilding, delete from your output:', [f'{f}/' for f in gone])
    step('Rebuild with preppy --prune to delete these (or delete them yourself '
         'if you build with --no-hash-names):', gone_files)
    step('Viewer links that stop working:', dead_links)
    if steps:
        steps.append('  - To update a catalog with the rebuilt output:\n'
                     '      preppy-merge-items <rebuilt output>/ --update '
                     '<catalog>/' + ''.join(f' --remove {i}' for i in gone_ids))
    return steps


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
                              _choice('add edit group move remove save '
                                      'quit'), 'q')
        if action == 'q':
            if not session.changed or _yes(
                    ui, 'Quit without saving', leaving=True):
                return False
        elif action in ('e', 'g', 'm', 'r') and not session.entries:
            print('There are no objects yet: add OBJ files with A.')
        elif action == 's':
            with _ctrl_c_goes_back():
                if save(session, ui):
                    return True
        elif action:
            with _ctrl_c_goes_back():
                {'a': _menu_add, 'e': _menu_edit, 'g': group_objects,
                 'm': move_objects, 'r': _menu_remove}[action](session, ui)


def _menu_add(session: Session, ui: LineUI) -> None:
    _ask_files(ui, session.add_objs)


def _ask_files(ui: LineUI, add: Callable[[List[str]], None]) -> None:
    """Ask for OBJ files or folders and pass them to ``add``."""
    text = ui.ask('OBJ files or folders to add (separate them with spaces)')
    if not text:
        return
    try:
        add([os.path.expanduser(p) for p in _split_paths(text)])
    except (ValueError, OSError) as e:  # OSError: e.g. permission denied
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


#: Details that belong to each scan, so a move never changes them. Objects can
#: have them too, as the default for their variants.
_SCAN_FIELDS = {'credit': 'credit line', 'date': 'capture date',
                'nodataFill': 'background color'}
#: Details a move loses, because a variant has no place for them.
_LOST_FIELDS = {'title': 'title', 'titles': 'translated titles',
                'subtitle': 'subtitle', 'inventory': 'inventory number'}


def move_objects(session: Session, ui: LineUI) -> None:
    """Turn objects into variants of another, for files that were grouped
    wrongly when they were added."""
    if len(session.entries) < 2:
        print('There is no other object to move this one into.')
        return
    picked = _pick_objects(session, ui, 'Objects to turn into variants of '
                                        'another object')
    if not picked:
        return
    order = display_order(session)

    def other_object(value):
        i = order[_number(len(order))(value)]
        if i in picked:
            raise ValueError("That's one of the objects being moved.")
        return i
    target_index = ui.ask(f'Object to move them into [1-{len(order)}]',
                          convert=other_object)
    if target_index is None:
        return
    target = session.entries[target_index].obj
    objs = [session.entries[i].obj for i in picked]
    units = target.get('units') or manifest.DEFAULT_UNITS
    for obj in objs:
        theirs = obj.get('units') or manifest.DEFAULT_UNITS
        if theirs != units:
            print(f"Can't move {_id(obj)}: it's measured in {theirs} and "
                  f'{_id(target)} in {units}, and an object has only one unit.')
            return
    lost = [f'{_id(o)}: {label}' for o in objs
            for k, label in _LOST_FIELDS.items()
            if o.get(k) and not (k == 'title' and o[k] == o.get('id'))]
    if lost:
        print("These will be lost, because variants can't have them:\n  "
              + '\n  '.join(lost))
        if not _yes(ui, 'Move anyway'):
            return

    # Ask every question before changing anything, so Ctrl-C undoes the move.
    taken = _suffixes_used(target['variants'])
    moved = []
    for obj, name in zip(objs, _names_apart(objs, target)):
        for var in obj['variants']:
            print(f'\n{var["obj"]}')
            named = _ask_variant_names(
                var, _moved_suffix(obj, var, name, taken), taken, ui)
            taken.update(_suffixes_used([named]))
            moved.append((obj, named))
    _keep_from_spreading(target, objs)
    target['variants'] += [_moved_variant(obj, var, target)
                           for obj, var in moved]
    session.entries[target_index].obj = cb.ordered_object(target)
    session.entries = [e for i, e in enumerate(session.entries)
                       if i not in picked]
    session.changed = True
    print(f'Moved {", ".join(_id(o) for o in objs)} into {_id(target)}, which '
          f'now has {_count(len(target["variants"]), "variant")}. If its own '
          'ID, title\nor variant IDs no longer fit, change them with E.')


def _keep_from_spreading(target: Dict, objs: Sequence[Mapping]) -> None:
    """Move ``target``'s credit, date or background color onto its own
    variants, when one of ``objs`` has none and would otherwise take it on."""
    moved = []
    for key, label in _SCAN_FIELDS.items():
        if key in target and any(key not in o and key not in v
                                 for o in objs for v in o['variants']):
            value = target.pop(key)
            for n, v in enumerate(target['variants']):
                target['variants'][n] = cb.ordered_variant({key: value, **v})
            moved.append(label)
    if moved:
        print('\n' + textwrap.fill(
            f"{_id(target)}'s {' and '.join(moved)} now "
            f'{"belongs" if len(moved) == 1 else "belong"} to the variants it '
            'already had, so what moves in keeps its own. To change one, edit '
            'the variant.', 76))


def _names_apart(objs: Sequence[Mapping], target: Mapping) -> List[str]:
    """What sets each object's ID apart from the others' and ``target``'s:
    ``ir`` for ``frag01_ir`` moving into ``frag01_rgb``."""
    return cb.strip_shared_prefix([_id(o) for o in [*objs, target]])[:-1]


def _moved_suffix(obj: Mapping, var: Mapping, name: str,
                  taken: Mapping[str, str]) -> str:
    """The variant ID proposed for ``var`` in its new object: its own, unless
    that's taken or only repeats the ID of the object it comes from."""
    own = var.get('suffix')
    if len(obj['variants']) == 1 and (
            not own or own == obj.get('id') or cb.name_key(own) in taken):
        own = cb.slugify(name, 'variant')
    return cb.unused_name(own or 'variant', taken)


def _moved_variant(obj: Mapping, var: Mapping, target: Mapping) -> Dict:
    """``var`` for its new object, keeping what it got from its old one."""
    kept = {k: obj[k] for k in (*_SCAN_FIELDS, 'description')
            if k in obj and k not in var
            and (k not in target or obj[k] != target[k])}
    return cb.ordered_variant({**var, **kept, 'default': None})


def _summary(obj: Mapping) -> str:
    return f'{_id(obj)}: {_listing_name(obj)}'


def group_objects(session: Session, ui: LineUI) -> None:
    """Put several objects in one catalog group, proposing each one's name in
    the group from its title."""
    picked = _pick_objects(session, ui, 'Objects to put in one catalog group')
    if not picked:
        return
    objs = [session.entries[i].obj for i in picked]
    group = ui.ask(f'Catalog group (nest with "{cb.GROUP_SEP}"; '
                   f'{ui.clear_how} to list them ungrouped)',
                   cb.format_group(objs[0].get('group'))
                   or session.defaults.get('group'),
                   convert=session.to_group,
                   completions=session.known_groups())
    grouped = sum(bool(o.get('group')) for o in objs)
    if not group and not (grouped and _yes(
            ui, f'Take {_count(grouped, "object")} out of '
                f'{"its group" if grouped == 1 else "their groups"}')):
        return
    for i, obj in zip(picked, objs):
        _regroup(obj, group)
        session.entries[i].obj = cb.ordered_object(obj)
        print(f'  {_summary(obj)}')
    session.changed = True


# --- Object editor --------------------------------------------------------------

_COLOR_NOTE = (f'hex, or "{OFF}"; painted over so it doesn\'t bleed into the '
               'edges')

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
    ('nodataFill', 'Texture background color', _COLOR_NOTE, False),
)

#: The same for a variant. One left empty uses the object's, if it has one.
VARIANT_FIELDS = (
    ('suffix', 'Variant ID', 'used in file names and links', True),
    ('label', 'Variant name', "shown in the viewer's switcher", False),
    ('credit', 'Credit line', 'copyright or attribution', False),
    ('date', 'Capture date', 'e.g. 2026-01-31', False),
    ('method', 'Imaging method', None, False),
    ('description', 'Description', None, False),
    ('nodataFill', 'Texture background color', _COLOR_NOTE, False),
)


def _value_text(entry: Mapping, key: str) -> str:
    value = entry.get(key)
    if key == 'nodataFill' and key in entry and value is None:
        return OFF
    if isinstance(value, Mapping):
        return '(a translation per language; edit it in the file)'
    return str(value) if value else '-'


def _shown(obj: Mapping, key: str) -> str:
    """An object's field as the editor shows it."""
    value = obj.get(key)
    if key == 'prefix' and not value:
        return f'{_id(obj)} (same as the ID)'
    if key == 'group':
        return cb.format_group(value) or '-'
    if key == 'shortTitle' and not value and obj.get('group'):
        return f'{obj.get("title", "")} (same as the title)'
    text = _value_text(obj, key)
    own = sum(key in v for v in obj['variants'])
    if own and key in (*_SCAN_FIELDS, 'description'):
        text += f' ({_count(own, "variant")} set separately: see V)'
    return text


def _shown_for_variant(obj: Mapping, var: Mapping, key: str) -> str:
    """A variant's field as the editor shows it, with what it inherits."""
    if key not in var and key in obj and key in (*_SCAN_FIELDS, 'description'):
        return f"{_value_text(obj, key)} (the object's)"
    return _value_text(var, key)


def _show_fields(fields: Sequence, shown: Callable[[str], str]) -> None:
    width = max(len(label) for _, label, _, _ in fields)
    for n, (key, label, _, _) in enumerate(fields, 1):
        print(f'  {n:>2}) {label:<{width}}  {shown(key)}')


def show_object(obj: Mapping) -> None:
    _heading(f'Editing {_id(obj)}')
    _show_fields(FIELDS, lambda key: _shown(obj, key))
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
    session.split = []
    prompt = (f'Field to edit [1-{len(FIELDS)}], [V]ariants, [A]ccept, or '
              f'[C]ancel? ')
    while True:
        show_object(obj)
        action = _menu_choice(ui, prompt,
                              _choice('variants accept cancel', len(FIELDS)),
                              'c')
        if action == 'c':
            if obj == entry.obj or _yes(
                    ui, 'Discard your changes to this object', leaving=True):
                session.split = []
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
            session.entries[index + 1:index + 1] = [
                Entry(o) for o in session.split]
            session.split = []
            return
        elif action == 'v':
            _edit_variants(session, index, obj, ui)
        elif action is not None:
            with _ctrl_c_goes_back():
                _edit_field(session, index, obj, FIELDS[action], ui)


def _ask_field(entry: Dict, spec, ui: LineUI,
               convert: Optional[Callable] = None) -> None:
    """Ask for and set a field that needs nothing but its own value."""
    key, label, note, required = spec
    if isinstance(entry.get(key), Mapping):
        print(f'{label} has a translation per language; edit it in the file.')
        return
    color = key == 'nodataFill'
    value = ui.ask(f'{label} ({note})' if note else label,
                   None if _value_text(entry, key) == '-'
                   else _value_text(entry, key), required=required,
                   convert=_color if color else convert)
    if color and value == OFF:
        entry[key] = None
    else:
        _set(entry, key, value)


def _edit_field(session: Session, index: int, obj: Dict, spec, ui: LineUI):
    key, label, note, required = spec
    if key not in ('id', 'prefix', 'title', 'group', 'shortTitle'):
        _ask_field(obj, spec, ui)
        return
    message = f'{label} ({note})' if note else label
    current = obj.get(key)
    convert, completions = None, ()
    default = str(current) if current else None
    taken = session.taken(skip=index)
    if key == 'id':
        convert = _url_safe(taken, 'Object ID', 'by another object')
    elif key == 'prefix':
        convert = _url_safe(taken, 'Output folder', 'by another object')
        default = manifest.object_prefix(obj)
    elif key == 'group':
        convert, completions = session.to_group, session.known_groups()
        default = cb.format_group(current)
    elif key == 'shortTitle':
        default = current or (cb.propose_short_title(obj.get('title') or '',
                                                     obj.get('group'))
                              if obj.get('group') else None)

    value = ui.ask(message, default, required=required, convert=convert,
                   completions=completions)
    if key == 'group':
        _regroup(obj, value)
        return
    if key == 'title':
        _retitle(obj, value)
        return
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
    old_folder = manifest.object_prefix(original)
    new_folder = manifest.object_prefix(obj)
    changes = []
    if new_folder != old_folder:
        changes.append(f'output folder and files: {old_folder}/ -> '
                       f'{new_folder}/')
    if obj.get('id') != original['id']:
        changes.append(f'viewer links: ?object={original["id"]} -> '
                       f'?object={obj.get("id")}')
    _print_changes('object', changes)


def _print_changes(what: str, changes: Sequence[str]) -> None:
    if changes:
        print(f"  Note: this changes the {what}'s\n"
              + ''.join(f'    - {c}\n' for c in changes)
              + "  If you've built it before, saving shows what to clean up.")


def _edit_variants(session: Session, index: int, obj: Dict, ui: LineUI):
    variants = obj['variants']
    before = (session.entries[index].original or {}).get('variants') or []

    def loaded_id(var):
        """The ID ``var`` had in the file, or None if it's new."""
        ids = [b.get('suffix') for b in before if b.get('obj') == var['obj']]
        return ids[0] if len(ids) == 1 else None

    while True:
        prompt = (f'Variant to edit [1-{len(variants)}], [A]dd, [M]ove out, '
                  f'[R]emove, [D]efault (which opens first), or [B]ack? ')
        _heading(f'Variants of {_id(obj)} (* opens first)')
        _show_variants(obj)
        action = _menu_choice(ui, prompt,
                              _choice('add move remove default back',
                                      len(variants)), 'b')
        if action == 'b':
            return
        with _ctrl_c_goes_back():
            if action == 'a':
                used = {p for i, e in enumerate(session.entries)
                        for p in session.files(obj if i == index else e.obj)}
                used.update(p for o in session.split for p in session.files(o))

                def add(inputs):
                    new = session.new_files(inputs, used)
                    if new:
                        add_variants(session, obj, new)
                _ask_files(ui, add)
            elif action == 'm':
                _move_out(session, index, obj, ui)
            elif action == 'r':
                _remove_variant(variants, ui)
            elif action == 'd':
                _pick_default(variants, ui)
            elif action is not None:
                _edit_variant(obj, action, loaded_id(variants[action]), ui)


def _remove_variant(variants: List[Dict], ui: LineUI) -> None:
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
    _keep_a_default([var], variants)


def _keep_a_default(removed: Sequence[Mapping], variants: List[Dict]) -> None:
    """Choose a new default variant if it was among ``removed``."""
    if any(v.get('default') for v in removed):
        variants[0] = cb.ordered_variant({**variants[0], 'default': True})
        print(f'{variants[0].get("suffix") or "?"} now opens first.')


def _move_out(session: Session, index: int, obj: Dict, ui: LineUI) -> None:
    """Turn some of ``obj``'s variants into one new object, which is added
    when the edits to ``obj`` are accepted."""
    variants = obj['variants']
    if len(variants) < 2:
        print('It has only one variant, so there is nothing to move out.')
        return
    picked = ui.pick_many(
        'Variants to move out into one new object',
        [f'{v.get("suffix") or "?"}: {v["obj"]}' for v in variants])
    if not picked:
        return
    if len(picked) == len(variants):
        print(f'Leave at least one variant in {_id(obj)}.')
        return
    files = session.files(obj)
    taken = {**session.taken(skip=index), **_names_used([obj])}
    object_id = ui.ask(
        'Object ID for the new object',
        cb.unused_name(_split_id([files[n] for n in picked],
                                 [f for n, f in enumerate(files)
                                  if n not in picked]), taken),
        required=True, convert=_url_safe(taken, 'Object ID',
                                         'by another object'))
    moved = [variants[n] for n in picked]
    used, named = {}, []
    for var, suffix in zip(moved, _split_suffixes(
            moved, [files[n] for n in picked])):
        print(f'\n{var["obj"]}')
        named.append(_ask_variant_names(var, suffix, used, ui))
        used.update(_suffixes_used(named))
    session.split.append(_split_object(object_id, obj, named))
    variants[:] = [v for n, v in enumerate(variants) if n not in picked]
    print(f'{object_id} will be an object of its own, with '
          f'{_count(len(moved), "variant")}, once you accept your changes to '
          f'{_id(obj)}.')
    _keep_a_default(moved, variants)
    _share_with_object(obj, _SCAN_FIELDS)


def _split_id(files: Sequence[Path], others: Sequence[Path]) -> str:
    """The object ID proposed for ``files``: their folder's name if none of
    ``others`` is in it, else what their file names have in common."""
    folders = {f.parent for f in files}
    if len(folders) == 1 and not folders & {f.parent for f in others}:
        name = files[0].parent.name
    else:
        stems = [f.stem for f in files]
        own = cb.strip_shared_prefix(stems)[0] if len(stems) > 1 else ''
        name = stems[0][:len(stems[0]) - len(own)].rstrip('_-. ') or stems[0]
    return cb.slugify(name, 'object')


def _split_suffixes(variants: Sequence[Mapping],
                    files: Sequence[Path]) -> List[Optional[str]]:
    """Variant IDs proposed for ``variants`` in their new object: their own,
    but when those came from the file names, without what is now the object's
    name."""
    ids = [v.get('suffix') for v in variants]
    if all(i and f.stem.endswith(i) for i, f in zip(ids, files)):
        return cb.strip_shared_prefix(ids)
    return ids


def _split_object(object_id: str, source: Mapping,
                  variants: Sequence[Mapping]) -> Dict:
    """A new object holding ``variants`` of ``source``, in the same catalog
    group and with the same units, credit, date and background color. A
    variant that opened first still does."""
    first = manifest.default_variant_index(variants)
    variants = [dict(v, default=True if n == first else None)
                for n, v in enumerate(variants)]
    obj = {'id': object_id, 'title': object_id, 'group': source.get('group'),
           'variants': [cb.ordered_variant(v) for v in variants],
           **{k: source[k] for k in ('units', *_SCAN_FIELDS) if k in source}}
    _share_with_object(obj, (*_SCAN_FIELDS, 'description'))
    if obj['group']:
        obj['shortTitle'] = _short_title(obj, obj['group'])
    return cb.ordered_object(obj)


def _share_with_object(obj: Dict, keys: Iterable[str]) -> None:
    """Set on ``obj`` itself each value its variants all have the same of."""
    variants = obj['variants']
    for key in keys:
        if all(key in v and v[key] == variants[0][key] for v in variants):
            obj[key] = variants[0][key]
            for v in variants:
                del v[key]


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


def _suffixes_used(variants: Iterable[Mapping]) -> Dict[str, str]:
    return {cb.name_key(v['suffix']): v['suffix']
            for v in variants if v.get('suffix')}


def _ask_variant_names(var: Mapping, suffix: Optional[str],
                       taken: Dict[str, str], ui: LineUI) -> Dict:
    """``var`` with the ID and name answered, proposing ``suffix`` as its ID."""
    suffix = ui.ask('Variant ID (used in file names and links)', suffix,
                    required=True,
                    convert=_url_safe(taken, 'Variant ID', 'in this object'))
    label = ui.ask("Variant name (shown in the viewer's switcher)",
                   var.get('label'))
    return cb.ordered_variant({**var, 'suffix': suffix, 'label': label})


def _edit_variant(obj: Dict, n: int, old: Optional[str], ui: LineUI) -> None:
    """The editor for variant ``n``. ``old`` is the ID it was loaded with, for
    the rename note."""
    variants = obj['variants']
    prompt = f'Field to edit [1-{len(VARIANT_FIELDS)}], or [B]ack? '
    while True:
        var = variants[n]
        _heading(f'Variant {var.get("suffix") or "?"} of {_id(obj)}')
        print(f'  {var["obj"]}')
        _show_fields(VARIANT_FIELDS,
                     lambda key: _shown_for_variant(obj, var, key))
        action = _menu_choice(ui, prompt,
                              _choice('back', len(VARIANT_FIELDS)), 'b')
        if action == 'b':
            return
        if action is None:
            continue
        taken = _suffixes_used(v for i, v in enumerate(variants) if i != n)
        with _ctrl_c_goes_back():
            spec = VARIANT_FIELDS[action]
            _ask_field(var, spec, ui,
                       _url_safe(taken, 'Variant ID', 'in this object')
                       if spec[0] == 'suffix' else None)
            variants[n] = cb.ordered_variant(var)
            if spec[0] == 'suffix' and old and old != var['suffix']:
                folder = manifest.object_prefix(obj)
                _print_changes('variant', [
                    f'files: {folder}_{old}.* -> {folder}_{var["suffix"]}.*',
                    f'viewer links: &variant={old} -> '
                    f'&variant={var["suffix"]}'])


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
        'Values given to the files being added. Credit, date and background\n'
        'color also apply to files added to an object already in the config.')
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
    """Stop before anything else if the config can't be saved where asked. A
    missing folder is fine: saving creates it."""
    if output.is_dir():
        raise SystemExit(f"error: can't write {output}: it's a folder. Give a "
                         'file name, such as '
                         f"{output / 'config.json'}")
    folder = output.parent
    existing = next(p for p in (folder, *folder.absolute().parents)
                    if p.exists())
    if not existing.is_dir():
        raise SystemExit(f"error: can't write {output}: {existing} is a file, "
                         'not a folder')
    # Saving writes a new file beside the old one, so it needs the folder too.
    if not (os.access(existing, os.W_OK)
            and (not output.exists() or os.access(output, os.W_OK))):
        raise SystemExit(f"error: can't write {output}: permission denied")
    if existing != folder:
        _warn(f"Note: folder {folder} doesn't exist yet. Saving will create "
              'it.')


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
    session.loaded = [e.original for e in session.entries]
    session.changed = args.force and output.exists()
    if args.inputs:
        try:
            session.add_objs(args.inputs)
        except (ValueError, OSError) as e:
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
            cb.parse_group(args.catalog_group)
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
