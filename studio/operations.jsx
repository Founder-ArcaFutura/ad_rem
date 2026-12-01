import React, {useEffect,useState} from 'react';

function Field({name,schema,value,update}) {
  return <label>{schema.title ?? name.replaceAll('_',' ')}
    {schema.type==='boolean' ?
      <input type="checkbox" checked={Boolean(value ?? schema.default)} onChange={event=>update(event.target.checked)}/> :
      <input type={schema.type==='integer'?'number':'text'} min={schema.minimum} value={value ?? schema.default ?? ''}
        onChange={event=>update(schema.type==='integer' && event.target.value!==''?Number(event.target.value):event.target.value)}/>}
  </label>;
}

function ProviderForm({item, active, api, onSaved}) {
  const [settings,setSettings]=useState(active?.id===item.id?active.settings:{});
  const [credential,setCredential]=useState('');
  const [status,setStatus]=useState('');
  const [busy,setBusy]=useState(false);
  async function submit(action) {
    setBusy(true);setStatus('');
    try {
      const result=await api('providers/'+action,{provider:item.id,settings,...(credential?{credential}:{})});
      setStatus(action==='test' ? 'Test passed · '+Object.values(result).join(' · ') : 'Active provider saved.');
      if(action==='save'){setCredential('');onSaved(result);}
    } catch(error){setStatus(error.message);}
    finally{setBusy(false);}
  }
  return <section className="provider-card"><h3>{item.label}</h3><p>{item.description}</p>
    {item.remote && <p className="muted">The selected provider receives the text needed for its operation.</p>}
    {Object.entries(item.schema).filter(([,schema])=>!schema.secret).map(([name,schema])=>
      <Field key={name} name={name} schema={schema} value={settings[name]}
        update={value=>setSettings(prev=>({...prev,[name]:value}))}/>)}
    {Object.values(item.schema).some(schema=>schema.secret) && <label>Provider credential
      <input type="password" autoComplete="new-password" placeholder="Leave blank to keep the saved credential"
        value={credential} onChange={event=>setCredential(event.target.value)}/></label>}
    <div className="operation-actions"><button disabled={busy} onClick={()=>submit('test')}>Test connection</button>
      <button className="primary" disabled={busy} onClick={()=>submit('save')}>Activate provider</button></div>
    <p role="status">{status}</p>
  </section>;
}

function Providers({api}) {
  const [data,setData]=useState({catalog:[],active:{}});
  const [chosen,setChosen]=useState({});
  const [error,setError]=useState('');
  useEffect(()=>{api('providers').then(setData).catch(error=>setError(error.message));},[api]);
  const kinds=[...new Set(data.catalog.map(item=>item.kind))];
  return <><p role="status">{error}</p><div className="providers-grid">
    {kinds.map(kind=>{
      const current=chosen[kind] ?? data.active[kind]?.id;
      const item=data.catalog.find(entry=>entry.id===current);
      return <div key={kind}><label>{kind}<select value={current ?? ''} onChange={event=>setChosen({...chosen,[kind]:event.target.value})}>
        {data.catalog.filter(entry=>entry.kind===kind).map(entry=>
          <option key={entry.id} value={entry.id}>{entry.label}</option>)}</select></label>
        {item && <ProviderForm key={current} item={item} active={data.active[kind]}
          api={api} onSaved={active=>setData(prev=>({...prev,active}))}/>}</div>;
    })}
  </div></>;
}

function Explorer({api}) {
  const [query,setQuery]=useState({kind:'',known_at:'',valid_at:''});
  const [results,setResults]=useState({records:[],total:0});
  const [offset,setOffset]=useState(0);
  const [record,setRecord]=useState(null);
  const [error,setError]=useState('');
  async function recall(next=0,id) {
    setError('');
    try {
      const data=await api('memory',{...query,offset:next,...(id?{id,kind:''}:{})});
      if(id) setRecord(data.records[0] ?? null);
      else {setResults(data);setRecord(null);setOffset(next);}
    } catch(error){setError(error.message);}
  }
  return <>
    <form className="fields" onSubmit={event=>{event.preventDefault();recall();}}>
      <label>Record kind<select value={query.kind} onChange={event=>setQuery({...query,kind:event.target.value})}>
        {['','evidence','entity','claim','event','commitment','relationship','decision','preference','goal'].map(kind=>
          <option key={kind} value={kind}>{kind || 'All records'}</option>)}</select></label>
      {['known_at','valid_at'].map((key,index)=><label key={key}>{index ? 'Valid at' : 'Known at'}
        <input value={query[key]} placeholder="ISO timestamp with timezone"
          onChange={event=>setQuery({...query,[key]:event.target.value})}/></label>)}
      <button>Find records</button>
    </form>
    <p role="status">{error || results.total+' records'}</p>
    <div className="explorer-grid">
      <div>{results.records.map(row=><button key={row.id} className="trace" onClick={()=>setRecord(row)}>
        <span>{row.text}</span><small>{row.kind}</small></button>)}
        {offset>0 && <button onClick={()=>recall(offset-100)}>Previous</button>}
        {results.total>offset+100 && <button onClick={()=>recall(offset+100)}>Next</button>}
      </div>
      {record && <section className="provider-card"><h3>{record.kind} · revision {record.revision}</h3><p>{record.text}</p>
        <dl>{['id','source','source_ref','recorded_at','occurred_at','valid_from','valid_until','reviewer'].map(key=>
          <React.Fragment key={key}><dt>{key.replaceAll('_',' ')}</dt><dd>{record[key] ?? '—'}</dd></React.Fragment>)}</dl>
        {record.evidence_id!==record.id && <button onClick={()=>recall(0,record.evidence_id)}>Open evidence</button>}
        {(record.links ?? []).map(id=><button key={id} onClick={()=>recall(0,id)}>Open linked record {id.slice(0,8)}</button>)}
        <details><summary>Record attributes</summary><pre>{JSON.stringify(record.attributes ?? {},null,2)}</pre></details>
      </section>}
    </div>
  </>;
}

function encode(file) {
  return new Promise((resolve,reject)=>{
    const reader=new FileReader();
    reader.onload=()=>resolve(reader.result.split(',')[1]);reader.onerror=()=>reject(new Error('Could not read the selected file.'));
    reader.readAsDataURL(file);
  });
}

function Importer({api, openFormation}) {
  const [connectors,setConnectors]=useState([]);
  const [kind,setKind]=useState('');
  const [file,setFile]=useState(null);
  const [items,setItems]=useState([]);
  const [error,setError]=useState('');
  const [busy,setBusy]=useState(false);
  useEffect(()=>{api('connectors').then(options=>{setConnectors(options);setKind(options[0]?.id??'');})
    .catch(error=>setError(error.message));},[api]);
  async function submit(event){
    event.preventDefault();
    setBusy(true);setError('');setItems([]);
    try{
      const result=await api('import',{connector:kind,name:file.name,content:await encode(file),
        occurred_at:new Date(file.lastModified).toISOString()});
      setItems(result.items);
    }catch(error){setError(error.message);}
    finally{setBusy(false);}
  }
  return <>
    <form className="fields" onSubmit={submit}><label>Connector<select value={kind} onChange={event=>setKind(event.target.value)}>
      {connectors.map(item=><option key={item.id} value={item.id}>{item.label}</option>)}</select></label>
      <label>Source file<input type="file" required accept={(connectors.find(item=>item.id===kind)?.extensions??[]).join(',')}
        onChange={event=>setFile(event.target.files[0]??null)}/></label>
      <button disabled={busy || !file}>Stage for review</button>
    </form><p role="status">{error || (items.length?items.length+' evidence items':'')}</p>
    {items.map(item=><button className="trace" key={item.source_id} disabled={item.status==='expired'} onClick={()=>openFormation(item.source_id)}>
      <span>Form memory · {item.source_id}</span><small>{item.status} {item.position ?? ''}</small></button>)}
  </>;
}

function Assistant({api,openTemplate,openProposal}) {
  const [request,setRequest]=useState('');
  const [workflow,setWorkflow]=useState('');
  const [proposals,setProposals]=useState([]);
  const [decision,setDecision]=useState(null);
  const [error,setError]=useState('');
  useEffect(()=>{api('proposals/pending').then(setProposals).catch(error=>setError(error.message));},[api]);
  async function choose(event){
    event.preventDefault();setError('');
    try{setDecision(await api('intent',{request,workflow}));}catch(error){setError(error.message);}
  }
  return <>
    <form className="fields" onSubmit={choose}>
      <label>What context do you need?<input value={request} onChange={event=>setRequest(event.target.value)}/></label>
      <label>Workflow override<select value={workflow} onChange={event=>setWorkflow(event.target.value)}>
        <option value="">Classify my request</option><option value="memory_briefing">Memory Briefing</option><option value="memory_research">Memory Research</option>
      </select></label><button>Select workflow</button>
    </form><p role="status">{error || (decision?.status==='ambiguous'?'Choose a workflow to resolve the ambiguity.':'')}</p>
    {decision?.status==='selected' && <button onClick={()=>openTemplate(decision.workflow,request)}>Open {decision.workflow.replaceAll('_',' ')}</button>}
    {decision?.status==='ambiguous' && decision.candidates.map(([name])=><button key={name} onClick={()=>openTemplate(name,request)}>{name.replaceAll('_',' ')}</button>)}
    <h3>Assistant proposals</h3>
    {proposals.length ? proposals.map(item=><button className="trace" key={item.digest} onClick={()=>openProposal(item)}>
      <span>{item.workflow}</span><small>Review proposed graph</small></button>) : <p>No proposals waiting for review.</p>}
  </>;
}

export function Operations({view,api,openFormation,openTemplate,openProposal}) {
  const heading={providers:'Intelligence providers',memory:'Memory explorer',import:'Import evidence',assistant:'Assistant workspace'};
  return <main className="operations"><h1>{heading[view]}</h1>
    {view==='providers' && <Providers api={api}/>}
    {view==='memory' && <Explorer api={api}/>}
    {view==='import' && <Importer api={api} openFormation={openFormation}/>}
    {view==='assistant' && <Assistant api={api} openTemplate={openTemplate} openProposal={openProposal}/>}
  </main>;
}
