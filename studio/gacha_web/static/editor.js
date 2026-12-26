import {$, notice, options} from './ui.js'

// Resize always starts from the server's raw file. Never draw a rescaled
// bitmap into the stage or send a browser-generated thumbnail for processing.
export function resizeDialog(append,getStyles) {
  const dialog=$('resize-dialog'), preset=$('resize-preset'), submit=$('resize-submit')
  const width=$('resize-width'), height=$('resize-height')
  let target
  function fill(size) {
    width.value=size[0]
    height.value=size[1]
  }
  function busy(value) {
    for (const el of dialog.querySelectorAll('input, button')) el.disabled=value
    submit.classList.toggle('loading',value)
    submit.querySelector('span').textContent=value?'正在处理…':'另存一张'
  }
  dialog.oncancel=e=>{if (submit.disabled) e.preventDefault()}
  dialog.onclose=()=>{target=null}
  $('resize-form').onsubmit=async e=>{
    e.preventDefault()
    if (!target || submit.disabled) return
    if (!width.validity.valid || !height.validity.valid) {
      notice('resize-notice','宽和高都要填 1 至 512 之间的整数。')
      const invalid=width.validity.valid?height:width
      invalid.focus()
      return
    }
    const {run,slot,entry}=target
    const body={index:entry.index,width:width.valueAsNumber,height:height.valueAsNumber}
    busy(true)
    notice('resize-notice','正在调整尺寸…',false)
    try {
      const next=await append(run,slot,'resize',body)
      dialog.close()
      if (next?.qa.passed && next.img) $('stage').scrollIntoView({block:'nearest'})
    } catch (error) {notice('resize-notice',error.message)}
    finally {busy(false)}
  }
  return async function open(run,slot,entry) {
    target={run,slot,entry}
    $('resize-slot').textContent=slot.label+' · 第 '+entry.index+' 张'
    $('resize-trim').hidden=!(slot.trim??['character','prop'].includes(slot.kind))
    const actual=entry.qa?.logical_size
    const native=actual && ['edited','library'].includes(entry.source_type)
    fill(entry.target_size || (native?[actual.width,actual.height]:slot.logical_size))
    preset.hidden=true
    notice('resize-notice')
    dialog.showModal()
    width.select()
    // A historical batch keeps its original grid unless the user opts in.
    const grid=run.spec.grid_preset || 'retro'
    const styles=await getStyles().catch(()=>null)
    const size=styles?.presets[grid]?.[slot.kind]
    if (!size || target?.entry!==entry) return
    preset.hidden=false
    preset.textContent='填入预设 '+size.join('×')
    preset.onclick=()=>fill(size)
  }
}

// The backing canvas is always at logical resolution. CSS draws the inspector
// grid and checkerboard separately, so neither can enter the saved PNG.
export function editor(append) {
  const modal=$('editor'), canvas=$('edit-canvas'), box=$('edit-gridbox'), viewport=$('edit-view')
  const ctx=canvas.getContext('2d',{willReadFrequently:true})
  const tools=[...modal.querySelectorAll('[data-tool]')]
  let colors, tool, color, brush, frames, cursor, limit, target, pending=false, grid

  function chooseTool(next) {
    tool=next
    for (const b of tools) b.setAttribute('aria-pressed',b.dataset.tool===tool)
    canvas.style.cursor=tool==='pick'?'copy':'crosshair'
  }
  for (const b of tools) b.onclick=()=>chooseTool(b.dataset.tool)

  function chooseColor(next) {
    if (!colors.includes(next)) return
    color=next
    $('edit-color').textContent=color
    $('edit-color').style.setProperty('--current',color)
    for (const b of $('edit-colors').children) b.setAttribute('aria-pressed',b.title===color)
    chooseTool('brush')
  }

  function showGrid() {
    const button=$('edit-grid')
    // A one-pixel grid covers the whole image at 1×.
    button.disabled=Number($('edit-zoom').value)<4
    button.title=button.disabled?'放大到 4 倍即可查看网格':'像素网格'
    button.setAttribute('aria-pressed',box.classList.toggle('gridded',grid && !button.disabled))
  }

  function zoom() {
    showGrid()
    const scale=Number($('edit-zoom').value)
    box.style.setProperty('--step',scale+'px')
    canvas.style.width=canvas.width*scale+'px'
    canvas.style.height=canvas.height*scale+'px'
    viewport.scrollLeft=(viewport.scrollWidth-viewport.clientWidth)/2
    viewport.scrollTop=(viewport.scrollHeight-viewport.clientHeight)/2
  }
  $('edit-zoom').onchange=zoom
  $('edit-grid').onclick=()=> {
    grid=!grid
    showGrid()
  }

  function buttons() {
    $('undo').disabled=cursor===0
    $('redo').disabled=cursor===frames.length-1
    $('save-edit').disabled=pending || !cursor
  }
  function snapshot() {
    frames.splice(cursor+1)
    frames.push(ctx.getImageData(0,0,canvas.width,canvas.height))
    if (frames.length>limit) frames.shift()
    cursor=frames.length-1
    buttons()
  }
  function step(n) {
    if (pending || brush || !frames[cursor+n]) return
    cursor+=n
    ctx.putImageData(frames[cursor],0,0)
    buttons()
  }
  $('undo').onclick=()=>step(-1)
  $('redo').onclick=()=>step(1)
  modal.onkeydown=e=>{
    const key=e.key.toLowerCase()
    if ((e.ctrlKey || e.metaKey) && (key==='z' || key==='y')) {
      e.preventDefault()
      step(key==='y'||e.shiftKey ? 1 : -1)
    } else if (!e.ctrlKey && !e.metaKey && !e.altKey) {
      const next={b:'brush',e:'erase',i:'pick'}[key]
      if (next) chooseTool(next)
    }
  }

  function pixel(e) {
    const rect=canvas.getBoundingClientRect()
    return [Math.floor((e.clientX-rect.left)*canvas.width/rect.width),
            Math.floor((e.clientY-rect.top)*canvas.height/rect.height)]
  }
  function stroke(x,y) {
    if (x<0 || y<0 || x>=canvas.width || y>=canvas.height) return
    const dx=x-brush.x, dy=y-brush.y, n=Math.max(Math.abs(dx),Math.abs(dy),1)
    ctx.fillStyle=brush.color
    for (let i=1;i<=n;i++) {
      const px=Math.round(brush.x+dx*i/n), py=Math.round(brush.y+dy*i/n)
      if (brush.erase) ctx.clearRect(px,py,1,1)
      else ctx.fillRect(px,py,1,1)
    }
    brush.x=x
    brush.y=y
  }

  canvas.onpointerdown=e=>{
    if (pending || brush || e.button!==0) return
    const [x,y]=pixel(e)
    if (tool==='pick') {
      const [r,g,b,a]=ctx.getImageData(x,y,1,1).data
      if (a===0) chooseTool('erase')
      else chooseColor('#'+[r,g,b].map(ch=>ch.toString(16).padStart(2,'0')).join(''))
      return
    }
    brush={x,y,color,erase:tool==='erase',pointer:e.pointerId}
    canvas.setPointerCapture(e.pointerId)
    stroke(x,y)
  }
  canvas.onpointermove=e=>{
    const [x,y]=pixel(e)
    $('edit-point').textContent='X '+x+'   Y '+y
    if (brush?.pointer===e.pointerId) stroke(x,y)
  }
  canvas.onlostpointercapture=e=>{
    if (brush?.pointer===e.pointerId) {
      brush=null
      snapshot()
    }
  }
  modal.oncancel=e=>{if (pending) e.preventDefault()}
  modal.onclose=()=>{brush=target=null;frames=[];canvas.width=canvas.height=1}

  $('save-edit').onclick=async()=>{
    if (pending || brush) return
    pending=true
    buttons()
    modal.querySelector('[data-close]').disabled=true
    notice('edit-notice','正在保存…',false)
    try {
      const {run,slot,index}=target
      await append(run,slot,'edit',{index,png:canvas.toDataURL('image/png')})
      modal.close()
    } catch (error) {notice('edit-notice',error.message)}
    finally {
      pending=false
      modal.querySelector('[data-close]').disabled=false
      buttons()
    }
  }

  return function open(run,slot,entry) {
    target={run,slot,index:entry.index}
    const {naturalWidth:w,naturalHeight:h}=entry.img
    canvas.width=w
    canvas.height=h
    ctx.imageSmoothingEnabled=false
    ctx.drawImage(entry.img,0,0)
    $('editor-slot').textContent=slot.label+' · 第 '+entry.index+' 张'
    $('editor-size').textContent=w+' × '+h
    colors=run.spec.palette_colors.map(c=>'#'+c.replace(/^#/,'').toLowerCase())
    $('edit-colors').replaceChildren()
    for (const value of colors) {
      const b=document.createElement('button')
      b.title=value
      b.style.backgroundColor=value
      b.setAttribute('aria-label',value)
      b.onclick=()=>chooseColor(value)
      $('edit-colors').append(b)
    }
    chooseColor(colors[0])
    frames=[]
    cursor=-1
    limit=Math.min(60,Math.max(2,Math.floor(16*1024*1024/(w*h*4))))
    snapshot()
    notice('edit-notice')
    grid=true
    modal.showModal()
    const preferred=Math.min((viewport.clientWidth-20)/w,(viewport.clientHeight-20)/h)
    const scales=[1,2,4,6,8,12,16,20,24,32,48]
    options($('edit-zoom'),scales.map(s=>[s,s+'×']),scales.filter(s=>s<=preferred).pop()||1)
    zoom()
  }
}
