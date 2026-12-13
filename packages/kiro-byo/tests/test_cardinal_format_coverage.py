"""Coverage is deliberately different from successful decode or native inference."""
import json
import struct
from pathlib import Path
import pytest
from kiro_byo.cardinal_modules.format_module.coverage import FAMILIES,HINTS,extension_key
from kiro_byo.cardinal_modules.format_module.formats import inspect
from kiro_byo.native_tools import NativeToolRuntime, NativeToolError

@pytest.mark.parametrize('family,suffixes', FAMILIES.items())
def test_family_registered(family,suffixes):
    for ext in suffixes.split():
        assert family in HINTS['.'+ext]
        p=Path('example.'+ext)
        assert family in HINTS[extension_key(p.name,p.suffix)]

@pytest.fixture
def rt(tmp_path):
    r=NativeToolRuntime(tmp_path)
    yield r
    r.close()

def read(rt,name,mode='format',**args):
    return rt.execute(rt.validate('read',dict(path=name,mode=mode,**args))).text

@pytest.mark.parametrize('name,raw,signature',[
    ('camera.nef', b'II*\x00','TIFF'),
    ('source.psd',b'8BPS'+b'\0'*20,'Photoshop'),
    ('brain.dcm',b'\0'*128+b'DICM','DICOM'),
    ('music.mid',b'MThd','MIDI'),
    ('data.npy',b'\x93NUMPY\x01\x00','NumPy'),
    ('data.h5',b'\x89HDF\r\n\x1a\n','HDF5'),
    ('data.parquet',b'PAR1','Parquet'),
    ('model.gguf',b'GGUF'+struct.pack('<I',3),'GGUF'),
    ('model.glb',b'glTF'+struct.pack('<II',2,12),'GLB'),
    ('model.blend',b'BLENDER','Blender'),
    ('disk.qcow2',b'QFI\xfb','QCOW'),
    ('font.woff2',b'wOF2','WOFF2'),
    ('file.tar.zst',b'\x28\xb5\x2f\xfd','Zstandard'),
    ('game.mcworld',b'PK\x03\x04','ZIP'),
    ('unsafe.pt',b'PK\x03\x04','ZIP'),
    ('installer.exe',b'MZ','executable'),
])
def test_binary_header_not_decoder(tmp_path,rt,name,raw,signature):
    p=tmp_path/name; p.write_bytes(raw)
    result=json.loads(read(rt,name))
    assert signature in result['signature_hint']
    assert result['extension_hints']
    assert [r['mode'] for r in result['conditional_read_paths']] == (['package'] if name == 'game.mcworld' else [])
    assert 'metadata only' in result['coverage']
    assert p.read_bytes()==raw
    if name=='model.glb': assert result['header_details']=={'declared_version':2,'declared_bytes':12,'declared_size_matches':True}
    if name=='model.gguf': assert result['header_details']['declared_version_le']==3

@pytest.mark.parametrize('name,text,encoding',[
    ('字幕.ass','[Events]\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,日本語','shift_jis'),
    ('board.kicad_sch','(kicad_sch (version 20250114))','utf-8'),
    ('song.musicxml','<score-partwise version="4.0"/>','ascii'),
    ('shape.step','ISO-10303-21;\nEND-ISO-10303-21;','ascii'),
    ('mesh.obj','v 0 1 2\nf 1 2 3','utf-8'),
    ('map.geojson','{"type":"FeatureCollection","features":[]}','utf-8'),
    ('calendar.ics','BEGIN:VCALENDAR\nEND:VCALENDAR','ascii'),
    ('script.ts','const text = "字幕";','utf-8'),
])
def test_source_text_uses_existing_read(tmp_path,rt,name,text,encoding):
    raw=text.encode(encoding); (tmp_path/name).write_bytes(raw)
    result=json.loads(read(rt,name))
    assert any(x['mode']=='snapshot or stream' for x in result['conditional_read_paths'])
    out=read(rt,name,'snapshot',encoding=encoding)
    assert all(line in out for line in text.splitlines())
    assert (tmp_path/name).read_bytes()==raw
    if name=='script.ts': assert {'video','source-text'} <= set(result['extension_hints'])

@pytest.mark.parametrize('name,raw,expected', [('sample.docx',b'PK\x03\x04','document'),('sample.pdf',b'%PDF-1.7','document'),('sample.png',b'\x89PNG\r\n\x1a\n','media'),('sample.docm',b'PK\x03\x04','document'),('sample.srt',b'MZxx',None),('sample.png',b'MZxx',None),('sample.mkv',b'\x1a\x45\xdf\xa3',None),('sample.nii.gz',b'\x1f\x8b',None)])
def test_routes_are_conditional_not_claims(tmp_path,rt,name,raw,expected):
    p=tmp_path/name;p.write_bytes(raw)
    result=json.loads(read(rt,name))
    paths=result['conditional_read_paths']
    assert [x['mode'] for x in paths]==((['media'] if name == 'sample.pdf' else []) + ([expected] if expected else []) + (['package'] if name in ('sample.docx','sample.docm') else []))
    assert all(x['status']=='conditional' for x in paths)
    if name.endswith('.nii.gz'): assert result['format_key']=='.nii.gz'

def test_header_read_is_bounded(tmp_path):
    p=tmp_path/'sparse.gguf'
    with p.open('wb') as f:
        f.write(b'GGUF'+struct.pack('<I',3));f.truncate(100*1024*1024)
    out=inspect(p.resolve(),lambda:None)
    assert out['bytes']==100*1024*1024 and out['header_details']['declared_version_le']==3

def test_requested_format_inventory():
    # Independent checklist from requested format families, not derived from HINTS.
    requested = '''doc docx docm dot dotx dotm xls xlsx xlsm xlsb xlt xltx xltm xla xlam
    ppt pptx pptm pps ppsx ppsm pot potx potm one pub vsd vsdx mpp mdb accdb
    odt ods odp wps et dps pages numbers key pdf xps oxps rtf epub mobi azw3 djvu
    png jpeg webp gif bmp tiff avif heic heif ico jxl dng cr2 cr3 nef arw raf orf rw2
    psd psb ai svg eps kra ora clip xcf wav mp3 flac aac m4a alac ogg opus wma aiff ape dsf dff
    midi mid musicxml mxl mscz abc mp4 mkv mov avi wmv webm flv mpeg mts m2ts mxf ts
    srt ass ssa vtt sub idx sup scc sami ttml dfxp lrc obj fbx stl ply gltf glb usd usdz 3ds blend
    dwg dxf step stp iges igs ifc sat 3mf kicad_pcb kicad_sch gbr spice brd sch ibis
    kml kmz geojson shp geotiff gpx gpkg mat npy npz hdf5 netcdf fits dicom nii nrrd
    csv tsv json jsonl xml yaml toml ini protobuf msgpack parquet arrow feather avro orc
    sqlite db sql duckdb eml msg mbox pst ost ics vcf html mhtml css warc
    zip 7z rar tar gz bz2 xz zst cab exe dll msi msix elf apk deb rpm
    iso img vhd vhdx vmdk qcow2 ttf otf ttc woff woff2 nbt mca mcworld mcpack
    onnx gguf safetensors tflite pt'''.split()
    assert not set('.'+x for x in requested) - HINTS.keys()
