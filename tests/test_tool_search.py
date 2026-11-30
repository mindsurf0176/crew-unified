"""Authorized registry search; no deferred grants or transport-owned execution."""
import json
import sys

import pytest
from jsonschema import ValidationError

from kiro_unified.engine import OUTPUT_LIMIT
from kiro_unified.policy import PolicyError
from test_engine import agent, make_engine


class CatalogMcp:
    def __init__(self,entry,cwd):self.entry=entry;self.calls=[];self.closed=False
    async def start(self):pass
    async def tools(self):return [
        {'name':'search','description':'Search synthetic records','annotations':{'readOnlyHint':True},'inputSchema':{'type':'object','properties':{'query':{'type':'string'}},'required':['query'],'additionalProperties':False}},
        {'name':'write','description':'Mutate records','inputSchema':{'type':'object','properties':{}}}]
    async def request(self,method,args):self.calls.append((method,args));return {'content':[{'type':'text','text':'SYNTHETIC-MATCH'}]}
    async def close(self):self.closed=True


@pytest.mark.asyncio
async def test_exact_id_returns_real_name_schema_without_executing(tmp_path,monkeypatch):
    monkeypatch.setattr('kiro_unified.engine.McpClient',CatalogMcp)
    runtime,approvals,_=make_engine(tmp_path,spec=agent(tools=['tool_search','@records']))
    await runtime.start([{'name':'records'}])
    result=json.loads(await runtime.execute('tool_search',{'tool_id':'records::search'}))
    match=result['tools'][0]
    assert match['name'] in runtime.tools and match['inputSchema']['required']==['query']
    assert match['tool_id']=='records::search' and result['truncated'] is False
    assert not runtime.clients[0].calls
    assert [row[0] for row in approvals]==['tool_search']
    assert 'SYNTHETIC-MATCH' in await runtime.execute(match['name'],{'query':'fixture'})
    assert approvals[-1][0]=='@records/search'
    await runtime.close()


@pytest.mark.asyncio
async def test_denied_disabled_and_unmounted_tools_are_never_discovered(tmp_path,monkeypatch):
    monkeypatch.setattr('kiro_unified.engine.McpClient',CatalogMcp)
    spec=agent(tools=['tool_search','@records'],mcp_servers={'records':{'disabledTools':['write']}})
    runtime,_,_=make_engine(tmp_path,spec=spec)
    await runtime.start([{'name':'records'},{'name':'unmounted'}])
    assert len(runtime.clients)==1
    for identity in ('records::write','unmounted::search','search'):
        assert json.loads(await runtime.execute('tool_search',{'tool_id':identity}))['tools']==[]
    runtime.spec.excluded_tools.append('@records/search')
    assert json.loads(await runtime.execute('tool_search',{'tool_id':'records::search'}))['tools']==[]
    assert not runtime.clients[0].calls
    await runtime.close()


@pytest.mark.asyncio
async def test_ambiguous_keyword_results_keep_stable_identities_and_never_grant(tmp_path,monkeypatch):
    monkeypatch.setattr('kiro_unified.engine.McpClient',CatalogMcp)
    runtime,_,_=make_engine(tmp_path,spec=agent(tools=['tool_search','@first','@second']))
    await runtime.start([{'name':'second'},{'name':'first'}])
    before=set(runtime.tools)
    matches=json.loads(await runtime.execute('tool_search',{'query':'synthetic records'}))['tools']
    assert [row['tool_id'] for row in matches]==['first::search','second::search']
    assert matches[0]['name']!=matches[1]['name']
    assert not any(client.calls for client in runtime.clients) and set(runtime.tools)==before
    exact=json.loads(await runtime.execute('tool_search',{'tool_id':'second::search'}))
    assert [row['tool_id'] for row in exact['tools']]==['second::search']
    await runtime.close()


@pytest.mark.asyncio
async def test_readonly_filter_and_explicit_search_grant(tmp_path,monkeypatch):
    monkeypatch.setattr('kiro_unified.engine.McpClient',CatalogMcp)
    runtime,_,_=make_engine(tmp_path,spec=agent(tools=['tool_search','@records']),read_only=True)
    await runtime.start([{'name':'records'}])
    assert json.loads(await runtime.execute('tool_search',{'tool_id':'records::write'}))['tools']==[]
    assert json.loads(await runtime.execute('tool_search',{'query':'records','limit':1}))['tools'][0]['tool_id']=='records::search'
    await runtime.close()
    ungranted,approvals,_=make_engine(tmp_path,spec=agent(tools=['fs_read']))
    await ungranted.start([])
    with pytest.raises(PolicyError,match='not available'):
        await ungranted.execute('tool_search',{'query':'read'})
    assert not approvals


@pytest.mark.asyncio
async def test_search_approval_rejection_never_returns_catalog(tmp_path):
    runtime,approvals,_=make_engine(tmp_path,spec=agent(tools=['tool_search','fs_read']),approved=False)
    await runtime.start([])
    with pytest.raises(PermissionError):await runtime.execute('tool_search',{'query':'read'})
    assert len(approvals)==1


@pytest.mark.asyncio
@pytest.mark.parametrize('arguments',[{}, {'query':' '}, {'query':'x'*257}, {'tool_id':'x'*513}, {'query':'read','limit':21}, {'query':'read','limit':True}, {'query':'read','grant':True}])
async def test_search_input_is_bounded_and_never_grants(tmp_path,arguments):
    runtime,_,_=make_engine(tmp_path,spec=agent(tools=['tool_search','fs_read']))
    await runtime.start([])
    with pytest.raises((PolicyError,ValidationError)):
        await runtime.execute('tool_search',arguments)


@pytest.mark.asyncio
async def test_result_bounds_keep_valid_json_and_full_schema_for_returned_entries(tmp_path):
    runtime,_,_=make_engine(tmp_path,spec=agent(tools=['tool_search','fs_read']))
    await runtime.start([])
    # Large authorized schema exists in the main inference catalog. Search never
    # truncates a schema halfway or emits invalid JSON to fit its result budget.
    runtime.tools['fs_read'].input_schema={'type':'object','description':'한'*OUTPUT_LIMIT}
    result=await runtime.execute('tool_search',{'tool_id':'fs_read'})
    assert len(result.encode('utf-8'))<=OUTPUT_LIMIT
    assert json.loads(result)=={'tools':[],'truncated':True}
    runtime.tools['fs_read'].input_schema={'type':'object','properties':{'path':{'type':'string'}}}
    found=json.loads(await runtime.execute('tool_search',{'tool_id':'fs_read'}))
    assert found['tools'][0]['inputSchema']==runtime.tools['fs_read'].input_schema


@pytest.mark.asyncio
async def test_real_stdio_mcp_initialize_list_search_and_call(tmp_path,monkeypatch):
    monkeypatch.setenv('CREW_UNIFIED_GOOGLE_CLIENT_SECRET','SYNTHETIC-DO-NOT-INHERIT')
    program=tmp_path/'synthetic_mcp.py'
    program.write_text('''import json,sys,os
for line in sys.stdin:
    msg=json.loads(line)
    if 'id' not in msg:continue
    method=msg['method']
    if method=='initialize':value={'protocolVersion':'2025-03-26','capabilities':{'tools':{}},'serverInfo':{'name':'synthetic','version':'1'}}
    elif method=='tools/list':value={'tools':[{'name':'search','description':'Search synthetic fixture','annotations':{'readOnlyHint':True},'inputSchema':{'type':'object','properties':{'query':{'type':'string'}},'required':['query'],'additionalProperties':False}}]}
    elif method=='tools/call':value={'content':[{'type':'text','text':'SYNTHETIC-MATCH'}],'credentialInherited':'CREW_UNIFIED_GOOGLE_CLIENT_SECRET' in os.environ}
    else:value={}
    print(json.dumps({'jsonrpc':'2.0','id':msg['id'],'result':value}),flush=True)
''')
    runtime,approvals,_=make_engine(tmp_path,spec=agent(tools=['tool_search','@records']))
    await runtime.start([{'name':'records','command':sys.executable,'args':['-I',str(program)]}])
    process=runtime.clients[0].process
    try:
        catalog=json.loads(await runtime.execute('tool_search',{'tool_id':'records::search'}))
        result=json.loads(await runtime.execute(catalog['tools'][0]['name'],{'query':'fixture'}))
        assert result['content'][0]['text']=='SYNTHETIC-MATCH'
        assert result['credentialInherited'] is False
        assert [row[0] for row in approvals]==['tool_search','@records/search']
    finally:await runtime.close()
    assert process.returncode is not None
