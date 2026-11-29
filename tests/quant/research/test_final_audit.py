def test_data_audit_has_explicit_unresolved_limits_not_blanket_pass():
    from core.quant.research.strategy_one_final_audit import LIMITATIONS
    assert {'financial_vintages','historical_st','opening_capacity','tax_schedule',
            'selection_bias','benchmark_dividends','forward_data'} <= set(LIMITATIONS)
    assert all(x['status']=='unresolved' and x['impact'] for x in LIMITATIONS.values())


def test_repaired_audit_resolves_only_frozen_accounts_in_requested_directory(tmp_path):
    from core.quant.research.strategy_one_final_audit import audit_paths
    paths=audit_paths(tmp_path)
    assert len(paths)==8
    assert paths['D23_slip10']==tmp_path/'D23_slip10'
    assert all(x.parent==tmp_path for x in paths.values())
