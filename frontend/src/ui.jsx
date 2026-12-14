import { useEffect, useRef, useState } from 'react'
import { X, CalendarDays, MapPin, Users, Bookmark, ArrowUpRight, ArrowRight, CheckCircle2, CircleHelp, Ban, Code2, Trophy, Presentation, Mic2, Cpu, ChevronRight, ChevronLeft, Download, Radio, RefreshCw } from 'lucide-react'
import { exportRows } from './export'

export const themes = ['AI/ML','Web Development','Cybersecurity','Robotics','Web3','Data Science','Cloud Computing','Design','Open Source']
export const types = ['hackathon','workshop','competition','conference','technical event']
export const modes = ['online','offline','hybrid']
export const initial = { institution: 'VIT Vellore', year: 2, team_size: 2, interests: ['AI/ML','Web Development'], mode:'all' }
export const cap = s => s ? s.charAt(0).toUpperCase()+s.slice(1) : 'Not stated'
export const time = s => s ? new Date(s).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'numeric',month:'short',hour:'numeric',minute:'2-digit'})+' IST' : 'Not checked'
export const day = s => new Date(s+'T12:00:00').toLocaleDateString('en-GB',{day:'numeric',month:'short',year:'numeric'})
export const dateRange = e => {
  const d = e.start_date, end = e.end_date
  if (!end || d === end) return day(d)
  return (d.slice(0,7) === end.slice(0,7) ? +d.slice(-2) : day(d))+' – '+day(end)
}
export const money = e => ['nada.', 'free','0','0 inr','₹0'].includes(e.registration_fee?.toLowerCase()) ? 'Free' : e.registration_fee
export const toggle = (xs, v) => xs.includes(v) ? xs.filter(x=>x!==v) : [...xs,v]
const icons = [Code2, Presentation, Trophy, Mic2, Cpu]
const scores = { interests:['Interests',40], eligibility:['Eligibility',25], urgency:['Urgency',15], access:['Mode & location',10], prize_effort:['Prize & effort',10] }

export function Modal({title, close, children}) {
  const ref = useRef(null)
  useEffect(()=>{ const el=ref.current; el.showModal(); return ()=>el.close() },[])
  return <dialog ref={ref} aria-label={title} onCancel={close} onClick={e=>{if(e.target===ref.current)close()}}>
    <div><header className="between"><h2>{title}</h2><button aria-label="Close" onClick={close}><X/></button></header>
      <div className="modalBody">{children}</div></div>
  </dialog>
}

function Status({e}) {
  const status=e.registration_status
  const Icon=status==='open'?CheckCircle2:status==='unverified'?CircleHelp:Ban
  return <span className={'status '+status}><Icon size={16}/>{status==='open'?'Registration open':cap(status)}</span>
}

export function Card({e, open, saved, save}) {
  const Type = icons[types.indexOf(e.event_type)] || Cpu
  return <article className="card panel">
    <div className="between"><div className="row">
      <span className={'tag '+e.event_type}><Type size={16}/>{cap(e.event_type)}</span><span className="source">{e.source} · {e.cached?'Local cache':'Live web'}</span>
    </div><button className="save" aria-label={saved?'Remove bookmark':'Bookmark event'} aria-pressed={saved} onClick={save}><Bookmark fill={saved?'#ffe17c':'none'} size={22}/></button></div>
    <h3><button title={e.name} onClick={open}>{e.name}</button></h3>
    <div className="meta"><span><CalendarDays/>{dateRange(e)}</span>
      <span><MapPin/>{[cap(e.mode),e.region || e.venue].filter((x,i)=>x && (!i ? e.mode : true)).join(' · ') || 'Location not stated'}</span>
      {!!(e.min_team_size || e.max_team_size) && <span><Users/>{e.min_team_size===e.max_team_size?e.min_team_size:(e.min_team_size||'?')+'–'+(e.max_team_size||'?')} per team</span>}
    </div>
    <div className="row topics">{e.themes.slice(0,3).map(t=><span key={t}>{t}</span>)}{money(e) && <span>{money(e)}</span>}</div>
    <footer className="between"><Status e={e}/><button className="score" onClick={open} aria-label={'View details and score '+e.score}>{e.score}<small>/100</small><ArrowRight size={18}/></button></footer>
  </article>
}

export function Details({e,verify,busy}) {
  return <>
    <p className="kicker">{e.source} · {e.event_type}</p>
    <h2 className="eventTitle">{e.name}</h2>
    <div className="row wrap"><Status e={e}/><b>{e.eligibility_status}</b></div>
    <div className="detailsGrid">{[
      ['When',dateRange(e)],['Where',e.venue || e.region],['Mode',cap(e.mode)],['Organizer',e.organizer],
      ['Fee',money(e)],['Prize pool',e.prize_pool],['Team size',e.min_team_size && e.max_team_size ? e.min_team_size+'–'+e.max_team_size:null],
      ['Deadline',e.registration_deadline && day(e.registration_deadline)+(e.registration.days_remaining>0?' · '+e.registration.days_remaining+' days left':'')]
    ].map(([k,v])=><div key={k}><small>{k}</small>{v || 'Not stated'}</div>)}</div>
    <div className="row wrap">
      <a className="btn sun" target="_blank" rel="noopener noreferrer" href={e.event_url}>Event page <ArrowUpRight/></a>
      {e.registration_url && <a className="btn" target="_blank" rel="noopener noreferrer" href={e.registration_url}>Registration page <ArrowUpRight/></a>}
      <button className="btn" disabled={busy} onClick={verify}><RefreshCw/>{busy?'Checking…':'Verify now'}</button>
      <button className="btn" onClick={()=>exportRows([e],'ics')}><Download/>ICS</button>
    </div>
    <p className="note">{e.registration.reason} {e.registration.checked_at && 'Checked '+time(e.registration.checked_at)}</p>
    {e.description && <p>{e.description}</p>}
    <h3>Eligibility</h3><p>{e.eligibility_reason}</p>
    {e.eligibility_evidence.map((x,i)=><blockquote key={i}>{x}</blockquote>)}
    <h3>Match score · {e.score}/100</h3>
    {Object.entries(scores).map(([k,[label,n]])=><div className="metric" key={k}><b>{label} · {e.points[k]}/{n}</b><p>{e.explanation[k]}</p></div>)}
    <details><summary>Evidence & sources</summary>
      <p className="note">{e.cached?'Cached':'Retrieved'} · {time(e.retrieved_at)}</p>
      {e.source_urls.map(url=><p key={url}><a href={url} target="_blank" rel="noreferrer">{url}</a></p>)}
      {Object.entries({...e.evidence,...e.registration.pages}).map(([k,v])=><p key={k}><b>{k.replaceAll('_',' ')}</b> · {v}</p>)}
    </details>
  </>
}

export function Profile({profile,onSearch,onRank,canRank}) {
  const [p,set]=useState(profile)
  const bind=(key,num=false)=>({value:p[key]??'',onChange:e=>set({...p,[key]:e.target.value?(num?Number(e.target.value):e.target.value):undefined})})
  return <form className="profile" onSubmit={e=>{e.preventDefault();e.nativeEvent.submitter?.value==='rank'?onRank(p):onSearch(p)}}>
    <label>Institution<input required maxLength={90} {...bind('institution')}/></label>
    <div className="two"><label>Year of study<input type="number" min="1" max="6" {...bind('year',true)}/></label>
      <label>Team size<input type="number" min="1" max="100" {...bind('team_size',true)}/></label></div>
    <fieldset><legend>Interests</legend><div className="row wrap">{themes.map(v=>
      <button type="button" className="option" aria-pressed={p.interests.includes(v)} key={v} onClick={()=>set({...p,interests:toggle(p.interests,v)})}>{v}</button>)}</div></fieldset>
    <label>Custom interests
      <input placeholder="Up to 5, separated by commas" defaultValue={p.custom_interests?.join(', ')} onChange={e=>set({...p,custom_interests:e.target.value.split(',').map(t=>t.trim()).filter(Boolean)})}/></label>
    <div className="two"><label>Preferred mode<select {...bind('mode')}>{['all',...modes].map(m=><option value={m} key={m}>{cap(m)}</option>)}</select></label>
      <label>Location<input placeholder="Anywhere" {...bind('preferred_location')}/></label></div>
    <div className="two"><label>From<input type="date" {...bind('start_date')}/></label>
      <label>Until<input type="date" {...bind('end_date')}/></label></div>
    <p className="note">Leave dates blank for the next 60 days. Re-rank uses current events. Search checks platforms, campuses and the wider web.</p>
    <div className="row wrap">{canRank && <button className="btn" value="rank">Re-rank results</button>}
      <button className="btn sun" value="search"><Radio/>Search events</button></div>
  </form>
}

export function Calendar({events,open}) {
  const [month,set] = useState(()=>new Date((events.map(e=>e.start_date).sort()[0] || new Date().toISOString().slice(0,10)).slice(0,7)+'-01T12:00:00'))
  const shift = n=>set(new Date(month.getFullYear(),month.getMonth()+n,1,12))
  const pad = (month.getDay()+6)%7
  const last = new Date(month.getFullYear(),month.getMonth()+1,0).getDate()
  const prefix = month.getFullYear()+'-'+String(month.getMonth()+1).padStart(2,'0')+'-'
  const [active,choose]=useState('')
  const on = date=>events.filter(e=>e.start_date<=date && (e.end_date||e.start_date)>=date)
  return <section className="calendar panel">
    <header className="between"><button aria-label="Previous month" onClick={()=>shift(-1)}><ChevronLeft/></button>
      <h3>{month.toLocaleString('en-IN',{month:'long',year:'numeric'})}</h3><button aria-label="Next month" onClick={()=>shift(1)}><ChevronRight/></button></header>
    <div className="days">{['Mon','Tue','Wed','Thu','Fri','Sat','Sun'].map(d=><b key={d}>{d}</b>)}
      {Array.from({length:Math.ceil((last+pad)/7)*7},(_,i)=>{
        const n=i-pad+1, date=prefix+String(n).padStart(2,'0'), list=on(date)
        return n<1||n>last?<div key={i}/>:<div key={i} className={date===active?'active':''}>
          <button className="date" onClick={()=>choose(date)}>{n}{list.length>0 && <span>{list.length}</span>}</button>
          {list.map(e=><button key={e.id} className="calEvent" onClick={()=>open(e.id)}>{e.name}</button>)}
        </div>
      })}
    </div>
    <div className="agenda"><h3>{active.startsWith(prefix)?day(active):'This month'}</h3>
      {(active.startsWith(prefix)?on(active):events.filter(e=>e.start_date<=prefix+'31'&&(e.end_date||e.start_date)>=prefix+'01')).slice().sort((a,b)=>a.start_date.localeCompare(b.start_date)).map(e=>
        <button className="between" key={e.id} onClick={()=>open(e.id)}>{day(e.start_date)} · {e.name}<ChevronRight/></button>)}
      <p className="note">Select a day to see its events.</p>
    </div>
  </section>
}
