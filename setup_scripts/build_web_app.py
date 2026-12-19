"""
Build a PmagPy application for the browser, on a folder the analyst opens, as a static site.

    python setup_scripts/build_web_app.py directions              # dist/web_directions/
    python -m http.server -d dist/web_directions 8001             # then http://localhost:8001

Directions, Intensity, Rock Magnetism and Anisotropy (APPS): the same build as PmagPy
Convert's (build_web_convert.py, same environment), with the application's page
(``programs/pmagpy_<app>/web.py``, on ``pmagpy_panel.web_app``), its example study
packed with it, and two additions to what Panel writes, which let Python work on a
folder of the analyst's computer:

* the page (index.html): ``pmagpyOpenFolder()`` asks the browser for a folder and
  hands it to the worker. Chrome and Edge give the folder itself; other browsers
  give its files, which are copied into the browser's storage for this site and
  that copy is handed over. A copy is named by the folder's name and a fingerprint
  of its files, so another folder of the same name, or the folder after its files
  changed, is never opened as the earlier copy: the page asks whether to open the
  stored copy, replace it or keep both. ``pmagpyManageCopies()`` lists the stored
  copies and deletes them. ``pmagpyOpenExample()`` opens the example study, kept
  in that storage. While a change has not reached the folder, closing the tab asks
  first; when the storage is full, the page says so and the application stops
  saying that its changes are saved.
* the worker (index.js): mounts the folder (Pyodide's ``mountNativeFS``), opens it
  in the application, and after each change from the page writes back to the
  folder what Python wrote in it (``syncfs``).

build_web_apps.py builds them all, with Convert, into one site.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_web_convert import ROOT, build  # noqa: E402

#: the applications built on the folder bridge: (title, the module with create_web_app and open_mounted, the
#: example study's folder in data_files/3_0)
APPS = {
    "directions": ("PmagPy Directions", "pmagpy_directions.web", "McMurdo"),
    "intensity": ("PmagPy Intensity", "pmagpy_intensity.web", "Megiddo"),
    "rockmag": ("PmagPy Rock Magnetism", "pmagpy_rockmag.web", "ECMB_rockmag"),
    "anisotropy": ("PmagPy Anisotropy", "pmagpy_anisotropy.web", "McMurdo"),
}
#: the tables of an example study packed with the page
EXAMPLE_TABLES = ("contribution", "locations", "sites", "samples", "specimens", "measurements", "ages", "criteria")
#: Convert's example lab files, packed with every page of the build (unused by these)
EXAMPLE = os.path.join(ROOT, "data_files", "convert_2_magic", "cit_magic", "PI47")


def example_study(dataset: str) -> dict:
    """The tables of ``data_files/3_0/<dataset>`` to pack with a page, as ``build(folders=...)`` takes them."""
    folder = os.path.join(ROOT, "data_files", "3_0", dataset)
    return {"example_study": [os.path.join(folder, f"{t}.txt") for t in EXAMPLE_TABLES
                              if os.path.isfile(os.path.join(folder, f"{t}.txt"))]}


#: added to the worker before its message handler
WORKER_FUNCTIONS = r"""
// ----- PmagPy: a folder of the analyst's computer, mounted for Python -----
let pmagpyFS = null
let pmagpyMounts = 0
let pmagpySyncTimer = null
let pmagpyPending = false          // Python is about to write into the folder (an autosave deferred by a moment)
let pmagpySyncing = null           // the write under way, if any: one at a time
let pmagpyStorageFull = false
const PMAGPY_SYNC_DELAY = 300      // ms after the last change before the folder is written

// called from Python (pmagpy_panel.runtime.folder_changed): a write into the folder is pending, or done
self.pmagpyFolderChanged = (pending) => {
  pmagpyPending = !!pending
  if (pmagpyPending) {
    if (pmagpyFS) self.postMessage({type: 'pmagpy-dirty'})
  } else {
    pmagpyScheduleSync()
  }
}

function pmagpyScheduleSync() {
  if (!pmagpyFS) return
  self.postMessage({type: 'pmagpy-dirty'})
  clearTimeout(pmagpySyncTimer)
  pmagpySyncTimer = setTimeout(pmagpySync, PMAGPY_SYNC_DELAY)
}

function pmagpyFull(e) {
  return e && (e.name === 'QuotaExceededError' || /quota|space|full/i.test(String(e.message || e)))
}

// tells the application whether its changes reach the storage: its header must not say "saved" when they do not
async function pmagpyStorageState(full, reason) {
  if (full === pmagpyStorageFull) return
  pmagpyStorageFull = full
  self.postMessage({type: 'pmagpy-storage', full: full, msg: reason})
  const locals = self.pyodide.toPy({full: full, reason: reason})
  try {
    await self.pyodide.runPythonAsync(`
from pmagpy_panel.web_app import storage_state
storage_state(full, reason)
`, {locals})
  } catch (e) {
    console.log(e)
  } finally {
    locals.destroy()
  }
}

async function pmagpySync() {
  if (!pmagpyFS) return
  if (pmagpySyncing) {                 // a write is under way: this one follows it
    await pmagpySyncing
    return pmagpyScheduleSync()
  }
  const start = performance.now()
  let done
  pmagpySyncing = new Promise((resolve) => { done = resolve })
  try {
    await pmagpyFS.syncfs()
    // after a write refused for lack of space, a later write that succeeds does not make the copy whole (the
    // files refused are not written again): the page goes on saying that changes are not saved until it is reloaded
    self.postMessage({type: 'pmagpy-synced', ms: performance.now() - start, at: Date.now(), pending: pmagpyPending})
  } catch (e) {
    console.log(e)
    if (pmagpyFull(e)) {
      await pmagpyStorageState(true, String(e.message || e))
    } else {
      self.postMessage({type: 'pmagpy-error', msg: `Changes could not be written to the folder (${e.name || 'error'}: `
                                                    + `${e.message || e}).`})
    }
  } finally {
    pmagpySyncing = null
    done()
  }
}

function pmagpyStatus(text) {
  self.postMessage({type: 'pmagpy-status', msg: text})
}

async function pmagpyMount(msg) {
  // msg.key: the copy in the browser's storage (studies/<key>), msg.label: the folder's own name, which the
  // applications show; msg.handle: the folder itself (Chrome, Edge)
  const label = msg.label || msg.key || (msg.handle && msg.handle.name) || 'study'
  pmagpyStatus(`opening ${label}`)
  self.postMessage({type: 'pmagpy-opening', label: label})
  pmagpyMounts += 1
  // the folder's own name at the end of the path
  const path = `/mnt/${pmagpyMounts}/${label.replace(/[^A-Za-z0-9_.-]+/g, '_')}`
  const start = performance.now()
  let handle = msg.handle
  let memory = false
  try {
    if (!handle) {       // a copy in the browser's storage: opened here, by key (a handle of it does not reach a worker in every browser)
      const create = {create: msg.kind === 'example'}
      try {
        const root = await navigator.storage.getDirectory()
        handle = await (await root.getDirectoryHandle('studies', create)).getDirectoryHandle(msg.key, create)
        if (msg.kind === 'example') {          // when the example was first kept, for the list of stored copies
          const info = await root.getDirectoryHandle('study_info', {create: true})
          try { await info.getFileHandle(`${msg.key}.json`) } catch (e) {
            const writable = await (await info.getFileHandle(`${msg.key}.json`, {create: true})).createWritable()
            await writable.write(JSON.stringify({label: msg.key, source: 'example', copied: Date.now()}))
            await writable.close()
          }
        }
      } catch (e) {
        if (msg.kind !== 'example') throw e
        memory = true    // no storage for the site (a private window): the example is opened in memory, and not kept
      }
    }
    if (!memory) {
      pmagpyStatus('mounting')
      pmagpyFS = await self.pyodide.mountNativeFS(path, handle)
      pmagpyStatus('mounted')
    }
  } catch (e) {
    console.log(e)
    const why = e.name === 'NotFoundError' ? `there is no copy named “${label}” in this browser's storage`
      : e.name === 'SecurityError' ? "this browser window does not let the site keep files" : `${e.name || 'error'}: ${e.message || e}`
    self.postMessage({type: 'pmagpy-opened', ok: false, msg: `${label} could not be opened: ${why}.`})
    return
  }
  const ms = performance.now() - start
  const locals = self.pyodide.toPy({path: memory ? `/tmp/${msg.key}` : path, name: label,
                                    kind: memory ? 'memory' : msg.kind, ms: ms})
  let ok = false
  try {
    ok = await self.pyodide.runPythonAsync(`
from __MODULE__ import open_mounted
open_mounted(path, name, kind, ms)
`, {locals})
    pmagpyStatus('opened')
  } catch (e) {
    console.log(e)
    self.postMessage({type: 'pmagpy-opened', ok: false, msg: `${label} could not be opened (${e.message || e}).`})
    return
  } finally {
    locals.destroy()
  }
  self.postMessage({type: 'pmagpy-opened', ok: !!ok, key: msg.key || '', label: label})
  pmagpyScheduleSync()
}
"""

#: the worker's message handler takes the folder
WORKER_HANDLER = r"""  } else if (msg.type === 'pmagpy-mount') {
    await pmagpyMount(msg)
  } else if (msg.type === 'location') {"""

#: added to the page. The copies in the browser's storage are ``studies/<key>/`` of the site's private
#: storage, the key the folder's name and a fingerprint of its files (two folders of one name are two copies);
#: ``study_info/<key>.json`` says where each came from
PAGE_SCRIPT = r"""
<style>
  #pmagpy-dialog { position: fixed; inset: 0; z-index: 3000; display: none; align-items: center; justify-content: center;
                   background: rgba(17,24,39,0.45); font: 14px/1.45 "Inter", "Helvetica Neue", Helvetica, Arial, sans-serif; }
  #pmagpy-dialog .box { background: white; color: #1f2937; border-radius: 8px; padding: 18px 22px; max-width: min(760px, 94vw);
                        max-height: 86vh; overflow: auto; box-shadow: 0 8px 30px rgba(0,0,0,0.3); }
  #pmagpy-dialog h3 { margin: 0 0 10px; font-size: 1.1rem; }
  #pmagpy-dialog .buttons { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 16px; }
  #pmagpy-dialog button { padding: 6px 14px; border-radius: 6px; border: 1px solid #9ca3af; background: white;
                          cursor: pointer; font: inherit; }
  #pmagpy-dialog button.primary { background: #1f4e9c; border-color: #1f4e9c; color: white; }
  #pmagpy-dialog button.danger { background: #c0392b; border-color: #c0392b; color: white; }
  #pmagpy-dialog table { border-collapse: collapse; width: 100%; margin-top: 8px; }
  #pmagpy-dialog td, #pmagpy-dialog th { text-align: left; padding: 5px 8px; border-bottom: 1px solid #e5e7eb;
                                         vertical-align: top; }
  #pmagpy-dialog .muted { color: #6b7280; font-size: 0.9em; }
</style>
<div id="pmagpy-dialog" role="dialog" aria-modal="true"><div class="box"></div></div>
<script>
(() => {
  const esc = window.pmagpyEscape
  const notice = (html, kind, keep) => window.pmagpyNotice(html, kind, keep)
  let unsaved = false
  let opening = false
  let openKey = ''                  // the copy open in this page, which cannot be deleted from it
  const STORAGE_FULL = "<b>Changes are not being saved:</b> this browser's storage for the site is full. Download the "
    + 'study now with “Study (.zip)” in the header. To free space, reload the page and delete stored copies you no '
    + 'longer need (“Stored copies”).'
  pyodideWorker.addEventListener('message', (event) => {
    const msg = event.data
    if (msg.type === 'pmagpy-dirty') {
      unsaved = true
    } else if (msg.type === 'pmagpy-synced') {
      unsaved = !!msg.pending
      window.pmagpyLastSync = msg
    } else if (msg.type === 'pmagpy-status') {
      (window.pmagpyLog = window.pmagpyLog || []).push(msg.msg)
    } else if (msg.type === 'pmagpy-error') {
      window.pmagpyLastError = msg.msg
      notice(esc(msg.msg), 'fail')
    } else if (msg.type === 'pmagpy-storage') {
      window.pmagpyStorageFull = msg.full
      notice(msg.full ? STORAGE_FULL : '', 'fail', msg.full)
    } else if (msg.type === 'pmagpy-opening') {
      opening = window.pmagpyOpening = true
    } else if (msg.type === 'pmagpy-opened') {
      opening = window.pmagpyOpening = false
      if (msg.ok) openKey = msg.key || ''
      else if (msg.msg) { window.pmagpyLastError = msg.msg; notice(esc(msg.msg), 'fail') }
    } else if (msg.type === 'pmagpy-download') {
      const blob = new Blob([msg.data], {type: msg.mime || 'application/octet-stream'})
      const link = document.createElement('a')
      link.href = URL.createObjectURL(blob)
      link.download = msg.name
      document.body.appendChild(link)
      link.click()
      setTimeout(() => { URL.revokeObjectURL(link.href); link.remove() }, 60000)
    }
  })
  // closing the tab while a change has not reached the folder: the browser asks first
  window.addEventListener('beforeunload', (event) => {
    if (unsaved) {
      event.preventDefault()
      event.returnValue = ''
    }
  })

  // ----- a question in the page -----
  const dialog = document.getElementById('pmagpy-dialog')
  // buttons: [label, value, 'primary' | 'danger' | ''] ; resolves with the value, or null when closed
  function ask(title, html, buttons) {
    return new Promise((resolve) => {
      const box = dialog.querySelector('.box')
      box.innerHTML = `<h3>${esc(title)}</h3><div>${html}</div><div class="buttons"></div>`
      const row = box.querySelector('.buttons')
      const finish = (value) => { dialog.style.display = 'none'; document.removeEventListener('keydown', onKey); resolve(value) }
      const onKey = (event) => { if (event.key === 'Escape') finish(null) }
      for (const [label, value, kind] of buttons) {
        const button = document.createElement('button')
        button.textContent = label
        if (kind) button.className = kind
        button.onclick = () => finish(value)
        row.appendChild(button)
      }
      document.addEventListener('keydown', onKey)
      dialog.style.display = 'flex'
      const first = row.querySelector('button.primary') || row.querySelector('button')
      if (first) first.focus()
    })
  }
  window.pmagpyAsk = ask

  // ----- what this browser can do -----
  const support = (async () => {
    if (!navigator.storage || typeof navigator.storage.getDirectory !== 'function') {
      return {ok: false, why: "it does not give web pages a storage for files (the origin private file system)"}
    }
    if (!window.FileSystemFileHandle || !('createWritable' in FileSystemFileHandle.prototype)) {
      return {ok: false, why: 'it cannot write files into the storage it gives web pages (FileSystemFileHandle.createWritable)'}
    }
    try {
      await navigator.storage.getDirectory()
    } catch (e) {
      if (e.name === 'SecurityError') return {ok: false, denied: true,
        why: 'this window does not let the site keep files (a private window, or site data blocked for this site)'}
      return {ok: false, why: `its storage for the site could not be opened (${e.name}: ${e.message})`}
    }
    return {ok: true}
  })()
  function unsupported(s) {
    const what = s.denied ? 'Open the page in a normal window, or allow site data for this site.'
      : 'Use a current version of Chrome, Edge, Firefox or Safari, or install PmagPy Apps on your computer.'
    return `<b>A folder cannot be opened in this browser:</b> ${esc(s.why)}. ${what} The example study opens, but `
      + 'the changes made in it are not kept.'
  }
  support.then((s) => { if (!s.ok && !window.showDirectoryPicker) notice(unsupported(s), 'fail') })

  // ----- the copies in the browser's storage -----
  const ROOT = 'studies', INFO = 'study_info'
  async function dirs(create = false) {
    const root = await navigator.storage.getDirectory()
    return [await root.getDirectoryHandle(ROOT, {create}), await root.getDirectoryHandle(INFO, {create})]
  }
  async function readInfo(info, key) {
    try { return JSON.parse(await (await (await info.getFileHandle(`${key}.json`)).getFile()).text()) } catch (e) { return null }
  }
  async function writeInfo(info, key, record) {
    const writable = await (await info.getFileHandle(`${key}.json`, {create: true})).createWritable()
    await writable.write(JSON.stringify(record))
    await writable.close()
  }
  // every stored copy: {key, label, source, copied, changed, bytes, files}
  async function storedCopies(withSizes = true) {
    let studies, info
    try { [studies, info] = await dirs(false) } catch (e) {
      try { studies = await (await navigator.storage.getDirectory()).getDirectoryHandle(ROOT) } catch (e2) { return [] }
    }
    const out = []
    for await (const key of studies.keys()) {
      let dir
      try { dir = await studies.getDirectoryHandle(key) } catch (e) { continue }
      const record = (info && await readInfo(info, key)) || {}
      const copy = {key, label: record.label || key, source: record.source || (key.endsWith('_example') ? 'example' : 'unknown'),
                    copied: record.copied || 0, files: record.files || null, changed: 0, bytes: 0, count: 0}
      copy.locations = await locationsOf(dir)
      if (withSizes) {
        for await (const name of dir.keys()) {
          try {
            const file = await (await dir.getFileHandle(name)).getFile()
            copy.bytes += file.size; copy.count += 1; copy.changed = Math.max(copy.changed, file.lastModified)
          } catch (e) { copy.count += 1 }      // a folder inside (figures, backups)
        }
      }
      out.push(copy)
    }
    return out.sort((a, b) => (b.changed || b.copied) - (a.changed || a.copied))
  }
  // the locations a copy's locations.txt names, which tell two copies of one folder name apart
  async function locationsOf(dir) {
    try {
      const lines = (await (await (await dir.getFileHandle('locations.txt')).getFile()).text()).split(/\r?\n/)
      const column = lines[1].split('\t').indexOf('location')
      if (column < 0) return ''
      const names = [...new Set(lines.slice(2).map((l) => (l.split('\t')[column] || '').trim()).filter(Boolean))]
      return names.slice(0, 2).join(', ') + (names.length > 2 ? ` and ${names.length - 2} more` : '')
    } catch (e) {
      return ''
    }
  }
  async function deleteCopy(key) {
    const [studies, info] = await dirs(true)
    await studies.removeEntry(key, {recursive: true})
    try { await info.removeEntry(`${key}.json`) } catch (e) {}
  }
  const when = (ms) => ms ? new Date(ms).toLocaleString(undefined, {dateStyle: 'medium', timeStyle: 'short'}) : '–'
  const megabytes = (bytes) => bytes < 1e5 ? `${Math.max(1, Math.round(bytes / 1e3))} kB`
    : bytes < 1e9 ? `${(bytes / 1e6).toFixed(1)} MB` : `${(bytes / 1e9).toFixed(1)} GB`
  const SOURCES = {folder: 'copy of a folder', convert: 'kept by PmagPy Convert', example: 'example study',
                   unknown: 'copy of a folder'}

  async function digestOf(buffer) {
    return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', buffer)))
      .map((b) => b.toString(16).padStart(2, '0')).join('')
  }
  // a fingerprint of the folder's top-level files: their names and contents (names, sizes and dates where the
  // browser cannot hash), and each file's own
  async function fingerprint(files) {
    const each = {}
    const hashing = !!(window.crypto && crypto.subtle)
    for (const file of files) {
      const name = file.webkitRelativePath.split('/')[1]
      each[name] = {size: file.size, digest: hashing ? await digestOf(await file.arrayBuffer()) : `${file.size}:${file.lastModified}`}
    }
    const whole = Object.keys(each).sort().map((n) => `${n}\t${each[n].digest}`).join('\n')
    const bytes = new TextEncoder().encode(whole)
    let key
    if (hashing) {
      key = (await digestOf(bytes)).slice(0, 10)
    } else {                                  // FNV-1a, when the page is not served securely
      let h = 0x811c9dc5
      for (const b of bytes) { h ^= b; h = Math.imul(h, 0x01000193) >>> 0 }
      key = h.toString(16).padStart(8, '0')
    }
    return {key, files: each}
  }
  // the files of `after` that differ from `before` (each {name: {size, digest}}); null when the copy has no record
  function changedFiles(before, after) {
    if (!before) return null
    const names = new Set([...Object.keys(before), ...Object.keys(after)])
    return [...names].filter((n) => !before[n] || !after[n] || before[n].digest !== after[n].digest)
  }
  function differences(changed) {
    if (!changed || !changed.length) return ''
    const shown = changed.slice(0, 6).join(', ') + (changed.length > 6 ? ` and ${changed.length - 6} more` : '')
    return ` ${changed.length} of its files ${changed.length === 1 ? 'differs' : 'differ'} from those the copy was made from (${esc(shown)}).`
  }

  // other browsers: the folder's top-level files, copied into the browser's storage for this site. A copy made from
  // the same files on an earlier visit holds the work done since and is opened as it is. A copy of another folder of
  // the same name, or of this folder as it was before its files changed, is never opened in its place without asking
  async function copyIntoBrowser(files) {
    const label = files[0].webkitRelativePath.split('/')[0]
    const top = files.filter((f) => f.webkitRelativePath.split('/').length === 2 && !f.name.startsWith('.'))
    if (!top.length) {
      notice(`<b>${esc(label)} has no files at its top level.</b> Choose the folder that holds the MagIC tables `
             + '(measurements.txt and the specimens, samples and sites tables) directly.', 'fail')
      return null
    }
    const total = top.reduce((sum, f) => sum + f.size, 0)
    notice(`Reading ${esc(label)} (${top.length} files, ${megabytes(total)}) …`, 'info')
    const print = await fingerprint(top)
    const key = `${label.replace(/[^A-Za-z0-9_.-]+/g, '_').slice(0, 60)}-${print.key}`
    const [studies, info] = await dirs(true)
    let exists = true
    try { await studies.getDirectoryHandle(key) } catch (e) { exists = false }
    if (exists) {
      notice('')
      return {key, label}
    }
    const same = (await storedCopies(true)).filter((c) => c.label === label && c.source !== 'example')
    let replace = []
    if (same.length) {
      notice('')
      // the copy most like the folder chosen (an earlier state of it, most likely); of equals, the latest
      const ranked = same.map((copy, order) => {
        const changed = changedFiles(copy.files, print.files)
        return {copy, changed, score: changed === null ? Infinity : changed.length, order}
      }).sort((a, b) => a.score - b.score || a.order - b.order)
      const old = ranked[0].copy
      const more = same.length > 1 ? ` (there ${same.length > 2 ? `are ${same.length - 1} other copies` : 'is 1 other copy'} `
        + 'of that name)' : ''
      const choice = await ask(`A copy of “${label}” is already in this browser`,
        `<p>A copy of a folder named “${esc(label)}”${old.locations ? ` (${esc(old.locations)})` : ''}, made `
        + `${esc(when(old.copied))}${more}, is in this browser's storage, `
        + `with the work done in it (last changed ${esc(when(old.changed))}). The folder you chose is not the folder that `
        + `copy was made from: it is another folder of the same name, or its files have changed since.`
        + `${differences(ranked[0].changed)}</p>`
        + '<p class="muted">Open the stored copy: the work in it, on the tables as they were when it was made. '
        + 'Replace it: a new copy of the folder you chose; the stored copy and the work in it are deleted. '
        + 'Keep both: a new copy of the folder you chose, beside the stored one.</p>',
        [['Open the stored copy', 'open', ''], ['Replace it', 'replace', 'danger'], ['Keep both', 'both', 'primary'],
         ['Cancel', null, '']])
      if (choice === null) { notice(''); return null }
      if (choice === 'open') { notice(''); return {key: old.key, label} }
      if (choice === 'replace') replace = [old.key]
    }
    const estimate = navigator.storage.estimate ? await navigator.storage.estimate() : null
    if (estimate && estimate.quota && estimate.quota - estimate.usage < total * 1.1) {
      notice(`<b>${esc(label)} was not copied:</b> this browser's storage for the site is full. The folder needs `
             + `${megabytes(total)}; ${megabytes(Math.max(0, estimate.quota - estimate.usage))} is free. Delete stored copies `
             + 'you no longer need (“Stored copies”) and open the folder again.', 'fail')
      return null
    }
    for (const old of replace) await deleteCopy(old)
    const dir = await studies.getDirectoryHandle(key, {create: true})
    try {
      let done = 0
      for (const file of top) {
        const handle = await dir.getFileHandle(file.webkitRelativePath.split('/')[1], {create: true})
        const writable = await handle.createWritable()
        await writable.write(file)
        await writable.close()
        done += 1
        if (top.length > 10 && done % 5 === 0) notice(`Copying ${esc(label)} into this browser's storage: ${done} of ${top.length} files …`, 'info')
      }
      await writeInfo(info, key, {label, source: 'folder', copied: Date.now(), files: print.files})
    } catch (e) {
      try { await studies.removeEntry(key, {recursive: true}) } catch (e2) {}
      throw e
    }
    notice('')
    return {key, label}
  }

  function copyFailed(label, e) {
    const why = (e && e.name === 'QuotaExceededError') ? "this browser's storage for the site is full. Delete stored "
        + 'copies you no longer need (“Stored copies”) and open the folder again.'
      : (e && e.name === 'SecurityError') ? 'this window does not let the site keep files (a private window, or site '
        + 'data blocked for this site). Open the page in a normal window, or allow site data for this site.'
      : `${esc(e && e.name || 'error')}: ${esc(e && e.message || e)}.`
    notice(`<b>${esc(label)} could not be copied into this browser's storage:</b> ${why}`, 'fail')
  }

  function mount(message) {
    if (opening) {
      notice('A study is being opened: wait until it is open.', 'info')
      return
    }
    opening = window.pmagpyOpening = true
    pyodideWorker.postMessage(message)
  }

  // ?study=<key>: a study PmagPy Convert kept in this site's storage; ?example: the example study (the site's
  // front page links it). Either is opened once the page has been drawn
  const params = new URLSearchParams(window.location.search)
  const asked = params.get('study')
  const first = asked ? {type: 'pmagpy-mount', key: asked, label: asked, kind: 'browser'}
    : params.has('example') ? {type: 'pmagpy-mount', key: '__EXAMPLE__', kind: 'example'} : null
  if (first) {
    let sent = false
    pyodideWorker.addEventListener('message', (event) => {
      if (sent || event.data.type !== 'render') return
      sent = true
      const send = () => mount(first)
      const wait = () => (window.Bokeh && Bokeh.documents.length) ? setTimeout(send, 500) : setTimeout(wait, 200)
      wait()
    })
  }

  // the example study packed with the page, kept in the site's storage so that the fits made in it stay
  window.pmagpyOpenExample = () => mount({type: 'pmagpy-mount', key: '__EXAMPLE__', kind: 'example'})

  window.pmagpyOpenFolder = async () => {
    if (opening) {
      notice('A study is being opened: wait until it is open.', 'info')
      return
    }
    if (window.showDirectoryPicker) {
      let handle
      try {
        handle = await window.showDirectoryPicker({id: 'pmagpy-study', mode: 'readwrite'})
      } catch (e) {
        if (e.name !== 'AbortError') notice(`<b>The folder could not be opened:</b> ${esc(e.name)}: ${esc(e.message)}`, 'fail')
        return
      }
      mount({type: 'pmagpy-mount', handle: handle, label: handle.name, kind: 'folder'})
      return
    }
    const s = await support
    if (!s.ok) {
      notice(unsupported(s), 'fail')
      return
    }
    const input = document.createElement('input')
    input.type = 'file'
    input.webkitdirectory = true
    input.onchange = async () => {
      if (!input.files.length) return
      const files = [...input.files]
      const label = files[0].webkitRelativePath.split('/')[0]
      let copy
      try {
        copy = await copyIntoBrowser(files)
      } catch (e) {
        copyFailed(label, e)
        return
      }
      if (!copy) return
      mount({type: 'pmagpy-mount', key: copy.key, label: copy.label, kind: 'browser'})
      // asks the browser to keep the copy when space runs short; Firefox asks the analyst first, so it is not waited for
      if (navigator.storage.persist) navigator.storage.persist()
    }
    input.click()
  }

  // the stored copies: what each is, how large, and a way to open or delete it
  window.pmagpyManageCopies = async () => {
    const s = await support
    if (!s.ok) {
      notice(unsupported(s), 'fail')
      return
    }
    const copies = await storedCopies(true)
    const estimate = navigator.storage.estimate ? await navigator.storage.estimate() : null
    const used = estimate && estimate.quota ? `<p class="muted">The site uses ${megabytes(estimate.usage || 0)} of the `
      + `${megabytes(estimate.quota)} this browser allows it.</p>` : ''
    const rows = copies.map((c, i) => `<tr><td><b>${esc(c.label)}</b>${c.locations ? `<div>${esc(c.locations)}</div>` : ''}`
      + `<div class="muted">${esc(SOURCES[c.source] || c.source)}`
      + `${c.key !== c.label ? ` · ${esc(c.key)}` : ''}</div></td><td>${esc(when(c.copied))}</td><td>${esc(when(c.changed))}</td>`
      + `<td>${c.count} files, ${megabytes(c.bytes)}</td><td style="white-space:nowrap">`
      + `<button data-open="${i}">Open</button> <button data-delete="${i}"${c.key === openKey ? ' disabled title="open in this page"' : ''}>Delete</button></td></tr>`).join('')
    const box = dialog.querySelector('.box')
    box.innerHTML = '<h3>Stored copies in this browser</h3>'
      + '<p>Folders opened in Firefox and Safari, studies kept by PmagPy Convert and the example studies are copies in this '
      + "browser's storage for the site, with the work done in them. Deleting a copy deletes that work: download what "
      + 'you need first (“Study (.zip)” in the header, once the study is open). The folders on your disk are not affected.</p>'
      + used + (copies.length ? `<table><tr><th>Study</th><th>Copied</th><th>Last changed</th><th>Size</th><th></th></tr>${rows}</table>`
                 : '<p class="muted">No copies are stored.</p>')
      + '<div class="buttons"><button class="primary" data-close>Close</button></div>'
    const close = () => { dialog.style.display = 'none' }
    box.querySelector('[data-close]').onclick = close
    box.querySelectorAll('[data-open]').forEach((button) => {
      button.onclick = () => {
        const c = copies[+button.dataset.open]
        close()
        mount(c.source === 'example' ? {type: 'pmagpy-mount', key: c.key, kind: 'example'}
              : {type: 'pmagpy-mount', key: c.key, label: c.label, kind: 'browser'})
      }
    })
    box.querySelectorAll('[data-delete]').forEach((button) => {
      button.onclick = async () => {
        const c = copies[+button.dataset.delete]
        if (button.dataset.confirm !== '1') {
          button.dataset.confirm = '1'
          button.textContent = 'Confirm: delete'
          button.className = 'danger'
          return
        }
        try {
          await deleteCopy(c.key)
        } catch (e) {
          notice(`<b>${esc(c.label)} could not be deleted:</b> ${esc(e.name)}: ${esc(e.message)}`, 'fail')
          return
        }
        window.pmagpyManageCopies()
      }
    })
    dialog.style.display = 'flex'
  }
  window.pmagpyStoredCopies = storedCopies
})()
</script>
"""


def folder_bridge(module: str, example: str):
    """The step that adds the folder bridge to a built page, for the application in `module`."""
    return lambda site: add_folder_bridge(site, module, f"{example}_example")


def add_folder_bridge(site: str, module: str, example: str) -> None:
    """Add the folder picker to the page and the mount and write-back to the worker.

    Args:
        module: the application's module with ``open_mounted``.
        example: the name of the example study's copy in the browser's storage.
    """
    script = os.path.join(site, "index.js")
    with open(script, encoding="utf-8") as fh:
        text = fh.read()
    first_line_end = text.index("\n") + 1          # after the import of loadPyodide
    after_patch = "    self.postMessage({type: 'idle'})\n"
    handler = "  } else if (msg.type === 'location') {"
    for needle in (after_patch, handler):
        if text.count(needle) != 1:
            sys.exit(f"index.js no longer has {needle.strip()!r} once: look at what this Panel writes")
    text = text[:first_line_end] + WORKER_FUNCTIONS.replace("__MODULE__", module) + text[first_line_end:]
    text = text.replace(after_patch, after_patch + "    pmagpyScheduleSync()\n")
    text = text.replace(handler, WORKER_HANDLER)
    with open(script, "w", encoding="utf-8") as fh:
        fh.write(text)
    page = os.path.join(site, "index.html")
    with open(page, encoding="utf-8") as fh:
        text = fh.read()
    if text.count("</body>") != 1 or "const pyodideWorker" not in text:
        sys.exit("index.html no longer has one </body> and the pyodideWorker: look at what this Panel writes")
    with open(page, "w", encoding="utf-8") as fh:
        fh.write(text.replace("</body>", PAGE_SCRIPT.replace("__EXAMPLE__", example) + "</body>"))


def build_app(key: str, out: str) -> str:
    """Build one application's page into ``out``."""
    title, module, dataset = APPS[key]
    return build(out, title=title, page_code=f"from {module} import create_web_app\n\ncreate_web_app().servable()\n",
                 example=EXAMPLE, after=folder_bridge(module, dataset), folders=example_study(dataset))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("app", choices=sorted(APPS))
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    build_app(args.app, args.out or os.path.join(ROOT, "dist", f"web_{args.app}"))
