import {$, download, kinds, notice, options, request} from './ui.js'
import {icon} from './icons.js'

const dialog=$('order')
const field=(type,label)=>'<label>'+label+'<input type="'+type+'"></label>'
const rows=() => [...$('order-slots').children]
const intValue=id=>$(id).valueAsNumber
const error=text=>notice('order-notice',text)

export function orders(openRun, getStyles) {
  let styles, draft={}, editingJson=false, busy=false, job=null, preset

  function setBusy(value) {
    busy=value
    $('order-body').inert=value
    $('plan').classList.toggle('loading',value)
    dialog.querySelector('[data-close]').disabled=value
  }
  dialog.oncancel=e=>{if (busy) e.preventDefault()}

  function defaults(kind, grid=$('order-grid').value) {
    return styles.presets[grid]?.[kind] || [32,32]
  }

  function makeRow(item={}, copyAfter=null) {
    const row=document.createElement('div')
    row.className='order-slot'
    row.innerHTML='<div class="order-top"><select aria-label="素材类型"></select>'+
      field('text','名称')+field('text','槽位 ID')+field('number','宽')+field('number','高')+
      '<div><button class="icon" title="复制槽位">'+icon('copy')+'</button>'+
      '<button class="icon" title="删除槽位">'+icon('trash')+'</button></div></div>'+
      '<div class="order-bottom">'+field('text','素材描述')+field('text','分组')+
      field('text','状态')+field('number','帧数')+'</div>'
    const type=row.querySelector('select')
    const [label,id,w,h,desc,group,state,frames]=row.querySelectorAll('input')
    options(type,styles.kinds.map(k=>[k,kinds[k]||k]),item.kind||'icon')
    const setSize=size=>{[w.value,h.value]=size}
    setSize(item.logical_size || defaults(type.value))
    for (const input of [w,h,frames]) input.min=1
    w.max=h.max=512
    frames.max=1024
    id.pattern='[a-z][a-z0-9]*(_[a-z0-9]+)*'
    label.value=item.label||''
    label.placeholder=kinds[type.value]
    desc.value=item.description || item.prompt || ''
    desc.placeholder='外观、动作或用途'
    group.value=item.group||''
    state.value=item.state||''
    frames.value=item.frames||1
    let generated=''
    function configure() {
      const kind=type.value
      const sequence=['overlay','vfx'].includes(kind)
      group.parentElement.hidden=!sequence && kind!=='character' && !item.group
      state.parentElement.hidden=kind!=='character' && !item.state
      frames.parentElement.hidden=!sequence && item.frames===undefined
      if (!id.value || id.value===generated) {
        const ids=new Set(rows().map(el=>el.read().id))
        let n=1
        while (ids.has(kind+'_'+n)) n++
        id.value=generated=kind+'_'+n
      }
      label.placeholder=kinds[kind]
    }
    row.read=()=>{
      const result={...item,id:id.value.trim(),label:label.value.trim()||kinds[type.value],
        description:desc.value.trim()||label.value.trim()||$('order-prompt').value.trim()||kinds[type.value],
        kind:type.value,logical_size:[Number(w.value),Number(h.value)]}
      for (const input of [group,state,frames]) {
        const key=input===group?'group':input===state?'state':'frames'
        delete result[key]
        if (!input.parentElement.hidden && input.value.trim()) {
          result[key]=input===frames ? Number(input.value) : input.value.trim()
        }
      }
      return result
    }
    row.adjust=old=>{
      const [ow,oh]=defaults(type.value,old)
      if (ow===Number(w.value) && oh===Number(h.value)) setSize(defaults(type.value))
    }
    type.onchange=()=>{configure();setSize(defaults(type.value));estimate()}
    id.value=copyAfter?'':item.id||''
    configure()
    const [copy,remove]=row.querySelectorAll('button')
    copy.onclick=()=>add(row.read(),row)
    remove.onclick=()=>{row.remove();estimate()}
    if (copyAfter) copyAfter.after(row)
    else $('order-slots').append(row)
    return row
  }

  function add(item={}, after=null) {
    const row=makeRow(item,after)
    row.scrollIntoView({block:'nearest'})
    row.querySelector('input').focus({preventScroll:true})
    estimate()
  }
  $('add-slot').onclick=()=>add()
  $('order-grid').onchange=()=>{
    for (const row of rows()) row.adjust(preset)
    preset=$('order-grid').value
  }
  $('order-palette').onchange=()=>{$('custom-colors').hidden=$('order-palette').value!=='custom'}
  $('order-outline').onchange=()=>{$('outline-color').hidden=$('order-outline').value!=='custom'}

  function stylePack() {
    const palette=$('order-palette').value
    const outline=$('order-outline').value
    const base=draft.style_pack
    const config={...(typeof base==='object'?base:{}),
      palette:palette==='custom'?$('order-colors').value.trim().split(/[,，\s]+/).filter(Boolean):palette,
      perspective:$('order-view').value,grid_preset:$('order-grid').value,
      resample:$('order-sampling').value,despeckle:$('order-clean').checked,
      bg_tolerance:intValue('order-tolerance'),
      outline:outline==='custom'?$('order-hex').value:outline||null}
    if (typeof base==='string' && config.palette==='endesga32' && config.perspective==='side_view'
        && config.resample==='nearest' && !config.despeckle && !config.outline && config.bg_tolerance===64)
      return config.grid_preset
    if (outline==='custom' && config.outline==='#'+base?.outline?.replace(/^#/,'').toLowerCase())
      config.outline=base.outline
    return config
  }
  const read=()=>({...draft, prompt:$('order-prompt').value.trim() || '手工素材订单',
    style:$('order-style').value.trim()||'clean pixel art',style_pack:stylePack(),candidates:intValue('candidates'),slots:rows().map(el=>el.read())})

  function showJson(value) {
    editingJson=value
    $('visual-order').hidden=value
    $('text-order').hidden=!value
    $('slots-tab').setAttribute('aria-pressed',!value)
    $('json-tab').setAttribute('aria-pressed',value)
    error('')
    estimate()
  }
  function populate(order) {
    if (!Array.isArray(order?.slots) || !order.slots.every(s=>s && styles.kinds.includes(s.kind)))
      throw Error('订单需要 slots 数组，请检查素材类型')
    const config=typeof order.style_pack==='string'?{grid_preset:order.style_pack}:order.style_pack??order
    if (!config || typeof config!=='object' || Array.isArray(config)) throw Error('Style Pack 应为预设名或 JSON 对象')
    if (config.outline!=null && config.outline!=='auto' && (typeof config.outline!=='string' || !/^#?[0-9a-f]{6}$/i.test(config.outline)))
      throw Error('描边请填写 auto 或十六进制 RGB')
    if (config.despeckle!=null && typeof config.despeckle!=='boolean')
      throw Error('去噪选项应为 true 或 false')
    if (config.perspective && !['side_view','top_down'].includes(config.perspective))
      throw Error('不支持的视角')
    if (config.resample && !['nearest','center','mode'].includes(config.resample))
      throw Error('不支持的重采样模式')
    const custom=Array.isArray(config.palette) ? config.palette :
      (config.palette_colors && !styles.palettes[config.palette] ? config.palette_colors : null)
    if (custom && !Array.isArray(custom)) throw Error('自定义色板应为颜色数组')
    if (!custom && config.palette && !Object.hasOwn(styles.palettes,config.palette))
      throw Error('请使用内置色板或粘贴自定义十六进制数组')
    if (config.grid_preset && !Object.hasOwn(styles.presets,config.grid_preset))
      throw Error('无效的网格档位')
    if (order.slots.some(slot=>slot.logical_size && !Array.isArray(slot.logical_size)))
      throw Error('请使用 [宽, 高] 设置 logical_size')
    draft=order
    $('order-prompt').value=order.prompt||''
    $('order-style').value=order.style||''
    $('candidates').value=order.candidates??1
    $('order-tolerance').value=config.bg_tolerance??64
    options($('order-palette'),[...Object.keys(styles.palettes).map(k=>[k,k]),['custom','自定义…']],
      custom?'custom':config.palette||'endesga32')
    $('order-colors').value=custom?.join(', ')||''
    $('order-palette').onchange()
    $('order-view').value=config.perspective||'side_view'
    preset=config.grid_preset||'crisp'
    options($('order-grid'),Object.keys(styles.presets).map(k=>[k,k]),preset)
    $('order-sampling').value=config.resample||'nearest'
    $('order-clean').checked=Boolean(config.despeckle)
    $('order-outline').value=config.outline && config.outline!=='auto'?'custom':config.outline||''
    if ($('order-outline').value==='custom') $('order-hex').value='#'+config.outline.replace(/^#/,'')
    $('order-outline').onchange()
    $('order-slots').replaceChildren()
    for (const slot of order.slots) makeRow(slot)
    showJson(false)
  }

  function parseJson() {
    try {return JSON.parse($('order-json').value)}
    catch {throw Error('订单 JSON 格式不正确，请检查引号和逗号')}
  }
  $('json-tab').onclick=()=>{
    if (!editingJson) $('order-json').value=JSON.stringify(read(),null,2)
    showJson(true)
  }
  $('slots-tab').onclick=$('apply-json').onclick=()=>{
    if (!editingJson) return
    try {populate(parseJson())} catch (e) {error(e.message)}
  }
  $('save-json').onclick=()=>{
    try {
      const blob=new Blob([JSON.stringify(parseJson(),null,2)],{type:'application/json'})
      download(blob,'order.json')
    } catch(e) {error(e.message)}
  }
  $('new-draft').onclick=()=>{
    $('produce-mode').value='import'
    populate({slots:[]})
  }
  // Keep the estimate and submitted count in sync in both editing modes.
  $('order-json').oninput=()=>{
    try {
      const count=parseJson().candidates
      if (count!==undefined) $('candidates').value=count
    } catch { /* The user may still be typing. */ }
  }
  $('candidates').oninput=()=>{
    if (!editingJson || !Number.isInteger(intValue('candidates'))) return
    try {
      const order=parseJson()
      order.candidates=intValue('candidates')
      $('order-json').value=JSON.stringify(order,null,2)
    } catch { /* Keep unparsed order text unchanged. */ }
  }
  function estimate() {
    const mode=$('produce-mode').value
    const reuse=mode.startsWith('reuse'), online=mode==='generate'||mode==='reuse'
    $('similarity').hidden=!reuse
    $('budget').parentElement.hidden=!online
    $('candidates').parentElement.hidden=mode==='import'
    let slots
    try {slots=(editingJson?parseJson():read()).slots}
    catch {slots=null}
    if (!Array.isArray(slots)) {$('estimate').textContent='请填写有效的订单清单'; return}
    const count=slots.reduce((sum,s)=>sum+(Number(s?.frames)||1),0)
    const total=count*intValue('candidates')
    $('order-count').textContent=count+' 项'
    const budget=intValue('budget'), ceiling=Number($('budget').max)
    if (online && (!Number.isFinite(total) || !Number.isFinite(budget))) {
      $('estimate').textContent='请填写有效的预算和候选数。'
      return
    }
    const amount=reuse?Math.min(budget,total):total
    const over=online && (amount>budget || budget>ceiling)
    $('estimate').textContent=mode==='import'?'新建空批次，稍后逐槽导入。不会请求生图。':
      mode==='reuse-only'?'只查库复用，不会请求生图。':
      (reuse?'先查库。':'')+count+' 项，最多生成 '+amount+' 张，服务器上限 '+ceiling+' 张。'+
      (over?'已超预算，请调整。':'生成会消耗额度。')
    $('estimate').classList.toggle('error',over)
  }
  $('order-body').addEventListener('input',estimate)
  $('plan').onclick=async()=>{
    if (busy) return
    const prompt=$('order-prompt').value.trim()
    if (!prompt) {error('请先输入订单提示词');return}
    setBusy(true)
    notice('order-notice','正在规划素材清单…',false)
    try {
      const r=await request('/orders/plan',{prompt,style_pack:stylePack(),candidates:intValue('candidates')})
      populate(await r.json())
      notice('order-notice','拆单完成，请检查槽位和生产方式。',false)
    } catch(e) {error(e.message)}
    finally {setBusy(false)}
  }

  function back() {
    job=null
    $('order-body').hidden=false
    $('progress-body').hidden=true
    $('order-title').textContent='新建订单'
    $('new-order').querySelector('span').textContent='新建订单'
    error('')
  }
  $('job-back').onclick=back
  $('job-open').onclick=()=>{const id=job.run_id;back();dialog.close();openRun(id)}
  function progress(info) {
    const states={queued:'排队中',running:'生产中',failed:'失败',completed:'完成',pending:'等待中'}
    const details=info.progress||[]
    const done=details.reduce((n,row)=>n+row.done,0)
    const total=details.reduce((n,row)=>n+row.total,0)
    const state=states[info.status]||info.status
    $('progress-label').textContent=state
    $('progress-count').textContent=total?done+' / '+total:''
    $('progress').max=total||1
    if (total) $('progress').value=done
    else $('progress').removeAttribute('value')
    $('new-order').querySelector('span').textContent=state
    const list=$('progress-list')
    list.replaceChildren()
    for (const row of details) {
      const line=document.createElement('div')
      line.className='row'
      const label=document.createElement('strong'), detail=document.createElement('small')
      label.textContent=row.slot
      detail.textContent=(states[row.status]||row.status)+' · '+row.done+'/'+row.total+' · QA '+row.passed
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
      if (info.status==='failed') error(info.error||'生产失败')
      else if (dialog.open && info.run_id) $('job-open').click()
    } catch(e) {
      error(e.message+'。可在历史批次查看生产结果。')
      $('job-back').disabled=false
      $('new-order').querySelector('span').textContent='查看进度'
    }
  }
  $('launch').onclick=async()=>{
    if (busy || job) return
    try {
      const order=editingJson?parseJson():read()
      if (!Array.isArray(order?.slots) || !order.slots.length) throw Error('请添加至少一个槽位')
      const mode=$('produce-mode').value
      if (!editingJson && !$('order-tolerance').checkValidity()) throw Error('去背容差应在 0 至 255 之间')
      const candidates=order.candidates??intValue('candidates')
      const budget=['generate','reuse'].includes(mode)?intValue('budget'):0
      const reuse=mode.startsWith('reuse')
      if (!Number.isInteger(candidates) || candidates<1 || candidates>8) throw Error('每槽候选数应在 1 至 8 之间')
      if (!Number.isInteger(budget) || budget<0 || budget>Number($('budget').max))
        throw Error('生图上限必须为 0 至 '+$('budget').max+' 之间的整数')
      if (mode==='generate' && budget<candidates*order.slots.reduce((n,s)=>n+(s?.frames||1),0))
        throw Error('预计生图张数超出预算，请调整生图上限或候选数')
      const payload={order,provider:$('provider').value,candidates,budget,reuse_library:reuse,
        reuse_threshold:reuse?intValue('threshold'):.9,reuse_only:mode==='reuse-only',import_only:mode==='import'}
      setBusy(true)
      error('')
      const r=await request('/orders',payload)
      job=await r.json()
      $('order-title').textContent='订单进度'
      $('order-body').hidden=true
      $('progress-body').hidden=false
      $('job-back').disabled=true
      $('job-open').hidden=true
      progress({status:'queued'})
      monitor(job.job_id)
    } catch(e) {error(e.message)}
    finally {setBusy(false)}
  }

  $('new-order').onclick=async()=>{
    dialog.showModal()
    if (styles) return
    try {
      setBusy(true)
      styles=await getStyles()
      $('budget').max=styles.max_images??40
      $('budget').value=Math.min(40,Number($('budget').max))
      populate({slots:[{kind:'icon'}]})
    } catch(e) {error(e.message)}
    finally {setBusy(false)}
  }
}
