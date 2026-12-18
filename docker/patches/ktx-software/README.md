# KTX-Software patches

Patches applied to KTX-Software before the Docker and Singularity images build `ktx`
(`git apply`, from the source root). Each is named `NNNN-<id>.patch`, and the images'
`KTX_PATCHES` must list exactly these ids; the build fails otherwise. The images
export that list as `PREPPY_KTX_PATCHES`. preppy hashes it, and refuses ETC1S unless
it holds `preppy.texture.REQUIRED_KTX_PATCH` (or `ktx` is at least
`preppy.texture.KTX_FIXED_RELEASE`).

Keep this folder even when it has no patches: the Dockerfile copies it.

## Dropping a patch once upstream ships the fix

1. Bump `KTX_VERSION` (Dockerfile and `singularity/preppy.def`) to the release with the fix.
2. Delete the `.patch` file, and remove its id from `KTX_PATCHES` in both files.
3. For `0001-basisu-etc1-optimizer-double-average`, set `KTX_FIXED_RELEASE` in
   `preppy/texture.py` to that release, so an unpatched `ktx` of that version or later
   passes the ETC1S check.
