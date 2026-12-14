import { useEffect, useRef, useState } from 'react'
import { Bookmark, CalendarDays, ChevronDown, Compass, Download, Radio, Search, SlidersHorizontal, UserRound, Database, ArrowUpRight, RefreshCw, Check, ListFilter, FileText, FileJson, Square } from 'lucide-react'
import { Modal, Card, Details, Profile, Calendar, initial, types, themes, modes, cap, toggle, time, money } from './ui'
import { exportRows } from './export'

const empty = {types:[],modes:[],interests:[],view:'recommended'}
const statuses = ['open','unverified','closed','cancelled']
const eligible = ['Eligible','Likely Eligible','Unclear','Not Eligible']
const read = (name, fallback) => {
  try { return JSON.parse(localStorage.getItem('radar-'+name)) ?? fallback } catch { return fallback }
}
const write = (key, val) => { try {localStorage.setItem('radar-'+key,JSON.stringify(val))} catch {} }
async function api(url, data, signal) {
  const r=await fetch('/api/searches'+url, data ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data),signal} : {signal})
  const obj=await r.json().catch(()=>({}))
  if(!r.ok) throw new Error(r.status===404?(url.includes('cache_only')?'No saved scan for this profile. Scan the web to begin.':'Search expired. Run another scan.'):typeof obj.detail==='string'?obj.detail:obj.detail?.[0]?.msg || 'Cannot reach the discovery API. Check the backend.')
  return obj
}

function FilterPanel({f,set,reset}) {
  const update = (key,v)=>set({...f,[key]:v})
  const list = (title,key,items)=><fieldset><legend>{title}</legend>{items.map(i=>
    <label key={i} className="check"><input type="checkbox" checked={f[key].includes(i)} onChange={()=>update(key,toggle(f[key],i))}/><span><Check size={13}/></span>{cap(i)}</label>)}</fieldset>
  const choice = (title,key,items)=><label>{title}<select value={f[key]||''} onChange={e=>update(key,e.target.value)}><option value="">Any</option>{items.map(i=><option value={i} key={i}>{cap(i)}</option>)}</select></label>
  return <div className="filters panel">
    <header className="between"><h3><SlidersHorizontal/> Filters</h3><button onClick={reset}>Reset</button></header>
    {list('Event type','types',types)}
    {list('Mode','modes',modes)}
    <div className="fields">
      {choice('Registration','status',statuses)}
      {choice('Eligibility','eligibility',eligible)}
      {choice('Entry fee','fee',['free','paid'])}
      <label>Location<input placeholder="City or venue" value={f.location||''} onChange={e=>update('location',e.target.value)}/></label>
      {['From','Until'].map(v=><label key={v}>{v}<input type="date" value={f[v]||''} onChange={e=>update(v,e.target.value)}/></label>)}
    </div>
    {list('Interests','interests',themes)}
  </div>
}

function filterRows(rows,f,query,sort) {
  return rows.filter(e=>{
    const text=[e.name,e.organizer,e.source,e.venue,e.region,e.mode,e.description,e.event_type,...e.themes,...e.technologies].join(' ').toLowerCase()
    return text.includes(query.trim().toLowerCase()) &&
      (f.view==='all'||(f.view==='ongoing'?e.ongoing && e.recommended:f.view==='recommended'?e.recommended&&!e.ongoing:!e.recommended)) &&
      (!f.types.length || f.types.includes(e.event_type)) &&
      (!f.modes.length || f.modes.includes(e.mode)) &&
      (!f.interests.length || f.interests.some(t=>e.themes.includes(t))) &&
      (!f.status || e.registration_status===f.status) &&
      (!f.location || [e.venue,e.region].join(' ').toLowerCase().includes(f.location.toLowerCase())) &&
      (!f.eligibility || e.eligibility_status===f.eligibility) &&
      (!f.fee || (f.fee==='free'?money(e)==='Free':money(e)!=='Free' && !!money(e))) &&
      (!f.From || (e.end_date||e.start_date)>=f.From) && (!f.Until || e.start_date<=f.Until)
  }).sort((a,b)=>sort==='soon'?a.start_date.localeCompare(b.start_date):sort==='close'?(a.registration_deadline||'z').localeCompare(b.registration_deadline||'z'):b.score-a.score)
}

export default function App() {
  const [profile,setProfile]=useState(()=>read('profile',initial))
  const [searchProfile,setSearchProfile]=useState(()=>read('search',initial))
  const [saved,setSaved]=useState(()=>read('saved',[]))
  const [page,setPage]=useState('Discover')
  const [job,setJob]=useState(null)
  const [rows,setRows]=useState([])
  const [query,setQuery]=useState('')
  const [f,set]=useState(empty)
  const [sort,setSort]=useState('match')
  const [modal,setModal]=useState('')
  const [active,open]=useState('')
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(true)
  const [checking,check]=useState(false)
  const [verificationNote,report]=useState('')
  const [notice,notify]=useState('')
  const scanGenRef=useRef(0)
  const abortRef=useRef(null)
  const close=()=>{setModal('');open('');notify('')}
  const reset=()=>{set(empty);setQuery('')}
  const navigate=t=>{setPage(t);reset();close()}
  const showProfile=p=>{write('profile',p);setProfile(p)}
  const updateRows=async(id,p,signal)=>{
    const result=await api('/'+id+'/rank?view=all',p,signal)
    setRows(result.events)
    return result.events
  }
  async function stopSearch() {
    scanGenRef.current+=1
    abortRef.current?.abort()
    setBusy(false)
    if (job?.id && ['waiting','running'].includes(job.status)) {
      try {
        const cancelled=await api('/'+job.id+'/cancel',{})
        setJob(cancelled)
      } catch {
        setJob(prev=>prev?{...prev,status:'cancelled',stage:'Cancelled'}:prev)
      }
    }
  }
  async function scan(p, cacheOnly=false, force=false) {
    const gen=++scanGenRef.current
    abortRef.current?.abort()
    const controller=new AbortController()
    abortRef.current=controller
    const {signal}=controller
    setBusy(true);setError('');report('');close()
    try {
      let next=await api(cacheOnly?'?cache_only=true':'',{...p,force_refresh:force},signal)
      if (gen!==scanGenRef.current) return
      setJob(next)
      if (!cacheOnly) {
        const {query:term,event_url,broaden,...student}=p
        navigate('Discover');showProfile(student);setSearchProfile(p);write('search',p)
        if (next.local_matches) {
          await updateRows(next.id,p,signal)
          if (gen!==scanGenRef.current) return
        } else setRows([])
        if(term||event_url) set({...empty,view:'all'})
      }
      while (['waiting','running'].includes(next.status)) {
        await new Promise(r=>setTimeout(r,1400))
        if (gen!==scanGenRef.current || signal.aborted) return
        next=await api('/'+next.id,null,signal)
        if (gen!==scanGenRef.current) return
        setJob(next)
        if ((next.discovered || next.live_matches) && next.status==='running') {
          await updateRows(next.id,p,signal)
          if (gen!==scanGenRef.current) return
        }
      }
      await updateRows(next.id,cacheOnly?profile:p,signal)
      if (gen!==scanGenRef.current) return
      if (next.status==='failed') setError('Sources unavailable. Open source coverage for details.')
    } catch(ex) {
      if (ex?.name==='AbortError' || gen!==scanGenRef.current) return
      setError(ex.message)
    } finally {
      if (gen===scanGenRef.current) setBusy(false)
    }
  }
  useEffect(()=>{scan(searchProfile,true)},[])
  async function rerank(p) {
    setBusy(true)
    try {await updateRows(job.id,p);showProfile(p);navigate('Discover');setError('')}
    catch(ex){notify(ex.message)} finally {setBusy(false)}
  }
  async function verify() {
    check(true);notify('')
    try {
      const out=await api('/'+job.id+'/verify',{event_ids:[active],force_refresh:true})
      const result=await updateRows(job.id,profile)
      const changed=result.find(e=>e.id===active)
      if(saved.some(e=>e.id===active)) storeSaved(saved.map(e=>e.id===active?changed:e))
      const state=out.results[active]
      notify((state.status==='unverified'?'Verification inconclusive. ':'Registration '+state.status+'. ')+state.reason)
    } catch(ex) {notify(ex.message)} finally {check(false)}
  }
  async function checkList() {
    const ids=visible.filter(e=>rows.some(r=>r.id===e.id)).slice(0,5).map(e=>e.id)
    if (!ids.length) return
    check(true)
    report('Checking public registration pages with TinyFetch…')
    try {
      const result=await api('/'+job.id+'/verify',{event_ids:ids,force_refresh:true})
      await updateRows(job.id,profile)
      const states=Object.values(result.results)
      const totals=statuses.map(s=>[s,states.filter(e=>e.status===s).length]).filter(([,n])=>n)
      report('Registration checks · '+totals.map(([s,n])=>n+' '+s).join(' · ')+' · '+result.calls.fetch_urls+' URLs requested')
    } catch(ex){report(ex.message)} finally {check(false)}
  }
  const storeSaved=list=>{write('saved',list);setSaved(list)}
  const bookmark=e=>storeSaved(saved.some(s=>s.id===e.id)?saved.filter(s=>s.id!==e.id):[...saved,e])
  const bookmarkRows=saved.map(e=>rows.find(x=>x.id===e.id)||{...e,cached:true,registration_status:'unverified',registration:{...e.registration,status:'unverified',reason:'Saved snapshot from an earlier search.'}})
  const selected=rows.find(e=>e.id===active) || bookmarkRows.find(e=>e.id===active)
  const visible=filterRows(page==='Saved'?bookmarkRows:rows,f,query,sort)
  const sources=Object.values(job?.sources||{})
  const completed=sources.filter(s=>s.status==='completed').length
  const fields={f,set,reset}
  const heading=page==='Calendar'?'Event calendar':page==='Saved'?'Saved events':'Discover events'
  const sheet=title=>({title,close})
  const scanAction=()=>{
    const term=query.trim()
    scan({...profile,...(/^https?:/i.test(term)?{event_url:term}:term?{query:term}:{})},false,true)
  }
  const failed=sources.filter(s=>s.status==='failed').length
  const pick=(key,value)=>set({...f,[key]:value,view:['closed','cancelled','Not Eligible'].includes(value)?'all':f.view})
  return <>
    <header className="top"><div className="shell between">
      <button className="brand" onClick={()=>navigate('Discover')}><img src="/radar.svg" alt=""/>VIT EventRadar</button>
      <nav>{[['Discover',Compass],['Calendar',CalendarDays],['Saved',Bookmark]].map(([tab,Icon])=>
        <button key={tab} className={page===tab?'current':''} onClick={()=>navigate(tab)}><Icon/>{tab}{tab==='Saved' && !!saved.length && <small>{saved.length}</small>}</button>)}</nav>
      <button className="btn user" disabled={busy} onClick={()=>setModal('profile')}><UserRound/> My profile <ChevronDown/></button>
    </div></header>
    <section className="hero"><div className="shell">
      <div className="intro">
        <h1>{heading}</h1>
        <p>Hackathons, workshops and tech events for VIT students.</p>
        <form className="searchRow" onSubmit={e=>{e.preventDefault();if(!checking)scanAction()}}>
          <label className="search"><Search/><input type="search" aria-label="Search results or scan by event name or HTTPS URL" placeholder="Describe an event or paste its URL" value={query} onChange={e=>setQuery(e.target.value)}/></label>
          <button className="btn dark" disabled={checking}><Radio/>{busy?'New scan':'Scan web'}</button>
          {busy && <button type="button" className="btn" onClick={stopSearch}><Square size={15}/>Stop search</button>}
        </form>
      </div>
      <img className="signal" src="/signal.svg" alt=""/>
    </div></section>
    <main className="shell">
      <div className="info between">
        <button className="row" onClick={()=>setModal('profile')} disabled={busy}><UserRound size={16}/>{profile.institution} · Year {profile.year||'any'} · Team of {profile.team_size||'any'} <ChevronDown size={15}/></button>
        <button className="row" onClick={()=>setModal('sources')}><Database size={16}/>
          {busy?'Checked '+(completed+failed)+'/'+sources.length+' · '+(job?.distinct||0)+' found':job?.cached?'Cached results':'Source coverage'}
          {job && !busy && ' · '+completed+'/'+sources.length+' sources'+(failed?' · '+failed+' unavailable':'')}<ArrowUpRight size={16}/></button>
      </div>
      {error && <div className="alert" role="alert">{error}</div>}
      {page!=='Saved' && job && !job.cached && job.new_events!=null &&
        <div className="alert" role="status">
          <strong>{job.request.query || 'Event link'}</strong> · {job.stage || job.status} · {job.local_matches} local matches · {job.live_matches} live web matches · {job.new_events} newly discovered
          {job.elapsed_seconds != null && ` · ${job.elapsed_seconds}s`}
          {busy && job.calls && ` · ${job.calls.search} TinySearch · ${job.calls.fetch} TinyFetch · ${job.calls.agent} TinyAgent`}
          {!busy && !job.live_matches && job.status==='completed' && (sources.some(s=>s.undated?.length||s.issues.length) ? ' · Some pages could not be verified. No fresh match confirmed.' : ' · No upcoming matches on the pages checked.')}
        </div>}
      {!busy && (searchProfile.query||searchProfile.event_url||searchProfile.broaden) && <button className="btn" onClick={()=>scan(profile)}>Back to profile results</button>}
      {verificationNote && <div className="alert between" role="status">{verificationNote}<button onClick={()=>report('')}>Dismiss</button></div>}
      {busy && (job?.stage || sources.length>0) && <div className="progress" aria-live="polite">
        {job?.stage && <span>Agent: {job.stage}</span>}
        {job?.calls && <span>TinySearch {job.calls.search} · TinyFetch {job.calls.fetch} · TinyAgent {job.calls.agent}</span>}
        {sources.map(s=><span key={s.source}>{s.source} · {s.status}</span>)}
      </div>}
      <div className="layout">
        <aside><FilterPanel {...fields} set={next=>{if(['closed','cancelled'].includes(next.status)||next.eligibility==='Not Eligible')next.view='all';set(next)}}/></aside>
        <section className="results">
          <div className="between toolbar">
            <div className="row title"><h2>{visible.length} {visible.length===1?'event':'events'}{page!=='Saved'&&rows.length>visible.length?` (${rows.length} total)`:''}</h2>
              <select aria-label="Event visibility" value={f.view} onChange={e=>pick('view',e.target.value)}>
                <option value="recommended">Recommended</option><option value="ongoing">Ongoing · open</option><option value="all">All results</option><option value="excluded">Excluded</option></select>
            </div>
            <div className="row actions">
              <button className="btn mobileFilters" onClick={()=>setModal('filters')}><SlidersHorizontal/> Filters</button>
              {page!=='Calendar' && <label className="sort"><ListFilter/><select aria-label="Sort events" value={sort} onChange={e=>setSort(e.target.value)}><option value="match">Best match</option><option value="soon">Earliest date</option><option value="close">Deadline</option></select></label>}
              {page==='Discover' && visible.length>0 && <button className="btn verifyList" disabled={checking||busy} onClick={checkList}><RefreshCw/>Verify top {Math.min(5,visible.length)}</button>}
              <button className="btn sun" disabled={!visible.length} onClick={()=>setModal('export')}><Download/> Export</button>
            </div>
          </div>
          {!visible.length ? <div className="panel empty"><Radio size={44}/><h2>{busy?'Checking sources…':query.trim()?'Press Enter to search the web':page==='Saved'&&!saved.length?'No saved events yet':job?.status==='failed'?'Live search unavailable':'No matches in this view'}</h2>
            <p>{busy?'Results appear as sources finish.':!job?'Run a web scan or choose a student profile to start.':page==='Saved'&&!saved.length?'Use the bookmark on an event to save it here.':'Try changing the filters or search a different profile.'}</p>
            {!busy && <><button className="btn sun" onClick={()=>query.trim()||!job?scanAction():scan({...profile,broaden:true})}>{query.trim()||!job?'Scan web':'Search more sources'}</button>
            {!!rows.length && <button className="btn" onClick={()=>{navigate('Discover');set({...empty,view:'all'})}}>Show all results</button>}</>}</div> :
          page==='Calendar'?<Calendar events={visible} open={open}/>:<div className="cards">{visible.map(e=>
            <Card key={e.id} e={e} open={()=>open(e.id)} saved={saved.some(x=>x.id===e.id)} save={()=>bookmark(e)}/>)}</div>}
        </section>
      </div>
    </main>
    <footer className="siteFoot"><div className="shell between"><b>VIT EventRadar</b><button onClick={()=>setModal('sources')}>Powered by TinyFish ↗</button></div></footer>
    {modal==='profile' && <Modal {...sheet('Student profile')}>{notice && <p role="alert">{notice}</p>}<Profile profile={profile} onRank={rerank} canRank={!!job} onSearch={p=>scan(p)}/></Modal>}
    {modal==='filters' && <Modal {...sheet('Refine results')}><FilterPanel {...fields} set={next=>set({...next,view:['closed','cancelled'].includes(next.status)||next.eligibility==='Not Eligible'?'all':next.view})}/><button className="btn sun apply" onClick={close}>Show {visible.length} {visible.length===1?'event':'events'}</button></Modal>}
    {modal==='sources' && <Modal {...sheet('Source coverage')}>
      <p>{job?.completed_at?'Search completed '+time(job.completed_at):'Live discovery with TinyFish'} · {job?.cached?'Cached results':'Source status'}</p>
      {sources.map(s=><details key={s.source}><summary>{s.source} · {s.status} · {s.discovered} matches</summary>
        <p>{s.pages} pages read · {s.cached_pages} cached</p>
        <p>{s.failure_reason}</p>{s.issues.map((x,i)=><p key={i}>{x}</p>)}
        {s.undated?.map(url=><p key={url}><a href={url} target="_blank" rel="noopener noreferrer">Unverified date or details · {new URL(url).hostname} ↗</a></p>)}
        {Object.entries(s.excluded).map(([k,v])=><p key={k}>{k.replaceAll('_',' ')} · {v}</p>)}</details>)}
      {job && <p className="note">This {job.request_kind ? job.request_kind.replace('_',' ') : 'discovery'} used {job.calls.search} TinySearch, {job.calls.fetch} TinyFetch ({job.calls.fetch_urls || 0} URLs) and {job.calls.agent} TinyAgent calls{job.elapsed_seconds != null ? ` in ${job.elapsed_seconds}s` : ''}. Source counts are before deduplication.</p>}
      {job?.decision_mode && <p className="note">Orchestration mode: {job.decision_mode}</p>}
      {job?.stages?.length > 0 && <details><summary>Agent workflow ({job.stages.length} stages)</summary>
        {job.stages.map((st,i)=><p key={i}><strong>{st.stage}</strong>{st.detail ? ` — ${st.detail}` : ''}</p>)}
        {job.discovered_domains?.length > 0 && <p><strong>Discovered domains ({job.discovered_domains.length}):</strong> {job.discovered_domains.join(', ')}</p>}
        {job.planned_queries?.length > 0 && <p><strong>Planned queries:</strong> {job.planned_queries.join(' | ')}</p>}
      </details>}
      <button disabled={busy||checking} className="btn sun" onClick={scanAction}><RefreshCw/>Scan web</button>
    </Modal>}
    {modal==='export' && <Modal {...sheet('Export results')}><p>Download the {visible.length} events in this view.</p>
      <div className="row wrap">{[['csv',FileText],['ics',CalendarDays],['json',FileJson]].map(([type,Icon])=><button className="btn" key={type} onClick={()=>{exportRows(visible,type);close()}}><Icon/>{type==='ics'?'Calendar (.ics)':type.toUpperCase()}</button>)}</div></Modal>}
    {selected && <Modal {...sheet('Event details')}>{notice && <p role="status">{notice}</p>}<Details e={selected} busy={checking||busy||!rows.some(e=>e.id===active)} verify={verify}/></Modal>}
  </>
}
