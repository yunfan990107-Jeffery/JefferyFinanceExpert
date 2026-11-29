import json

from core.daily_picks.cli import main
from core.daily_picks.models import DailyReport
from core.daily_picks.store import PickStore
from .test_ledger import sample, NOW


def test_schema_needs_no_database_and_describes_full_report(tmp_path,capsys):
    db = tmp_path/'not-created.sqlite'
    assert main(['--db',str(db),'schema']) == 0
    schema = json.loads(capsys.readouterr().out)
    assert 'candidates' in schema['properties']
    assert not db.exists()


def test_malformed_publication_does_not_create_recommendations(tmp_path,capsys):
    path = tmp_path/'report.json'
    path.write_text('{"schema_version":1,"secret":"must-not-echo"}',encoding='utf-8')
    db = tmp_path/'picks.sqlite'
    assert main(['--db',str(db),'publish',str(path)]) == 1
    assert 'must-not-echo' not in capsys.readouterr().err
    assert PickStore(db).latest() is None


def test_history_pagination_never_hides_original_versions(tmp_path):
    store = PickStore(tmp_path/'picks.sqlite')
    first = store.publish(DailyReport.model_validate(sample()),now=NOW)
    store.publish(DailyReport.model_validate(sample(market_summary='修订')),now=NOW)
    assert store.history(1,1)[0]['id'] == first['id']
