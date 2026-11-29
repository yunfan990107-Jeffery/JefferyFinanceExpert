"""Publish validated recommendations and update curves without a model."""
import argparse
import json
import sys
from pathlib import Path

from core.daily_picks.models import DailyReport
from core.daily_picks.store import DEFAULT_DB, ROOT, PickStore


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',type=Path,default=DEFAULT_DB)
    commands = parser.add_subparsers(dest='command',required=True)
    commands.add_parser('schema',help='print the publication JSON schema')
    publish = commands.add_parser('publish',help='validate a report and append an immutable publication')
    publish.add_argument('file',type=Path)
    commands.add_parser('refresh',help='incrementally sync quotes for all previously recommended codes')
    commands.add_parser('status',help='print publication and tracking readiness')
    args = parser.parse_args(argv)
    try:
        if args.command == 'schema':
            result = DailyReport.model_json_schema()
        else:
            store = PickStore(args.db)
            if args.command == 'publish':
                report = DailyReport.model_validate_json(args.file.read_text(encoding='utf-8-sig'))
                saved = store.publish(report)
                result = dict(id=saved['id'], revision=saved['revision'], published_at=saved['published_at'],
                              count=len(saved['candidates']), status=saved['status'])
            elif args.command == 'refresh':
                from dotenv import load_dotenv
                from core.daily_picks.market import refresh
                load_dotenv(ROOT/'.env',override=False)
                result = refresh(store)
            else:
                latest = store.latest()
                result = dict(latest=latest['published_at'] if latest else None,sync=store.state())
        print(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
        return 1 if result.get('status') in ('failed','partial') else 0
    except (ValueError,OSError) as error:
        # Pydantic's normal error rendering includes input values; do not echo a whole input file.
        print(json.dumps(dict(status='failed',message=f'{type(error).__name__}：发布输入无效或文件不可读，请核对合同与日期'),
                         ensure_ascii=False),file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
