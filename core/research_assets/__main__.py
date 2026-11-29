"""CLI for research asset discovery, not a strategy execution endpoint."""
import argparse
import json
from pathlib import Path
import sys

from .catalog import build_catalog, save_catalog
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
    args=parser.parse_args()
    try:
        if args.command=='index':
            catalog=build_catalog(args.root)
            path=save_catalog(args.root,catalog)
            result=dict(catalog_id=catalog['catalog_id'],path=str(path),**catalog['summary'])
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
