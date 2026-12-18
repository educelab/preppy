"""``preppy`` — batch orchestrator for the delivery pipeline.

For each object in the input config, and for **each variant independently** (no
geometry grouping — ADR-0002 amended), run the validated chain:

1. Resolve the variant's texture(s) transitively from its OBJ's ``map_Kd``
   (``obj_helpers.parse_material_textures``) — one or many (multi-chart UV).
2. Normalize each texture to 8-bit sRGB PNG (masking + back-filling the
   ``nodataFill`` color when resolved, so it never bleeds into chart edges) and
   encode it to KTX2 (``texture``).
3. gltfpack the OBJ to decimated, meshopt-compressed geometry (``geometry``).
4. Embed every KTX2 into the geometry glb **by material name** -> one
   self-contained variant glb (``assemble``).

Then emit a per-object ``manifest.json`` (``manifest``) and, across objects, an
optional top-level ``index.json``. Output layout::

    out/
      index.json                         # optional host catalog tree
      <prefix>/                          # inside --objects-dir, if given
        manifest.json                    # variants[].uri = "<prefix>_<suffix>[.<hash>].glb"
        <prefix>_<suffix>[.<hash>].glb   # one self-contained glb per variant

Asset filenames carry an inputs+config content hash by default (``--hash-names``)
so they can be served ``immutable``; ``manifest.json`` / ``index.json`` keep
stable names and hold the current hashed URIs (``cache``).

CLI flags for KTX2 mode, decimation error, no-data fill, and ``--prune`` land in
Phase 4; this phase wires the output layout, hashing, and ``--uri`` prefixing and
uses validated defaults for the rest.
"""

import argparse
import json
import logging
import shutil
from pathlib import Path
from typing import Dict, List, Mapping, Optional

from tqdm import tqdm
from tqdm.contrib.logging import logging_redirect_tqdm

from preppy import assemble, cache, geometry, manifest, preview, texture, tools
from preppy.config_builder import ALLOWED_CHARS, URL_SAFE
from preppy.geometry import DEFAULT_TARGET_ERROR
from preppy.obj_helpers import _mtllibs, parse_material_textures

log = logging.getLogger(__name__)

#: External tools whose versions are folded into the content hash.
_HASH_TOOLS = ('magick', 'ktx', 'gltfpack', 'node')


def tool_versions() -> Dict[str, str]:
    """Version strings of the pipeline tools, for the content hash."""
    statuses = tools.check_all(_HASH_TOOLS)
    return {n: st.version_str for n, st in statuses.items() if st.version_str}


def ktx2_hash_config(mode: str) -> Dict[str, object]:
    """Extra content-hash config for the KTX2 ``mode``.

    Only ETC1S adds keys: its codec options and the declared ``ktx`` patches,
    which change its output (preppy#5). UASTC adds none, so its asset names stay
    as they were and don't depend on whether a patched ``ktx`` is installed.
    """
    if mode != 'etc1s':
        return {}
    return {'ktx2_codec_args': texture.ktx2_codec_args(mode),
            'ktx_patches': list(tools.ktx_patches())}


def check_texture(png: Path, ktx2: Path, *, suffix: str, material: str,
                  tmp_dir: Path, on_defect: str) -> None:
    """Run the texture gate (preppy#5) on one encoded texture.

    ``on_defect`` (``fail`` | ``warn``) applies both to a defect and to a check
    that can't run, so a ``warn`` batch is never stopped by the check.
    """
    where = f'variant {suffix!r}: texture {material!r}'
    try:
        res = texture.validate_ktx2(png, ktx2, tmp_dir=tmp_dir)
    except (RuntimeError, ValueError, OSError) as e:
        msg, cause = f'{where} could not be checked: {e}', e
    else:
        if not res.level_fractions:
            log.warning('  %s not checked: every mip level is under %d 4x4 '
                        'blocks', where, texture.TEXTURE_CHECK_MIN_BLOCKS)
            return
        if res.passed:
            log.info('  texture-checked %s/%s: %d levels, worst %.2f%%', suffix,
                     material, len(res.level_fractions),
                     max(res.level_fractions) * 100)
            return
        lvl = res.worst_level
        msg = (f'{where} mip level {lvl} has {res.level_fractions[lvl] * 100:.2f}% '
               f'defective 4x4 blocks (limit {res.max_fraction * 100:g}%); see '
               f'preppy#5')
        cause = None
    if on_defect == 'fail':
        raise RuntimeError(msg) from cause
    log.warning('  %s (continuing; --on-texture-defect warn)', msg)


def resolve_obj_path(obj: str, data_root: Path) -> Path:
    """Resolve a config ``obj`` path (absolute, or relative to ``data_root``)."""
    p = Path(obj)
    return p if p.is_absolute() else (data_root / p)


def resolve_nodata_fill(variant: Mapping, object_cfg: Mapping,
                        cli_default: Optional[str]) -> Optional[str]:
    """No-data fill color, resolved *variant ?? object ?? CLI default*.

    A key **present** on the variant wins even if its value is ``null`` (which
    disables an inherited object/CLI default); absence falls through. Absent
    everywhere -> ``None`` (no dilation).
    """
    if 'nodataFill' in variant:
        return variant['nodataFill']
    if 'nodataFill' in object_cfg:
        return object_cfg['nodataFill']
    return cli_default


def hash_inputs(obj_path: Path, textures: Mapping[str, Path]) -> List[Path]:
    """Files whose bytes define a variant's output: OBJ + its MTLs + textures."""
    files = [obj_path]
    files.extend(_mtllibs(obj_path))
    files.extend(textures.values())
    return files


def process_variant(object_cfg: Mapping, variant: Mapping, *,
                    prefix: str, data_root: Path, obj_out_dir: Path,
                    tmp_dir: Path, opts: argparse.Namespace) -> Dict:
    """Run the full chain for one variant; return ``{suffix, name, uri}``.

    ``name`` is the emitted glb basename (hashed unless ``--no-hash-names``);
    ``uri`` is that name prefixed by ``--uri`` (relative within the object folder
    by default).
    """
    suffix = variant['suffix']
    obj_path = resolve_obj_path(variant['obj'], data_root)
    if not obj_path.is_file():
        raise FileNotFoundError(f'variant {suffix!r}: OBJ not found: {obj_path}')

    var_tmp = tmp_dir / suffix
    var_tmp.mkdir(parents=True, exist_ok=True)

    # 1. Resolve textures transitively (material name -> image), by name so the
    #    embed matches gltfpack's declaration-ordered materials (F1).
    material_textures = parse_material_textures(obj_path)
    if not material_textures:
        raise ValueError(
            f'variant {suffix!r}: no textured materials (map_Kd) found in '
            f'{obj_path}')

    nodata = resolve_nodata_fill(variant, object_cfg, opts.nodata_fill)

    # 2. Per texture: normalize -> KTX2. Keep each material's normalized PNG
    #    (keyed by its *referenced* texture basename) so the default variant can
    #    render a model preview from the normalized images, not the raw sources.
    #    The normalized PNG is named after the *material* (matching its KTX2), so
    #    two materials whose sources share a basename can't overwrite each other's
    #    normalized image while the tmp filenames stay easy to interpret.
    ktx2_by_material: Dict[str, Path] = {}
    normalized_by_ref: Dict[str, Path] = {}
    thumb_src: Optional[Path] = None
    for name, img in material_textures.items():
        png = texture.normalize(img, dst=var_tmp / f'{name}.png',
                                max_dim=opts.max_dim, nodata_fill=nodata)
        if thumb_src is None:
            thumb_src = png
        normalized_by_ref[Path(img).name] = png
        ktx2_by_material[name] = texture.encode_ktx2(
            png, dst=var_tmp / f'{name}.ktx2', mode=opts.ktx2_mode,
            allow_unpatched=opts.allow_unpatched_ktx)
        # 2b. Texture gate (preppy#5), before the asset is written.
        if opts.texture_check:
            check_texture(png, ktx2_by_material[name], suffix=suffix,
                          material=name, tmp_dir=var_tmp,
                          on_defect=opts.on_texture_defect)

    # 3. gltfpack -> decimated meshopt geometry glb (UVs kept "used"). Smooth
    #    vertex normals are baked from the un-quantized OBJ first (Phase 7) so the
    #    glb ships a NORMAL attribute instead of leaving the viewer to compute
    #    them off the quantized grid.
    geom = geometry.obj_to_geometry_glb(
        obj_path, var_tmp / 'geom.glb', target_error=opts.target_error,
        smooth_normals=opts.smooth_normals,
        force_smooth_normals=opts.force_smooth_normals)

    # 3b. Optional Hausdorff gate on the decimation (opt-in; pymeshlab can't read
    #     the meshopt glb, so validate a plain re-pack at the same -si). Runs
    #     before the asset is written, so an over-budget variant fails clean.
    if opts.validate and opts.target_error is not None:
        plain = geometry.obj_to_geometry_glb(
            obj_path, var_tmp / 'geom_plain.glb', target_error=opts.target_error,
            meshopt=False, quantize=False)
        # gltfpack embeds each material's texture; pymeshlab's STB reader aborts
        # on any it can't decode (incl. the placeholder an untextured material
        # leaves as image[0]). Validation is geometry-only, so drop them.
        geometry.strip_textures(plain)
        res = geometry.validate(obj_path, plain, budget=opts.deviation_budget,
                                budget_frac=opts.deviation_budget_frac)
        detail = f'max={res.max_distance:.4g}'
        if res.max_fraction_of_diagonal is not None:
            detail += f' ({res.max_fraction_of_diagonal * 100:.3g}% of bbox)'
        if res.over_budget:
            budgets = []
            if res.within_budget is False:
                budgets.append(f'--deviation-budget {opts.deviation_budget}')
            if res.within_frac_budget is False:
                budgets.append(
                    f'--deviation-budget-frac {opts.deviation_budget_frac}')
            msg = (f'variant {suffix!r}: decimation deviation {detail} exceeds '
                   f'{" / ".join(budgets)}')
            if opts.on_over_budget == 'fail':
                raise RuntimeError(msg)
            log.warning('  %s (continuing; --on-over-budget warn)', msg)
        else:
            log.info('  validated %s: Hausdorff %s', suffix, detail)

    # 4. Name the output asset (content hash over inputs+config, never output).
    digest = None
    if opts.hash_names:
        config = {'target_error': opts.target_error, 'ktx2_mode': opts.ktx2_mode,
                  'max_dim': opts.max_dim, 'nodata_fill': nodata,
                  'smooth_normals': opts.smooth_normals,
                  'force_smooth_normals': opts.force_smooth_normals}
        config.update(ktx2_hash_config(opts.ktx2_mode))
        digest = cache.content_hash(
            hash_inputs(obj_path, material_textures), config=config,
            tool_versions=opts.tool_versions)
    name = cache.hashed_name(prefix, suffix, digest)

    # 5. Embed KTX2 (by name) -> one self-contained variant glb.
    assemble.embed(geom, ktx2_by_material, obj_out_dir / name)

    return {'suffix': suffix, 'name': name, 'uri': f'{opts.uri}{name}',
            'thumb_src': thumb_src, 'obj_path': obj_path,
            'preview_textures': normalized_by_ref}


def _render_thumbnail(result: Mapping, dst: Path,
                      opts: argparse.Namespace) -> bool:
    """Write the default variant's thumbnail to ``dst``; return whether it wrote.

    Renders a model preview (``preview.render_preview``) unless ``--thumbnail-mode
    texture`` was given; on any preview failure (toolchain missing or headless-GL
    error) it logs and falls back to the texture center-crop so a run never dies
    for want of a thumbnail.
    """
    if opts.thumbnail_mode != 'texture':
        try:
            preview.render_preview(
                result['obj_path'], result['preview_textures'], dst,
                size=opts.thumbnail_size, bg=opts.preview_bg)
            return True
        except preview.PreviewUnavailable as e:
            log.warning('  model preview unavailable (%s); '
                        'falling back to texture crop', e)
        except Exception as e:  # a bad mesh shouldn't abort the whole run
            log.warning('  model preview failed (%s); '
                        'falling back to texture crop', e)

    if result['thumb_src'] is None:
        return False
    texture.thumbnail(result['thumb_src'], dst, size=opts.thumbnail_size)
    return True


def process_object(object_cfg: Mapping, *, data_root: Path, out_dir: Path,
                   tmp_dir: Path, opts: argparse.Namespace,
                   progress: Optional[tqdm] = None) -> Dict:
    """Process one object: emit its variant glbs + ``manifest.json``; return
    its ``index.json`` catalog leaf with its group path."""
    object_id = object_cfg['id']
    prefix = manifest.object_prefix(object_cfg)
    variants = object_cfg.get('variants') or []
    if not variants:
        raise ValueError(f'object {object_id!r} declares no variants')

    # The object's folder, relative to out_dir: index.json links into it.
    folder = f'{opts.objects_dir}/{prefix}' if opts.objects_dir else prefix
    obj_out_dir = out_dir / folder
    obj_out_dir.mkdir(parents=True, exist_ok=True)
    obj_tmp = tmp_dir / prefix

    default_idx = manifest.default_variant_index(variants)
    if progress is not None:
        progress.reset(len(variants))

    entries = []
    asset_names = []
    default_result = None
    for i, variant in enumerate(variants):
        if progress is not None:
            progress.set_description_str(variant.get('label', variant['suffix']))
        result = process_variant(
            object_cfg, variant, prefix=prefix, data_root=data_root,
            obj_out_dir=obj_out_dir, tmp_dir=obj_tmp, opts=opts)
        entries.append(manifest.variant_entry(
            variant, result['uri'], default=(i == default_idx)))
        asset_names.append(result['name'])
        if i == default_idx:
            default_result = result
        if progress is not None:
            progress.update()

    man = manifest.build_manifest(object_cfg, entries)
    manifest.write_json(man, obj_out_dir / 'manifest.json')

    # Thumbnail of the default variant: a rendered *model* preview when the
    # optional render toolchain is available, else a texture center-crop (A5).
    thumb_rel = None
    if opts.thumbnails and default_result is not None:
        thumb_name = f'{prefix}_thumb.jpg'
        thumb_path = obj_out_dir / thumb_name
        if _render_thumbnail(default_result, thumb_path, opts):
            thumb_rel = f'{folder}/{thumb_name}'
            asset_names.append(thumb_name)

    if opts.prune:
        removed = cache.prune(obj_out_dir, keep=asset_names,
                              keep_last=opts.prune_keep)
        if removed:
            log.info('  pruned %d stale asset(s) from %s/', len(removed), folder)

    title = object_cfg.get('shortTitle') or man.get('title', object_id)
    return manifest.group_path(object_cfg), manifest.index_entry(
        object_id, title, manifest_uri=f'{folder}/manifest.json',
        thumb=thumb_rel)


def objects_dir(text: str) -> str:
    """``--objects-dir``: a relative folder such as ``voyager``, or ``a/b``."""
    parts = text.replace('\\', '/').strip('/').split('/') if text else []
    if not all(URL_SAFE.match(p) for p in parts):
        raise argparse.ArgumentTypeError(
            f'{text!r} should be a relative folder whose names use only '
            f'{ALLOWED_CHARS}, such as "voyager"')
    if parts and parts[0].casefold() == 'tmp':
        raise argparse.ArgumentTypeError(
            'tmp is where preppy keeps its intermediate files; use another '
            'folder')
    if parts and parts[0].casefold() == 'index.json':
        raise argparse.ArgumentTypeError(
            'index.json is the catalog preppy writes; use another folder')
    return '/'.join(parts)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='Prepare OBJ datasets for DRI Voyager: one self-contained '
                    'glb per variant + a per-object manifest.')
    parser.add_argument('-i', '--input', type=str, metavar='FILE', required=True,
                        help='JSON config: array of objects, each with variants')
    parser.add_argument('-o', '--output', type=str, metavar='DIR',
                        default='out', help='Output directory (default: out/)')
    parser.add_argument('--data-root', type=str, metavar='DIR', default=None,
                        help='Root that relative obj paths resolve against '
                             '(default: current working directory)')

    tex_opts = parser.add_argument_group('texture options')
    tex_opts.add_argument('--ktx2-mode', choices=['etc1s', 'uastc'],
                          default='etc1s',
                          help='KTX2/Basis codec (default: etc1s)')
    tex_opts.add_argument('-d', '--max-dim', type=int, default=8192,
                          metavar='INT',
                          help='Downsize textures larger than this (default: 8192)')
    tex_opts.add_argument('--nodata-fill', default=None, metavar='COLOR',
                          help='Default atlas no-data fill color (hex, # optional) '
                               'to back-fill from the nearest chart pixel '
                               '(overridden per object/variant by nodataFill)')
    tex_opts.add_argument('--allow-unpatched-ktx', action='store_true',
                          help='Encode ETC1S even when ktx lacks the encoder fix '
                               '(PREPPY_KTX_PATCHES). An unpatched encoder can write '
                               'flat grey blocks into large bright areas (preppy#5); '
                               'the preppy container is patched')
    tex_opts.add_argument('--texture-check', default=True,
                          action=argparse.BooleanOptionalAction,
                          help='Check every mip level of each encoded KTX2 against '
                               'the same chain left uncompressed, for blocks the '
                               'encode got wrong (default: on; needs only ktx)')
    tex_opts.add_argument('--on-texture-defect', choices=['fail', 'warn'],
                          default='fail',
                          help="Action when a texture fails the check, or the "
                               "check itself can't run: 'fail' aborts the run, "
                               "'warn' logs and continues (default: fail)")

    geo_opts = parser.add_argument_group('geometry options')
    geo_opts.add_argument('-s', '--decimate-error', type=float,
                          default=DEFAULT_TARGET_ERROR, metavar='FLOAT',
                          help='gltfpack -si error-bounded simplification target '
                               f'(default: {DEFAULT_TARGET_ERROR})')
    geo_opts.add_argument('--no-decimate', action='store_true',
                          help='Meshopt-compress without simplifying (skip -si)')
    geo_opts.add_argument('--no-smooth-normals', dest='smooth_normals',
                          action='store_false',
                          help='Skip baking smooth vertex normals from the source '
                               'OBJ; the viewer computes normals off the quantized '
                               'grid instead (Phase 7 default: bake them)')
    geo_opts.set_defaults(smooth_normals=True)
    geo_opts.add_argument('--force-smooth-normals', action='store_true',
                          help='Rebake smooth normals even when the source OBJ '
                               'already ships vertex normals (default: pass '
                               'source normals through; only bake when absent). '
                               'Use for a source with bad/faceted normals.')
    geo_opts.add_argument('--validate', action='store_true',
                          help='Hausdorff-validate each decimation (needs the '
                               'pymeshlab extra; adds a plain gltfpack pass)')
    geo_opts.add_argument('--deviation-budget', type=float, default=None,
                          metavar='FLOAT',
                          help='Max allowed Hausdorff deviation in mesh units '
                               "(OR'd with --deviation-budget-frac); over budget "
                               'fails the run subject to --on-over-budget '
                               '(report-only if unset)')
    geo_opts.add_argument('--deviation-budget-frac', type=float, default=None,
                          metavar='FRAC',
                          help='Max allowed Hausdorff deviation as a fraction of '
                               'the mesh bbox diagonal — scale-independent, so it '
                               'ports across the arbitrary-scale objects a '
                               "migration feeds the pipeline. OR'd with "
                               '--deviation-budget (report-only if both unset)')
    geo_opts.add_argument('--on-over-budget', choices=['fail', 'warn'],
                          default='fail',
                          help='Action when a variant exceeds the deviation '
                               "budget: 'fail' aborts the run, 'warn' logs and "
                               'continues (default: fail)')

    out_opts = parser.add_argument_group('output options')
    out_opts.add_argument('--hash-names', default=True,
                          action=argparse.BooleanOptionalAction,
                          help='Insert an inputs+config content hash into asset '
                               'filenames (served immutable). Default: on.')
    out_opts.add_argument('--objects-dir', type=objects_dir, default='',
                          metavar='DIR',
                          help='Put each object folder in DIR inside the '
                               'output, which index.json links into, e.g. '
                               'voyager for a catalog laid out as '
                               'voyager/<id>/ (default: the output itself)')
    out_opts.add_argument('--uri', default='',
                          help='URI prefix prepended to each variant glb name in '
                               'the manifest (default: relative, within folder)')
    out_opts.add_argument('--prune', action='store_true',
                          help='After writing, delete hashed asset files in each '
                               'object folder no longer referenced by its manifest '
                               '(retention window set by --prune-keep)')
    out_opts.add_argument('--prune-keep', type=int, default=0, metavar='N',
                          help='With --prune, also retain the newest N previous '
                               'generations of each variant, so manifests already '
                               'served during a rollover keep resolving (default: '
                               '0 = drop all unreferenced). Ordered by mtime.')
    out_opts.add_argument('--thumbnails', default=True,
                          action=argparse.BooleanOptionalAction,
                          help='Emit a <prefix>_thumb.jpg per object (from the '
                               'default variant). Default: on.')
    out_opts.add_argument('--thumbnail-mode', choices=['render', 'texture'],
                          default='render',
                          help="Thumbnail source: 'render' a model preview of "
                               "the default variant (needs the 'preview' extra; "
                               "falls back to 'texture' if unavailable), or a "
                               "'texture' center-crop. Default: render.")
    out_opts.add_argument('--thumbnail-size', type=int, default=512,
                          metavar='INT',
                          help='Square thumbnail edge in px (default: 512)')
    out_opts.add_argument('--preview-bg', default='222222', metavar='COLOR',
                          help='Background color (hex, # optional) the rendered '
                               'model preview composites over (default: 222222)')

    adv_opts = parser.add_argument_group('advanced options')
    adv_opts.add_argument('--tool-timeout', type=float,
                          default=tools.DEFAULT_TIMEOUT, metavar='SECONDS',
                          help='Per-invocation wall-clock limit for each external '
                               'tool (magick/ktx/gltfpack/node), so a wedged tool '
                               "can't hang the batch (default: %(default)gs; "
                               '0 disables the limit)')
    adv_opts.add_argument('--keep-tmp', default=False,
                          action=argparse.BooleanOptionalAction,
                          help='Keep the temporary files directory')

    return parser


def _normalize_args(args: argparse.Namespace) -> argparse.Namespace:
    """Map raw CLI names to the knobs the processing code reads."""
    args.target_error = None if args.no_decimate else args.decimate_error
    # Relative obj paths resolve against --data-root, defaulting to the CWD.
    args.data_root = (Path(args.data_root).resolve() if args.data_root
                      else Path.cwd())
    # Normalize --uri to end in a separator when non-empty.
    if args.uri and not args.uri.endswith('/'):
        args.uri += '/'
    return args


def main():
    # Plain-message logging; logging_redirect_tqdm routes records through
    # tqdm.write during the run so progress bars are not clobbered.
    logging.basicConfig(level=logging.INFO, format='%(message)s')

    args = _normalize_args(_build_parser().parse_args())

    # Refuse an unpatched encoder before any work starts (preppy#5).
    if not args.allow_unpatched_ktx:
        try:
            texture.require_patched_ktx(args.ktx2_mode)
        except RuntimeError as e:
            raise SystemExit(str(e))

    # A per-tool wall-clock ceiling so a wedged encoder can't hang the batch;
    # 0 (or negative) disables it. Applies to every tools.run() call this run.
    tools.DEFAULT_TIMEOUT = args.tool_timeout if args.tool_timeout > 0 else None

    config_path = Path(args.input)
    log.info('Loading input config...')
    with config_path.open(encoding='utf-8') as f:
        config = json.load(f)
    if not isinstance(config, list):
        raise SystemExit('Input config must be a JSON array of objects.')
    # Check catalog groups now, not after hours of processing.
    for object_cfg in config:
        try:
            manifest.group_path(object_cfg)
        except ValueError as e:
            raise SystemExit(f'error: {config_path}: {e}')

    num_variants = sum(len(o.get('variants') or []) for o in config)
    log.info('Loaded: %d object(s), %d variant(s)', len(config), num_variants)
    log.info('Resolving relative obj paths against %s', args.data_root)

    out_dir = Path(args.output)
    tmp_dir = out_dir / 'tmp'
    out_dir.mkdir(parents=True, exist_ok=True)

    # Tool versions are stable across the run; compute once for the hash.
    args.tool_versions = tool_versions() if args.hash_names else {}

    placed = []
    with logging_redirect_tqdm():
        outer = tqdm(config, desc='Objects')
        inner = tqdm(desc='Variants', leave=False)
        for object_cfg in outer:
            outer.set_description_str(f'Object {object_cfg.get("id", "?")}')
            placed.append(process_object(
                object_cfg, data_root=args.data_root, out_dir=out_dir,
                tmp_dir=tmp_dir, opts=args, progress=inner))
        inner.close()
        outer.close()

    log.info('Writing index.json')
    manifest.write_json(manifest.build_index(placed),
                        out_dir / 'index.json')

    if not args.keep_tmp and tmp_dir.exists():
        log.info('Cleaning up')
        shutil.rmtree(tmp_dir)
    log.info('Done')


if __name__ == '__main__':
    main()
