import sys
from types import SimpleNamespace
from kiro_unified.cli import main


def test_dashboard_cli_delegates_options_without_starting_a_server(monkeypatch):
    seen = []
    monkeypatch.setitem(sys.modules, 'kiro_unified.dashboard', SimpleNamespace(main=lambda args: seen.append(args) or 0))
    assert main(['dashboard', '--port', '17840', '--no-open']) == 0
    assert seen == [['--port', '17840', '--no-open']]


def test_busy_dashboard_port_has_an_actionable_error(monkeypatch, capsys):
    import errno
    import pytest
    from kiro_unified import dashboard
    def busy(*args, **kwargs):
        raise OSError(errno.EADDRINUSE, 'synthetic port conflict')
    monkeypatch.setattr(dashboard, 'create_server', busy)
    with pytest.raises(SystemExit) as result:
        dashboard.main(['--port', '17840', '--no-open'])
    assert result.value.code == 1
    assert 'choose another --port' in capsys.readouterr().err
