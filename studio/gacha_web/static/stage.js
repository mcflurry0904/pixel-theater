import {icon} from './icons.js'

import {$, pad} from './ui.js'
const canvas = $('scene'), ctx = canvas.getContext('2d')
const port = $('port')

// Python's round() resolves .5 ties to the even logical pixel.
function rounded(value) {
  const lo = Math.floor(value)
  return value - lo === .5 && lo % 2 === 0 ? lo : Math.round(value)
}

export function positionsFor(spec,size=spec.layout.size,basis=spec.layout) {
  // Scale only integer anchors when changing backgrounds, never the sprites.
  const positions = Object.create(null)
  for (const [id,point] of Object.entries(basis.positions)) {
    positions[id]={x:rounded(point.x*size[0]/basis.size[0]),y:rounded(point.y*size[1]/basis.size[1])}
  }
  return positions
}

export function stage(onChange) {
  let data, order, zoom, fitting = true, grid = false, hover = null, drag = null
  const arrows = {ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]}

  let mode, size, scale, timer, frames, frame, playing, groups, tiles
  const key = slot => slot.kind+':'+(slot.group || 'default')
  const active = () => data.slotMap.get(data.active)

  function syncBackground() {
    const bg=data.picks[data.spec.layout.background]?.img
    if (!bg || (data.size[0]===bg.naturalWidth && data.size[1]===bg.naturalHeight)) return false
    // Preserve the last manually placed anchors to avoid cumulative rounding
    // when comparing several differently sized backgrounds in succession.
    data.basis??={size:data.size,positions:data.positions}
    data.size=[bg.naturalWidth,bg.naturalHeight]
    data.positions=positionsFor(data.spec,data.size,data.basis)
    return true
  }

  function load(run) {
    data=run
    syncBackground()
    const {draw_order,background}=run.spec.layout
    order=draw_order.filter(id=>id!==background)
    hover=drag=null
    groups=new Map()
    tiles=[]
    for (const slot of run.spec.slots) {
      if (slot.kind==='tile') tiles.push(slot)
      if (!['character','vfx','overlay'].includes(slot.kind)) continue
      const id=key(slot)
      if (!groups.has(id)) groups.set(id,[])
      groups.get(id).push(slot)
    }
    for (const [id,slots] of groups) if (slots.length<2) groups.delete(id)
    for (const opt of $('mode').options) {
      opt.disabled=opt.value==='animation' && !groups.size || opt.value==='tile' && !tiles.length
    }
    fitting=true
    setMode(background?'scene':preferred())
  }

  function preferred() {
    if (active().kind==='tile') return 'tile'
    if (groups.has(key(active()))) return 'animation'
    return 'single'
  }

  function focus() {
    const changed=syncBackground()
    if (mode==='scene') {
      if (changed) setMode('scene')
      else draw()
    } else setMode(mode==='single'?'single':preferred())
  }

  function setMode(next) {
    mode=$('mode').value=canvas.dataset.mode=next
    hover=drag=null
    const scene=mode==='scene', animation=mode==='animation', tile=mode==='tile'
    $('shadows').hidden=!scene || !data.spec.layout.grounded?.length
    $('filmstrip').hidden=!animation
    $('controls').hidden=$('reset').hidden=!scene
    $('focus-slot').hidden=scene
    if (animation && !groups.has(key(active()))) data.active=groups.values().next().value[0].id
    if (tile && active().kind!=='tile') data.active=tiles[0].id
    frames=animation?groups.get(key(active())):[active()]
    frame=frames.indexOf(active())
    $('frame').max=frames.length
    size=scene?data.size:[0,1].map(axis=>Math.max(...frames.map(slot=>{
      const entry=data.picks[slot.id]
      const extent=axis?entry?.img?.naturalHeight:entry?.img?.naturalWidth
      const target=(entry?.target_size || slot.logical_size)[axis]
      return tile?3*(extent||target):Math.max(extent||0,target)
    })))
    $('size').textContent=size.join(' × ')
    const entry=data.picks[data.active]
    const seam=entry?.qa.tile?.seamless
    $('mode-note').textContent=scene?'拖动画面元素，方向键微调':animation?'逐帧循环':
      tile?'3 × 3 平铺'+(seam===undefined?'':seam?' · 无缝':' · 有接缝，试试微修边缘'):'单图预览'
    $('mode-note').classList.toggle('error',tile && seam===false)
    updateTimer(animation)
    if (fitting) fit()
    else resize(zoom)
  }
  $('mode').onchange=()=>{setMode($('mode').value);onChange(true)}

  function step(index) {
    frame=(index+frames.length)%frames.length
    draw()
  }
  function updateTimer(next) {
    clearInterval(timer)
    playing=next
    $('play').innerHTML=icon(playing?'pause':'play')
    $('play').setAttribute('aria-pressed',playing)
    const fps=Math.max(1,Math.min(60,Math.round(Number($('fps').value))||6))
    $('fps').value=fps
    if (playing) timer=setInterval(()=>{
      if (!document.hidden && !document.querySelector('dialog[open]')) step(frame+1)
    },1000/fps)
  }
  $('fps').onchange=()=>updateTimer(playing)
  $('play').onclick=()=>updateTimer(!playing)
  $('prev').onclick=()=>{updateTimer(false);step(frame-1)}
  $('next').onclick=()=>{updateTimer(false);step(frame+1)}
  $('frame').oninput=e=>{updateTimer(false);step(Number(e.target.value)-1)}

  function fit() {
    const [w,h]=size
    const limit=Math.floor(Math.min(port.offsetWidth/w,port.offsetHeight/h))
    resize(Math.max(1,Math.min(32,limit)),true)
  }

  function resize(next,auto=false) {
    fitting=auto
    zoom=next
    document.querySelectorAll('[data-zoom]').forEach(btn =>
      btn.setAttribute('aria-pressed', !fitting && Number(btn.dataset.zoom)===zoom))
    $('fit').setAttribute('aria-pressed',fitting)
    $('fit').textContent=fitting?'适应 '+zoom+'×':'适应'
    const [w,h]=size
    // Large sheets can exceed browser backing-store limits. Keep those at
    // logical resolution and use integer pixelated CSS magnification.
    scale=Math.max(w,h)*zoom>4096?1:zoom
    canvas.width=w*scale
    canvas.height=h*scale
    canvas.style.width=w*zoom+'px'
    canvas.style.height=h*zoom+'px'
    ctx.imageSmoothingEnabled=false
    port.scrollLeft=(w*zoom-port.clientWidth)/2
    port.scrollTop=(h*zoom-port.clientHeight)/2
    draw()
  }

  function sprite(id) {
    const entry = data.picks[id]
    if (!entry?.img || data.hidden.has(id)) return
    const {naturalWidth:w,naturalHeight:h} = entry.img
    const anchor = entry.qa.anchor || {x:w/2,y:h}
    const point = data.positions[id]
    return {x:rounded(point.x-anchor.x),y:rounded(point.y-anchor.y),w,h,img:entry.img}
  }

  // Only artwork belongs in a shared PNG. toBlob takes a snapshot before
  // returning, so the editing aids can be restored in the same paint cycle.
  function snapshot() {
    return new Promise(resolve=>{
      draw(true)
      try { canvas.toBlob(resolve,'image/png') }
      finally { draw() }
    })
  }

  function draw(clean=false) {
    if (!data) return
    ctx.clearRect(0,0,canvas.width,canvas.height)
    const painted=mode==='scene'?drawScene(clean):drawFrame()
    $('save-stage').disabled=!painted
    if (!clean && grid && scale>1) {
      ctx.fillStyle = '#090e1c42'
      for (let x=0; x<canvas.width; x+=scale) ctx.fillRect(x,0,1,canvas.height)
      for (let y=0; y<canvas.height; y+=scale) ctx.fillRect(0,y,canvas.width,1)
    }
  }

  function drawFrame() {
    const slot=frames[frame], entry=data.picks[slot.id]
    canvas.dataset.frame=String(frame+1)
    $('frame').value=frame+1
    $('counter').textContent=pad(frame+1)+' / '+pad(frames.length)
    $('focus-slot').textContent=slot.label+' · '+(entry?'第 '+entry.index+' 张':'待绘制或上传')
    if (!entry?.img) return
    const img=entry.img, w=img.naturalWidth, h=img.naturalHeight
    if (mode==='tile') {
      for (let x=0;x<3;x++) for (let y=0;y<3;y++)
        ctx.drawImage(img,x*w*scale,y*h*scale,w*scale,h*scale)
    } else {
      // Never recenter untrimmed VFX by visible bounds: that erases motion.
      const a=mode==='animation' && slot.kind==='character' && entry.qa.anchor
      const x=rounded(a?size[0]/2-a.x:(size[0]-w)/2)
      const y=rounded(a?size[1]-a.y:(size[1]-h)/2)
      ctx.drawImage(img,x*scale,y*scale,w*scale,h*scale)
    }
    return true
  }

  function drawScene(clean) {
    const {background} = data.spec.layout
    const bg = data.picks[background]
    let painted=Boolean(bg?.img && !data.hidden.has(background))
    if (painted) {
      ctx.drawImage(bg.img,0,0,bg.img.naturalWidth*scale,bg.img.naturalHeight*scale)
      // Backend scanlines match the CLI preview at logical resolution.
      if ($('shadows').getAttribute('aria-pressed')==='true') {
        ctx.fillStyle='#14122850'
        // Fill the union once so overlapping feet never darken a pixel twice.
        ctx.beginPath()
        for (const id of data.spec.layout.grounded) {
          const entry=data.picks[id]
          if (!entry?.img || data.hidden.has(id) || !entry.shadow_rows) continue
          const {x,y}=data.positions[id]
          for (const [dx,dy,width] of entry.shadow_rows)
            ctx.rect((x+dx)*scale,(y+dy)*scale,width*scale,scale)
        }
        ctx.fill()
      }
    }
    for (const id of order) {
      const s = sprite(id)
      if (!s) continue
      painted=true
      ctx.drawImage(s.img,s.x*scale,s.y*scale,s.w*scale,s.h*scale)
    }
    const s = !clean && hover && sprite(hover)
    if (s) {
      ctx.fillStyle = '#74ffcb'
      for (const dx of [0,1]) for (const dy of [0,1]) {
        const x = (s.x + dx*s.w)*scale + (dx ? 3 : -3)
        const y = (s.y + dy*s.h)*scale + (dy ? 3 : -3)
        ctx.fillRect(x,y,dx ? -9 : 9,dy ? -2 : 2)
        ctx.fillRect(x,y,dx ? -2 : 2,dy ? -9 : 9)
      }
    }
    for (const coord of ['x','y']) {
      const input = $(coord)
      const point = data.positions[data.active]
      input.disabled = !point
      input.value = point?.[coord] ?? ''
      input.placeholder = '—'
      input.min = 0
      input.max = data.size[coord === 'x' ? 0 : 1]
    }
    return painted
  }

  function move(x,y) {
    const point = data.positions[data.active]
    if (!point) return
    data.basis=null
    const [w,h] = data.size
    point.x = Math.min(w,Math.max(0,Math.round(x)))
    point.y = Math.min(h,Math.max(0,Math.round(y)))
    draw()
    onChange(false)
  }

  function cursor(e) {
    const rect = canvas.getBoundingClientRect()
    return [Math.floor((e.clientX-rect.left)/zoom),Math.floor((e.clientY-rect.top)/zoom)]
  }
  function hit(x,y) {
    if (mode!=='scene') return
    return order.slice().reverse().find(id => {
      const s = sprite(id)
      return s && x>=s.x && y>=s.y && x<s.x+s.w && y<s.y+s.h
    })
  }

  canvas.addEventListener('pointerdown', e => {
    if (e.button || drag) return
    const [x,y] = cursor(e)
    const id = hit(x,y)
    if (id) {
      data.active = hover = id
      const pos = data.positions[id]
      drag = {dx:pos.x-x,dy:pos.y-y}
    } else {
      drag = {pan:true,left:port.scrollLeft+e.clientX,top:port.scrollTop+e.clientY}
    }
    canvas.setPointerCapture(e.pointerId)
    canvas.focus({preventScroll:true})
    canvas.style.cursor = 'grabbing'
    draw()
    onChange(true)
  })
  canvas.addEventListener('pointermove', e => {
    if (drag?.pan) {
      port.scrollTo(drag.left-e.clientX,drag.top-e.clientY)
      return
    }
    const [x,y] = cursor(e)
    if (drag) return move(x+drag.dx,y+drag.dy)
    const over = hit(x,y)
    if (hover !== over) {
      hover = over
      canvas.style.cursor = over ? 'grab' : 'default'
      draw()
    }
  })
  canvas.addEventListener('lostpointercapture', () => {
    drag = hover = null
    canvas.style.cursor = 'default'
    draw()
  })
  canvas.addEventListener('pointerleave', () => {
    if (!drag && hover) {hover=null;draw()}
  })
  document.addEventListener('keydown', e => {
    if (!data || mode!=='scene' || !Object.hasOwn(arrows,e.key) || !data.positions[data.active] || document.querySelector('dialog[open]') ||
        !$('run-list').hidden || ['INPUT','TEXTAREA','SELECT'].includes(e.target.tagName)) return
    e.preventDefault()
    const [dx,dy] = arrows[e.key]
    const point = data.positions[data.active]
    hover = null
    move(point.x+dx,point.y+dy)
  })
  for (const coord of ['x','y']) {
    $(coord).addEventListener('change', e => {
      const point = {...data.positions[data.active]}
      if (Number.isFinite(e.target.valueAsNumber)) point[coord] = e.target.valueAsNumber
      move(point.x, point.y)
    })
    $(coord).onkeydown = e => { if (e.key === 'Enter') e.target.blur() }
  }
  $('reset').onclick = () => {
    data.basis=data.spec.layout
    data.positions = positionsFor(data.spec,data.size)
    draw()
    onChange(false)
  }
  $('fit').onclick = fit
  new ResizeObserver(() => {
    if (data && fitting) fit()
  }).observe(port,{box:'border-box'})
  $('shadows').onclick=()=>{
    const button=$('shadows')
    button.setAttribute('aria-pressed',button.getAttribute('aria-pressed')!=='true')
    draw()
  }
  $('grid').onclick = () => {
    grid = !grid
    $('grid').setAttribute('aria-pressed',grid)
    $('grid').title = grid ? '隐藏像素网格' : '显示像素网格'
    draw()
  }
  document.querySelectorAll('[data-zoom]').forEach(btn =>
    btn.onclick = () => resize(Number(btn.dataset.zoom)))
  $('expand').hidden=!document.fullscreenEnabled
  $('expand').onclick = async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen()
      else await $('stage').requestFullscreen()
    } catch {
      $('mode-note').textContent='暂时无法全屏，请用上方倍数放大'
    }
  }
  document.addEventListener('fullscreenchange', () => {
    $('expand').title = document.fullscreenElement ? '退出全屏' : '展开舞台'
    $('expand').innerHTML = icon(document.fullscreenElement ? 'shrink' : 'expand')
    if (fitting) fit()
    else resize(zoom)
  })
  return {load, draw, focus, snapshot}
}
