"""Native subagent compatibility through the same authorized Core MCP broker."""
import pytest

from kiro_unified.policy import PolicyError
from test_engine import agent, make_engine


MODEL='antigravity-oauth/gemini-3.8-flash-low'


class SpawnMcp:
    supports_pins=True
    def __init__(self,entry,cwd):self.calls=[]
    async def start(self):pass
    async def tools(self):
        properties={'agents':{'type':'array','items':{'type':'object','properties':{'agent_or_mode':{'type':'string'},'prompt':{'type':'string'}},'required':['prompt'],'additionalProperties':False}},'cwd':{'type':'string'}}
        if self.supports_pins:
            properties.update({'backend':{'type':'string'},'model':{'type':'string'},'reasoning_effort':{'type':'string'},'max_turns':{'type':'integer'}})
        return [{'name':'spawn_sub_agents','inputSchema':{'type':'object','properties':properties,'required':['agents'],'additionalProperties':False}}]
    async def request(self,method,params):self.calls.append((method,params));return {'content':[{'type':'text','text':'SYNTHETIC-CHILD-COMPLETE'}]}
    async def close(self):pass


async def setup(tmp_path,monkeypatch,*,read_only=False,allowed_agents=('reviewer',),mount=True,spec_tools=None,client=SpawnMcp):
    monkeypatch.setattr('kiro_unified.engine.McpClient',client)
    spec=agent(tools=spec_tools or ['use_subagent','@kirocrew-core'],tools_settings={'use_subagent':{'availableAgents':list(allowed_agents)}})
    runtime,approvals,events=make_engine(tmp_path,spec=spec,read_only=read_only)
    runtime.model=MODEL;runtime.max_steps=8
    await runtime.start([{'name':'kirocrew-core'}] if mount else [])
    return runtime,approvals,events


@pytest.mark.asyncio
async def test_native_subagent_keeps_gemini_pins_cwd_budget_and_both_approvals(tmp_path,monkeypatch):
    runtime,approvals,_=await setup(tmp_path,monkeypatch)
    result=await runtime.execute('use_subagent',{'agent':'reviewer','task':'Review synthetic work','max_turns':64})
    assert 'SYNTHETIC-CHILD-COMPLETE' in result
    assert [row[0] for row in approvals]==['use_subagent','@kirocrew-core/spawn_sub_agents']
    assert runtime.clients[0].calls==[('tools/call',{'name':'spawn_sub_agents','arguments':{
        'agents':[{'agent_or_mode':'reviewer','prompt':'Review synthetic work'}],
        'cwd':str(tmp_path.resolve()),'backend':'unified','model':MODEL,'reasoning_effort':'','max_turns':8}})]
    await runtime.close()


@pytest.mark.asyncio
async def test_disallowed_agent_refused_before_any_approval_or_spawn(tmp_path,monkeypatch):
    runtime,approvals,_=await setup(tmp_path,monkeypatch)
    with pytest.raises(PolicyError,match='availableAgents'):
        await runtime.execute('use_subagent',{'agent':'unauthorized','task':'Synthetic'})
    assert not approvals and not runtime.clients[0].calls


@pytest.mark.asyncio
@pytest.mark.parametrize('reject_at',[1,2])
async def test_each_approval_boundary_can_stop_child(tmp_path,monkeypatch,reject_at):
    runtime,_,_=await setup(tmp_path,monkeypatch)
    decisions=[]
    async def approve(tool,args,call_id):
        decisions.append(tool.policy_name);return len(decisions)!=reject_at
    runtime.approve=approve
    with pytest.raises(PermissionError):
        await runtime.execute('use_subagent',{'agent':'reviewer','task':'Synthetic'})
    assert len(decisions)==reject_at and not runtime.clients[0].calls


@pytest.mark.asyncio
async def test_unmounted_old_schema_ungranted_and_readonly_never_offer_bridge(tmp_path,monkeypatch):
    class OldSpawnMcp(SpawnMcp):supports_pins=False
    for options in ({'mount':False},{'client':OldSpawnMcp},{'read_only':True},{'spec_tools':['use_subagent']}):
        runtime,approvals,_=await setup(tmp_path,monkeypatch,**options)
        assert 'use_subagent' not in runtime.tools
        with pytest.raises(PolicyError):
            await runtime.execute('use_subagent',{'agent':'reviewer','task':'Synthetic'})
        assert not approvals and not any(client.calls for client in runtime.clients)
        await runtime.close()
    runtime,_,_=await setup(tmp_path,monkeypatch,client=OldSpawnMcp)
    with pytest.raises(PolicyError,match='explicit model/backend pins'):
        runtime.subagent_target()


@pytest.mark.asyncio
async def test_inner_mcp_policy_is_rechecked_after_native_approval(tmp_path,monkeypatch):
    runtime,_,_=await setup(tmp_path,monkeypatch)
    approved=[]
    async def approve(tool,args,call_id):
        approved.append(tool.policy_name)
        runtime.spec.excluded_tools.append('@kirocrew-core/spawn_sub_agents')
        return True
    runtime.approve=approve
    with pytest.raises(PolicyError):
        await runtime.execute('use_subagent',{'agent':'reviewer','task':'Synthetic'})
    assert approved==['use_subagent'] and not runtime.clients[0].calls
