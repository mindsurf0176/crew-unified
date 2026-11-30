"""Typed Codex decisions preserve strings and retain the common validation gate."""
import json
from pathlib import Path
from copy import deepcopy
from types import SimpleNamespace

import pytest

from kiro_unified import providers as p
from kiro_unified.login_decision import encode_arguments,decode_arguments

TOOLS=[{'name':'read','description':'Synthetic file reader','inputSchema':{'type':'object','properties':{'path':{'type':'string'}},'required':['path'],'additionalProperties':False}}]
WIRE={'text':'Reading','tool':'read','arguments_tree':[{'key':'path','value':'fixture.txt'}]}


def test_typed_history_normalizes_canonical_actions_and_keeps_original_literal_strings():
    path='C:\\new\\temp\\file "한글"\nsecond line'
    action={'text':'Reading','tool':'read','arguments':{'path':path}}
    messages=[{'role':'assistant','content':json.dumps(action)}];before=deepcopy(messages)
    prompt=json.loads(p._login_prompt(messages,TOOLS,'/synthetic',structured=True))
    prior=json.loads(prompt['messages'][0]['content'])
    assert prompt['schema']==p.CODEX_DECISION_SCHEMA
    assert decode_arguments(prior['arguments_tree'])==action['arguments']
    assert 'arguments_json' not in prior and messages==before
    assert p._login_action(prior,TOOLS,structured=True).arguments==action['arguments']


@pytest.mark.parametrize('value',[
    [],{'text':'x','tool':None,'arguments_json':'{}'},
    {**WIRE,'extra':'not allowed'},
    {**WIRE,'arguments_tree':[{'key':'path','value':'a'},{'key':'path','value':'b'}]},
    {**WIRE,'arguments_tree':[{'key':'path','value':{'raw':'not a typed object'}}]},
])
def test_malformed_typed_wire_is_rejected_without_repair(value):
    with pytest.raises(p.LoginDecisionError):p._login_action(value,TOOLS,structured=True)


@pytest.mark.parametrize('value',[
    {**WIRE,'tool':'undeclared'},
    {**WIRE,'arguments_tree':[{'key':'path','value':1}]},
    {**WIRE,'tool':None},
])
def test_valid_wire_cannot_bypass_tool_identity_arguments_or_text_only_rules(value):
    with pytest.raises(p.ProviderError) as error:p._login_action(value,TOOLS,structured=True)
    assert not isinstance(error.value,p.LoginDecisionError)


@pytest.mark.asyncio
async def test_codex_sends_typed_schema_and_keeps_inference_only_flags(monkeypatch,tmp_path):
    binary=tmp_path/'codex-inference';binary.touch()
    monkeypatch.setenv('KIRO_CODEX_INFERENCE_BIN',str(binary))
    monkeypatch.setenv('KIRO_UNIFIED_SCRATCH',str(tmp_path))
    if hasattr(p,'_codex_binary'):monkeypatch.setattr(p,'_codex_binary',lambda:str(binary))
    calls=[]
    async def run(argv,*,prompt='',env,cwd):
        if '--help' in argv:return '--kiro-inference-only'
        calls.append(argv)
        assert '--kiro-inference-only' in argv and env['KIRO_CODEX_INFERENCE_ONLY']=='1'
        assert json.loads(Path(argv[argv.index('--output-schema')+1]).read_text())==p.CODEX_DECISION_SCHEMA
        assert json.loads(prompt)['schema']==p.CODEX_DECISION_SCHEMA
        Path(argv[argv.index('--output-last-message')+1]).write_text(json.dumps(WIRE))
        return json.dumps({'type':'turn.completed'})
    monkeypatch.setattr(p,'_run_cli',run)
    action=await p.LoginProvider('codex-login').generate([{'role':'user','content':'Synthetic'}],TOOLS,model='auto',cwd=str(tmp_path))
    assert action.tool=='read' and action.arguments=={'path':'fixture.txt'} and len(calls)==1


@pytest.mark.asyncio
@pytest.mark.parametrize('value,expected_calls',[(None,2),({**WIRE,'tool':'undeclared'},1),({**WIRE,'arguments_tree':[{'key':'path','value':1}]},1)])
async def test_only_malformed_serialization_gets_one_bounded_retry(monkeypatch,value,expected_calls):
    calls=[]
    async def generate(self,messages,tools,**kwargs):
        calls.append(messages)
        return p._login_action(value,tools,structured=True)
    monkeypatch.setattr(p.LoginProvider,'_generate',generate)
    with pytest.raises(p.ProviderError):await p.LoginProvider('codex-login').generate([{'role':'user','content':'Synthetic'}],TOOLS,model='auto',cwd='/synthetic')
    assert len(calls)==expected_calls
    if len(calls)==2:assert 'arguments_tree' in calls[1][-1]['content']
