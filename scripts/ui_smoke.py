"""Playwright smoke test for the local dashboard.

Starts the dashboard on a free port with a throwaway demo config, opens the
board and classic pages at desktop and phone widths, saves screenshots and
fails on any browser console error or page exception.

Optional: needs `pip install playwright && python -m playwright install chromium`.
arbwatch itself stays dependency-free, so this is not part of the unittest run.

    python scripts/ui_smoke.py --out data/ui-smoke
"""
import argparse
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from arbwatch.config import load  # noqa: E402
from arbwatch.dashboard import make_server  # noqa: E402

PAGES = {'board': '/board', 'classic': '/classic'}
VIEWPORTS = {'desktop': (1440, 900), 'phone': (390, 844)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--out', default='data/ui-smoke', help='screenshot folder (git-ignored under data/)')
    parser.add_argument('--source', default='all', help='config source; "all" serves the board at /')
    parser.add_argument('--chrome', help='use this Chrome/Chromium binary instead of Playwright\'s download')
    args = parser.parse_args(argv)
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print('playwright not installed: pip install playwright && python -m playwright install chromium')
        return 2
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        config = Path(temp) / 'config.toml'
        # data/ lands in the temp dir. The key is a placeholder: page loads never call
        # The Odds API (only Scan now does), so no credits are spent.
        config.write_text(f'source = "{args.source}"\npoll_seconds = 5\n'
                          '[oddsapi]\napi_key = "uismokeplaceholder0000"\n')
        server = make_server(load(config), port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{server.server_port}'
        problems = []
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=args.chrome)
                for vname, (width, height) in VIEWPORTS.items():
                    for pname, path in PAGES.items():
                        page = browser.new_page(viewport={'width': width, 'height': height})
                        page.on('console', lambda m, p=pname, v=vname: m.type == 'error' and problems.append(f'{p}/{v} console: {m.text}'))
                        page.on('pageerror', lambda e, p=pname, v=vname: problems.append(f'{p}/{v} error: {e}'))
                        page.goto(base + path, wait_until='networkidle')
                        shot = out / f'{pname}-{vname}.png'
                        page.screenshot(path=str(shot), full_page=True)
                        print('saved', shot)
                        page.close()
                browser.close()
        finally:
            server.shutdown()
    for problem in problems:
        print('FAIL', problem)
    print('ui smoke:', 'FAILED' if problems else 'ok')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
