"""
Build PmagPy Convert, the web edition (programs/pmagpy_apps/web.py), as a static site.

    python setup_scripts/build_web_convert.py                     # dist/web_convert/
    python setup_scripts/build_web_convert.py --out some/folder
    python -m http.server -d dist/web_convert                     # then http://localhost:8000

The site is a page that loads Python (Pyodide) in the visitor's browser and runs
PmagPy there; any web server can hold it, GitHub Pages included. It contains a
wheel of this tree as it is on disk, so build from a clean checkout. The page
says which commit it was made from.

Needs the environment of web_convert_requirements.txt, beside this file: Panel chooses the Pyodide and Bokeh that go with it,
and the packages that come from PyPI are held at the versions in PINNED, so
that a site built twice is the same site. After changing any of them, run the
browser test (programs/pmagpy_apps/check_web.py) on the result.

The wheel carries PmagPy compiled for the Python of that Pyodide, so that the
browser does not compile it at every visit (about half of importing it there).
That needs the same Python here (python3.14 for Pyodide 314), found on the PATH
or named by PMAGPY_PYODIDE_PYTHON; without it the wheel holds the sources only,
which work as well, more slowly.
"""
import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REQUIREMENTS = os.path.join(ROOT, "setup_scripts", "web_convert_requirements.txt")
#: the packages the page takes from PyPI: Panel's dependencies, and openpyxl (with et-xmlfile) for Excel files
PINNED = ("openpyxl==3.1.5", "et-xmlfile==2.0.0", "param==2.5.0", "pyviz-comms==3.0.6", "panel-material-ui==0.17.0",
          "markdown==3.11.4", "markdown-it-py==4.3.0", "mdit-py-plugins==0.7.0", "mdurl==0.1.2", "linkify-it-py==2.2.1")
#: what the loading page says while the packages arrive, by far its longest wait
LOADING = ("Installing environment", "Loading PmagPy: the first visit takes the longest …")
TITLE = "PmagPy Convert"
EXAMPLE = os.path.join(ROOT, "data_files", "convert_2_magic", "cit_magic", "PI47")
PAGE = "from pmagpy_apps.web import create_app\n\ncreate_app().servable()\n"
#: the family's favicon (every application's assets/favicon.png is this one)
FAVICON = os.path.join(ROOT, "programs", "pmagpy_apps", "assets", "favicon.png")
#: how to run the applications without the browser edition, named where the page cannot load
INSTALL_URL = "https://pmagpy.github.io/PmagPy-docs/installation/pmagpy_apps_install.html"

#: Panel's function in the worker that sends each change of the Python document to the page on its own
PANEL_SEND_PATCH = """function sendPatch(patch, buffers, msg_id) {
  self.postMessage({
    type: 'patch',
    patch: patch,
    buffers: buffers
  })
}"""
#: in its place: the changes Python makes in one turn go to the page as one patch. Each patch the page
#: applies costs a pass over the whole document, which in Safari took about 10 ms; a keypress in
#: Directions made some thirty of them. What has to show before Python goes on with a long task goes at
#: once: a pane set loading, anything once the patch has waited PMAGPY_PATCH_WAIT ms, and whatever
#: Python sends ahead itself (pmagpy_panel.runtime.flush_to_page)
SEND_PATCH = """let pmagpyOutbox = null
const PMAGPY_PATCH_WAIT = 100
function sendPatch(patch, buffers, msg_id) {
  if (pmagpyOutbox === null) {
    pmagpyOutbox = {events: [], buffers: new Map(), opened: performance.now()}
    queueMicrotask(pmagpyFlushPatches)
  }
  let now = false
  for (const event of (patch && patch.events) || []) {
    pmagpyOutbox.events.push(event)
    if (event.attr === 'css_classes' && JSON.stringify(event.new || '').includes('pn-loading')) now = true
  }
  if (buffers) for (const [key, value] of buffers) pmagpyOutbox.buffers.set(key, value)
  if (now || performance.now() - pmagpyOutbox.opened > PMAGPY_PATCH_WAIT) pmagpyFlushPatches()
}

function pmagpyFlushPatches() {
  const box = pmagpyOutbox
  pmagpyOutbox = null
  if (box && box.events.length) self.postMessage({type: 'patch', patch: {events: box.events}, buffers: box.buffers})
}
self.pmagpyFlushPatches = pmagpyFlushPatches"""
#: the worker's reply when it has applied a change from the page; the patches it made go first
IDLE = "    self.postMessage({type: 'idle'})\n"
#: the end of Panel's application of a change from the page in the worker
PANEL_APPLIED = "    } finally {\n      locals.destroy()\n    }\n" + IDLE
#: in its place: an error in Python while it applies the change (a callback of the application that
#: raised) is reported to the page, and the worker still says it is idle. Without the catch the error
#: left the page waiting for the worker for good: "Working …" counted on and clicks waited
APPLIED = ("    } catch (e) {\n      pmagpyPythonError(e)\n    } finally {\n      locals.destroy()\n    }\n"
           "    pmagpyFlushPatches()\n" + IDLE)

#: added to the worker of every page: the files it downloads while loading are counted for the page
WORKER_PROGRESS = r"""
// ----- PmagPy: an error in Python, for the page to say (its last line: the exception) -----
function pmagpyPythonError(e) {
  console.error(e)
  const lines = String((e && e.message) || e).trim().split('\n')
  self.postMessage({type: 'pmagpy-python-error', msg: lines[lines.length - 1]})
}

// ----- PmagPy: what the loading page reports -----
{
  const fetchOriginal = self.fetch.bind(self)
  let files = 0, bytes = 0
  self.fetch = async (...args) => {
    const response = await fetchOriginal(...args)
    files += 1
    bytes += Number(response.headers.get('content-length')) || 0
    self.postMessage({type: 'pmagpy-progress', files: files, bytes: bytes})
    return response
  }
}
"""

#: fills in the browser, and the tab on show, in a "Send feedback" link's report when it is followed
FEEDBACK_JS = r"""
window.pmagpyFeedbackHref = (href) => {
  try {
    const url = new URL(href)
    const ua = navigator.userAgent
    const browser = /Edg\//.test(ua) ? 'Edge' : /Firefox\//.test(ua) ? 'Firefox' : /Chrome\//.test(ua) ? 'Chrome'
      : /Safari\//.test(ua) ? 'Safari' : 'another browser'
    const version = (ua.match(/(?:Edg|Firefox|Chrome|Version)\/([\d.]+)/) || [])[1] || ''
    const system = /Mac OS X/.test(ua) ? ' on macOS' : /Windows/.test(ua) ? ' on Windows' : /Linux/.test(ua) ? ' on Linux' : ''
    let tab = ''
    const walk = (root) => {
      for (const el of root.querySelectorAll('*')) {
        if (tab) return
        if (el.classList && el.classList.contains('bk-tab') && el.classList.contains('bk-active')
            && el.getBoundingClientRect().width > 0) tab = el.textContent.trim()
        if (el.shadowRoot) walk(el.shadowRoot)
      }
    }
    walk(document)
    let body = url.searchParams.get('body') || ''
    body = body.replace(/\nBrowser: [^\n]*/, `\nBrowser: ${browser} ${version}${system}`)
    body = body.replace(/\nTab: [^\n]*/, `\nTab: ${tab}`)
    url.searchParams.set('body', body)
    return url.toString()
  } catch (e) {
    return href
  }
}
"""

#: added to every page: a line for problems that is not a browser alert, a check of the browser, the
#: loading page's progress and its failure (a network that blocks the CDN left a spinner turning
#: forever), and a note while Python works on a long task
PAGE_COMMON = r"""
<style>
  #pmagpy-notice { position: fixed; left: 50%; transform: translateX(-50%); top: 58px; z-index: 2000;
                   max-width: min(900px, 94vw); display: none; padding: 10px 40px 10px 16px; border-radius: 6px;
                   font: 14px/1.45 "Inter", "Helvetica Neue", Helvetica, Arial, sans-serif; color: #1f2937;
                   background: #fff7ed; border: 1px solid #f59e0b; box-shadow: 0 2px 10px rgba(0,0,0,0.15); }
  #pmagpy-notice.fail { background: #fef2f2; border-color: #c0392b; }
  #pmagpy-notice.info { background: #eff6ff; border-color: #3b82f6; }
  #pmagpy-notice button.close { position: absolute; right: 8px; top: 6px; border: none; background: none;
                                font-size: 18px; cursor: pointer; color: #6b7280; }
  #pmagpy-notice a { color: #1f4e9c; }
  #pmagpy-working { position: fixed; right: 16px; bottom: 14px; z-index: 2000; display: none; padding: 6px 12px;
                    border-radius: 6px; background: #1f2937; color: white; opacity: 0.85;
                    font: 13px "Inter", "Helvetica Neue", Helvetica, Arial, sans-serif; }
  #loader-error a { color: #1f4e9c; }
</style>
<div id="pmagpy-notice" role="alert"><span></span><button class="close" title="Close" aria-label="Close">&times;</button></div>
<div id="pmagpy-working" aria-live="polite">Working …</div>
<script>
__FEEDBACK__
(() => {
  const escapeHtml = (text) => String(text).replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'})[c])
  window.pmagpyEscape = escapeHtml
  const notice = document.getElementById('pmagpy-notice')
  let lasting = false
  // a message over the page, closed by the analyst; a lasting one (kind 'fail', lasting=true) can only be replaced
  window.pmagpyNotice = (html, kind = '', keep = false) => {
    if (lasting && !keep) return
    lasting = keep
    notice.className = kind
    notice.querySelector('span').innerHTML = html
    notice.querySelector('button.close').style.display = keep ? 'none' : ''
    notice.style.display = html ? 'block' : 'none'
  }
  notice.querySelector('button.close').onclick = () => { notice.style.display = 'none' }

  // ----- loading -----
  const TIMEOUT_S = __TIMEOUT__
  let rendered = false, failed = false, status = '', last = Date.now()
  function loadFailed(reason) {
    if (rendered || failed) return
    failed = true
    const loader = document.getElementById('loader')
    const shown = document.getElementById('loader-error')
    if (!loader || !shown) return
    loader.style.display = 'flex'
    loader.classList.add('error')
    const spinner = loader.querySelector('.spinner')
    if (spinner) spinner.style.display = 'none'
    shown.style.display = 'block'
    shown.innerHTML = `<b>PmagPy could not be loaded</b> (${escapeHtml(reason)}).<br>Check the internet connection `
      + 'and reload the page. The page downloads Python and its packages from cdn.jsdelivr.net, cdn.holoviz.org and '
      + 'cdn.bokeh.org; a network that blocks these sites stops it from loading. The applications can also be installed '
      + 'and run on your computer: <a href="__INSTALL__" target="_blank" rel="noopener">Installing PmagPy Apps locally</a>.'
  }
  window.pmagpyLoadFailed = loadFailed
  if (typeof WebAssembly !== 'object') {
    loadFailed('this browser does not run WebAssembly, which PmagPy needs: use a current version of Chrome, Edge, '
               + 'Firefox or Safari')
  } else if (typeof window.Bokeh === 'undefined') {
    loadFailed("the page's scripts could not be downloaded from cdn.bokeh.org")
  }
  pyodideWorker.addEventListener('error', (event) => {
    loadFailed(event.message ? `the Python worker stopped: ${event.message}`
               : 'Python could not be downloaded from cdn.jsdelivr.net')
  })
  pyodideWorker.addEventListener('message', (event) => {
    const msg = event.data
    last = Date.now()
    if (msg.type === 'render') {
      rendered = true
    } else if (msg.type === 'status') {
      status = msg.msg
    } else if (msg.type === 'pmagpy-progress' && !rendered && !failed) {
      const mb = msg.bytes ? `, ${(msg.bytes / 1e6).toFixed(0)} MB` : ''
      window.panelLoader?.status(`${status.replace(/ …$/, '')} (${msg.files} files downloaded${mb}) …`)
    } else if (msg.type === 'error' && !rendered) {
      loadFailed(msg.msg || 'an error while starting Python')
    } else if (msg.type === 'pmagpy-python-error') {
      window.pmagpyNotice(`<b>Python stopped on an error</b>: ${escapeHtml(msg.msg)}. What the page was doing is `
        + 'incomplete; the page goes on working. "Send feedback", at the top, reports the problem.', 'fail')
    }
  })
  const watch = setInterval(() => {
    if (rendered || failed) { clearInterval(watch); return }
    if (Date.now() - last > TIMEOUT_S * 1000) {
      loadFailed(`nothing arrived for ${TIMEOUT_S / 60} minutes${status ? ` at "${status}"` : ''}`)
      clearInterval(watch)
    }
  }, 1000)

  // ----- a long task in Python: a note, so that a click meanwhile is not taken for lost -----
  const working = document.getElementById('pmagpy-working')
  let busySince = 0
  setInterval(() => {
    const busy = rendered && (pyodideWorker.busy || window.pmagpyOpening)
    busySince = busy ? (busySince || Date.now()) : 0
    const seconds = busy ? Math.round((Date.now() - busySince) / 1000) : 0
    working.style.display = busy && seconds >= 2 ? 'block' : 'none'
    const since = seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${seconds % 60} s`
    working.textContent = window.pmagpyOpening ? `Opening the study … ${since}`
      : `Working … ${since} (clicks wait until this is done)`
  }, 250)
})()
</script>
"""
#: seconds without any word from the worker before the loading page gives up
LOAD_TIMEOUT_S = 120


def add_page_common(site: str) -> None:
    """Add to a built page what every application's page has: see PAGE_COMMON, SEND_PATCH, WORKER_PROGRESS."""
    script = os.path.join(site, "index.js")
    with open(script, encoding="utf-8") as fh:
        text = fh.read()
    for needle in (PANEL_SEND_PATCH, PANEL_APPLIED):
        if text.count(needle) != 1:
            sys.exit(f"index.js no longer has {needle.splitlines()[0].strip()!r} once: look at what this Panel writes")
    first_line_end = text.index("\n") + 1          # after the import of loadPyodide
    text = text.replace(PANEL_SEND_PATCH, SEND_PATCH).replace(PANEL_APPLIED, APPLIED)
    text = text[:first_line_end] + WORKER_PROGRESS + text[first_line_end:]
    with open(script, "w", encoding="utf-8") as fh:
        fh.write(text)
    page = os.path.join(site, "index.html")
    with open(page, encoding="utf-8") as fh:
        text = fh.read()
    if text.count("</body>") != 1 or 'id="loader-error"' not in text or "window.panelLoader" not in text:
        sys.exit("index.html no longer has one </body> and Panel's loader: look at what this Panel writes")
    common = (PAGE_COMMON.replace("__TIMEOUT__", str(LOAD_TIMEOUT_S)).replace("__INSTALL__", INSTALL_URL)
              .replace("__FEEDBACK__", FEEDBACK_JS))
    with open(page, "w", encoding="utf-8") as fh:
        fh.write(text.replace("</body>", common + "</body>"))


def favicon_uri() -> str:
    """The favicon as a data URI, for a page that has no folder of its own to hold it."""
    with open(FAVICON, "rb") as fh:
        return "data:image/png;base64," + base64.b64encode(fh.read()).decode("ascii")


def set_favicon(page: str) -> None:
    """Embed the favicon in a built page.

    The template links it where the desktop launcher serves an application's assets
    (``/<app_id>_assets/favicon.png``), which a static site does not have.
    """
    with open(page, encoding="utf-8") as fh:
        text = fh.read()
    text, found = re.subn(r'<link rel="icon" href="[^"]*"', f'<link rel="icon" href="{favicon_uri()}"', text)
    if found != 1:
        sys.exit(f"{page} has {found} favicon links, not one: look at what this Panel writes")
    with open(page, "w", encoding="utf-8") as fh:
        fh.write(text)


def panel_version() -> str:
    """The Panel that REQUIREMENTS names, the one place it is written."""
    with open(REQUIREMENTS, encoding="utf-8") as fh:
        return next(line.split("==")[1].strip() for line in fh if line.startswith("panel=="))


def commit() -> str:
    """The commit checked out, "" outside a repository or when tracked files differ from it."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    try:
        if git("status", "--porcelain", "--untracked-files=no"):
            print("-W- the tree has uncommitted changes: the page will not name a commit")
            return ""
        return git("rev-parse", "HEAD")
    except (OSError, subprocess.CalledProcessError):
        return ""


def pyodide_python() -> str:
    """The Python of the Pyodide this Panel loads ("3.14" for Pyodide v314.0.7), "" when it cannot be told."""
    from panel.io.convert import PYODIDE_VERSION
    major = PYODIDE_VERSION.lstrip("v").split(".")[0]
    return f"{major[0]}.{major[1:]}" if len(major) >= 3 and major.isdigit() else ""


#: the largest compiled module put in the wheel (bytes)
MAX_BYTECODE = 1_000_000
#: run by the Python of Pyodide: compiles a folder's modules into __pycache__, unchecked against the sources
COMPILE = """
import compileall, py_compile, sys
ok = compileall.compile_dir(sys.argv[1], quiet=2, workers=0,
                            invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
"""


def add_bytecode(wheel: str) -> int:
    """Add to `wheel` (in place) the modules compiled by the Python of Pyodide; returns how many.

    The compiled files are of the "unchecked hash" kind: Python in the browser loads
    them without comparing them with the sources (whose dates a wheel does not keep).
    Modules that compile to more than MAX_BYTECODE (tables of coefficients) are left
    as they are: the browser compiles them if they are ever imported. None are added
    when that Python is not on this computer.
    """
    version = pyodide_python()
    python = os.environ.get("PMAGPY_PYODIDE_PYTHON") or (shutil.which(f"python{version}") if version else None)
    if not python:
        print(f"-W- no python{version or ' of Pyodide'} here: the browser will compile PmagPy at every visit")
        return 0
    found = subprocess.run([python, "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"],
                           capture_output=True, text=True, check=True).stdout.strip()
    if version and found != version:
        sys.exit(f"{python} is Python {found}; Pyodide {version} needs bytecode of Python {version}")
    with tempfile.TemporaryDirectory() as unpacked:
        with zipfile.ZipFile(wheel) as archive:
            archive.extractall(unpacked)
            members = archive.infolist()
            record = next(m.filename for m in members if m.filename.endswith(".dist-info/RECORD"))
        subprocess.run([python, "-c", COMPILE, unpacked], check=True)
        added = sorted(os.path.relpath(os.path.join(folder, name), unpacked).replace(os.sep, "/")
                       for folder, _, names in os.walk(unpacked) for name in names if name.endswith(".pyc")
                       and os.path.getsize(os.path.join(folder, name)) <= MAX_BYTECODE)
        lines = []
        for name in added:
            with open(os.path.join(unpacked, name), "rb") as fh:
                data = fh.read()
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            lines.append(f"{name},sha256={digest},{len(data)}\n")
        with open(os.path.join(unpacked, record), "a", encoding="utf-8") as fh:
            fh.writelines(lines)
        packed = wheel + ".tmp"
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as target:
            for member in members:
                target.write(os.path.join(unpacked, member.filename), member.filename)
            for name in added:
                target.write(os.path.join(unpacked, name), name)
        os.replace(packed, wheel)
    return len(added)


def stamp_versions(site: str) -> None:
    """Put a hash of their content on the URLs of the page's code, so a browser never runs an old copy.

    The page starts a worker from ``./index.js``, which fetches ``index.resources.zip`` (the
    packed PmagPy wheel and the example). Their names are the same in every build, so a browser
    that had cached them ran the previous build's code after an update. With ``?v=<hash>`` the
    URL changes exactly when the content does.
    """
    def digest(path):
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()[:12]

    def stamp(path, old, new):
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        if old not in text:
            sys.exit(f"{os.path.basename(path)} no longer holds {old!r}: look at what this Panel writes")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text.replace(old, new))

    script, page = os.path.join(site, "index.js"), os.path.join(site, "index.html")
    stamp(script, "'index.resources.zip'", f"'index.resources.zip?v={digest(os.path.join(site, 'index.resources.zip'))}'")
    stamp(page, 'new Worker("./index.js"', f'new Worker("./index.js?v={digest(script)}"')


def recompress(path: str) -> None:
    """Rewrite a zip archive with every member compressed (deflate), in place."""
    if not os.path.isfile(path):
        return
    packed = path + ".deflated"
    with zipfile.ZipFile(path) as source, zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as target:
        for member in source.infolist():
            target.writestr(member, source.read(member), compress_type=zipfile.ZIP_DEFLATED)
    os.replace(packed, path)


def build(out: str, title: str = TITLE, page_code: str = PAGE, example: str = EXAMPLE, after=None,
          folders: dict = None) -> str:
    """Make the site in ``out`` (replaced when it exists); returns its path.

    ``title``, ``page_code`` and ``example`` make another application's site from the same
    wheel; ``after(site)`` changes the built files before they are copied to ``out``.
    ``folders`` maps a folder name to the files packed into it with the page (a study the
    page offers as an example), found there by the page's code.
    """
    import panel
    if panel.__version__ != panel_version():
        sys.exit(f"the site is built with Panel {panel_version()}; this environment has {panel.__version__}")
    out = os.path.abspath(out)
    with tempfile.TemporaryDirectory() as work:
        # outside the tree: setup.py would otherwise leave build/ and egg-info in it, and reuse a stale build/
        source = os.path.join(work, "source")
        os.makedirs(source)
        for name in ("pmagpy", "pmag_env", "programs", "SPD"):
            shutil.copytree(os.path.join(ROOT, name), os.path.join(source, name),
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "test_*", "screenshots"))
        for name in ("setup.py", "README.md", "MANIFEST.in"):
            shutil.copy2(os.path.join(ROOT, name), source)
        page = os.path.join(work, "page")
        os.makedirs(page)
        subprocess.run([sys.executable, "-m", "pip", "wheel", "--quiet", "--no-deps", "--wheel-dir", page, source], check=True)
        wheel = next(n for n in os.listdir(page) if n.endswith(".whl"))
        with zipfile.ZipFile(os.path.join(page, wheel)) as archive:
            if "pmagpy/data_model/data_model.json" not in archive.namelist():
                sys.exit(f"{wheel} does not hold the MagIC data model")
        compiled = add_bytecode(os.path.join(page, wheel))
        if compiled:
            print(f"{wheel}: {compiled} modules compiled for Pyodide's Python")
        example_dir = os.path.join(page, "example_lab_files")
        os.makedirs(example_dir)
        for name in os.listdir(example):
            if not name.endswith(".txt") and not name.startswith("."):
                shutil.copy2(os.path.join(example, name), example_dir)
        packed = []
        for folder, files in (folders or {}).items():
            os.makedirs(os.path.join(page, folder))
            for path in files:
                shutil.copy2(path, os.path.join(page, folder))
                packed.append(os.path.join(folder, os.path.basename(path)))
        with open(os.path.join(page, "pmagpy_build.json"), "w") as fh:
            json.dump({"commit": commit()}, fh)
        with open(os.path.join(page, "index.py"), "w") as fh:
            fh.write(page_code)
        site = os.path.join(work, "site")
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([source, os.path.join(source, "programs")]), MPLBACKEND="Agg")
        resources = (["pmagpy_build.json"] + [os.path.join("example_lab_files", n) for n in sorted(os.listdir(example_dir))]
                     + packed)
        subprocess.run([sys.executable, "-m", "panel", "convert", "index.py", "--to", "pyodide-worker", "--out", site,
                        "--title", title, "--skip-embed", "--requirements", f"./{wheel}", *PINNED, "--resources", *resources],
                       cwd=page, env=env, check=True)
        if not os.path.isfile(os.path.join(site, "index.html")):
            sys.exit("panel convert made no page")
        script = os.path.join(site, "index.js")
        with open(script, encoding="utf-8") as fh:
            text = fh.read()
        if LOADING[0] not in text:
            sys.exit(f"index.js no longer says {LOADING[0]!r}: look at what this Panel writes")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(text.replace(*LOADING))
        # Panel stores the packed files uncompressed; the browser unpacks a compressed archive as well
        recompress(os.path.join(site, "index.resources.zip"))
        set_favicon(os.path.join(site, "index.html"))
        add_page_common(site)
        # GitHub Pages otherwise runs the site through Jekyll
        open(os.path.join(site, ".nojekyll"), "w").close()
        if after is not None:
            after(site)
        stamp_versions(site)
        if os.path.isdir(out):
            shutil.rmtree(out)
        shutil.copytree(site, out)
    size = sum(os.path.getsize(os.path.join(folder, n)) for folder, _, names in os.walk(out) for n in names)
    print(f"built {out} ({size / 1e6:.1f} MB)")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", default=os.path.join(ROOT, "dist", "web_convert"))
    build(parser.parse_args().out)
