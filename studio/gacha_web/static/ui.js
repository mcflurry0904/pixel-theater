export const $ = id => document.getElementById(id)
export const pad = n => String(Number(n)).padStart(2,'0')
export const kinds = {background:'背景', character:'角色', prop:'道具', vfx:'特效',
  overlay:'遮罩', icon:'图标', ui:'界面', tile:'瓦片'}
export const slotEndpoint = (run,slot) =>
  '/runs/'+encodeURIComponent(run.meta.run_id)+'/slots/'+encodeURIComponent(slot.id)

export async function request(path, body) {
  const r = await fetch('/api'+path, body === undefined ? {} : {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
  })
  if (!r.ok) {
    const detail = (await r.json().catch(()=>({}))).detail
    const text = Array.isArray(detail) ? detail.map(error=>error.msg).join(' · ') : detail
    throw Error(typeof text==='string' && text || '请求失败，请检查批次数据和输入')
  }
  return r
}

export function notice(id, text='', error=true) {
  const node=$(id)
  node.textContent=text
  node.classList.toggle('error',error)
  node.hidden=!text
}

export function options(select, items, value) {
  select.replaceChildren(...items.map(([key,text])=>new Option(text,key)))
  if (value!==undefined) select.value=value
}

export function download(blob, name) {
  const link=document.createElement('a')
  link.download=name
  link.href=URL.createObjectURL(blob)
  link.click()
  setTimeout(()=>URL.revokeObjectURL(link.href),30000)
}

document.querySelectorAll('[data-close]').forEach(button=>{
  button.onclick=()=>button.closest('dialog').close()
})
