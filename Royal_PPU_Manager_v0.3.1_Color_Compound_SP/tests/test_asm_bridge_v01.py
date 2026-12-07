"""ASM adapter tests: no live Solid Edge required. All CAD/COM uses fake objects."""
import copy
import json
from pathlib import Path

import ezdxf
import pytest

from ppu_manager.royal_bom.integration import (
    extract_ppu, run_pipeline, details_from_inventory, _export_detail_sources,
    safe_workspace, reference_parts_from_dxf,
)


def sample():
    def entry(name, ident, n, *, parent='ROOT', straight=True, include=True):
        filename = ('\\\\NAS\\1_new\\SE_Детали\\ППУ\\Прямые\\' if straight else
                    '\\\\NAS\\1_new\\Платформа 1\\Прочие изделия\\') + name
        return dict(path=f'{parent}/{n}:{name}:{n}', name=f'{name}:{n}', file=filename,
                    id_hint=str(ident), is_subassembly=False, children=0,
                    quantity_api_raw=1, include_in_bom=include, reference_only=False,
                    suppressed=None)
    nodes = [entry('ППУ 16-20 10 мм 200х100 ID100.par','100',1),
             entry('ППУ 16-20 10 мм 200х100 ID100.par','100',2),
             entry('ППУ 16-20 20 мм 500х300 ID200.par','200',3,straight=False)]
    return dict(version='0.2', status='OBSERVED_NOT_VALIDATED', nodes=nodes,
                stats=dict(unread_subassemblies=0,unknown_node_types=0), warnings=[],
                metadata={'source_asm': r'\\NAS\1_new\Платформа 1\Проба ID300.asm'})


def setup_paths(tmp_path, payload=None):
    root = tmp_path / 'Чертеж2'
    root.mkdir()
    input_ = tmp_path / 'bom.json'
    input_.write_text(json.dumps(payload or sample(),ensure_ascii=False), encoding='utf-8')
    geometry = tmp_path / 'geometry'
    geometry.mkdir()
    return root, input_, geometry


def add_shape(path):
    # Synthetic geometry solely for software tests. Not the real ID200 shape.
    doc = ezdxf.new('R2013')
    doc.modelspace().add_lwpolyline([(0,0),(500,0),(500,300),(75,300),(0,250)],close=True)
    doc.saveas(path)


def test_extract_ppu_sums_repeated_nodes():
    records, warnings = extract_ppu(sample())
    assert [(r['id'],r['quantity']) for r in records] == [('100',2),('200',1)]
    assert len(warnings) == 3  # suppressed getter isn't supported


def test_excluded_parent_discards_descendants():
    payload = sample()
    payload['nodes'].insert(0,dict(path='ROOT/1:subasm',is_subassembly=True,
        include_in_bom=False,reference_only=False,suppressed=None,quantity_api_raw=1))
    payload['nodes'][1]['path'] = 'ROOT/1:subasm/1:leaf'
    rows,_ = extract_ppu(payload)
    assert next(r for r in rows if r['id']=='100')['quantity']==1


def test_unknown_geometry_blocked_without_output(tmp_path):
    root,input_,geo = setup_paths(tmp_path)
    with pytest.raises(ValueError,match='тип геометрии неизвестен'):
        run_pipeline(protected_root=root,workspace=tmp_path/'work',inspection_json=input_,
                     geometry_dir=geo,auto_export_dft=False,log=lambda s:None)
    assert not list((tmp_path/'work').rglob('*_PPU.dxf'))
    assert len(list((tmp_path/'work').rglob('pipeline_error.json'))) == 1


def test_shape_dxf_and_rectangle_end_to_end(tmp_path):
    root,input_,geo=setup_paths(tmp_path)
    add_shape(geo/'ID200.dxf')
    target,manifest = run_pipeline(protected_root=root,workspace=tmp_path/'work',
        inspection_json=input_,geometry_dir=geo,auto_export_dft=False,log=lambda s:None)
    assert manifest['blocks']==2 and manifest['instances']==3
    assert target.is_file()
    doc=ezdxf.readfile(target)
    assert not doc.audit().has_errors
    assert {'100','200'}.issubset({b.name for b in doc.blocks})
    assert len(list(doc.modelspace().query('INSERT')))==3
    assert next(p for p in manifest['parts'] if p['id']=='200')['geometry_classification']=='geometry_verified_shape'


def test_figure_without_contour_never_made_rectangle(tmp_path):
    payload=sample()
    payload['nodes'][2]['file']=r'\\NAS\SE_Детали\ППУ\Фигурные\ППУ 16-20 20 мм 500х300 ID200.par'
    root,input_,geo=setup_paths(tmp_path,payload)
    with pytest.raises(ValueError,match='фигурная деталь без DXF'):
        run_pipeline(protected_root=root,workspace=tmp_path/'work',
                     inspection_json=input_,geometry_dir=geo,auto_export_dft=False,
                     allow_unknown_rectangles=True,log=lambda s:None)
    assert not list((tmp_path/'work').rglob('*_PPU.dxf'))


def test_incomplete_tree_rejected():
    p=sample();p['status']='PARTIAL'
    with pytest.raises(ValueError,match='Неполный'):
        extract_ppu(p)


def test_workspace_must_be_external(tmp_path):
    root,input_,geo=setup_paths(tmp_path)
    with pytest.raises(Exception):
        safe_workspace(root/'results',root)


def test_inventory_only_accepts_safe_detail_paths(tmp_path):
    root,input_,geo=setup_paths(tmp_path)
    p=tmp_path/'inventory.json'
    p.write_text(json.dumps({'files':[
       {'kind':'detail','group':'SE_Детали','id_hint':'100',
        'relative_path':r'SE_Детали\ППУ\Фигурные\ID100.dft'},
       {'kind':'detail','group':'SE_Детали','id_hint':'101',
        'relative_path':r'SE_Детали\ППУ\..\ID101.dft'},
       {'kind':'assembly','group':'Платформа 1','id_hint':'102',
        'relative_path':r'Платформа 1\ID102.dft'},
    ]},ensure_ascii=False),encoding='utf8')
    result=details_from_inventory(p,root)
    assert list(result)==['100']


def test_export_dft_only_uses_a_verified_copy(tmp_path):
    class FakeDocument:
        def __init__(self, opened): self.opened=opened
        def SaveAs(self, target):
            d=ezdxf.new();d.modelspace().add_line((0,0),(1,1));d.saveas(target)
        def Close(self, *args): pass
    class FakeDocs:
        def __init__(self): self.paths=[]
        def Open(self, filename):
            self.paths.append(Path(filename));return FakeDocument(filename)
    class FakeApp:
        def __init__(self): self.Documents=FakeDocs();self.quit=False
        def Quit(self): self.quit=True
    source=tmp_path/'detail.dft';source.write_bytes(b'DFT pretend bytes for copy test')
    run=tmp_path/'run';run.mkdir()
    app=FakeApp()
    x=_export_detail_sources({'200':source},run,log=lambda s:None,
        os_readonly_confirmed=True,edge_closed_confirmed=True,
        app_factory=lambda:app,running_check=lambda:False)
    assert source.read_bytes()==b'DFT pretend bytes for copy test'
    assert x['200'].is_file() and x['200'].parent==run/'shapes'
    assert app.Documents.paths[0] != source
    assert app.Documents.paths[0].parent == run/'detail_copies'
    assert app.quit


def test_special_without_known_material_does_not_silently_disappear():
    p=sample()
    p['nodes'].append(dict(path='ROOT/77:СП ID555.par:1',name='СП ID555.par:1',
         file=r'\\NAS\1_new\SE_Детали\ППУ\СП ID555.par',is_subassembly=False,
         children=0, quantity_api_raw=1,include_in_bom=True, reference_only=False,suppressed=None))
    with pytest.raises(ValueError,match='СП-деталь'):
        extract_ppu(p)


def test_full_asm_com_inspection_to_manager_via_fake_edge(tmp_path):
    """Bridge hands the *staged* ASM to CAD and routes extracted BOM to PPU core."""
    class O:
        Name = 'ППУ 16-20 10 мм 200х100 ID100.par:1'
        OccurrenceFileName = r'\\NAS\1_new\SE_Детали\ППУ\Прямые\ППУ 16-20 10 мм 200х100 ID100.par'
        Subassembly = False
        Quantity = 1
        ReferenceOnly = False
        IncludeInBom = True
        Suppressed = False

    class Collection:
        Count = 1
        def Item(self, index):
            assert index == 1
            return O()

    class Doc:
        Occurrences = Collection()
        def Close(self, save_changes):
            assert save_changes is False

    class Docs:
        seen = []
        def Open(self, p):
            self.seen.append(Path(p))
            return Doc()

    class App:
        Documents = Docs()
        def Quit(self): pass

    root = tmp_path/'Чертеж2';root.mkdir()
    src_dir = tmp_path/'source';src_dir.mkdir()
    src = src_dir/'test ID999.asm';src.write_bytes(b'fake assembly')
    target,manifest = run_pipeline(
        protected_root=root, workspace=tmp_path/'workspace', source_asm=src,
        app_factory=lambda:App(), running_check=lambda:False,
        auto_export_dft=False, os_readonly_confirmed=True, edge_closed_confirmed=True,
        log=lambda s:None,
    )
    assert target.exists() and manifest['blocks']==1 and manifest['instances']==1
    assert App.Documents.seen and App.Documents.seen[0] != src
    assert App.Documents.seen[0].parent.name == 'input'
    assert src.read_bytes() == b'fake assembly'
