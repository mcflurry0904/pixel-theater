import {icon} from './icons.js'
import {stage,positionsFor} from './stage.js'

import {$, kinds, paletteName, qualityTip, slotName, request, slotEndpoint, download} from './ui.js'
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

function workTitle(prompt) {
  if (!prompt || /^([a-z0-9]+_)+[a-z0-9]+$/i.test(prompt)) return '未命名作品'
  if (prompt==='手工素材订单') return '手绘作品'
  return prompt.replace(/ · tile$/, ' · 平铺').replace(/ · animation$/, ' · 动画')
}

function createdAt(value) {
  if (!value) return ''
  const date=new Date(value)
  if (!Number.isFinite(date.getTime())) return ''
  const minutes=Math.floor((Date.now()-date)/60000)
  if (minutes>=0 && minutes<60) return minutes ? minutes+' 分钟前' : '刚刚'
  if (minutes>=60 && minutes<1440) return Math.floor(minutes/60)+' 小时前'
  return date.toLocaleString('zh-CN',{dateStyle:'medium',timeStyle:'short'})
}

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
  const main=document.querySelector('main')
  main.setAttribute('aria-busy','true')
  try {
    const {spec,meta} = await (await api('/'+id)).json()
    for (const slot of spec.slots) slot.label=slotName(slot)
    // Avoid flooding the local server when a long sequence has many takes.
    for (let i=0;i<meta.candidates.length && loadId===requestId;i+=16)
      await Promise.all(meta.candidates.slice(i,i+16).map(prepare))
    if (loadId !== requestId) return
    current = initState(spec,meta)
    if ($('order').classList.contains('inline')) $('order').close()
    $('empty').hidden = true
    main.hidden = false
    main.classList.toggle('solo',spec.slots.length===1)
    $('concept').textContent = $('concept').title = workTitle(spec.prompt)

    $('view').textContent = spec.perspective==='side_view' ? '侧视图' : '俯视图'
    $('palette-name').textContent = paletteName(spec.palette_id || spec.palette)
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
    document.querySelector('.pool').scrollTop=0
    renderLayers()
    screen.load(current)
    history.replaceState(null,'','#'+id)
    window.scrollTo(0,0)
    save()
  } catch(error) {
    if (loadId!==requestId) return
    if (current) message(error.message,true)
    else {
      $('empty').hidden=false
      $('empty').textContent=error.message
    }
  } finally {
    if (loadId===requestId) main.removeAttribute('aria-busy')
  }
}
async function historyList(initial=false) {
  const panel = $('records')
  panel.textContent = '读取中…'
  try {
    const runs = await (await api('')).json()
    panel.replaceChildren()
    if (!runs.length) {
      panel.textContent = '还没有作品，试试新建创作吧。'
      if (initial) {
        $('empty').hidden=true
        startOrder()
      }
      return
    }
    for (const run of runs) {
      const btn = document.createElement('button')
      btn.innerHTML = '<strong></strong><small></small>'
      btn.querySelector('strong').textContent = workTitle(run.prompt)
      btn.querySelector('small').textContent = [createdAt(run.started_at),run.count+' 张',
        {running:'绘制中',failed:'未完成',draft:'草稿'}[run.status]].filter(Boolean).join(' · ')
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
  if (w>140 || h>128) {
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
        <small>${entry ? kinds[slot.kind]+' · 第 '+entry.index+' 张' : '还没有画稿'}</small></span></button>
      <span class="row layer-tools">
        <button class="next">${icon('swap')}</button>
        <button class="eye">${icon(hidden?'hidden':'eye')}</button>
      </span>`
    row.querySelector('.name').textContent = label
    row.querySelector('.choose').title = slot.label
    row.querySelector('.eye').title = `${hidden?'显示':'隐藏'}${label}（仅预览）`
    row.querySelector('.next').title = `切换${label}的下一张画稿`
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
    row.querySelector('.next').hidden = choices.length < 2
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
  const source={library:'来自资产库',imported:'导入',edited:'微修',resized:'改尺寸'}[entry.source_type]
  btn.innerHTML = '<span class="art"></span><span class="stats row">'+
    '<span class="tag"></span><span class="dimensions"></span><span class="picked">'+icon('check')+'</span></span>'
  const stats=btn.querySelector('.stats')
  stats.querySelector('.tag').textContent='第 '+entry.index+' 张'+(source?' · '+source:'')
  const tip=qualityTip(entry.img?qa:null)
  if (entry.img) {
    thumbnail(entry,btn.querySelector('.art'))
    const {width,height}=qa.logical_size
    stats.querySelector('.dimensions').textContent=width+'×'+height+
      (qa.unique_colors?' · '+qa.unique_colors.count+' 色':'')
  }
  if (tip || entry.warnings?.length) {
    const flag=document.createElement('span')
    flag.className='qa-warning'
    flag.textContent=tip || '已改用颜色抠图，请检查轮廓'
    stats.append(flag)
  }
  btn.title=slot.label+' · 第 '+entry.index+' 张'
  btn.onclick = () => select(entry)
  const wrap=document.createElement('div')
  wrap.className='card-wrap'
  wrap.append(btn)
  const tools=document.createElement('div')
  tools.className='card-tools'
  function action(name,symbol,label,open) {
    const button=document.createElement('button')
    button.className=name
    button.dataset.index=entry.index
    button.title=btn.title+' · '+label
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
  const check=picked.length-pass
  $('summary').textContent = check ? check+' 张需要调整' :
    pass===needed ? '' : total ? '还差 '+(needed-pass)+' 项' : '先画一张，或上传图片'
  $('summary').classList.toggle('error',pass!==picked.length)
  for (const id of ['export','commit','atlas']) {
    $(id).disabled=pass!==needed || $(id).hasAttribute('aria-busy')
    $(id).title=pass!==needed?'请先为每项素材选好一张可用的画稿':$(id).querySelector('span').firstChild.textContent
  }
}

function filter() {
  const query=$('filter').value.trim().toLowerCase()
  let shown=0
  for (const slot of current.spec.slots) {
    const hidden=!(slot.label+kinds[slot.kind]).toLowerCase().includes(query)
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
      <button class="reroll">${icon('spark')}再画一张</button></div>
      <div class="dropzone"><small></small>
        <div class="empty-actions">
          <button class="primary generate-empty">${icon('spark')}画一张</button>
          <button class="button upload-empty">${icon('upload')}上传 PNG</button>
        </div>也可以拖入 PNG
      </div><div class="cards"></div>`
    const title=section.querySelector('h3'),reroll=section.querySelector('.reroll')
    title.textContent=label
    title.title=label
    reroll.title='再画一张'+label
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
  const kept=old && current.picks[slot.id]===old?'，已保留原来的选择':''
  const {width,height}=entry.qa.logical_size
  const tip=qualityTip(entry.img?entry.qa:null)
  if (action==='reroll' || tip) requestAnimationFrame(()=>{
    if (run===current) item.scrollIntoView({block:'nearest'})
  })
  message(slot.label+(tip?' · '+tip:action==='resize'?'已调整到 '+width+'×'+height:'已添加第 '+entry.index+' 张')+kept,Boolean(tip))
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
        if (file.size>24*1024*1024) throw Error('图片太大，请上传不超过 24 MB 的 PNG')
        const png=await new Promise((resolve,reject)=>{
          const reader=new FileReader()
          reader.onload=()=>resolve(reader.result.split(',')[1])
          reader.onerror=()=>reject(Error('图片打不开，请换一张 PNG'))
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
  const entry=current.picks[slot.id]
  const empty=!entry
  $('roll-title').textContent = empty?'画一张':'再画一张'
  $('roll-name').textContent=slot.label
  $('roll-art').replaceChildren()
  $('roll-art').hidden=empty
  if (entry) thumbnail(entry,$('roll-art'))
  $('confirm').querySelector('span').textContent=empty?'画一张':'再画一张'
  $('roll-meta').textContent = [kinds[slot.kind],paletteName(current.spec.palette_id),slot.logical_size.join('×')].join(' · ')
  $('roll-advanced').open=false
  $('roll-note').value=''
  $('roll-note').placeholder = ({
    background:'比如，让天空变成粉色的晚霞…',
    character:'比如，换成红色帽子，动作更夸张一点…',
    tile:'比如，在石缝里加一些青苔…'
  })[slot.kind] || '比如，颜色暖一点，轮廓更圆润…'
  $('prompt').value = entry?.prompt || slot.prompt || slot.description || slot.label
  $('roll-msg').classList.remove('error')
  $('roll-msg').textContent = '将使用 1 张绘画额度。'+(empty?'':'保留原图和当前选择。')
  $('roll').showModal()
  $('roll-form').scrollTop=0
}
$('close').onclick = $('cancel').onclick = () => $('roll').close()
$('roll').oncancel = e => { if (pending) e.preventDefault() }
$('restore').onclick = () => $('prompt').value=rollingSlot.prompt || rollingSlot.description || rollingSlot.label
function busy(value) {
  pending = value
  for (const control of $('roll').querySelectorAll('button,textarea,select')) control.disabled=value
  $('confirm').classList.toggle('loading',value)
  $('confirm').querySelector('span').textContent = value?'正在绘制…':
    rollingRun.picks[rollingSlot.id]?'再画一张':'画一张'
}
$('roll-form').onsubmit = async e => {
  e.preventDefault()
  if (pending) return
  const base=$('prompt').value.trim(), note=$('roll-note').value.trim()
  const prompt=note?base+'\n\n'+note:base
  if (!base || [...prompt].length>8192) {
    $('roll-msg').classList.add('error')
    $('roll-msg').textContent=base?'描述太长，请精简后再试。':'请填写底层提示词，或点击「恢复原词」。'
    $('roll-advanced').open=true
    return
  }
  busy(true)
  $('roll-msg').classList.remove('error')
  $('roll-msg').textContent = '正在绘制，请稍等片刻…'
  try {
    const run = rollingRun, slot = rollingSlot
    const {masters,idle}=run.spec.layout
    const master=masters?.[slot.id] || idle
    const payload={prompt,idle_index:run.picks[master]?.index}
    const chosenProvider=$('roll-provider').value
    if (chosenProvider) payload.provider=chosenProvider
    await append(run,slot,'reroll',payload)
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
  button.querySelector('span').textContent = '正在保存…'
  try {
    const response = await api('/'+run.meta.run_id+'/commit',{selected:selections(),positions:run.positions})
    const result = await response.json()
    message(result.created?'已存入资产库，新增 '+result.uploaded+' 张':'这组素材已在库中，无需重复保存')
  } catch(error) {message(error.message,true)}
  finally {
    button.removeAttribute('aria-busy')
    button.querySelector('span').textContent = '存入资产库'
    summary()
  }
}

function fileName(suffix) {
  const title=$('concept').textContent.replace(/[^\p{L}\p{N} -]/gu,'').slice(0,26).trim()
  return (title || '我的作品')+' · '+suffix
}

$('save-stage').onclick=async()=>{
  const name=fileName('舞台.png')
  try {
    const png=await screen.snapshot()
    if (!png) throw Error()
    download(png,name)
    message('舞台已保存为 PNG 图片')
  } catch {
    message('图片没能保存，请缩小舞台显示倍数后重试。',true)
  }
}

$('export-toggle').onclick=()=>pop('export-toggle','exports',$('exports').hidden)
for (const format of ['export','atlas']) {
  const button=$(format)
  button.onclick=async()=>{
    closePopovers()
    const run=current, name=fileName(format==='atlas'?'游戏精灵图.zip':'素材包.zip')
    button.disabled=true
    button.setAttribute('aria-busy','true')
    button.classList.add('loading')
    try {
      const response=await api('/'+run.meta.run_id+'/'+format,{selected:selections(),positions:run.positions})
      download(await response.blob(),name)
      message(format==='atlas'?'游戏精灵图已导出':'素材包已下载，含 '+run.spec.slots.length+' 张图片和配色')
    } catch(error) {message(error.message,true)}
    finally {
      button.removeAttribute('aria-busy')
      button.classList.remove('loading')
      summary()
    }
  }
}
const libraryReady=library(append,()=>current,getStyles)
const startOrder=orders(openRun,getStyles,libraryReady)
historyList(true)
