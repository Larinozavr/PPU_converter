"""CLI for single and batch PPU part drawing generation."""
import argparse
from pathlib import Path
from .model import Config
from .build import generate, scan, batch_generate


def main():
    parser = argparse.ArgumentParser(description='PPU Block Manager v1.0.1 — Solid Edge DXF')
    sub = parser.add_subparsers(dest='command', required=True)
    scan_p = sub.add_parser('scan', help='Print extracted table rows; no report files')
    scan_p.add_argument('project', type=Path)
    scan_p.add_argument('--config')
    build_p = sub.add_parser('build', help='Generate one stand-alone parts drawing')
    build_p.add_argument('project', type=Path)
    build_p.add_argument('--out', type=Path)
    build_p.add_argument('--shape-dir', type=Path)
    build_p.add_argument('--config')
    build_p.add_argument('--layer-template', type=Path, help='DXF раскладки, откуда взять имена/цвета слоёв')
    build_p.add_argument('--layer-mode', choices=['material','zero'])
    batch_p = sub.add_parser('batch', help='Process all BOMs in folder; skip geometry-only DXF')
    batch_p.add_argument('folder', type=Path)
    batch_p.add_argument('--output-dir', type=Path)
    batch_p.add_argument('--format', choices=['same', 'dxf'], default='same')
    batch_p.add_argument('--no-recursive', action='store_true')
    batch_p.add_argument('--config')
    batch_p.add_argument('--layer-template', type=Path)
    batch_p.add_argument('--layer-mode', choices=['material','zero'])
    bom_p = sub.add_parser('bom', help='ASM / BOM JSON → PPU DXF (experimental)')
    bom_source = bom_p.add_mutually_exclusive_group(required=True)
    bom_source.add_argument('--asm', type=Path)
    bom_source.add_argument('--json', type=Path)
    bom_p.add_argument('--root', type=Path, required=True, help='Защищённый Чертеж2')
    bom_p.add_argument('--workspace', type=Path, required=True)
    bom_p.add_argument('--inventory', type=Path)
    bom_p.add_argument('--shape-dir', type=Path)
    bom_p.add_argument('--control-dxf', type=Path)
    bom_p.add_argument('--auto-export-dft', action='store_true')
    bom_p.add_argument('--allow-unknown-rectangles', action='store_true')
    bom_p.add_argument('--ack-readonly', action='store_true')
    bom_p.add_argument('--ack-edge-closed', action='store_true')
    bom_p.add_argument('--config')
    bom_p.add_argument('--layer-template', type=Path)
    args = parser.parse_args()
    cfg = Config.load(args.config)
    if getattr(args, 'layer_template', None):
        cfg.layer_template = str(args.layer_template)
    if getattr(args, 'layer_mode', None):
        cfg.layer_mode = args.layer_mode

    if args.command == 'bom':
        from .royal_bom.integration import run_pipeline
        out, manifest = run_pipeline(
            source_asm=args.asm, inspection_json=args.json,
            protected_root=args.root, workspace=args.workspace,
            inventory_json=args.inventory, geometry_dir=args.shape_dir, control_dxf=args.control_dxf,
            auto_export_dft=args.auto_export_dft,
            allow_unknown_rectangles=args.allow_unknown_rectangles,
            os_readonly_confirmed=args.ack_readonly,
            edge_closed_confirmed=args.ack_edge_closed,
            config=cfg,
        )
        print(f'PPU: {manifest["blocks"]} ID / {manifest["instances"]} шт.; {out}')
    elif args.command == 'scan':
        rows = scan(args.project, cfg)
        print(f'Found {len(rows)} table rows:')
        for row in rows[:100]:
            print(f'  {row.table}, row {row.number}: {row.text}')
    elif args.command == 'build':
        out = args.out or args.project.with_name(args.project.stem + '_PPU' + args.project.suffix)
        nrows, nparts, done, issues = generate(args.project, cfg, out, args.shape_dir)
        print(f'Rows: {nrows}; PPU rows: {nparts}; blocks: {len({p.part_id for p in done})}; '
              f'instances: {sum(p.quantity for p in done)}; errors: {len(issues)}')
        if done:
            print(f'CAD: {out}')
        for p in done:
            print(f'  ID{p.part_id} -> layer {p.layer_name}')
            if p.warning: print(f'ID{p.part_id}: {p.warning}')
        for issue in issues:
            print(f'ERROR {issue.table}, row {issue.row}: {issue.reason}')
    else:
        print('Batch processing:')
        results = batch_generate(
            args.folder, cfg, args.output_dir, not args.no_recursive, args.format,
            progress=lambda item: print(f'[{item.status}] {item.source.name}: '
                                        f'{item.blocks} blocks, {item.instances} instances'
                                        + (f' -> {item.destination}' if item.status == 'CREATED' else '')
                                        + (f' | {"; ".join(item.issues)}' if item.issues else '')
                        + (f' | CHECK SP: {"; ".join(item.notes)}' if item.notes else '')))
        from collections import Counter
        print('Summary:', dict(Counter(r.status for r in results)))


if __name__ == '__main__':
    main()
