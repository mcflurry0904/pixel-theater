export const $ = id => document.getElementById(id)
export const pad = n => String(Number(n)).padStart(2,'0')
export const kinds = {background:'背景', character:'角色', prop:'道具', vfx:'特效',
  overlay:'遮罩', icon:'图标', ui:'界面', tile:'瓦片'}
const palettes = {endesga32:'缤纷全彩', pico8:'街机亮彩', gameboy4:'掌机青绿'}
const grids = {crisp:'清晰', retro:'复古'}
export const paletteName = key => Object.hasOwn(palettes,key) ? palettes[key] : '自定义'
export const gridName = key => Object.hasOwn(grids,key) ? grids[key] : '自定义'

// Older imports can use their internal key as the display label.
export function slotName(slot) {
  const label=slot.label?.trim()
  return label && label!==slot.id && label!==slot.slot_id && !/\w_\w/.test(label)
    ? label : kinds[slot.kind] || '素材'
}

export function qualityTip(qa) {
  if (!qa) return '图片暂时打不开，请重新上传'
  if (qa.passed) return ''
  if (qa.cutout_warning) return '边缘未抠净，建议再画一张或微修'
  if (qa.semi_transparent_pixels) return '还有半透明的边缘，请用橡皮擦清理'
  if (qa.unique_colors?.count===0) return '画面是空的，请换一张图'
  if (qa.unique_colors?.all_in_palette===false) return '有颜色不在色板里，请微修换色'
  if (qa.mixels_warning) return '像素大小不均，试试改尺寸或再画一张'
  return '这张图还不能导出，请微修或换一张'
}

export const slotEndpoint = (run,slot) =>
  '/runs/'+encodeURIComponent(run.meta.run_id)+'/slots/'+encodeURIComponent(slot.id)

// Never echo raw service responses. They can contain internal names, file paths
// and configuration details, including in a job's error field.
const advice = [
  [/没有达到阈值/, '没找到足够相似的素材，请降低相似度要求或改为在线生成。'],
  [/库中素材与/, '这张素材的画风、尺寸或动作不合适，请换一张。'],
  [/查库次数/, '一次查找的素材太多了，请分几次添加。'],
  [/资产库|数据库|PostgreSQL|S3|Embedding|DATABASE_URL/i, '暂时连不上资产库，请稍后再试。你也可以先下载素材包。'],
  [/缺少环境变量 VOLCENGINE/, '还没连接火山方舟，请设置好密钥并重启画室，或选择手动导入。'],
  [/缺少环境变量|COLAB_/, '当前绘图服务还没准备好，请在「更多设置」里换一个，或手动导入图片。'],
  [/鉴权|访问被拒|HTTP 40[13]/, '在线服务没有授权，请检查账号权限或密钥后重试。'],
  [/余额|限流|配额/, '在线服务额度不足或使用太频繁，请稍后重试，或手动导入图片。'],
  [/超时|连接失败/, '在线服务暂时没有回应，请检查网络后重试。'],
  [/planner/, '暂时没能整理出画面元素，试试简短描述，或手动添加素材。'],
  [/主参考图派生|多状态角色/, '同一个角色画多个动作，请在「更多设置」里选火山方舟或 Colab。'],
  [/基准图|主参考图/, '请先为这个角色画好第一个动作，再画其他动作。'],
  [/未返回有效|生图通道|模型|接口不可用/, '暂时画不出来，请稍后重试，或新建创作并更换绘图服务。'],
  [/队列已满|仍在生成/, '画室正在忙，请等当前创作完成后再试。'],
  [/生图上限为 0/, '当前画室已暂停在线生成，请先上传图片。'],
  [/预算|生图候选数/, '预计张数超出限制，请在「更多设置」里减少每项张数。'],
  [/宽高比/, '图片太狭长了，请调整尺寸，让长边不超过短边的 4 倍。'],
  [/逻辑宽高/, '宽和高都要填 1 至 512 之间的整数。'],
  [/frames|展开后不能/, '画面太多了，请减少动画帧数或分几次创作。'],
  [/过长|字符的文本/, '描述太长了，请精简素材名称或画面描述。'],
  [/任务不存在|找不到这个批次/, '没有找到这幅作品，请打开「我的作品」刷新列表。'],
  [/边被占满|透明轮廓|透明区域不足/, '边缘还没抠干净，请微修擦去多余的背景，或再画一张。'],
  [/复检|质检|无合格候选|QA/, '有图片暂时不能用，请查看作品，微修或换一张图。'],
  [/原图 SHA|原候选图已变动/, '原图已被改动，请重新上传后再试。'],
  [/24 MiB/, '图片太大了，请上传不超过 24 MB 的图片。'],
  [/单帧 PNG|PNG 编码/, '图片打不开，请换一张静态 PNG 图片。'],
  [/批次|候选|符号链接|导出文件/, '作品文件缺失或无法读取，请刷新作品或重新上传图片。'],
  [/色板/, '请重新选择配色，或检查自定义颜色是否填写完整。'],
  [/参数缺失/, '请检查输入的内容和数字范围后再试。'],
]

export function friendlyError(message, status) {
  const match=advice.find(([pattern])=>pattern.test(message))
  if (match) return match[1]
  if (status===413) return '提交的内容太多，请减少素材数量或缩小图片后再试。'
  if (status===502 || status===503) return '资产库暂时不可用，请稍后重试。'
  return '操作没有完成，请稍后重试。如果问题持续，请重启画室。'
}

export async function request(path, body) {
  let r
  try {
    r = await fetch('/api'+path, body === undefined ? {} : {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
    })
  } catch {
    throw Error('连接已断开，请确认画室还在运行，然后刷新页面。')
  }
  if (!r.ok) {
    const data = await r.json().catch(()=>null)
    throw Error(friendlyError(data?.detail,r.status))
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
