# MoonRay Crypto for Blender

Technical-pass-only Blender add-on. Render Cryptomatte and MoonRay's extended
per-ID position, normal and UV passes directly from evaluated Blender geometry.
No Houdini, USD export, lighting setup or MoonRay shader network is required.

## Install and render

1. In Blender, open **Edit > Preferences > Add-ons**, use the arrow menu's
   **Install from Disk**, and select `MoonRay-Crypto-0.1.0-Windows.zip`.
   Enable **MoonRay Crypto**. Keep **MoonRay Runtime** empty to use the runtime
   included in that full ZIP. No administrator access is needed.
2. Save your scene and set an active camera. Open **Properties > Render >
   MoonRay Technical Passes**. The panel works alongside your main render engine.
3. Choose the output folder, passes and quality, then **Render Frame** or
   **Render Animation**. The active view layer is rendered. The main scene's
   engine, compositor, output settings and current frame are preserved.
4. The deliverable is `crypto.<ViewLayer>.<frame>.exr` in that folder. By default,
   the folder is `moonray_crypto` next to the saved `.blend`. **Open Output
   Folder** locates it. Existing EXRs are protected unless you enable Overwrite.
5. The render window shows a flat ID-color preview. **Show Last Preview** reopens
   it. This preview is a separate Blender image, named **MoonRay Crypto Preview**,
   so it survives removal of the temporary render scene. The technical EXR is
   written directly by the add-on; saving the preview does not save its passes.

Alternatively select **MoonRay Crypto** as the scene's render engine and use
normal Blender F12 / animation rendering. That mode uses Blender's Render Result.
The separate technical EXR is still the deliverable. This first version is an
offline renderer; it does not provide a rendered viewport.

The small `MoonRay-Crypto-0.1.0-Addon-Only.zip` requires a runtime path under
**Runtime and Resources** or add-on preferences. Select the existing standalone
worker folder (`bin/moonray.exe`, `python/python.exe`, `rdl2dso/`) or a portable
MoonRay bundle containing a `worker` folder. `MOONRAY_CRYPTO_RUNTIME` is also
supported. Leave this setting empty for a full ZIP installation.

## Passes and interpretation

| Channels | Contents |
| --- | --- |
| `Cryptomatte00`, `01`, ... | Native object/instance ID and coverage pairs, with embedded standard MurmurHash3 manifest |
| `CryptoP00`, `01`, ... | Native per-ID XYZ position in camera space, stored as RGB |
| `CryptoN00`, `01`, ... | Native signed shading normals in camera space, stored as RGB |
| `CryptoUV00`, `01`, ... | Native per-ID active **render** UV coordinates in RG; missing UVs are zero with a warning |
| `CryptoDepth00`, `01`, ... | Positive axial camera depth in Z; A is the matching ID's coverage |
| `CryptoS00`, `01`, ... | Native presence-depth and fragment sample statistics; these are not geometric distances |
| `CryptoRefP00`, `01`, ... | Optional authored `ref_P` vector data |
| `CryptoRefN00`, `01`, ... | Optional authored `ref_N` vector data |
| `CryptoP000`, `001`, ... | Optional authored world-space `p0`, transformed by MoonRay into camera space |

Cryptomatte is always included. Optional reference passes require matching
FLOAT_VECTOR attributes on points or face corners of every visible mesh. Missing
reference data raises an error rather than exporting misleading zero values.

The extra passes use **the same per-pixel slots as Cryptomatte**. Slot 0 belongs
to `Cryptomatte00.R` with coverage in G; slot 1 belongs to `Cryptomatte00.B` with
coverage in A, and so on. Slots are sorted by coverage, **not distance**. Use the
ID and its coverage when extracting data for an object. This is a flat multilayer
EXR, not a Deep EXR, and it does not expose completely occluded opaque surfaces.

CryptoDepth is derived losslessly from the native position: `Z = -CryptoP.B`.
It is distance along the camera's forward axis, in Blender scene units, not
Euclidean ray distance. Extra attributes are MoonRay's sample averages per ID,
not coverage-premultiplied values. Ignore slots whose coverage is zero. The EXR
header records the camera-to-world matrix and these conventions. If position is
disabled but depth is enabled, P is rendered internally and omitted from delivery.

EXRs use 32-bit float and lossless ZIP compression. No OCIO/display transform,
denoising or image resampling is applied to technical channels. Read them as
**raw/data** in your compositor; color transforms corrupt IDs and coordinates.
A standard Cryptomatte reader uses the manifest for mattes. Position/normal/UV
extraction additionally needs the slot association above or a compositor tool
that understands MoonRay's extended Cryptomatte channels.

Object names supply IDs. Set an object's string custom property
`moonray_crypto_name` for a stable explicit name. Separate Instance IDs includes
the instancer and Blender persistent ID; disabling it groups instances by source
object. Renaming/restructuring instances can change IDs. Hash collisions are
reported explicitly. **IDs per Pixel** limits retained fragments and rounds up
to an even slot count. Increase it for heavily overlapping transparent geometry.

## Supported scope and limits

Tested on **Blender 5.2.0 LTS, Windows x64**, with an AVX2 CPU. Blender 4.5 is the
declared minimum API version but has not been tested here. CPU rendering only
in this first add-on; an NVIDIA GPU is not required.

Evaluated meshes, render-time modifiers, mesh-convertible curves/text, collection
instances, active view-layer exclusions, render visibility, perspective and
orthographic cameras, shifts, pixel aspect and frame sequences are supported.
Geometry Nodes must produce mesh geometry or mesh instances. Instances are
exported as separate evaluated meshes, so large instance counts increase memory
and export size. The add-on does not change the underlying MoonRay renderer.

**Opaque Geometry** intentionally ignores all material shading and opacity.
**Constant Opacity** reads direct Principled BSDF Alpha (or non-node material
alpha), maps it to native MoonRay presence, and exports multiple contributing
surfaces. Linked/procedural alpha and glass transmission are rejected in that
mode. This is not a Cycles/Eevee shader translator: shader displacement, normal
maps, texture cutouts and refracted/reflected paths are not reproduced. Apply
displacement as geometry if the technical silhouette must include it.

Motion blur and depth of field are disabled. Panoramic cameras, render borders,
stereo/multiview, hair curves, volumes and point clouds are not supported; use a
mesh conversion where appropriate. No beauty lighting, denoising, Cryptomatte
beauty, reflection/refraction crypto, standalone app or compositor extractor is
included. Validation covers small scenes, not a full production shot.

## Resources and diagnostics

Defaults: four CPU threads, 8 GB worker memory limit, 6 GB system RAM kept free,
60-minute timeout. The worker uses a private Windows Job Object and leaves at
least one available logical CPU free. Limits apply to the native worker and
packager, not Blender's scene evaluation/export. Cancel via Blender's render
cancel/Esc. No partial EXR is published; an old output remains intact on failure.
Raise the worker memory limit deliberately for high resolutions/many passes:
MoonRay and the float EXR packager both require memory.

Logs, manifests and a small preview remain under `.moonray_jobs` in the output
folder. Successful jobs discard large intermediates unless **Keep Exported
Scene / Raw EXRs** is enabled. Failed jobs retain their files for diagnosis.
`moonray.log`, `worker.log`, `resources.json` and `result.json` identify errors.

## Build and validate

From the repository root, create a full installable ZIP:

```powershell
python building/windows/blender/package_addon.py `
  --runtime build/windows/houdini/worker-refinement-20261020 `
  --output build/windows/blender-crypto/MoonRay-Crypto-0.1.0-Windows.zip
```

Omit `--runtime` for an add-on-only ZIP. The packager protects existing archives,
includes component notices and verifies every archived file's SHA-256.

Run `validate_blender_crypto.py` inside factory-startup Blender under the existing
`building/windows/houdini/run_bounded.py` helper. Pass `--out` and `--runtime`
after Blender's `--`. Then run `validate_crypto_exr.py` with the runtime's Python
and the same arguments. Tests check actual pixels, ID bits, per-ID depth/coverage,
alpha overlap, normal/UV values, reference data, animation, instances, modifiers,
visibility, scene preservation and protected outputs. Keep validation small.

Add-on Python is GPL-3.0-or-later. The copied Windows resource guard is Apache-2.0;
its notice and license are included. The separate native runtime and its
dependencies retain their licenses in `runtime/licenses`.
