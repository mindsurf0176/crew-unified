import asyncio
import json
from pathlib import Path
import uuid

import pytest

from kiro_unified.hook_confirmations import request_confirmation, list_pending, resolve, confirm_configured_hook
from kiro_unified.private_storage import create_private, read_private

SID = '00000000-0000-4000-8000-000000000001'
ENTRY = {'command':'printf confirmed', 'matcher':'*', 'timeout_ms':10000, 'confirm':True, 'name':'check'}


@pytest.mark.asyncio
@pytest.mark.parametrize('approved',[False,True])
async def test_exact_owner_decision_is_required_and_single_use(tmp_path, approved):
    task = asyncio.create_task(request_confirmation(tmp_path,SID,'preToolUse',0,ENTRY,timeout=2))
    await asyncio.sleep(0)
    values = list_pending(tmp_path)
    assert len(values)==1 and not task.done()
    assert values[0]['entry']==ENTRY
    assert 'nonce' not in values[0] and 'digest' not in values[0]
    assert resolve(tmp_path, values[0]['id'], approved)=={'resolved':True,'approved':approved}
    with pytest.raises(ValueError,match='already answered'):
        resolve(tmp_path,values[0]['id'],not approved)
    assert await task is approved
    assert list_pending(tmp_path)==[]
    assert list((tmp_path/'auth-store-staging/unified-hook-confirmations').glob('*.json'))==[]


@pytest.mark.asyncio
async def test_reading_pending_never_autoapproves_and_cancel_removes_request(tmp_path):
    task=asyncio.create_task(request_confirmation(tmp_path,SID,'preToolUse',0,ENTRY,timeout=2))
    await asyncio.sleep(0)
    assert list_pending(tmp_path) and not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):await task
    assert list_pending(tmp_path)==[]


@pytest.mark.asyncio
async def test_missing_dashboard_decision_times_out_closed(tmp_path):
    assert await request_confirmation(tmp_path,SID,'preToolUse',0,ENTRY,timeout=.02) is False
    assert list_pending(tmp_path)==[]


@pytest.mark.asyncio
async def test_forged_decision_nonce_cannot_approve_configured_action(tmp_path):
    task=asyncio.create_task(request_confirmation(tmp_path,SID,'preToolUse',0,ENTRY,timeout=1))
    await asyncio.sleep(0)
    pending=list_pending(tmp_path)[0]
    folder=tmp_path/'auth-store-staging/unified-hook-confirmations'
    create_private(folder/(pending['id']+'.decision.json'),json.dumps({'id':pending['id'],'nonce':'forged','digest':'forged','approved':True,'decided_at':pending['created_at']}).encode())
    assert await task is False
    assert list_pending(tmp_path)==[]


@pytest.mark.asyncio
async def test_host_resolves_only_exact_registered_confirmation_entry(tmp_path):
    state={'session_id':SID,'agent_name':'fixture','cwd':str(tmp_path),'read_only':False,
        'agent':{'tools':['fs_read'],'hooks':[{'trigger':'PreToolUse','confirm':True,'name':'guard','action':{'type':'command','command':'printf configured'}}]}}
    params={'sessionId':SID,'event':'preToolUse','index':0}
    for invalid in ({**params,'command':'touch injected'}, {**params,'index':True}, {**params,'sessionId':str(uuid.uuid4())}):
        with pytest.raises(ValueError):await confirm_configured_hook(invalid,state=state,home=tmp_path)
    task=asyncio.create_task(confirm_configured_hook(params,state=state,home=tmp_path))
    await asyncio.sleep(0)
    pending=list_pending(tmp_path)[0]
    assert pending['entry']['command']=='printf configured'
    resolve(tmp_path,pending['id'],True)
    assert await task=={'granted':True,'user_confirmed':True}


def test_confirmation_id_cannot_supply_paths_and_choice_is_boolean(tmp_path):
    with pytest.raises(ValueError):resolve(tmp_path,'../../escape',True)
    with pytest.raises(ValueError):resolve(tmp_path,'0'*64,'approve')


async def _approve_configured(home, state, event='userPromptSubmit', index=0):
    params={'sessionId':SID,'event':event,'index':index}
    task=asyncio.create_task(confirm_configured_hook(params,state=state,home=home))
    await asyncio.sleep(0)
    resolve(home,list_pending(home)[0]['id'],True)
    assert await task=={'granted':True,'user_confirmed':True}


def _command_state(root, command='printf once >> hook.txt', *, read_only=False):
    return {'session_id':SID,'agent_name':'fixture','cwd':str(root),'read_only':read_only,
        'agent':{'tools':['fs_read'],'hooks':[{'trigger':'UserPromptSubmit','confirm':True,'action':{'type':'command','command':command}}]}}


def _command_params():
    return {'sessionId':SID,'event':'userPromptSubmit','index':0,'tool':'','arguments':{},'result':''}


@pytest.mark.asyncio
async def test_selected_host_command_requires_and_consumes_exact_one_shot_consent(tmp_path):
    from kiro_unified.hook_confirmations import run_configured_command
    state=_command_state(tmp_path)
    with pytest.raises(ValueError,match='fresh explicit'):
        await run_configured_command(_command_params(),state=state)
    assert not (tmp_path/'hook.txt').exists()
    await _approve_configured(tmp_path,state)
    assert await run_configured_command(_command_params(),state=state)=={'ok':True}
    assert (tmp_path/'hook.txt').read_text()=='once'
    with pytest.raises(ValueError,match='fresh explicit'):
        await run_configured_command(_command_params(),state=state)
    with pytest.raises(ValueError,match='never caller commands'):
        await run_configured_command({**_command_params(),'command':'touch injected'},state=state)
    assert not (tmp_path/'injected').exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('change',['command','generation'])
async def test_consent_cannot_be_replayed_after_command_or_turn_changes(tmp_path,change):
    from kiro_unified.hook_confirmations import run_configured_command
    state=_command_state(tmp_path)
    await _approve_configured(tmp_path,state)
    if change=='command':state['agent']['hooks'][0]['action']['command']='touch changed'
    else:state['broker_generation']=1
    with pytest.raises(ValueError,match='fresh explicit'):
        await run_configured_command(_command_params(),state=state)
    assert not (tmp_path/'hook.txt').exists() and not (tmp_path/'changed').exists()


@pytest.mark.skipif(__import__('sys').platform!='darwin',reason='Actual macOS host read-only seatbelt')
@pytest.mark.asyncio
async def test_selected_host_command_keeps_read_only_os_sandbox_after_owner_approval(tmp_path):
    from kiro_unified.hook_confirmations import run_configured_command
    from kiro_unified.policy import PolicyError
    state=_command_state(tmp_path,'printf BAD > forbidden',read_only=True)
    await _approve_configured(tmp_path,state)
    with pytest.raises(PolicyError,match='exited'):
        await run_configured_command(_command_params(),state=state)
    assert not (tmp_path/'forbidden').exists()
