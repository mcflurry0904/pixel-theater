import {$, kinds, options, notice, request} from './ui.js'
import {icon} from './icons.js'

// Reuse is opt-in. Neither loading the workbench nor opening the drawer
// submits a billable query.
export async function library(append, getRun, getStyles) {
  const modal=$('library'), form=$('library-form'), results=$('library-results')
  const target=$('library-target'), kind=$('library-kind')
  const palette=$('library-palette'), grid=$('library-grid'), view=$('library-view')
  let run, look, pending=false
  const message=(text,error=false)=>notice('library-notice',text,error)
  const slot=()=>run?.slotMap.get(target.value)

  for (const option of $('produce-mode').options) {
    if (option.value.startsWith('reuse')) option.disabled=option.hidden=true
  }
  try {
    if (!(await (await request('/library/status')).json()).configured) return
  } catch {return}
  for (const option of $('produce-mode').options) option.disabled=option.hidden=false
  $('library-open').hidden=$('commit').hidden=false

  function busy(value) {
    pending=value
    form.inert=results.inert=value
    modal.querySelector('[data-close]').disabled=value
    $('library-search').classList.toggle('loading',value)
  }
  modal.oncancel=e=>{if (pending) e.preventDefault()}

  function reset() {
    results.replaceChildren()
    message()
  }
  function selectTarget() {
    reset()
    if (slot()) {
      palette.value=look.palette
      grid.value=look.grid_preset
      view.value=look.perspective
      kind.value=slot().kind
      $('library-query').value=slot().label
    }
  }
  for (const select of [palette,grid,view,kind]) select.onchange=reset
  target.onchange=selectTarget

  $('library-open').onclick=async()=>{
    modal.showModal()
    reset()
    busy(true)
    try {
      const styles=await getStyles()
      run=getRun()
      const spec=run?.spec
      look={palette:spec?.palette_id||spec?.palette||'endesga32',
        perspective:spec?.perspective||'side_view',grid_preset:spec?.grid_preset||(spec?'retro':'crisp')}
      const palettes=new Set([...Object.keys(styles.palettes),look.palette])
      options(palette,[...palettes].map(p=>[p,p]),look.palette)
      options(grid,Object.keys(styles.presets).map(p=>[p,p]),look.grid_preset)
      options(kind,styles.kinds.map(k=>[k,kinds[k]||k]))
      view.value=look.perspective
      $('target-wrap').hidden=!run
      options(target,(spec?.slots||[]).map(s=>[s.id,s.label+' · '+s.id]),run?.active)
      selectTarget()
    } catch(e) {message(e.message,true)}
    finally {busy(false)}
    $('library-query').select()
  }

  function result(item) {
    const card=document.createElement('article')
    card.className='library-card'
    card.innerHTML='<div class="art"></div><strong></strong><small></small>'+
      '<div class="row"><a title="下载 PNG">'+icon('download')+'PNG</a>'+
      '<button class="button pull">拉入槽位</button></div>'
    const img=new Image(), path='/api/library/assets/'+encodeURIComponent(item.asset_id)
    const {width:w,height:h}=item.logical_size
    const scale=Math.max(1,Math.floor(124/Math.max(w,h)))
    img.width=w*scale
    img.height=h*scale
    img.alt=item.label
    img.src=path
    card.querySelector('.art').append(img)
    card.querySelector('strong').textContent=item.label
    card.querySelector('small').textContent=w+' × '+h+' · 相似度 '+Math.round(item.similarity*100)+'%'
    card.querySelector('a').href=path+'?download=true'
    const pull=card.querySelector('.pull')
    pull.disabled=!slot() || kind.value!==slot().kind || palette.value!==look.palette ||
      grid.value!==look.grid_preset || view.value!==look.perspective
    pull.onclick=async()=>{
      if (pending) return
      busy(true)
      message('正在拉入并复检…')
      try {
        await append(run,slot(),'reuse',{asset_id:item.asset_id})
        modal.close()
      } catch (e) {message(e.message,true)}
      finally {busy(false)}
    }
    results.append(card)
  }

  form.onsubmit=async e=>{
    e.preventDefault()
    if (pending) return
    const query=$('library-query').value.trim()
    if (!query) {message('请填写检索词',true);return}
    const params=new URLSearchParams({query,palette:palette.value,perspective:view.value,
      grid_preset:grid.value,kind:kind.value,top_k:12})
    reset()
    busy(true)
    message('正在检索…')
    try {
      const items=await (await request('/library/search?'+params)).json()
      items.forEach(result)
      message(items.length?'':'没有符合当前筛选条件的素材')
    } catch(error) {message(error.message,true)}
    finally {busy(false)}
  }
}
