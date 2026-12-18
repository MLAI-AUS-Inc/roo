'use client';
import React, {useEffect, useState} from 'react';
import {Constellation} from '../components/constellation';
import {Button} from '../components/ui/button';
import {Table, TableHeader, TableBody, TableRow, TableHead, TableCell} from '../components/ui/table';

export default function MemoryViews({items,api,run}) {
 const [mode,setMode]=useState('constellation'), [graph,setGraph]=useState(null), [selected,setSelected]=useState(null);
 useEffect(()=>{if(mode==='constellation'&&!graph)run(async()=>setGraph(await api('/v1/admin/graph')));},[mode]);
 const shown=new Set(items.map(item=>item.id));
 const nodes=(graph?.nodes||[]).filter(node=>shown.has(node.id)).map(n=>({id:n.id,label:n.label||n.text||n.id,metadata:{text:n.text||n.label,entities:n.entities,context:n.context}}));
 const ids=new Set(nodes.map(n=>n.id));
 const links=(graph?.edges||[]).filter(e=>ids.has(e.source)&&ids.has(e.target)).map(e=>({source:e.source,target:e.target,type:e.linkType||'semantic',weight:e.weight}));
 return <><div className="view-switch" role="group" aria-label="Memory view"><Button variant={mode==='constellation'?'default':'outline'} onClick={()=>setMode('constellation')}>Constellation</Button><Button variant={mode==='table'?'default':'outline'} onClick={()=>setMode('table')}>Table</Button><Button variant={mode==='timeline'?'default':'outline'} onClick={()=>setMode('timeline')}>Timeline</Button></div>
 {mode==='constellation'&&(nodes.length?<><Constellation data={{nodes,links}} height={480} onNodeClick={node=>setSelected(node)}/>{selected&&<article className="memory"><h2>Memory</h2><p>{selected.metadata?.text||selected.label}</p><Button variant="outline" onClick={()=>setSelected(null)}>Close</Button></article>}</>:<p className="empty">{graph?'No memories match these filters.':'Loading graph…'}</p>)}
 {mode==='table'&&<Table><TableHeader><TableRow><TableHead>Memory</TableHead><TableHead>Type</TableHead><TableHead>Source</TableHead><TableHead>Date</TableHead></TableRow></TableHeader><TableBody>{items.map(m=><TableRow key={m.id}><TableCell>{m.text}</TableCell><TableCell>{m.fact_type||'—'}</TableCell><TableCell>{m.source_title||'Published document'}</TableCell><TableCell>{m.date||'—'}</TableCell></TableRow>)}</TableBody></Table>}
 {mode==='timeline'&&items.slice().sort((a,b)=>(b.date||'').localeCompare(a.date||'')).map(m=><article key={m.id} className="memory"><span className="pill">{m.date||'Undated'}</span><p>{m.text}</p><small>{m.source_title||'Published document'} · {m.fact_type||'memory'}</small></article>)}
 {mode!=='constellation'&&!items.length&&<p className="empty">No memories match these filters.</p>}</>;
}
