"""Fixtures model verified Solid Edge SE1 BOM and stand-alone shaped part.

No private/customer drawings are needed to run these integration tests.
"""
from pathlib import Path
from collections import Counter
import hashlib
import ezdxf
import pytest
from ppu_manager.tables import parse_tables, scan_tables
from ppu_manager.contours import load_outlines
from ppu_manager.model import Config
from ppu_manager.build import generate


def add_text(block, x, y, text):
    block.add_text(text, dxfattribs={'insert': (x,y,0), 'height': 2.4})


def make_bom(path):
    doc = ezdxf.new('R2000')
    block = doc.blocks.new('SE1')
    for x,t in [(250,'№'), (262,'Обозначение'),(338,'Материал'),(415,'Кол'),(442,'a'),(467,'b'),(491,'Оп.')]:
        add_text(block,x,287,t)
    def part(y,seq,description,material,q,a,b,op=None):
        for x,t in [(253,seq),(262,description),(338,material),(417,str(q)),(440,str(a)),(465,str(b))]:
            add_text(block,x,y,t)
        if op:
            add_text(block,491,y,op)
    part(270,'11*','ППУ 16-20 20 мм 295х115 ID51572','ППУ ST 16/20 (20х2000х2000)',2,295,115)
    part(262,'12','ППУ 16-20 50 мм 1175х1000 ID51744','ППУ ST 16/20 (50х2000х2100)',1,1175,1000,'Ш')
    add_text(block,262,254,'Клей ППУ')
    add_text(block,338,254,'Клей ППУ')
    part(246,'13','ППУ 16-20 20 мм 1000х330 ID56636','ППУ ST 16/20 (20х2000х2000)',1,1000,330)
    part(238,'14','ППУ 16-20 20 мм 2045х330 ID56641','ППУ ST 16/20 (20х2000х2100)',2,2045,330)
    part(230,'15','ДСП 18 мм 600х100 ID51818','ДСП 18 мм',1,600,100)
    doc.modelspace().add_blockref('SE1',(0,0))
    doc.saveas(path)


def add_lines(msp, coords):
    for a,b in zip(coords,coords[1:]+coords[:1]):
        msp.add_line(a,b)


def make_shape(path):
    doc=ezdxf.new('R2000')
    m=doc.modelspace()
    # Low-scale part view: 176.25 by 150, should NOT be selected.
    add_lines(m, [(0,0),(176.25,0),(176.25,134.25),(165.75,134.25),
                  (165.75,150),(10.5,150),(10.5,134.25),(0,134.25)])
    # Actual contour 1175 by 1000, disjoint location.
    add_lines(m, [(700,-341),(1875,-341),(1875,554),(1805,554),
                  (1805,659),(770,659),(770,554),(700,554)])
    # A4 page frame drawn with LINEs should NOT be selected.
    add_lines(m, [(0,500),(287,500),(287,700),(0,700)])
    doc.saveas(path)


def test_solid_edge_bom_works_with_a_b_qty(tmp_path):
    input_file=tmp_path/'source.dxf'
    make_bom(input_file)
    rows=scan_tables(ezdxf.readfile(input_file),Config())
    parts,errors=parse_tables(rows,Config())
    assert not errors
    assert [(p.part_id,p.dims,p.quantity,p.figure) for p in parts] == [
        ('51572',(20,295,115),2,False),
        ('51744',(50,1175,1000),1,True),
        ('56636',(20,1000,330),1,False),
        ('56641',(20,2045,330),2,False),
    ]


def test_sheet_geometry_and_6_instances(tmp_path):
    src=tmp_path/'source.dxf'
    make_bom(src)
    shape=tmp_path/'ППУ 16-20 50 мм 1175х1000 ID51744.dxf'
    make_shape(shape)
    before=hashlib.sha256(src.read_bytes()).hexdigest()
    out=tmp_path/'output.dxf'
    nrows,nparts,done,issues=generate(src,Config(),out)
    assert nparts==4 and len(done)==4 and not issues
    assert hashlib.sha256(src.read_bytes()).hexdigest() == before
    doc=ezdxf.readfile(out)
    refs=Counter(e.dxf.name for e in doc.modelspace().query('INSERT') if e.dxf.name.isdigit())
    assert refs == {'51572':2, '51744':1, '56636':1, '56641':2}
    figured=doc.blocks['51744']
    contours=figured.query('LWPOLYLINE')
    assert len(contours)==1 and contours[0].closed and len(contours[0])==8
    xy=contours[0].get_points('xy')
    assert max(p[0] for p in xy) == pytest.approx(1175)
    assert min(p[0] for p in xy) == pytest.approx(0)
    assert max(p[1] for p in xy) == pytest.approx(1000)
    assert min(p[1] for p in xy) == pytest.approx(0)
    mtext=figured.query('MTEXT')[0]
    assert mtext.text == 'ST 16/20\\P50x1175x1000\\P51744'
    assert len(doc.audit().errors)==0


def test_line_plus_arc_reconstructed_as_bulge(tmp_path):
    path=tmp_path/'arc_profile.dxf'
    doc=ezdxf.new('R2000')
    m=doc.modelspace()
    m.add_line((0,0),(100,0))
    m.add_arc((0,0),100,start_angle=0,end_angle=90)
    m.add_line((0,100),(0,0))
    doc.saveas(path)
    outlines,poly=load_outlines(path,Config(),(100,100))
    assert len(outlines)==1
    assert any(abs(b)>0.3 for _,_,b in outlines[0].points)
    assert poly.area == pytest.approx(3.1415926535*10000/4,rel=0.005)
