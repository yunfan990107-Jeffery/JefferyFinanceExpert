"""CLI for research asset discovery, not a strategy execution endpoint."""
import argparse
import json
from pathlib import Path
import sys

from .catalog import build_catalog, save_catalog
from .maintenance import capacity, compact_d7
from .reader import AssetCatalog


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[2])
    commands=parser.add_subparsers(dest='command',required=True)
    commands.add_parser('index')
    listing=commands.add_parser('list')
    listing.add_argument('--kind')
    inspect=commands.add_parser('inspect')
    inspect.add_argument('asset_id')
    commands.add_parser('capacity',help='按文件身份统计两个研究缓存目录的用量')
    compact=commands.add_parser('compact-d7',help='核验已审计的 D7 重复文件')
    compact.add_argument('--apply',action='store_true',help='在原路径建立经过核验的同卷硬链接')
    args=parser.parse_args()
    try:
        if args.command=='index':
            catalog=build_catalog(args.root)
            path=save_catalog(args.root,catalog)
            result=dict(catalog_id=catalog['catalog_id'],path=str(path),**catalog['summary'])
        elif args.command=='capacity':
            result=capacity(args.root)
        elif args.command=='compact-d7':
            result=compact_d7(args.root,apply=args.apply)
        else:
            reader=AssetCatalog(args.root)
            result={'assets':reader.list(kind=args.kind)} if args.command=='list' else reader.inspect(args.asset_id)
        print(json.dumps(result,ensure_ascii=True,indent=2))
        return 0
    except (KeyError,ValueError,OSError) as exc:
        print(json.dumps({'error':str(exc)},ensure_ascii=True),file=sys.stderr)
        return 2


if __name__=='__main__':
    raise SystemExit(main())
