import {icon} from './icons.js'

const $ = id => document.getElementById(id)
const canvas = $('scene'), ctx = canvas.getContext('2d')
const port = $('port')

// Python's round() resolves .5 ties to the even logical pixel.
function rounded(value) {
  const lo = Math.floor(value)
  return value - lo === .5 && lo % 2 === 0 ? lo : Math.round(value)
}

export function positionsFor(spec) {
  // Keep the original positions intact for reset, including after a drag.
  const positions = Object.create(null)
  for (const [id,point] of Object.entries(spec.layout.positions)) positions[id] = {...point}
  return positions
}

export function stage(onChange) {
  let data, order, zoom, fitting = true, grid = false, hover = null, drag = null
  const arrows = {ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]}

  function load(run) {
    data = run
    const {draw_order,background} = run.spec.layout
    order = draw_order.filter(id => id!==background)
    hover = drag = null
    fit()
  }

  function fit() {
    const [w,h] = data.size
    // Ignore scrollbars from a previous, larger zoom when fitting the canvas.
    const limit = Math.floor(Math.min(port.offsetWidth / w, port.offsetHeight / h))
    scale(Math.max(1,Math.min(8,limit)),true)
  }

  function scale(next,auto=false) {
    fitting = auto
    zoom = next
    document.querySelectorAll('[data-zoom]').forEach(btn =>
      btn.setAttribute('aria-pressed', !fitting && Number(btn.dataset.zoom)===zoom))
    $('fit').setAttribute('aria-pressed',fitting)
    $('fit').textContent = fitting ? `适应 ${zoom}×` : '适应'
    canvas.width = data.size[0] * zoom
    canvas.height = data.size[1] * zoom
    ctx.imageSmoothingEnabled = false
    port.scrollLeft = (canvas.width-port.clientWidth)/2
    port.scrollTop = (canvas.height-port.clientHeight)/2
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

  function draw() {
    if (!data) return
    ctx.clearRect(0,0,canvas.width,canvas.height)
    const {background} = data.spec.layout
    const bg = data.picks[background]
    if (bg?.img && !data.hidden.has(background)) ctx.drawImage(bg.img,0,0,canvas.width,canvas.height)
    for (const id of order) {
      const s = sprite(id)
      if (s) ctx.drawImage(s.img,s.x*zoom,s.y*zoom,s.w*zoom,s.h*zoom)
    }
    if (grid) {
      ctx.fillStyle = '#090e1c42'
      for (let x=0; x<canvas.width; x+=zoom) ctx.fillRect(x,0,1,canvas.height)
      for (let y=0; y<canvas.height; y+=zoom) ctx.fillRect(0,y,canvas.width,1)
    }
    const s = hover && sprite(hover)
    if (s) {
      ctx.fillStyle = '#74ffcb'
      for (const dx of [0,1]) for (const dy of [0,1]) {
        const x = (s.x + dx*s.w)*zoom + (dx ? 3 : -3)
        const y = (s.y + dy*s.h)*zoom + (dy ? 3 : -3)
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
  }

  function move(x,y) {
    const point = data.positions[data.active]
    if (!point) return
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
    if (!data || !arrows[e.key] || !data.positions[data.active] || $('roll').open ||
        !$('run-list').hidden || ['INPUT','TEXTAREA'].includes(e.target.tagName)) return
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
    data.positions = positionsFor(data.spec)
    draw()
    onChange(false)
  }
  $('fit').onclick = fit
  new ResizeObserver(() => {
    if (data && fitting) fit()
  }).observe(port,{box:'border-box'})
  $('grid').onclick = () => {
    grid = !grid
    $('grid').setAttribute('aria-pressed',grid)
    $('grid').title = grid ? '隐藏像素网格' : '显示像素网格'
    draw()
  }
  document.querySelectorAll('[data-zoom]').forEach(btn =>
    btn.onclick = () => scale(Number(btn.dataset.zoom)))
  $('expand').onclick = async () => {
    if (document.fullscreenElement) await document.exitFullscreen()
    else await $('stage').requestFullscreen()
  }
  document.addEventListener('fullscreenchange', () => {
    $('expand').title = document.fullscreenElement ? '退出全屏' : '展开舞台'
    $('expand').innerHTML = icon(document.fullscreenElement ? 'shrink' : 'expand')
    if (fitting) fit()
    else scale(zoom)
  })
  return {load, draw}
}
