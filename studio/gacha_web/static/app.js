import {icon} from './icons.js'
import {stage,positionsFor} from './stage.js'

const $ = id => document.getElementById(id)
const slotTitle = slot => `${slot.label} · ${slot.id}`
const slotSection = id => $('slot-'+id)
const pad = n => String(Number(n)).padStart(2,'0')
let current, timer, requestId = 0, pending = false, rollingSlot, rollingRun
const screen = stage(refresh => {
  if (refresh) renderLayers()
  save()
})

async function api(path, body) {
  const r = await fetch('/api/runs'+path, body ? {
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)
  } : {})
  if (!r.ok) {
    const detail = (await r.json().catch(()=>({}))).detail
    throw Error(typeof detail === 'string' ? detail : '请求失败，请检查批次数据和输入')
  }
  return r
}
function message(text, error=false) {
  $('toast').hidden = false
  $('toast').classList.toggle('error',error)
  $('toast').textContent = text
  clearTimeout(timer)
  timer = setTimeout(() => $('toast').hidden=true, error ? 5800 : 2600)
}
function pop(button,panel,show) {
  $(panel).hidden = !show
  $(button).setAttribute('aria-expanded',show)
}
function closePopovers() {
  pop('history','run-list',false)
  pop('palette','swatch-list',false)
}
document.addEventListener('keydown', e => {if(e.key==='Escape') closePopovers()})
document.addEventListener('click', e => {
  if (!e.target.closest('.history-wrap')) pop('history','run-list',false)
  if (!e.target.closest('#palette,#swatch-list')) pop('palette','swatch-list',false)
})

function selections() {
  return Object.fromEntries(current.spec.slots.map(({id}) => [id,current.picks[id]?.index]))
}
function save() {
  try {
    localStorage.setItem('gacha:'+current.meta.run_id, JSON.stringify({
      selected:selections(),positions:current.positions,active:current.active
    }))
  } catch { /* Selection still works in a private session. */ }
}

async function prepare(entry) {
  if (!entry.image_url || !entry.qa) return
  const img = new Image()
  img.src = entry.image_url
  try {
    await img.decode()
    entry.img = img
  } catch {entry.img = null}
}

function initState(spec,meta) {
  let saved
  try {saved=JSON.parse(localStorage.getItem('gacha:'+meta.run_id))} catch {}
  const picks = Object.create(null), positions = positionsFor(spec)
  for (const {id} of spec.slots) {
    const cards = meta.candidates.filter(c => c.slot===id && c.img)
    picks[id] = cards.find(c=>c.index===saved?.selected?.[id])
      ?? cards.find(c=>c.pixel_path===meta.selected?.[id])
      ?? cards.find(c=>c.qa.passed) ?? cards[0]
    const pos = saved?.positions?.[id]
    if (positions[id] && Number.isInteger(pos?.x) && Number.isInteger(pos?.y)) positions[id]=pos
  }
  const active = spec.slots.some(s=>s.id===saved?.active) ? saved.active : spec.layout.idle
  const size = spec.slots.find(s=>s.id===spec.layout.background).logical_size
  return {meta,spec,picks,positions,active,size,hidden:new Set()}
}

async function openRun(id) {
  const loadId = ++requestId
  closePopovers()
  try {
    const {spec,meta} = await (await api('/'+id)).json()
    await Promise.all(meta.candidates.map(prepare))
    if (loadId !== requestId) return
    current = initState(spec,meta)
    $('empty').hidden = true
    document.querySelector('main').hidden = false
    $('concept').textContent = $('concept').title = spec.prompt
    $('size').textContent = current.size.join(' × ')
    $('view').textContent = spec.perspective==='side_view' ? '侧视图' : '俯视图'
    $('palette-name').textContent = spec.palette
    const colors = spec.palette_colors
    $('swatch-list').replaceChildren()
    $('strip').replaceChildren()
    colors.forEach((color,i) => {
      const chip = document.createElement('span')
      chip.style.backgroundColor = color
      chip.title = color
      $('swatch-list').append(chip)
      if (i % Math.ceil(colors.length/10)===0) {
        const small = document.createElement('i')
        small.style.backgroundColor = color
        $('strip').append(small)
      }
    })
    renderDeck()
    renderLayers()
    screen.load(current)
    history.replaceState(null,'','#'+id)
    save()
  } catch(error) {
    if (current) message(error.message,true)
    else $('empty').textContent = error.message
  }
}
async function historyList(initial=false) {
  const panel = $('records')
  panel.textContent = '读取中…'
  try {
    const runs = await (await api('')).json()
    panel.replaceChildren()
    if (!runs.length) {
      panel.textContent = '暂无批次'
      if (initial) $('empty').textContent = '未找到可用批次。请先用 studio.pack_gen 生成套图，再刷新历史批次。'
      return
    }
    for (const run of runs) {
      const btn = document.createElement('button')
      btn.innerHTML = '<strong></strong><small></small>'
      btn.querySelector('strong').textContent = run.prompt
      btn.querySelector('small').textContent = `${run.run_id} · ${run.provider} · ${run.count} 张`
      btn.setAttribute('aria-current',current?.meta.run_id===run.run_id)
      btn.onclick = () => openRun(run.run_id)
      panel.append(btn)
    }
    if (initial || !current) {
      const match = runs.find(r=>r.run_id===location.hash.slice(1)) || runs.find(r=>r.status==='completed') || runs[0]
      await openRun(match.run_id)
    }
  } catch(error) {
    panel.textContent = error.message
    if (initial) $('empty').textContent = error.message
  }
}
$('history').onclick = () => {
  const show = $('run-list').hidden
  pop('history','run-list',show)
  if (show) historyList()
}
$('refresh').onclick = () => historyList()
$('palette').onclick = () => pop('palette','swatch-list',$('swatch-list').hidden)

function thumbnail(entry, target, small=false) {
  if (!entry?.img) {target.textContent='—';return}
  const img = entry.img.cloneNode()
  img.alt = ''
  const {naturalWidth:w,naturalHeight:h} = entry.img
  if (entry.slot===current.spec.layout.background) {
    img.className='bg'
  } else {
    // Fit whole logical pixels in the preview, including tiny props.
    const scale = small ? Math.max(1,Math.min(4,Math.floor(42/Math.max(w,h)))) :
      Math.max(1,Math.min(10,Math.floor(128/h),Math.floor(140/w)))
    img.width = w*scale
    img.height = h*scale
  }
  target.prepend(img)
}

function renderLayers() {
  const list = $('layer-list')
  list.replaceChildren()
  for (const slot of current.spec.slots) {
    const {id,label} = slot, entry = current.picks[id]
    const choices = current.meta.candidates.filter(c=>c.slot===id && c.img)
    const row = document.createElement('div')
    const hidden = current.hidden.has(id)
    row.dataset.slot = id
    row.className = 'row layer'+(id===current.active?' active':'')+(hidden?' off':'')
    row.innerHTML = `<button class="choose" aria-pressed="${id===current.active}">
        <span class="layer-thumb"></span><span><span class="name"></span>
        <small>${entry ? '候选 '+pad(entry.index) : '未选择'}</small></span></button>
      <span class="row layer-tools">
        <button class="next">${icon('swap')}</button>
        <button class="eye">${icon(hidden?'hidden':'eye')}</button>
      </span>`
    row.querySelector('.name').textContent = label
    row.querySelector('.choose').title = slotTitle(slot)
    row.querySelector('.eye').title = `${hidden?'显示':'隐藏'}${label}（仅预览）`
    row.querySelector('.next').title = `切换${label}的下一张候选`
    thumbnail(entry,row.querySelector('.layer-thumb'),true)
    row.querySelector('.choose').onclick = () => {
      current.active=id
      renderLayers()
      screen.draw()
      save()
    }
    row.querySelector('.eye').onclick = () => {
      if (hidden) current.hidden.delete(id)
      else current.hidden.add(id)
      renderLayers()
      screen.draw()
    }
    row.querySelector('.next').disabled = choices.length < 2
    row.querySelector('.next').onclick = () => {
      const next = choices[(choices.indexOf(entry)+1)%choices.length]
      select(next)
    }
    list.append(row)
  }
}

function select(entry) {
  const id = entry.slot
  current.picks[id] = entry
  current.hidden.delete(id)
  current.active = id
  for (const item of slotSection(id).querySelectorAll('.card')) {
    item.setAttribute('aria-pressed', Number(item.dataset.index) === entry.index)
  }
  renderLayers()
  summary()
  screen.draw()
  save()
}

function card(entry,slot) {
  const btn = document.createElement('button')
  const qa = entry.qa
  btn.className='card'
  btn.dataset.index = entry.index
  btn.disabled = !entry.img
  btn.setAttribute('aria-pressed',current.picks[entry.slot]===entry)
  btn.innerHTML = `<span class="art">
    <span class="badge">#${pad(entry.index)}</span><span class="picked">${icon('check')}</span></span>
    <span class="stats row"></span>`
  if (entry.img) {
    thumbnail(entry,btn.querySelector('.art'))
    const stats = btn.querySelector('.stats')
    stats.innerHTML = `<strong class="${qa.passed?'':'fail'}">${qa.passed?'PASS':'FAIL'}</strong>
      <span class="dims"></span><span class="colors"></span>
      <small class="${qa.mixels_warning?'fail':''}">Mixels ${qa.mixels_warning?'警告':'✓'}</small>`
    stats.querySelector('.dims').textContent = qa.logical_size.width+'×'+qa.logical_size.height
    stats.querySelector('.colors').textContent = qa.unique_colors.count+' 色'
    btn.title = `${slotTitle(slot)} · 候选 ${entry.index} · Mixels ${qa.mixels_warning?'警告':'无告警'} · 半透明像素 ${qa.semi_transparent_pixels}`
  } else btn.querySelector('.stats').textContent = '图像或质检文件不可用'
  btn.onclick = () => select(entry)
  return btn
}

function summary() {
  const total = current.meta.candidates.length
  const needed = current.spec.slots.length
  const picked = Object.values(current.picks).filter(Boolean)
  const pass = picked.filter(entry=>entry.qa.passed).length
  $('count').textContent = total+' 张'
  $('summary').textContent = `已选 ${picked.length} / ${needed}　·　${pass===needed?'全部通过 QA':pass+' 张通过 QA'}`
  $('summary').classList.toggle('error',pass!==needed)
  $('export').disabled = picked.length!==needed
  $('commit').disabled = picked.length!==needed || $('commit').hasAttribute('aria-busy')
}

function renderDeck() {
  $('deck').replaceChildren()
  for (const slot of current.spec.slots) {
    const {id,kind,label,state} = slot
    const symbol = kind==='background' ? 'view' : kind==='prop' ? 'box' : state==='reaction' ? 'spark' : 'person'
    const section = document.createElement('section')
    section.id = 'slot-'+id
    section.dataset.slot = id
    section.innerHTML = `<div class="row slot-head">${icon(symbol)}<h3></h3>
      <button class="reroll">${icon('dice')}重抽 1 张</button></div>`
    const title = section.querySelector('h3'), reroll = section.querySelector('button')
    title.textContent = label
    title.title = slotTitle(slot)
    reroll.title = '编辑提示词并重抽'+label
    reroll.onclick = () => showRoll(slot)
    for (const entry of current.meta.candidates.filter(c=>c.slot===id)) section.append(card(entry,slot))
    $('deck').append(section)
  }
  summary()
}

function showRoll(slot) {
  rollingRun = current
  rollingSlot = slot
  $('roll-title').textContent = '重抽 · '+slot.label
  $('roll-meta').textContent = [slot.id,current.meta.provider.toUpperCase(),slot.logical_size.join('×'),current.spec.palette].join('  /  ')
  $('prompt').value = current.picks[slot.id]?.prompt || slot.prompt
  $('roll-msg').classList.remove('error')
  $('roll-msg').textContent = '使用当前通道生成 1 张新候选，保留现有选卡。将消耗生图额度。'
  $('roll').showModal()
}
$('close').onclick = $('cancel').onclick = () => $('roll').close()
$('roll').oncancel = e => { if (pending) e.preventDefault() }
$('restore').onclick = () => $('prompt').value=rollingSlot.prompt
function busy(value) {
  pending = value
  for (const control of $('roll-form').elements) control.disabled=value
  $('confirm').classList.toggle('loading',value)
  $('confirm').querySelector('span').textContent = value?'正在生成…':'重抽 1 张'
}
$('roll-form').onsubmit = async e => {
  e.preventDefault()
  if (pending) return
  busy(true)
  $('roll-msg').classList.remove('error')
  $('roll-msg').textContent = '正在生图并执行像素质检，请勿关闭页面…'
  try {
    const run = rollingRun, slot = rollingSlot
    const result = await api(`/${run.meta.run_id}/slots/${slot.id}/reroll`,{
      prompt:$('prompt').value, idle_index:run.picks[run.spec.layout.idle]?.index
    })
    const entry = await result.json()
    await prepare(entry)
    run.meta.candidates.push(entry)
    $('roll').close()
    if (run===current) {
      const btn = card(entry,slot)
      slotSection(slot.id).append(btn)
      summary()
      renderLayers()
      btn.scrollIntoView({behavior:'smooth',block:'nearest'})
      message(`${slot.label}已追加候选 #${pad(entry.index)} · ${entry.qa.passed?'PASS':'FAIL'}，原选卡已保留`)
    }
  } catch(error) {
    $('roll-msg').classList.add('error')
    $('roll-msg').textContent = error.message
  } finally {busy(false)}
}

async function libraryStatus() {
  try {
    const response = await fetch('/api/library/status')
    if (response.ok && (await response.json()).configured) $('commit').hidden = false
  } catch { /* Local previews and exports work independently of the library. */ }
}

$('commit').onclick = async () => {
  const run = current, button = $('commit')
  button.disabled = true
  button.setAttribute('aria-busy','true')
  button.querySelector('span').textContent = '正在入库…'
  try {
    const response = await api('/'+run.meta.run_id+'/commit',{selected:selections(),positions:run.positions})
    const result = await response.json()
    message('套图已入库'+(result.pack_id ? ' · '+result.pack_id : ''))
  } catch(error) {message(error.message,true)}
  finally {
    button.removeAttribute('aria-busy')
    button.querySelector('span').textContent = '入库到资产库'
    summary()
  }
}

$('export').onclick = async () => {
  const run = current
  const button = $('export')
  button.disabled = true
  button.querySelector('span').textContent = '打包中…'
  try {
    const response = await api('/'+run.meta.run_id+'/export',{selected:selections(),positions:run.positions})
    const blob = await response.blob()
    const a = document.createElement('a')
    a.download = response.headers.get('Content-Disposition')?.match(/filename="([^"]+)"/)?.[1] || 'pixel-pack.zip'
    a.href = URL.createObjectURL(blob)
    a.click()
    setTimeout(()=>URL.revokeObjectURL(a.href),30000)
    message(`已导出 ${run.spec.slots.length} 张定稿图、调色板与 manifest.json`)
  } catch(error) {message(error.message,true)}
  finally {button.querySelector('span').textContent='导出定稿套图';summary()}
}
historyList(true)
libraryStatus()
