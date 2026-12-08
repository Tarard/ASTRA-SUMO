"""Installed CLI and session lifecycle checks that do not depend on a live GUI."""

import json

import pytest

from astra_sumo import cli, mcp_contract_tools as contracts
from astra_sumo.core.environment import collect_environment_report


@pytest.mark.parametrize('operation', ['open','observe','act'])
def test_blocked_netedit_operation_has_a_failure_summary(monkeypatch, operation):
    monkeypatch.setattr(contracts, 'sumo_netedit_session', lambda **k: {'status':'blocked','operation':operation,'reason':'No usable session.'})
    arguments = {'open':['source.net.xml','candidate.net.xml','out','0'*64],
                 'observe':['session'], 'act':['session','recompute','0'*64]}
    result = getattr(contracts, 'astra_netedit_'+operation)(*arguments[operation])
    assert result.status=='blocked'
    assert 'blocked' in result.summary.lower()


def test_failed_native_versions_cannot_pass_preflight():
    report = collect_environment_report(which_func=lambda name: name, package_finder=lambda name: object(),
        version_runner=lambda *a: {'status':'fail','returncode':1})
    assert report.status=='blocked'


def test_missing_netconvert_cannot_pass_preflight():
    report = collect_environment_report(which_func=lambda name: None if name=='netconvert' else name,
        package_finder=lambda name: object(), version_runner=lambda *a: {'status':'pass','returncode':0})
    assert report.status=='blocked'
    assert 'netconvert binary not found' in report.warnings


@pytest.mark.parametrize('observed_status', ['pass','blocked'])
def test_one_shot_netedit_review_closes_in_the_same_process(monkeypatch, tmp_path, capsys, observed_status):
    calls = []
    def opened(*args, **kwargs):
        calls.append('open')
        return contracts.AstraToolResult(status='pass',summary='Opened.',payload={'session_id':'owned'})
    def observed(*args, **kwargs):
        calls.append('observe')
        return contracts.AstraToolResult(status=observed_status,summary='Observation result.')
    def closed(*args, **kwargs):
        calls.append('close')
        assert args[0]=='owned' and kwargs['mode']=='abort'
        return contracts.AstraToolResult(status='pass',summary='Closed.')
    monkeypatch.setattr(cli,'astra_netedit_open',opened)
    monkeypatch.setattr(cli,'astra_netedit_observe',observed)
    monkeypatch.setattr(cli,'astra_netedit_close',closed)
    code = cli.main(['netedit','review','source.net.xml',str(tmp_path/'out'),'0'*64,'--json'])
    assert calls==['open','observe','close']
    assert code==(0 if observed_status=='pass' else 3)
    assert json.loads(capsys.readouterr().out)['status']==observed_status


def test_separate_cli_open_is_rejected_before_launch(monkeypatch, tmp_path, capsys):
    calls = []
    monkeypatch.setattr(cli,'astra_netedit_open',lambda *a,**k: calls.append(a) or contracts.AstraToolResult(status='pass',summary='Opened.'))
    code = cli.main(['netedit','open','source.net.xml','candidate.net.xml',str(tmp_path),'0'*64,'--json'])
    assert not calls
    assert code==3
    assert 'persistent' in json.loads(capsys.readouterr().out)['error'].lower()
