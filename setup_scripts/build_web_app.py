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
  that copy is handed over. ``pmagpyOpenExample()`` opens the example study, kept
  in that storage. While a change has not reached the folder, closing the tab asks
  first.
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

async function pmagpySync() {
  if (!pmagpyFS) return
  const start = performance.now()
  try {
    await pmagpyFS.syncfs()
    self.postMessage({type: 'pmagpy-synced', ms: performance.now() - start, at: Date.now(), pending: pmagpyPending})
  } catch (e) {
    console.log(e)
    self.postMessage({type: 'pmagpy-error', msg: `The folder could not be written: ${e}`})
  }
}

function pmagpyStatus(text) {
  self.postMessage({type: 'pmagpy-status', msg: text})
}

async function pmagpyMount(msg) {
  pmagpyStatus(`opening ${msg.name || (msg.handle && msg.handle.name)}`)
  pmagpyMounts += 1
  // the folder's own name at the end of the path, which the applications show
  const folderName = (msg.name || (msg.handle && msg.handle.name) || 'study').replace(/[^A-Za-z0-9_.-]+/g, '_')
  const path = `/mnt/${pmagpyMounts}/${folderName}`
  const start = performance.now()
  let handle = msg.handle
  let memory = false
  try {
    if (!handle) {       // a copy in the browser's storage: opened here, by name (a handle of it does not reach a worker in every browser)
      const create = {create: msg.kind === 'example'}
      try {
        const root = await navigator.storage.getDirectory()
        handle = await (await root.getDirectoryHandle('studies', create)).getDirectoryHandle(msg.name, create)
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
    self.postMessage({type: 'pmagpy-error', msg: `The folder could not be opened: ${e}`})
    return
  }
  const ms = performance.now() - start
  const locals = self.pyodide.toPy({path: memory ? `/tmp/${msg.name}` : path, name: memory ? msg.name : handle.name,
                                    kind: memory ? 'memory' : msg.kind, ms: ms})
  try {
    await self.pyodide.runPythonAsync(`
from __MODULE__ import open_mounted
open_mounted(path, name, kind, ms)
`, {locals})
    pmagpyStatus('opened')
  } catch (e) {
    console.log(e)
    self.postMessage({type: 'pmagpy-error', msg: `The study could not be opened: ${e}`})
  } finally {
    locals.destroy()
  }
  pmagpyScheduleSync()
}
"""

#: the worker's message handler takes the folder
WORKER_HANDLER = r"""  } else if (msg.type === 'pmagpy-mount') {
    await pmagpyMount(msg)
  } else if (msg.type === 'location') {"""

#: added to the page
PAGE_SCRIPT = r"""
<script>
(() => {
  let unsaved = false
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
      alert(msg.msg)
    }
  })
  // closing the tab while a change has not reached the folder: the browser asks first
  window.addEventListener('beforeunload', (event) => {
    if (unsaved) {
      event.preventDefault()
      event.returnValue = ''
    }
  })

  // other browsers: the folder's files, copied into the browser's storage for this site. A copy made
  // on an earlier visit is kept as it is (it holds the work); only files it lacks are added
  async function copyIntoBrowser(files) {
    const name = files[0].webkitRelativePath.split('/')[0]
    const root = await navigator.storage.getDirectory()
    const studies = await root.getDirectoryHandle('studies', {create: true})
    const dir = await studies.getDirectoryHandle(name, {create: true})
    const have = new Set()
    for await (const key of dir.keys()) have.add(key)
    for (const file of files) {
      const parts = file.webkitRelativePath.split('/')
      if (parts.length !== 2 || have.has(parts[1])) continue     // the MagIC tables are at the top of the folder
      const handle = await dir.getFileHandle(parts[1], {create: true})
      const writable = await handle.createWritable()
      await writable.write(file)
      await writable.close()
    }
    return name
  }

  // ?study=<name>: a study PmagPy Convert kept in this site's storage; ?example: the example study (the site's
  // front page links it). Either is opened once the page has been drawn
  const params = new URLSearchParams(window.location.search)
  const asked = params.get('study')
  const mount = asked ? {type: 'pmagpy-mount', name: asked, kind: 'browser'}
    : params.has('example') ? {type: 'pmagpy-mount', name: '__EXAMPLE__', kind: 'example'} : null
  if (mount) {
    let sent = false
    pyodideWorker.addEventListener('message', (event) => {
      if (sent || event.data.type !== 'render') return
      sent = true
      const send = () => pyodideWorker.postMessage(mount)
      const wait = () => (window.Bokeh && Bokeh.documents.length) ? setTimeout(send, 500) : setTimeout(wait, 200)
      wait()
    })
  }

  // the example study packed with the page, kept in the site's storage so that the fits made in it stay
  window.pmagpyOpenExample = () => {
    pyodideWorker.postMessage({type: 'pmagpy-mount', name: '__EXAMPLE__', kind: 'example'})
  }

  window.pmagpyOpenFolder = async () => {
    if (window.showDirectoryPicker) {
      let handle
      try {
        handle = await window.showDirectoryPicker({id: 'pmagpy-study', mode: 'readwrite'})
      } catch (e) {
        if (e.name !== 'AbortError') alert(`The folder could not be opened: ${e}`)
        return
      }
      pyodideWorker.postMessage({type: 'pmagpy-mount', handle: handle, kind: 'folder'})
      return
    }
    const input = document.createElement('input')
    input.type = 'file'
    input.webkitdirectory = true
    input.onchange = async () => {
      if (!input.files.length) return
      try {
        const name = await copyIntoBrowser([...input.files])
        pyodideWorker.postMessage({type: 'pmagpy-mount', name: name, kind: 'browser'})
        // asks the browser to keep the copy when space runs short; Firefox asks the analyst first, so it is not waited for
        if (navigator.storage.persist) navigator.storage.persist()
      } catch (e) {
        alert(`The folder could not be copied into the browser's storage (${e}). In a private window the browser `
              + `keeps no files: open the page in a normal window.`)
      }
    }
    input.click()
  }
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
