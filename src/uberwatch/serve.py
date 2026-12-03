"""`uberwatch serve owner/repo`: serve the dashboard locally, rebuilding it whenever its inputs change.

For working on the dashboard. The server watches the package's own source (Python and
templates), repos.toml and the fetched data. On a change it rebuilds the page, and any open
browser tab reloads itself. Each build runs in a fresh Python process, so an edit to metrics.py
takes effect without restarting the server. A build that fails leaves the last good page up and
shows the error in a banner over it.

Only `build` runs here, never `fetch`: no network, and the fetched data only changes when you
run `uberwatch fetch` yourself (which the server then notices).
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .fetch import repo_dir

PACKAGE = Path(__file__).parent
POLL_SECONDS = 0.4

# Added to the served page only, not to the index.html on disk. It asks the server, about once
# a second, which build it is serving, and reloads when that changes.
_RELOADER = """
<script>
(function () {
  let seen = null;
  let banner = null;
  function show(error) {
    if (!error) { if (banner) banner.remove(); banner = null; return; }
    if (!banner) {
      banner = document.createElement("pre");
      banner.style.cssText = "position:fixed;left:0;right:0;top:0;z-index:100;margin:0;max-height:50vh;" +
        "overflow:auto;padding:12px 16px;background:#7a1010;color:#fff;" +
        "font:12px/1.4 ui-monospace,monospace;" +
        "white-space:pre-wrap";
      document.body.append(banner);
    }
    banner.textContent = "Build failed; this is the last good page.\\n\\n" + error;
  }
  async function poll() {
    try {
      const state = await (await fetch("/__build", { cache: "no-store" })).json();
      if (seen !== null && state.id !== seen) { location.reload(); return; }
      seen = state.id;
      show(state.error);
    } catch (e) { /* server restarting: keep trying */ }
    setTimeout(poll, 1000);
  }
  poll();
})();
</script>
"""


class Builder:
    def __init__(self, repo: str, root: Path, config_path: Path) -> None:
        self.command = [
            sys.executable, "-m", "uberwatch.cli", "build", repo,
            "--data", str(root), "--config", str(config_path),
        ]  # fmt: skip
        self.base = repo_dir(repo, root)
        self.config_path = config_path
        self.id = 0
        self.error: str | None = None
        self._lock = threading.Lock()

    def watched(self) -> list[Path]:
        files = [p for p in PACKAGE.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
        files.append(self.config_path)
        files.extend((self.base / "raw").glob("*.json*"))
        return files

    def signature(self) -> tuple:
        stamps = []
        for path in self.watched():
            try:
                stamps.append((str(path), path.stat().st_mtime_ns))
            except FileNotFoundError:
                pass
        return tuple(sorted(stamps))

    def build(self, why: str) -> None:
        started = time.monotonic()
        result = subprocess.run(self.command, capture_output=True, text=True)
        took = time.monotonic() - started
        with self._lock:
            if result.returncode == 0:
                self.id += 1
                self.error = None
                print(f"[{time.strftime('%H:%M:%S')}] rebuilt in {took:.1f}s ({why})", flush=True)
            else:
                self.error = (result.stderr or result.stdout).strip()[-6000:]
                print(f"[{time.strftime('%H:%M:%S')}] build FAILED ({why}):\n{self.error}", flush=True)

    def watch(self) -> None:
        last = self.signature()
        while True:
            time.sleep(POLL_SECONDS)
            now = self.signature()
            if now == last:
                continue
            # Let a burst of saves (an editor writing several files) settle into one build.
            time.sleep(POLL_SECONDS)
            settled = self.signature()
            changed = sorted({p for p, _ in set(settled) ^ set(last)})
            last = settled
            names = ", ".join(Path(p).name for p in changed[:3]) + ("…" if len(changed) > 3 else "")
            self.build(names or "change")
            last = self.signature()


class Handler(SimpleHTTPRequestHandler):
    builder: Builder

    def do_GET(self) -> None:  # noqa: N802 (the name is http.server's)
        path = self.path.split("?", 1)[0]
        if path == "/__build":
            self._send(json.dumps({"id": self.builder.id, "error": self.builder.error}), "application/json")
        elif path in ("/", "/index.html"):
            page = (Path(self.directory) / "index.html").read_text()
            page = page.replace("</body>", _RELOADER + "</body>", 1)
            self._send(page, "text/html; charset=utf-8")
        else:
            super().do_GET()

    def _send(self, body: str, kind: str) -> None:
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass  # one line per poll would bury the build messages


def make_server(builder: Builder, port: int) -> ThreadingHTTPServer:
    """An HTTP server for `builder`'s site/ directory; port 0 picks a free one."""
    handler = type("BoundHandler", (Handler,), {"builder": builder})
    return ThreadingHTTPServer(("127.0.0.1", port), partial(handler, directory=str(builder.base / "site")))


def serve(repo: str, *, root: Path, config_path: Path, port: int) -> None:
    builder = Builder(repo, root, config_path)
    builder.build("start")
    site = builder.base / "site"
    if not (site / "index.html").exists():
        raise SystemExit(f"No page to serve: the first build failed.\n{builder.error}")
    server = make_server(builder, port)
    threading.Thread(target=builder.watch, daemon=True).start()
    print(
        f"Serving http://localhost:{port}/ : edit src/uberwatch/ or repos.toml and it rebuilds.", flush=True
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
