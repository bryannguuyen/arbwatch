"""Click through the board's main flows in a real browser (replica-test).

Run against practice mode (fake prices, no credits):

    python -m arbwatch practice            # in one window
    python scripts/e2e_flows.py --chrome /path/to/chrome

Needs `pip install playwright`; arbwatch itself stays dependency-free, so this is
not part of the unittest run. Fails on console errors, any 5xx, or a broken flow.
Leaves no line alert behind (it removes the one it makes).
"""
import argparse
import sys


def run(base, chrome=None, width=1440, height=900):
    from playwright.sync_api import sync_playwright
    errors, results = [], []

    def check(case, ok, note=''):
        results.append((case, bool(ok), note))

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome) if chrome else p.chromium.launch()
        page = browser.new_page(viewport={'width': width, 'height': height})
        # The bad-price case (F04-N1) answers 400 on purpose; the browser logs that as an error.
        page.on('console', lambda m: m.type == 'error' and 'status of 400' not in m.text and errors.append(m.text))
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('response', lambda r: r.status >= 500 and errors.append(f'{r.status} {r.url}'))

        def view(name):
            page.goto(f'{base}/#{name}')
            page.reload()
            page.wait_for_timeout(1200)

        # F01 find an arb or near-arb and open its detail
        view('all')
        cards = page.locator('article.card')
        check('F01-H1 markets listed', cards.count() > 0)
        cards.first.click()
        page.wait_for_timeout(800)
        check('F01-H2 detail shows odds by venue', page.get_by_text('Odds by venue').count() > 0)
        check('F01-H3 price history section', page.get_by_text('Price history').count() > 0)
        cards.first.focus()
        page.keyboard.press('Enter')
        check('F01-E1 keyboard opens a card', page.locator('article.card.sel').count() == 1)

        # F04 line alert: bad price rejected, good one saved, then removed
        form = page.locator('form.watch-form').first
        form.locator('input[name=target]').fill('abc')
        form.get_by_role('button', name='Set alert', exact=True).click()
        page.wait_for_timeout(800)
        check('F04-N1 bad price rejected', page.locator('#toast').inner_text().lower().startswith('target'))
        form.locator('input[name=target]').fill('+150')
        form.get_by_role('button', name='Set alert', exact=True).click()
        page.wait_for_timeout(1000)
        view('watch')
        rows = page.locator('#watch tbody tr')
        check('F04-H1 alert listed', rows.count() >= 1)
        before = rows.count()
        rows.first.get_by_role('button', name='Remove', exact=True).click()
        page.wait_for_timeout(1000)
        check('F04-H2 alert removed', page.locator('#watch tbody tr').count() == before - 1)

        # F02 book optimizer: switch book, toggle +EV only
        view('bookopt')
        page.locator('[data-bo=novig]').click()
        page.wait_for_timeout(300)
        plus = page.get_by_role('button', name='+EV only', exact=True)
        on = 'on' in (plus.get_attribute('class') or '')
        if on:
            plus.click()
            page.wait_for_timeout(300)
        check('F02-H1 every Novig line ranked', page.locator('table.otable tbody tr').count() > 0)
        if on:
            page.get_by_role('button', name='+EV only', exact=True).click()

        # F03 parlay builder: 2 legs
        view('parlay')
        page.select_option('#pb-legs', '2')
        page.wait_for_timeout(400)
        check('F03-H1 parlay or a reason shown',
              page.locator('article.parlay').count() > 0 or page.locator('#parlay .empty').count() > 0)

        # +EV sort and filters
        view('ev')
        if page.locator('.evbar').count():
            page.get_by_role('button', name='Starting soonest', exact=True).click()
            page.wait_for_timeout(300)
            check('EV-H1 sort by start', page.locator('[data-evf=sort].on').inner_text() == 'Starting soonest')
            page.get_by_role('button', name='Props', exact=True).click()
            page.wait_for_timeout(300)
            check('EV-E1 props filter shows list or empty state',
                  page.locator('article.card').count() > 0 or page.locator('.empty').count() > 0)
            page.get_by_role('button', name='Everything', exact=True).click()
            page.get_by_role('button', name='Biggest EV', exact=True).click()

        # F05 calculators
        view('calc')
        check('F05-H1 hedge result', '$210' in page.locator('#o-hedge').inner_text())
        page.fill('#x-rr-k', '9')
        page.wait_for_timeout(200)
        check('F05-N1 round robin rejects too many legs', 'Enter 2 to 10' in page.locator('#o-rr').inner_text())

        # Hide a game, then unhide everything
        view('all')
        n = page.locator('article.card').count()
        page.locator('article.card').first.click()
        page.wait_for_timeout(500)
        page.get_by_role('button', name='Hide this game', exact=True).click()
        page.wait_for_timeout(500)
        check('HIDE-H1 game hidden', page.locator('article.card').count() < n)
        view('watch')
        page.get_by_role('button', name='Show every hidden game again', exact=True).click()
        view('all')
        check('HIDE-H2 unhide restores', page.locator('article.card').count() == n)
        browser.close()
    return results, errors


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--base', default='http://127.0.0.1:8766')
    ap.add_argument('--chrome')
    args = ap.parse_args(argv)
    failed = 0
    for width, height in ((1440, 900), (390, 844)):
        results, errors = run(args.base, args.chrome, width, height)
        for case, ok, note in results:
            failed += not ok
            print(f"{'PASS' if ok else 'FAIL'}  {width}px  {case} {note}")
        for e in errors:
            failed += 1
            print(f'ERROR {width}px  {e}')
    print(f'{failed} problem(s)')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
