# Preppy

Mesh preparation for DRI Voyager.

## Installation

The pipeline shells out to several command-line tools that must be on `PATH`.

```shell
# System tools
brew install imagemagick        # `mogrify` — texture normalization
brew install ktx                # KTX-Software >= v5 (`ktx create`) — KTX2 encoding
brew install node               # Node 24+ LTS (for the tools below)

# Node tools
npm install -g gltfpack          # meshoptimizer geometry decimation/compression

# Python package. Optional extras:
#   [validate] — pymeshlab, for the Hausdorff decimation gate
#   [preview]  — trimesh + pyrender, to render the model-preview thumbnail
pip install .
pip install '.[validate,preview]'

# KTX2 embed helper (Node): install its deps once, in the installed package dir
npm install --prefix "$(python -c 'import preppy, pathlib; print(pathlib.Path(preppy.__file__).parent / "node")')"
```

The KTX2-into-glb embed step runs a bundled Node helper
(`preppy/node/embed.mjs`, using `@gltf-transform/core` + `meshoptimizer`) rather
than the `gltf-transform` CLI, so it needs `node` (24+ LTS) plus that helper's npm
deps installed once as shown above.

> **KTX-Software must be >= v5.0.0** — `toktx` was removed in v5 and the pipeline
> uses `ktx create`. If `brew install ktx` is unavailable on your platform, grab a
> release from https://github.com/KhronosGroup/KTX-Software/releases.

> **ETC1S (the default `--ktx2-mode`) needs a patched `ktx`.** The basis_universal
> encoder in every KTX-Software release to date (including `brew install ktx` and the
> release `.deb`s) sums a cluster's colours in float32. On textures with large bright
> areas it can write flat grey blocks into some mip levels ([#5](https://github.com/educelab/preppy/issues/5)).
> KTX-Software has merged the fix ([KTX-Software#1336](https://github.com/KhronosGroup/KTX-Software/pull/1336)),
> but no release contains it yet.
> The [Docker](#docker) and Singularity images build KTX-Software from source with
> the fix in [`docker/patches/ktx-software/`](docker/patches/ktx-software/) and
> declare it in `PREPPY_KTX_PATCHES`. Without that declaration `preppy` refuses
> ETC1S before doing any work. Use the container, build `ktx` with the patch
> yourself (and set `PREPPY_KTX_PATCHES` to the patch ids), pass
> `--allow-unpatched-ktx` to encode anyway, or use `--ktx2-mode uastc`, which is
> unaffected.

Verify everything is installed and new enough:

```shell
preppy-check-tools               # all CLI tools + optional model-preview backend
preppy-check-tools preview       # just probe the model-preview render toolchain
```

The `preview` line is informational: it renders a tiny offscreen frame to confirm
the `preview` extra and a GL backend actually work. When it reports `SKIP`, the
pipeline still runs — thumbnails fall back to a texture crop.

## Creating a config

`preppy-config` writes and edits the input config for you, from a menu. Give it
your OBJ files, or the folders that hold them. It groups the files into objects
(by default one object per folder, each OBJ file a variant such as RGB or IR),
proposes an ID, title and variant IDs for each, and opens the menu:

```shell
preppy-config meshes/ -o config.json --credit "(c) University of Kentucky"
preppy-config meshes/*.obj --group-by name    # frag01_rgb.obj -> object frag01, variant rgb
preppy-config PHerc0118/ --catalog-group "P.Herc. 118"   # list them together on the website
preppy-config -o config.json                  # change a config you already have
preppy-config meshes/ --yes                   # add with the proposed values and save, no menu
```

If the config file (`-o`, default `config.json`) already exists, it is opened and
new objects are added to it; `--force` starts from an empty config instead.
OBJ files the config already uses are skipped, so you can run the same command
again after adding files. A new file that belongs with one object in the config
(it's in the same folder, or has the same name with `--group-by name`) is added
to that object as a variant; use the same `--group-by` as before. Other new files
become new objects. `--group-by name` splits each file name at its last `_`
(`frag01_rgb.obj` is object `frag01`, variant `rgb`); `--separator` changes it.

### The menu

The main menu lists the config's objects the way the website's catalog will:
under their groups, by their name in the group. Objects are numbered in that
order:

```text
config.json: 4 objects
----------------------
     Naples
       P.Herc. 118
  1)     PHerc0118Cr01  Cr. 1  (2 variants)
  2)     PHerc0118Cr02  Cr. 2  (2 variants)
  3)   PHerc0021        P.Herc. 21  (1 variant)
  4) avocado            Avocado  (1 variant)
[A]dd OBJ files, [E]dit, [G]roup, [M]ove, [R]emove, [S]ave, or [Q]uit?
```

- **Add** more OBJ files or folders, sorted into objects and variants as above.
- **Edit** one object: its fields are listed with numbers; type a number to
  change that field, `V` to add, change, remove or move out its variants, then
  `A` to accept your changes or `C` to cancel them.
- **Group** puts several objects in one catalog group at once, and proposes each
  one's name in the group from its title, so `P.Herc. 118, Cr. 1` in group
  `P.Herc. 118` is listed as `Cr. 1`. Names you set yourself are kept.
- **Move** turns objects into variants of another object. It asks for each
  variant's ID and name. No scan's credit, capture date or background color
  changes.
- **Remove** objects from the config.
- **Save** writes the config, once it has no problems, and ends. If the file
  can't be written, it asks for another file name. **Quit** ends without saving,
  after asking if there are unsaved changes.

If files were grouped wrongly, **Move** puts objects together, and **Move out**
(in an object's variants, under `V`) takes variants out into a new object. If
everything was grouped wrongly, it's quicker to start over with the other
`--group-by` and `--force`.

To back out of any question, press Ctrl-C: it goes back to the menu you came
from and keeps your other changes. In a menu, Ctrl-C leaves it: you're asked
first if that would lose changes, and pressing Ctrl-C again means yes.

In a terminal, each answer starts with the current value already filled in:
press Enter to keep it, edit it first, or delete it to leave an optional field
empty. Catalog groups already in the config are offered as you type, and
picking several objects is a checkbox list (Space ticks, Enter accepts). When
input comes from a pipe or script, each answer is a line instead: the current
value is shown in brackets, Enter keeps it, and `-` clears an optional field.

| Field | Config key | Used for |
| --- | --- | --- |
| Object ID | `id` | Viewer links (`?object=`), and output names unless the folder is set |
| Output folder | `prefix` | Output folder and file names; the same as the ID unless you set it |
| Title | `title` | Object name shown in the viewer |
| Subtitle | `subtitle` | Shown under the title in the viewer |
| Catalog group | `group` | Group the object is listed under on the website, e.g. `P.Herc. 118`. Type `Collection > P.Herc. 118` to nest groups |
| Name in group | `shortTitle` | The object's name under its group, e.g. `Cr. 1`; the title unless you set it |
| Inventory number | `inventory` | Stored in the manifest |
| Description* | `description` | Stored in the manifest |
| Credit line* | `credit` | Stored in the manifest |
| Capture date* | `date` | Stored in the manifest |
| Texture background color* | `nodataFill` | Solid color filling the unused parts of the texture, which preppy paints over so it doesn't bleed into the edges. `off` turns off one that would otherwise apply |
| Variant ID | `suffix` | Variant file names and links to a variant (`&variant=`) |
| Variant name | `label` | Shown in the viewer's variant switcher |
| Imaging method | `method` | Stored in the manifest, per variant |
| Default variant | `"default": true` | The variant the viewer opens first |

Fields marked * can be set for the object, for a variant, or both: a variant
without its own uses the object's. The background color depends on how each model
was made, so check it for each variant.

New objects get `--catalog-group`, `--credit`, `--date`, `--nodata-fill` and
`--units` when you pass them; preppy assumes `cm` when the units are left out.
Files added to an existing object get the credit, date and background color you
pass, but keep the object's units: you're warned if you pass different ones.
Translated titles (`titles`) aren't in the menu; add them to the file by hand,
see the [schema](templates/prep-models.schema.json).

### Changing a config you've already built

Renaming, moving or removing objects and variants changes their output files and
viewer links. When you save, `preppy-config` compares the config with the one you
opened and lists what to do about the output you already have: what to move away
before rebuilding, what to delete afterwards, which viewer links stop working,
and the `preppy-merge-items` command that updates a catalog. Folders are named
as `preppy` writes them by default: if you build with `--objects-dir`, they're
inside that folder.

### Paths and checks

OBJ paths are written relative to `--data-root` (default: the current folder).
Pass the same folder to `preppy --data-root` when you build. Files outside it are
written with their full path.

Before opening the menu, `preppy-config`:

- stops if an input doesn't exist or isn't an OBJ file;
- warns about any OBJ whose material (`.mtl`) or texture file is missing, since
  preppy will fail on it until it's fixed;
- stops if the config file can't be written there, so you don't lose your work (a
  missing folder is created when you save);
- stops if an existing config file has problems the menu can't fix, such as a
  misspelled field; fix those in a text editor first;
- notes any other problems in it, which you can fix from the menu before saving.

IDs may only use letters, digits, `.`, `_` and `-`. Object IDs and variant IDs
within an object must be unique even ignoring capitalization: `ir` and `IR`
would name the same file on macOS and Windows.

Run `preppy-config -h` for every option.

## Usage

`preppy` turns source OBJs + textures into **one self-contained `.glb`
per variant** (meshopt geometry with embedded KTX2) plus a viewer-native
per-object manifest.

```shell
preppy -i config.json -o out/
```

The input config is a flat array of **objects**, each with a flat `variants[]`
(one mesh + its texture(s) per variant). See
[`templates/prep-models.schema.json`](templates/prep-models.schema.json) for the
full schema and [`templates/mvs-example.json`](templates/mvs-example.json) for a
worked example. Each variant's texture(s) are resolved transitively from its
OBJ's `map_Kd` — no texture paths in the config normally.

To write and edit a config from a menu instead of by hand, see
[Creating a config](#creating-a-config).

Relative `obj` paths resolve against `--data-root` (default: the current working
directory), so the config file can live anywhere:

```shell
preppy -i config.json -o out/ --data-root /path/to/meshes/
```

Output layout (per-object directory named by `prefix`, defaults to `id`):

```
out/
  index.json                          # catalog tree for host sites
  <prefix>/
    manifest.json                     # the scene the viewer loads
    <prefix>_<suffix>.<hash>.glb      # one self-contained glb per variant
    <prefix>_thumb.jpg                # default-variant thumbnail (model preview)
```

To match a catalog that keeps its objects one folder down, such as herc-website's
`voyager/<id>/`, build with `--objects-dir voyager`: each object goes in
`out/voyager/<prefix>/`, `index.json` stays in `out/` and links into it, and
merging the build into such a catalog keeps that layout.

Asset filenames carry an inputs+config content hash by default (served
`immutable`); `manifest.json` / `index.json` keep stable names and hold the
current hashed URIs. Useful flags:

| Flag | Effect |
| --- | --- |
| `--ktx2-mode {etc1s,uastc}` | KTX2/Basis codec (default `etc1s`, at the encoder's default effort; needs the patched `ktx` in the preppy container, see preppy#5) |
| `--allow-unpatched-ktx` | encode ETC1S with a `ktx` not declared patched (see the note under Installation) |
| `--no-texture-check` | skip the texture gate: every mip level of each encoded KTX2 checked against the same chain left uncompressed (default on; about 35 s per 8K texture) |
| `--on-texture-defect {fail,warn}` | action when a texture fails the gate, or the gate can't run (default `fail`) |
| `-s/--decimate-error FLOAT` | gltfpack `-si` target (default `0.2`) |
| `--no-decimate` | meshopt-compress without simplifying |
| `--nodata-fill COLOR` | default atlas no-data fill (hex, `#` optional) to back-fill from the nearest chart pixel |
| `--no-hash-names` | stable asset names (not cacheable `immutable`) |
| `--data-root DIR` | root that relative `obj` paths resolve against (default: CWD) |
| `--objects-dir DIR` | put each object folder in `DIR` inside the output (e.g. `voyager`); `index.json` links into it |
| `--uri PREFIX` | absolute-URL prefix for manifest `uri`s |
| `--prune` | delete hashed assets no longer referenced by a manifest |
| `--prune-keep N` | with `--prune`, also keep the newest `N` prior generations of each variant (rollover window; default `0`) |
| `--thumbnail-mode {render,texture}` | thumbnail source: a rendered model preview of the default variant (default; needs the `preview` extra, falls back to `texture` if unavailable) or a texture center-crop |
| `--preview-bg COLOR` | background the rendered preview composites over (hex, `#` optional; default `222222`) |
| `--keep-tmp` | keep intermediate PNG/KTX2/geometry files |

The default `<prefix>_thumb.jpg` is a **rendered preview of the default variant's
model** (a 3/4 view with computed normals), not a crop of its texture atlas. It is
a proxy: it renders the OBJ geometry with the *normalized* textures rather than
the delivered meshopt/KTX2 glb, so it is recognizable but not a pixel-identical
capture of what `<dri-viewer>` shows. Rendering needs the `preview` extra
(`trimesh` + `pyrender`) and a working offscreen GL backend; when either is
missing the run falls back to the texture center-crop (`--thumbnail-mode
texture`) automatically.

Run `preppy -h` for the complete list.

### The catalog index

`index.json` lists a run's objects as the tree a host site builds its sidebar
from. Groups hold objects, and can hold other groups:

```json
[
  {"title": "P.Herc. 118", "subitems": [
    {"title": "Cr. 1", "object": "PHerc0118Cr01",
     "manifest": "PHerc0118Cr01/manifest.json",
     "thumb": "PHerc0118Cr01/PHerc0118Cr01_thumb.jpg"}
  ]},
  {"title": "Avocado", "object": "avocado", "manifest": "avocado/manifest.json"}
]
```

An object's `group` in the config names the group it's listed under: one title,
or a list of titles for nested groups (`["Collection", "P.Herc. 118"]`). Objects
with the same group title are listed together, and objects without a group sit
at the top level. In the tree an object is listed by its `shortTitle` (its name
within the group, such as `Cr. 1`), or by its `title` when that isn't set. Its
`manifest.json` always keeps the full `title`.

Groups appear in the order of their first object in the config, and objects keep
their config order. `preppy-merge-items` sorts the merged catalog.

### Merging catalogs

Objects built in separate runs (or on separate machines) combine into one
servable catalog with `preppy-merge-items`. Each object folder is copied into
the output folder and the `index.json` catalogs are merged:

```shell
preppy-merge-items run1/ run2/ run3/ -o catalog/
```

The object ID is the merge key, and groups with the same title merge into one.
Fields you added by hand to a group or an object are kept, and so are empty
groups. Relative `manifest`/`thumb` URIs are preserved by keeping each object's
folder name. Duplicate IDs across sources are an error — pass `--overwrite` to
keep the last source's copy. Two objects can't share a folder, even one whose
name differs only in capitalization, and one can't be inside another's. An
object's folder is the one holding its manifest, so catalogs that keep objects
deeper (`voyager/<id>/`) work too. The whole merge is checked before anything is
copied, and one that fails partway puts the output folder back as it was. A
folder holding OBJ files is never replaced or deleted, and neither is one that
preppy didn't write, unless the catalog lists it. `-o` replaces the output
folder's `index.json`, so use `--update` to add to an existing catalog. Every
level of the merged catalog is sorted by title in natural order ("P.Herc. 2"
before "P.Herc. 10"); `--no-sort` keeps source order instead. An `index.json`
from an earlier preppy release, a flat `{"objects": [...]}` list, is read as
ungrouped objects.

To add a few objects to a catalog that already exists, `--update` merges them in
place instead of rebuilding the whole thing — only the named sources' object
folders are copied, and every other object's folder is left as it is:

```shell
preppy-merge-items rebuilt/ new/ --update catalog/
```

An object already in the catalog is replaced without `--overwrite` (that is what
an update is), and moves if its group changed. It goes where its build put it, so
build with `--objects-dir` to match a catalog that keeps objects deeper, such as
`voyager/<id>/`. If its folder changed, the old folder is deleted. Duplicate IDs
*among the sources* are still an error. The catalog is rewritten in place, so
leave out `-o`.

Merging works on whole objects, not variants. If one run built an object's RGB
variant and another its IR variant, the later copy replaces the earlier one. To
have both, list them under one object in the config and rebuild it.

`--index-only` merges the listings and copies or deletes no object folders, for
a catalog whose files live somewhere this machine cannot reach — point it at a
copy of the remote `index.json`:

```shell
preppy-merge-items new/ --update ./catalog-index/index.json --index-only
```

Objects a catalog lists at a full URL stay listed, and their files are never
touched.

`--remove ID` takes an object out of a catalog: it's dropped from `index.json`
and, with `--update`, its folder is deleted. Repeat it to remove several. After
renaming an object, add the rebuilt object and remove the old ID in one step:

```shell
preppy-merge-items --update catalog/ --remove frag01            # just remove it
preppy-merge-items rebuilt/ --update catalog/ --remove frag01   # replace a renamed object
```

An ID that isn't in the catalog or the sources is an error, and nothing
changes. So is removing an ID that one of the sources provides during an
`--update`: leave out `--remove` to replace the object with the source's copy.
A folder another object still uses is kept. With `--index-only`, only the
listing changes.

Passing `.json` files instead of folders runs the deprecated `items.json`
document-list merge (`--merge-duplicates`, `--sort-key`); `--update`,
`--index-only` and `--remove` do not apply to it.

### Hosting / caching

Serve the catalog with a two-tier cache policy so cache-busting is safe:

- **hashed assets** (`…​.<hash>.glb` / `.ktx2`) never change under a given name —
  cache them `immutable`, effectively forever;
- **`manifest.json` / `index.json`** keep stable names — serve them `no-cache`
  (always revalidate) so a viewer immediately picks up new hashed URIs.

A rebuild that changes an input mints new hashed names and rewrites the manifest;
the viewer revalidates the manifest and pulls the new immutable assets. Pair this
with `--prune --prune-keep N` so a manifest already served to an in-flight client
during a rollover can still resolve its (now-previous-generation) hashed URIs.

See [`docs/hosting/htaccess.example`](docs/hosting/htaccess.example) for a
ready-to-adapt Apache configuration (final host TBD; tune to your deployment).

## Testing

```shell
pip install -e '.[test]'    # pytest (+ pymeshlab/pyrender via [validate]/[preview])
python -m pytest tests/
```

Tests that need the external toolchain (`magick`/`ktx`/`gltfpack`/`node`), `pymeshlab`,
or an offscreen-GL backend **skip cleanly** when those are absent, so a bare run still
covers the pure logic. CI runs this across Python 3.11–3.13 (plus a manual `integration`
job that exercises the full toolchain); see [`.github/workflows/ci.yml`](.github/workflows/ci.yml).

## Docker

A prebuilt multi-arch (amd64/arm64) image bundling the full toolchain is published
to the GitHub Container Registry on every push to `develop` (tag `edge`) and on
release tags (`vX.Y.Z`, `latest`):

```shell
docker pull ghcr.io/educelab/preppy:edge

# The image's default command is `preppy -h`; run the pipeline over a mounted dir:
docker run --rm -v "$PWD":/data -w /data ghcr.io/educelab/preppy:edge \
    preppy -i config.json -o out/

# Any of the console scripts work as the command, e.g.:
docker run --rm ghcr.io/educelab/preppy:edge preppy-check-tools
```

To build it locally (see [`Dockerfile`](Dockerfile)):

```shell
docker build -t preppy .
docker build --build-arg KTX_BUILD_JOBS=8 -t preppy .   # cap the KTX-Software compile's cores
```

The image builds KTX-Software from source with the patches in
[`docker/patches/ktx-software/`](docker/patches/ktx-software/) (see the note under
Installation). Each patch file's header says why it exists and when to drop it.
`KTX_PATCHES` in the Dockerfile (and in `singularity/preppy.def`) must list exactly
those patch files; the build fails otherwise.

### ImageMagick resource limits

Distro ImageMagick ships a `policy.xml` that caps the pixel cache (Debian: 1GiB
memory / 2GiB map / 2GiB disk, 256MP area). Our textures blow straight through
it — a 16384×16384 source is 268MP, so `magick` spills to disk and then aborts
with `cache resources exhausted`. The container images raise those ceilings
(16GiB memory / 32GiB map / 128GiB disk, 4GP area, 128KP width/height); a
non-container install on Linux needs the same edit to
`/etc/ImageMagick-*/policy.xml`. Check the effective limits with
`identify -list resource`.

Policy values are per-instance *maximums*, so a run can only tighten them:
`MAGICK_MEMORY_LIMIT` / `MAGICK_MAP_LIMIT` / `MAGICK_DISK_LIMIT` lower the
ceiling on a RAM-constrained node. Anything spilled past the memory limit is
written to `MAGICK_TMPDIR` (else `TMPDIR`, else `/tmp`) — point that at scratch,
not a small tmpfs, when processing 32K sources.

> The `<dri-viewer>` web component that consumes this pipeline's output lives in a
> separate repository (`dri-voyager`), with its own TypeScript/Vitest/Playwright
> suite. This repo is the model-preparation pipeline only.

### Legacy path (deprecated)

The single-object `preppy-obj2glb` tool (and its `convert.py` core) still uses
`obj2gltf` + `gltf-pipeline` to emit a Draco-compressed GLB. It is **deprecated**
in favor of the delivery pipeline above and will be removed. To keep using it
during the transition:

```shell
npm install -g obj2gltf gltf-pipeline
```
