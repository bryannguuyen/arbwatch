"""Audit every board view at desktop + iPhone 12 sizes (webapp-testing skill).

Run against practice mode (fake prices, no credits):

    python -m arbwatch practice            # in one window
    python scripts/ui_audit.py --chrome /path/to/chrome

Flags page errors, failed requests, sideways scrolling, NaN/undefined text, unnamed
buttons, unlabeled inputs, duplicate ids, clipped text and (phone) tap targets under
28 px. Screenshots go to data/ui-audit/. Exits 1 when anything is flagged.
"""
import argparse, json, sys
from pathlib import Path
from playwright.sync_api import sync_playwright
VIEWS = ['arbs','ev','panel','bookopt','parlay','fantasy','optimizer','slips','fscores','maker','mid','mom',
         'disc','whale','near','all','screen','predicts','promo','watch','calc','paper','results','bets','status']
AUDIT = r"""() => {
  const out = {};
  const de = document.documentElement;
  out.hscroll = de.scrollWidth > de.clientWidth + 1 ? de.scrollWidth - de.clientWidth : 0;
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  out.offscreen = [...document.querySelectorAll('.main *')].filter(el => vis(el) && el.children.length === 0 &&
     el.getBoundingClientRect().right > window.innerWidth + 2 && !el.closest('[class*=scroll],table,.table-wrap,pre,.tw'))
     .slice(0,5).map(el => el.tagName + '.' + el.className + ' ' + (el.textContent||'').trim().slice(0,40));
  out.badtext = [...document.querySelectorAll('.main *')].filter(el => vis(el) && el.children.length === 0 &&
     /\b(NaN|undefined|null|Infinity)\b|\[object/.test(el.textContent)).slice(0,5).map(el => (el.textContent||'').trim().slice(0,80));
  out.unnamed = [...document.querySelectorAll('button,a[href],[role=button]')].filter(el => vis(el) &&
     !(el.getAttribute('aria-label') || el.getAttribute('title') || (el.textContent||'').trim())).slice(0,5).map(el => el.outerHTML.slice(0,100));
  out.unlabeled = [...document.querySelectorAll('input,select,textarea')].filter(el => vis(el) && el.type !== 'hidden' &&
     !(el.labels && el.labels.length) && !el.getAttribute('aria-label') && !el.getAttribute('title') && !el.getAttribute('placeholder'))
     .slice(0,5).map(el => el.outerHTML.slice(0,100));
  const ids = {}; document.querySelectorAll('[id]').forEach(e => ids[e.id] = (ids[e.id]||0)+1);
  out.dupids = Object.keys(ids).filter(k => ids[k] > 1);
  out.small = window.innerWidth < 500 ? [...document.querySelectorAll('.main button, .main a[href], .main select, .main input:not([type=checkbox]):not([type=radio])')]
     .filter(el => vis(el) && el.getBoundingClientRect().height < 28).slice(0,6)
     .map(el => el.tagName + ' ' + Math.round(el.getBoundingClientRect().height) + 'px ' + ((el.textContent||el.name||el.id||'').trim().slice(0,30))) : [];
  out.clipped = [...document.querySelectorAll('.main button, .main .pill, .main th, .main h1, .main h2, .main h3')].filter(el => vis(el) &&
     el.scrollWidth > el.clientWidth + 2 && getComputedStyle(el).overflow !== 'visible' && getComputedStyle(el).textOverflow !== 'ellipsis')
     .slice(0,5).map(el => el.tagName + ' ' + (el.textContent||'').trim().slice(0,40));
  out.empty = !(document.querySelector('main') || document.body).innerText.trim();
  return out;
}"""
def main(base, chrome=None, out='data/ui-audit'):
    Path(out).mkdir(parents=True, exist_ok=True)
    report = {}
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=chrome) if chrome else p.chromium.launch()
        for label, ctx_args in (('desktop', {'viewport': {'width': 1440, 'height': 900}}),
                                ('iphone', p.devices['iPhone 12'])):
            ctx = b.new_context(**ctx_args); pg = ctx.new_page()
            errs = []
            pg.on('console', lambda m: m.type == 'error' and errs.append(m.text))
            pg.on('pageerror', lambda e: errs.append('PAGEERROR ' + str(e)))
            pg.on('response', lambda r: r.status >= 400 and errs.append(f'{r.status} {r.url}'))
            for v in VIEWS + ['classic']:
                errs.clear()
                url = base + ('/classic' if v == 'classic' else f'/board#{v}')
                pg.goto(url); pg.reload(); pg.wait_for_timeout(1300)
                a = pg.evaluate(AUDIT); a['errors'] = list(errs)
                pg.screenshot(path=f'{out}/{label}-{v}.png', full_page=False)
                report[f'{label}/{v}'] = {k: x for k, x in a.items() if x}
            ctx.close()
    bad = {k: v for k, v in report.items() if v}
    for k, v in bad.items():
        print(k, json.dumps(v))
    print(f'{len(bad)} page(s) flagged out of {len(report)}')
    return 1 if bad else 0


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--base', default='http://127.0.0.1:8766')
    ap.add_argument('--chrome')
    a = ap.parse_args()
    sys.exit(main(a.base, a.chrome))
