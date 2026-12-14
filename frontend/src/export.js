function download(content, type, name) {
  const url = URL.createObjectURL(new Blob([content], { type }))
  const a = document.createElement('a')
  a.href = url
  a.download = 'EventRadar-' + name
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function csv(rows) {
  const fields = ['name', 'source', 'start_date', 'end_date', 'mode', 'region', 'venue', 'registration_deadline',
    'registration_status', 'registration_fee', 'eligibility_status', 'eligibility_reason', 'score',
    'event_url', 'registration_url', 'retrieved_at']
  const cell = v => {
    const s = String(v ?? '')
    return '"' + (/^\s*[=+\-@]/.test(s) ? "'" : '') + s.replaceAll('"', '""') + '"'
  }
  return [fields.join(','), ...rows.map(e => fields.map(f => cell(e[f])).join(','))].join('\r\n')
}

export function ics(rows) {
  const escape = s => s.replaceAll('\\','\\\\').replaceAll('\r','').replaceAll('\n','\\n').replace(/[,;]/g,'\\$&')
  const stamp = new Date().toISOString().replace(/[-:]/g,'').split('.')[0]+'Z'
  const fold = line => {
    let n = 0, out = ''
    for (const ch of line) {
      const len = new TextEncoder().encode(ch).length
      if (n + len > 75) { out += '\r\n '; n = 1 }
      n += len
      out += ch
    }
    return out
  }
  const lines = ['BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//VIT EventRadar//EN','CALSCALE:GREGORIAN']
  for (const e of rows) {
    const end = new Date((e.end_date || e.start_date) + 'T00:00:00Z')
    end.setUTCDate(end.getUTCDate()+1)
    lines.push('BEGIN:VEVENT', 'UID:'+e.id+'@eventradar.local', 'DTSTAMP:'+stamp,
      'DTSTART;VALUE=DATE:'+e.start_date.replaceAll('-',''),
      'DTEND;VALUE=DATE:'+end.toISOString().slice(0,10).replaceAll('-',''),
      'SUMMARY:'+escape(e.name), 'LOCATION:'+escape(e.venue || e.region || e.mode || ''),
      'URL:'+e.event_url, 'DESCRIPTION:'+escape(e.event_url), 'END:VEVENT')
  }
  return [...lines,'END:VCALENDAR',''].map(fold).join('\r\n')
}

export function exportRows(rows, format) {
  if (format === 'csv') download('\uFEFF'+csv(rows), 'text/csv;charset=utf-8', 'events.csv')
  else if (format === 'ics') download(ics(rows), 'text/calendar;charset=utf-8', 'calendar.ics')
  else download(JSON.stringify(rows,null,2), 'application/json', 'events.json')
}
