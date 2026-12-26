import {$, kinds, options, notice, request, paletteName, gridName, slotName} from './ui.js'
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

  try {
    if (!(await (await request('/library/status')).json()).configured) return false
  } catch {return false}
  $('library-open').hidden=$('commit').hidden=false

  function busy(value) {
    pending=value
    form.inert=results.inert=value
    modal.querySelector('[data-close]').disabled=value
    $('library-search').classList.toggle('loading',value)
  }
  modal.oncancel=e=>{if (pending) e.preventDefault()}

  function reset() {
    for (const link of results.querySelectorAll('a[href]')) URL.revokeObjectURL(link.href)
    results.replaceChildren()
    message()
  }
  modal.onclose=reset
  function selectTarget() {
    reset()
    if (slot()) {
      palette.value=look.palette
      grid.value=look.grid_preset
      view.value=look.perspective
      kind.value=slot().kind
      $('library-query').value=slotName(slot())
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
      options(palette,[...palettes].map(p=>[p,paletteName(p)]),look.palette)
      options(grid,Object.keys(styles.presets).map(p=>[p,gridName(p)]),look.grid_preset)
      options(kind,styles.kinds.map(k=>[k,kinds[k]||'素材']))
      view.value=look.perspective
      $('target-wrap').hidden=!run
      options(target,(spec?.slots||[]).map(s=>[s.id,slotName(s)]),run?.active)
      selectTarget()
    } catch(e) {message(e.message,true)}
    finally {busy(false)}
    $('library-query').select()
  }

  // Mirror the server's compatibility checks to explain unavailable choices.
  function mismatch(item) {
    const selected=slot()
    if (!selected) return ''
    if (kind.value!==selected.kind) return '类型不同'
    if (palette.value!==look.palette || grid.value!==look.grid_preset ||
        view.value!==look.perspective) return '风格不同'
    if (selected.state && selected.state!==item.state) return '动作不同'
    const [w,h]=selected.logical_size
    const {width,height}=item.logical_size
    const trim=selected.trim??['character','prop'].includes(selected.kind)
    if (trim ? width>w || height>h : width!==w || height!==h) return '尺寸不合适'
    return ''
  }

  function result(item) {
    const card=document.createElement('article')
    card.className='library-card'
    card.innerHTML='<div class="art"></div><strong></strong><small></small>'+
      '<div class="row"><a hidden title="下载 PNG">'+icon('download')+'下载</a>'+
      '<button class="button pull" disabled>用这张</button></div>'
    const art=card.querySelector('.art'), link=card.querySelector('a')
    const {width:w,height:h}=item.logical_size
    const name=slotName(item), reason=mismatch(item)
    card.querySelector('strong').textContent=name
    card.querySelector('small').textContent=w+' × '+h+(reason?' · '+reason:'')
    const pull=card.querySelector('.pull')
    pull.hidden=!slot()
    pull.onclick=async()=>{
      if (pending) return
      busy(true)
      message('正在添加到作品…')
      try {
        await append(run,slot(),'reuse',{asset_id:item.asset_id})
        modal.close()
      } catch (e) {message(e.message,true)}
      finally {busy(false)}
    }
    results.append(card)

    // Download exactly the verified image we previewed, without fetching it twice.
    async function preview() {
      art.textContent='正在加载…'
      try {
        const response=await request('/library/assets/'+encodeURIComponent(item.asset_id))
        const data=await response.blob()
        if (!card.isConnected) return
        const img=new Image(), scale=Math.max(1,Math.floor(124/Math.max(w,h)))
        img.width=w*scale
        img.height=h*scale
        img.alt=name
        img.src=link.href=URL.createObjectURL(data)
        await img.decode()
        art.replaceChildren(img)
        link.download=name+'.png'
        link.hidden=false
        pull.disabled=Boolean(reason)
      } catch {
        if (link.href) URL.revokeObjectURL(link.href)
        const retry=document.createElement('button')
        retry.className='text-btn'
        retry.textContent='图片没打开，点此重试'
        retry.onclick=preview
        art.replaceChildren(retry)
      }
    }
    preview()
  }

  form.onsubmit=async e=>{
    e.preventDefault()
    if (pending) return
    const query=$('library-query').value.trim()
    if (!query) {message('请输入想找的素材名称或描述。',true);return}
    const params=new URLSearchParams({query,palette:palette.value,perspective:view.value,
      grid_preset:grid.value,kind:kind.value,top_k:12})
    reset()
    busy(true)
    message('正在找素材…')
    try {
      const items=await (await request('/library/search?'+params)).json()
      items.forEach(result)
      message(items.length?'':'没找到合适的素材，试试换个说法或调整筛选条件。')
    } catch(error) {message(error.message,true)}
    finally {busy(false)}
  }
  return true
}
