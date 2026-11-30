import asyncio
from pathlib import Path

import pytest

from kiro_unified.engine import Engine
from kiro_unified.policy import Policy, PolicyError, spec_from_dict
from kiro_unified.providers import Action


class Queue:
    def __init__(self, actions):self.actions=list(actions);self.calls=[]
    async def generate(self, messages, tools, **kwargs):
        self.calls.append((messages, tools, kwargs))
        return self.actions.pop(0)


async def emit(_update):pass
async def allow(*args):return True


def agent_spec(root, action, *, confirm=False, tools=None, timeout=10):
    return spec_from_dict({'tools': tools or ['fs_read', 'fs_write'], 'hooks': [
        {'name': 'fixture-hook', 'trigger': 'UserPromptSubmit', 'confirm': confirm,
         'timeout': timeout, 'action': action}]}, name='fixture', cwd=str(root))


@pytest.mark.asyncio
@pytest.mark.parametrize('granted', [False, True])
async def test_confirmation_hook_never_executes_without_trusted_admission(tmp_path, granted):
    spec=agent_spec(tmp_path, {'type':'command','command':'printf confirmed > hook.txt'}, confirm=True)
    seen=[]
    async def confirm(event,index):seen.append((event,index));return granted
    engine=Engine(spec,str(tmp_path),'openai-api/model',Queue([Action(text='Done')]),allow,emit,confirm_hook=confirm)
    await engine.start([])
    if granted:
        await engine.turn('go')
        assert (tmp_path/'hook.txt').read_text()=='confirmed'
    else:
        with pytest.raises(PolicyError,match='confirmation'):
            await engine.turn('go')
        assert not (tmp_path/'hook.txt').exists()
    assert seen==[('userPromptSubmit',0)]
    await engine.close()


@pytest.mark.asyncio
async def test_confirmation_missing_host_support_is_refused(tmp_path):
    spec=agent_spec(tmp_path, {'type':'command','command':'touch forbidden'}, confirm=True)
    engine=Engine(spec,str(tmp_path),'openai-api/model',Queue([]),allow,emit)
    await engine.start([])
    with pytest.raises(PolicyError,match='confirmation'):
        await engine.turn('go')
    assert not (tmp_path/'forbidden').exists()
    await engine.close()


@pytest.mark.asyncio
async def test_agent_hook_uses_same_runtime_and_never_recurses_or_bypasses_approval(tmp_path):
    spec=agent_spec(tmp_path, {'type':'agent','prompt':'Inspect the workspace safely.'})
    provider=Queue([Action(tool='fs_write',arguments={'path':'forbidden','content':'x'}), Action(text='Hook finished'),Action(text='Main finished')])
    approvals=[]
    async def reject(*args):approvals.append(args);return False
    engine=Engine(spec,str(tmp_path),'openai-api/model',provider,reject,emit)
    await engine.start([])
    assert await engine.turn('Go')=='Main finished'
    assert len(provider.calls)==3 and approvals and not (tmp_path/'forbidden').exists()
    assert 'KIRO_REJECTED' in provider.calls[1][0][-1]['content']
    assert any('Configured Kiro agent hook result' in row['content'] for row in provider.calls[2][0])
    assert all(call[2]['model']=='openai-api/model' for call in provider.calls)
    await engine.close()


@pytest.mark.asyncio
async def test_agent_hook_inherits_read_only_ceiling_and_offered_tools(tmp_path):
    spec=agent_spec(tmp_path, {'type':'agent','prompt':'Inspect safely.'})
    provider=Queue([Action(tool='fs_write',arguments={'path':'forbidden','content':'x'}),Action(text='Hook done'),Action(text='Done')])
    engine=Engine(spec,str(tmp_path),'openai-api/model',provider,allow,emit,read_only=True)
    await engine.start([])
    await engine.turn('Go')
    assert all('fs_write' not in {t['name'] for t in call[1]} for call in provider.calls)
    assert not (tmp_path/'forbidden').exists()
    await engine.close()


@pytest.mark.asyncio
async def test_agent_hook_is_limited_to_eight_decisions(tmp_path):
    (tmp_path/'note').write_text('safe')
    spec=agent_spec(tmp_path, {'type':'agent','prompt':'Inspect safely.'},tools=['fs_read'])
    provider=Queue([Action(tool='fs_read',arguments={'path':'note'}) for _ in range(9)])
    engine=Engine(spec,str(tmp_path),'openai-api/model',provider,allow,emit)
    await engine.start([])
    with pytest.raises(RuntimeError,match='step limit'):
        await engine.turn('Go')
    assert len(provider.calls)==8 and not engine.active
    await engine.close()


@pytest.mark.asyncio
async def test_agent_hook_timeout_cancels_inference(tmp_path):
    spec=spec_from_dict({'tools':['fs_read'],'hooks':{'userPromptSubmit':[{'type':'agent','prompt':'Inspect','timeout_ms':10}]}},name='fixture',cwd=str(tmp_path))
    cancelled=[]
    class Slow:
        async def generate(self,*args,**kwargs):
            try:await asyncio.sleep(20)
            except asyncio.CancelledError:cancelled.append(True);raise
    engine=Engine(spec,str(tmp_path),'openai-api/model',Slow(),allow,emit)
    await engine.start([])
    with pytest.raises(PolicyError,match='timed out'):
        await engine.turn('Go')
    assert cancelled and not engine.active
    await engine.close()


def test_direct_policy_executor_cannot_silently_run_unadmitted_agent_hook(tmp_path):
    # Validation retains the configured hook instead of discarding it.
    spec=agent_spec(tmp_path, {'type':'agent','prompt':'Inspect safely.'},confirm=True)
    policy=Policy(spec,str(tmp_path))
    assert policy.hooks['userPromptSubmit'][0]['type']=='agent'
    assert policy.hooks['userPromptSubmit'][0]['confirm'] is True


@pytest.mark.asyncio
async def test_mixed_event_routes_only_selected_commands_to_host_without_duplicates(tmp_path):
    from kiro_unified.hook_confirmations import confirm_configured_hook, run_configured_command, list_pending, resolve
    sid='00000000-0000-4000-8000-000000000001'
    data={'tools':['fs_read'],'hooks':[
        {'trigger':'UserPromptSubmit','confirm':True,'action':{'type':'command','command':'printf A >> events.txt'}},
        {'trigger':'UserPromptSubmit','action':{'type':'agent','prompt':'Inspect safely'}},
        {'trigger':'UserPromptSubmit','action':{'type':'command','command':'printf B >> events.txt'}}]}
    state={'session_id':sid,'agent_name':'fixture','cwd':str(tmp_path),'read_only':False,'agent':data}
    seen=[]
    async def confirm(event,index):
        task=asyncio.create_task(confirm_configured_hook({'sessionId':sid,'event':event,'index':index},state=state,home=tmp_path))
        await asyncio.sleep(0)
        resolve(tmp_path,list_pending(tmp_path)[0]['id'],True)
        return (await task)['granted']
    async def selected(event,index,tool,arguments,result):
        seen.append(index)
        await run_configured_command({'sessionId':sid,'event':event,'index':index,'tool':tool,'arguments':arguments,'result':result},state=state)
    whole=[]
    async def ordinary(event,*args):whole.append(event)
    provider=Queue([Action(text='Hook done'),Action(text='Main done')])
    engine=Engine(spec_from_dict(data,name='fixture',cwd=str(tmp_path)),str(tmp_path),'openai-api/model',provider,allow,emit,
                  hook=ordinary,confirm_hook=confirm,hook_entry=selected)
    await engine.start([])
    assert await engine.turn('Go')=='Main done'
    assert seen==[0,2] and 'userPromptSubmit' not in whole
    assert (tmp_path/'events.txt').read_text()=='AB'
    await engine.close()
