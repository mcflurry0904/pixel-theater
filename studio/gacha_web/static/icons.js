const paths = {
  history:'M3 5v5h5M3.3 10a9 9 0 1 1 .7 7M12 7v5l4 2',
  reset:'M3 5v6h6M3 11a9 9 0 1 1 2 7',
  refresh:'M21 3v6h-6M3 21v-6h6M21 9a9 9 0 0 0-16-3M3 15a9 9 0 0 0 16 3',
  swap:'M3 8h17l-4-4M21 16H4l4 4',
  down:'M6 9l6 6 6-6', up:'M6 15l6-6 6 6',
  download:'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
  grid:'M3 3h18v18H3zM9 3v18m6-18v18M3 9h18M3 15h18',
  expand:'M3 9V3h6m6 0h6v6M3 15v6h6m6 0h6v-6',
  shrink:'M9 3v6H3m12-6v6h6M3 15h6v6m6 0v-6h6',
  frame:'M3 8V3h5M3 16v5h5m8-18h5v5m0 8v5h-5M7 8h10v8H7z',
  view:'M3 5h18v14H3zM6 15l4-4 3 3 2-2 3 3M15 9h.5',
  move:'M12 2v20M2 12h20M9 5l3-3 3 3M5 9l-3 3 3 3M9 19l3 3 3-3M19 9l3 3-3 3',
  layers:'M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
  cards:'M5 17l-3-2 5-12 3 1M7 19l3-15 4 1m-2 2h10v14H12zM17 12v4m-2-2h4',
  checkCircle:'M9 12l2 2 4-4M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0',
  check:'M5 12l5 5L20 7',close:'M5 5l14 14M5 19L19 5',
  eye:'M2 12Q12-3 22 12 12 27 2 12z M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  hidden:'M3 3l18 18M3 12q2-4 5-5m3-1q6-1 11 6l-3 4M5 15q6 6 11 2',
  dice:'M5 3h14l2 2v14l-2 2H5l-2-2V5zM7 7h.6v.6H7zM16.4 16.4h.6v.6h-.6zM7 16.4h.6v.6H7zM16.4 7h.6v.6h-.6zM11.7 11.7h.6v.6h-.6z',
  person:'M8 6a4 4 0 1 1 8 0 4 4 0 1 1-8 0M5 21v-3q0-5 7-5t7 5v3z',
  spark:'M12 2l2.8 7.2L22 12l-7.2 2.8L12 22l-2.8-7.2L2 12l7.2-2.8z',
  box:'M3 7l9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5m-9 5v10M7.5 4.5l9 5',
  info:'M12 8h.1m0 4v5M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0'
}
export const icon = name => `<svg aria-hidden="true" viewBox="0 0 24 24"><path d="${paths[name]}"/></svg>`
document.querySelectorAll('[data-icon]').forEach(el => el.outerHTML = icon(el.dataset.icon))
