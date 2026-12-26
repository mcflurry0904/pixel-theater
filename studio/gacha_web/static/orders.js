import {$, friendlyError, gridName, kinds, notice, options, paletteName, request, slotName} from './ui.js'
import {icon} from './icons.js'

const dialog=$('order')
const field=(type,label)=>'<label>'+label+'<input type="'+type+'"></label>'
const rows=()=>[...$('order-slots').children]
const intValue=id=>$(id).valueAsNumber
const error=text=>notice('order-notice',text)
const chinese=text=>/[\u3400-\u9fff]/.test(text) && !/[a-z]+_[a-z0-9]/i.test(text) ? text : ''
const actions={idle:'待机',reaction:'反应',walk:'行走',run:'奔跑',jump:'跳跃'}

// Two tiny versions of the same motif make pixel density easy to compare.
function gridSample(key) {
  const sample=document.createElement('canvas')
  sample.className='choice-grid'
  sample.width=sample.height=24
  sample.setAttribute('aria-hidden','true')
  const ctx=sample.getContext('2d')
  const lines=key==='retro' ?
    ['01100110','12111111','11111111','11111111','01111110','00111100','00011000'] :
    ['001110011100','012211111110','121111111111','121111111111','111111111111',
     '011111111110','001111111100','000111111000','000011110000','000001100000']
  const size=24/lines[0].length, top=Math.floor((24-lines.length*size)/2)
  lines.forEach((line,y)=>[...line].forEach((color,x)=>{
    if (color==='0') return
    ctx.fillStyle=color==='1'?'#ff817d':'#ffdac7'
    ctx.fillRect(x*size,y*size+top,size,size)
  }))
  return sample
}

function colorSample(key,colors) {
  const strip=document.createElement('span')
  strip.className='choice-colors'
  strip.setAttribute('aria-hidden','true')
  // Sample the actual palette, keeping neighbouring hues together.
  const indices={pico8:[2,8,9,10,11,12,1,13],endesga32:[7,8,9,11,12,17,16,23]}[key]
  const shades=indices ? indices.map(i=>colors[i]) : colors.slice(0,8)
  for (const shade of shades) {
    const swatch=document.createElement('i')
    swatch.style.backgroundColor=shade
    strip.append(swatch)
  }
  if (!shades.length) strip.innerHTML=icon('plus')
  return strip
}

function choices(id,keys,name,sample,current,select) {
  const container=$(id)
  container.replaceChildren()
  for (const key of keys) {
    const button=document.createElement('button'), text=document.createElement('span')
    button.className='choice'
    button.type='button'
    button.dataset.value=key
    button.setAttribute('aria-pressed',key===current)
    text.className='choice-name'
    text.textContent=name(key)
    button.append(sample(key),text)
    button.onclick=()=>{
      for (const other of container.children) other.setAttribute('aria-pressed',other===button)
      select(key)
    }
    container.append(button)
  }
}

export function orders(openRun,getStyles,libraryReady) {
  let styles, draft={}, busy=false, job=null, preset, palette
  const labels=new Map(), groups=new Map()
  const planText=$('plan').querySelector('span'), launchText=$('launch').querySelector('span')
  libraryReady.then(ready=>{
    if (ready) $('produce-mode').append(new Option('优先用已有素材','reuse'),new Option('只用资产库','reuse-only'))
  })

  function setBusy(value) {
    busy=value
    $('order-body').inert=value
    dialog.querySelector('[data-close]').disabled=value
  }
  dialog.oncancel=e=>{if (busy) e.preventDefault()}

  function defaults(kind, grid=preset) {
    return styles.presets[grid]?.[kind] || [32,32]
  }

  function newId(kind) {
    const ids=new Set(rows().map(el=>el.key))
    let n=1
    while (ids.has(kind+'_'+n)) n++
    return kind+'_'+n
  }

  function makeRow(item={},copyAfter=null) {
    const row=document.createElement('div')
    row.className='order-slot'
    row.innerHTML='<div class="order-top"><select aria-label="素材类型"></select>'+
      '<input aria-label="素材名称" maxlength="80" class="slot-name">'+
      '<button class="icon" title="尺寸与细节" aria-expanded="false">'+icon('down')+'</button>'+
      '<button class="icon" title="复制素材">'+icon('copy')+'</button>'+
      '<button class="icon" title="删除素材">'+icon('trash')+'</button></div>'+
      '<input aria-label="素材描述" maxlength="4096" class="slot-description">'+
      '<div class="order-bottom" hidden>'+field('number','宽')+field('number','高')+
      field('text','动作组')+field('text','动作')+field('number','帧数')+
      '<label class="check row"><input type="checkbox">精细抠图</label></div>'
    const type=row.querySelector('select')
    const [label,desc,w,h,group,state,frames,segment]=row.querySelectorAll('input')
    options(type,styles.kinds.map(k=>[k,kinds[k]||'素材']),item.kind||'icon')
    const setSize=size=>{[w.value,h.value]=size}
    setSize(item.logical_size || defaults(type.value))
    for (const input of [w,h,frames]) {input.min=1; input.required=true}
    w.max=h.max=512
    frames.max=1024
    group.maxLength=state.maxLength=80
    label.value=copyAfter ? item.label : chinese(item.label)
    const original=item.description || item.prompt || ''
    const action=Object.hasOwn(actions,item.state) ? actions[item.state] : chinese(item.state)
    const caption=chinese(item.summary) || chinese(original) ||
      (original ? [label.value,action].filter(Boolean).join(' · ') : '')
    desc.value=caption
    desc.placeholder='外观、动作或用途'
    segment.checked=Boolean(item.segment)
    if (item.group && !groups.has(item.group)) groups.set(item.group,chinese(item.group)||'动作组 '+(groups.size+1))
    group.value=groups.get(item.group)||''
    group.placeholder='独立'
    group.title='同一个角色的多个动作，请填写相同的组名'
    state.value=action
    state.placeholder=item.state?'原动作':'待机'
    frames.value=item.frames||1
    row.key=copyAfter || !item.id ? newId(type.value) : item.id
    row.frameCount=()=>frames.parentElement.hidden ? 1 : frames.valueAsNumber||1
    function configure() {
      const kind=type.value
      const sequence=['overlay','vfx'].includes(kind)
      segment.parentElement.hidden=!['character','prop','icon'].includes(kind)
      group.parentElement.hidden=!sequence && kind!=='character'
      state.parentElement.hidden=kind!=='character'
      frames.parentElement.hidden=!sequence && !(kind===item.kind && item.frames!==undefined)
      label.placeholder=kinds[kind]
    }
    row.read=()=>{
      const kind=type.value
      const result={...item,id:row.key,label:label.value.trim()||kinds[kind],
        description:desc.value.trim()||label.value.trim()||kinds[kind],
        kind,logical_size:[w.valueAsNumber,h.valueAsNumber]}
      // Leave the planner's detailed description intact unless the caption changed.
      if (original && desc.value===caption) result.description=original
      else delete result.summary
      if (item.segment!==undefined || segment.checked) result.segment=!segment.parentElement.hidden && segment.checked
      if (kind!=='character') delete result.appearance
      delete result.group
      delete result.state
      delete result.frames
      if (!group.parentElement.hidden && group.value.trim()) {
        const value=group.value.trim()
        result.group=[...groups].find(([,display])=>value===display)?.[0] || value
      }
      if (!state.parentElement.hidden) {
        const value=state.value===action ? item.state : state.value.trim()
        if (value) result.state=value
        if (value && !result.group && (!item.state || item.group)) result.group=row.key
      }
      if (!frames.parentElement.hidden) result.frames=frames.valueAsNumber
      return result
    }
    row.adjust=old=>{
      const [ow,oh]=defaults(type.value,old)
      if (ow===w.valueAsNumber && oh===h.valueAsNumber) setSize(defaults(type.value))
    }
    type.onchange=()=>{
      row.key=newId(type.value)
      configure()
      setSize(defaults(type.value))
      estimate()
    }
    configure()
    const [toggle,copy,remove]=row.querySelectorAll('button')
    toggle.onclick=()=>{
      const settings=row.querySelector('.order-bottom')
      settings.hidden=!settings.hidden
      toggle.setAttribute('aria-expanded',!settings.hidden)
    }
    copy.onclick=()=>add(row.read(),row)
    remove.onclick=()=>{row.remove();estimate()}
    if (copyAfter) copyAfter.after(row)
    else $('order-slots').append(row)
    return row
  }

  function add(item={}, after=null) {
    const row=makeRow(item,after)
    estimate()
    row.scrollIntoView({block:'nearest'})
    row.querySelector('input').focus({preventScroll:true})
  }
  $('add-slot').onclick=()=>add()
  $('order-outline').onchange=()=>{$('outline-color').hidden=$('order-outline').value!=='custom'}

  function customColors() {
    return $('order-colors').value.trim().split(/[,，\s]+/).filter(Boolean).map(c=>c.startsWith('#')?c:'#'+c)
  }
  function showPalettes() {
    const colors={...styles.palettes,custom:customColors().filter(c=>/^#[a-f\d]{6}$/i.test(c))}
    choices('order-palette',Object.keys(colors),paletteName,key=>colorSample(key,colors[key]),palette,key=>{
      palette=key
      $('custom-colors').hidden=key!=='custom'
      if (key==='custom') $('order-colors').focus()
    })
    $('custom-colors').hidden=palette!=='custom'
  }
  $('order-colors').oninput=showPalettes

  function stylePack() {
    const outline=$('order-outline').value
    return {palette:palette==='custom'?customColors():palette,
      perspective:$('order-view').value,grid_preset:preset,
      resample:$('order-sampling').value,despeckle:$('order-clean').checked,
      bg_tolerance:intValue('order-tolerance'),
      outline:outline==='custom'?$('order-hex').value:outline||null}
  }
  function read() {
    const slots=rows().map(el=>el.read())
    const order={...draft, prompt:$('order-prompt').value.trim() || slots[0]?.label || '我的创作',
      style_pack:stylePack(),candidates:intValue('candidates'),slots}
    const art=$('order-style').value.trim(), scene=$('order-scene').value.trim()
    if (art) order.art_direction=art
    else delete order.art_direction
    if (scene) order.scene_context=scene
    else delete order.scene_context
    return order
  }

  function populate(order) {
    const config=order.style_pack||{}
    draft=order
    $('order-prompt').value=order.prompt||''
    $('order-style').value=order.art_direction||''
    $('order-scene').value=order.scene_context||''
    $('candidates').value=order.candidates??2
    $('order-tolerance').value=config.bg_tolerance??64
    const custom=Array.isArray(config.palette)
    palette=custom?'custom':config.palette||'endesga32'
    $('order-colors').value=custom?config.palette.join(', '):''
    showPalettes()
    $('order-view').value=config.perspective||'side_view'
    preset=config.grid_preset||'crisp'
    choices('order-grid',Object.keys(styles.presets),gridName,gridSample,preset,key=>{
      const old=preset
      preset=key
      for (const row of rows()) row.adjust(old)
    })
    $('order-sampling').value=config.resample||'nearest'
    $('order-clean').checked=Boolean(config.despeckle)
    $('order-outline').value=config.outline && config.outline!=='auto'?'custom':config.outline||''
    if ($('order-outline').value==='custom') $('order-hex').value='#'+config.outline.replace(/^#/,'')
    $('order-outline').onchange()
    $('order-slots').replaceChildren()
    groups.clear()
    for (const slot of order.slots) makeRow(slot)
    error('')
    estimate()
  }

  function reset() {
    $('produce-mode').value='generate'
    $('advanced').open=false
    $('provider').value='volc'
    $('threshold').value=.9
    $('budget').max=styles.max_images??40
    $('budget').value=Math.min(40,Number($('budget').max))
    populate({slots:[]})
    $('order-body').querySelector('.dialog-content').scrollTop=0
    $('order-prompt').focus()
  }
  $('new-draft').onclick=reset
  function estimate() {
    const mode=$('produce-mode').value
    const reuse=mode.startsWith('reuse'), online=mode==='generate'||mode==='reuse'
    $('similarity').hidden=!reuse
    $('budget').parentElement.hidden=!online
    $('candidates').parentElement.hidden=mode==='import'
    if (mode==='import' && (!$('candidates').checkValidity() || !Number.isInteger(intValue('candidates'))))
      $('candidates').value=2
    const items=rows(), ready=items.length>0
    dialog.dataset.phase=ready?'review':'start'
    $('launch').hidden=!ready
    launchText.textContent=mode==='import'?'开始导入':mode==='reuse-only'?'从库中选取':'确认生成'
    planText.textContent=ready?'重新规划':'预览素材'
    $('estimate').classList.remove('error')
    if (!ready) {
      $('estimate').textContent=mode==='import'?'点「添加素材」就可以自己上传图片。':
        '预览使用文字额度，确认后才会使用绘画额度。'
      return
    }
    const count=items.reduce((sum,row)=>sum+row.frameCount(),0)
    const total=count*intValue('candidates')
    $('order-count').textContent=count+' 项'
    const budget=intValue('budget'), ceiling=Number($('budget').max)
    if (online && (!Number.isFinite(total) || !Number.isFinite(budget))) {
      $('estimate').textContent='请在「更多设置」里填写张数和上限。'
      return
    }
    const amount=reuse?Math.min(budget,total):total
    const over=online && (amount>budget || budget>ceiling)
    $('estimate').textContent=mode==='import'?'稍后逐项上传 PNG，不消耗绘画额度。':
      mode==='reuse-only'?'只选取库中已有的素材，不消耗绘画额度。':
      (reuse?'优先用已有素材，最多画 ':count+' 项 × 每项 '+intValue('candidates')+' 张，预计画 ')+amount+' 张。'+
      (over?'超出上限，请在「更多设置」里调整。':'将消耗绘画额度。')
    $('estimate').classList.toggle('error',over)
  }
  $('order-body').addEventListener('input',()=>{
    if (!busy) error('')
    estimate()
  })
  for (const button of document.querySelectorAll('.example-prompt')) {
    button.onclick=()=>{
      $('order-prompt').value=button.textContent.trim()
      $('order-prompt').focus()
      error('')
    }
  }
  $('order-prompt').onkeydown=e=>{
    if (e.key==='Enter' && !e.isComposing) $('plan').click()
  }

  function checkStyle() {
    if (palette==='custom') {
      const colors=customColors()
      if (!colors.length || colors.some(c=>!/^#[a-f\d]{6}$/i.test(c)) || colors.length>256)
        throw Error('请填写 1 至 256 个颜色，用逗号分隔，例如 #ff6666, #bbff55。')
    }
    for (const [id,message] of [['order-tolerance','去背容差请填 0 至 255 的整数。'],
      ['candidates','每项可以画 1 至 8 张，请调整张数。']]) {
      if (!$(id).checkValidity() || !Number.isInteger(intValue(id))) {
        $('advanced').open=true
        $(id).focus()
        throw Error(message)
      }
    }
  }

  $('plan').onclick=async()=>{
    if (busy) return
    const prompt=$('order-prompt').value.trim()
    if (!prompt) {error('先写下你想画的内容吧。');$('order-prompt').focus();return}
    try {
      checkStyle()
      setBusy(true)
      $('plan').classList.add('loading')
      planText.textContent='正在整理…'
      notice('order-notice','正在整理素材清单…',false)
      const r=await request('/orders/plan',{prompt,style_pack:stylePack(),candidates:intValue('candidates')})
      const order=await r.json()
      if (!order.slots?.length) throw Error('没有找到要画的素材，请换个说法再试一次。')
      if ($('order-style').value.trim() && !draft.slots.length) order.art_direction=$('order-style').value.trim()
      if ($('order-scene').value.trim() && !draft.slots.length) order.scene_context=$('order-scene').value.trim()
      populate(order)
      $('advanced').open=false
      $('order-body').querySelector('.dialog-content').scrollTop=0
      dialog.scrollIntoView({block:'nearest'})
    } catch(e) {error(e.message)}
    finally {
      setBusy(false)
      $('plan').classList.remove('loading')
      estimate()
    }
  }

  function back() {
    job=null
    $('order-body').hidden=false
    $('progress-body').hidden=true
    $('order-title').textContent='新建创作'
    $('new-order').querySelector('span').textContent='新建创作'
    error('')
  }
  $('job-back').onclick=back
  $('job-open').onclick=()=>{const id=job.run_id;back();dialog.close();openRun(id)}

  function progress(info) {
    const states={queued:'排队中',running:'绘制中',failed:'未完成',completed:'已完成',pending:'等待中'}
    const details=info.progress||[]
    const done=details.reduce((n,row)=>n+row.done,0)
    const total=details.reduce((n,row)=>n+row.total,0)
    $('progress-label').textContent=states[info.status]||'准备中'
    $('progress-count').textContent=total?done+' / '+total:''
    $('progress').max=total||1
    if (total) $('progress').value=done
    else $('progress').removeAttribute('value')
    $('new-order').querySelector('span').textContent='查看进度'
    const list=$('progress-list')
    list.replaceChildren()
    for (const row of details) {
      const line=document.createElement('div')
      line.className='row'
      const label=document.createElement('strong'), detail=document.createElement('small')
      label.textContent=labels.get(row.slot)||'素材'
      const review=row.done>row.passed?' · '+(row.done-row.passed)+' 张待检查':''
      detail.textContent=(states[row.status]||'准备中')+(row.total?' · '+row.done+'/'+row.total:'')+review
      line.append(label,detail)
      list.append(line)
    }
  }
  async function monitor(id) {
    try {
      const info=await (await request('/jobs/'+encodeURIComponent(id))).json()
      job=info
      progress(info)
      if (!['failed','completed'].includes(info.status)) {
        setTimeout(()=>monitor(id),900)
        return
      }
      $('job-back').disabled=false
      $('job-open').hidden=!info.run_id
      if (info.status==='failed') error(friendlyError(info.error))
      else if (dialog.open && info.run_id) $('job-open').click()
    } catch(e) {
      error(e.message+' 稍后可在「我的作品」里查看结果。')
      $('job-back').disabled=false
      $('new-order').querySelector('span').textContent='查看进度'
    }
  }
  $('launch').onclick=async()=>{
    if (busy || job) return
    try {
      checkStyle()
      for (const row of rows()) {
        const invalid=row.querySelector('.order-bottom label:not([hidden]) input:invalid')
        if (!invalid) continue
        const toggle=row.querySelector('[aria-expanded]')
        if (toggle.getAttribute('aria-expanded')==='false') toggle.click()
        invalid.focus()
        throw Error('宽高请填 1 至 512 的整数，帧数请填 1 至 1024 的整数。')
      }
      const order=read()
      if (!order.slots.length) throw Error('请先添加一项素材。')
      const mode=$('produce-mode').value
      const candidates=order.candidates
      const budget=['generate','reuse'].includes(mode)?intValue('budget'):0
      const reuse=mode.startsWith('reuse')
      if (!Number.isInteger(budget) || budget<0 || budget>Number($('budget').max)) {
        $('advanced').open=true
        throw Error('张数上限请填 0 至 '+$('budget').max+' 的整数。')
      }
      if (mode==='generate' && budget<candidates*order.slots.reduce((n,s)=>n+(s.frames||1),0)) {
        $('advanced').open=true
        throw Error('预计张数超出上限，请减少每项张数，或调整上限。')
      }
      if (reuse && (!Number.isFinite(intValue('threshold')) || !$('threshold').checkValidity())) {
        $('advanced').open=true
        throw Error('相似度请填 0 到 1 之间的数字，最多两位小数。')
      }
      const payload={order,provider:$('provider').value,candidates,budget,reuse_library:reuse,
        reuse_threshold:reuse?intValue('threshold'):.9,reuse_only:mode==='reuse-only',import_only:mode==='import'}
      setBusy(true)
      $('launch').classList.add('loading')
      launchText.textContent='正在准备…'
      error('')
      const r=await request('/orders',payload)
      job=await r.json()
      labels.clear()
      for (const slot of order.slots) {
        const {id,frames}=slot, label=slotName(slot)
        labels.set(id,label)
        if (frames>1) {
          for (let i=1;i<=frames;i++) labels.set(id+'_'+String(i).padStart(3,'0'),label+' · 第 '+i+' 帧')
        }
      }
      $('order-title').textContent='创作进度'
      $('order-body').hidden=true
      $('progress-body').hidden=false
      $('job-back').disabled=true
      $('job-open').hidden=true
      progress({status:'queued'})
      monitor(job.job_id)
    } catch(e) {error(e.message)}
    finally {
      setBusy(false)
      $('launch').classList.remove('loading')
      estimate()
    }
  }

  async function start(inline=false) {
    if (busy) return
    if (!dialog.open) {
      dialog.classList.toggle('inline',inline)
      if (inline) dialog.show()
      else dialog.showModal()
    }
    if (job) return
    try {
      setBusy(true)
      styles=await getStyles()
      reset()
    } catch(e) {
      error(e.message)
      $('order-body').hidden=true
    }
    finally {setBusy(false)}
    if (styles) {
      $('order-body').hidden=false
      $('order-prompt').focus({preventScroll:true})
    }
  }
  $('new-order').onclick=()=>start()
  return ()=>start(true)
}
