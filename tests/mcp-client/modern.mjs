import assert from 'node:assert/strict';
import { Client } from '@modelcontextprotocol/client';
import { StdioClientTransport } from '@modelcontextprotocol/client/stdio';
import { SkillsClient } from '@modelcontextprotocol/client/ext/skills';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
const cwd = resolve(process.env.BUILDER_DIR || fileURLToPath(new URL('../..', import.meta.url)));
const temp = await mkdtemp(join(tmpdir(), 'oecm-sdk-'));
const client = new Client({name:'oecm-integration',version:'1.0.0'}, {versionNegotiation:{mode:process.env.MCP_NEGOTIATION === 'auto' ? 'auto' : {pin:'2026-07-28'}}});
try {
  await client.connect(new StdioClientTransport({command:process.env.PYTHON || 'python',args:['-m','oecm_builder','--db',join(temp,'shared.sqlite')],cwd}));
  console.log('Server info:',client.getServerVersion());
  const tools = await client.listTools();
  assert(tools.tools.some(t=>t.name==='put_record'));
  const skillClient = new SkillsClient(client);
  assert(skillClient.supported);
  const {skills} = await skillClient.list();
  assert.deepEqual(skills.map(s=>s.frontmatter.name).sort(),['build-oecm','explanation-planning']);
  let verified = 0;
  for (const skill of skills) {
    const {skill: got} = await skillClient.get(skill.uri);
    assert.deepEqual(got,skill);
    for (const file of skill.resources) {
      assert((await skillClient.read(skill,file.uri)).verified);
      verified++;
    }
  }
  const result = await client.callTool({name:'model_overview',arguments:{}});
  assert.equal(result.structuredContent.revision,0);
  const saved = await client.callTool({name:'put_record',arguments:{
    actor:'sdk-client',request_id:'checkpoint',id:'checkpoint',kind:'checkpoint',
    scope:'shared',status:'open',data:{next:'resume'},expected_revision:0}});
  assert.equal(saved.structuredContent.revision,1);
  const loaded = await client.callTool({name:'get_record',arguments:{id:'checkpoint'}});
  assert.equal(loaded.structuredContent.data.next,'resume');
  const failure = await client.callTool({name:'read_model',arguments:{path:'/missing'}});
  assert.equal(failure.isError,true);
  assert.equal(failure.structuredContent.error.code,'NOT_FOUND');
  console.log('Modern SDK:',tools.tools.length,'tools,',skills.length,'skills,',verified,'verified files.');
} finally {
  await client.close();
  await rm(temp,{recursive:true,force:true});
}
