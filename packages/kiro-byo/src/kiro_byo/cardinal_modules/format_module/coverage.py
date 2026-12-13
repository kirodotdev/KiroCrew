"""Format coverage catalogue, not a decoder registry.

Suffixes are suggestions, never evidence of valid contents or model capability.
Keep all actual reads behind the existing native read authorization.
"""
from __future__ import annotations

# All requested families, including ambiguous extensions. Do not guess a
# decoder from an extension; e.g. .ts may be TypeScript or a transport stream.
FAMILIES = {
    'word': 'doc docx docm dot dotx dotm',
    'excel': 'xls xlsx xlsm xlsb xlt xltx xltm xla xlam',
    'powerpoint': 'ppt pptx pptm pps ppsx ppsm pot potx potm',
    'office-other': 'one pub vsd vsdx mpp mdb accdb',
    'office-alternative': 'odt ods odp wps et dps pages numbers key',
    'document': 'pdf xps oxps rtf epub mobi azw3 djvu',
    'image': 'png jpg jpeg webp gif bmp tif tiff avif heic heif ico jxl',
    'camera-raw': 'dng cr2 cr3 nef arw raf orf rw2',
    'design': 'psd psb ai svg eps kra ora clip xcf',
    'audio': 'wav mp3 flac aac m4a alac ogg oga opus wma aiff aif ape dsf dff',
    'music': 'midi mid musicxml mxl mscz abc',
    'video': 'mp4 mkv mov avi wmv webm flv mpg mpeg mts m2ts mxf ts m4v 3gp ogv',
    'subtitle-text': 'srt ass ssa vtt ttml dfxp smi sami lrc scc sbv',
    'subtitle-container-or-ambiguous': 'sub idx sup stl pgs',
    '3d': 'obj fbx stl ply gltf glb usd usda usdc usdz 3ds blend',
    'cad': 'dwg dxf step stp iges igs ifc sat 3mf',
    'electronics': 'kicad_pcb kicad_sch kicad_sym kicad_mod kicad_pro ger gbr gtl gbl gts gbs gto gbo drl cir spice sp net brd sch ibis ibs',
    'geospatial': 'kml kmz geojson shp shx dbf gpx gpkg tif tiff geotiff',
    'scientific': 'mat npy npz h5 hdf5 nc netcdf fits fit fts',
    'medical': 'dcm dicom nii nii.gz nrrd nhdr',
    'data-exchange': 'csv tsv json jsonl ndjson xml yaml yml toml ini protobuf proto pb msgpack',
    'big-data': 'parquet arrow feather avro orc',
    'database': 'sqlite sqlite3 db sql duckdb',
    'mail-calendar': 'eml msg mbox pst ost ics vcf',
    'web': 'html htm mhtml mht css warc warc.gz',
    'source-text': 'txt md rst log py pyw js jsx ts tsx mjs cjs c h cpp hpp cc cs java kt kts rs go rb php swift sh bash zsh fish ps1 psm1 psd1 cmd bat asm s lua r m tex bib cmake make dockerfile conf cfg properties gradle ipynb vue svelte',
    'archive': 'zip 7z rar tar gz bz2 xz zst cab tar.gz tar.bz2 tar.xz tar.zst',
    'system-install': 'exe dll msi msix msixbundle elf apk deb rpm',
    'disk-virtual': 'iso img vhd vhdx vmdk qcow2',
    'font': 'ttf otf ttc woff woff2',
    'game-resource': 'nbt mca mcr mcworld mcpack mcaddon',
    'ai-model': 'onnx gguf safetensors tflite pt pth',
}
HINTS: dict[str, list[str]] = {}
for family, suffixes in FAMILIES.items():
    for suffix in suffixes.split():
        HINTS.setdefault('.' + suffix, []).append(family)

# Only existing, tested read entry points. All other entries remain hints.
OFFICE_VARIANTS = {**dict.fromkeys(('.docm', '.dotx', '.dotm'), '.docx'),
                   **dict.fromkeys(('.xlsm', '.xltx', '.xltm'), '.xlsx'),
                   **dict.fromkeys(('.pptm', '.ppsx', '.ppsm', '.potx', '.potm'), '.pptx')}
CREW_PREVIEW = frozenset(('.pdf', '.docx', '.pptx', '.xlsx', *OFFICE_VARIANTS))
ZIP_SOURCE_PACKAGES = frozenset('.' + x for x in (
    'zip docx docm dotx dotm xlsx xlsm xlsb xltx xltm xlam pptx pptm ppsx ppsm potx potm '
    'odt ods odp epub vsdx xps oxps kra ora mxl mscz kmz npz usdz 3mf mcworld mcpack mcaddon').split())
# Some of these are textual *variants*, not a promise of semantic parsing.
TEXT_SUFFIXES = frozenset('.' + ext for family in ('source-text', 'subtitle-text')
                          for ext in FAMILIES[family].split()) | frozenset(
    '.' + ext for ext in 'idx sub rtf svg eps abc musicxml obj gltf usda ply stl dxf step stp iges igs ifc sat kml geojson gpx nrrd nhdr csv tsv json jsonl ndjson xml yaml yml toml ini proto sql eml mbox ics vcf html htm mhtml mht css kicad_pcb kicad_sch kicad_sym kicad_mod kicad_pro ger gbr gtl gbl gts gbs gto gbo drl cir spice sp net brd sch ibis ibs'.split())


def extension_key(name: str, suffix: str) -> str:
    name = name.lower()
    for compound in ('.nii.gz', '.warc.gz', '.tar.gz', '.tar.bz2', '.tar.xz', '.tar.zst'):
        if name.endswith(compound):
            return compound
    return suffix.lower()

