"""Detection and version checks for the external CLI tools the delivery
pipeline shells out to.

The pipeline does its real work by invoking command-line tools that must be on
``PATH``:

- ``mogrify`` (ImageMagick) — texture normalization.
- ``ktx`` (KTX-Software **>= v5**, ``ktx create``) — KTX2/Basis encoding.
- ``gltfpack`` (meshoptimizer) — OBJ -> decimated, meshopt-compressed geometry.
- ``gltf-transform`` (Node) — embeds the KTX2 into the variant glb.

Node-installed CLIs are invoked as ``<name>.cmd`` on Windows (npm creates a
``.cmd`` shim); this mirrors the historical ``platform.system()`` handling that
``convert.py`` used for ``obj2gltf`` / ``gltf-pipeline``. Native binaries
(``ktx``, ``mogrify``) are resolved by :func:`shutil.which` as-is.

Use :func:`check_all` (or the ``preppy-check-tools`` console script) to report
what is available, and :func:`require` in the leaf modules to fail early with an
actionable message when a needed tool is missing or too old.
"""

import functools
import os
import platform
import re
import shutil
import subprocess as sp
from dataclasses import dataclass, field
from typing import Dict, Iterable, Optional, Tuple

_IS_WINDOWS = platform.system() == 'Windows'

# Semantic-version-ish token, optionally prefixed by 'v' (e.g. "v5.0.0", "0.22").
_VERSION_RE = re.compile(r'v?(\d+)\.(\d+)(?:\.(\d+))?')

#: Default wall-clock limit (seconds) for a single external tool invocation via
#: :func:`run`. Generous — encoding/decimating a large mesh legitimately takes a
#: while — but bounded so a wedged tool can't hang a whole batch indefinitely.
#: The ``preppy`` ``--tool-timeout`` flag overrides this at startup.
DEFAULT_TIMEOUT: Optional[float] = 600.0

#: Short, fixed limit for version probes (:func:`check_tool`); reading a version
#: banner should be instant, so a hang there is always a problem.
_VERSION_TIMEOUT = 30.0


@dataclass(frozen=True)
class ToolSpec:
    """Static description of an external CLI dependency."""
    name: str
    #: True for npm-installed CLIs, which are invoked as ``<name>.cmd`` on
    #: Windows. Native binaries (resolved by :func:`shutil.which`) stay False.
    node_cli: bool = False
    #: Arguments used to coax the tool into printing its version. gltfpack has no
    #: version flag, so an empty tuple runs it with no args and parses the usage
    #: banner. Nonzero exit is tolerated; only the output is inspected.
    version_args: Tuple[str, ...] = ('--version',)
    #: Minimum acceptable version, inclusive. ``None`` means any version is fine.
    min_version: Optional[Tuple[int, int, int]] = None

    @property
    def executable(self) -> str:
        """Platform-appropriate executable name to hand to subprocess."""
        if self.node_cli and _IS_WINDOWS:
            return f'{self.name}.cmd'
        return self.name


# The tools the new delivery path depends on. ``mogrify`` is included because it
# is still required; ``obj2gltf`` / ``gltf-pipeline`` are intentionally absent
# (legacy path, deprecated).
TOOLS: Dict[str, ToolSpec] = {
    # `magick` is the ImageMagick 7 driver used by texture.py (src -> dst
    # conversion); `mogrify` is kept for the legacy convert.py path.
    'magick': ToolSpec('magick', node_cli=False, version_args=('--version',)),
    'mogrify': ToolSpec('mogrify', node_cli=False, version_args=('--version',)),
    'ktx': ToolSpec('ktx', node_cli=False, version_args=('--version',),
                    min_version=(5, 0, 0)),
    # gltfpack is distributed on npm (a .cmd shim on Windows) and has no version
    # flag; running it with no args prints a usage banner beginning with the
    # version.
    'gltfpack': ToolSpec('gltfpack', node_cli=True, version_args=()),
    # The KTX2 embed step runs a bundled Node helper (assemble.embed) rather than
    # the gltf-transform CLI, so `node` itself is the dependency. The helper's
    # own npm deps are reported separately (assemble.node_deps_installed).
    'node': ToolSpec('node', node_cli=False, version_args=('--version',),
                     min_version=(20, 0, 0)),
}


@dataclass
class ToolStatus:
    """Result of probing a single tool."""
    spec: ToolSpec
    found: bool
    path: Optional[str] = None
    version: Optional[Tuple[int, int, int]] = None
    version_str: Optional[str] = None
    #: True/False when a ``min_version`` applies and the version could be read;
    #: None when there is no minimum or the version could not be parsed.
    version_ok: Optional[bool] = None
    messages: list = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def ok(self) -> bool:
        """Usable: present and, if a minimum applies, not known to be too old."""
        return self.found and self.version_ok is not False


def _parse_version(text: str) -> Optional[Tuple[int, int, int]]:
    """Extract the first semantic-version-ish token from tool output."""
    m = _VERSION_RE.search(text or '')
    if not m:
        return None
    major, minor, patch = m.group(1), m.group(2), m.group(3)
    return int(major), int(minor), int(patch) if patch is not None else 0


def _fmt_version(v: Optional[Tuple[int, int, int]]) -> str:
    return '.'.join(str(p) for p in v) if v else 'unknown'


def check_tool(spec: ToolSpec) -> ToolStatus:
    """Probe a single tool: resolve it on ``PATH`` and read its version."""
    exe = spec.executable
    path = shutil.which(exe)
    if path is None:
        return ToolStatus(
            spec=spec, found=False,
            messages=[f'{spec.name!r} not found on PATH (looked for {exe!r})'],
        )

    status = ToolStatus(spec=spec, found=True, path=path)

    try:
        proc = sp.run([exe, *spec.version_args], capture_output=True, text=True,
                      timeout=_VERSION_TIMEOUT)
        output = (proc.stdout or '') + (proc.stderr or '')
    except sp.TimeoutExpired:
        status.messages.append(
            f'timed out after {_VERSION_TIMEOUT:g}s reading version')
        return status
    except OSError as e:  # pragma: no cover - defensive
        status.messages.append(f'could not run {exe!r}: {e}')
        return status

    version = _parse_version(output)
    if version is None:
        status.messages.append('found, but could not determine version')
    else:
        status.version = version
        status.version_str = _fmt_version(version)

    if spec.min_version is not None:
        if version is None:
            status.messages.append(
                f'requires >= {_fmt_version(spec.min_version)}; version unknown')
        elif version < spec.min_version:
            status.version_ok = False
            status.messages.append(
                f'version {_fmt_version(version)} is older than the required '
                f'{_fmt_version(spec.min_version)}')
        else:
            status.version_ok = True

    return status


def check_all(names: Optional[Iterable[str]] = None) -> Dict[str, ToolStatus]:
    """Probe every registered tool (or the named subset)."""
    if names is None:
        names = TOOLS.keys()
    return {name: check_tool(TOOLS[name]) for name in names}


def require(*names: str) -> None:
    """Raise :class:`RuntimeError` unless every named tool is present and, where
    a minimum applies, new enough. Call this from leaf modules before shelling
    out so failures are actionable rather than a raw ``FileNotFoundError``.
    """
    problems = []
    for name in names:
        spec = TOOLS.get(name)
        if spec is None:  # pragma: no cover - programmer error
            raise KeyError(f'unknown tool {name!r}')
        status = check_tool(spec)
        if not status.ok:
            detail = '; '.join(status.messages) or 'unavailable'
            problems.append(f'  - {name}: {detail}')
    if problems:
        raise RuntimeError(
            'Required external tool(s) unavailable:\n' + '\n'.join(problems)
            + '\nSee the README for installation instructions.')


def run(cmd, *, timeout: Optional[float] = -1.0, **kwargs) -> sp.CompletedProcess:
    """Run an external tool, capturing its output so it does not clobber a live
    ``tqdm`` progress bar.

    ``timeout`` bounds the call in seconds; the sentinel ``-1.0`` (the default)
    means "use :data:`DEFAULT_TIMEOUT`", ``None`` disables the limit, and any
    other value overrides it. A tool that runs past the limit raises a
    :class:`RuntimeError` (rather than hanging the whole batch).

    On success the captured ``stdout``/``stderr`` are returned on the
    :class:`subprocess.CompletedProcess` (callers may log them at debug); on a
    nonzero exit a :class:`RuntimeError` is raised with the tool's ``stderr``
    included, so failures stay actionable even though output is suppressed.
    """
    if timeout == -1.0:
        timeout = DEFAULT_TIMEOUT
    try:
        proc = sp.run(cmd, capture_output=True, text=True, timeout=timeout,
                      **kwargs)
    except sp.TimeoutExpired as e:
        raise RuntimeError(
            f'command timed out after {e.timeout:g}s: '
            f'{" ".join(str(c) for c in cmd)}') from e
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or '').strip()
        raise RuntimeError(
            f'command failed (exit {proc.returncode}): '
            f'{" ".join(str(c) for c in cmd)}'
            + (f'\n{detail}' if detail else ''))
    return proc


def format_report(statuses: Dict[str, ToolStatus]) -> str:
    """Human-readable one-line-per-tool summary for the console script."""
    lines = []
    for name, st in statuses.items():
        if not st.found:
            mark, detail = 'MISSING', st.messages[0] if st.messages else ''
        elif st.version_ok is False:
            mark = 'TOO OLD'
            detail = st.messages[-1] if st.messages else ''
        else:
            mark = 'OK'
            detail = f'{_fmt_version(st.version)}  ({st.path})'
        min_note = ''
        if st.spec.min_version is not None:
            min_note = f' [needs >= {_fmt_version(st.spec.min_version)}]'
        lines.append(f'  [{mark:>7}] {name}{min_note}: {detail}')
    return '\n'.join(lines)


#: Where a build declares the KTX-Software patches its ``ktx`` carries; patched
#: and unpatched builds print the same ``ktx --version`` (preppy#5).
KTX_PATCHES_ENV = 'PREPPY_KTX_PATCHES'


def ktx_patches() -> Tuple[str, ...]:
    """The declared ``ktx`` patch ids, sorted.

    Read from :data:`KTX_PATCHES_ENV`, separated by whitespace or commas. The
    preppy images set it from the patches in docker/patches/ktx-software/.
    """
    raw = os.environ.get(KTX_PATCHES_ENV, '')
    return tuple(sorted({p for p in re.split(r'[\s,]+', raw) if p}))


_KTX_RELEASE_RE = re.compile(r'v?(\d+)\.(\d+)\.(\d+)(?:-rc(\d+))?')
#: The release-candidate slot of a final release, so it sorts after its rcs.
KTX_FINAL = 1 << 30


def parse_ktx_release(text: str) -> Optional[Tuple[int, int, int, int]]:
    """``(major, minor, patch, rc)`` from ``ktx --version`` output.

    ``rc`` is :data:`KTX_FINAL` for a final release, so tuples compare in release
    order: ``v5.0.0-rc2`` < ``v5.0.0-rc3`` < ``v5.0.0``. A build between
    releases (``v5.0.0-rc2-66-g…``) reads as the release it follows.
    """
    m = _KTX_RELEASE_RE.search(text or '')
    if not m:
        return None
    rc = int(m.group(4)) if m.group(4) is not None else KTX_FINAL
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), rc


@functools.lru_cache(maxsize=None)
def ktx_release() -> Optional[Tuple[int, int, int, int]]:
    """The installed ``ktx``'s release (:func:`parse_ktx_release`), or ``None``
    when it isn't found or its version can't be read. Cached per process."""
    exe = TOOLS['ktx'].executable
    if shutil.which(exe) is None:
        return None
    try:
        proc = sp.run([exe, '--version'], capture_output=True, text=True,
                      timeout=_VERSION_TIMEOUT)
    except (OSError, sp.TimeoutExpired):
        return None
    return parse_ktx_release((proc.stdout or '') + (proc.stderr or ''))
