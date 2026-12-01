import React, { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Background, Controls, Handle, Position, ReactFlow, ReactFlowProvider, useReactFlow } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import './studio.css';
import { Operations } from './operations';

const blank = () => ({schema_version: 1, nodes: {}, outputs: {}, editor: {positions: {}}});
const moduleKey = ref => ref.join('@');
const icons = {target:'◎',list:'☷',layers:'▱',packet:'▣',search:'⌕',split:'⑂',sources:'≈',inbox:'⇥',filter:'≋',tag:'◇',check:'✓',send:'↗'};
const icon = manifest => icons[manifest.icon] ?? (manifest.icon?.length <= 3 ? manifest.icon : '◇');
const categories = {scope:'Inputs',source:'Acquisition',memory:'Memory',classify:'Classification',transform:'Transform',route:'Routing',context:'Assembly',provenance:'Provenance',research:'Provenance',validate:'Validation',delivery:'Delivery'};
const label = value => value.replaceAll('_', ' ');
const typeLabel = port => [port.type, port.coverage === 'any' ? null : port.coverage].filter(Boolean).join(' · ');
const compatible = (out, input) => out && input && out.type === input.type &&
  (input.coverage === 'any' || input.coverage === out.coverage);

async function api(path, body) {
  const response = await fetch('/api/' + path, body === undefined ? undefined : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'The service could not complete this request.');
  return data;
}

function Card({data, selected}) {
  const item = data.manifest;
  return <article className={'node' + (selected ? ' selected' : '')}>
    <div className="node-title"><span className="glyph">{icon(item)}</span><strong>{item.label}</strong></div>
    <div className="ports">
      {Object.entries(item.inputs).map(([name, port]) => <div key={'i'+name} className="port" title={typeLabel(port)}>
        <Handle id={name} type="target" position={Position.Left}/>{label(name)}
      </div>)}
      {Object.entries(item.outputs).map(([name, port]) => <div key={'o'+name} className="port output" title={typeLabel(port)}>
        {label(name)}<Handle id={name} type="source" position={Position.Right}/>
      </div>)}
    </div>
  </article>;
}
const nodeTypes = {module: Card};

function defaultPositions(graph) {
  const depths = {}, rows = {};
  function depth(id, visited = []) {
    if (id in depths) return depths[id];
    if (visited.includes(id)) return 0;
    return depths[id] = Math.max(0, ...Object.values(graph.nodes[id]?.inputs ?? {})
      .map(([parent]) => depth(parent, [...visited, id]) + 1));
  }
  return Object.fromEntries(Object.keys(graph.nodes).map(id => {
    const column = depth(id), row = rows[column] ?? 0;
    rows[column] = row + 1;
    return [id, {x: column * 250, y: row * 165}];
  }));
}

function Composite({graph, catalogue}) {
  return <ol className="composite">{Object.entries(graph.nodes).map(([id, step]) => {
    const child = catalogue[moduleKey(step.module)];
    return <li key={id}><strong>{child?.label ?? id}</strong>
      {Object.entries(step.inputs ?? {}).map(([port,[from, output]]) =>
        <div className="muted" key={port}>{label(port)} ← {from === '$input' ? 'Module input' : from}.{output}</div>)}
      {child?.graph && <details><summary>Expand subworkflow</summary><Composite graph={child.graph} catalogue={catalogue}/></details>}
    </li>;
  })}</ol>;
}

function ConfigField({name, schema, value, update}) {
  const current = value ?? schema.default;
  const title = schema.title ?? label(name);
  if (schema.type === 'boolean') return <label className="check"><input type="checkbox" checked={Boolean(current)}
    onChange={event => update(event.target.checked)}/>{title}</label>;
  return <label>{title}{schema.enum ?
    <select value={current ?? ''} onChange={event => update(schema.enum.find(v => String(v) === event.target.value))}>
      {schema.enum.map(option => <option key={String(option)} value={String(option)}>{String(option)}</option>)}
    </select> :
    <input type={schema.type === 'integer' ? 'number' : 'text'} min={schema.minimum}
      value={current ?? ''} onChange={event => update(schema.type === 'integer' && event.target.value !== '' ? Number(event.target.value) : event.target.value)}/>
  }</label>;
}

function Studio() {
  const [view,setView]=useState('workflow');
  const [catalogue, setCatalogue] = useState({});
  const [templates, setTemplates] = useState([]);
  const [published, setPublished] = useState([]);
  const [graph, setGraph] = useState(blank);
  const [name, setName] = useState('untitled');
  const [version, setVersion] = useState(0);
  const [selected, select] = useState('');
  const [filter, setFilter] = useState('');
  const [proposal, setProposal] = useState(null);
  const [result, setResult] = useState(null);
  const [traceSelection, setTraceSelection] = useState('');
  const [message, setMessage] = useState(null);
  const [busy, setBusy] = useState(false);
  const flow = useReactFlow();

  function load(definition, title, base) {
    setGraph({...definition, editor:{...definition.editor,positions:{...defaultPositions(definition),...definition.editor?.positions}}});
    setName(title); setVersion(base); select(''); setResult(null); setProposal(null); setMessage(null);
    setTimeout(() => flow.fitView({padding:.2}), 100);
  }

  useEffect(() => {
    Promise.all([api('catalog'), api('templates'), api('workflows')]).then(([modules, bundled, saved]) => {
      setCatalogue(Object.fromEntries(modules.map(item => [moduleKey([item.id,item.version]),item])));
      setTemplates(bundled); setPublished(saved);
      if (bundled.length) load(bundled[0].graph, bundled[0].name, 0);
    }).catch(error => setMessage({error: error.message}));
  }, []);

  function openTemplate(id, configure) {
    const item=templates.find(template=>template.name===id);
    if (!item) return;
    const definition=structuredClone(item.graph);
    configure?.(definition);
    load(definition,item.name,0);
    setView('workflow');
  }

  function change(updater) { setGraph(updater); setProposal(null); setResult(null); }
  function editNode(id, updater) {
    change(prev => ({...prev, nodes:{...prev.nodes,[id]:updater(prev.nodes[id])}}));
  }
  function add(key, position) {
    const item = catalogue[key];
    if (!item) return;
    const id = 'node_' + crypto.randomUUID().slice(0, 8);
    change(prev => ({...prev, nodes:{...prev.nodes,[id]:{module:[item.id,item.version],inputs:{},config:{}}},
      editor:{...prev.editor,positions:{...prev.editor.positions,[id]:position ?? {x:30,y:30+Object.keys(prev.nodes).length*55}}}}));
    select(id);
  }
  function remove(id) {
    change(prev => {
      const nodes = {...prev.nodes}; delete nodes[id];
      for (const [key,node] of Object.entries(nodes)) {
        nodes[key] = {...node, inputs:Object.fromEntries(Object.entries(node.inputs ?? {}).filter(([,edge]) => edge[0] !== id))};
      }
      const positions = {...prev.editor.positions}; delete positions[id];
      return {...prev,nodes,editor:{...prev.editor,positions},
        outputs:Object.fromEntries(Object.entries(prev.outputs).filter(([,edge]) => edge[0] !== id))};
    });
    select('');
  }

  const manifestAt = id => graph.nodes[id] && catalogue[moduleKey(graph.nodes[id].module)];
  const nodes = Object.entries(graph.nodes).flatMap(([id,node]) => {
    const manifest = manifestAt(id);
    return manifest ? [{id, type:'module', data:{manifest}, selected:id===selected,
      position:graph.editor?.positions?.[id] ?? {x:0,y:0}}] : [];
  });
  const edges = Object.entries(graph.nodes).flatMap(([target,node]) =>
    Object.entries(node.inputs ?? {}).map(([targetHandle,[source,sourceHandle]]) =>
      ({id:target+'_'+targetHandle,source,target,sourceHandle,targetHandle})));
  function canConnect({source,target,sourceHandle,targetHandle}) {
    const out = manifestAt(source)?.outputs[sourceHandle], input = manifestAt(target)?.inputs[targetHandle];
    function reaches(node, visited = new Set()) {
      if (node === target) return true;
      if (visited.has(node)) return false;
      visited.add(node);
      return Object.values(graph.nodes[node]?.inputs ?? {}).some(([parent]) => reaches(parent,visited));
    }
    return compatible(out,input) && !reaches(source);
  }
  function bind(target, port, binding) {
    editNode(target,node => {
      const inputs = {...node.inputs};
      if (binding) inputs[port]=binding; else delete inputs[port];
      return {...node,inputs};
    });
  }

  async function perform(action) {
    setBusy(true); setMessage(null);
    try { await action(); }
    catch (error) {setMessage({error:error.message});}
    finally {setBusy(false);}
  }
  const draft = {workflow:name, base_version:version, graph};
  const current = manifestAt(selected), step = graph.nodes[selected];
  const inspection = result?.trace?.find(entry => entry.node === traceSelection);
  const groups = Object.groupBy(Object.entries(catalogue).filter(([,item]) =>
    (item.label+' '+item.intended_use).toLowerCase().includes(filter.toLowerCase())),
    ([,item]) => categories[item.id.split('.')[0]] ?? 'Additional modules');

  return <>
    <header><a className="brand" href="/">Ad Rem <span>Studio</span></a>
      <nav aria-label="Studio sections" className="studio-nav">{Object.entries({
        workflow:'Workflows',memory:'Memory',import:'Import',providers:'Providers',assistant:'Assistant',
      }).map(([key,title])=><button key={key} aria-pressed={view===key} onClick={()=>setView(key)}>{title}</button>)}</nav>
      {view==='workflow' && <div className="bar-actions">
        <button disabled={busy} onClick={() => perform(async () => {await api('validate',{graph});setMessage({text:'Workflow is valid.'});})}>Validate</button>
        <button disabled={busy} onClick={() => perform(async () => {setResult(await api('preview',{graph}));setTraceSelection('');})}>Dry run</button>
        <button disabled={busy || !version} onClick={() => perform(async () => {const run=await api('runs',{workflow:name,version});setResult(run.result);setTraceSelection('');})}>Run saved</button>
        <button className="primary" disabled={busy} onClick={() => perform(async () => setProposal(await api('proposals',draft)))}>Review and save</button>
      </div>}
    </header>
    {view!=='workflow' ? <Operations view={view} api={api}
      openFormation={sourceId=>openTemplate('memory_formation',definition=>{
        definition.nodes.capture.config={source:'imports',source_id:sourceId};
      })}
      openTemplate={(id,query)=>openTemplate(id,definition=>{
        if(id==='memory_research')definition.nodes.intent.config.query=query;
      })}
      openProposal={draft=>{load(draft.graph,draft.workflow,draft.base_version);setProposal(draft);setView('workflow');}}
    /> : <>
    <div className="toolbar">
      <label>Workflow name<input value={name} onChange={event => {setName(event.target.value);setVersion(0);setProposal(null);}}/></label>
      <label>Templates<select value="" onChange={event => {const item=templates.find(t=>t.name===event.target.value);if(item) load(item.graph,item.name,0);}}>
        <option value="">Open a template</option>{templates.map(t=><option key={t.name} value={t.name}>{t.title}</option>)}
      </select></label>
      <label>Saved workflows<select value="" onChange={event => {const item=published.find(t=>t.name===event.target.value);if(item) perform(async()=>load(await api('workflows/'+item.name+'/'+item.version),item.name,item.version));}}>
        <option value="">Open saved workflow</option>{published.map(t=><option key={t.name} value={t.name}>{t.name} · v{t.version}</option>)}
      </select></label>
      <button onClick={()=>load(blank(),'untitled',0)}>New workflow</button>
      <span className="badge">{version ? 'Saved version '+version : 'Draft'}</span>
    </div>
    {message && <p className="notice" role={message.error?'alert':'status'}>{message.error ?? message.text}</p>}
    {proposal && <section className="review" aria-label="Review workflow changes">
      <h2>Approve workflow version {proposal.base_version+1}</h2>
      <p>Added {proposal.changes.added.length} · Changed {proposal.changes.updated.length} · Removed {proposal.changes.removed.length}</p>
      <p>Permissions {proposal.permissions.length ? proposal.permissions.join(', ') : 'None'}</p>
      <details><summary>Review definition and changed nodes</summary><pre>{JSON.stringify({changes:proposal.changes,graph:proposal.graph},null,2)}</pre></details>
      <button className="primary" disabled={busy} onClick={()=>perform(async()=>{
        const saved=await api('approve',{...proposal,approved:true});
        setVersion(saved.version);setProposal(null);setPublished(await api('workflows'));setMessage({text:'Workflow saved.'});
      })}>Approve and save</button>
      <button onClick={()=>setProposal(null)}>Cancel</button>
    </section>}
    <main className="desk">
      <aside aria-label="Module palette"><h2>Modules</h2><label className="sr-only" htmlFor="module-search">Search modules</label>
        <input id="module-search" placeholder="Find a module" value={filter} onChange={event=>setFilter(event.target.value)}/>
        {Object.entries(groups).map(([group,items])=><section className="group" key={group}><h3>{group}</h3>
          {items.map(([key,item])=><button key={key} draggable onDragStart={event=>event.dataTransfer.setData('application/ad-rem-module',key)}
            onClick={()=>add(key)} title={item.intended_use}><span className="glyph">{icon(item)}</span>{item.label}</button>)}
        </section>)}
      </aside>
      <section className="canvas" aria-label="Workflow canvas" onDragOver={event=>event.preventDefault()}
        onDrop={event=>{event.preventDefault();add(event.dataTransfer.getData('application/ad-rem-module'),flow.screenToFlowPosition({x:event.clientX,y:event.clientY}));}}>
        <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} fitView deleteKeyCode={null} minZoom={.15}
          onNodeClick={(_,node)=>select(node.id)} onPaneClick={()=>select('')}
          onNodesChange={changes=>{
            const moving=changes.filter(c=>c.type==='position' && c.position);
            if (moving.length) setGraph(prev=>({...prev,editor:{...prev.editor,positions:{...prev.editor.positions,...Object.fromEntries(moving.map(c=>[c.id,c.position]))}}}));
            if (moving.length) setProposal(null);
            const selection=changes.find(c=>c.type==='select' && c.selected);if(selection) select(selection.id);
          }}
          isValidConnection={canConnect}
          onConnect={conn=>{if(canConnect(conn))bind(conn.target,conn.targetHandle,[conn.source,conn.sourceHandle]);}}>
          <Background gap={20} size={1}/><Controls/>
        </ReactFlow>
      </section>
      <aside aria-label="Node inspector"><h2>Inspector</h2>
        <label>Selected node<select value={selected} onChange={event=>select(event.target.value)}>
          <option value="">Choose a node</option>{nodes.map(node=><option key={node.id} value={node.id}>{node.data.manifest.label} · {node.id}</option>)}
        </select></label>
        {current && <section className="inspector">
          <h3>{current.label}</h3><p>{current.intended_use}</p>
          {Object.entries(current.configuration).map(([key,schema])=><ConfigField key={key} name={key} schema={schema}
            value={step.config?.[key]} update={value=>editNode(selected,node=>({...node,config:{...node.config,[key]:value}}))}/>)}
          {Object.entries(current.inputs).map(([port,input])=><label key={port}>Input {label(port)} <small>{typeLabel(input)}</small>
            <select value={step.inputs?.[port] ? JSON.stringify(step.inputs[port]) : ''} onChange={event=>bind(selected,port,event.target.value?JSON.parse(event.target.value):null)}>
              <option value="">Unconnected</option>
              {nodes.flatMap(node=>Object.keys(node.data.manifest.outputs).filter(output=>canConnect({source:node.id,target:selected,sourceHandle:output,targetHandle:port}))
                .map(output=><option key={node.id+output} value={JSON.stringify([node.id,output])}>{node.data.manifest.label} · {label(output)}</option>))}
            </select></label>)}
          {Object.entries(current.outputs).map(([port,output])=>{
            const matches=Object.entries(graph.outputs).filter(([,ref])=>ref[0]===selected && ref[1]===port);
            return <label className="check" key={port}><input type="checkbox" checked={Boolean(matches.length)}
              onChange={event=>change(prev=>({...prev,outputs:event.target.checked ? {...prev.outputs,[selected+'_'+port]:[selected,port]} :
                  Object.fromEntries(Object.entries(prev.outputs).filter(([,ref])=>ref[0]!==selected || ref[1]!==port))}))}/>
              Output {label(port)} <small>{typeLabel(output)}</small></label>;
          })}
          {current.graph && <details><summary>Expand composite</summary><Composite graph={current.graph} catalogue={catalogue}/></details>}
          <details><summary>Module contract</summary>
            {['preconditions','guarantees','limitations'].map(key=><div key={key}><strong>{label(key)}</strong><ul>{current[key].map(text=><li key={text}>{text}</li>)}</ul></div>)}
          </details>
          <button className="remove" onClick={()=>remove(selected)}>Remove node</button>
        </section>}
      </aside>
    </main>
    {result && <section className="results" aria-label="Run inspection">
      <div><h2>Run inspection <span className="badge">{result.status}</span></h2>
        {result.trace.map(entry=><button className="trace" key={entry.node} onClick={()=>{setTraceSelection(entry.node);const top=entry.node.split('/')[0];if(graph.nodes[top])select(top);}}>
          <span>{entry.node}</span><small>{entry.status}</small></button>)}
      </div>
      <div><h2>{inspection ? inspection.node : 'Workflow outputs'}</h2>
        {inspection && <button onClick={()=>setTraceSelection('')}>Show workflow outputs</button>}
        <pre>{JSON.stringify(inspection ?? result.outputs,null,2)}</pre>
        {!inspection && result.outputs?.packet?.evidence && <button className="primary" disabled={busy}
          onClick={()=>perform(async()=>{
            const answer=await api('memory/review',{packet:result.outputs.packet,reviewed:true});
            openTemplate('memory_persist',definition=>{definition.nodes.persist.config.approval=answer.approval;});
            setMessage({text:'Memory packet approved. Review and save this workflow, then run it to persist the packet.'});
          })}>Approve reviewed memory packet</button>}
      </div>
    </section>}
    </>}
  </>;
}

createRoot(document.getElementById('root')).render(<ReactFlowProvider><Studio/></ReactFlowProvider>);
