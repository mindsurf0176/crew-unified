import json
from pathlib import Path
import pytest

from kiro_unified.mcp_registry import agent_spec_masks, global_registry_source, registry_masks
from kiro_unified.policy import Policy, PolicyError, spec_from_dict


def test_global_registry_reuse_changes_only_reader_not_private_write_home(tmp_path, monkeypatch):
    private = tmp_path/'private/kiro/settings/mcp.json'
    source = tmp_path/'operator/.kiro/settings/mcp.json'
    for path,name in ((private,'private'),(source,'source')):
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'mcpServers':{name:{'command':'unused'}}}))
    before=source.read_bytes()
    monkeypatch.delenv('KIRO_UNIFIED_GLOBAL_KIRO_HOME',raising=False)
    assert global_registry_source(private)==private
    monkeypatch.setenv('KIRO_UNIFIED_GLOBAL_KIRO_HOME',str(source.parent.parent))
    assert global_registry_source(private)==source
    assert set(json.loads(global_registry_source(private).read_text())['mcpServers'])=={'source'}
    assert private.read_text().find('private')>=0 and source.read_bytes()==before


def test_all_registry_locations_are_credential_masks_and_policy_sensitive(tmp_path,monkeypatch):
    home=tmp_path/'operator';private=tmp_path/'crew/kiro';custom=tmp_path/'custom-sources'
    monkeypatch.setenv('KIRO_HOME',str(private))
    monkeypatch.setenv('KIRO_UNIFIED_GLOBAL_KIRO_HOME',str(custom))
    paths=[root/'settings/mcp.json' for root in (home/'.kiro',private,custom)]
    for path in paths:
        path.parent.mkdir(parents=True)
        path.write_text('DO-NOT-EXPOSE')
    masks=registry_masks(home=home)
    assert all(path.resolve() in masks for path in paths)
    spec=spec_from_dict({'tools':['fs_read','fs_write','glob','grep']},name='fixture',cwd=str(tmp_path),home=str(home))
    policy=Policy(spec,str(tmp_path))
    for path in paths:
        for tool in ('fs_read','fs_write'):
            with pytest.raises(PolicyError,match='Credential'):
                policy.check(tool,{'path':str(path)})
        spec=spec_from_dict({'resources':['file://'+str(path)]},name='fixture',cwd=str(tmp_path),home=str(home))
        with pytest.raises(PolicyError,match='protected'):
            Policy(spec,str(tmp_path)).resources_text()


@pytest.mark.parametrize('bad',['relative/path','/'])
def test_unsafe_global_reader_root_is_refused(tmp_path,monkeypatch,bad):
    monkeypatch.setenv('KIRO_UNIFIED_GLOBAL_KIRO_HOME',bad)
    with pytest.raises(ValueError):global_registry_source(tmp_path/'settings/mcp.json')


def test_registry_symlink_source_and_real_file_are_both_fenced(tmp_path,monkeypatch):
    source=tmp_path/'custom';outside=tmp_path/'private-secret.json'
    outside.write_text('private')
    (source/'settings').mkdir(parents=True)
    (source/'settings/mcp.json').symlink_to(outside)
    monkeypatch.setenv('KIRO_UNIFIED_GLOBAL_KIRO_HOME',str(source))
    masks=registry_masks(home=tmp_path/'operator')
    assert outside in masks and source/'settings/mcp.json' in masks


def test_generated_mcp_copies_are_hidden_for_normal_and_crewmate_agents(tmp_path, monkeypatch):
    home=tmp_path/'operator';crew=tmp_path/'crew';private=crew/'kiro';custom=tmp_path/'global-source'
    monkeypatch.setenv('KIRO_HOME',str(private))
    monkeypatch.setenv('KIROCREW_HOME',str(crew))
    monkeypatch.setenv('KIRO_UNIFIED_GLOBAL_KIRO_HOME',str(custom))
    copies=[root/folder/'synthetic.json' for root in (home/'.kiro',private,custom)
            for folder in ('agents','mates/agents')]
    for path in copies:
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'mcpServers':{'fixture':{'env':{'TOKEN':'SYNTHETIC-ONLY'}}}}))
    masks=agent_spec_masks(home=home)
    assert all(path.parent in masks for path in copies)
    spec=spec_from_dict({'tools':['fs_read','fs_write','glob','grep']},name='fixture',cwd=str(tmp_path),home=str(home))
    policy=Policy(spec,str(tmp_path))
    for path in copies:
        for tool in ('fs_read','fs_write'):
            with pytest.raises(PolicyError,match='Credential'):
                policy.check(tool,{'path':str(path)})
        assert not policy.visible_path(str(path))
        resource=spec_from_dict({'resources':['file://'+str(path)]},name='fixture',cwd=str(tmp_path),home=str(home))
        with pytest.raises(PolicyError,match='protected'):
            Policy(resource,str(tmp_path)).resources_text()


def test_generated_agent_external_symlink_target_is_fenced(tmp_path, monkeypatch):
    home=tmp_path/'operator';private=tmp_path/'crew/kiro';outside=tmp_path/'linked-source.json'
    outside.write_text('synthetic')
    directory=private/'agents';directory.mkdir(parents=True)
    (directory/'linked.json').symlink_to(outside)
    monkeypatch.setenv('KIRO_HOME',str(private))
    assert outside in agent_spec_masks(home=home)
    spec=spec_from_dict({'tools':['fs_read']},name='fixture',cwd=str(tmp_path),home=str(home))
    with pytest.raises(PolicyError,match='Credential'):
        Policy(spec,str(tmp_path)).check('fs_read',{'path':str(outside)})
