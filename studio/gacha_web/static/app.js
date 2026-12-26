import {icon} from './icons.js'
import {stage,positionsFor} from './stage.js'

import {$, pad, kinds, request, slotEndpoint, download} from './ui.js'
import {editor, resizeDialog} from './editor.js'
import {orders} from './orders.js'
import {library} from './library.js'

const edit=editor(append)
const resize=resizeDialog(append,getStyles)
let styles
async function getStyles() {
  return styles ??= await (await request('/styles')).json()
}
const api=(path,body)=>request('/runs'+path,body)

const slotTitle = slot => `${slot.label} · ${slot.id}`
const slotSection = id => $('slot-'+id)
let current, timer, requestId = 0, pending = false, rollingSlot, rollingRun
const screen = stage(refresh => {
  if (refresh) renderLayers()
  save()
})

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
  pop('export-toggle','exports',false)
  pop('palette','swatch-list',false)
}
document.addEventListener('keydown', e => {if(e.key==='Escape') closePopovers()})
document.addEventListener('click', e => {
  if (!e.target.closest('.export-wrap')) pop('export-toggle','exports',false)
  if (!e.target.closest('.history-wrap')) pop('history','run-list',false)
  if (!e.target.closest('#palette,#swatch-list')) pop('palette','swatch-list',false)
})

function selections() {
  return Object.fromEntries(current.spec.slots.map(({id}) => [id,current.picks[id]?.index]))
}
function save() {
  try {
    // Use the last placement grid so switching back after a reload is lossless.
    const {positions,size}=current.basis || current
    localStorage.setItem('gacha:'+current.meta.run_id, JSON.stringify({
      selected:selections(),positions,size,active:current.active
    }))
  } catch { /* Selection still works in a private session. */ }
}

async function prepare(entry) {
  if (!entry.qa || !entry.image_url?.startsWith('/api/runs/')) return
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
  const slotMap=new Map(spec.slots.map(slot=>[slot.id,slot]))
  const bySlot=new Map(spec.slots.map(slot=>[slot.id,[]]))
  for (const entry of meta.candidates) bySlot.get(entry.slot)?.push(entry)
  for (const {id} of spec.slots) {
    const cards=bySlot.get(id).filter(c=>c.img)
    picks[id] = cards.find(c=>c.index===saved?.selected?.[id])
      ?? cards.find(c=>c.pixel_path===meta.selected?.[id])
      ?? cards.find(c=>c.qa.passed) ?? cards[0]
    const pos = saved?.positions?.[id]
    if (positions[id] && Number.isInteger(pos?.x) && Number.isInteger(pos?.y)) positions[id]=pos
  }
  const active=slotMap.has(saved?.active)?saved.active:spec.layout.idle||spec.slots[0].id
  const size=spec.layout.background && Array.isArray(saved?.size) && saved.size.length===2 &&
    saved.size.every(n=>Number.isInteger(n) && n>0 && n<=512) ? saved.size : spec.layout.size
  return {meta,spec,picks,positions,active,size,slotMap,bySlot,hidden:new Set()}
}

async function openRun(id) {
  const loadId = ++requestId
  closePopovers()
  try {
    const {spec,meta} = await (await api('/'+id)).json()
    // Avoid flooding the local server when a long sequence has many takes.
    for (let i=0;i<meta.candidates.length && loadId===requestId;i+=16)
      await Promise.all(meta.candidates.slice(i,i+16).map(prepare))
    if (loadId !== requestId) return
    current = initState(spec,meta)
    if ($('order').classList.contains('inline')) $('order').close()
    $('empty').hidden = true
    document.querySelector('main').hidden = false
    $('concept').textContent = $('concept').title = spec.prompt

    $('view').textContent = spec.perspective==='side_view' ? '侧视图' : '俯视图'
    $('palette-name').textContent = spec.palette_id || spec.palette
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
    else {
      $('empty').hidden=false
      $('empty').textContent=error.message
    }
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
      if (initial) {
        $('empty').hidden=true
        startOrder()
      }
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
  if (current.slotMap.get(entry.slot)?.kind==='background') {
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
  const scroll=[list.scrollLeft,list.scrollTop]
  list.replaceChildren()
  for (const slot of current.spec.slots) {
    const {id,label} = slot, entry = current.picks[id]
    const choices=current.bySlot.get(id).filter(c=>c.img)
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
      screen.focus()
      save()
    }
    row.querySelector('.eye').onclick = () => {
      if (hidden) current.hidden.delete(id)
      else current.hidden.add(id)
      renderLayers()
      if ($('mode').value!=='scene') {
        $('mode').value='scene'
        $('mode').onchange()
      } else screen.draw()
    }
    row.querySelector('.next').disabled = choices.length < 2
    row.querySelector('.next').onclick = () => {
      const next = choices[(choices.indexOf(entry)+1)%choices.length]
      select(next)
    }
    list.append(row)
  }
  list.scrollTo(...scroll)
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
  screen.focus()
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
    const warnings=[qa.cutout_warning && '轮廓未抠净，请重抽或微修',entry.warnings?.[0]]
    for (const text of warnings.filter(Boolean)) {
      const flag=document.createElement('span')
      flag.className='qa-warning'
      flag.textContent=text
      stats.append(flag)
    }
    btn.title = `${slotTitle(slot)} · 候选 ${entry.index} · Mixels ${qa.mixels_warning?'警告':'无告警'} · 半透明像素 ${qa.semi_transparent_pixels}`
  } else btn.querySelector('.stats').textContent = '图像或质检文件不可用'
  btn.onclick = () => select(entry)
  const wrap=document.createElement('div')
  wrap.className='card-wrap'
  wrap.append(btn)
  const source={library:'库',imported:'导入',edited:'微修',resized:'改尺寸'}[entry.source_type]
  if (source) btn.querySelector('.badge').append(' · '+source)
  const tools=document.createElement('div')
  tools.className='card-tools'
  function action(name,symbol,label,open) {
    const button=document.createElement('button')
    button.className=name
    button.dataset.index=entry.index
    button.title=label+' · '+slot.label+' #'+entry.index
    button.innerHTML=icon(symbol)+label
    button.onclick=()=>open(current,slot,entry)
    tools.append(button)
  }
  if (entry.raw_path) action('resize','frame','改尺寸',resize)
  if (entry.img) action('edit','pencil','微修',edit)
  if (tools.childElementCount) wrap.append(tools)
  return wrap
}

function summary() {
  const total = current.meta.candidates.length
  const needed = current.spec.slots.length
  const picked = Object.values(current.picks).filter(Boolean)
  const pass = picked.filter(entry=>entry.qa.passed).length
  $('count').textContent = total+' 张'
  $('summary').textContent = total ? `已选 ${picked.length} / ${needed}　·　${pass===needed?'全部通过 QA':pass+' 张通过 QA'}` :
    '请生成候选或上传 PNG'
  $('summary').classList.toggle('error',pass!==picked.length)
  for (const id of ['export','commit','atlas']) {
    $(id).disabled=pass!==needed || $(id).hasAttribute('aria-busy')
  }
}

function filter() {
  const query=$('filter').value.trim().toLowerCase()
  let shown=0
  for (const slot of current.spec.slots) {
    const hidden=!slotTitle(slot).toLowerCase().includes(query)
    slotSection(slot.id).hidden=hidden
    if (!hidden) shown++
  }
  $('deck').classList.toggle('wide-pool',shown<=2)
  $('no-slots').hidden=shown>0
}
$('filter').oninput=filter

function renderDeck() {
  $('deck').replaceChildren()
  $('filter').hidden=current.spec.slots.length<6
  $('filter').value=''
  for (const slot of current.spec.slots) {
    const {id,kind,label}=slot
    const symbol={background:'view',character:'person',prop:'box',tile:'grid',
      ui:'frame',icon:'spark',overlay:'layers',vfx:'spark'}[kind]
    const section=document.createElement('section')
    section.id='slot-'+id
    section.dataset.slot=id
    section.innerHTML=`<div class="row slot-head">${icon(symbol)}<h3></h3>
      <button class="upload icon" title="导入 PNG">${icon('upload')}</button>
      <input hidden class="upload-input" type="file" accept="image/png" multiple>
      <button class="reroll">${icon('dice')}重抽 1 张</button></div>
      <div class="dropzone"><small></small>
        <div class="empty-actions">
          <button class="primary generate-empty">${icon('spark')}生成候选</button>
          <button class="button upload-empty">${icon('upload')}上传 PNG</button>
        </div>也可以拖入 PNG
      </div><div class="cards"></div>`
    const title=section.querySelector('h3'),reroll=section.querySelector('.reroll')
    title.textContent=label
    title.title=slotTitle(slot)
    reroll.title='编辑提示词并重抽'+label
    reroll.onclick=section.querySelector('.generate-empty').onclick=()=>showRoll(slot)
    const deck=section.querySelector('.cards')
    for (const entry of current.bySlot.get(id)) deck.append(card(entry,slot))
    section.querySelector('.dropzone').hidden=Boolean(current.picks[id])
    section.querySelector('.dropzone small').textContent=kinds[kind]+' · '+slot.logical_size.join(' × ')
    upload(current,slot,section)
    $('deck').append(section)
  }
  filter()
  summary()
}

async function append(run,slot,action,body) {
  const response=await request(slotEndpoint(run,slot)+'/'+action,body)
  const entry=await response.json()
  await prepare(entry)
  run.meta.candidates.push(entry)
  run.bySlot.get(slot.id).push(entry)
  if (run!==current) return
  const section=slotSection(slot.id), item=card(entry,slot)
  if (entry.img) section.querySelector('.dropzone').hidden=true
  section.querySelector('.cards').append(item)
  const old=run.picks[slot.id]
  if (entry.img && (!old || (action!=='reroll' && entry.qa.passed))) select(entry)
  else {summary();renderLayers()}
  const kept=old && current.picks[slot.id]===old?'，原选卡已保留':''
  const {width,height}=entry.qa.logical_size
  const dimensions=action==='resize'?' · '+width+'×'+height:''
  message(`${slot.label}已追加候选 #${pad(entry.index)}${dimensions} · ${entry.qa.passed?'PASS':'FAIL'}${kept}`,!entry.qa.passed)
  return entry
}

function upload(run,slot,section) {
  const input=section.querySelector('.upload-input')
  const button=section.querySelector('.upload')
  const emptyButton=section.querySelector('.upload-empty')
  button.onclick=emptyButton.onclick=()=>input.click()
  input.onchange=()=>{importFiles([...input.files]);input.value=''}
  section.ondragover=e=>{e.preventDefault();section.classList.add('dropping')}
  section.ondragleave=e=>{if (!section.contains(e.relatedTarget)) section.classList.remove('dropping')}
  section.ondrop=e=>{
    e.preventDefault()
    section.classList.remove('dropping')
    importFiles([...e.dataTransfer.files])
  }
  async function importFiles(files) {
    if (button.disabled) return
    button.disabled=input.disabled=emptyButton.disabled=true
    button.classList.add('loading')
    emptyButton.classList.add('loading')
    try {
      for (const file of files) {
        if (!file.name.toLowerCase().endsWith('.png')) throw Error('请上传 PNG 文件')
        if (file.size>24*1024*1024) throw Error('PNG 文件超过 24 MiB')
        const png=await new Promise((resolve,reject)=>{
          const reader=new FileReader()
          reader.onload=()=>resolve(reader.result.split(',')[1])
          reader.onerror=()=>reject(Error('无法读取图片'))
          reader.readAsDataURL(file)
        })
        await append(run,slot,'import',{png})
      }
    } catch (error) {message(error.message,true)}
    finally {
      button.disabled=input.disabled=emptyButton.disabled=false
      button.classList.remove('loading')
      emptyButton.classList.remove('loading')
    }
  }
}
for (const event of ['dragover','drop']) document.addEventListener(event,e=>{
  if (e.dataTransfer.types.includes('Files')) e.preventDefault()
})

function showRoll(slot) {
  rollingRun = current
  rollingSlot = slot
  const empty=!current.picks[slot.id]
  $('roll-title').textContent = (empty?'生成候选 · ':'重抽 · ')+slot.label
  $('confirm').querySelector('span').textContent=empty?'生成 1 张':'重抽 1 张'
  $('roll-meta').textContent = [slot.id,current.meta.provider.toUpperCase(),slot.logical_size.join('×'),current.spec.palette].join('  /  ')
  $('prompt').value = current.picks[slot.id]?.prompt || slot.prompt || slot.description || slot.label
  $('roll-msg').classList.remove('error')
  $('roll-msg').textContent = '使用当前通道生成 1 张新候选，将消耗生图额度。'+(empty?'':'现有选卡将保留。')
  $('roll').showModal()
}
$('close').onclick = $('cancel').onclick = () => $('roll').close()
$('roll').oncancel = e => { if (pending) e.preventDefault() }
$('restore').onclick = () => $('prompt').value=rollingSlot.prompt
function busy(value) {
  pending = value
  for (const control of $('roll-form').elements) control.disabled=value
  $('confirm').classList.toggle('loading',value)
  $('confirm').querySelector('span').textContent = value?'正在生成…':
    rollingRun.picks[rollingSlot.id]?'重抽 1 张':'生成 1 张'
}
$('roll-form').onsubmit = async e => {
  e.preventDefault()
  if (pending) return
  busy(true)
  $('roll-msg').classList.remove('error')
  $('roll-msg').textContent = '正在生图并执行像素质检，请勿关闭页面…'
  try {
    const run = rollingRun, slot = rollingSlot
    const {masters,idle}=run.spec.layout
    const master=masters?.[slot.id] || idle
    await append(run,slot,'reroll',{prompt:$('prompt').value,idle_index:run.picks[master]?.index})
    $('roll').close()
  } catch(error) {
    $('roll-msg').classList.add('error')
    $('roll-msg').textContent = error.message
  } finally {busy(false)}
}

$('commit').onclick = async () => {
  const run = current, button = $('commit')
  button.disabled = true
  button.setAttribute('aria-busy','true')
  button.querySelector('span').textContent = '正在入库…'
  try {
    const response = await api('/'+run.meta.run_id+'/commit',{selected:selections(),positions:run.positions})
    const result = await response.json()
    message(result.created?'新入库成功（上传 '+result.uploaded+' 张）':'库中已存在相同定稿，已去重跳过')
  } catch(error) {message(error.message,true)}
  finally {
    button.removeAttribute('aria-busy')
    button.querySelector('span').textContent = '入库到资产库'
    summary()
  }
}

$('export-toggle').onclick=()=>pop('export-toggle','exports',$('exports').hidden)
for (const format of ['export','atlas']) {
  const button=$(format)
  button.onclick=async()=>{
    closePopovers()
    const run=current
    button.disabled=true
    button.setAttribute('aria-busy','true')
    button.classList.add('loading')
    try {
      const response=await api('/'+run.meta.run_id+'/'+format,{selected:selections(),positions:run.positions})
      const name=response.headers.get('Content-Disposition')?.match(/filename="([^"]+)"/)?.[1]
      download(await response.blob(),name||format+'.zip')
      message(format==='atlas'?'已导出精灵表与 Atlas JSON':
        `已导出 ${run.spec.slots.length} 张定稿图、调色板与 manifest.json`)
    } catch(error) {message(error.message,true)}
    finally {
      button.removeAttribute('aria-busy')
      button.classList.remove('loading')
      summary()
    }
  }
}
const startOrder=orders(openRun,getStyles)
library(append,()=>current,getStyles)
historyList(true)
