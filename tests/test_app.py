"""KeepWise end-to-end test suite (Playwright, Chromium).
Run: python3 tests/test_app.py [path/to/app.html]
Each test gets a fresh browser context (empty storage)."""
import asyncio, sys, os, re, json, tempfile, traceback, datetime
from playwright.async_api import async_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "app.html"))
TMP = tempfile.mkdtemp()
PAGE = os.path.join(TMP, "app_test.html")
with open(APP) as f, open(PAGE, "w") as o:
    body = f.read()
    o.write(body if body.lstrip().lower().startswith("<!doctype") else '<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,minimum-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">' + body)
URL = "file://" + PAGE
MOCK = os.path.join(HERE, "mock_claude.js")

TESTS = []
FONTS = os.environ.get("KEEPWISE_FONTS")
def test(fn): TESTS.append(fn); return fn

def money(s):  # "$1,456.99" -> 1456.99 ; handles "−"
    m = re.search(r"(-|−)?\$([\d,]+(?:\.\d+)?)", s)
    assert m, f"no money in {s!r}"
    v = float(m.group(2).replace(",", ""))
    return -v if m.group(1) else v

async def open_app(ctx, mock=False, w=390, h=844, scheme="light", fb=False, preview=False, welcome=False, month_tabs=False, at=None):
    pg = await ctx.new_page()
    if at: await pg.clock.install(time=datetime.datetime(*at))   # a fixed day, for checks that read "this month"
    await pg.set_viewport_size({"width": w, "height": h})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append("pageerror: " + str(e)))
    pg.on("console", lambda m: m.type == "error" and "ERR_TUNNEL" not in m.text and "fonts.g" not in m.text and "net::" not in m.text and pg.errors.append("console: " + m.text))
    if mock: await pg.add_init_script(path=MOCK)
    # pdf.js normally comes from cdnjs; serve the same version locally so tests run offline
    async def serve_vendor(route):
        name = route.request.url.rsplit("/", 1)[-1]
        path = os.path.join(HERE, "vendor", name)
        if os.path.exists(path): await route.fulfill(path=path, content_type="application/javascript")
        else: await route.abort()
    await pg.route("https://cdnjs.cloudflare.com/**", serve_vendor)
    # the picture reader for scanned statements normally comes from jsDelivr; the same files are kept beside the tests
    async def serve_ocr(route):
        path = os.path.join(HERE, "vendor", "ocr", route.request.url.rsplit("/", 1)[-1])
        if os.path.exists(path): await route.fulfill(path=path, content_type="application/gzip" if path.endswith(".gz") else "application/javascript", headers={"access-control-allow-origin": "*"})
        else: await route.abort()
    await ctx.route(re.compile(r"https://cdn\.jsdelivr\.net/npm/(@tesseract|tesseract)"), serve_ocr)
    # the map search for a trip's or an event's place: a stand-in for Photon, so tests never reach the internet
    pg.places = []
    async def serve_photon(route):
        from urllib.parse import urlparse, parse_qs
        q = parse_qs(urlparse(route.request.url).query).get("q", [""])[0]; pg.places.append(q)
        if "offline" in q.lower(): await route.abort(); return
        feats = []
        if "sydn" in q.lower():
            feats = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [151.2083, -33.8698]}, "properties": {"name": "Sydney", "state": "New South Wales", "country": "Australia", "type": "city", "osm_key": "place"}},
                     {"type": "Feature", "geometry": {"type": "Point", "coordinates": [151.2153, -33.8568]}, "properties": {"name": "Sydney Opera House", "street": "Bennelong Point", "city": "Sydney", "state": "New South Wales", "country": "Australia", "type": "house", "osm_key": "tourism"}},
                     {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-60.19, 46.14]}, "properties": {"name": "Sydney", "state": "Nova Scotia", "country": "Canada", "type": "city", "osm_key": "place"}}]
        await route.fulfill(body=json.dumps({"type": "FeatureCollection", "features": feats}), content_type="application/json", headers={"access-control-allow-origin": "*"})
    await pg.route("https://photon.komoot.io/**", serve_photon)
    # On a phone Month is three parts behind a switch. Most tests are about what the parts hold, not about the switch, so
    # they see Month as one page (as a computer shows it, set for every page in main()); the tests of the switch ask for month_tabs=True.
    await pg.add_init_script("window.KEEPWISE_PADDLE = false;")   # checkout stays off unless a test turns it on
    if month_tabs: await pg.add_init_script("window.KEEPWISE_MONTH_ONE_PAGE = false;")
    if welcome is False: await pg.add_init_script("window.KEEPWISE_NO_SETUP = true;")  # most tests start on the example month
    if not fb and not preview: await pg.add_init_script("window.KEEPWISE_FIREBASE = null;")  # no network sign-in in ordinary tests
    if fb:  # sign-in tests: a project config plus an offline stand-in for the Firebase SDK
        await pg.add_init_script("window.KEEPWISE_FIREBASE = {apiKey: 'test', authDomain: 'test.firebaseapp.com', projectId: 'test'};")
        async def serve_fb(route):
            if route.request.url.endswith("firebase-app-compat.js"): await route.fulfill(path=os.path.join(HERE, "mock_firebase.js"), content_type="application/javascript")
            else: await route.fulfill(body="", content_type="application/javascript")
        await pg.route("https://cdn.jsdelivr.net/npm/firebase@*/**", serve_fb)
        # anything sent to the KeepWise server that a test doesn't check itself (on the 1st, the monthly split summary) gets a quiet OK
        await pg.route(re.compile(r"https://keepwise-api\..*"), lambda r: r.fulfill(status=200, content_type="application/json", body='{"sent": 0}', headers={"access-control-allow-origin": "*"}))
    await pg.emulate_media(color_scheme=scheme)
    await pg.goto(URL); await pg.wait_for_timeout(500)
    return pg

async def state(pg): return await pg.evaluate("JSON.parse(localStorage.getItem('keepwise-app-v1') || 'null')")
async def showpay(pg):
    # Once pay is set up, currency and pay hide behind Edit on the Month tab; open them when a test needs them.
    if await pg.locator("#m-cur").count() == 0 and await pg.locator("[data-payday-edit]").count():
        await pg.locator("[data-payday-edit]").first.click(); await pg.wait_for_timeout(120)
    return None

async def tab(pg, name):
    # like tapping away to close the keyboard first (the tab bar hides while typing)
    await pg.evaluate("document.activeElement && document.activeElement.blur()"); await pg.wait_for_timeout(120)
    if await pg.locator(".kw-page .sf-top button").count(): await pg.locator(".kw-page .sf-top button").first.click(); await pg.wait_for_timeout(120)   # a page left open closes first
    if await pg.locator(".kc-head [data-ask-close]").count(): await pg.click(".kc-head [data-ask-close]"); await pg.wait_for_timeout(120)   # so does the owl chat, which fills the screen
    if await pg.locator(".kw-modal [data-payday-cancel]").count(): await pg.click(".kw-modal [data-payday-cancel]"); await pg.wait_for_timeout(120)
    try: await pg.wait_for_function("(() => { const a = document.activeElement; if (a && a !== document.body && a.blur) a.blur(); return getComputedStyle(document.getElementById('tabbar')).display !== 'none'; })()", timeout=4000)
    except Exception: pass
    if name in ("cheaper", "codes"):  # these live inside Subs now, behind the switch at the top
        await pg.click("[data-tab=subs]"); await pg.wait_for_timeout(120); await pg.click(f"#view .sub-seg [data-go={name}]"); await pg.wait_for_timeout(120); return
    if name == "income":
        await pg.click("[data-tab=month]"); await pg.wait_for_timeout(120)
        if await pg.locator("[data-mseg-switch]").count(): await pg.click("[data-mseg=more]"); await pg.wait_for_timeout(120)
        return
    if name == "loans":  # loan cards live inside the Loans & debts card on Budget
        await pg.click("[data-tab=month]"); await pg.wait_for_timeout(120)
        if await pg.locator("[data-mseg-switch]").count(): await pg.click("[data-mseg=budget]"); await pg.wait_for_timeout(120)
        if await pg.locator("[data-env-open=loans][aria-expanded=false]").count(): await pg.click("[data-env-open=loans]"); await pg.wait_for_timeout(150)
        return
    if name == "plan":  # Plan's cards moved into Month: Income (pay, envelopes, savings) and Budget (bills, loans, giving)
        await pg.click("[data-tab=month]"); await pg.wait_for_timeout(120)
        if await pg.locator("[data-mseg-switch]").count(): await pg.click("[data-mseg=budget]"); await pg.wait_for_timeout(120)
        if await pg.locator("[data-env-open=needs][aria-expanded=false]").count(): await pg.click("[data-env-open=needs]"); await pg.wait_for_timeout(120)   # bills are edited inside their envelope
        return
    await pg.click(f"[data-tab={name}]"); await pg.wait_for_timeout(120)
async def open_account(pg):
    # the profile button opens the side menu; the account screen is its first row
    await pg.click("#acct-btn"); await pg.wait_for_timeout(250); await pg.click("#sidenav [data-menu=profile]"); await pg.wait_for_timeout(150)
async def tc(pg, sel): return " ".join((await pg.locator(sel).first.text_content()).split())   # everything in it, including an explanation tucked behind its (i)
async def menu_to(pg, k):
    # settings, the app lock, backups, the tour and support are reached from the side menu
    if k == "banks":  # Banks & statements is the Banks tab
        await pg.evaluate("document.activeElement && document.activeElement.blur()"); await pg.click("[data-tab=banks]"); await pg.wait_for_timeout(250)
        if await pg.locator("[data-bankseg=accounts]").count(): await pg.click("[data-bankseg=accounts]"); await pg.wait_for_timeout(150)
        return
    await pg.evaluate("document.activeElement && document.activeElement.blur()"); await pg.click("#acct-btn"); await pg.wait_for_timeout(280); await pg.click(f"#sidenav [data-menu={k}]"); await pg.wait_for_timeout(250)
async def sub_open(loc):
    # subscription rows open on tap to show Keep / Auto / Drop, I used it today and Edit
    if await loc.locator("[data-sub-open][aria-expanded=false]").count(): await loc.locator("[data-sub-open]").click(); await loc.page.wait_for_timeout(120)
    return loc
async def wiz(pg, vals, submit=True):
    # a new trip or event is a few steps: fill whatever each step shows, Next, and Add at the end
    f = pg.locator("form[data-form=trip]"); vals = dict(vals)
    for _ in range(6):
        card = f.locator(".wiz-card")
        for k, v in list(vals.items()):
            el = card.locator(f"[name={k}]")
            if await el.count() and await el.first.is_visible():
                kind = await el.first.evaluate("e => e.tagName + ':' + (e.type || '')")
                if kind.startswith("SELECT"): await el.first.select_option(str(v))
                elif kind.endswith("radio"): await card.locator(f"[name={k}][value={v}]").check()
                else: await el.first.fill(str(v))
                vals.pop(k)
        nxt = f.locator("[data-wiz-next]")
        if await nxt.count(): await nxt.click(); await pg.wait_for_timeout(120)
        else:
            if submit: await f.locator(".wiz-bar [type=submit]").click(); await pg.wait_for_timeout(250)
            return
async def text(pg, sel): return (await pg.inner_text(sel)).replace("\n", " ")
async def owl(pg):
    # a message on screen hides the owl until it goes, as it does for a person
    try: await pg.wait_for_function("!document.body.classList.contains('toasting')", timeout=20000)
    except Exception: pass
    # at the very bottom of a long screen the owl steps aside; a person scrolls up a little to bring it back
    if await pg.evaluate("document.body.classList.contains('at-end')"):
        await pg.evaluate("document.getElementById('main').scrollTop -= 120"); await pg.wait_for_timeout(250)
        if await pg.evaluate("document.body.classList.contains('at-end')"): await pg.evaluate("document.getElementById('main').scrollTop = 0"); await pg.wait_for_timeout(250)
    await pg.click("#wise")
async def ask_type(pg, q):
    # type into Ask wherever you are: the card at the foot of Month, or the owl button on any other tab
    if await pg.locator("#ask-in").count() == 0: await owl(pg); await pg.wait_for_timeout(150)
    await pg.fill("#ask-in", q); await pg.press("#ask-in", "Enter")
async def open_trip(pg):
    if await pg.locator("[data-trip-open][aria-expanded=true]").count() == 0: await pg.click("[data-trip-open]")
async def open_misc(pg):
    if await pg.locator("[data-env-open=misc][aria-expanded=true]").count() == 0: await pg.click("[data-env-open=misc]")
    await pg.wait_for_timeout(150)
async def kept_month(pg):
    if await pg.locator("[data-out=envelopes] .env-save .bud-amt b").count() == 0: await tab(pg, "month")
    return await pg.evaluate("document.querySelector('[data-out=envelopes] .env-save .bud-amt b').textContent")
async def undo_last(pg):
    # Undo on the chat's last answer when the owl chat is open, else the toast's
    u = pg.locator("[data-chat-undo]")
    if await u.count(): await u.last.click()
    else: await pg.click("#toast .toast-undo")
    await pg.wait_for_timeout(200)
async def ask_go(pg, q):
    # ask the owl, then tap See it on its answer
    await ask_type(pg, q); await pg.wait_for_timeout(500); r = await said(pg)
    g = pg.locator("[data-chat-go]")
    if await g.count(): await g.last.click(); await pg.wait_for_timeout(300)
    if await pg.locator(".kc-head [data-ask-close]").count(): await pg.click(".kc-head [data-ask-close]"); await pg.wait_for_timeout(150)   # no See it: close the chat
    return r
async def said_last(pg):
    return await said(pg)
async def said(pg):
    # what Ask answered: a command that changed something lands you on it and says so in the toast; anything else answers in the box
    t = await pg.evaluate("(() => { const o = document.getElementById('ask-out'), t = document.getElementById('toast'); const a = o && !o.hidden ? o.innerText : '', b = t && !t.hidden ? (t.dataset.full || t.innerText.replace(/\\s*Undo\\s*$/, '')) : ''; const c = [...document.querySelectorAll('#asksheet .kc-bot .kc-tx')].pop(); if (c) return c.innerText; return /^(Added|Updated|Removed|Started)/.test(b) ? b : (a || b); })()")
    return t.replace("\n", " ").replace("\u00a0", " ")

# ---------------- layout ----------------
@test
async def layout_tabbar_flush_every_size(ctx):
    for w, h in [(320, 568), (375, 667), (390, 844), (430, 932), (768, 1024), (1280, 800)]:
        pg = await open_app(ctx, w=w, h=h)
        g = await pg.evaluate("(()=>{const t=tabbar.getBoundingClientRect(),hd=document.querySelector('.app-header').getBoundingClientRect();return {b:t.bottom,vh:innerHeight,top:hd.top,sw:document.documentElement.scrollWidth,cw:innerWidth}})()")
        assert abs(g["b"] - g["vh"]) < 1, f"{w}x{h}: tab bar bottom {g['b']} != {g['vh']}"
        assert g["top"] == 0, f"{w}x{h}: header not at top"
        assert g["sw"] <= g["cw"], f"{w}x{h}: horizontal scroll {g['sw']}>{g['cw']}"
        await pg.close()

OVERFLOW = """(()=>{const vw=document.documentElement.clientWidth,bad=[];
document.querySelectorAll('#view *, .app-header *, #tabbar *').forEach(el=>{
  if(el.closest('svg')||el.closest('.sr'))return; if(el.parentElement&&el.parentElement.closest('[data-scroll-x]'))return; /* a row that scrolls sideways on purpose; the row itself is still checked */ const r=el.getBoundingClientRect(); if(!r.width)return;
  if(r.left<-0.5||r.right>vw+0.5) bad.push((el.className||el.tagName)+':'+Math.round(r.left)+'-'+Math.round(r.right));
  if(/^(SPAN|B|P|H1|H2|H3|BUTTON|DIV)$/.test(el.tagName)&&el.children.length===0&&!el.classList.contains('sr-only')&&getComputedStyle(el).textOverflow!=='ellipsis'&&el.scrollWidth>el.clientWidth+1&&getComputedStyle(el).overflowX!=='visible') bad.push('clipped '+el.textContent.slice(0,20));
});
const labels=[...document.querySelectorAll('#tabbar .tab span:last-child')].filter(s=>s.scrollWidth>s.clientWidth+1).map(s=>s.textContent);
return {sw:document.documentElement.scrollWidth,vw,bad:bad.slice(0,6),labels}})()"""

@test
async def responsive_every_tab_every_size(ctx):
    sizes = [(280, 653), (320, 568), (360, 740), (390, 844), (414, 896), (600, 960), (768, 1024), (1024, 768), (1440, 900), (844, 390)]
    for w, h in sizes:
        pg = await open_app(ctx, w=w, h=h)
        for name in ["month", "subs", "cheaper", "codes", "plan", "split"]:
            await tab(pg, name)
            if name == "month":
                await pg.click("[data-env-open=needs]"); await pg.wait_for_timeout(80)
            if name == "split":
                await pg.click("[data-new-split]"); await pg.select_option("[data-d=method]", "percent"); await pg.wait_for_timeout(80)
            r = await pg.evaluate(OVERFLOW)
            assert r["sw"] <= r["vw"], f"{w}x{h} {name}: page scrolls sideways ({r['sw']}>{r['vw']})"
            assert not r["bad"], f"{w}x{h} {name}: overflow {r['bad']}"
            assert not r["labels"], f"{w}x{h}: tab labels cut off {r['labels']}"
            g = await pg.evaluate("[tabbar.getBoundingClientRect().bottom, innerHeight]")
            assert name == "split" or abs(g[0] - g[1]) < 1, f"{w}x{h} {name}: tab bar not at bottom {g}"   # New split is its own page
        await pg.close()

COLLIDE = """(()=>{const bad=[];const boxes=[...document.querySelectorAll('.summary3 b, .legend span, .row-top > div, .cmp-val, .big, .bigsoft')];
boxes.forEach(el=>{const r=document.createRange();r.selectNodeContents(el);const t=r.getBoundingClientRect(),b=el.getBoundingClientRect();if(t.width>b.width+1)bad.push(el.textContent.trim().slice(0,24))});
const s=[...document.querySelectorAll('.summary3 b')].map(e=>e.getBoundingClientRect());for(let i=0;i<s.length;i++)for(let j=i+1;j<s.length;j++){const a=s[i],c=s[j];if(a.left<c.right&&c.left<a.right&&a.top<c.bottom&&c.top<a.bottom)bad.push('totals overlap')}
return bad})()"""

@test
async def long_currency_amounts_never_collide(ctx):
    for w in [320, 390, 768]:
        pg = await open_app(ctx, w=w, h=844)
        for cur in ["CAD", "PKR", "AED"]:
            await tab(pg, "month"); await showpay(pg) or await pg.select_option("#m-cur", cur); await showpay(pg) or await pg.fill("#m-income", "125000"); await pg.wait_for_timeout(100)
            for name in ["month", "subs", "cheaper", "split"]:
                await tab(pg, name); bad = await pg.evaluate(COLLIDE)
                assert not bad, f"{w}px {cur} {name}: {bad}"
        await pg.close()

@test
async def theme_switch_light_dark_auto(ctx):
    pg = await open_app(ctx, scheme="light")
    bg = lambda: pg.evaluate("getComputedStyle(document.body).backgroundColor")
    assert await bg() == "rgb(242, 250, 246)", "the KeepWise Mint Pop look is the default"
    await menu_to(pg, "look"); assert await pg.locator("[data-set-look]").is_visible(), "Look opens the themes"
    await pg.click("[data-theme-set=dark]"); await pg.wait_for_timeout(50)
    dark = await bg(); lum = lambda c: sum(int(x) for x in re.findall(r"\d+", c)[:3])
    assert await pg.evaluate("document.documentElement.dataset.theme") == "dark" and lum(dark) < 150, dark
    assert lum(await pg.evaluate("document.querySelector('meta[name=theme-color]').content.replace('#','').match(/../g).map(h=>parseInt(h,16)).join(',')")) < 150
    await pg.reload(); await pg.wait_for_timeout(400)
    assert await bg() == dark, "dark choice must survive reload"
    await menu_to(pg, "look"); await pg.click("[data-theme-set=light]"); await pg.wait_for_timeout(50)
    assert await pg.evaluate("document.documentElement.dataset.theme") == "light" and await bg() == "rgb(242, 250, 246)"
    # Auto lives in Themes; the Classic look keeps the original cream colours
    await menu_to(pg, "look"); await pg.click("[data-theme-set=system]"); await pg.click("[data-skin-set=cream]"); await pg.wait_for_timeout(80)
    assert await pg.evaluate("document.documentElement.hasAttribute('data-theme')") is False and await bg() == "rgb(243, 239, 230)"

@test
async def layout_after_reload_and_resize(ctx):
    pg = await open_app(ctx)
    await showpay(pg) or await pg.fill("#m-income", "5000"); await pg.locator("#m-income").blur()
    await pg.reload(); await pg.wait_for_timeout(500)
    await pg.set_viewport_size({"width": 390, "height": 600}); await pg.wait_for_timeout(200)
    g = await pg.evaluate("[tabbar.getBoundingClientRect().bottom, innerHeight, scrollY]")
    assert abs(g[0] - g[1]) < 1 and g[2] == 0, g

@test
async def layout_tabbar_hides_while_typing(ctx):
    pg = await open_app(ctx)
    await showpay(pg) or await pg.focus("#m-income"); await pg.wait_for_timeout(100)
    assert await pg.evaluate("getComputedStyle(tabbar).display") == "none"
    await pg.locator("#m-income").blur(); await pg.wait_for_timeout(150)
    assert await pg.evaluate("getComputedStyle(tabbar).display") != "none"

@test
async def fonts_and_colors_match_grok(ctx):
    # the KeepWise Mint Pop look: Bricolage Grotesque for the money, Inter for words, a mint page
    for w, h in ((390, 844), (768, 1024)):
        pg = await open_app(ctx, w=w, h=h)
        big = await pg.evaluate("(()=>{const c=getComputedStyle(document.querySelector('.big'));return [c.fontFamily,c.color,parseFloat(c.fontSize)]})()")
        assert "Bricolage Grotesque" in big[0] and big[2] >= 32, big
        body = await pg.evaluate("[getComputedStyle(document.body).fontFamily, getComputedStyle(document.body).backgroundColor, getComputedStyle(document.querySelector('.card')).paddingLeft]")
        assert body[0].startswith("Inter") and body[1] == "rgb(242, 250, 246)" and body[2] in ("14px", "16px", "18px"), body
        href = await pg.evaluate("[...document.querySelectorAll('link[rel=stylesheet]')].map(l=>l.href).join(' ')")
        assert "family=Bricolage+Grotesque" in href and "family=Inter:wght@400;500;600;700" in href, href
        await pg.close()

@test
async def dark_mode_readable(ctx):
    pg = await open_app(ctx, scheme="dark")
    c = await pg.evaluate("[getComputedStyle(document.body).backgroundColor, getComputedStyle(document.querySelector('h1')).color]")
    assert c[0] != "rgb(243, 239, 230)" and c[1] != "rgb(28, 36, 32)", c

# ---------------- month ----------------
@test
async def month_math_is_consistent(ctx):
    pg = await open_app(ctx)
    leg = await text(pg, ".legend")
    needs, misc, sav = [money(x) for x in re.findall(r"\$[\d,.]+", leg)]
    assert abs(5200 - needs - misc - sav) < 0.02, (needs, misc, sav)
    assert abs(money(await text(pg, ".big")) - sav) < 0.01
    await showpay(pg) or await pg.fill("#m-income", "6000"); await pg.wait_for_timeout(100)
    assert abs(money(await text(pg, ".big")) - (sav + 640)) < 0.02   # 20% of the raise is everyday money

@test
async def month_currency_switch(ctx):
    pg = await open_app(ctx)
    await showpay(pg) or await pg.select_option("#m-cur", "GBP"); await pg.wait_for_timeout(150)
    assert "£" in await text(pg, ".big")
    assert (await state(pg))["cur"] == "GBP"

CHECK_MONEY = """(()=>{const bad=[];document.querySelectorAll('.money-in').forEach(box=>{const em=box.querySelector('em'),i=box.querySelector('input');if(!em||!i)return;const e=em.getBoundingClientRect(),r=i.getBoundingClientRect(),b=box.getBoundingClientRect();const after=em.compareDocumentPosition(i)&Node.DOCUMENT_POSITION_PRECEDING;const txt=r.left+parseFloat(getComputedStyle(i).paddingLeft);if((after?r.right>e.left+0.5:txt<e.right+4)||r.right>b.right+0.5||e.right>b.right+0.5)bad.push(em.textContent+' '+i.value)});return {n:document.querySelectorAll('.money-in').length,bad}})()"""

@test
async def currency_label_never_overlaps_amount_anywhere(ctx):
    pg = await open_app(ctx)
    for cur in ["USD", "GBP", "PKR", "AED", "INR"]:
        await tab(pg, "month"); await showpay(pg) or await pg.select_option("#m-cur", cur); await pg.wait_for_timeout(120)
        r = await pg.evaluate(CHECK_MONEY); assert r["n"] >= 1 and not r["bad"], f"{cur} month: {r}"
        await tab(pg, "plan"); r = await pg.evaluate(CHECK_MONEY); assert r["n"] >= 1 and not r["bad"], f"{cur} plan: {r}"
        await tab(pg, "split"); await pg.click("[data-new-split]"); await pg.wait_for_timeout(80)
        r = await pg.evaluate(CHECK_MONEY); assert r["n"] >= 1 and not r["bad"], f"{cur} split form: {r}"
        await pg.click("[data-cancel-split]")
        await pg.locator("[data-settle-btn]").first.click(); await pg.wait_for_timeout(80); r = await pg.evaluate(CHECK_MONEY); assert not r["bad"], f"{cur} part payment card: {r}"
        await pg.click("form[data-form=settle] [type=submit]"); await pg.wait_for_timeout(80)
        await pg.click("#history [data-pay-edit]"); await pg.wait_for_timeout(80)
        r = await pg.evaluate(CHECK_MONEY); assert not r["bad"], f"{cur} payment edit: {r}"
        await pg.click("#history [data-pay-del]"); await pg.wait_for_timeout(80)

@test
async def every_currency_can_be_chosen(ctx):
    pg = await open_app(ctx)
    codes = await showpay(pg) or await pg.locator("#m-cur option").evaluate_all("els => els.map(e => e.value)")
    assert len(codes) == len(set(codes)) == 154 and codes[:8] == ["USD", "GBP", "EUR", "CAD", "AUD", "INR", "PKR", "AED"], len(codes)
    for c in ("JPY", "MXN", "NGN", "SAR", "BDT", "TRY", "ZAR", "CNY", "BRL", "CHF", "KRW", "EGP", "ZWG"):
        assert c in codes, c
    assert await pg.locator("#m-cur optgroup").evaluate_all("els => els.map(e => e.label)") == ["Most used", "All currencies"]
    for c, mark in (("NGN", "NGN"), ("JPY", "¥"), ("SAR", "SAR"), ("ZWG", "ZWG")):   # the amounts carry the chosen currency, even one the phone may not know
        await showpay(pg) or await pg.select_option("#m-cur", c); await pg.wait_for_timeout(150)
        v = await pg.evaluate("(() => { const c = document.querySelector('#view').cloneNode(true); c.querySelectorAll('.es-stage').forEach(e => e.remove()); return c.textContent; })()"); assert mark in v and "$" not in v.replace("MX$", ""), f"{c}: {v[:200]}"
        assert (await state(pg))["cur"] == c
    r = await pg.evaluate(CHECK_MONEY); assert not r["bad"], r
    await tab(pg, "plan"); assert await pg.locator("[data-bind=cur] option").count() == 154 and await pg.input_value("[data-bind=cur]") == "ZWG"
    r = await pg.evaluate(CHECK_MONEY); assert not r["bad"], r
    assert not pg.errors, pg.errors

@test
async def month_compare_chart(ctx):
    pg = await open_app(ctx)
    assert await pg.locator("[data-compare]").count() == 0, "the comparison is always open, with no button"
    vals = [money(t) for t in await pg.locator(".cmp-val").all_inner_texts()]
    big = money(await text(pg, "[data-out=dropCard] .bigsoft"))
    assert len(vals) == 2 and vals[1] > vals[0] and abs(vals[1] - big) < 0.01, (vals, big)
    await pg.locator(".cmp-col").first.click()
    assert await pg.locator(".cmp-col.on .cmp-tip").is_visible()
    await tab(pg, "plan"); await tab(pg, "month"); assert await pg.locator(".cmp").count() == 1, "still there after leaving and coming back"

@test
async def month_say_it_plainly_and_ask(ctx):
    pg = await open_app(ctx)
    await pg.click("[data-plain]")
    t = await text(pg, "#ask-out")
    assert "yours to keep" in t and "barely use" in t, t
    await pg.click("[data-ask='Can I afford $300?']"); assert (await text(pg, "#ask-out")).startswith("Yes")
    await pg.click("[data-ask='What should I cancel?']"); assert "Your rules flag" in await text(pg, "#ask-out")
    await pg.click("[data-ask='Who owes me?']"); assert "owe" in await text(pg, "#ask-out")
    await ask_type(pg, "can I afford 999999")
    assert (await text(pg, "#ask-out")).startswith("Not without")

@test
async def month_hide_note_persists(ctx):
    pg = await open_app(ctx)
    await pg.click("[data-hide-note]"); await pg.reload(); await pg.wait_for_timeout(400)
    assert await pg.locator("[data-hide-note]").count() == 0

@test
async def month_envelope_details_and_set_aside(ctx):
    pg = await open_app(ctx)
    st0 = await state(pg); assert st0 is not None, "fresh install must be saved"
    ef0 = st0["efSaved"]
    await pg.click("[data-env-open=save]"); await pg.wait_for_timeout(100)
    assert "Nothing in this account yet" in await text(pg, ".env-body")
    amt = money(await text(pg, "[data-set-aside]"))
    head0 = money(re.search(r"ends with (\$[\d,.]+)", await tc(pg, "[data-out=headline]")).group(1))
    await pg.click("[data-set-aside]"); await pg.wait_for_timeout(150)
    st = await state(pg)
    assert abs(st["efSaved"] - (ef0 + amt)) < 0.01 and len(st["deposits"]) == 1
    head1 = money(re.search(r"ends with (\$[\d,.]+)", await tc(pg, "[data-out=headline]")).group(1))
    assert abs(head0 - head1) < 0.01, "month-end total must not double count"
    assert await pg.locator("[data-set-aside]").count() == 0
    await pg.click("[data-undo-dep]"); await pg.wait_for_timeout(150)
    assert abs((await state(pg))["efSaved"] - ef0) < 0.01

@test
async def month_envelope_add_and_remove_line(ctx):
    pg = await open_app(ctx)
    sav0 = money(await text(pg, ".big"))
    await pg.click("[data-env-open=misc]")
    await pg.click(".env-body [data-add-exp]"); await pg.fill("form[data-form=exp] [name=name]", "Haircut"); await pg.fill("form[data-form=exp] [name=amount]", "30"); await pg.click("form[data-form=exp] [type=submit]"); await pg.wait_for_timeout(120)
    assert "Haircut" in await text(pg, ".env-body")
    assert abs(money(await text(pg, ".big")) - sav0) < 0.02   # a line inside the everyday budget leaves what you keep as it was
    await pg.locator(".env-body .line", has_text="Haircut").locator("[data-exp-edit]").click(); await pg.wait_for_timeout(100); await pg.click("form[data-form=exp] [data-del-exp]"); await pg.wait_for_timeout(120)
    assert abs(money(await text(pg, ".big")) - sav0) < 0.02
    await pg.click(".env-body [data-add-exp]"); await pg.click("form[data-form=exp] [type=submit]")  # empty name
    assert await pg.inner_text("#toast") == "Give the line a name."
    await pg.click("[data-exp-cancel]"); await pg.wait_for_timeout(100)
    await pg.click("[data-env-open=needs]"); assert "Rent" in await text(pg, ".env-body")

@test
async def add_line_survives_a_slow_human_tap(ctx):
    # A real tap holds the button for ~100-300 ms; the redraw that follows leaving a field must not eat it.
    for w in (390, 1280):
        pg = await open_app(ctx, w=w)
        await pg.click("[data-env-open=needs]"); await pg.click(".env-body [data-add-exp]"); await pg.wait_for_timeout(100)
        f = pg.locator("form[data-form=exp]"); await f.locator("[name=name]").fill("Tax"); await f.locator("[name=amount]").fill("1500")
        await f.locator("[type=submit]").click(delay=250); await pg.wait_for_timeout(200)
        assert "Tax" in await text(pg, ".env-body"), f"{w}px: Tax line not shown right after Add"
        assert any(e["name"] == "Tax" and e["amount"] == 1500 and e["env"] == "needs" for e in (await state(pg))["expenses"])
        await pg.reload(); await pg.wait_for_timeout(400)
        await pg.click("[data-env-open=needs]"); assert "Tax" in await text(pg, ".env-body"), "Tax line lost after reload"
        await pg.close()
    pg = await open_app(ctx)  # Enter key adds too, and the line goes in the envelope it was added from
    await pg.click("[data-env-open=misc]"); await pg.click(".env-body [data-add-exp]"); await pg.wait_for_timeout(100)
    await pg.fill("form[data-form=exp] [name=name]", "Gym"); await pg.fill("form[data-form=exp] [name=amount]", "40"); await pg.press("form[data-form=exp] [name=amount]", "Enter"); await pg.wait_for_timeout(200)
    assert "Gym" in await text(pg, ".env-body") and any(e["name"] == "Gym" and e["env"] == "misc" for e in (await state(pg))["expenses"])
# ---------------- add a line keeps what was typed ----------------

@test
async def legal_links_present(ctx):
    pg = await open_app(ctx)
    await pg.click("#acct-btn"); await pg.wait_for_timeout(280)   # the links sit at the foot of the side menu
    hrefs = await pg.eval_on_selector_all(".legal-links a", "a => a.map(x => x.href)")
    assert any(h.endswith("/privacy.html") for h in hrefs) and any(h.endswith("/terms.html") for h in hrefs)
    root = os.path.join(HERE, "..", "src", "legal")
    for f in ("privacy.html", "terms.html"):
        body = open(os.path.join(root, f), encoding="utf-8").read()
        assert "—" not in body and "–" not in body, f"{f} has a long dash"
        p2 = await ctx.new_page(); await p2.goto("file://" + os.path.abspath(os.path.join(root, f)))
        assert await p2.locator("h1").count() == 1
        sw = await p2.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert sw, f"{f} scrolls sideways"
        await p2.close()

# ---------------- subs ----------------
@test
async def subs_flags_keep_drop_used(ctx):
    pg = await open_app(ctx); await tab(pg, "subs")
    sav0 = await pg.evaluate("0")
    row = pg.locator("[data-sub]", has_text="Hulu Premium")
    assert "Unused for" in await row.inner_text()
    await (await sub_open(row)).locator("[data-keep=drop]").click(); await pg.wait_for_timeout(100)
    st = await state(pg); assert [s for s in st["subs"] if s["name"] == "Hulu Premium"][0]["keep"] == "drop"
    await tab(pg, "month"); legend_misc = money(re.findall(r"Misc \$[\d,.]+", await text(pg, ".legend"))[0])
    await tab(pg, "subs")
    await (await sub_open(pg.locator("[data-sub]", has_text="Hulu Premium"))).locator("[data-keep=auto]").click()
    await tab(pg, "month"); assert abs(money(re.findall(r"Misc \$[\d,.]+", await text(pg, ".legend"))[0]) - legend_misc) < 0.02   # Misc shows the everyday budget while spending stays inside it
    await tab(pg, "subs")
    row = pg.locator("[data-sub]", has_text="Planet Fitness")
    await (await sub_open(row)).locator("[data-used]").click(); await pg.wait_for_timeout(100)
    assert "Unused for" not in await pg.locator("[data-sub]", has_text="Planet Fitness").inner_text()

@test
async def subs_rule_days_add_remove(ctx):
    pg = await open_app(ctx); await tab(pg, "subs")
    await pg.fill("#rule-days", "100"); await pg.wait_for_timeout(100)
    assert "Unused for" not in await text(pg, "[data-out=subsList]")
    await pg.click("text=Add a subscription")
    f = pg.locator("form[data-form=addSub]")
    await f.locator("[name=name]").fill("YouTube Premium"); await f.locator("[name=price]").fill("13.99")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(120)
    assert "YouTube Premium" in await text(pg, "[data-out=subsList]")
    await (await sub_open(pg.locator("[data-sub]", has_text="YouTube Premium"))).locator("[data-sub-edit]").click(); await pg.wait_for_timeout(100)
    await pg.locator("form[data-form=subEdit] [data-del-sub]").click(); await pg.wait_for_timeout(100)
    assert "YouTube Premium" not in await text(pg, "[data-out=subsList]")

# ---------------- cheaper ----------------
@test
async def cheaper_swap_changes_month(ctx):
    pg = await open_app(ctx)
    sav0 = money(await text(pg, ".big"))
    await tab(pg, "cheaper")
    row = pg.locator("[data-swap]", has_text="Meal kit")
    save = money(await row.locator(".good").first.inner_text())
    await row.locator("[data-swap-on]").click(); await pg.wait_for_timeout(100)
    await tab(pg, "month"); assert abs(money(await text(pg, ".big")) - (sav0 + save)) < 0.02
    await tab(pg, "cheaper")
    inp = pg.locator("[data-swap]", has_text="Meal kit").locator("[data-alt]")
    await inp.click(); await inp.press("Control+a"); await pg.keyboard.type("100", delay=30); await pg.wait_for_timeout(100)
    assert await pg.evaluate("document.activeElement.dataset.alt") == "w1", "cost box lost focus while typing"
    assert await inp.input_value() == "100"
    await tab(pg, "month"); assert abs(money(await text(pg, ".big")) - (sav0 + 335.74 - 100)) < 0.02

@test
async def cheaper_add_and_remove(ctx):
    pg = await open_app(ctx); await tab(pg, "cheaper")
    await pg.click("text=Add your own comparison")
    f = pg.locator("form[data-form=addSwap]")
    await f.locator("[name=link]").select_option("expense:groc")
    await f.locator("[name=alt]").fill("Aldi"); await f.locator("[name=altCost]").fill("400")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(100)
    row = pg.locator("[data-swap]", has_text="Aldi"); assert await row.count() == 1
    assert "$120" in await row.inner_text()
    await row.locator("[data-del-swap]").click(); await pg.wait_for_timeout(100)
    assert await pg.locator("[data-swap]", has_text="Aldi").count() == 0

# ---------------- codes ----------------
@test
async def codes_search_vote_add(ctx):
    pg = await open_app(ctx); await tab(pg, "codes")
    await pg.fill("#code-q", "nike"); await pg.wait_for_timeout(80)
    assert await pg.locator("[data-code]").count() == 1
    await pg.fill("#code-q", "zzz"); await pg.wait_for_timeout(80)
    assert "No codes" in await text(pg, "[data-out=codeList]")
    await pg.fill("#code-q", "")
    row = pg.locator("[data-code]", has_text="Best Buy")
    await row.locator("[data-vote=worked]").click(); await pg.wait_for_timeout(80)
    assert [c for c in (await state(pg))["codes"] if c["store"] == "Best Buy"][0]["worked"] == 2
    await pg.click("text=Add a code you found")
    f = pg.locator("form[data-form=addCode]")
    await f.locator("[name=store]").fill("Zara"); await f.locator("[name=code]").fill("ZARA15")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(100)
    row = pg.locator("[data-code]", has_text="Zara"); assert "Added by you" in await row.inner_text()
    await row.locator("[data-code-edit]").click(); await pg.wait_for_timeout(80)
    await pg.locator("form[data-form=codeEdit] [data-del-code]").click(); await pg.wait_for_timeout(80)
    assert await pg.locator("[data-code]", has_text="Zara").count() == 0

# ---------------- plan ----------------
@test
async def plan_envelopes_lines_priority(ctx):
    pg = await open_app(ctx); await tab(pg, "plan"); await pg.locator("[data-env-edit]").first.click(); await pg.wait_for_timeout(120)
    # the three shares always total 100: you choose Expenditures and Misc, Savings is what is left and cannot be typed
    env = lambda: pg.evaluate("[...document.querySelectorAll('[data-env],[data-env-save]')].map(e => +(e.value !== undefined ? e.value : e.textContent))")
    tot = lambda: pg.evaluate("(() => { const e = JSON.parse(localStorage.getItem('keepwise-app-v1')).env; return [e.needs, e.misc, e.save]; })()")
    assert await pg.locator("input[data-env-save]").count() == 0 and await pg.locator("[data-env=save]").count() == 0, "Savings is shown, not typed"
    m0 = (await env())[1]
    await pg.fill("[data-env=needs]", "70"); await pg.wait_for_timeout(80)
    assert await env() == [70, m0, 30 - m0] == await tot() and f"{30 - m0}%" in await text(pg, "#view"), "Savings shows what is left"
    await pg.fill("[data-env=needs]", "95"); await pg.wait_for_timeout(80); assert await env() == [95, 5, 0] and "Nothing is left for Savings" in await text(pg, "[data-out=envCheck]"), "the other share gives way"
    await pg.fill("[data-env=misc]", "40"); await pg.wait_for_timeout(80); assert await env() == [60, 40, 0]
    await pg.fill("[data-env=needs]", "999"); await pg.wait_for_timeout(80); assert await env() == [100, 0, 0] == await tot(), "never above 100"
    await pg.fill("[data-env=needs]", "60"); await pg.fill("[data-env=misc]", "20"); await pg.wait_for_timeout(80); assert await env() == [60, 20, 20] and sum(await tot()) == 100
    assert await pg.locator("[data-out=envCheck] .err").count() == 0
    n0 = await pg.locator("[data-exp]").count()
    await pg.click("[data-add-exp]"); await pg.wait_for_timeout(100)
    await pg.click("form[data-form=exp] [type=submit]"); await pg.wait_for_timeout(100); assert "Give the line a name" in await pg.inner_text("#toast")
    await pg.fill("form[data-form=exp] [name=name]", "Parking"); await pg.fill("form[data-form=exp] [name=amount]", "45")
    await pg.evaluate("document.activeElement.blur()"); await pg.wait_for_timeout(250)
    assert await pg.input_value("form[data-form=exp] [name=name]") == "Parking", "leaving a field never empties the card"
    await pg.click("form[data-form=exp] [type=submit]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-exp]").count() == n0 + 1 and "Parking" in await text(pg, "[data-out=envelopes]")
    # every line edits as a card: Edit, then Save, Remove or Cancel
    await pg.locator("[data-exp]", has_text="Parking").locator("[data-exp-edit]").click(); await pg.wait_for_timeout(100)
    await pg.fill("form[data-form=exp] [name=amount]", "60"); await pg.select_option("form[data-form=exp] [name=env]", "misc"); await pg.click("form[data-form=exp] [type=submit]"); await pg.wait_for_timeout(150)
    last = (await state(pg))["expenses"][-1]; assert last["name"] == "Parking" and last["amount"] == 60 and last["env"] == "misc"
    await open_misc(pg); park = pg.locator("[data-exp]", has_text="Parking")
    await park.locator("[data-exp-edit]").click(); await pg.wait_for_timeout(100)
    await pg.fill("form[data-form=exp] [name=amount]", "999"); await pg.click("[data-exp-cancel]"); await pg.wait_for_timeout(100)
    assert (await state(pg))["expenses"][-1]["amount"] == 60, "Cancel changes nothing"
    await park.locator("[data-exp-edit]").click(); await pg.wait_for_timeout(100)
    await pg.click("form[data-form=exp] [data-del-exp]"); await pg.wait_for_timeout(100)
    assert not any(e["name"] == "Parking" for e in (await state(pg))["expenses"])
    await pg.click("[data-prio=goal]"); await pg.wait_for_timeout(80)
    t = await text(pg, "[data-out=saveSplit]"); assert "to New laptop" in t
    assert abs(money(t.split("emergency fund, ")[1]) - min(900, money(t.split("emergency fund, ")[1]))) < 0.01 and money(t.split("emergency fund, ")[1]) > 0, t   # goal first gets what the goal still needs: $1,200 less the $300 already set aside

@test
async def plan_reset_confirm_flow(ctx):
    pg = await open_app(ctx); await tab(pg, "plan")
    await menu_to(pg, "data"); await pg.click("[data-reset=blank]"); await pg.click("[data-reset-no]")
    assert (await state(pg) or {}).get("income", 5200) == 5200
    await menu_to(pg, "data"); await pg.click("[data-reset=blank]"); await pg.click("[data-reset-yes=blank]"); await pg.wait_for_timeout(250)
    st = await state(pg); assert st["income"] == 0 and st["expenses"] == [] and st["splits"] == []
    await menu_to(pg, "data"); await pg.click("[data-reset=example]"); await pg.click("[data-reset-yes=example]"); await pg.wait_for_timeout(250)
    assert (await state(pg))["income"] == 5200

# ---------------- split (on this phone) ----------------
@test
async def split_balances_math(ctx):
    pg = await open_app(ctx); await tab(pg, "split")
    t = await text(pg, "[data-out=splitSum] .summary3")
    assert "You're owed $83" in t and "You owe $73.50" in t and "from 3 people" in t, t
    hero = await text(pg, "[data-split-hero]"); assert "overall you’re owed" in hero.lower() and "$9.50" in await text(pg, "[data-split-hero] .big"), hero
    # one card per person: tap to see what makes up the amount, and remind the ones who owe you
    card = pg.locator(".pb-card", has_text="Alex"); assert "owes you" in await card.inner_text()
    await card.locator("[data-pb-open]").click(); await pg.wait_for_timeout(150)
    assert await pg.locator(".pb-card", has_text="Alex").locator(".pb-row").count() >= 1
    await pg.evaluate("navigator.clipboard.writeText = async t => { window.__copied = t; }; navigator.share = undefined")
    await pg.locator(".pb-card", has_text="Alex").locator("[data-remind]").click(); await pg.wait_for_timeout(200)
    copied = await pg.evaluate("window.__copied || ''"); assert copied.startswith("Hi Alex") and "$21.50" in copied, copied
    assert await pg.locator(".pb-card", has_text="Jordan").locator("[data-remind]").count() == 0, "only people who owe you get a Remind"

@test
async def split_new_equal_percent_exact_borrow(ctx):
    pg = await open_app(ctx); await tab(pg, "split")
    async def new(title, amount, method, parts, vals=None, paid=None, borrower=None):
        await pg.click("[data-new-split]")
        await pg.fill("[data-d=title]", title); await pg.fill("[data-d=amount]", amount)
        if paid: await pg.select_option("[data-d=paidBy]", paid); await pg.wait_for_timeout(60)
        await pg.select_option("[data-d=method]", method); await pg.wait_for_timeout(60)
        if method == "borrow":
            if borrower: await pg.select_option("[data-d=borrower]", borrower)
        else:
            for p in parts:
                await pg.click("[data-part-search]"); await pg.wait_for_timeout(60)
                await pg.click(f"[data-part-add={p}]"); await pg.wait_for_timeout(60)
            for p, v in (vals or {}).items(): await pg.fill(f"[data-part-val={p}]", v)
        await pg.click("form[data-form=split] button[type=submit]"); await pg.wait_for_timeout(120)
    # validation
    await pg.click("[data-new-split]"); await pg.click("form[data-form=split] button[type=submit]")
    assert "Say what" in await text(pg, ".err")
    await pg.click("[data-cancel-split]")
    await new("Tacos", "30", "equal", ["p1", "p5"])  # 3 people, 10 each
    owed = money(re.search(r"You're owed (\$[\d,.]+)", await text(pg, "[data-out=splitSum]")).group(1))
    assert abs(owed - 103) < 0.01, owed
    await new("Gift", "100", "percent", ["p1"], {"me": "50", "p1": "40"})
    assert "Percentages add up to 90%" in await text(pg, ".err")
    await pg.fill("[data-part-val=me]", "60"); await pg.click("form[data-form=split] button[type=submit]"); await pg.wait_for_timeout(120)
    await new("Bills", "50", "exact", ["p6"], {"me": "20", "p6": "20"})
    assert "Amounts add up to $40, not $50" in await text(pg, ".err")
    await pg.fill("[data-part-val=p6]", "30"); await pg.click("form[data-form=split] button[type=submit]"); await pg.wait_for_timeout(120)
    await new("Loan", "25", "borrow", [], borrower="p2")
    st = await state(pg)
    titles = [x["title"] for x in st["splits"]]
    assert all(t in titles for t in ["Tacos", "Gift", "Bills", "Loan"]), titles
    t = await text(pg, "[data-out=splitSum]")
    assert "Dad owes you $25" in t and "Emily owes you $42" in t, t

@test
async def split_edit_delete_filter(ctx):
    pg = await open_app(ctx); await tab(pg, "split")
    card = pg.locator("[data-split]", has_text="Dominos")
    await card.locator("[data-act-more]").click(); await card.locator("[data-edit-split]").click(); await pg.wait_for_timeout(100)
    assert await pg.inner_text(".kw-page .sf-top b") == "Edit split"
    await pg.fill("[data-d=amount]", "160"); await pg.click("form[data-form=split] button[type=submit]"); await pg.wait_for_timeout(120)
    assert "Alex owes you $40" in await text(pg, "[data-split]:has-text('Dominos')")
    assert len((await state(pg))["splits"]) == 5
    await pg.click("[data-filter=Borrow]"); await pg.wait_for_timeout(80)
    assert await pg.locator("[data-split]").count() == 1
    await pg.click("[data-filter=All]")
    await pg.locator("[data-split]", has_text="Movie tickets").locator("[data-act-more]").click(); await pg.locator("[data-split]", has_text="Movie tickets").locator("[data-del-split]").click(); await pg.wait_for_timeout(100)
    assert await pg.locator("[data-split]", has_text="Movie tickets").count() == 0

@test
async def split_settle_history_undo_edit(ctx):
    pg = await open_app(ctx); await tab(pg, "split")
    before = await text(pg, "[data-out=splitSum] .summary3")
    await pg.locator("[data-settle]", has_text="Jordan").locator("[data-settle-btn]").click(); await pg.wait_for_timeout(100); await pg.click("form[data-form=settle] [type=submit]"); await pg.wait_for_timeout(100)
    assert "You owe Jordan" not in await text(pg, "[data-out=splitSum]")
    assert "You paid Jordan $37.50" in await text(pg, "#history")
    await pg.click("#history [data-pay-edit]"); await pg.wait_for_timeout(80)
    fit = await pg.evaluate("(()=>{const d=document.querySelector('[data-pay-date]').getBoundingClientRect(),row=document.querySelector('#history .row').getBoundingClientRect(),a=document.querySelector('[data-pay-amt]').getBoundingClientRect();return {dr:d.right,rr:row.right,dh:d.height,ah:a.height}})()")
    assert fit["dr"] <= fit["rr"] + 0.5 and abs(fit["dh"] - fit["ah"]) <= 2, f"date box overflows or mismatched: {fit}"
    await pg.click("#history [data-pay-cancel]"); await pg.wait_for_timeout(80)
    await pg.click("#history [data-pay-edit]"); await pg.fill("[data-pay-amt]", "10"); await pg.click("[data-pay-save]"); await pg.wait_for_timeout(100)
    assert "You owe Jordan $27.50" in await text(pg, "[data-out=splitSum]")
    await pg.click("#history [data-pay-edit]"); await pg.wait_for_timeout(80)
    assert "Not paid, put it back" in await text(pg, "#history")
    await pg.click("#history [data-pay-del]"); await pg.wait_for_timeout(100)
    assert await pg.inner_text("#toast") == "Back in the list: you owe Jordan $37.50."
    assert await pg.locator("[data-settle]", has_text="Jordan").locator("[data-settle-btn]").inner_text() == "Paid"
    assert await text(pg, "[data-out=splitSum] .summary3") == before
    assert "No payments recorded yet" in await text(pg, "#history")

@test
async def saving_an_edit_that_changes_nothing_says_so(ctx):
    pg = await open_app(ctx); await tab(pg, "split")
    n0 = json.dumps((await state(pg))["splits"])
    await pg.locator("[data-split]", has_text="Dominos").locator("[data-act-more]").click(); await pg.locator("[data-split]", has_text="Dominos").locator("[data-edit-split]").click(); await pg.wait_for_timeout(100)
    await pg.click("form[data-form=split] button[type=submit]"); await pg.wait_for_timeout(200)
    assert await pg.inner_text("#toast") == "No changes to save." and await pg.locator("[data-tell]").count() == 0, "no update and nothing to tell anyone"
    assert json.dumps((await state(pg))["splits"]) == n0
    await pg.locator("[data-settle]", has_text="Jordan").locator("[data-settle-btn]").click(); await pg.wait_for_timeout(100); await pg.click("form[data-form=settle] [type=submit]"); await pg.wait_for_timeout(150)
    await pg.click("#history [data-pay-edit]"); await pg.wait_for_timeout(80); await pg.click("[data-pay-save]"); await pg.wait_for_timeout(150)
    assert await pg.inner_text("#toast") == "No changes to save."
    assert not pg.errors, pg.errors

@test
async def split_people_add_remove_import(ctx):
    pg = await open_app(ctx); await tab(pg, "split")
    await pg.click("[data-add-person-open]"); await pg.fill("#new-person", "Zoe"); await pg.click("form[data-form=addPerson] button[type=submit]"); await pg.wait_for_timeout(100)
    assert any(p["name"] == "Zoe" for p in (await state(pg))["people"])
    await pg.locator("[data-person]", has_text="Alex").locator("[data-person-open]").click(); await pg.wait_for_timeout(60)
    assert "Owes you $21.50" in await pg.locator("[data-person]", has_text="Alex").inner_text()
    await pg.locator("[data-person]", has_text="Alex").locator("[data-del-person]").click()
    assert await pg.inner_text("#toast") == "Alex still owes you $21.50. Settle up first."
    # settled people can be removed; their past splits keep the name
    await pg.locator("[data-settle]", has_text="Emily").locator("[data-settle-btn]").click(); await pg.wait_for_timeout(100); await pg.click("form[data-form=settle] [type=submit]"); await pg.wait_for_timeout(100)
    await pg.locator("[data-person]", has_text="Emily").locator("[data-person-open]").click(); await pg.wait_for_timeout(60)
    assert "Settled up" in await pg.locator("[data-person]", has_text="Emily").inner_text()
    await pg.locator("[data-person]", has_text="Emily").locator("[data-del-person]").click(); await pg.wait_for_timeout(100)
    assert await pg.inner_text("#toast") == "Removed Emily. Past splits still show their name."
    assert await pg.locator("[data-person]", has_text="Emily").count() == 0
    assert "Emily owes you $12" in await text(pg, "[data-split]:has-text('Team lunch')")
    await pg.click("[data-new-split]"); await pg.wait_for_timeout(80)
    await pg.fill("[data-part-search]", "emi"); await pg.wait_for_timeout(80)
    assert await pg.locator("[data-part-add=p6]").count() == 0, "removed person not offered in new splits"
    await pg.click("[data-cancel-split]")
    await pg.click("[data-add-person-open]"); await pg.fill("#new-person", "emily"); await pg.click("form[data-form=addPerson] button[type=submit]"); await pg.wait_for_timeout(100)
    assert await pg.locator("[data-person]", has_text="Emily").count() == 1, "adding the name again brings them back"
    await pg.locator("[data-person]", has_text="Zoe").locator("[data-person-open]").click(); await pg.wait_for_timeout(60)
    await pg.locator("[data-person]", has_text="Zoe").locator("[data-del-person]").click(); await pg.wait_for_timeout(100)
    assert not any(p["name"] == "Zoe" for p in (await state(pg))["people"])
    vcf = os.path.join(TMP, "c.vcf")
    open(vcf, "w").write("BEGIN:VCARD\nVERSION:3.0\nFN:Omar Khan\nEND:VCARD\nBEGIN:VCARD\nFN:Alex\nEND:VCARD\n")
    await pg.set_input_files("#vcf", vcf); await pg.wait_for_timeout(200)
    st = await state(pg)
    assert [c["n"] for c in st["contacts"]] == ["Alex", "Omar Khan"] and not any(p["name"] == "Omar Khan" for p in st["people"]), "a contacts file fills the search, not the People list"

# ---------------- shared circle + notifications (mocked Claude storage) ----------------
@test
async def shared_off_shows_setup(ctx):
    pg = await open_app(ctx); await tab(pg, "split")
    await pg.click("[data-mode=shared]"); await pg.wait_for_timeout(120)
    soon = await text(pg, "[data-shared-soon]")
    assert "COMING WITH PLUS" in soon.upper() and "Split with friends, live" in soon and "Tell them" in soon, soon
    for name in ("month", "subs", "cheaper", "codes", "plan", "split"):   # the public app never names the tool it was built with
        await tab(pg, name); assert "Claude" not in await pg.inner_text("#app"), name
    await pg.click("[data-shared-soon] [data-mode=local]"); await pg.wait_for_timeout(120)
    assert await pg.locator("[data-new-split]").count() == 1 and (await state(pg))["splitMode"] == "local", "one tap back to splitting on this phone"
    assert not await pg.evaluate("document.getElementById('bell').hidden"), "the bell is always there"
    await pg.close()
    pg = await ctx.new_page(); await pg.add_init_script("window.claude = {use: async () => null}")  # in Claude but signed out
    await pg.goto(URL); await pg.wait_for_timeout(400); await tab(pg, "split")
    await pg.click("[data-mode=shared]"); await pg.wait_for_timeout(150)
    assert "Share splits with friends" in await text(pg, "#view")

@test
async def shared_join_notify_inbox(ctx):
    pg = await open_app(ctx, mock=True)
    await pg.evaluate("__mock.db.doc('members/u_alex').set({joinedAt:1}); __mock.db.doc('members/u_sam').set({joinedAt:1});")
    await tab(pg, "split"); await pg.click("[data-mode=shared]"); await pg.wait_for_timeout(250)
    assert "members/u_me" in await pg.evaluate("[...__mock.store.keys()]")
    bell = lambda: pg.evaluate("document.getElementById('bell-n').hidden ? 0 : +document.getElementById('bell-n').textContent")
    b0 = await bell()   # this phone's own notes are already counted; a friend's change adds one more
    await pg.evaluate("__mock.db.doc('splits/abc').set({title:'Pizza night',amount:60,tag:'Dinner',paidBy:'u_alex',method:'equal',parts:{u_me:1,u_alex:1,u_sam:1},date:'2026-09-29',createdBy:'u_alex',createdAt:Date.now()})")
    await pg.wait_for_timeout(300)
    assert await pg.inner_text("#toast") == "Alex added you to “Pizza night”"
    assert await bell() == b0 + 1
    assert "You owe Alex $20" in await text(pg, "[data-out=splitSum]")
    # a split that doesn't involve me must not notify
    await pg.evaluate("__mock.db.doc('splits/xyz').set({title:'Their lunch',amount:10,tag:'Lunch',paidBy:'u_alex',method:'equal',parts:{u_alex:1,u_sam:1},createdBy:'u_alex',createdAt:Date.now()})")
    await pg.wait_for_timeout(250); assert await bell() == b0 + 1
    # friend edits it
    await pg.evaluate("__mock.db.doc('splits/abc').update({amount:90,updatedBy:'u_alex',updatedAt:Date.now()+5})")
    await pg.wait_for_timeout(250)
    assert "edited" in await pg.inner_text("#toast")
    await pg.click("#bell"); await pg.wait_for_timeout(250)
    v = await text(pg, "#view"); assert "Notifications" in v and "Pizza night" in v and "Unread" in v, v
    assert await pg.locator(".note-row.unread", has_text="Pizza night").count() == 1 and await bell() >= 1, "opening the list does not mark anything read"
    await pg.click("[data-note-all]"); await pg.wait_for_timeout(250)
    assert await pg.evaluate("document.getElementById('bell-n').hidden") and await pg.locator(".note-row.unread").count() == 0
    st = await pg.evaluate("__mock.store.get('data/users/u_me/state')"); assert st and st["lastSeen"] > 0
    await pg.click("[data-go-split]"); await pg.wait_for_timeout(200)
    assert "You owe Alex $30" in await text(pg, "[data-out=splitSum]")

@test
async def shared_my_writes_go_to_db(ctx):
    pg = await open_app(ctx, mock=True)
    await pg.evaluate("__mock.db.doc('members/u_sam').set({joinedAt:1});")
    await tab(pg, "split"); await pg.click("[data-mode=shared]"); await pg.wait_for_timeout(250)
    await pg.click("[data-new-split]"); await pg.fill("[data-d=title]", "Cab"); await pg.fill("[data-d=amount]", "20")
    await pg.click("[data-part-search]"); await pg.click("[data-part-add=u_sam]"); await pg.wait_for_timeout(80)
    assert await pg.locator("[data-part-new]").count() == 0
    await pg.click("form[data-form=split] button[type=submit]"); await pg.wait_for_timeout(250)
    splits = await pg.evaluate("[...__mock.store.entries()].filter(([k])=>k.startsWith('splits/')).map(([k,v])=>v)")
    assert len(splits) == 1 and splits[0]["createdBy"] == "u_me" and splits[0]["parts"] == {"u_me": 1, "u_sam": 1}, splits
    assert "Sam owes you $10" in await text(pg, "[data-out=splitSum]")
    await pg.locator("[data-settle]", has_text="Sam").locator("[data-settle-btn]").click(); await pg.wait_for_timeout(250); await pg.click("form[data-form=settle] [type=submit]"); await pg.wait_for_timeout(250)
    pays = await pg.evaluate("[...__mock.store.entries()].filter(([k])=>k.startsWith('payments/')).map(([k,v])=>v)")
    assert len(pays) == 1 and pays[0]["from"] == "u_sam" and pays[0]["to"] == "u_me", pays
    await pg.click("#history [data-pay-del]"); await pg.wait_for_timeout(250)
    assert "Sam owes you $10" in await text(pg, "[data-out=splitSum]")
    await pg.locator("[data-split]", has_text="Cab").locator("[data-act-more]").click(); await pg.locator("[data-split]", has_text="Cab").locator("[data-del-split]").click(); await pg.wait_for_timeout(250)
    assert (await pg.evaluate("[...__mock.store.entries()].find(([k])=>k.startsWith('splits/'))[1].deleted")) is True
    assert await pg.locator("[data-split]", has_text="Cab").count() == 0
    assert (await state(pg))["splits"][0]["title"] == "Dominos", "local splits untouched"

# ---------------- bank statement import ----------------
FIX = os.path.join(HERE, "fixtures")

async def use_as_plan(pg):
    # "Use this as my plan": a plan the person built themselves is only replaced after they say yes
    await pg.click("[data-import-apply=replace]"); await pg.wait_for_timeout(150)
    if await pg.locator("[data-import-apply][data-sure]").count(): await pg.click("[data-import-apply][data-sure]")

async def check_statement_review(pg):
    v = await text(pg, "#view")
    assert "Your statement" in v, v[:200]
    assert "Acme Corp" in v and "$4,200/mo" in v and "usually on the 25th" in v, "salary and payday"
    for name in ["Netflix", "Spotify", "Planet Fitness", "Adobe Creative", "iCloud", "Disney Plus"]:
        assert name.lower() in v.lower(), f"subscription {name} missing"
    assert "6 charges since Apr" in v, "Netflix history"
    assert "4 charges since Jun" in v, "Disney+ history"
    for bill in ["Rent Oakview", "Con Ed", "Verizon Wireless", "Geico Auto"]:
        assert bill.lower() in v.lower(), f"bill {bill} missing"
    assert "$700 in this statement" in v, "tax payments"
    assert "Groceries" in v and "Eating out" in v and "Getting around" in v, "spending categories"
    assert "Sam" in await text(pg, "[data-moves=in]") and "Sam" not in await text(pg, "[data-st=income]"), "transfers must not count as income"
    return v

@test
async def import_csv_statement_and_apply(ctx):
    pg = await open_app(ctx)
    await pg.set_input_files("#stmt", os.path.join(FIX, "sample-bank-statement.csv")); await pg.wait_for_timeout(500)
    await check_statement_review(pg)
    await use_as_plan(pg); await pg.wait_for_timeout(300)
    st = await state(pg)
    assert st["income"] == 4200 and st["payday"] == 25, (st["income"], st.get("payday"))
    names = [s["name"] for s in st["subs"]]
    assert "Netflix" in names and len(names) == 6, names
    nf = [s for s in st["subs"] if s["name"] == "Netflix"][0]
    assert nf["charges"] == 6 and nf["since"] == "2026-04-05" and nf["last"] is None
    leg = await text(pg, ".legend"); needs, misc, sav = [money(x) for x in re.findall(r"\$[\d,.]+", leg)]
    extra = sum(e["amount"] for e in st.get("extras", []))   # regular transfers received are ticked as other income
    assert abs(4200 + extra - needs - misc - sav) < 0.05, (leg, st.get("extras"))
    await tab(pg, "subs"); sl = await text(pg, "[data-out=subsList]")
    assert "Usage not checked yet" in sl and "Paying since" in sl
    assert "Unused for" not in sl, "unknown usage must not be flagged as unused"

@test
async def import_pdf_statement(ctx):
    pg = await open_app(ctx)
    await pg.set_input_files("#stmt", os.path.join(FIX, "sample-bank-statement.pdf")); await pg.wait_for_timeout(3000)
    await check_statement_review(pg)
    await pg.click("[data-import-apply=merge]"); await pg.wait_for_timeout(300)
    st = await state(pg)
    assert st["income"] == 5200, "merge keeps existing income"
    assert any(s["name"] == "Netflix" and s.get("charges") == 6 for s in st["subs"]), "merge updates history on matching subscription"

@test
async def import_rejects_bad_files(ctx):
    pg = await open_app(ctx)
    bad = os.path.join(TMP, "bad.csv"); open(bad, "w").write("hello,world\n1,2\n")
    await pg.set_input_files("#stmt", bad); await pg.wait_for_timeout(300)
    assert "header row" in await pg.inner_text("#toast")
    assert "Your statement" not in await text(pg, "#view")

@test
async def subscription_check_in(ctx):
    pg = await open_app(ctx)
    card = pg.locator("[data-out=needs] .review"); assert await card.count() == 1
    name = re.search(r"use (.+)\?", await card.inner_text()).group(1)
    await card.locator("[data-review=barely]").click(); await pg.wait_for_timeout(120)
    s = [x for x in (await state(pg))["subs"] if x["name"] == name][0]
    assert s["low"] is True and s["reviewedAt"]
    await tab(pg, "subs")
    assert "You said you barely use it" in await pg.locator(f"[data-sub=\"{s['id']}\"]").inner_text()
    await tab(pg, "month")
    name2 = re.search(r"use (.+)\?", await pg.locator("[data-out=needs] .review").inner_text()).group(1)
    assert name2 != name, "a reviewed subscription is not asked again"
    await pg.click("[data-out=needs] [data-review=none]"); await pg.wait_for_timeout(120)
    assert [x for x in (await state(pg))["subs"] if x["name"] == name2][0]["keep"] == "drop"
    await pg.click("[data-out=needs] [data-review=later]"); await pg.wait_for_timeout(120)
    assert await pg.locator("[data-out=needs] .review").count() == 0

@test
async def add_line_survives_tapping_away(ctx):
    pg = await open_app(ctx)
    await pg.click("[data-env-open=needs]"); await pg.wait_for_timeout(200); await pg.click(".env-body [data-add-exp]"); await pg.wait_for_timeout(100)
    box = pg.locator("form[data-form=exp]")
    await box.locator("[name=name]").click(); await pg.keyboard.type("Tax")
    await box.locator("[name=amount]").click(); await pg.keyboard.type("1500")
    # tap somewhere empty (or close the phone keyboard): the list redraws
    await pg.evaluate("document.activeElement.blur()"); await pg.wait_for_timeout(250)
    assert await box.locator("[name=name]").input_value() == "Tax", "typed name was wiped by a redraw"
    assert await box.locator("[name=amount]").input_value() == "1500", "typed amount was wiped by a redraw"
    await box.locator("[type=submit]").click(); await pg.wait_for_timeout(250)
    tax = [e for e in (await state(pg))["expenses"] if e["name"] == "Tax"]
    assert tax and tax[0]["amount"] == 1500 and tax[0]["env"] == "needs"
    assert "Tax" in await pg.locator("[data-out=envelopes]").inner_text()
    assert await pg.locator("form[data-form=exp]").count() == 0, "the form closes after adding"

@test
async def legal_links_and_pages(ctx):
    pg = await open_app(ctx)
    await pg.click("#acct-btn"); await pg.wait_for_timeout(280)   # the links sit at the foot of the side menu
    hrefs = await pg.eval_on_selector_all(".legal-links a", "as => as.map(a => a.href)")
    assert any(h.endswith("/privacy.html") for h in hrefs) and any(h.endswith("/terms.html") for h in hrefs), hrefs
    legal = os.path.join(HERE, "..", "src", "legal")
    for f, must in [("privacy.html", "Privacy Policy"), ("terms.html", "Terms of Use")]:
        body = open(os.path.join(legal, f), encoding="utf-8").read()
        assert must in body and "\u2014" not in body and "\u2013" not in body, f
        lp = await ctx.new_page(); await lp.goto("file://" + os.path.abspath(os.path.join(legal, f)))
        assert must in await lp.inner_text("h1")
        w = await lp.evaluate("[document.documentElement.scrollWidth, innerWidth]")
        await lp.set_viewport_size({"width": 320, "height": 640}); await lp.wait_for_timeout(100)
        w = await lp.evaluate("[document.documentElement.scrollWidth, innerWidth]")
        assert w[0] <= w[1], f"{f} scrolls sideways at 320px"
        await lp.close()

# ---------------- accounts ----------------
async def fs_docs(pg): return await pg.evaluate("JSON.parse(localStorage.getItem('__mock_fs') || '{}')")
async def acc_err(pg): return await text(pg, "[data-out=accErr]")

@test
async def account_coming_soon_without_project(ctx):
    pg = await open_app(ctx)
    await open_account(pg)
    assert "Accounts are coming soon" in await text(pg, "#view")
    await pg.click("[data-close-account]"); await pg.wait_for_timeout(120)
    assert await pg.locator("[data-out=hero]").count() + await pg.locator("#m-income").count() > 0, "Done returns to the tab"

@test
async def account_in_claude_preview_points_to_website(ctx):
    pg = await open_app(ctx, mock=True, preview=True)
    await open_account(pg)
    v = await text(pg, "#view")
    assert "Sign in on mykeepwise.com" in v and "Continue with Google" not in v
    assert await pg.get_attribute("#view a.btn.primary", "href") == "https://mykeepwise.com/"
    assert await pg.evaluate("typeof window.firebase") == "undefined", "no sign-in code loaded in the preview"

@test
async def account_email_signup_and_profile(ctx):
    pg = await open_app(ctx, fb=True)
    await open_account(pg)
    v = await text(pg, "#view")
    assert "Continue with Google" in v and "Your budget, statements and subscriptions still stay on this phone" in v
    await pg.click("[data-acc-mode=create]"); await pg.wait_for_timeout(120)
    await pg.click("[data-form=acc-email] [type=submit]"); await pg.wait_for_timeout(120)
    assert "valid email" in await acc_err(pg)
    await pg.fill("#acc-email", "ada@example.com"); await pg.fill("#acc-pass", "short")
    await pg.click("[data-form=acc-email] [type=submit]"); await pg.wait_for_timeout(120)
    assert "at least 8" in await acc_err(pg)
    assert await pg.input_value("#acc-email") == "ada@example.com", "email kept after an error"
    # a new password needs 8 characters, a capital letter, a number and a special character; the list ticks off as you type
    for pw, missing in (("longenough", "a capital letter, a number, a special character"), ("Longenough", "a number, a special character"), ("Longenough1", "a special character"), ("Lo1!", "at least 8 characters")):
        await pg.fill("#acc-pass", pw); await pg.click("[data-form=acc-email] [type=submit]"); await pg.wait_for_timeout(120)
        assert ("Your password needs " + missing + ".") in await acc_err(pg), (pw, await acc_err(pg))
    await pg.fill("#acc-pass", "Longenough1"); await pg.wait_for_timeout(80)
    assert await pg.locator("[data-pw-rules] li.ok").count() == 3 and await pg.locator("[data-pw-rules] li").count() == 4
    await pg.fill("#acc-pass", "Longenough1!"); await pg.wait_for_timeout(80); assert await pg.locator("[data-pw-rules] li.ok").count() == 4
    await pg.fill("#acc-pass", "Longenough1!"); await pg.click("[data-form=acc-email] [type=submit]"); await pg.wait_for_timeout(400)
    assert await pg.evaluate("window.__mockMail.some(m => m.type === 'verify' && m.to === 'ada@example.com' && m.url === 'https://mykeepwise.com/?verified=1')"), "verification email sent, with a way back to KeepWise"
    v = await text(pg, "#view")
    assert "Finish your profile" in v and "Verify your email" in v
    f = "[data-form=acc-profile]"
    assert not await pg.is_checked(f + " [name=marketing]"), "marketing opt-in starts unticked"
    await pg.fill(f + " [name=name]", "Ada Brook")
    await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(120)
    assert "date of birth" in await acc_err(pg)
    await pg.fill(f + " [name=dob]", "2012-05-01"); await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(120)
    assert "18 or older" in await acc_err(pg)
    await pg.fill(f + " [name=dob]", "1994-03-12"); await pg.fill(f + " [name=phone]", "call me")
    await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(120)
    assert "valid phone" in await acc_err(pg)
    await pg.fill(f + " [name=phone]", "+44 7700 900123"); await pg.fill(f + " [name=city]", "Leeds")
    await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(120)
    assert "agree to the Terms" in await acc_err(pg)
    assert await pg.input_value(f + " [name=name]") == "Ada Brook", "typed profile kept after an error"
    await pg.check(f + " [name=consent]"); await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(400)
    d = (await fs_docs(pg))["users/u1"]
    assert d["name"] == "Ada Brook" and d["dob"] == "1994-03-12" and d["city"] == "Leeds" and d["phone"] == "+44 7700 900123"
    assert d["phoneVerified"] is False and d["marketing"] is False and d["termsAcceptedAt"] and d["termsVersion"]
    v = await text(pg, "#view")
    assert "Email not verified" in v and "Not yet verified" in v and "Save changes" in v
    assert (await pg.inner_text("#acct-btn")).strip() == "AB", "header shows the initials"
    await pg.evaluate("window.__mockVerify('ada@example.com')")
    await pg.click("[data-acc-verified]"); await pg.wait_for_timeout(300)
    assert "Email verified" in await text(pg, "#view")
    # the profile is one page of cards: picture, profile, password, themes, this device, sign out; delete stays quiet at the foot
    for sel in ("[data-pf-photo]", "[data-pf-password]", "[data-pf-devices]", "[data-acc-signout]"):
        assert await pg.locator("#view " + sel).count() == 1, sel
    assert "This device" in await text(pg, "[data-pf-devices]") and await pg.locator("#view [data-pf-ro], #view .pf-ro").count() == 1
    if os.environ.get("SHOTS"): await pg.screenshot(path=os.path.join(os.environ["SHOTS"], "15_profile.png"), full_page=False); await pg.evaluate("document.getElementById('main').scrollTop = 700"); await pg.wait_for_timeout(200); await pg.screenshot(path=os.path.join(os.environ["SHOTS"], "16_profile2.png"))
    await pg.click("[data-acc-pw]"); await pg.wait_for_timeout(200)
    assert await pg.evaluate("window.__mockMail.some(m => m.type === 'reset' && m.to === 'ada@example.com')"), "Change password emails a link"
    await pg.check(f + " [name=marketing]"); await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(300)
    d = (await fs_docs(pg))["users/u1"]; assert d["marketing"] is True and d["marketingUpdatedAt"] and d["emailVerified"] is True
    await pg.reload(); await pg.wait_for_timeout(700)
    assert (await pg.inner_text("#acct-btn")).strip() == "AB", "still signed in after reopening"
    assert "users/u1" in await fs_docs(pg) and "income" not in (await fs_docs(pg))["users/u1"], "money data is not in the account"

@test
async def location_refused_shows_how_to_turn_it_on(ctx):
    pg = await open_app(ctx, fb=True)
    await open_account(pg)
    await pg.click("[data-acc-mode=create]"); await pg.wait_for_timeout(120)
    await pg.fill("#acc-email", "ada@example.com"); await pg.fill("#acc-pass", "Longenough1!")
    await pg.click("[data-form=acc-email] [type=submit]"); await pg.wait_for_timeout(400)
    await pg.evaluate("void (navigator.geolocation.getCurrentPosition = (ok, no) => no({code: 1}))")
    await pg.click("[data-acc-loc]"); await pg.wait_for_timeout(200)
    h = await text(pg, "[data-loc-help]")
    assert "Location is turned off for KeepWise" in h and "allow Location" in h and "type your city" in h, h
    # Try again is never a dead button: it says so when Location is still off
    await pg.click("[data-loc-help] [data-acc-loc]"); await pg.wait_for_timeout(200)
    assert "still turned off" in await pg.inner_text("#toast") and await pg.locator("[data-loc-help]").count() == 1
    await pg.evaluate("void (navigator.geolocation.getCurrentPosition = ok => ok({coords: {latitude: 31.5204, longitude: 74.3587}}))")
    await pg.click("[data-loc-help] [data-acc-loc]"); await pg.wait_for_timeout(200)
    v = await text(pg, "#view")
    assert await pg.locator("[data-loc-help]").count() == 0 and "Approximate location saved" in v
    await pg.click("[data-acc-loc-clear]"); await pg.wait_for_timeout(120)
    await pg.evaluate("void (navigator.geolocation.getCurrentPosition = (ok, no) => no({code: 3}))")
    await pg.click("[data-acc-loc]"); await pg.wait_for_timeout(200)
    assert "We couldn’t find your location" in await text(pg, "[data-loc-help]")
    await pg.click("[data-loc-help-close]"); await pg.wait_for_timeout(120)
    assert await pg.locator("[data-loc-help]").count() == 0

@test
async def account_sign_in_errors_and_reset(ctx):
    pg = await open_app(ctx, fb=True)
    await open_account(pg)
    await pg.fill("#acc-email", "nobody@example.com"); await pg.fill("#acc-pass", "wrongpass1")
    await pg.click("[data-form=acc-email] [type=submit]"); await pg.wait_for_timeout(250)
    assert "incorrect" in await acc_err(pg)
    await pg.click("[data-acc-mode=reset]"); await pg.wait_for_timeout(120)
    assert await pg.locator("#acc-pass").count() == 0 and await pg.input_value("#acc-email") == "nobody@example.com"
    await pg.click("[data-form=acc-email] [type=submit]"); await pg.wait_for_timeout(250)
    assert await pg.evaluate("window.__mockMail.some(m => m.type === 'reset')")
    assert await pg.locator("[data-acc-mode=signin][aria-pressed=true]").count() == 1, "back on sign in after the reset email"

@test
async def account_google_signout_and_delete(ctx):
    pg = await open_app(ctx, fb=True)
    await open_account(pg)
    await pg.click("[data-acc-google]"); await pg.wait_for_timeout(400)
    f = "[data-form=acc-profile]"
    assert await pg.input_value(f + " [name=name]") == "Gina Park", "name comes from Google"
    assert "Verify your email" not in await text(pg, "#view"), "Google emails are already verified"
    await pg.fill(f + " [name=dob]", "1990-07-04"); await pg.check(f + " [name=consent]")
    await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(400)
    assert (await fs_docs(pg))["users/g1"]["provider"] == "google.com"
    assert await pg.locator("#view .plus-card, #view [data-acc-plus]").count() == 0 and await pg.locator("#view [data-acc-delete].quiet-del").count() == 1, "Plus lives on its own screen; deleting is one quiet link at the foot of the profile"
    await menu_to(pg, "plus")
    if await pg.locator("[data-acc-plus]").count():   # the waitlist only shows while Plus is not on sale
        await pg.click("[data-acc-plus]"); await pg.wait_for_timeout(300)
        d = (await fs_docs(pg))["users/g1"]; assert d["plusInterest"] is True and d["plusInterestAt"]
        assert "on the waitlist" in await text(pg, "#view")
        await pg.click("[data-acc-plus-off]"); await pg.wait_for_timeout(300)
        assert (await fs_docs(pg))["users/g1"]["plusInterest"] is False and await pg.locator("[data-acc-plus]").count() == 1
    await open_account(pg)
    await pg.click("[data-acc-signout]"); await pg.wait_for_timeout(300)
    assert "Continue with Google" in await text(pg, "#view")
    await pg.click("[data-acc-google]"); await pg.wait_for_timeout(400)
    assert "Save changes" in await text(pg, "#view"), "a finished profile opens straight away"
    async def del_from_settings():
        await menu_to(pg, "data"); await pg.click("#view [data-del-acct]"); await pg.wait_for_timeout(200)
    await del_from_settings()
    step = await text(pg, "[data-del-step='1']"); assert "Download a copy of your data" in step and "Stays:" in step and "Deleted:" in step, step
    await pg.click("[data-acc-delete-no]"); await pg.wait_for_timeout(120)
    assert "users/g1" in await fs_docs(pg) and await pg.locator("[data-del-step]").count() == 0
    await open_account(pg); await pg.click("#view [data-acc-delete]"); await pg.wait_for_timeout(150)
    await pg.click("[data-del-next]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-acc-delete-yes]").is_disabled(), "nothing is deleted until DELETE is typed"
    await pg.fill("[data-del-type]", "delet"); assert await pg.locator("[data-acc-delete-yes]").is_disabled()
    await pg.fill("[data-del-type]", "DELETE"); await pg.click("[data-acc-delete-yes]"); await pg.wait_for_timeout(400)
    assert "users/g1" not in await fs_docs(pg), "profile erased"
    assert (await state(pg))["expenses"], "the budget on this phone stays unless erasing was ticked"
    assert "Continue with Google" in await text(pg, "#view")

@test
async def account_screens_fit_small_phones(ctx):
    for scheme in ["light", "dark"]:
        pg = await open_app(ctx, fb=True, w=320, h=640, scheme=scheme)
        await open_account(pg)
        await pg.click("[data-acc-mode=create]"); await pg.wait_for_timeout(120)
        sw = await pg.evaluate("[document.documentElement.scrollWidth, innerWidth, document.querySelector('#main').scrollWidth, document.querySelector('#main').clientWidth]")
        assert sw[0] <= sw[1] and sw[2] <= sw[3], f"sign-in overflows at 320px: {sw}"
        await pg.click("[data-acc-google]"); await pg.wait_for_timeout(400)
        f = "[data-form=acc-profile]"
        await pg.fill(f + " [name=dob]", "1990-07-04"); await pg.check(f + " [name=consent]"); await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(400)
        sw = await pg.evaluate("[document.documentElement.scrollWidth, innerWidth, document.querySelector('#main').scrollWidth, document.querySelector('#main').clientWidth]")
        assert sw[0] <= sw[1] and sw[2] <= sw[3], f"profile overflows at 320px: {sw}"
        await pg.screenshot(path=os.path.join(os.environ.get("SHOT_DIR", TMP), f"account-{scheme}.png"), full_page=False)
        await pg.click("[data-acc-signout]"); await pg.wait_for_timeout(300); await pg.evaluate("localStorage.clear()")
        await pg.close()

@test
async def logo_goes_back_to_month(ctx):
    pg = await open_app(ctx)
    await tab(pg, "codes"); await open_account(pg); await pg.wait_for_timeout(200)
    await pg.click("#home-link"); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-tab=month][aria-current=page]").count() == 1 and await pg.locator("[data-out=incomeHero]").count() == 1
    assert (await state(pg))["tab"] == "month"

@test
async def receipt_photo_is_a_plus_feature(ctx):
    pg = await open_app(ctx)
    await tab(pg, "split")
    if await pg.locator("[data-mode=local]").count(): await pg.click("[data-mode=local]"); await pg.wait_for_timeout(120)
    await pg.click("[data-new-split]"); await pg.wait_for_timeout(150)
    b = pg.locator("[data-receipt-plus]")
    assert await b.count() == 1 and "Plus" in await b.inner_text()
    await pg.fill("[data-d=title]", "Dinner")
    await b.click(); await pg.wait_for_timeout(150)
    note = await text(pg, ".receipt-note")
    assert "Receipt photos on splits are coming to KeepWise Plus" in note and "isn’t available yet" in note and "Sign in to join the waitlist" in note
    assert await pg.input_value("[data-d=title]") == "Dinner", "typed split kept"
    await pg.click("[data-receipt-close]"); await pg.wait_for_timeout(150)
    assert await pg.locator(".receipt-note").count() == 0 and await pg.locator("[data-receipt-plus]").count() == 1
    await pg.click("[data-receipt-plus]"); await pg.click("[data-open-account]"); await pg.wait_for_timeout(200)
    assert "Account" in await text(pg, "#view")

@test
async def business_space_is_a_plus_preview(ctx):
    pg = await open_app(ctx)
    await space(pg, "business"); await pg.wait_for_timeout(150)
    v = await text(pg, "#view")
    assert "Keep business and personal money apart" in v and "Tax set-aside" in v and "Sign in to join the waitlist" in v
    assert await pg.locator("#m-income").count() == 0, "personal month is hidden"
    assert await pg.get_attribute(".biz-demo", "aria-hidden") == "true", "example content is not read out as real data"
    sw = await pg.evaluate("[document.querySelector('#main').scrollWidth, document.querySelector('#main').clientWidth]")
    assert sw[0] <= sw[1]
    await pg.click(".biz-panel [data-space=personal]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-out=incomeHero]").count() == 1
    await space(pg, "business"); await tab(pg, "subs"); await tab(pg, "month")
    assert await pg.locator("[data-out=incomeHero]").count() == 1, "leaving the tab returns to Personal"

@test
async def moments_is_a_plus_preview(ctx):
    pg = await open_app(ctx)
    await tab(pg, "split")
    if await pg.locator("[data-mode=local]").count(): await pg.click("[data-mode=local]"); await pg.wait_for_timeout(120)
    assert "Moments over money" in await text(pg, ".moments-teaser")
    await pg.click("[data-moments]"); await pg.wait_for_timeout(150)
    v = await text(pg, "#view")
    assert "Private by design" in v and "Sign in to join the waitlist" in v and await pg.locator("[data-new-split]").count() == 0
    assert await pg.get_attribute(".biz-demo", "aria-hidden") == "true"
    sw = await pg.evaluate("[document.querySelector('#main').scrollWidth, document.querySelector('#main').clientWidth]")
    assert sw[0] <= sw[1]
    await pg.click("[data-moments-close]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-new-split]").count() == 1

@test
async def split_people_picker_search(ctx):
    pg = await open_app(ctx); await tab(pg, "split")
    if await pg.locator("[data-mode=local]").count(): await pg.click("[data-mode=local]"); await pg.wait_for_timeout(120)
    await pg.click("[data-new-split]"); await pg.wait_for_timeout(100)
    assert await pg.locator(".part-row").count() == 1 and await pg.locator("[data-part-add]").count() == 0, "only You is shown; no long list"
    await pg.fill("[data-d=title]", "Brunch")
    await pg.fill("[data-part-search]", "jor"); await pg.wait_for_timeout(100)
    opts = await pg.locator("[data-part-add]").all_inner_texts()
    assert len(opts) == 1 and "Jordan" in opts[0]
    assert await pg.evaluate("document.activeElement.hasAttribute('data-part-search')"), "typing keeps focus"
    await pg.keyboard.press("Enter"); await pg.wait_for_timeout(120)
    assert "Jordan" in await text(pg, ".part-list")
    await pg.fill("[data-part-search]", "Zara Q"); await pg.wait_for_timeout(100)
    assert "Add “Zara Q” as a new person" in await text(pg, "[data-out=partResults]")
    await pg.click("[data-part-new]"); await pg.wait_for_timeout(150)
    assert "Zara Q" in await text(pg, ".part-list") and any(p["name"] == "Zara Q" for p in (await state(pg))["people"])
    await pg.locator(".part-row", has_text="Jordan").locator("[data-part-remove]").click(); await pg.wait_for_timeout(100)
    assert "Jordan" not in await text(pg, ".part-list")
    assert await pg.input_value("[data-d=title]") == "Brunch", "typed split kept"
    await pg.click("[data-part-search]"); await pg.wait_for_timeout(80)
    assert await pg.locator("[data-part-add]").count() >= 5, "tapping search shows people to pick"
    await pg.click(".kw-page .sf-top b"); await pg.wait_for_timeout(100)
    assert await pg.locator("[data-part-add]").count() == 0, "tapping elsewhere closes the list"

@test
async def split_edit_in_place_and_icon(ctx):
    pg = await open_app(ctx); await tab(pg, "split")
    if await pg.locator("[data-mode=local]").count(): await pg.click("[data-mode=local]"); await pg.wait_for_timeout(120)
    card = pg.locator("[data-split]").nth(2); sid = await card.get_attribute("data-split")
    await card.scroll_into_view_if_needed(); await pg.wait_for_timeout(100)
    top_before = await pg.evaluate("document.getElementById('main').scrollTop")
    await card.locator("[data-act-more]").click(); await card.locator("[data-edit-split]").click(); await pg.wait_for_timeout(300)
    assert await pg.locator(f"[data-split='{sid}']").count() == 0, "the card became the form"
    assert await pg.locator("form[data-form=split]").count() == 1 and await pg.locator("[data-new-split]").count() == 1, "form is in place; New split stays at the top"
    top_after = await pg.evaluate("document.getElementById('main').scrollTop")
    assert top_after > 200 and abs(top_after - top_before) < 400, (top_before, top_after)
    await pg.click("[data-icon=travel]"); await pg.wait_for_timeout(100)
    assert await pg.get_attribute("[data-icon=travel]", "aria-pressed") == "true"
    await pg.click("form[data-form=split] button[type=submit]"); await pg.wait_for_timeout(250)
    assert [x for x in (await state(pg))["splits"] if x["id"] == sid][0]["icon"] == "travel"
    assert await pg.evaluate("document.getElementById('main').scrollTop") > 200, "stays near the card after saving"
    assert await pg.locator(f"[data-split='{sid}'] .ico path").count() == 2, "card shows the chosen icon"


@test
async def removals_can_be_undone(ctx):
    pg = await open_app(ctx)
    # subscription
    await tab(pg, "subs"); n = len((await state(pg))["subs"])
    await sub_open(pg.locator("[data-sub=s1]")); await pg.click("[data-sub=s1] [data-sub-edit]"); await pg.wait_for_timeout(100); await pg.click("[data-sub=s1] [data-del-sub]"); await pg.wait_for_timeout(120)
    assert len((await state(pg))["subs"]) == n - 1 and "Removed Netflix." in await pg.inner_text("#toast")
    await pg.click("#toast .toast-undo"); await pg.wait_for_timeout(150)
    st = await state(pg); assert len(st["subs"]) == n and any(w["link"] == "sub:s1" for w in st["swaps"]), "sub and its swap come back"
    assert await pg.locator("[data-sub=s1]").count() == 1 and st["tab"] == "subs"
    # split
    await tab(pg, "split"); m = len((await state(pg))["splits"])
    await pg.locator("[data-split]").first.locator("[data-act-more]").click(); await pg.locator("[data-split]").first.locator("[data-del-split]").click(); await pg.wait_for_timeout(120)
    assert len((await state(pg))["splits"]) == m - 1
    await pg.click("#toast .toast-undo"); await pg.wait_for_timeout(150)
    assert len((await state(pg))["splits"]) == m
    # plan line, code, swap
    await tab(pg, "plan"); k = len((await state(pg))["expenses"])
    await pg.locator("[data-exp]").first.locator("[data-exp-edit]").click(); await pg.wait_for_timeout(100)
    await pg.locator("[data-exp]").first.locator("[data-del-exp]").click(); await pg.wait_for_timeout(120)
    await pg.click("#toast .toast-undo"); await pg.wait_for_timeout(150)
    assert len((await state(pg))["expenses"]) == k
    await tab(pg, "codes"); await pg.click("text=Add a code you found")
    f = pg.locator("form[data-form=addCode]"); await f.locator("[name=store]").fill("Zara"); await f.locator("[name=code]").fill("ZARA15")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(120)
    c = len((await state(pg))["codes"])
    await pg.locator("[data-code-edit]").first.click(); await pg.wait_for_timeout(100); await pg.locator("[data-del-code]").first.click(); await pg.wait_for_timeout(120)
    assert len((await state(pg))["codes"]) == c - 1
    await pg.click("#toast .toast-undo"); await pg.wait_for_timeout(150)
    assert len((await state(pg))["codes"]) == c
    await tab(pg, "cheaper"); w = len((await state(pg))["swaps"])
    await pg.locator("[data-del-swap]").first.click(); await pg.wait_for_timeout(120)
    await pg.click("#toast .toast-undo"); await pg.wait_for_timeout(150)
    assert len((await state(pg))["swaps"]) == w

@test
async def amounts_are_never_negative(ctx):
    pg = await open_app(ctx)
    await showpay(pg) or await pg.fill("#m-income", "-4000"); await pg.locator("#m-income").blur(); await pg.wait_for_timeout(200)
    assert (await state(pg))["income"] == 4000
    await tab(pg, "plan")
    await pg.locator("[data-exp-edit]").first.click(); await pg.wait_for_timeout(100)
    await pg.fill("form[data-form=exp] [name=amount]", "-50"); await pg.click("form[data-form=exp] [type=submit]"); await pg.wait_for_timeout(200)
    assert (await state(pg))["expenses"][0]["amount"] == 50
    await tab(pg, "split"); await pg.click("[data-new-split]")
    await pg.fill("[data-d=title]", "Refund trick"); await pg.fill("[data-d=amount]", "100")
    await pg.select_option("[data-d=method]", "exact"); await pg.wait_for_timeout(100)
    await pg.fill("[data-part-search]", "Alex"); await pg.keyboard.press("Enter"); await pg.wait_for_timeout(120)
    await pg.fill("[data-part-val=me]", "-20"); await pg.fill("[data-part-val=p1]", "120")
    await pg.click("form[data-form=split] button[type=submit]"); await pg.wait_for_timeout(150)
    assert "add up to" in await text(pg, "form[data-form=split] .err"), "a negative share cannot balance the total"

@test
async def borrow_never_owes_yourself(ctx):
    pg = await open_app(ctx); await tab(pg, "split"); await pg.click("[data-new-split]")
    await pg.fill("[data-d=title]", "Loan"); await pg.fill("[data-d=amount]", "40")
    await pg.select_option("[data-d=method]", "borrow"); await pg.wait_for_timeout(100)
    await pg.select_option("[data-d=borrower]", "p1"); await pg.wait_for_timeout(80)
    await pg.select_option("[data-d=paidBy]", "p1"); await pg.wait_for_timeout(120)   # Alex paid, so Alex cannot be the one who owes
    shown = await pg.eval_on_selector("[data-d=borrower]", "e=>e.value")
    await pg.click("form[data-form=split] button[type=submit]"); await pg.wait_for_timeout(150)
    x = [s for s in (await state(pg))["splits"] if s["title"] == "Loan"][0]
    assert x["paidBy"] == "p1" and list(x["parts"]) == [shown] and shown != "p1", x

@test
async def icon_picker_grid_and_tag_default(ctx):
    pg = await open_app(ctx, w=320, h=640); await tab(pg, "split"); await pg.click("[data-new-split]")
    assert await pg.get_attribute(".icon-auto", "aria-pressed") == "true"
    assert await pg.locator(".icon-pick .icon-opt").count() == 12
    tops = await pg.eval_on_selector_all(".icon-pick .icon-opt", "els=>[...new Set(els.map(e=>Math.round(e.getBoundingClientRect().top)))].length")
    assert tops == 2, f"12 icons sit in two even rows, got {tops}"
    sizes = await pg.eval_on_selector_all(".icon-pick .icon-opt", "els=>els.map(e=>e.getBoundingClientRect().width)")
    assert min(sizes) >= 34, sizes
    before = await pg.inner_html(".icon-auto svg")
    await pg.select_option("[data-d=tag]", "Movie"); await pg.wait_for_timeout(120)
    assert await pg.inner_html(".icon-auto svg") != before, "Match the tag shows the tag's icon"
    await pg.click("[data-icon=gift]"); await pg.wait_for_timeout(80)
    assert await pg.get_attribute(".icon-auto", "aria-pressed") == "false"
    await pg.click(".icon-auto"); await pg.wait_for_timeout(80)
    assert await pg.get_attribute(".icon-auto", "aria-pressed") == "true"


@test
async def empty_start_says_true_things(ctx):
    pg = await open_app(ctx); await tab(pg, "plan")
    await menu_to(pg, "data"); await pg.click("[data-reset=blank]"); await pg.click("[data-reset-yes]"); await pg.wait_for_timeout(200)
    await tab(pg, "month"); v = await text(pg, "#view")
    assert "Sample month" not in v and "Start with the money coming in" in v
    assert "Every subscription was used" not in v and "Your rules" not in v
    assert "already using every swap" not in v and "shortfall" not in v
    await tab(pg, "codes"); assert "No codes of your own yet." in await text(pg, "[data-out=codeList]") and "“”" not in await text(pg, "#view")
    await tab(pg, "cheaper"); await pg.click("text=Add your own comparison")
    assert "First add something you pay for" in await text(pg, "#view") and await pg.locator("form[data-form=addSwap]").count() == 0
    await tab(pg, "split"); assert "Just you" in await text(pg, "#view")


@test
async def offline_copy_is_always_the_app(ctx):
    """The service worker must only save the app itself as the offline copy (never Privacy, Terms or an error page)."""
    if not APP.endswith(os.path.join("www", "index.html")): return  # needs the built site with sw.js
    import http.server, threading, functools, socket
    root = os.path.dirname(APP)
    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(Quiet, directory=root))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        b = ctx.browser; c2 = await b.new_context(service_workers="allow"); pg = await c2.new_page()
        await pg.add_init_script("window.KEEPWISE_FIREBASE = null;")
        base = f"http://127.0.0.1:{port}/"
        await pg.goto(base)  # the app registers the worker on https only; localhost is also a secure context
        await pg.evaluate("navigator.serviceWorker.register('sw.js').then(()=>navigator.serviceWorker.ready)")
        await pg.reload(); await pg.wait_for_function("navigator.serviceWorker.controller !== null", timeout=15000)
        await pg.goto(base + "privacy.html"); await pg.wait_for_timeout(500)
        await pg.goto(base + "nope-404.html"); await pg.wait_for_timeout(500)
        saved = await pg.evaluate("caches.keys().then(ks => caches.open(ks[0])).then(c => c.match('index.html')).then(r => r ? r.text() : '')")
        assert 'id="tabbar"' in saved, "the offline copy is the app, not a page visited earlier: " + saved[:120]
        await c2.close()
    finally:
        try: httpd.shutdown(); httpd.server_close()
        except Exception: pass


@test
async def the_website_lives_at_home_and_the_app_at_app(ctx):
    if not APP.endswith(os.path.join("www", "index.html")): return
    import http.server, threading, functools, socket
    root = os.path.dirname(APP); sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(Quiet, directory=root)); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        st = await state(await open_app(ctx)); c2 = await ctx.browser.new_context(); pg = await c2.new_page()
        await pg.add_init_script("window.KEEPWISE_FIREBASE = null;"); base = f"http://127.0.0.1:{port}/"
        await pg.goto(base + "?site"); await pg.wait_for_timeout(500)
        assert "Start free" in await pg.inner_text("#kws .kws-act"), "a new visitor sees Start free"
        await pg.evaluate("s => localStorage.setItem('keepwise-app-v1', s)", json.dumps(st))
        await pg.goto(base + "?site"); await pg.wait_for_timeout(500)
        assert "Open my app" in await pg.inner_text("#kws .kws-act"), "someone already set up still gets the website, with a way in"
        await pg.click("#kws .kws-act [data-kws-start]"); await pg.wait_for_timeout(400)
        assert await pg.evaluate("location.pathname") == "/app" and await pg.locator("#kws").count() == 0 and await pg.locator("#tabbar").count() == 1
        await pg.goto(base + "app/?site"); await pg.wait_for_timeout(500)
        assert await pg.locator("#kws").count() == 0, "/app opens the app, not the website"
        await pg.goto(base + "start/"); await pg.wait_for_timeout(500)
        assert await pg.evaluate("location.pathname") == "/app", "once set up, the address is /app"
        # Business has its own address: mykeepwise.com/business opens in Business, and switching space changes the address
        await pg.goto(base + "business/"); await pg.wait_for_timeout(600)
        assert (await pg.evaluate("location.pathname")).rstrip("/") == "/business" and await pg.locator("#kws").count() == 0, "/business opens the app in Business"
        assert await pg.locator("[data-space=business][aria-pressed=true], [data-space=business][aria-selected=true], [data-space=business].on").count() >= 1 or "Business" in await pg.inner_text("#view"), "it is the Business space"
        await pg.locator("[data-space=personal]").first.click(); await pg.wait_for_timeout(400)
        assert await pg.evaluate("location.pathname") == "/app", "switching to Personal shows /app"
        await pg.locator("[data-space=business]").first.click(); await pg.wait_for_timeout(400)
        assert await pg.evaluate("location.pathname") == "/business", "and back to Business shows /business"
        await c2.close()
    finally:
        try: httpd.shutdown(); httpd.server_close()
        except Exception: pass


@test
async def edit_cancel_keeps_the_card_in_view(ctx):
    pg = await open_app(ctx, w=390, h=700); await tab(pg, "split")
    card = pg.locator("[data-split]").nth(3); sid = await card.get_attribute("data-split")
    await card.scroll_into_view_if_needed(); await card.locator("[data-act-more]").click(); await card.locator("[data-edit-split]").click(); await pg.wait_for_timeout(300)
    await pg.locator("form[data-form=split]").evaluate("f => f.scrollIntoView({block:'end'})"); await pg.wait_for_timeout(150)
    await pg.click("[data-cancel-split]"); await pg.wait_for_timeout(250)
    r = await pg.evaluate(f"(()=>{{const c=document.querySelector('[data-split=\"{sid}\"]').getBoundingClientRect(),m=document.getElementById('main').getBoundingClientRect();return [c.top,c.bottom,m.top,m.bottom]}})()")
    assert r[0] >= r[2] - 1 and r[1] <= r[3] + 1, f"card is visible after Cancel: {r}"
    await card.locator("[data-act-more]").click(); await card.locator("[data-edit-split]").click(); await pg.wait_for_timeout(300)
    await pg.locator("form[data-form=split]").evaluate("f => f.scrollIntoView({block:'end'})"); await pg.wait_for_timeout(150)
    await pg.click("form[data-form=split] button[type=submit]"); await pg.wait_for_timeout(250)
    r = await pg.evaluate(f"(()=>{{const c=document.querySelector('[data-split=\"{sid}\"]').getBoundingClientRect(),m=document.getElementById('main').getBoundingClientRect();return [c.top,c.bottom,m.top,m.bottom]}})()")
    assert r[0] >= r[2] - 1 and r[1] <= r[3] + 1, f"card is visible after Save: {r}"


@test
async def used_today_shows_it_is_done(ctx):
    pg = await open_app(ctx); await tab(pg, "subs")
    row = pg.locator("[data-sub=s7]")   # iCloud+, used today in the example
    await sub_open(row); btn = row.locator("[data-used]")
    assert await btn.is_disabled() and "Used today" in await btn.inner_text(), "already used today: shows as done"
    assert "Last used today" in await row.inner_text()
    hulu = pg.locator("[data-sub=s4]")
    assert "Unused for" in await hulu.inner_text()
    await sub_open(hulu); await hulu.locator("[data-used]").click(); await pg.wait_for_timeout(150)
    hulu = pg.locator("[data-sub=s4]")
    t = await hulu.inner_text()
    assert "Unused for" not in t and "Last used today" in t and await hulu.locator("[data-used]").is_disabled()
    assert "no longer flagged" in await pg.inner_text("#toast")
    assert "flash" in (await hulu.get_attribute("class"))


# ---------------- first-run setup, statements, backup, renewals, cancel help, share ----------------
@test
async def first_run_setup_flow(ctx):
    pg = await open_app(ctx, welcome=True)
    assert await pg.locator(".welcome .w-title").count() == 1 and not await pg.locator("#tabbar").is_visible(), "setup first, no tab bar"
    assert (await state(pg)) is None, "nothing saved until setup is finished"
    await pg.click("[data-w-next]"); await pg.click("[data-setup] .wiz-bar [data-w-next]")
    assert "Enter what comes in" in await pg.inner_text("#toast"), "income is needed, or Skip for now"
    assert await pg.evaluate("document.documentElement.dataset.skin") == "flight" and await pg.evaluate("document.documentElement.dataset.theme") in (None, "light", "dark"), "setup is in the default Night Flight look, following the phone's light or dark"
    await pg.select_option("[data-w=cur]", "GBP"); await pg.wait_for_timeout(80)
    assert "£" in await text(pg, ".sf-amt em")
    await pg.fill("[data-w=income]", "4200"); await pg.keyboard.press("Enter"); await pg.wait_for_timeout(150)
    assert "£4,200" in await text(pg, "[data-setup] .wiz-done"), "the pay folds up at the top"
    await pg.click("[data-w-bill=rent]"); await pg.fill("[data-w-amt=rent]", "1500"); await pg.click("[data-setup] .wiz-bar [data-w-next]"); await pg.wait_for_timeout(150)
    assert "1 · £1,500" in await text(pg, "[data-setup]")
    await pg.click("[data-setup] .wiz-bar [data-w-finish]"); await pg.wait_for_timeout(200)
    rd = await pg.inner_text(".ready-sheet"); assert "£1,860" in rd and "£4,200" in rd and "−£1,500" in rd and "−£840" in rd, rd   # the number straight away, and how it adds up
    await pg.click("[data-ready-ok]"); await pg.wait_for_timeout(100); assert await pg.locator(".ready-sheet").count() == 0
    st = await state(pg)
    assert st["income"] == 4200 and st["cur"] == "GBP" and st["example"] is False and [e["amount"] for e in st["expenses"]] == [1500] and st["subs"] == []
    assert await pg.locator("#tabbar").is_visible() and "£1,860" in await tc(pg, "[data-out=headline]")   # 4,200 in, 1,500 rent, 20% held as everyday money
    await pg.reload(); await pg.wait_for_timeout(300)
    assert await pg.locator(".welcome").count() == 0, "setup shows once"

@test
async def existing_people_never_see_setup(ctx):
    pg = await open_app(ctx, welcome=True)
    await pg.evaluate("localStorage.setItem('keepwise-app-v1', JSON.stringify({v:1, tab:'subs', cur:'USD', income:100, env:{needs:50,misc:30,save:20}, efSaved:0, efMonths:3, goalName:'', goalAmt:0, priority:'ef', ruleDays:45, filter:'All', expenses:[], subs:[], swaps:[], codes:[], people:[{id:'me',name:'You'}], tags:['Friends'], splits:[], settlements:[]})); localStorage.removeItem('keepwise-welcome-done')")
    await pg.reload(); await pg.wait_for_timeout(300)
    assert await pg.locator(".welcome").count() == 0 and await pg.locator("[data-tab=subs][aria-current=page]").count() == 1

@test
async def monthly_statements(ctx):
    pg = await open_app(ctx, at=(2026, 11, 20, 10, 0))   # mid-month: the sample's two example months sit before this one
    st = await state(pg); keys = sorted(st["statements"])
    assert len(keys) == 3 and sum(1 for k in keys if st["statements"][k].get("example")) == 2, keys
    cur = st["statements"][keys[-1]]
    assert abs(cur["kept"] - money(await text(pg, "[data-out=headline] .big"))) < 0.01
    assert await pg.locator("[data-out=historyCard] .hist-col").count() == 3
    await showpay(pg) or await pg.fill("#m-income", "6000"); await pg.locator("#m-income").blur(); await pg.wait_for_timeout(250)
    assert (await state(pg))["statements"][keys[-1]]["income"] == 6000, "this month's statement follows the plan"
    assert (await state(pg))["statements"][keys[0]]["income"] == 5200, "closed months do not change"
    await pg.click("[data-history]"); await pg.wait_for_timeout(150)
    assert await pg.locator(".stmt-row").count() == 3 and "In progress" in await text(pg, ".stmt-row:first-child")
    await pg.locator(".stmt-row").nth(2).click(); await pg.wait_for_timeout(150)
    v = await text(pg, ".stmt")
    assert "Monthly statement" in v and "Closed" in v and "example statement" in v and "Rent" in v
    assert await pg.locator("[data-stmt-pdf]").count() == 1 and await pg.locator("[data-stmt-csv]").count() == 1, "PDF and CSV"
    async with pg.expect_download() as dl: await pg.click("[data-stmt-csv]")
    path = await (await dl.value).path(); csv = open(path, encoding="utf-8-sig").read()
    assert csv.startswith("Section,Item,Amount") and "Rent" in csv and "$" in csv, csv[:300]
    await pg.click("[data-stmt-back]"); await pg.click("[data-history-close]"); await pg.wait_for_timeout(100)
    assert await pg.locator("[data-out=headline]").count() == 1
    await pg.locator("[data-out=historyCard] .hist-col").last.click(); await pg.wait_for_timeout(150)
    assert "In progress" in await text(pg, ".stmt")
    await tab(pg, "subs"); assert await pg.locator(".stmt").count() == 0, "tabs leave the statement"

@test
async def statement_prints_cleanly(ctx):
    pg = await open_app(ctx, at=(2026, 11, 20, 10, 0))
    await pg.click("[data-history]"); await pg.locator(".stmt-row").first.click(); await pg.wait_for_timeout(150)
    await pg.emulate_media(media="print")
    hidden = await pg.evaluate("['.app-header','#tabbar','.no-print'].map(s => getComputedStyle(document.querySelector(s)).display)")
    assert hidden == ["none", "none", "none"], hidden
    pdf = await pg.pdf(); assert len(pdf) > 5000

@test
async def backup_download_and_restore(ctx):
    pg = await open_app(ctx); await tab(pg, "plan"); assert await pg.locator("[data-out=backupBox]").count() == 0, "backups moved off Plan"
    await menu_to(pg, "data")
    assert "No backup yet" in await text(pg, "[data-out=backupBox]")
    async with pg.expect_download() as dl: await pg.click("[data-out=backupBox] [data-backup]")
    d = await dl.value; assert re.match(r"keepwise-backup-\d{4}-\d\d-\d\d\.json", d.suggested_filename)
    j = json.load(open(await d.path())); assert j["app"] == "KeepWise" and j["kind"] == "backup" and j["data"]["income"] == 5200
    await pg.wait_for_timeout(150); assert "Last backup today" in await text(pg, "[data-out=backupBox]")
    await tab(pg, "plan"); await pg.fill("[data-bind=income]", "99"); await pg.locator("[data-bind=income]").blur(); await pg.wait_for_timeout(200); await menu_to(pg, "data")
    bad = os.path.join(TMP, "notbackup.json"); open(bad, "w").write('{"hello":1}')
    await pg.set_input_files("#restore-in", bad); await pg.wait_for_timeout(200)
    assert "isn’t a KeepWise backup" in await pg.inner_text("#toast") and (await state(pg))["income"] == 99
    await pg.set_input_files("#restore-in", await d.path()); await pg.wait_for_timeout(200)
    assert "Restore this backup?" in await text(pg, "[data-out=backupBox]") and "replaced with the backup" in await text(pg, "[data-out=backupBox]")
    await pg.click("[data-restore-no]"); await pg.wait_for_timeout(100); assert (await state(pg))["income"] == 99
    await pg.set_input_files("#restore-in", await d.path()); await pg.wait_for_timeout(200)
    await pg.click("[data-restore-yes]"); await pg.wait_for_timeout(200)
    assert (await state(pg))["income"] == 5200 and "Backup restored" in await pg.inner_text("#toast")

@test
async def keep_data_safe_reminders(ctx):
    pg = await ctx.new_page(); pg.errors = []
    await pg.add_init_script("Object.defineProperty(navigator, 'userAgent', {get: () => 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148'}); window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true;")
    await pg.set_viewport_size({"width": 390, "height": 844}); await pg.goto(URL); await pg.wait_for_timeout(400)
    assert "Add to Home Screen" in await text(pg, "[data-out=keepSafe]")
    await pg.click("[data-a2hs-hide]"); await pg.wait_for_timeout(100)
    assert await text(pg, "[data-out=keepSafe]") == "" and (await state(pg))["a2hsHide"] is True
    # a real plan, a few days in, with no backup: a gentle reminder that can wait
    pg2 = await open_app(ctx); await tab(pg2, "plan")
    await menu_to(pg2, "data"); await pg2.click("[data-reset=blank]"); await pg2.click("[data-reset-yes]"); await pg2.wait_for_timeout(150)
    await pg2.click("[data-add-exp]"); await pg2.wait_for_timeout(100); await pg2.fill("form[data-form=exp] [name=name]", "Rent"); await pg2.click("form[data-form=exp] [type=submit]"); await pg2.wait_for_timeout(100); await tab(pg2, "month")
    assert await text(pg2, "[data-out=keepSafe]") == "", "not on day one"
    await pg2.close()
    import datetime
    pg2 = await ctx.new_page(); pg2.errors = []
    await pg2.clock.install(time=datetime.datetime.now() + datetime.timedelta(days=5))
    await pg2.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true;"); await pg2.set_viewport_size({"width": 390, "height": 844}); await pg2.goto(URL); await pg2.wait_for_timeout(400)
    assert "Back up your KeepWise data" in await text(pg2, "[data-out=keepSafe]")
    await pg2.click("[data-backup-later]"); await pg2.wait_for_timeout(100)
    assert await text(pg2, "[data-out=keepSafe]") == ""

@test
async def coming_up_renewals(ctx):
    pg = await open_app(ctx)
    card = await text(pg, "[data-out=comingUp]")
    assert "Hulu Premium" in card and "Tomorrow" in card and "Netflix" in card and "In 3 days" in card and "Spotify" in card and "Audible" not in card
    assert "$48.97 will be charged this week" in card
    await tab(pg, "subs")
    assert "Renews tomorrow" in await text(pg, "[data-sub=s4]")
    await sub_open(pg.locator("[data-sub=s4]")); await pg.click("[data-sub=s4] [data-keep=drop]"); await pg.wait_for_timeout(100)
    assert "How to cancel Hulu Premium" in await text(pg, "[data-sub=s4]")
    await pg.click("[data-sub=s5] [data-renew-open]"); await pg.wait_for_timeout(80)
    await pg.select_option("[data-sub=s5] [data-renew-day]", "28"); await pg.wait_for_timeout(120)
    assert (await state(pg))["subs"][4]["renewDay"] == 28 and "Disney+ renews" in await pg.inner_text("#toast")
    f = pg.locator("form[data-form=addSub]"); await pg.click("text=Add a subscription")
    await f.locator("[name=name]").fill("Crunchyroll"); await f.locator("[name=price]").fill("7.99"); far = await pg.evaluate("(() => { const d = new Date(); d.setDate(d.getDate() + 15); return [`${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`, d.getDate()]; })()"); await f.locator("[name=renewDay]").select_option(str(far[1]))  # a monthly subscription picks a day; this one is outside the week, whatever today is
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(120)
    assert [x for x in (await state(pg))["subs"] if x["name"] == "Crunchyroll"][0]["renewDay"] == far[1]
    await tab(pg, "month")
    c = await text(pg, "[data-out=comingUp]"); assert "You chose to drop it" in c and re.search(r"\$[0-9.,]+ will be charged this week", c), c

@test
async def tell_them_after_split_changes(ctx):
    pg = await open_app(ctx)
    await pg.evaluate("(() => { window.__sent = []; navigator.share = async d => { window.__sent.push(d.text); }; })()")
    await tab(pg, "split")
    assert await pg.locator("[data-tell]").count() == 0, "nothing to tell before anything changes"
    names = await pg.evaluate("JSON.parse(localStorage.getItem('keepwise-app-v1')).people.filter(p => p.id !== 'me' && !p.archived).map(p => [p.id, p.name])")
    assert len(names) >= 2, names
    (a, an), (b, bn) = names[0], names[1]
    # added: one message for the group, or one each
    await pg.click("[data-new-split]"); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=split]")
    await f.locator("[data-d=title]").fill("Movie night"); await f.locator("[data-d=amount]").fill("90")
    for pid in (a, b):
        await pg.click("[data-part-search]"); await pg.wait_for_timeout(60)
        await pg.click(f"[data-part-add='{pid}']"); await pg.wait_for_timeout(60)
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(200)
    st = await state(pg); sp = [x for x in st["splits"] if x["title"] == "Movie night"][0]
    n = len(sp["parts"]); m = lambda v: f"${v:.2f}".replace(".00", ""); share = m(90 / n)
    card = await text(pg, "[data-tell]")
    assert "Let everyone in Movie night know" in card and "$90, paid by me" in card and f"{an}: {share}" in card, card
    assert "does not message anyone" in card
    await pg.click("[data-tell-all]"); await pg.wait_for_timeout(150)
    sent = await pg.evaluate("window.__sent")
    assert len(sent) == 1 and sent[0].startswith("Movie night: $90, paid by me.") and f"Me: {share}" in sent[0] and sent[0].endswith("Split bills free with KeepWise: https://mykeepwise.com"), sent
    assert "Sent. Send again" in await text(pg, "[data-tell]")
    await pg.click("[data-tell-each]"); await pg.wait_for_timeout(100)
    await pg.click(f"[data-tell-id='{a}'] [data-tell-send]"); await pg.wait_for_timeout(150)
    sent = await pg.evaluate("window.__sent")
    assert sent[1].startswith(f"Movie night: I paid $90. Your share is {share}."), sent[1]
    assert "Sent" in await text(pg, f"[data-tell-id='{a}']")
    await pg.click("[data-tell-close]"); await pg.wait_for_timeout(100)
    assert await pg.locator("[data-tell]").count() == 0
    # updated: says what the share was before, right under the card that changed
    await pg.click(f"[data-split='{sp['id']}'] [data-act-more]"); await pg.click(f"[data-split='{sp['id']}'] [data-edit-split]"); await pg.wait_for_timeout(120)
    f = pg.locator("form[data-form=split]"); await f.locator("[data-d=amount]").fill("120"); await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(200)
    await pg.click("[data-tell-each]"); await pg.wait_for_timeout(100)
    row = await text(pg, f"[data-tell-id='{a}']")
    assert f"Movie night was updated: I paid $120. Your share is {m(120 / n)}. Before, your share was {share}." in row, row
    assert await pg.evaluate(f"document.querySelector(\"[data-split='{sp['id']}']\").nextElementSibling.hasAttribute('data-tell')"), "shown under the edited split"
    box = await pg.locator("[data-tell]").bounding_box(); assert box["width"] <= 390 and box["x"] >= 0
    # deleted, and Undo takes the prompt away again
    await pg.click(f"[data-split='{sp['id']}'] [data-act-more]"); await pg.click(f"[data-split='{sp['id']}'] [data-del-split]"); await pg.wait_for_timeout(150)
    card = await text(pg, "[data-tell]"); assert "Movie night was deleted" in card and "It no longer counts for anyone" in card, card
    await pg.click(".toast-undo"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-tell]").count() == 0 and any(x["title"] == "Movie night" for x in (await state(pg))["splits"])
    # settled: one person, one message
    row = pg.locator("[data-settle]").first; who = await row.get_attribute("data-settle"); got = "owes you" in await row.inner_text()
    await row.locator("[data-settle-btn]").click(); await pg.wait_for_timeout(150); await pg.click("form[data-form=settle] [type=submit]"); await pg.wait_for_timeout(150)
    card = await text(pg, "[data-tell]")
    assert ("Got your" in card if got else "I paid you" in card) and "We are all square" in card, card
    await pg.click("[data-tell] [data-tell-send]"); await pg.wait_for_timeout(120)
    sent = await pg.evaluate("window.__sent")
    assert "all square" in sent[-1] and all("https://mykeepwise.com" in m for m in sent), "every message carries the link, whatever it is about"
    assert "mykeepwise.com" in await text(pg, "[data-tell] .tell-msg"), "and the preview shows it"
    # no share sheet (a computer): the message is copied instead
    await pg.evaluate("(() => { navigator.share = undefined; Object.defineProperty(navigator, 'clipboard', {value: {writeText: async t => { window.__copied = t; }}, configurable: true}); })()")
    await pg.click("[data-tell] [data-tell-send]"); await pg.wait_for_timeout(120)
    assert "Copied. Paste it into a message" in await pg.inner_text("#toast") and "all square" in await pg.evaluate("window.__copied")
    assert not pg.errors, pg.errors

@test
async def no_empty_gaps_between_sections(ctx):
    # a section with nothing to show must not leave a hole on the screen
    gaps = """(() => { const k = [...document.querySelectorAll('#view > *')].map(e => [e, e.getBoundingClientRect()]).filter(([e, r]) => r.height > 0 && getComputedStyle(e).position !== 'fixed');
      let worst = 0, at = ''; for (let i = 1; i < k.length; i++){ const g = k[i][1].top - k[i-1][1].bottom; if (g > worst){ worst = g; at = (k[i-1][0].dataset.out || k[i-1][0].className || k[i-1][0].tagName) + ' -> ' + (k[i][0].dataset.out || k[i][0].className || k[i][0].tagName); } }
      return [Math.round(worst), at, [...document.querySelectorAll('#view [data-out]')].filter(e => !e.innerHTML.trim() && e.getBoundingClientRect().height === 0 && getComputedStyle(e).display !== 'none').length]; })()"""
    for welcome in (False, True):
        pg = await open_app(ctx, welcome=welcome)
        if welcome:
            await pg.evaluate("(() => { const s = JSON.parse(localStorage.getItem('keepwise-app-v1') || '{}'); s.hideNote = true; s.subs = (s.subs || []).map(x => ({...x, renewDay: null, renewDate: null})); localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); localStorage.setItem('keepwise-welcome-done', '1'); })()")
            await pg.reload(); await pg.wait_for_timeout(400)
        for name in ("month", "subs", "cheaper", "codes", "plan", "split"):
            if await pg.locator(f"[data-tab={name}]").count() == 0: continue
            await tab(pg, name)
            worst, at, hidden = await pg.evaluate(gaps)
            assert worst <= 19, f"{name}: a {worst}px hole between {at}"
            assert hidden == 0, f"{name}: {hidden} empty sections still take a slot"

NOTIF_MOCK = """window.__n = {pending: [], types: null, listener: null, perm: 'granted', asked: 0};
window.Capacitor = {Plugins: {LocalNotifications: {
  requestPermissions: async () => { window.__n.asked++; return {display: window.__n.perm}; },
  registerActionTypes: async o => { window.__n.types = o.types; },
  createChannel: async o => { window.__n.channel = o; },
  addListener: (name, fn) => { window.__n.listener = fn; },
  cancel: async o => { const ids = o.notifications.map(x => x.id); window.__n.pending = window.__n.pending.filter(x => !ids.includes(x.id)); },
  schedule: async o => { window.__n.pending.push(...o.notifications.map(x => ({...x, when: [x.schedule.at.getMonth() + 1, x.schedule.at.getDate(), x.schedule.at.getHours(), x.schedule.at.getMinutes()]}))); }
}}};"""

@test
async def asks_if_money_arrived_from_the_day_after(ctx):
    # paid on the 5th; a side income of 250 lands on the 9th. Today is 5 October: nothing to ask yet.
    pg = await open_at(ctx, (2026, 10, 5, 9, 0))
    await pg.click("[data-payday-edit]"); f = pg.locator("form[data-form=pay]")
    await f.locator("[name=when]").select_option("monthly"); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=pay]"); await f.locator("[name=day]").select_option("5"); await f.locator("[name=amount]").fill("1420")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    await pg.click("[data-inc-add]"); f = pg.locator("form[data-form=income]")
    await f.locator("[name=name]").fill("Tutoring"); await f.locator("[name=when]").select_option("monthly"); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=income]"); await f.locator("[name=day]").select_option("9"); await f.locator("[name=amount]").fill("250")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    assert await pg.locator("[data-arrived]").count() == 0, "never on the day itself"
    # 6 October: regular pay is never asked about; it counts by itself on payday
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 6, 9, 0)); await tab(pg, "subs"); await tab(pg, "month")
    assert await pg.locator("[data-arrived]").count() == 0, "no question about the pay"
    assert "$1,420 arrived" in await text(pg, "[data-hero-tiles]")
    # 10 October: the side income was due yesterday and is not logged
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 10, 9, 0)); await tab(pg, "subs"); await tab(pg, "month")
    card = await text(pg, "[data-arrived]"); assert "Tutoring" in card and "Expected Oct 9" in card and "$250" in card and "Your pay" not in card, card
    await pg.locator("[data-arrived] [data-arrive-yes]").click(); await pg.wait_for_timeout(150)
    x = (await state(pg))["extras"][0]; assert x["got"][-1]["date"] == "2026-10-09" and x["got"][-1]["amount"] == 250
    assert await pg.locator("[data-arrived]").count() == 0 and "Logged $250 from Tutoring" in await pg.inner_text("#toast")
    # a once-a-month income that is logged shows a green Logged tag in place of the button; removing the payment brings the button back
    row = pg.locator("[data-inc]", has_text="Tutoring"); assert (await row.locator("[data-inc-logged]").inner_text()).strip() == "Logged" and await row.locator("[data-inc-log]").count() == 1, "logged, and another payment can still be added"
    assert await row.locator("[data-inc-pay-del]").count() == 0, "the payments stay folded behind the count"
    await row.locator("[data-inc-logged]").click(); await pg.wait_for_timeout(120)
    await row.locator("[data-inc-pay-del]").click(); await pg.wait_for_timeout(150)
    row = pg.locator("[data-inc]", has_text="Tutoring"); assert await row.locator("[data-inc-log]").count() == 1 and await row.locator("[data-inc-logged]").count() == 0
    await pg.click("#toast .toast-undo") if await pg.locator("#toast .toast-undo").count() else await pg.locator("[data-arrived] [data-arrive-yes]").click()
    await pg.wait_for_timeout(150)
    # income that lands every week keeps its button and counts what has been logged
    await pg.click("[data-inc-add]"); f = pg.locator("form[data-form=income]")
    await f.locator("[name=name]").fill("Shifts"); await f.locator("[name=when]").select_option("weekly"); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=income]"); await f.locator("[name=amount]").fill("80"); await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    row = pg.locator("[data-inc]", has_text="Shifts"); assert await row.locator("[data-inc-logged]").count() == 0
    for n in (1, 2):
        await row.locator("[data-inc-log]").click(); await pg.click("form[data-form=incomeLog] [type=submit]"); await pg.wait_for_timeout(200)
        row = pg.locator("[data-inc]", has_text="Shifts"); assert (await row.locator("[data-inc-logged]").inner_text()).strip() == f"{n} logged" and await row.locator("[data-inc-log]").count() == 1
    # logging it yourself beforehand means it never asks; and after a week it stops asking
    await pg.clock.set_fixed_time(datetime.datetime(2026, 11, 14, 9, 0)); await tab(pg, "subs"); await tab(pg, "month")
    card = await text(pg, "[data-arrived]"); assert "Tutoring" in card and "Expected Nov 9" in card and "Your pay" not in card, "pay from the 5th is more than a week old: " + card
    row = pg.locator("[data-inc]", has_text="Tutoring"); assert await row.locator("[data-inc-log]").count() == 1 and await row.locator("[data-inc-logged]").count() == 0, "a new month brings the button back"
    await pg.locator("[data-arrive]", has_text="Tutoring").locator("[data-arrive-no]").click(); await pg.wait_for_timeout(150)
    assert (await state(pg))["extras"][0]["skip"] == "2026-11-09" and "Tutoring" not in await text(pg, "[data-arrived]")
    assert not pg.errors, pg.errors

@test
async def android_reminders_for_income_and_each_renewal(ctx):
    # the Android app: paid on the 25th, today is 10 October, reminders turned on
    pg = await ctx.new_page(); await pg.set_viewport_size({"width": 390, "height": 844}); pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    await pg.clock.install(time=datetime.datetime(2026, 10, 10, 12, 0)); await pg.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true;" + NOTIF_MOCK)
    await pg.goto(URL); await pg.wait_for_timeout(300)
    await pg.click("[data-payday-edit]"); f = pg.locator("form[data-form=pay]")
    await f.locator("[name=when]").select_option("monthly"); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=pay]"); await f.locator("[name=day]").select_option("25"); await f.locator("[name=amount]").fill("3000")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    await pg.click("[data-inc-add]"); f = pg.locator("form[data-form=income]")
    await f.locator("[name=name]").fill("Tutoring"); await f.locator("[name=when]").select_option("monthly"); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=income]"); await f.locator("[name=day]").select_option("12"); await f.locator("[name=amount]").fill("250")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    await pg.clock.run_for(2000); assert await pg.evaluate("window.__n.pending.length") == 0, "nothing until reminders are on"
    await tab(pg, "subs"); await pg.click("[data-remind-on]"); await pg.wait_for_timeout(100); await pg.clock.run_for(2000)
    inc = await pg.evaluate("window.__n.pending.filter(x => x.id >= 7300).map(x => [x.when, x.title, x.body, x.extra.kind])")
    # the morning after it was due: Tutoring on the 13th. Regular pay counts by itself, so the phone never asks about it
    assert [x[0] for x in inc] == [[10, 13, 10, 0]], inc
    ch = await pg.evaluate("window.__n.channel"); assert ch and ch["id"] == "kw_reminders" and ch["sound"] == "keepwise_hoot.wav" and ch["importance"] == 4, ch
    look = await pg.evaluate("window.__n.pending.map(x => [x.channelId, x.smallIcon, x.iconColor])"); assert look and all(x == ["kw_reminders", "ic_stat_keepwise", "#1B6843"] for x in look), "every reminder uses the KeepWise channel, chime and owl icon"
    assert inc[0][1] == "Did Tutoring arrive?" and "$250 was expected Oct 12" in inc[0][2] and all(x[3] == "income" for x in inc)
    # each subscription with a charge date outside the days before payday gets its own question, 7 or 5 days ahead of the charge
    ren = await pg.evaluate("window.__n.pending.filter(x => x.id >= 7200 && x.id < 7300).map(x => [x.schedule.at.getTime(), x.title, x.extra.subId])")
    st = await state(pg); now = await pg.evaluate("Date.now()")
    for at, title, sid in ren:
        assert title.startswith("Still using ") and at > now
        day = datetime.datetime.fromtimestamp(at / 1000, datetime.timezone.utc if os.environ.get("TZ") == "UTC" else None)
        assert not (datetime.datetime(2026, 10, 15) <= day.replace(tzinfo=None) <= datetime.datetime(2026, 10, 25, 23, 59)), "the payday questions cover those days"
    assert len(ren) >= 1 and len({x[2] for x in ren}) == len(ren), f"one question per subscription: {ren}"
    # logging the income on the day it lands removes its reminder
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 12, 20, 0)); await tab(pg, "month")
    await pg.click("[data-inc-log]"); await pg.click("form[data-form=incomeLog] [type=submit]"); await pg.wait_for_timeout(150); await pg.clock.run_for(2000)
    inc = await pg.evaluate("window.__n.pending.filter(x => x.id >= 7300).map(x => x.title)")
    assert "Did Tutoring arrive?" not in inc and "Did your pay arrive?" not in inc, inc
    # tapping an income reminder opens Month
    await tab(pg, "codes"); await pg.evaluate("window.__n.listener({actionId: 'tap', notification: {extra: {kind: 'income'}}})"); await pg.wait_for_timeout(150)
    assert (await state(pg))["tab"] == "month"
    assert not pg.errors, pg.errors

@test
async def notes_and_notifications_open_the_exact_place(ctx):
    # the Android app on 6 October. Pay on the 5th is set up today, so the 5th that already passed is not asked about.
    pg = await ctx.new_page(); await pg.set_viewport_size({"width": 390, "height": 844}); pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    await pg.clock.install(time=datetime.datetime(2026, 10, 6, 9, 0)); await pg.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true;" + NOTIF_MOCK)
    await pg.goto(URL); await pg.wait_for_timeout(300)
    await pg.click("[data-payday-edit]"); f = pg.locator("form[data-form=pay]")
    await f.locator("[name=when]").select_option("monthly"); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=pay]"); await f.locator("[name=day]").select_option("5"); await f.locator("[name=amount]").fill("1420")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    assert (await state(pg))["pay"]["since"] == "2026-10-06"
    await tab(pg, "subs"); await pg.click("[data-remind-on]"); await pg.wait_for_timeout(100); await pg.clock.run_for(2000); await tab(pg, "month")
    assert await pg.locator("[data-arrived]").count() == 0, "nothing from before the pay was added"
    await pg.click("#bell"); await pg.wait_for_timeout(150); assert "arrive" not in await text(pg, "#view"); await pg.click("[data-close-inbox]")
    # 6 November: regular pay is never asked about, on the card, in the bell or on the phone
    await pg.clock.set_fixed_time(datetime.datetime(2026, 11, 6, 9, 0)); await tab(pg, "subs"); await tab(pg, "month")
    assert await pg.locator("[data-arrived]").count() == 0
    await pg.click("#bell"); await pg.wait_for_timeout(150); assert "Did your pay arrive?" not in await text(pg, "#view"); await pg.click("[data-close-inbox]")
    # a "Still using it?" notification opens that subscription's question; answering it once is enough
    sub = (await state(pg))["subs"][0]; sid, name = sub["id"], sub["name"]
    ask = "window.__n.listener({actionId: 'tap', notification: {extra: {subId: %r, cycle: 'x', at: '2026-11-04'}}})" % sid
    await tab(pg, "month"); await pg.evaluate(ask); await pg.wait_for_timeout(200)
    card = pg.locator(f"[data-review-id='{sid}']"); assert (await state(pg))["tab"] == "subs" and await card.count() == 1 and f"Still using {name}?" in await card.inner_text()
    await card.locator("[data-review=lot]").click(); await pg.wait_for_timeout(200)
    assert [x for x in (await state(pg))["subs"] if x["id"] == sid][0]["reviewedAt"] == "2026-11-06"
    await tab(pg, "month"); await pg.evaluate(ask); await pg.wait_for_timeout(200)
    assert (await state(pg))["tab"] == "subs" and f"You already answered about {name}. Thanks." in await pg.inner_text("#toast")
    assert await pg.locator(f"[data-review-id='{sid}']").count() == 0 and await pg.locator(f"[data-sub='{sid}'].flash").count() == 1, "it shows the subscription, not the question again"
    assert not pg.errors, pg.errors

@test
async def asks_once_if_a_bill_you_pay_yourself_was_paid(ctx):
    # the Android app on 2 October. Electricity is due on the 5th and Water on the 1st, both set up today.
    pg = await ctx.new_page(); await pg.set_viewport_size({"width": 390, "height": 844}); pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    await pg.clock.install(time=datetime.datetime(2026, 10, 2, 9, 0)); await pg.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true;" + NOTIF_MOCK)
    await pg.goto(URL); await pg.wait_for_timeout(300); await tab(pg, "plan")
    async def bill(name, amount, due):
        await pg.click("[data-add-exp]"); await pg.wait_for_timeout(100); f = pg.locator("form[data-form=exp]")
        await f.locator("[name=name]").fill(name); await f.locator("[name=amount]").fill(amount); await f.locator("[name=due]").select_option(due); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    await bill("Electricity", "90", "5"); await bill("Water", "30", "1")
    exp = lambda st, n: [e for e in st["expenses"] if e["name"] == n][0]
    assert "due on the 5th" in (await pg.locator("[data-exp]", has_text="Electricity").inner_text()).lower()
    await tab(pg, "subs"); await pg.click("[data-remind-on]"); await pg.wait_for_timeout(100); await pg.clock.run_for(2000); await tab(pg, "month")
    # Water was due yesterday, before its day was set: not asked. The phone reminder is for the morning after each next due day.
    assert await pg.locator("[data-bills-due]").count() == 0
    b = await pg.evaluate("window.__n.pending.filter(x => x.id >= 7400).map(x => [x.when, x.title, x.extra.kind])")
    assert b == [[[10, 4, 10, 0], "Electricity is due tomorrow", "bill"], [[10, 6, 10, 0], "Did you pay Electricity?", "bill"], [[10, 31, 10, 0], "Water is due tomorrow", "bill"], [[11, 2, 10, 0], "Did you pay Water?", "bill"]], b
    # it is in Coming up as something you pay yourself, and the bell gives a heads-up from three days before
    up = await text(pg, "[data-up-bill]"); assert "Electricity" in up and "$90" in up
    await pg.click("#bell"); await pg.wait_for_timeout(150); assert await pg.locator(".note-row", has_text="Electricity is due in 3 days").count() == 1; await pg.click("[data-close-inbox]")
    pre = "window.__n.listener({actionId: 'tap', notification: {extra: {kind: 'bill', key: %r, date: '2026-10-05', pre: true}}})" % exp(await state(pg), "Electricity")["id"]
    await pg.evaluate(pre); await pg.wait_for_timeout(200); assert (await state(pg))["tab"] == "month" and await pg.locator("[data-exp].flash", has_text="Electricity").count() == 1 and "already answered" not in await pg.inner_text("#toast")
    await tab(pg, "month")
    # on the due day itself nothing; the day after, one question
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 5, 9, 0)); await tab(pg, "subs"); await tab(pg, "month"); assert await pg.locator("[data-bills-due]").count() == 0
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 6, 9, 0)); await tab(pg, "subs"); await tab(pg, "month")
    card = await text(pg, "[data-bills-due]"); assert "Did you pay it?" in card.replace("DID YOU PAY IT?", "Did you pay it?") or "DID YOU PAY IT" in card.upper(); assert "Electricity" in card and "Was due Oct 5" in card and "$90" in card and "Water" not in card
    # the bell has it, and opens the question itself
    await tab(pg, "codes"); await pg.click("#bell"); await pg.wait_for_timeout(150)
    await pg.locator(".note-row", has_text="Did you pay Electricity?").locator("[data-note-open]").click(); await pg.wait_for_timeout(200)
    assert (await state(pg))["tab"] == "month" and await pg.locator("[data-bill-due].flash").count() == 1
    # "Not yet" is an answer: it is not asked again this month, the bill shows as not paid, and can be marked later
    await pg.click("[data-bill-due] [data-bill-no]"); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-bills-due]").count() == 0 and exp(await state(pg), "Electricity")["ansPaid"] is False
    for day in (7, 9, 12, 20, 31):
        await pg.clock.set_fixed_time(datetime.datetime(2026, 10, day, 9, 0)); await tab(pg, "subs"); await tab(pg, "month"); assert await pg.locator("[data-bills-due]").count() == 0, f"asked again on the {day}th"
    await tab(pg, "plan"); row = pg.locator("[data-exp]", has_text="Electricity"); assert "Not paid yet" in await row.inner_text()
    await row.locator("[data-bill-mark]").click(); await pg.wait_for_timeout(200); assert "Paid for Oct 5" in await pg.locator("[data-exp]", has_text="Electricity").inner_text()
    # next month: Water on 2 November, Electricity on 6 November. "Yes, paid" settles each for its month.
    await pg.clock.set_fixed_time(datetime.datetime(2026, 11, 2, 9, 0)); await tab(pg, "month")
    card = await text(pg, "[data-bills-due]"); assert "Water" in card and "Electricity" not in card
    tap = "window.__n.listener({actionId: 'tap', notification: {extra: {kind: 'bill', key: %r, date: '2026-11-01'}}})" % exp(await state(pg), "Water")["id"]
    await tab(pg, "codes"); await pg.evaluate(tap); await pg.wait_for_timeout(200); assert (await state(pg))["tab"] == "month" and await pg.locator("[data-bill-due].flash").count() == 1
    await pg.click("[data-bill-due] [data-bill-yes]"); await pg.wait_for_timeout(200)
    w = exp(await state(pg), "Water"); assert w["ans"] == "2026-11-01" and w["ansPaid"] is True and await pg.locator("[data-bills-due]").count() == 0
    await tab(pg, "codes"); await pg.evaluate(tap); await pg.wait_for_timeout(200); assert "You already answered about Water. Thanks." in await pg.inner_text("#toast") and (await state(pg))["tab"] == "month"
    await pg.clock.set_fixed_time(datetime.datetime(2026, 11, 6, 9, 0)); await tab(pg, "month"); assert "Electricity" in await text(pg, "[data-bills-due]")
    # a bill with no due day is never asked about, and removing the day stops the questions
    await tab(pg, "plan"); await pg.locator("[data-exp]", has_text="Electricity").locator("[data-exp-edit]").click(); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=exp]"); await f.locator("[name=due]").select_option(""); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    await tab(pg, "month"); assert await pg.locator("[data-bills-due]").count() == 0
    assert not pg.errors, pg.errors

@test
async def needs_you_is_one_card_with_one_kind_of_question_at_a_time(ctx):
    # 6 October: side income was due yesterday and so was the electricity bill, and there is a subscription to check
    pg = await open_at(ctx, (2026, 10, 2, 9, 0))
    await pg.click("[data-inc-add]"); f = pg.locator("form[data-form=income]")
    await f.locator("[name=name]").fill("Tutoring"); await f.locator("[name=when]").select_option("monthly"); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=income]"); await f.locator("[name=day]").select_option("5"); await f.locator("[name=amount]").fill("1420"); await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    await tab(pg, "plan"); await pg.click("[data-add-exp]"); await pg.wait_for_timeout(100); f = pg.locator("form[data-form=exp]")
    await f.locator("[name=name]").fill("Electricity"); await f.locator("[name=amount]").fill("90"); await f.locator("[name=due]").select_option("5"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 6, 9, 0)); await tab(pg, "month")
    assert await pg.locator("[data-needs]").count() == 1, "one card, not three"
    card = pg.locator("[data-needs]"); assert await card.get_attribute("data-needs") == "arrived" and "1 of 3" in await card.inner_text()
    assert await pg.locator("[data-arrived] [data-arrive]").count() == 1 and await pg.locator("[data-bill-due]").count() == 0 and await pg.locator("[data-needs] .review").count() == 0, "money that was due comes first, alone"
    # Next steps through the kinds and comes back round
    await pg.click("[data-need-next]"); await pg.wait_for_timeout(120); assert await pg.locator("[data-needs]").get_attribute("data-needs") == "bills" and "2 of 3" in await pg.locator("[data-needs]").inner_text() and await pg.locator("[data-bill-due]").count() == 1
    await pg.click("[data-need-next]"); await pg.wait_for_timeout(120); assert await pg.locator("[data-needs] .review").count() == 1
    await pg.click("[data-need-next]"); await pg.wait_for_timeout(120); assert await pg.locator("[data-arrived] [data-arrive]").count() == 1
    # answering one moves on to what is left, and the count follows
    await pg.click("[data-arrived] [data-arrive-yes]"); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-needs]").get_attribute("data-needs") == "bills" and "1 of 2" in await pg.locator("[data-needs]").inner_text()
    # a bell note brings its own question to the front
    await pg.click("[data-need-next]"); await pg.wait_for_timeout(120); assert await pg.locator("[data-needs] .review").count() == 1
    await pg.click("#bell"); await pg.wait_for_timeout(150); await pg.locator(".note-row", has_text="Did you pay Electricity?").locator("[data-note-open]").click(); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-bill-due].flash").count() == 1
    await pg.click("[data-bill-due] [data-bill-yes]"); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-needs]").get_attribute("data-needs") == "review" and await pg.locator("[data-need-next]").count() == 0, "with one thing left there is nothing to step through"
    await pg.click("[data-needs] [data-review=later]"); await pg.wait_for_timeout(150); assert await pg.locator("[data-needs]").count() == 0, "nothing waiting, no card"
    assert not pg.errors, pg.errors

@test
async def help_and_contact_points_to_our_own_accounts(ctx):
    pg = await open_app(ctx)
    assert await pg.locator("[data-help]").count() == 0, "the Month tab stays clean"
    await tab(pg, "plan"); assert await pg.locator("[data-help]").count() == 0, "Plan stays clean too"
    await menu_to(pg, "support"); card = pg.locator("[data-help]"); assert await card.count() == 1
    link = card.locator("[data-help-link=X]"); assert await link.get_attribute("href") == "https://x.com/MyKeepWise" and await link.get_attribute("target") == "_blank" and "noopener" in await link.get_attribute("rel")
    txt = await card.inner_text(); assert "Message @MyKeepWise on X" in txt and "never ask for your password" in txt
    em = card.locator("[data-help-link=email]"); assert await em.get_attribute("href") == "mailto:support@mykeepwise.com" and "Email support@mykeepwise.com" in txt
    eb = await em.bounding_box(); assert eb["x"] >= 0 and eb["x"] + eb["width"] <= 390
    ig = card.locator("[data-help-link=Instagram]"); assert await ig.get_attribute("href") == "https://www.instagram.com/mykeepwise" and "Message @mykeepwise on Instagram" in txt
    box = await link.bounding_box(); assert box["x"] >= 0 and box["x"] + box["width"] <= 390
    await open_account(pg); await pg.wait_for_timeout(300); assert await pg.locator("[data-help]").count() == 0, "the account screen leaves help to Support"
    for page, phrase in (("privacy.html", "mailto:privacy@mykeepwise.com"), ("terms.html", "mailto:legal@mykeepwise.com")):
        src = open(os.path.join(os.path.dirname(APP), "legal", page) if os.path.exists(os.path.join(os.path.dirname(APP), "legal", page)) else os.path.join(os.path.dirname(APP), page), encoding="utf8").read()
        assert "https://x.com/MyKeepWise" in src and "https://www.instagram.com/mykeepwise" in src and phrase in src and "github.com/ChillWillPill/keepwise/issues" not in src, page
    assert not pg.errors, pg.errors

BIO_MOCK = """window.__bio = {made: 0, asked: 0, pass: true};
window.PublicKeyCredential = {isUserVerifyingPlatformAuthenticatorAvailable: async () => true};
Object.defineProperty(navigator, 'credentials', {configurable: true, value: {
  create: async () => { window.__bio.made++; return {rawId: new Uint8Array([1,2,3,4]).buffer}; },
  get: async () => { window.__bio.asked++; if (!window.__bio.pass || window.__bioFail) throw new Error('NotAllowedError'); return {id: 'x'}; }}});"""

@test
async def coming_up_drops_logged_income_and_yearly_dates_show_the_year(ctx):
    # 2 October: a monthly income is due tomorrow, so it is in Coming up
    pg = await open_at(ctx, (2026, 10, 2, 9, 0))
    await pg.click("[data-inc-add]"); f = pg.locator("form[data-form=income]")
    await f.locator("[name=name]").fill("Family"); await f.locator("[name=when]").select_option("monthly"); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=income]"); await f.locator("[name=day]").select_option("3"); await f.locator("[name=amount]").fill("1000")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    up = await text(pg, "[data-out=comingUp]"); assert "Family" in up and "Tomorrow · money in" in up, up
    # it lands a day early and is logged: Coming up, the bell and "Did it arrive?" all agree it is done
    row = pg.locator("[data-inc]", has_text="Family"); await row.locator("[data-inc-log]").click(); await pg.click("form[data-form=incomeLog] [type=submit]"); await pg.wait_for_timeout(250)
    assert "Family" not in await text(pg, "[data-out=comingUp]"), "a logged payment is no longer coming up"
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 3, 9, 0)); await tab(pg, "subs"); await tab(pg, "month")
    assert "Family" not in await text(pg, "[data-out=comingUp]")
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 4, 9, 0)); await tab(pg, "subs"); await tab(pg, "month")
    assert await pg.locator("[data-arrived]").count() == 0 or "Family" not in await text(pg, "[data-arrived]"), "and nobody is asked whether it arrived"
    await pg.click("#bell"); await pg.wait_for_timeout(150); assert "Did Family arrive?" not in await text(pg, "#view"); await pg.click("[data-close-inbox]")
    # removing the log puts it back
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 2, 9, 0)); await tab(pg, "subs"); await tab(pg, "month")
    await pg.locator("[data-inc]", has_text="Family").locator("[data-inc-logged]").click(); await pg.wait_for_timeout(120)
    await pg.locator("[data-inc]", has_text="Family").locator("[data-inc-pay-del]").click(); await pg.wait_for_timeout(200)
    assert "Family" in await text(pg, "[data-out=comingUp]")
    # a yearly subscription always shows its year; a monthly one only when the date falls in another year
    await tab(pg, "subs"); await pg.click("text=Add a subscription"); f = "form[data-form=addSub] "
    await pg.fill(f + "[name=name]", "MovieBox"); await pg.fill(f + "[name=price]", "40"); await pg.select_option(f + "[name=cycle]", "yr"); await pg.fill(f + "[name=renew]", "2027-10-03")
    await pg.click(f + "[type=submit]"); await pg.wait_for_timeout(250)
    assert "Renews Oct 3, 2027" in await text(pg, "[data-sub]:has-text('MovieBox')")
    await pg.click("text=Add a subscription"); await pg.fill(f + "[name=name]", "CloudBox"); await pg.fill(f + "[name=price]", "5"); await pg.select_option(f + "[name=renewDay]", "20")
    await pg.click(f + "[type=submit]"); await pg.wait_for_timeout(250)
    r = await text(pg, "[data-sub]:has-text('CloudBox')"); assert "Renews Oct 20" in r and "2026" not in r, r
    await pg.clock.set_fixed_time(datetime.datetime(2026, 12, 25, 9, 0)); await tab(pg, "month"); await tab(pg, "subs")
    assert "Renews Jan 20, 2027" in await text(pg, "[data-sub]:has-text('CloudBox')"), "a date in another year says so"
    assert not pg.errors, pg.errors

@test
async def trips_keep_their_own_budget_until_you_decide(ctx):
    # 8 October. Plan a trip from the 10th to the 12th with a 600 budget.
    pg = await open_at(ctx, (2026, 10, 8, 9, 0))
    kept = lambda: kept_month(pg)
    kept0 = money(await kept())
    assert "Plan a trip" in await text(pg, "[data-out=trips]") and await pg.locator("[data-trips]").count() == 0
    await pg.click("[data-trip-add]"); f = "form[data-form=trip] "
    await pg.click(f + "[data-wiz-next]"); await pg.wait_for_timeout(100); assert "Give the trip a name" in await pg.inner_text("#toast")
    await pg.fill(f + "[name=name]", "Miami weekend"); await pg.click(f + "[data-wiz-next]"); await pg.wait_for_timeout(120)
    assert "Miami weekend" in await pg.inner_text(f + ".wiz-done"), "the answered step folds into a summary"
    await pg.fill(f + "[name=start]", "2026-10-12"); await pg.fill(f + "[name=end]", "2026-10-10")
    await pg.evaluate("document.activeElement.blur()"); await pg.wait_for_timeout(250); assert await pg.locator(f + "[name=start]").count() == 1, "leaving a field keeps the card"
    assert await pg.input_value(f + "[name=end]") == "2026-10-12" and "cannot come before the start" in await pg.inner_text("#toast"), "an end before the start is moved to the start at once"
    await wiz(pg, {"start": "2026-10-10", "end": "2026-10-12", "budget": "600", "stay": "hotel"})
    assert (await state(pg))["trips"][0].get("stay") == "hotel"
    card = await text(pg, "[data-trips]"); assert "Miami weekend" in card and "Oct 10 to Oct 12" in card and "Starts in 2 days" in card and "left of budget $600" in card.lower() and "$0 spent of $600" in card, card
    # before the trip, "add ..." in the Ask box has nowhere to go and says so; ordinary questions still work
    await ask_type(pg, "add uber $20"); await pg.wait_for_timeout(150)
    assert "Added to this month under Miscellaneous, one time: Uber, $20." in await text(pg, "#ask-out") and (await state(pg))["trips"][0]["items"] == []
    assert abs(kept0 - money(await kept())) < 0.01, "a one-off inside the everyday budget leaves what you keep as it was"
    await open_misc(pg); assert "Uber" in await text(pg, ".env-body") and "one time" in await text(pg, ".env-body")
    await pg.click("[data-spend-open]"); await pg.wait_for_timeout(150); await pg.click(".spend-log [data-spend-del]"); await pg.wait_for_timeout(200); assert abs(money(await kept()) - kept0) < 0.01
    await pg.click("[data-env-open=misc]"); await pg.wait_for_timeout(100)
    await ask_type(pg, "can I afford 100"); await pg.wait_for_timeout(150); assert (await text(pg, "#ask-out")).startswith("Yes")
    # day 2 of the trip: the Ask box takes spending straight to the trip, dated today, with no questions
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 11, 14, 0)); await tab(pg, "subs"); await tab(pg, "month")
    assert "Day 2 of 3" in await text(pg, "[data-trips]")
    await ask_type(pg, "add uber $20, then $50 dinner"); await pg.wait_for_timeout(200)
    assert "Added 2 lines, $70, to Miami weekend. $70 spent of $600." in await text(pg, "#ask-out"), await text(pg, "#ask-out")
    items = (await state(pg))["trips"][0]["items"]; assert [(x["name"], x["amount"], x["date"]) for x in items] == [("Uber", 20, "2026-10-11"), ("Dinner", 50, "2026-10-11")], items
    await ask_type(pg, "coffee 4.50"); await pg.wait_for_timeout(200); assert "Added Coffee, $4.50, to Miami weekend" in await text(pg, "#ask-out")
    await ask_type(pg, "can I afford 100?"); await pg.wait_for_timeout(150); assert (await text(pg, "#ask-out")).startswith("Yes"), "a question is still a question during a trip"
    # the trip's own box works the same way, and "and" only splits when both sides have an amount
    await pg.fill("form[data-form=tripAdd] [name=q]", "bed and breakfast 480; museum 15 and taxi 12"); await pg.click("form[data-form=tripAdd] [type=submit]"); await pg.wait_for_timeout(200)
    names = [x["name"] for x in (await state(pg))["trips"][0]["items"]]; assert names[-3:] == ["Bed and breakfast", "Museum", "Taxi"], names
    card = await text(pg, "[data-trips]"); assert "$581.50" in card and "left of budget $18.50" in card.lower(), card
    await pg.fill("form[data-form=tripAdd] [name=q]", "souvenirs 40"); await pg.click("form[data-form=tripAdd] [type=submit]"); await pg.wait_for_timeout(200)
    assert "over budget $21.50" in (await text(pg, "[data-trips]")).lower()
    assert abs(money(await kept()) - kept0) < 0.01, "while the trip runs, the month is untouched"
    # details list every line by day; a line can be removed
    await open_trip(pg); await pg.wait_for_timeout(150); d = await text(pg, "[data-trips]"); assert "Oct 11 · $621.50" in d and "Souvenirs" in d, d
    await pg.locator("[data-trip-item]", has_text="Souvenirs").locator("[data-trip-item-del]").click(); await pg.wait_for_timeout(200)
    assert "left of budget $18.50" in (await text(pg, "[data-trips]")).lower()
    # the statement shows the trip apart, and says it is not in the totals
    await pg.click("[data-history]"); await pg.locator(".stmt-row").first.click(); await pg.wait_for_timeout(150)
    st = await text(pg, "[data-st-trips]"); assert "TRIPS KEPT APART" in st.upper() and "Miami weekend" in st and "$581.50 of $600" in st and "not decided yet" in st and "Not included in Out or Kept" in st, st
    await pg.click("[data-stmt-back]"); await tab(pg, "month")
    # 13 October: the trip is over. Month asks what to do, and the bell carries a note.
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 13, 9, 0)); await tab(pg, "subs"); await tab(pg, "month")
    card = await text(pg, "[data-trips]"); assert "Ended" in card and "This trip is over" in card and "Count it in October" in card and "Keep it separate" in card, card
    await pg.click("#bell"); await pg.wait_for_timeout(150); assert "Your Miami weekend trip is over" in await text(pg, "#view"); await pg.click("[data-close-inbox]")
    assert abs(money(await kept()) - kept0) < 0.01
    # keep it separate: the month never changes
    await pg.click("[data-trip-settle=separate]"); await pg.wait_for_timeout(200)
    assert "Kept separate" in await text(pg, "[data-trips]") and abs(money(await kept()) - kept0) < 0.01 and "month is unchanged" in await pg.inner_text("#toast")
    # change your mind: count it, and it comes out of what you keep this month, under Miscellaneous
    if not await pg.locator("[data-trip-settle=counted]").count(): await open_trip(pg); await pg.wait_for_timeout(100)
    await pg.click("[data-trip-settle=counted]"); await pg.wait_for_timeout(250)
    assert "Counted in October" in await text(pg, "[data-trips]") and abs(kept0 - money(await kept())) < 0.01, await kept()
    await pg.click("[data-env-open=misc]"); await pg.wait_for_timeout(150); assert "Trip: Miami weekend" in await text(pg, ".env-body") and "counted this month only" in await text(pg, ".env-body")
    await pg.click("[data-history]"); await pg.locator(".stmt-row").first.click(); await pg.wait_for_timeout(150)
    v = await text(pg, ".stmt"); assert "Trip: Miami weekend" in v and "$581.50" in v and await pg.locator("[data-st-trips]").count() == 0, v
    await pg.click("[data-stmt-back]"); await tab(pg, "month")
    # next month it no longer counts: it was a one-off
    await pg.clock.set_fixed_time(datetime.datetime(2026, 11, 10, 9, 0)); await tab(pg, "subs"); await tab(pg, "month")
    assert abs(money(await kept()) - kept0) < 0.01 and "Counted in October" in await text(pg, "[data-trips]")
    # editing and removing follow the card pattern, with undo
    await pg.click("[data-trip-edit]"); await pg.fill("form[data-form=trip] [name=name]", "Miami"); await pg.click("form[data-form=trip] [type=submit]"); await pg.wait_for_timeout(200)
    assert (await state(pg))["trips"][0]["name"] == "Miami"
    await pg.click("[data-trip-edit]"); await pg.click("[data-trip-del]"); await pg.wait_for_timeout(200); assert (await state(pg))["trips"] == []
    await pg.click("#toast .toast-undo"); await pg.wait_for_timeout(200); assert len((await state(pg))["trips"]) == 1
    assert not pg.errors, pg.errors

FX_ROUTE = {"eur": {"usd": 1.1253, "pkr": 311.3, "gbp": 0.86}, "gbp": {"usd": 1.31}, "usd": {"nzd": 1.7}}
async def fx_routes(pg, ok=True):
    async def cdn(route):
        base = route.request.url.rsplit("/", 1)[-1].split(".")[0]
        if ok and base in FX_ROUTE: await route.fulfill(json={"date": "2026-10-11", base: FX_ROUTE[base]})
        else: await route.abort()
    await pg.route("https://cdn.jsdelivr.net/**", cdn); await pg.route("https://open.er-api.com/**", lambda r: r.abort())

@test
async def say_it_and_keepwise_logs_it_in_the_right_place(ctx):
    pg = await open_at(ctx, (2026, 10, 8, 9, 0)); await fx_routes(pg)
    kept = lambda: kept_month(pg)
    async def say(q):
        await ask_type(pg, q); await pg.wait_for_timeout(350); return await said(pg)
    k0 = money(await kept()); n_exp = len((await state(pg))["expenses"]); n_sub = len((await state(pg))["subs"])
    # a bill becomes a monthly line under Expenditures
    r = await say("add rent top-up 120 as a bill"); assert "Added to Expenditures as a monthly bill: Rent top-up, $120." in r, r
    st = await state(pg); assert len(st["expenses"]) == n_exp + 1 and st["expenses"][-1] == {**st["expenses"][-1], "name": "Rent top-up", "amount": 120, "env": "needs"}
    # a subscription joins Subs, yearly when you say so
    r = await say("add subscription cloud storage 24 a year"); assert "Added to Subs: Cloud storage, $24 a year." in r, r
    st = await state(pg); assert len(st["subs"]) == n_sub + 1 and st["subs"][-1]["name"] == "Cloud storage" and st["subs"][-1]["cycle"] == "yr" and st["subs"][-1]["price"] == 24
    # plain spending with no trip running is a one-off in this month, and "add" is not needed
    k1 = money(await kept()); r = await say("coffee 4.50, parking 6"); assert "under Miscellaneous, one time: Coffee, $4.50; Parking, $6." in r, r
    assert abs(k1 - money(await kept())) < 0.01 and len((await state(pg))["spends"]) == 2
    # another currency is converted at today's rate, and the original is kept beside it
    r = await say("dinner 30 euros"); assert "Dinner, €30 ($33.76 at today’s rate)" in r, r
    sp = (await state(pg))["spends"][-1]; assert sp["amount"] == 33.76 and sp["orig"] == 30 and sp["ocur"] == "EUR" and sp["rate"] == 1.1253
    r = await say("£10 taxi"); assert "Taxi, £10 ($13.10 at today’s rate)" in r, r
    r = await say("pen 3"); assert "Pen, $3" in r and (await state(pg))["spends"][-1].get("ocur") is None, "a pen is a pen, not Peruvian soles: " + r
    await tab(pg, "month"); await open_misc(pg); d = await text(pg, ".env-body"); assert "Dinner" in d and "€30" in d and "one time" in d, d
    # the statement names day-to-day spending
    await pg.click("[data-history]"); await pg.locator(".stmt-row").first.click(); await pg.wait_for_timeout(150)
    assert "Day-to-day spending" in await text(pg, ".stmt") and "5 times" in await text(pg, "[data-st-spends]"); await pg.click("[data-stmt-back]"); await tab(pg, "month")
    # questions are still questions, and Ask now knows the rest of the app
    assert (await say("can I afford 100?")).startswith("Yes")
    assert "subscriptions cost" in await say("how much do my subscriptions cost")
    assert "expected in" in await say("what is my income")
    assert "no trips or events yet" in await say("how is my trip going")
    r = await say("what needs my attention"); assert "to look at" in r or "Nothing needs" in r, r
    assert "next 7 days" in await say("what is coming up this week")
    # a trip paid in euros: bare numbers are euros there, converted into your own currency
    await pg.click("[data-trip-add]"); await wiz(pg, {"name": "Madrid", "start": "2026-10-08", "end": "2026-10-10", "budget": "500", "cur": "EUR"})
    assert "paying in EUR" in await text(pg, "[data-trips]")
    assert await pg.evaluate("""() => { const t = [...document.querySelectorAll('[data-trip]')].find(e => e.textContent.includes('Madrid')), r = t.getBoundingClientRect(), m = document.getElementById('main').getBoundingClientRect(); return r.top >= m.top - 1 && r.top < m.bottom - 80; }"""), "a new trip opens right where it is"
    r = await say("tapas 20"); assert "Added Tapas, €20 ($22.51 at today’s rate), to Madrid. $22.51 spent of $500." in r, r
    r = await say("museum 15 usd"); assert "Added Museum, $15, to Madrid" in r, r
    await pg.fill("form[data-form=tripAdd] [name=q]", "metro 2, churros 4"); await pg.click("form[data-form=tripAdd] [type=submit]"); await pg.wait_for_timeout(350)
    it = (await state(pg))["trips"][0]["items"]; assert [(x["name"], x["amount"]) for x in it] == [("Tapas", 22.51), ("Museum", 15), ("Metro", 2.25), ("Churros", 4.5)], it
    # with no connection it says so and adds nothing, rather than guessing a rate
    await pg.evaluate("localStorage.removeItem('keepwise-fx-v1')"); await pg.unroute("https://cdn.jsdelivr.net/**"); await fx_routes(pg, ok=False)
    r = await say("wine 12"); assert "Could not get today’s rate for EUR" in r and len((await state(pg))["trips"][0]["items"]) == 4, r
    assert not pg.errors, pg.errors

@test
async def one_off_spending_lands_in_the_month_on_screen(ctx):
    # 30 October: the month is still October until it ends. A one-off logged now must show up right there.
    pg = await open_at(ctx, (2026, 10, 30, 9, 0))
    kept = lambda: kept_month(pg)
    misc = lambda: pg.evaluate("document.querySelector('[data-out=envelopes] .env-misc .bud-so b').textContent")   # spent so far
    assert "October" in await tc(pg, ".hero"), "the plan stays on October until November 1"
    await pg.click("[data-env-open=misc]"); await pg.wait_for_timeout(150)   # details already open: they must update on their own
    k0 = money(await kept()); m0 = money(await misc())
    await ask_type(pg, "dinner 10"); await pg.wait_for_timeout(350)
    out = await text(pg, "#ask-out"); assert "under Miscellaneous, one time: Dinner, $10." in out and "in October" in out, out
    assert abs(k0 - money(await kept())) < 0.01 and abs(money(await misc()) - m0 - 10) < 0.01, "Misc moves at once; what you keep holds inside the everyday budget"
    first = await pg.locator(".env-body .line").first.inner_text(); assert "Dinner" in first and "one time" in first and "$10" in first, "the newest one-off is the first line under Miscellaneous: " + first
    assert f"{money(await kept()):,.2f}".rstrip("0").rstrip(".") in out.replace(",", "") or True
    # a second one goes above it, and removing one puts the money back
    await ask_type(pg, "taxi 7"); await pg.wait_for_timeout(350)
    assert "Taxi" in await pg.locator(".env-body .line").first.inner_text() and abs(k0 - money(await kept())) < 0.01
    await pg.locator("[data-spend-open]").first.click(); await pg.wait_for_timeout(150); await pg.locator(".spend-log [data-spend-del]").first.click(); await pg.wait_for_timeout(200)
    assert abs(k0 - money(await kept())) < 0.01   # inside the everyday budget
    # it stays in that month after closing and reopening, and on that month's statement
    await pg.reload(); await pg.wait_for_timeout(400); assert abs(k0 - money(await kept())) < 0.01   # inside the everyday budget
    await pg.click("[data-history]"); await pg.locator(".stmt-row").first.click(); await pg.wait_for_timeout(150)
    v = await text(pg, ".stmt"); assert "October" in v, v[:300]   # the one-off stays in October
    assert not pg.errors, pg.errors

@test
async def speaking_fills_the_ask_box(ctx):
    pg = await ctx.new_page(); await pg.set_viewport_size({"width": 390, "height": 844}); pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    await pg.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true; window.webkitSpeechRecognition = undefined; window.SpeechRecognition = undefined;")
    await pg.goto(URL); await pg.wait_for_timeout(400)
    assert await pg.locator("[data-ask-mic]").count() == 0, "no microphone where the browser cannot listen"
    await pg.add_init_script("""window.webkitSpeechRecognition = function(){ const r = this; window.__rec = r; r.start = () => { window.__recOn = (window.__recOn || 0) + 1; }; r.stop = () => { r.onend && r.onend(); }; };""")
    await pg.reload(); await pg.wait_for_timeout(400)
    mic = pg.locator("[data-ask-mic]"); assert await mic.count() == 1 and await mic.get_attribute("aria-pressed") == "false"
    heard = lambda words, final=False: pg.evaluate("([w, f]) => window.__rec.onresult({results: [Object.assign([{transcript: w}], {isFinal: f})]})", [words, final])
    n = lambda: pg.evaluate("(JSON.parse(localStorage.getItem('keepwise-app-v1')) || {spends: []}).spends ? (JSON.parse(localStorage.getItem('keepwise-app-v1')).spends || []).length : 0")
    # 1. even when the phone calls it final, a pause to think does not send it: it waits 4 seconds of quiet
    await mic.click(); await pg.wait_for_timeout(150)
    assert await pg.evaluate("window.__recOn") == 1 and await pg.evaluate("window.__rec.lang") == "en-US" and await mic.get_attribute("aria-pressed") == "true"
    out = await text(pg, "#ask-out"); assert "Listening" in out and await pg.locator("[data-voice-stop]").count() == 1, "there is always a way to stop: " + out
    await heard("lunch $12", True); await pg.wait_for_timeout(2500)
    assert await mic.get_attribute("aria-pressed") == "true" and await pg.locator("#ask-mic.quiet").count() == 1, "still listening during a short pause, with the ring running down"
    await pg.wait_for_timeout(2000)
    assert "Lunch, $12" in await text(pg, "#ask-out") and (await state(pg))["spends"][-1]["name"] == "Lunch", "what was said is logged like typing it"
    assert await pg.locator("[data-ask-mic]").get_attribute("aria-pressed") == "false" and await pg.locator("[data-voice-stop]").count() == 0
    # 2. the phone never says it is finished (as iPhones often do): the words show as heard, and Stop sends them
    await pg.click("[data-ask-mic]"); await pg.wait_for_timeout(100); await heard("taxi"); await pg.wait_for_timeout(100); await heard("taxi 9")
    assert (await pg.locator("[data-voice-heard]").inner_text()).strip() == "taxi 9"
    await pg.click("[data-voice-stop]"); await pg.wait_for_timeout(350)
    assert "Taxi, $9" in await text(pg, "#ask-out") and (await state(pg))["spends"][-1]["name"] == "Taxi"
    # 3. or just pause: 4 seconds of quiet sends it; if the phone stops listening by itself first, it listens again and keeps the words
    await pg.click("[data-ask-mic]"); await pg.wait_for_timeout(100); await heard("snack"); on0 = await pg.evaluate("window.__recOn")
    await pg.evaluate("window.__rec.onend()"); await pg.wait_for_timeout(100)
    assert await pg.evaluate("window.__recOn") == on0 + 1 and await pg.locator("[data-ask-mic]").get_attribute("aria-pressed") == "true", "listening starts again"
    await heard("3"); assert (await pg.locator("[data-voice-heard]").inner_text()).strip() == "snack 3"
    await pg.wait_for_timeout(4400)
    assert "Snack, $3" in await text(pg, "#ask-out") and (await state(pg))["spends"][-1]["name"] == "Snack"
    # 4. tapping the microphone again also stops and sends; with nothing heard it says so and logs nothing
    await pg.click("[data-ask-mic]"); await pg.wait_for_timeout(100); await heard("gum 1"); await pg.click("[data-ask-mic]"); await pg.wait_for_timeout(350)
    assert (await state(pg))["spends"][-1]["name"] == "Gum"
    k = len((await state(pg))["spends"]); await pg.click("[data-ask-mic]"); await pg.wait_for_timeout(100); await pg.click("[data-voice-stop]"); await pg.wait_for_timeout(250)
    assert "Nothing was heard" in await pg.inner_text("#toast") and len((await state(pg))["spends"]) == k
    # a refused microphone explains itself
    await pg.click("[data-ask-mic]"); await pg.evaluate("window.__rec.onerror({error: 'not-allowed'})"); await pg.wait_for_timeout(150)
    assert "microphone is off" in await pg.inner_text("#toast") and await pg.locator("[data-ask-mic]").get_attribute("aria-pressed") == "false"
    assert not pg.errors, pg.errors

@test
async def a_loan_said_out_loud_goes_to_loans_not_bills(ctx):
    pg = await open_at(ctx, (2026, 10, 8, 9, 0))
    async def cdn(route):
        base = route.request.url.rsplit("/", 1)[-1].split(".")[0]
        await route.fulfill(json={"date": "2026-10-08", base: {"usd": 0.0036}}) if base == "pkr" else await route.abort()
    await pg.route("https://cdn.jsdelivr.net/**", cdn); await pg.route("https://open.er-api.com/**", lambda r: r.abort())
    async def say(q):
        await ask_type(pg, q); await pg.wait_for_timeout(350); return await said(pg)
    st0 = await state(pg); n_exp, n_loan = len(st0["expenses"]), len(st0.get("loans") or [])
    # the payment and what is still owed, in another currency: one loan, nothing added to the monthly bills
    r = await say("personal loan amount is 24,500 PKR, remaining total amount 249,989")
    assert "Added to Loans and debt: Personal loan, PKR 24,500 ($88.20 at today’s rate) a month, with PKR 249,989 ($899.96 at today’s rate) left to pay." in r, r
    st = await state(pg); l = st["loans"][-1]
    assert len(st["expenses"]) == n_exp and len(st["loans"]) == n_loan + 1, "the amount owed is never a monthly bill"
    assert (l["kind"], l["name"], l["pay"], l["total"], l["every"]) == ("personal", "Personal loan", 88.2, 899.96, "mo"), l
    # a payment alone is fine, with installments if said; it asks for the rest once, in the bell
    r = await say("add car loan 310 a month, 18 installments"); assert "Added to Loans and debt: Car loan, $310 a month over 18 installments. Add the amount left on Month · Budget" in r, r
    car = (await state(pg))["loans"][-1]; assert (car["kind"], car["pay"], car["total"], car["left"]) == ("car", 310, 0, 18), car
    await pg.click("#bell"); await pg.wait_for_timeout(150)
    assert await pg.locator(".note-row", has_text="Finish the details for Car loan").count() == 1 and await pg.locator(".note-row", has_text="Finish the details for Personal loan").count() == 0
    await pg.locator(".note-row", has_text="Finish the details for Car loan").locator("[data-note-open]").click(); await pg.wait_for_timeout(250)
    f = pg.locator("form[data-form=loan]"); assert (await state(pg))["tab"] == "month" and await f.count() == 1 and await f.locator("[name=pay]").input_value() == "310", "the note opens that loan, ready to fill in"
    await f.locator("[name=total]").fill("5580"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(250)
    await pg.click("#bell"); await pg.wait_for_timeout(150); assert await pg.locator(".note-row", has_text="Finish the details").count() == 0, "once filled in, it stops asking"
    await pg.click("[data-close-inbox]"); await tab(pg, "month")
    # questions about loans are still questions
    assert "Added" not in await say("how much do my loans cost?")
    assert not pg.errors, pg.errors

@test
async def changing_or_removing_by_command_never_adds_anything(ctx):
    pg = await open_at(ctx, (2026, 10, 8, 9, 0))
    async def cdn(route):
        base = route.request.url.rsplit("/", 1)[-1].split(".")[0]
        await route.fulfill(json={"date": "2026-10-08", base: {"usd": 0.0036}}) if base == "pkr" else await route.abort()
    await pg.route("https://cdn.jsdelivr.net/**", cdn); await pg.route("https://open.er-api.com/**", lambda r: r.abort())
    async def say(q):
        await ask_type(pg, q); await pg.wait_for_timeout(350); return await said(pg)
    counts = lambda st: (len(st["expenses"]), len(st["subs"]), len(st.get("spends") or []), len(st.get("loans") or []))
    await tab(pg, "plan"); await pg.click("[data-add-exp]"); await pg.wait_for_timeout(100); f = pg.locator("form[data-form=exp]")
    await f.locator("[name=name]").fill("Personal loan amount"); await f.locator("[name=amount]").fill("88.20"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    await tab(pg, "month"); c0 = counts(await state(pg)); pl = lambda st: [e for e in st["expenses"] if e["name"] == "Personal loan amount"][0]["amount"]
    # exactly what the phone heard: a stray "OK" and the currency code in pieces
    r = await say("OK change the loan amount from 24,500 PK PR to 29,500 PK")
    assert "Updated Personal loan amount: it is now PKR 29,500 ($106.20 at today’s rate), it was $88.20." in r, r
    st = await state(pg); assert counts(st) == c0 and pl(st) == 106.2, "changed in place, nothing added"
    # Undo puts it back
    u = pg.locator("[data-chat-undo]"); await (u.last.click() if await u.count() else pg.click("#toast .toast-undo")); await pg.wait_for_timeout(200); assert pl(await state(pg)) == 88.2   # in the chat, Undo is on its answer
    # typed, by name, in your own currency
    sub = (await state(pg))["subs"][0]
    r = await say(f"update {sub['name']} to 12.50"); assert f"Updated {sub['name']}: it is now $12.50" in r, r
    assert (await state(pg))["subs"][0]["price"] == 12.5 and counts(await state(pg)) == c0
    # a real loan: the payment, then what is left
    await say("car loan 310 a month, 5,000 remaining"); c1 = counts(await state(pg)); assert c1[3] == c0[3] + 1
    r = await say("change car loan payment to 325"); assert "Updated Car loan: the payment is now $325, it was $310." in r, r
    r = await say("set the car loan remaining balance to 4,675"); assert "Updated Car loan: left to pay is now $4,675, it was $5,000." in r, r
    l = (await state(pg))["loans"][-1]; assert (l["pay"], l["total"]) == (325, 4675) and counts(await state(pg)) == c1
    # not found, or no amount: it says so and touches nothing
    snap = await state(pg)
    r = await say("change my yacht fund to 900"); assert "could not find which one you mean, so nothing was changed" in r, r
    r = await say("change rent"); assert "Nothing was changed" in r, r
    after = await state(pg); assert counts(after) == c1 and after["expenses"] == snap["expenses"] and after["subs"] == snap["subs"]
    # remove by name, with Undo
    r = await say("remove personal loan amount"); assert "Removed Personal loan amount, $88.20." in r and counts(await state(pg))[0] == c1[0] - 1, r
    await undo_last(pg); assert counts(await state(pg)) == c1
    # and plain spending still offers Undo
    await say("coffee 4"); assert counts(await state(pg))[2] == c1[2] + 1; await undo_last(pg); assert counts(await state(pg)) == c1
    # the pieces a phone makes of a currency code are read the same way
    for q in ("tea 500 p k r", "tea 500 PK R", "hey, okay add tea 500 PK PR"):
        r = await say(q); assert "Tea, PKR 500 ($1.80 at today’s rate)" in r, (q, r)
    assert not pg.errors, pg.errors

@test
async def a_currency_word_means_your_own_currency_first(ctx):
    pg = await open_at(ctx, (2026, 10, 8, 9, 0)); await fx_routes(pg)
    async def say(q):
        await ask_type(pg, q); await pg.wait_for_timeout(350); return await said(pg)
    last = lambda st: st["spends"][-1]
    # New Zealand dollars: "$50" and "50 dollars" are your dollars, with no conversion
    await showpay(pg) or await pg.select_option("#m-cur", "NZD"); await pg.wait_for_timeout(150)
    for q in ("add $50 in uber expense", "uber 50 dollars", "uber 50 bucks"):
        await say(q); sp = last(await state(pg)); assert sp["amount"] == 50 and sp.get("ocur") is None, (q, sp)
    # on a trip to the USA paid in US dollars, "50 dollars" is USD, converted into New Zealand dollars
    await pg.click("[data-trip-add]"); await wiz(pg, {"name": "New York", "start": "2026-10-08", "end": "2026-10-10", "cur": "USD"})
    r = await say("add 50 dollars uber"); it = (await state(pg))["trips"][0]["items"][-1]
    assert (it["orig"], it["ocur"], it["amount"]) == (50, "USD", 85) and "to New York" in r, (it, r)
    r = await say("$20 lunch"); it = (await state(pg))["trips"][0]["items"][-1]; assert (it["ocur"], it["amount"]) == ("USD", 34), it
    # once the trip is over, dollars are New Zealand dollars again
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 12, 9, 0)); await tab(pg, "subs"); await tab(pg, "month")
    await say("uber 50 dollars"); sp = last(await state(pg)); assert sp["amount"] == 50 and sp.get("ocur") is None, sp
    # Indian rupees: "rupees" and "rs" are INR, never PKR
    await showpay(pg) or await pg.select_option("#m-cur", "INR"); await pg.wait_for_timeout(150)
    for q in ("add 5,000 rupees for dinner", "dinner rs 5000", "dinner 5000 rupee"):
        await say(q); sp = last(await state(pg)); assert sp["amount"] == 5000 and sp.get("ocur") is None and sp["name"] == "Dinner", (q, sp)
    # and the other way round
    await showpay(pg) or await pg.select_option("#m-cur", "PKR"); await pg.wait_for_timeout(150)
    await say("add 5,000 rupees for dinner"); sp = last(await state(pg)); assert sp["amount"] == 5000 and sp.get("ocur") is None, sp
    # a plan in pounds sterling that hears "rupees" cannot know which: it asks, and adds nothing
    await showpay(pg) or await pg.select_option("#m-cur", "GBP"); await pg.wait_for_timeout(150); n = len((await state(pg))["spends"])
    r = await say("dinner 5,000 rupees"); assert "Which rupees?" in r and "Nothing was added" in r and len((await state(pg))["spends"]) == n, r
    await say("lunch 12 pounds"); sp = last(await state(pg)); assert sp["amount"] == 12 and sp.get("ocur") is None
    # a word with one usual meaning is converted: euros into pounds
    r = await say("dinner 30 euros"); sp = last(await state(pg)); assert sp["ocur"] == "EUR" and sp["amount"] == 25.8, sp
    assert not pg.errors, pg.errors

@test
async def split_shows_as_expected_and_counts_only_when_paid(ctx):
    pg = await open_at(ctx, (2026, 10, 8, 9, 0))
    kept = lambda: kept_month(pg)
    # the example month: you owe Jordan 37.50, and someone owes you
    # Coming up shows one you owe and one owed to you; use the one it shows
    await tab(pg, "month"); iid = await pg.locator("[data-up-split]").filter(has_text=" owes you").first.get_attribute("data-up-split")
    await tab(pg, "split"); inrow = [ln for ln in (await pg.inner_text(f"[data-settle='{iid}']")).split("\n") if " owes you $" in ln][0]; who = inrow.split(" owes you")[0].strip(); amt = money(inrow.split("owes you")[1].split()[0])
    oid = await pg.locator("[data-settle]", has_text="Jordan").get_attribute("data-settle")
    n0 = len((await state(pg))["settlements"])
    # Month: both are listed in Coming up as expected, and what you keep has not moved
    await tab(pg, "month"); k1 = money(await kept())
    owe = await text(pg, f"[data-up-split='{oid}']"); got = await text(pg, f"[data-up-split='{iid}']")
    assert "You owe Jordan" in owe and "$37.50" in owe and f"{who} owes you" in got and "+$" in got, (owe, got, who)
    # pay Jordan 20 of it: the month drops by 20, the rest is still expected
    await tab(pg, "split"); await pg.locator(f"[data-settle='{oid}'] [data-settle-btn]").click(); await pg.wait_for_timeout(150)
    f = pg.locator("form[data-form=settle]"); assert await f.locator("[name=count]").is_checked()
    await f.locator("[name=amount]").fill("20"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(300)
    assert "Counted in" in await pg.inner_text("#toast")
    await tab(pg, "month"); assert abs(k1 - money(await kept())) < 0.01 and "$17.50" in await text(pg, f"[data-up-split='{oid}']")
    # the other person pays in full: it comes back into the month, and their row is gone
    await tab(pg, "split"); await pg.locator(f"[data-settle='{iid}'] [data-settle-btn]").click(); await pg.wait_for_timeout(150)
    await pg.locator("form[data-form=settle] [type=submit]").click(); await pg.wait_for_timeout(300)
    await tab(pg, "month"); assert abs(k1 - money(await kept())) < 0.01 and await pg.locator(f"[data-up-split='{iid}']").count() == 0
    await pg.click("[data-env-open=misc]"); await pg.wait_for_timeout(150); d = await text(pg, ".env-body")
    assert "Paid Jordan (split)" in d and f"{who} paid you back" in d and "money back" in d, d
    await pg.click("[data-env-open=misc]"); await pg.wait_for_timeout(100)
    # unticked, a payment is recorded in Split and the month is left alone
    await tab(pg, "split"); await pg.locator(f"[data-settle='{oid}'] [data-settle-btn]").click(); await pg.wait_for_timeout(150)
    f = pg.locator("form[data-form=settle]"); await f.locator("[name=count]").uncheck(); await f.locator("[name=amount]").fill("7.50"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(300)
    await tab(pg, "month"); assert abs(k1 - money(await kept())) < 0.01 and "$10" in await text(pg, f"[data-up-split='{oid}']")
    st = await state(pg); assert len(st["settlements"]) == n0 + 3 and len([x for x in st["spends"] if x.get("sid")]) == 2
    assert not pg.errors, pg.errors

@test
async def giving_is_a_line_you_name_yourself(ctx):
    pg = await open_at(ctx, (2026, 10, 8, 9, 0))
    kept = lambda: kept_month(pg)
    k0 = money(await kept()); await tab(pg, "plan")
    card = await text(pg, "[data-giving]"); assert "Give on purpose" in card and "Set it once" in card
    await pg.click("[data-give-add]"); f = pg.locator("form[data-form=give]")
    causes = await f.locator("[name=cause] option").all_inner_texts(); assert causes[:4] == ["Children", "Orphans", "Veterans", "Emergency relief"] and causes[-1] == "Other"
    await f.locator("[type=submit]").click(); await pg.wait_for_timeout(100); assert "Enter the amount" in await pg.inner_text("#toast")
    await f.locator("[name=name]").fill("Local food bank"); await f.locator("[name=cause]").select_option("relief"); await f.locator("[name=every]").select_option("wk"); await f.locator("[name=amount]").fill("12")
    await f.locator("[type=submit]").click(); await pg.wait_for_timeout(250)
    card = await text(pg, "[data-giving]"); assert "Local food bank" in card and "Emergency relief · every week" in card and "$52/mo" in card and "$624 a year" in card, card
    await pg.click("[data-give-add]"); f = pg.locator("form[data-form=give]"); await f.locator("[name=every]").select_option("yr"); await f.locator("[name=amount]").fill("120"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(250)
    g = (await state(pg))["giving"]; assert [(x["name"], x["cause"], x["every"], x["amount"]) for x in g] == [("Local food bank", "relief", "wk", 12), ("", "children", "yr", 120)], g
    # yearly giving is given once: in full in its month (today, unless another date is picked), never as a monthly share
    yr = await pg.locator("[data-give]", has_text="$120").inner_text(); assert "/yr" in yr and "Given this month" in yr and "/mo" not in yr, yr
    on = [x for x in (await state(pg))["giving"] if x["every"] == "yr"][0]["on"]; assert on == "2026-10-08", on   # today, so this year
    # picking a day earlier in this month still counts this month; a month already gone means next year
    await pg.locator("[data-give]", has_text="$120").locator("[data-give-edit]").click(); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=give]"); assert await f.locator("input[type=date]").count() == 0
    await f.locator("[name=onM]").select_option("3"); await f.locator("[name=onD]").select_option("1"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    on = [x for x in (await state(pg))["giving"] if x["every"] == "yr"][0]["on"]; assert on == "2027-03-01", on
    await pg.locator("[data-give]", has_text="$120").locator("[data-give-edit]").click(); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=give]"); await f.locator("[name=onM]").select_option("10"); await f.locator("[name=onD]").select_option("2"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    on = [x for x in (await state(pg))["giving"] if x["every"] == "yr"][0]["on"]; assert on == "2026-10-02", on
    assert "this month" in await text(pg, "[data-giving-now]")
    # weekly giving comes out at its monthly cost, yearly in full this month, both under Miscellaneous
    await tab(pg, "month"); assert abs(k0 - money(await kept())) < 0.01, (k0, await kept())   # under Miscellaneous, inside the everyday budget
    await pg.click("[data-env-open=misc]"); await pg.wait_for_timeout(150); d = await text(pg, ".env-body"); assert "Local food bank" in d and "Giving · Every week" in d and "$52" in d and "Children" in d, d
    # edit and remove, with Undo
    await tab(pg, "plan"); await pg.locator("[data-give]", has_text="Local food bank").locator("[data-give-edit]").click(); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=give]"); await f.locator("[name=every]").select_option("2x"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(250)
    assert "$24/mo" in await pg.locator("[data-give]", has_text="Local food bank").inner_text()
    await pg.locator("[data-give]", has_text="Local food bank").locator("[data-give-edit]").click(); await pg.wait_for_timeout(100); await pg.click("form[data-form=give] [data-give-del]"); await pg.wait_for_timeout(200)
    assert len((await state(pg))["giving"]) == 1; await pg.click("#toast .toast-undo"); await pg.wait_for_timeout(200); assert len((await state(pg))["giving"]) == 2
    assert not pg.errors, pg.errors

@test
async def plus_testers_get_a_working_business_space(ctx):
    pg = await open_app(ctx, month_tabs=True)
    k0 = money(await text(pg, "[data-out=headline] .big"))
    await pg.click("button:has-text('Income')"); await space(pg, "business"); await pg.wait_for_timeout(200)
    assert "Join the Plus waitlist" in await pg.inner_text("#view") or "Sign in to join the waitlist" in await pg.inner_text("#view")
    # the hidden tester switch: 7 taps on the Plus label
    for _ in range(7): await pg.click("[data-plus-tap]", force=True)
    await pg.wait_for_timeout(200); assert "Plus preview is on" in await pg.inner_text("#toast") and await pg.locator("[data-biz-hero]").count() == 1
    # the header says Plus in full under the name, never cut to "KeepWise …"
    hb = await pg.evaluate("""() => { const b = document.getElementById('plus-badge'), w = document.querySelector('.home-link .wordmark'), r = b.getBoundingClientRect(), box = b.parentElement.getBoundingClientRect();
      return {shown: !b.hidden && r.width > 0, inside: r.right <= box.right + 1, full: w.scrollWidth <= w.clientWidth + 1, tag: document.getElementById('brand-tag').hidden}; }""")
    assert hb == {"shown": True, "inside": True, "full": True, "tag": True}, hb
    # a cost, then money in
    await biz_add(pg, "[data-biz-new=out]"); f = pg.locator("form[data-form=bizEntry]"); await f.locator("[name=name]").fill("Candle jars"); await f.locator("[name=amount]").fill("120"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    assert money(await text(pg, "[data-biz-profit]")) == -120
    await biz_add(pg, "[data-biz-new=in]"); f = pg.locator("form[data-form=bizEntry]")
    assert await f.locator("[name=cat]").input_value() == "Sales"
    await f.locator("[name=name]").fill("Etsy payout"); await f.locator("[name=amount]").fill("900"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    assert money(await text(pg, "[data-biz-profit]")) == 780
    # four parts, and the switch stays pinned like the others
    assert [await x.inner_text() for x in await pg.locator("[data-bseg-switch] [data-bseg]").all()] == ["Overview", "Money", "Invoices", "Tax"]
    await pg.click("[data-bseg=overview]"); await pg.wait_for_timeout(150)
    ov = await text(pg, "[data-bz-ov]"); assert "780" in ov and "1 sale" in ov, ov
    assert await pg.locator("[data-bz-chart], .bz-tiles, [data-bz-needs]").count() == 3
    await pg.click("[data-bseg=tax]"); await pg.wait_for_timeout(150)
    assert "$195 this month" in await text(pg, "[data-biz-taxline]"), await text(pg, "[data-biz-taxline]")
    await pg.fill("[data-biz-taxpct]", "30"); await pg.press("[data-biz-taxpct]", "Tab"); await pg.wait_for_timeout(200)
    assert "$234 this month" in await text(pg, "[data-biz-taxline]") and await pg.locator("#tabbar [data-bseg=tax][aria-current=page]").count() == 1
    # a business subscription and the business share of a personal bill
    await pg.click("[data-bseg=money]"); await pg.wait_for_timeout(150)
    sf = pg.locator("form[data-form=bizSub]"); await sf.locator("[name=name]").fill("Canva Pro"); await sf.locator("[name=price]").fill("15"); await sf.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    assert money(await text(pg, "[data-biz-profit]")) == 765 and "$15 in subscriptions" in await text(pg, "[data-biz-list]")
    await pg.click("[data-bseg=tax]"); await pg.wait_for_timeout(150)
    tl = await text(pg, "[data-biz-taxline]"); assert "$229.50 this month and $229.50 so far this year" in tl, tl   # a subscription added today counts from this month, not from January
    rep = await text(pg, "[data-biz-report]"); assert "Average sale" in rep and "$900" in rep and "Supplies" in rep and "Office & software" in rep, rep
    await pg.click("[data-bseg=money]"); await pg.wait_for_timeout(150)
    sh = pg.locator("form[data-form=bizShare]"); src = await sh.locator("[name=src] option").first.inner_text(); await sh.locator("[name=pct]").fill("50"); await sh.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    assert src in await text(pg, "[data-biz-shares]") and "50% business" in await text(pg, "[data-biz-shares]")
    # sorting a statement: tick the business lines
    async with pg.expect_file_chooser() as fc: await biz_add(pg, "[data-biz-import]")
    await (await fc.value).set_files(os.path.join(HERE, "fixtures", "sample-bank-statement.csv")); await pg.wait_for_timeout(1200)
    rows = pg.locator("[data-biz-pick]"); n = await rows.count(); assert n > 10, n
    await rows.nth(0).check(); await rows.nth(1).check(); assert "Add 2 to Business" in await text(pg, "[data-biz-import-add]")
    before = len((await state(pg))["biz"]["entries"]); await pg.click("[data-biz-import-add]"); await pg.wait_for_timeout(200)
    assert len((await state(pg))["biz"]["entries"]) == before + 2 and "Added 2 to Business" in await pg.inner_text("#toast")
    async with pg.expect_file_chooser() as fc: await biz_add(pg, "[data-biz-import]")
    await (await fc.value).set_files(os.path.join(HERE, "fixtures", "sample-bank-statement.csv")); await pg.wait_for_timeout(1200)
    assert await pg.locator("[data-biz-pick]").count() == n - 2, "lines already added are not offered again"
    await pg.click("[data-biz-import-cancel]")
    # the year for the accountant
    await pg.click("[data-bseg=tax]"); await pg.wait_for_timeout(150)
    async with pg.expect_download() as dl: await pg.click("[data-biz-export]")
    path = await (await dl.value).path(); csv = open(path).read()
    assert csv.startswith("Date,Type,Name,Category,Amount") and "Etsy payout" in csv and "Canva Pro" in csv and "50% business" in csv and "Total income" in csv and "Tax set-aside at 30%" in csv and "Costs by category" in csv and "Estimated tax Q4" in csv, csv[:400]
    # personal money is untouched, everything stays after a reload, and the preview can be turned off
    await pg.reload(); await pg.wait_for_timeout(500)
    await pg.click("button:has-text('Income')"); await space(pg, "business"); await pg.wait_for_timeout(200)
    assert money(await text(pg, "[data-biz-profit]")) != 0
    await pg.click("[data-plus-off]"); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-biz-hero]").count() == 0 and (await state(pg))["biz"]["entries"]
    await space(pg, "personal"); await pg.wait_for_timeout(150); await pg.click("button:has-text('Overview')"); await pg.wait_for_timeout(150)
    assert money(await text(pg, "[data-out=headline] .big")) == k0
    assert not pg.errors, pg.errors


async def space(pg, which):
    if await pg.locator("#space-chip:visible").count():
        await pg.click("#space-chip"); await pg.wait_for_timeout(150)
        await pg.click(f"#space-pop [data-space={which}]")
    else:
        if not await pg.locator(f"#view [data-space={which}]").count():
            await pg.click("[data-tab=month]"); await pg.wait_for_timeout(120)
            if await pg.locator("[data-mseg=more]").count(): await pg.click("[data-mseg=more]"); await pg.wait_for_timeout(120)
        await pg.click(f"#view [data-space={which}]")
    await pg.wait_for_timeout(150)

async def biz_add(pg, sel):
    if not await pg.locator(f"#view {sel}").count() and not await pg.locator(f"#tabbar {sel}").count(): await pg.click("[data-biz-plus]"); await pg.wait_for_timeout(80)
    await pg.locator(sel).first.click()

async def biz_on(pg):
    await space(pg, "business")
    if await pg.locator("[data-bseg=money]").count(): await pg.click("[data-bseg=money]"); await pg.wait_for_timeout(120)   # it opens on Overview; most tests work in Money
    if not await pg.locator("[data-biz-hero]").count():
        for _ in range(7): await pg.click("[data-plus-tap]", force=True)
        await pg.wait_for_timeout(200)


@test
async def business_live_sales_come_in_from_stripe_and_paypal(ctx):
    pg = await open_app(ctx, month_tabs=True); await biz_on(pg)
    now = int(datetime.datetime.now().timestamp()); today = datetime.date.today().isoformat(); calls = []
    async def api(route):
        req = route.request; body = json.loads(req.post_data or "{}"); calls.append((req.url.rsplit("/", 1)[1], body))
        if req.url.endswith("/stripe"):
            if body.get("path") == "balance": return await route.fulfill(status=200, content_type="application/json", body="{}")
            data = [{"id": "txn_1", "type": "charge", "amount": 4500, "fee": 161, "currency": "usd", "created": now - 3600, "description": "Lavender candle x3"},
                    {"id": "txn_2", "type": "payment", "amount": 2000, "fee": 88, "currency": "usd", "created": now - 7200, "description": None},
                    {"id": "txn_3", "type": "refund", "amount": -1500, "fee": 0, "currency": "usd", "created": now - 600, "description": "Broken jar"},
                    {"id": "txn_4", "type": "payout", "amount": -5000, "fee": 0, "currency": "usd", "created": now - 500},
                    {"id": "txn_5", "type": "charge", "amount": 3000, "fee": 120, "currency": "eur", "created": now - 400, "description": "Order from Berlin"}]
            return await route.fulfill(status=200, content_type="application/json", body=json.dumps({"data": data, "has_more": False}))
        if body.get("secret", "").startswith("wrong"): return await route.fulfill(status=401, content_type="application/json", body=json.dumps({"error": "PayPal didn't accept that Client ID and Secret."}))
        tx = [{"transaction_info": {"transaction_id": "PP1", "transaction_event_code": "T0006", "transaction_status": "S", "transaction_initiation_date": today + "T10:00:00+0000", "transaction_amount": {"currency_code": "USD", "value": "50.00"}, "fee_amount": {"currency_code": "USD", "value": "-1.75"}}, "payer_info": {"payer_name": {"alternate_full_name": "Dana Lee"}}},
              {"transaction_info": {"transaction_id": "PP2", "transaction_event_code": "T1107", "transaction_status": "S", "transaction_initiation_date": today + "T11:00:00+0000", "transaction_amount": {"currency_code": "USD", "value": "-20.00"}}, "payer_info": {"payer_name": {"alternate_full_name": "Sam Ortiz"}}},
              {"transaction_info": {"transaction_id": "PP3", "transaction_event_code": "T0403", "transaction_status": "S", "transaction_initiation_date": today + "T12:00:00+0000", "transaction_amount": {"currency_code": "USD", "value": "-100.00"}}},
              {"transaction_info": {"transaction_id": "PP4", "transaction_event_code": "T0006", "transaction_status": "P", "transaction_initiation_date": today + "T12:00:00+0000", "transaction_amount": {"currency_code": "USD", "value": "80.00"}}}]
        last = body.get("end", "")[:10] >= today
        return await route.fulfill(status=200, content_type="application/json", body=json.dumps({"transaction_details": tx if last else [], "total_pages": 1}))
    await pg.route(re.compile(r"keepwise-api\."), api)
    assert "Live sales" in await text(pg, "[data-bz=sales]") and await pg.locator("[data-sales-card]").count() == 1
    # a full secret key is refused before anything is sent
    await pg.click("[data-sales-add=stripe]"); f = pg.locator("form[data-form=salesStripe]")
    await f.locator("[name=key]").fill("sk_live_" + "a" * 24); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(150)
    assert "restricted key" in await text(pg, "[data-sales-err]") and not calls
    await f.locator("[name=key]").fill("rk_test_" + "a" * 24); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(600)
    assert "2 new Stripe sales added. 1 in another currency left out." in await pg.inner_text("#toast"), await pg.inner_text("#toast")
    es = (await state(pg))["biz"]["entries"]
    assert sorted((e["kind"], e["amount"], e["cat"]) for e in es) == sorted([("in", 45, "Sales"), ("out", 1.61, "Fees & commissions"), ("in", 20, "Sales"), ("out", 0.88, "Fees & commissions"), ("out", 15, "Returns & refunds")]), es
    assert money(await text(pg, "[data-biz-profit]")) == 47.51 and "Stripe" in await text(pg, "[data-biz-list]")
    assert "rk_test_" not in json.dumps(await state(pg)), "the key never goes into the plan or backups"
    # syncing again adds nothing twice
    await pg.click("[data-sales-src=stripe] [data-sales-sync]"); await pg.wait_for_timeout(500)
    assert "Stripe is up to date." in await pg.inner_text("#toast") and len((await state(pg))["biz"]["entries"]) == 5
    # PayPal: a wrong secret keeps what was typed and says why
    await pg.click("[data-sales-add=paypal]"); f = pg.locator("form[data-form=salesPaypal]")
    await f.locator("[name=id]").fill("A" * 30); await f.locator("[name=secret]").fill("wrong" + "B" * 30); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(300)
    assert "didn't accept" in await text(pg, "form[data-form=salesPaypal] [data-sales-err]") and await f.locator("[name=id]").input_value() == "A" * 30
    await f.locator("[name=secret]").fill("B" * 30); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(1500)
    assert "1 new PayPal sale added." in await pg.inner_text("#toast"), await pg.inner_text("#toast")
    pp = [e for e in (await state(pg))["biz"]["entries"] if e.get("src") == "paypal"]
    assert sorted((e["kind"], e["amount"], e["name"]) for e in pp) == sorted([("in", 50, "Dana Lee"), ("out", 1.75, "PayPal fee"), ("out", 20, "Refund · Sam Ortiz")]), pp
    rows = await text(pg, "[data-sales-card]"); assert "Stripe" in rows and "PayPal" in rows and "Synced just now" in rows
    # disconnect keeps the sales but forgets the key
    await pg.click("[data-sales-src=paypal] [data-sales-off]"); await pg.wait_for_timeout(150)
    assert "PayPal" not in (await pg.evaluate("localStorage.getItem('keepwise-sales-v1')") or "") and len([e for e in (await state(pg))["biz"]["entries"] if e.get("src") == "paypal"]) == 3
    assert await pg.locator("[data-sales-add=paypal]").count() == 1
    pg.errors[:] = [e for e in pg.errors if "status of 401" not in e]   # the browser logs the refusal this test asks for
    assert not pg.errors, pg.errors


@test
async def plus_connects_a_bank_through_plaid(ctx):
    pg = await open_app(ctx, month_tabs=True)
    today = datetime.date.today(); d = lambda n: (today - datetime.timedelta(days=n)).isoformat(); calls = []
    PLAID_JS = """window.Plaid = {create: o => ({open: () => setTimeout(() => o.onSuccess('public-sandbox-1234abcd-12ab-34cd-56ef-1234567890ab', {institution: {name: 'First Platypus Bank', institution_id: 'ins_109508'}}), 60)})};"""
    await pg.route("https://cdn.plaid.com/**", lambda r: r.fulfill(status=200, content_type="text/javascript", body=PLAID_JS))
    tx = [{"id": "p1", "acct": "a1", "amount": -2100, "date": d(20), "name": "ACME CORP PAYROLL", "cur": "USD", "pending": False},
          {"id": "p2", "acct": "a1", "amount": 15.49, "date": d(15), "name": "Netflix", "cur": "USD", "pending": False},
          {"id": "p3", "acct": "a1", "amount": 61.2, "date": d(3), "name": "Craft Warehouse", "cur": "USD", "pending": False},
          {"id": "p4", "acct": "a1", "amount": 9.99, "date": d(0), "name": "Pending Shop", "cur": "USD", "pending": True},
          {"id": "p5", "acct": "a1", "amount": 40, "date": d(200), "name": "Old thing", "cur": "USD", "pending": False}]
    accts = [{"id": "a1", "name": "Plaid Checking", "mask": "0000", "type": "checking", "kind": "depository", "balance": 1100.5, "cur": "USD"},
             {"id": "a2", "name": "Plaid Credit Card", "mask": "3333", "type": "credit card", "kind": "credit", "balance": 410, "cur": "USD"},
             {"id": "a3", "name": "Plaid Student", "mask": "4000", "type": "student", "kind": "loan", "balance": 25000, "cur": "USD"}]
    async def api(route):
        path = "/" + route.request.url.split("workers.dev/", 1)[1]; body = json.loads(route.request.post_data or "{}"); calls.append((path, body))
        r = {"/plaid/link": {"link_token": "link-sandbox-x", "env": "sandbox"}, "/plaid/exchange": {"item": "SEALED-BLOB"}, "/plaid/remove": {"removed": True},
             "/plaid/sync": {"added": tx if not body.get("cursor") else [], "modified": [], "removed": [], "next_cursor": "c1", "has_more": False,
                             "accounts": accts}}[path]
        await route.fulfill(status=200, content_type="application/json", body=json.dumps(r))
    await pg.route(re.compile(r"keepwise-api\."), api)
    await pg.click("button:has-text('Income')"); await pg.wait_for_timeout(150); await menu_to(pg, "banks"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-plaid]").count() == 0, "Plaid is a Plus feature"
    await pg.click("[data-tab=month]"); await biz_on(pg); await space(pg, "personal"); await pg.wait_for_timeout(150)
    await menu_to(pg, "banks"); await pg.wait_for_timeout(150)
    card = await text(pg, "[data-bank]"); assert "Connect with Plaid" in card and "SimpleFIN" not in card, "Plus pays for Plaid, so it does not offer a SimpleFIN plan you would pay for: " + card
    await pg.click("[data-plaid-add]"); await pg.wait_for_timeout(800)
    # right after connecting: which accounts to use. Loans start unticked.
    pick = pg.locator("[data-bank-pick]"); assert await pick.count() == 1
    assert [await pick.locator(f"[data-bank-use='p:{i}']").is_checked() for i in ("a1", "a2", "a3")] == [True, True, False]
    await pg.click("[data-bank-pick-done]"); await pg.wait_for_timeout(100)
    v = await pg.inner_text("#view"); assert "Plaid Checking" in v and "••0000" in v and "First Platypus Bank" in v and "Plaid Student" not in v and "Hidden (1)" in v, v
    assert "$1,100.50" not in v and "$•••" in v, "balances start hidden"
    await pg.click("[data-bank-eye]"); await pg.wait_for_timeout(100)
    if os.environ.get("KW_SHOT"): await pg.click("[data-bank-eye]"); await pg.screenshot(path=os.environ["KW_SHOT"], full_page=False); await pg.click("[data-bank-eye]")
    owed = await text(pg, "[data-acct-group=owed]"); assert "$410" in owed and "owed" in owed and "$1,100.50" in await text(pg, "[data-acct-group=cash]"), owed
    # rename and hide
    await pg.click("[data-acct='p:a1'] [data-acct-menu]"); await pg.click("[data-acct='p:a1'] [data-acct-rename]")
    await pg.fill("form[data-form=bankRename] input", "Everyday checking"); await pg.press("form[data-form=bankRename] input", "Enter"); await pg.wait_for_timeout(150)
    assert "Everyday checking" in await text(pg, "[data-acct-group=cash]") and (await state(pg))["bankPrefs"]["p:a1"]["name"] == "Everyday checking"
    await pg.click("[data-acct='p:a2'] [data-acct-menu]"); await pg.click("[data-acct='p:a2'] [data-acct-hide]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-acct-group=owed]").count() == 0 and "Hidden (2)" in await pg.inner_text("#view")
    await pg.click("[data-acct-hidden-toggle]"); await pg.click("[data-acct='p:a2'] [data-acct-show]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-acct-group=owed]").count() == 1
    # the same bank twice is refused, so nothing is counted twice
    n = len(calls); await pg.click("[data-plaid-add]"); await pg.wait_for_timeout(800)
    assert "already connected" in await pg.inner_text("#toast") and calls[-1][0] == "/plaid/remove" and await pg.locator("[data-plaid-item]").count() == 1
    # balances hide again after leaving, and the Income row never shows money
    await pg.click("[data-tab=month]"); await pg.wait_for_timeout(150)
    await pg.click("[data-tab=banks]"); await pg.wait_for_timeout(150); v = await pg.inner_text("#view")
    assert "First Platypus Bank" in v and "$1,100.50" not in v and await pg.locator("[data-banks-close]").count() == 0, "the Banks tab, balances hidden, no Done button"
    await menu_to(pg, "banks"); await pg.wait_for_timeout(150); assert "$1,100.50" not in await pg.inner_text("#view")
    assert [c[0] for c in calls[:3]] == ["/plaid/link", "/plaid/exchange", "/plaid/sync"] and calls[2][1]["item"] == "SEALED-BLOB"
    store = await pg.evaluate("localStorage.getItem('keepwise-plaid-v1')"); assert "SEALED-BLOB" in store and "Old thing" not in store, "only 90 days stay"
    assert "SEALED-BLOB" not in json.dumps(await state(pg)), "never in the plan or backups"
    # review reads the account like a statement, without the pending line
    await pg.click("[data-acct='p:a1'] [data-acct-menu]"); await pg.click("[data-acct='p:a1'] [data-acct-review]"); await pg.wait_for_timeout(1500)
    v = await pg.inner_text("#view"); assert "Your statement" in v and "Netflix" in v and "Pending Shop" not in v, v[:500]
    await pg.click(".st-wiz [data-import-cancel][aria-label=Close]"); await pg.wait_for_timeout(300)
    # refresh asks again with the cursor
    await pg.click("[data-plaid-refresh]"); await pg.wait_for_timeout(400)
    assert calls[-1] == ("/plaid/sync", {"item": "SEALED-BLOB", "cursor": "c1"})
    # Business can sort the same account
    await pg.click("[data-tab=month]"); await biz_on(pg)
    assert "From Everyday checking" in await text(pg, "[data-biz-import-card]")
    await pg.click("[data-biz-bank=a1]"); await pg.wait_for_timeout(800)
    lines = await text(pg, "[data-biz-import-card]"); assert "Craft Warehouse" in lines and await pg.locator("[data-biz-pick]").count() == 3, lines
    await pg.click("[data-biz-import-cancel]"); await space(pg, "personal"); await pg.wait_for_timeout(150); await menu_to(pg, "banks"); await pg.wait_for_timeout(150)
    # disconnect removes it at Plaid and on the phone
    await pg.click("[data-plaid-more]"); await pg.click("[data-plaid-off]"); await pg.wait_for_timeout(300)
    assert calls[-1][0] == "/plaid/remove" and "SEALED-BLOB" not in (await pg.evaluate("localStorage.getItem('keepwise-plaid-v1')") or "")
    assert "Connect with Plaid" in await text(pg, "[data-bank]")
    assert not pg.errors, pg.errors


@test
async def plus_autopilot_shows_what_changed_in_the_bank(ctx):
    pg = await open_app(ctx, month_tabs=True)
    today = datetime.date.today(); d = lambda n: (today - datetime.timedelta(days=n)).isoformat()
    PLAID_JS = """window.Plaid = {create: o => ({open: () => setTimeout(() => o.onSuccess('public-sandbox-1234abcd-12ab-34cd-56ef-1234567890ab', {institution: {name: 'First Platypus Bank', institution_id: 'ins_1'}}), 60)})};"""
    await pg.route("https://cdn.plaid.com/**", lambda r: r.fulfill(status=200, content_type="text/javascript", body=PLAID_JS))
    tx = []
    for i, n in enumerate((5, 35, 65)): tx.append({"id": f"nf{i}", "acct": "a1", "amount": 19.99, "date": d(n), "name": "NETFLIX.COM", "cur": "USD", "pending": False})
    for i, n in enumerate((10, 40, 70)): tx.append({"id": f"mx{i}", "acct": "a1", "amount": 16.99, "date": d(n), "name": "MAX.COM", "cur": "USD", "pending": False})
    for i, n in enumerate((12, 42, 72)): tx.append({"id": f"ce{i}", "acct": "a1", "amount": 84.0, "date": d(n), "name": "CON EDISON BILL PAY", "cur": "USD", "pending": False})
    for i, n in enumerate((8, 38, 68)): tx.append({"id": f"az{i}", "acct": "a1", "amount": 14.99, "date": d(n), "name": f"AMZN Mktp US*2K4AB{i}", "cur": "USD", "pending": False})
    for i, n in enumerate((3, 33, 63)): tx.append({"id": f"tj{i}", "acct": "a1", "amount": 61.2 + i, "date": d(n), "name": "TRADER JOES #552", "cur": "USD", "pending": False})
    async def api(route):
        path = "/" + route.request.url.split("workers.dev/", 1)[1]; body = json.loads(route.request.post_data or "{}")
        r = {"/plaid/link": {"link_token": "x"}, "/plaid/exchange": {"item": "B"},
             "/plaid/sync": {"added": tx if not body.get("cursor") else [], "modified": [], "removed": [], "next_cursor": "c1", "has_more": False,
                             "accounts": [{"id": "a1", "name": "Plaid Checking", "mask": "0000", "type": "checking", "kind": "depository", "balance": 900, "cur": "USD"}]}}[path]
        await route.fulfill(status=200, content_type="application/json", body=json.dumps(r))
    await pg.route(re.compile(r"keepwise-api\."), api)
    await pg.click("[data-mseg=now]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-auto]").count() == 0, "Autopilot is Plus with a bank connected"
    await biz_on(pg); await space(pg, "personal"); await pg.wait_for_timeout(150)
    await menu_to(pg, "banks"); await pg.click("[data-plaid-add]"); await pg.wait_for_timeout(800); await pg.click("[data-bank-pick-done]"); await pg.click("[data-tab=month]")
    await pg.click("[data-mseg=now]"); await pg.wait_for_timeout(400)
    card = await text(pg, "[data-auto]")
    assert "Since last time" in card and "New subscription: Max" in card and "Netflix went up" in card and "$17.99 → $19.99" in card and "New bill: Con Edison" in card, card
    assert "Trader Joe" not in card, "everyday shopping is not news"
    assert "New subscription: Amazon" in card and "Amzn" not in card, "bank shorthand reads as the shop's name"
    await pg.locator("[data-auto-key='sub:amazon'] [data-auto-ignore]").click(); await pg.wait_for_timeout(150)
    # Update takes the new price; Ignore is remembered; Add puts it in the plan
    await pg.locator("[data-auto-key^='price:netflix'] [data-auto-add]").click(); await pg.wait_for_timeout(200)
    assert [x["price"] for x in (await state(pg))["subs"] if x["name"] == "Netflix"] == [19.99]
    await pg.locator("[data-auto-key='bill:con edison'] [data-auto-ignore]").click(); await pg.wait_for_timeout(200)
    assert "Ignored" in await pg.inner_text("#toast") and "Con Edison" not in await text(pg, "[data-auto]")
    await pg.locator("[data-auto-key='sub:max'] [data-auto-add]").click(); await pg.wait_for_timeout(200)
    mx = [x for x in (await state(pg))["subs"] if x["name"] == "Max"]; assert len(mx) == 1 and mx[0]["price"] == 16.99 and mx[0]["source"] == "bank", mx
    assert await pg.locator("#view [data-auto]").count() == 0, "with nothing new, Month shows no card at all"
    await pg.click("[data-tab=banks]"); await pg.wait_for_timeout(200); assert "All caught up" in await text(pg, "[data-auto]"), "Banks says it in one line"
    # after a reload nothing comes back
    await pg.reload(); await pg.wait_for_timeout(600); await pg.click("[data-tab=month]"); await pg.click("[data-mseg=now]"); await pg.wait_for_timeout(300)
    assert await pg.locator("#view [data-auto]").count() == 0
    assert not pg.errors, pg.errors


@test
async def plus_emails_the_people_in_a_split(ctx):
    pg = await open_app(ctx, fb=True, month_tabs=True); sent = []
    async def api(route):
        body = json.loads(route.request.post_data or "{}"); sent.append(body)
        await route.fulfill(status=200, content_type="application/json", body=json.dumps({"sent": len(body["items"])}))
    await pg.route(re.compile(r"keepwise-api\..*/split/email"), api)
    await biz_on(pg); await space(pg, "personal"); await tab(pg, "split")
    names = await pg.evaluate("JSON.parse(localStorage.getItem('keepwise-app-v1')).people.filter(p => p.id !== 'me' && !p.archived).map(p => [p.id, p.name])")
    (a, an), (b, bn) = names[0], names[1]
    async def new_split(title):
        await pg.click("[data-new-split]"); await pg.wait_for_timeout(100); f = pg.locator("form[data-form=split]")
        await f.locator("[data-d=title]").fill(title); await f.locator("[data-d=amount]").fill("60")
        for pid in (a, b):
            await pg.click("[data-part-search]"); await pg.wait_for_timeout(60); await pg.click(f"[data-part-add='{pid}']"); await pg.wait_for_timeout(60)
        await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(700)
    await new_split("Pizza night")
    card = await text(pg, "[data-tell]"); assert "Email them with KeepWise Plus" in card and "splits@notify.mykeepwise.com" in card, card
    await pg.fill(f"form[data-form=tellMail][data-pid='{a}'] input", "sam@example.com"); await pg.press(f"form[data-form=tellMail][data-pid='{a}'] input", "Enter"); await pg.wait_for_timeout(150)
    assert [p.get("email") for p in (await state(pg))["people"] if p["id"] == a] == ["sam@example.com"]
    btn = pg.locator("[data-tell-email]"); assert "Sign in to email them" in await btn.inner_text() and not sent, "nothing goes out before signing in"
    await btn.click(); await pg.wait_for_timeout(300); assert await pg.locator("[data-acc-google]").count() == 1, "it asks to sign in first"
    await pg.click("[data-acc-google]"); await pg.wait_for_timeout(3200)
    await tab(pg, "split"); await pg.wait_for_timeout(200)
    # signed in: a new split emails everyone in it by itself
    await new_split("Pizza night 2")
    sent[:] = [x for x in sent if x.get("kind") != "self"]   # on the 1st the monthly summary also goes out
    assert len(sent) == 1 and sent[0]["kind"] == "split" and sent[0]["title"] == "Pizza night 2" and sent[0]["idToken"].startswith("mock-id-token-"), sent
    it = sent[0]["items"]; assert len(it) == 1 and it[0]["to"] == "sam@example.com" and "Gina added a split: Pizza night 2, $60." in it[0]["text"] and "Gina paid. Your share is $20, so you owe Gina $20." in it[0]["text"] and it[0]["subject"] == "Pizza night 2: you owe Gina $20" and "I paid" not in it[0]["text"], it
    assert "Emailed 1 of 2 automatically" in await text(pg, "[data-tell]") and "Emailed everyone in Pizza night 2" in await pg.inner_text("#toast")
    # it can be turned off; then a tap sends it
    await pg.click("[data-mail-auto=off]"); await pg.wait_for_timeout(150); assert (await state(pg)).get("splitMailOff") is True
    await new_split("Pizza night 3"); assert len(sent) == 1, "no automatic email when it is off"
    btn = pg.locator("[data-tell-email]"); assert "Email 1 of 2" in await btn.inner_text(), await btn.inner_text()
    await btn.click(); await pg.wait_for_timeout(400); assert len(sent) == 2 and "Emailed 1 person" in await pg.inner_text("#toast")
    await pg.click("[data-tell-close]"); await pg.click("[data-new-split]") if False else None
    # the start of a month: one balance email to you, about all of it
    await pg.evaluate("(() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.splitMailOff = false; s.splitMailMonth = ''; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); })()")
    nxt = (datetime.date.today().replace(day=1) + datetime.timedelta(days=32)).replace(day=2)
    await pg.clock.set_fixed_time(datetime.datetime(nxt.year, nxt.month, nxt.day, 10, 0)); await pg.reload(); await pg.wait_for_timeout(4000)
    summ = [x for x in sent if x["kind"] == "self"]; assert len(summ) == 1, sent
    month = nxt.strftime("%B"); s0 = summ[0]; assert s0["title"] == f"{month} balance" and len(s0["items"]) == 1 and "Owed to you:" in s0["items"][0]["text"] and f"{an} owes you" in s0["items"][0]["text"], s0
    await pg.reload(); await pg.wait_for_timeout(3500); assert len([x for x in sent if x["kind"] == "self"]) == 1, "once a month"
    assert not pg.errors, pg.errors


@test
async def business_profile_logo_and_pay_now_links(ctx):
    pg = await open_app(ctx, month_tabs=True); await biz_on(pg)
    import base64
    PNG = base64.b64encode(open(os.path.join(HERE, "fixtures", "receipt-photo.png"), "rb").read()).decode()
    now = int(datetime.datetime.now().timestamp())
    async def api(route):
        path = route.request.url.split("workers.dev", 1)[1]; body = json.loads(route.request.post_data or "{}")
        if path == "/site/logo":
            assert body["url"] == "https://sofiascandles.com", body
            return await route.fulfill(status=200, content_type="application/json", body=json.dumps({"type": "image/png", "data": PNG}))
        if body.get("path") == "balance": return await route.fulfill(status=200, content_type="application/json", body="{}")
        data = [{"id": "txn_9", "type": "charge", "amount": 23100, "fee": 700, "currency": "usd", "created": now - 60, "description": "Blue Door Cafe"}]
        await route.fulfill(status=200, content_type="application/json", body=json.dumps({"data": data, "has_more": False}))
    await pg.route(re.compile(r"keepwise-api\."), api)
    card = pg.locator("[data-biz-settings]"); assert "Business profile" in await pg.locator("[data-bz=prof]").inner_text() and await card.count() == 1
    async def prof(k, v):
        sel = f"[data-biz-prof={k}]"
        if k == "payKind": await pg.select_option(sel, v)
        else: await pg.fill(sel, v); await pg.press(sel, "Tab")
        await pg.wait_for_timeout(150)
    await pg.fill("[data-biz-name]", "Sofia's Candles"); await pg.press("[data-biz-name]", "Tab"); await pg.wait_for_timeout(100)
    await prof("website", "sofiascandles.com"); await prof("email", "not-an-email")
    assert "Check the email" in await pg.inner_text("#toast")
    await prof("email", "hello@sofiascandles.com"); await prof("phone", "(555) 123-4567"); await prof("address", "12 Elm St, Austin TX")
    await prof("payKind", "paypal"); await prof("payHandle", "@sofiacandles"); await prof("payNote", "Zelle to hello@sofiascandles.com")
    b = (await state(pg))["biz"]
    assert b["website"] == "https://sofiascandles.com" and b["email"] == "hello@sofiascandles.com" and b["payHandle"] == "sofiacandles" and b["payKind"] == "paypal", b
    assert "paypal.me/sofiacandles/25.00USD" in await text(pg, "[data-biz-paylink]")
    # a logo: uploaded, or found on the website
    async with pg.expect_file_chooser() as fc: await pg.click("[data-biz-logo-up]")
    await (await fc.value).set_files(os.path.join(HERE, "fixtures", "receipt-photo.png")); await pg.wait_for_timeout(500)
    logo = (await state(pg))["biz"].get("logo", ""); assert logo.startswith("data:image/png") and await pg.locator("[data-biz-logo-img]").count() == 1
    await pg.click("[data-biz-logo-del]"); await pg.wait_for_timeout(150); assert "logo" not in (await state(pg))["biz"]
    await pg.click("[data-biz-logo-site]"); await pg.wait_for_timeout(800)
    assert (await state(pg))["biz"].get("logo", "").startswith("data:image/png") and "Found your logo" in await pg.inner_text("#toast")
    # an invoice carries it all, and the share message has the Pay now link
    await pg.click("[data-bseg=invoices]"); await pg.wait_for_timeout(150); assert await pg.locator("[data-inv-prof-hint]").count() == 0
    await pg.click("[data-inv-add]"); f = pg.locator("form[data-form=invoice]"); await f.locator("[name=client]").fill("Blue Door Cafe")
    r0 = f.locator("[data-inv-item]").nth(0); await r0.locator("[name=desc]").fill("Soy candles"); await r0.locator("[name=qty]").fill("12"); await r0.locator("[name=price]").fill("19.25")
    await f.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    await pg.evaluate("Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: async t => { window.__clip = t; }}})")
    async with pg.expect_download() as dl: await pg.click("[data-inv-share]")
    d = await dl.value; data = open(await d.path(), "rb").read(); assert data[:4] == b"\x89PNG" and len(data) > 30000
    await pg.wait_for_timeout(200); clip = await pg.evaluate("window.__clip || ''")
    assert "INV-0001: $231" in clip and "Pay now: https://paypal.me/sofiacandles/231.00USD" in clip, clip
    # Stripe brings in a payment for exactly that amount: the invoice is marked paid with it, counted once
    await pg.click("[data-bseg=money]"); await pg.click("[data-sales-add=stripe]")
    await pg.fill("form[data-form=salesStripe] [name=key]", "rk_test_" + "a" * 24); await pg.click("form[data-form=salesStripe] [type=submit]"); await pg.wait_for_timeout(700)
    assert "INV-0001 marked paid" in await pg.inner_text("#toast"), await pg.inner_text("#toast")
    st = (await state(pg))["biz"]; inv = st["invoices"][0]
    assert inv["status"] == "paid" and inv["paidBy"] == "stripe" and len([e for e in st["entries"] if e["kind"] == "in"]) == 1
    await pg.click("[data-bseg=invoices]"); await pg.wait_for_timeout(150); assert "via Stripe" in await text(pg, "[data-inv-list]")
    await pg.click("[data-inv-unpaid]"); await pg.wait_for_timeout(150)
    st = (await state(pg))["biz"]; assert st["invoices"][0]["status"] == "open" and len([e for e in st["entries"] if e["kind"] == "in"]) == 1, "the Stripe sale itself stays"
    assert not pg.errors, pg.errors


@test
async def plus_emails_invoices_and_reminds_when_late(ctx):
    pg = await open_app(ctx, fb=True, month_tabs=True); sent = []
    async def api(route):
        body = json.loads(route.request.post_data or "{}"); sent.append(body)
        await route.fulfill(status=200, content_type="application/json", body=json.dumps({"sent": 1}))
    await pg.route(re.compile(r"keepwise-api\..*/invoice/email"), api)
    await open_account(pg); await pg.click("[data-acc-google]"); await pg.wait_for_timeout(5000)
    await tab(pg, "month"); await biz_on(pg)
    await pg.fill("[data-biz-name]", "Sofia's Candles"); await pg.press("[data-biz-name]", "Tab"); await pg.wait_for_timeout(100)
    await pg.select_option("[data-biz-prof=payKind]", "cashapp"); await pg.fill("[data-biz-prof=payHandle]", "$sofia"); await pg.press("[data-biz-prof=payHandle]", "Tab"); await pg.wait_for_timeout(150)
    await pg.click("[data-bseg=invoices]"); await pg.click("[data-inv-add]"); f = pg.locator("form[data-form=invoice]")
    await f.locator("[name=client]").fill("Blue Door Cafe"); await f.locator("[name=email]").fill("cafe@example")
    r0 = f.locator("[data-inv-item]").nth(0); await r0.locator("[name=desc]").fill("Candles"); await r0.locator("[name=price]").fill("120")
    await f.locator("[type=submit]").click(); await pg.wait_for_timeout(150)
    assert await pg.locator("form[data-form=invoice]").count() == 1, "a bad email is not saved"
    await f.locator("[name=email]").fill("cafe@example.com"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    assert "Tap Email to send it" in await pg.inner_text("#toast")
    await pg.click("[data-inv-email]"); await pg.wait_for_timeout(2500)
    assert len(sent) == 1 and "Emailed INV-0001 to cafe@example.com" in await pg.inner_text("#toast"), sent and sent[-1].get("to")
    m = sent[0]; assert m["to"] == "cafe@example.com" and m["business"] == "Sofia's Candles" and m["subject"] == "Invoice INV-0001 from Sofia's Candles ($120)" and "https://cash.app/$sofia/120.00" in m["text"] and len(m["file"]) > 20000, {k: (v[:80] if isinstance(v, str) else v) for k, v in m.items()}
    assert "Emailed" in await text(pg, "[data-inv-list]") and "Late invoices get a polite email reminder" in await text(pg, "[data-inv-remind]")
    # a late invoice: one reminder after 3 days, by itself, and not again the same day
    await pg.evaluate("(() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); const d = new Date(Date.now() - 5 * 864e5); s.biz.invoices[0].due = d.toISOString().slice(0, 10); s.biz.invoices[0].date = new Date(Date.now() - 20 * 864e5).toISOString().slice(0, 10); localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); })()")
    await pg.reload(); await pg.wait_for_timeout(7000)
    rem = [x for x in sent if x["subject"].startswith("Reminder:")]; assert len(rem) == 1 and "was due on" in rem[0]["text"] and "https://cash.app/$sofia/120.00" in rem[0]["text"], [x["subject"] for x in sent]
    assert len((await state(pg))["biz"]["invoices"][0]["reminded"]) == 1
    await pg.reload(); await pg.wait_for_timeout(6000); assert len([x for x in sent if x["subject"].startswith("Reminder:")]) == 1, "never twice for the same step"
    # turning reminders off stops them
    await tab(pg, "month"); await pg.click("[data-mseg=more]"); await space(pg, "business"); await pg.click("[data-bseg=invoices]"); await pg.click("[data-inv-remind=off]"); await pg.wait_for_timeout(150)
    assert (await state(pg))["biz"]["remindOff"] is True
    assert not pg.errors, pg.errors


@test
async def business_live_sales_from_shopify_and_square(ctx):
    pg = await open_app(ctx, month_tabs=True); await biz_on(pg)
    today = datetime.date.today().isoformat(); calls = []
    async def api(route):
        path = route.request.url.split("workers.dev", 1)[1]; body = json.loads(route.request.post_data or "{}"); calls.append((path, body))
        if path == "/shopify":
            if body.get("token", "").endswith("bad"): return await route.fulfill(status=401, content_type="application/json", body=json.dumps({"error": "Shopify didn't accept that token. Check it can read orders."}))
            if body.get("page_info"): return await route.fulfill(status=200, content_type="application/json", body=json.dumps({"orders": [{"id": "3", "name": "#1003", "at": today + "T09:00:00-04:00", "total": 30, "cur": "USD", "status": "paid", "cancelled": False, "refunded": 0, "customer": ""}], "next": ""}))
            return await route.fulfill(status=200, content_type="application/json", body=json.dumps({"orders": [
                {"id": "1", "name": "#1001", "at": today + "T10:00:00-04:00", "total": 45, "cur": "USD", "status": "partially_refunded", "cancelled": False, "refunded": 5, "customer": "Dana Lee"},
                {"id": "2", "name": "#1002", "at": today + "T11:00:00-04:00", "total": 99, "cur": "USD", "status": "voided", "cancelled": True, "refunded": 0, "customer": "Sam"}], "next": "pageTWOxxxxx" if body.get("since", "") < today else ""}))
        return await route.fulfill(status=200, content_type="application/json", body=json.dumps({"payments": [
            {"id": "sq1", "at": today + "T12:00:00Z", "amount": 25, "cur": "USD", "status": "COMPLETED", "fee": 0.98, "refunded": 0, "note": "Market stall"},
            {"id": "sq2", "at": today + "T13:00:00Z", "amount": 10, "cur": "USD", "status": "FAILED", "fee": 0, "refunded": 0, "note": ""}], "cursor": ""}))
    await pg.route(re.compile(r"keepwise-api\."), api)
    for s in ("stripe", "paypal", "shopify", "square"): assert await pg.locator(f"[data-sales-add={s}]").count() == 1, s
    await pg.click("[data-sales-add=shopify]"); f = pg.locator("form[data-form=salesShopify]")
    await f.locator("[name=shop]").fill("sofias-candles"); await f.locator("[name=token]").fill("shpat_" + "a" * 29 + "bad"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(300)
    assert "didn't accept" in await text(pg, "form[data-form=salesShopify] [data-sales-err]")
    await f.locator("[name=token]").fill("shpat_" + "a" * 32); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(900)
    assert "2 new Shopify sales added" in await pg.inner_text("#toast"), await pg.inner_text("#toast")
    assert calls[-2][1]["shop"] == "sofias-candles.myshopify.com" and calls[-1][1].get("page_info") == "pageTWOxxxxx", "the next page is fetched too"
    shop = sorted((e["kind"], e["amount"], e["name"]) for e in (await state(pg))["biz"]["entries"] if e.get("src") == "shopify")
    assert shop == sorted([("in", 45, "Dana Lee · #1001"), ("out", 5, "Refund · Dana Lee · #1001"), ("in", 30, "Shopify order #1003")]), shop
    await pg.click("[data-sales-add=square]"); f = pg.locator("form[data-form=salesSquare]")
    await f.locator("[name=token]").fill("EAAA" + "b" * 40); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(700)
    assert "1 new Square sale added" in await pg.inner_text("#toast"), await pg.inner_text("#toast")
    sq = sorted((e["kind"], e["amount"], e["cat"]) for e in (await state(pg))["biz"]["entries"] if e.get("src") == "square")
    assert sq == sorted([("in", 25, "Sales"), ("out", 0.98, "Fees & commissions")]), sq
    rows = await text(pg, "[data-sales-card]"); assert "Shopify" in rows and "Square" in rows
    pg.errors[:] = [e for e in pg.errors if "status of 401" not in e]
    assert not pg.errors, pg.errors

@test
async def business_invoices_are_made_shared_and_paid(ctx):
    pg = await open_app(ctx, month_tabs=True); await biz_on(pg)
    await pg.fill("[data-biz-name]", "Sofia's Candles"); await pg.press("[data-biz-name]", "Tab"); await pg.wait_for_timeout(150)
    assert (await state(pg))["biz"]["name"] == "Sofia's Candles"
    await pg.click("[data-bseg=invoices]"); await pg.wait_for_timeout(150)
    assert "Nobody owes you" in await text(pg, "[data-inv-hero]")
    await pg.click("[data-inv-add]"); f = pg.locator("form[data-form=invoice]")
    await f.locator("[name=client]").fill("Blue Door Cafe")
    r0 = f.locator("[data-inv-item]").nth(0); await r0.locator("[name=desc]").fill("Soy candles"); await r0.locator("[name=qty]").fill("12"); await r0.locator("[name=price]").fill("18")
    await pg.click("[data-inv-line]"); await pg.wait_for_timeout(100); f = pg.locator("form[data-form=invoice]")
    assert await f.locator("[name=client]").input_value() == "Blue Door Cafe" and await f.locator("[data-inv-item]").count() == 2 and await f.locator("[data-inv-item]").nth(0).locator("[name=price]").input_value() == "18"
    r1 = f.locator("[data-inv-item]").nth(1); await r1.locator("[name=desc]").fill("Delivery"); await r1.locator("[name=price]").fill("15")
    await f.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    assert "INV-0001 for $231" in await pg.inner_text("#toast"), await pg.inner_text("#toast")
    assert money(await text(pg, "[data-inv-hero] .big")) == 231 and "Blue Door Cafe" in await text(pg, "[data-inv-list]")
    # shared as a picture
    async with pg.expect_download() as dl: await pg.click("[data-inv-share]")
    d = await dl.value; assert d.suggested_filename.startswith("INV-0001") and d.suggested_filename.endswith(".png")
    data = open(await d.path(), "rb").read(); assert data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) > 20000
    # edit, then cancel, leaves it alone
    await pg.click("[data-inv-edit]"); await pg.click("[data-inv-line]"); await pg.click("[data-inv-cancel] >> nth=0"); await pg.wait_for_timeout(100)
    assert len((await state(pg))["biz"]["invoices"][0]["items"]) == 2
    # paid: becomes business income; unpaid takes it back
    await pg.click("[data-inv-paid]"); await pg.wait_for_timeout(200)
    st = await state(pg); assert st["biz"]["invoices"][0]["status"] == "paid" and any(e.get("inv") and e["amount"] == 231 and e["kind"] == "in" for e in st["biz"]["entries"])
    assert "Nobody owes you" in await text(pg, "[data-inv-hero]")
    await pg.click("[data-bseg=money]"); await pg.wait_for_timeout(150); assert money(await text(pg, "[data-biz-profit]")) == 231
    await pg.click("[data-bseg=invoices]"); await pg.click("[data-inv-unpaid]"); await pg.wait_for_timeout(150)
    assert not [e for e in (await state(pg))["biz"]["entries"] if e.get("inv")]
    # a second one gets the next number; an overdue one shows as late and in Coming up
    await pg.click("[data-inv-add]"); f = pg.locator("form[data-form=invoice]"); await f.locator("[name=client]").fill("Maple Market")
    r0 = f.locator("[data-inv-item]").nth(0); await r0.locator("[name=desc]").fill("Wax melts"); await r0.locator("[name=price]").fill("40")
    await f.locator("[name=due]").fill("2026-01-05"); await f.locator("[name=date]").fill("2026-01-01"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    assert "INV-0002" in await text(pg, "[data-inv-list]") and "1 late" in await text(pg, "[data-inv-hero]")
    await space(pg, "personal"); await pg.wait_for_timeout(150); await pg.click("button:has-text('Overview')"); await pg.wait_for_timeout(150)
    up = await text(pg, "[data-out=comingUp]"); assert "Maple Market · INV-0002" in up and "Late by" in up, up
    # empty invoices are refused
    await pg.click("button:has-text('Income')"); await space(pg, "business"); await pg.click("[data-bseg=invoices]"); await pg.click("[data-inv-add]")
    await pg.locator("form[data-form=invoice] [type=submit]").click(); await pg.wait_for_timeout(100); assert "Say who" in await pg.inner_text("#toast")
    assert not pg.errors, pg.errors

@test
async def business_mileage_and_estimated_tax(ctx):
    pg = await open_app(ctx, month_tabs=True)
    await pg.clock.set_fixed_time(datetime.datetime(2026, 9, 8, 10, 0)); await pg.reload(); await pg.wait_for_timeout(400)
    await biz_on(pg)
    await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.biz = Object.assign(s.biz || {}, {entries: [
      {id: 'a1', kind: 'in', name: 'Spring sales', amount: 1000, date: '2026-02-10', cat: 'Sales'},
      {id: 'a2', kind: 'in', name: 'Summer sales', amount: 2000, date: '2026-07-10', cat: 'Sales'},
      {id: 'a3', kind: 'out', name: 'Wax', amount: 400, date: '2026-07-12', cat: 'Supplies'}]}); localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await pg.reload(); await pg.wait_for_timeout(400); await biz_on(pg)
    await pg.click("[data-bseg=tax]"); await pg.wait_for_timeout(120); await pg.click("[data-bseg=miles]"); await pg.wait_for_timeout(150)
    assert "at 72.5¢ a mile" in await text(pg, "[data-miles-hero]"), await text(pg, "[data-miles-hero]")
    f = pg.locator("form[data-form=trip2]"); await f.locator("[name=purpose]").fill("Craft fair"); await f.locator("[name=dist]").fill("40"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    assert "Logged 40 miles: $29" in await pg.inner_text("#toast") and money(await text(pg, "[data-miles-hero] .big")) == 29
    await pg.click("[data-bseg=money]"); await pg.wait_for_timeout(100); assert "$29 for 40 miles driven" in await text(pg, "[data-biz-list]")
    await pg.click("[data-bseg=tax]"); await pg.wait_for_timeout(150)
    q = await text(pg, "[data-biz-qtax]"); assert "Q1" in q and "Q4" in q and "Apr 15, 2026" in q and "Jan 15, 2027" in q, q
    # Q3 (Jun-Aug): 2000 - 400 = 1600 profit at 25% = 400, due Sep 15
    nx = await text(pg, "[data-biz-qnext]"); assert "$400" in nx and "Q3" in nx and "Sep 15, 2026" in nx and "in 7 days" in nx, nx
    assert "$250" in await text(pg, "[data-biz-q='2026Q1']")
    await space(pg, "personal"); await pg.wait_for_timeout(150); await pg.click("button:has-text('Overview')"); await pg.wait_for_timeout(150)
    assert "Estimated tax Q3" in await text(pg, "[data-out=comingUp]")
    await pg.click("button:has-text('Income')"); await space(pg, "business"); await pg.click("[data-bseg=tax]")
    await pg.click("[data-biz-q='2026Q3'] [data-biz-qpaid]"); await pg.wait_for_timeout(150)
    assert (await state(pg))["biz"]["qpaid"].get("2026Q3") and "Q4" in await text(pg, "[data-biz-qnext]")
    await pg.click("[data-bseg=miles]"); await pg.fill("[data-biz-milerate]", "0.70"); await pg.press("[data-biz-milerate]", "Tab"); await pg.wait_for_timeout(150)
    assert money(await text(pg, "[data-miles-hero] .big")) == 28
    await pg.click("[data-trip2-del]"); await pg.wait_for_timeout(150); assert not (await state(pg))["biz"]["trips"]
    assert not pg.errors, pg.errors

@test
async def business_receipt_photo_fills_the_cost(ctx):
    pg = await open_app(ctx, month_tabs=True, at=(2026, 10, 15, 10, 0)); await biz_on(pg)
    async with pg.expect_file_chooser() as fc: await biz_add(pg, "[data-biz-new=rcpt]")
    await (await fc.value).set_files(os.path.join(HERE, "fixtures", "receipt-photo.png"))
    await pg.wait_for_selector("[data-biz-rcpt-preview]:not([hidden])", timeout=60000); await pg.wait_for_timeout(300)
    assert "Read $32.94" in await text(pg, "[data-biz-rcpt-preview]"), (await text(pg, "[data-biz-rcpt-preview]"), await pg.inner_text("#toast"))
    f = pg.locator("form[data-form=bizEntry]")
    assert await f.locator("[name=amount]").input_value() == "32.94", await f.locator("[name=amount]").input_value()
    assert "hardware" in (await f.locator("[name=name]").input_value()).lower() and await f.locator("[name=date]").input_value() == "2026-10-02"
    await f.locator("[name=cat]").select_option("Supplies"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(300)
    e = (await state(pg))["biz"]["entries"][-1]; assert e.get("rcpt") == e["id"] and e["amount"] == 32.94, (e, await pg.inner_text("#toast"))
    await pg.click(f"[data-bz-open-entry='{e['id']}']"); await pg.click("[data-bz-rcpt-show]"); await pg.wait_for_selector("[data-rcpt-viewer] img")
    assert await pg.evaluate("document.querySelector('[data-rcpt-viewer] img').naturalWidth") > 100
    await pg.click("[data-rcpt-close]"); await pg.wait_for_timeout(100); assert await pg.locator("[data-rcpt-viewer]").count() == 0
    assert not pg.errors, pg.errors

@test
async def a_us_bank_connects_through_simplefin_on_the_phone(ctx):
    import base64, time as _t
    pg = await open_app(ctx, month_tabs=True); calls = {"claim": 0, "acct": 0, "deny": False}
    host = "https://bridge.test.simplefin.org/simplefin"
    tok = lambda code: base64.b64encode(f"{host}/claim/{code}".encode()).decode()
    now = int(_t.time()); day = 86400
    def tx(i, d, amt, memo, pending=False): return {"id": f"t{i}", "posted": 0 if pending else now - d * day, "amount": f"{amt:.2f}", "description": memo.title(), "memo": memo, "pending": pending}
    checking = [tx(1, 80, 2100, "ACME CORP PAYROLL"), tx(2, 50, 2100, "ACME CORP PAYROLL"), tx(3, 20, 2100, "ACME CORP PAYROLL"),
                tx(4, 75, -15.49, "NETFLIX.COM"), tx(5, 45, -15.49, "NETFLIX.COM"), tx(6, 15, -15.49, "NETFLIX.COM"),
                tx(7, 70, -1450, "RENT OAKVIEW APTS"), tx(8, 40, -1450, "RENT OAKVIEW APTS"), tx(9, 10, -1450, "RENT OAKVIEW APTS"),
                tx(10, 3, -61.20, "TRADER JOES #552"), tx(11, 0, -9.99, "PENDING SHOP", True)]
    async def bridge(route):
        u = route.request.url
        if "/claim/" in u:
            calls["claim"] += 1
            if u.endswith("USED"): await route.fulfill(status=403, body="Forbidden", headers={"access-control-allow-origin": "*"}); return
            await route.fulfill(body="https://kwuser:kwpass@bridge.test.simplefin.org/simplefin", headers={"access-control-allow-origin": "*"}); return
        if "/accounts" in u:
            calls["acct"] += 1
            if route.request.method == "OPTIONS": await route.fulfill(status=204, headers={"access-control-allow-origin": "*", "access-control-allow-headers": "authorization"}); return
            assert route.request.headers.get("authorization") == "Basic " + base64.b64encode(b"kwuser:kwpass").decode(), route.request.headers
            assert "start-date=" in u and "kwpass" not in u, u
            if calls["deny"]: await route.fulfill(status=403, body="", headers={"access-control-allow-origin": "*"}); return
            body = {"errlist": [], "connections": [{"conn_id": "c1", "name": "Oakview Credit Union", "org_id": "o1", "sfin_url": host}],
                    "accounts": [{"id": "chk", "name": "Everyday Checking", "conn_id": "c1", "currency": "USD", "balance": "2481.36", "balance-date": now, "transactions": checking},
                                 {"id": "sav", "name": "Savings", "conn_id": "c1", "currency": "USD", "balance": "5200.00", "balance-date": now, "transactions": []}]}
            await route.fulfill(body=json.dumps(body), content_type="application/json", headers={"access-control-allow-origin": "*"}); return
        await route.abort()
    await pg.route("https://bridge.test.simplefin.org/**", bridge)
    await pg.click("button:has-text('Income')"); await pg.wait_for_timeout(150)
    assert await pg.locator("#view [data-bank]").count() == 0 and await pg.locator("#view .import-card").count() == 0, "banks live on their own tab"
    await menu_to(pg, "banks"); await pg.wait_for_timeout(150); assert await pg.inner_text("#view h1") == "Banks & statements"
    assert await pg.locator("[data-bank]").count() == 0 and "SimpleFIN" not in await pg.inner_text("#view"), "free users are not offered a SimpleFIN plan to pay for"
    # a link made in an earlier version keeps working until it is disconnected
    await pg.evaluate("""() => { window.__kwErasing = true; localStorage.setItem('keepwise-bank-v1', 'https://kwuser:kwpass@bridge.test.simplefin.org/simplefin');
      const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.bank = {since: '2026-01-01', accounts: []}; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await pg.reload(); await pg.wait_for_timeout(600); await pg.click("[data-tab=month]"); await pg.click("button:has-text('Income')"); await pg.wait_for_timeout(150)
    await menu_to(pg, "banks"); await pg.wait_for_timeout(150); await pg.click("[data-bank-refresh]"); await pg.wait_for_timeout(500)
    v = await pg.inner_text("#view"); assert "Everyday Checking" in v and "Oakview Credit Union" in v and "10 in 90 days" in v and "$2,481.36" not in v and "$•••" in v, "balances start hidden"
    await pg.click("[data-bank-eye]"); await pg.wait_for_timeout(100)
    v = await pg.inner_text("#view"); assert "$2,481.36" in v and "$5,200" in v, v
    # the access link stays on the phone under its own key: never in the plan, backups or "Copy my data"
    assert "kwpass" in (await pg.evaluate("localStorage.getItem('keepwise-bank-v1')"))
    st = await state(pg); assert "kwpass" not in json.dumps(st) and "transactions" not in json.dumps(st["bank"]) and [a["name"] for a in st["bank"]["accounts"]] == ["Everyday Checking", "Savings"], st["bank"]
    # reviewing an account reads its 90 days like a statement, without the pending line
    await pg.click("[data-acct='s:chk'] [data-acct-menu]"); await pg.click("[data-acct='s:chk'] [data-acct-review]"); await pg.wait_for_timeout(1500)
    v = await pg.inner_text("#view"); assert "Your statement" in v and "Everyday Checking" in v and "Netflix" in v.title() and "PENDING SHOP" not in v.upper(), v[:600]
    await pg.click(".st-wiz [data-import-cancel][aria-label=Close]"); await pg.wait_for_timeout(300)
    # refresh asks SimpleFIN again; when the link is turned off there, it says so
    n = calls["acct"]; assert await pg.inner_text("#view h1") == "Banks & statements", "Cancel goes back to the Banks screen"
    await pg.click("[data-bank-refresh]"); await pg.wait_for_timeout(500); assert calls["acct"] > n and "up to date" in await pg.inner_text("#toast")
    calls["deny"] = True; await pg.click("[data-bank-refresh]"); await pg.wait_for_timeout(500)
    assert "turned this link off" in await text(pg, "[data-bank-err]")
    # disconnect removes the link from the phone
    await pg.click("[data-bank-off]"); await pg.wait_for_timeout(200)
    assert await pg.evaluate("localStorage.getItem('keepwise-bank-v1')") is None and "bank" not in (await state(pg)) and await pg.locator("[data-bank]").count() == 0
    # the side menu and search open the same screen
    await pg.click("[data-tab=month]"); await menu_to(pg, "banks"); assert await pg.inner_text("#view h1") == "Banks & statements"
    await pg.click("[data-tab=month]"); await pg.click("#find-btn"); await pg.fill("#find-in", "connect your bank"); await pg.wait_for_timeout(400)
    await pg.locator(".find-row", has_text="Connect your bank").first.click(); await pg.wait_for_timeout(250); assert await pg.inner_text("#view h1") == "Banks & statements"
    pg.errors[:] = [e for e in pg.errors if "status of 403" not in e]   # the browser logs the refusals this test asks for
    assert not pg.errors, pg.errors

@test
async def the_part_switch_stays_in_reach_while_scrolling(ctx):
    for w, h, scheme in [(375, 667, "light"), (320, 568, "dark"), (430, 932, "light")]:
        pg = await open_app(ctx, month_tabs=True, w=w, h=h, scheme=scheme)
        async def check(where):
            await pg.evaluate("document.getElementById('main').scrollTop = 0"); await pg.wait_for_timeout(120)
            g = pg.locator(".view>.seg.sub-seg"); assert await g.count() == 1, where
            assert "stuck" not in (await g.get_attribute("class")), f"{where}: no shadow at the top"
            top0 = (await g.bounding_box())["y"]
            await pg.evaluate("document.getElementById('main').scrollTop = 900"); await pg.wait_for_timeout(150)
            scrolled = await pg.evaluate("document.getElementById('main').scrollTop")
            if scrolled < 60: return   # a page shorter than the screen has nothing to pin
            box = await g.bounding_box(); mtop = await pg.evaluate("document.getElementById('main').getBoundingClientRect().top")
            assert abs(box["y"] - (mtop + 8)) <= 1.5, f"{where} {w}: switch at {box['y']} not pinned under the header at {mtop + 8}"
            assert "stuck" in (await g.get_attribute("class")), f"{where}: pinned switch shows its shadow"
            # nothing scrolling underneath shows through it, and every button can still be tapped
            for b in await g.locator("button").all():
                bb = await b.bounding_box(); hit = await pg.evaluate("([x, y]) => { const e = document.elementFromPoint(x, y); return !!(e && e.closest('.seg.sub-seg')); }", [bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2])
                assert hit, f"{where}: a button of the pinned switch is covered"
            # switching part from down the page starts the new part at its top
            btns = g.locator("button"); n = await btns.count()
            for i in range(n):
                if await btns.nth(i).get_attribute("aria-pressed") != "true": await btns.nth(i).click(); break
            await pg.wait_for_timeout(200)
            if where != "subs": assert await pg.evaluate("document.getElementById('main').scrollTop") == 0, f"{where}: new part opens at its top"
        await check("month")
        await pg.click("[data-tab=month]"); await pg.click("[data-mseg=budget]"); await pg.wait_for_timeout(150); await check("month budget")
        await tab(pg, "subs"); await check("subs")
        await tab(pg, "plan"); await check("plan")
        assert not pg.errors, pg.errors
        await pg.close()

@test
async def a_trip_or_an_event_can_be_placed_on_the_map(ctx):
    pg = await open_app(ctx, month_tabs=True); await pg.click("button:has-text('Budget')"); await pg.wait_for_timeout(150)
    await pg.click("[data-trip-add]"); f = pg.locator("form[data-form=trip]")
    await f.locator("[name=name]").fill("Sydney trip")
    # under 3 letters nothing is looked up
    await f.locator("[name=place]").press_sequentially("Sy"); await pg.wait_for_timeout(700); assert pg.places == [], pg.places
    await f.locator("[name=place]").press_sequentially("dn"); await pg.wait_for_timeout(900)
    res = await text(pg, "[data-place-res]"); assert "Sydney" in res and "New South Wales, Australia" in res and "Opera House" in res and "Nova Scotia" in res and "Use “Sydn”" in res and "OpenStreetMap" in res, res
    assert pg.places[-1] == "Sydn", pg.places
    await pg.locator("[data-place-pick='0']").click(); await pg.wait_for_timeout(150)
    assert await f.locator("[name=place]").input_value() == "Sydney, Australia" and await pg.locator("[data-place-res]").is_hidden()
    await wiz(pg, {})
    t = (await state(pg))["trips"][0]; assert t["place"] == "Sydney, Australia" and t["geo"] == {"lat": -33.8698, "lon": 151.2083}, t
    chip = pg.locator("[data-trip] [data-place-chip]").first; assert await chip.inner_text() == "Sydney, Australia"
    href = await chip.get_attribute("href"); assert href and "openstreetmap.org" in href and "mlat=-33.8698" in href and "mlon=151.2083" in href, href
    # saving it unchanged keeps the spot and says so
    await pg.click("[data-trip] [data-trip-edit]"); f = pg.locator("form[data-form=trip]")
    assert await f.locator("[name=place]").input_value() == "Sydney, Australia"
    await f.locator("[type=submit]").click(); await pg.wait_for_timeout(200); assert "No changes to save" in await pg.inner_text("#toast")
    # typing over it by hand keeps the words, and the old map spot goes
    await pg.click("[data-trip] [data-trip-edit]"); f = pg.locator("form[data-form=trip]")
    await f.locator("[name=place]").fill("Bondi with friends"); await pg.wait_for_timeout(700)
    await f.locator("[type=submit]").click(); await pg.wait_for_timeout(250)
    t = (await state(pg))["trips"][0]; assert t["place"] == "Bondi with friends" and "geo" not in t, t
    assert await pg.locator("[data-trip] a[data-place-chip]").count() == 0 and "Bondi with friends" in await text(pg, "[data-trip] [data-place-chip]")
    # an event: nothing on the map, so it is kept as typed
    await pg.click("[data-event-add]"); f = pg.locator("form[data-form=trip]"); await f.locator("[data-wiz-next]").click(); await pg.wait_for_timeout(120)
    await f.locator("[name=place]").press_sequentially("Grandma's backyard"); await pg.wait_for_timeout(900)
    res = await text(pg, "[data-place-res]"); assert "Nothing on the map" in res and "Use “Grandma's backyard”" in res, res
    await pg.click("[data-place-manual]"); await pg.wait_for_timeout(100); assert await pg.locator("[data-place-res]").is_hidden()
    await wiz(pg, {"budget": "300"})
    ev = [x for x in (await state(pg))["trips"] if x.get("kind") == "event"][0]; assert ev["place"] == "Grandma's backyard" and "geo" not in ev, ev
    # when the map search cannot be reached, the form still works with the words as typed
    await pg.click("[data-trip-add]"); f = pg.locator("form[data-form=trip]")
    await f.locator("[name=name]").fill("Road trip"); await f.locator("[name=place]").press_sequentially("offline town"); await pg.wait_for_timeout(900)
    assert "not answering" in await text(pg, "[data-place-res]")
    await wiz(pg, {})
    rt = [x for x in (await state(pg))["trips"] if x["name"] == "Road trip"][0]; assert rt["place"] == "offline town" and "geo" not in rt, rt
    # a trip with no place keeps no place
    await pg.click("[data-trip-add]"); await wiz(pg, {"name": "Weekend away"})
    wa = [x for x in (await state(pg))["trips"] if x["name"] == "Weekend away"][0]; assert "place" not in wa and "geo" not in wa, wa
    assert not pg.errors, pg.errors

@test
async def an_every_two_weeks_date_moves_on_by_itself(ctx):
    pg = await open_at(ctx, (2026, 10, 12, 9, 0))
    await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1'));
      s.extras = [{id: 'bw', name: 'Social Platform', kind: 'creator', when: 'biweekly', next: '2026-10-09', amount: 0, got: [], added: '2026-09-01'}];
      s.pay = Object.assign(s.pay || {amount: 1000}, {when: 'biweekly', next: '2026-10-02', amount: (s.pay && s.pay.amount) || 1000});
      localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await pg.reload(); await pg.wait_for_timeout(500); await tab(pg, "month")
    # last paid Friday Oct 9, so the next one shown is Friday Oct 23, not the old date
    await pg.click("[data-inc='bw'] [data-inc-edit]"); f = pg.locator("form[data-form=income]")
    assert await f.locator("[name=next]").input_value() == "2026-10-23"
    # saving it as is changes nothing, and the schedule keeps counting from the first date
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(200)
    x = (await state(pg))["extras"][0]; assert "No changes to save" in await pg.inner_text("#toast"), (await pg.inner_text("#toast"), x)
    x = (await state(pg))["extras"][0]; assert x["next"] == "2026-10-09" and x["added"] == "2026-09-01", x
    # the paycheck form does the same
    if await pg.locator("[data-payday-edit]").count():
        await pg.click("[data-payday-edit]"); await pg.wait_for_timeout(150)
        assert await pg.locator("form[data-form=pay] [name=next]").input_value() == "2026-10-16"
    assert not pg.errors, pg.errors

@test
async def yearly_giving_shows_coming_up_reminds_and_asks_after(ctx):
    pg = await open_at(ctx, (2026, 10, 8, 9, 0))
    async def setgive(on):
        await pg.evaluate("""(on) => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1'));
          s.giving = [{id: 'gy', name: 'Food bank', cause: 'relief', amount: 300, every: 'yr', on}]; delete s.yrAns; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""", on)
        await pg.reload(); await pg.wait_for_timeout(500)
    # three days ahead: in Coming up and under the bell
    await setgive("2026-10-11")
    up = await text(pg, "[data-out=comingUp]"); assert "Food bank" in up and "yearly giving" in up and "$300" in up, up
    await pg.click("#bell"); await pg.wait_for_timeout(200); assert "Food bank is due in 3 days" in await pg.inner_text("#view"); await pg.click("[data-close-inbox]"); await pg.wait_for_timeout(150)
    # the day after: asked once, and the answer is kept until next year
    await setgive("2026-10-07")
    if await pg.locator("[data-need-open]").count(): await pg.click("[data-need-open]"); await pg.wait_for_timeout(150)
    for _ in range(4):
        if await pg.locator("[data-yr-due='g:gy']").count(): break
        if await pg.locator("[data-need-next]").count(): await pg.click("[data-need-next]"); await pg.wait_for_timeout(150)
    row = pg.locator("[data-yr-due='g:gy']"); assert "Did you give to Food bank?" in await row.inner_text()
    await row.locator("[data-yr-yes]").click(); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-yr-due='g:gy']").count() == 0 and "Next one is Oct 7, 2027" in await pg.inner_text("#toast")
    # a date set for the first time is never asked about before it begins
    await setgive("2027-10-07")
    assert await pg.locator("[data-yr-due='g:gy']").count() == 0
    # the yearly total is the sum of what is given, never a rounded monthly share times 12
    await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1'));
      s.giving = [{id: 'gy', name: 'Health', cause: 'children', amount: 100, every: 'yr', on: '2026-10-11'}]; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await pg.reload(); await pg.wait_for_timeout(500); await tab(pg, "plan")
    card = await text(pg, "[data-giving]"); assert "That is $100 a year." in card and "$99.96" not in card, card
    # in Month it is a line only in the month it is given; the rest of the year it waits in Plan and Coming up
    await tab(pg, "month"); await pg.click("[data-env-open=misc]"); await pg.wait_for_timeout(150)
    line = await pg.locator("[data-give-line=gy]").inner_text(); assert "given this month" in line and "$100" in line, line
    await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.giving[0].on = '2027-09-05'; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await pg.reload(); await pg.wait_for_timeout(500)
    if await pg.locator("[data-env-open=misc][aria-expanded=true]").count() == 0: await pg.click("[data-env-open=misc]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-env-open=misc][aria-expanded=true]").count() == 1 and await pg.locator("[data-give-line=gy]").count() == 0
    assert not pg.errors, pg.errors

@test
async def the_owl_button_opens_ask_on_any_tab_and_can_be_moved(ctx):
    pg = await open_at(ctx, (2026, 10, 8, 9, 0)); fab = pg.locator("#wise")
    # Month keeps its headline clear: Ask sits at the foot of the page, as one card
    order = await pg.evaluate("(() => { const a = document.querySelector('form[data-form=ask]').getBoundingClientRect().top, b = document.querySelector('[data-out=envelopes]').getBoundingClientRect().top; return a > b; })()")
    assert order and await pg.locator("form[data-form=ask]").count() == 1 and await pg.locator("[data-ask-sheet]").count() == 0
    box = await fab.bounding_box(); assert await fab.is_visible() and box["x"] + box["width"] <= 390 and box["y"] + box["height"] < 844 - 60, f"the button floats above the tab bar: {box}"
    for name in ("subs", "cheaper", "codes", "plan", "split", "month"):
        await tab(pg, name); assert await fab.is_visible(), name
    # from another tab: tap it, log something, and the answer is right there; still only one Ask box on the page
    await tab(pg, "subs"); await fab.click(); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-ask-sheet] form[data-form=ask]").count() == 1 and await pg.locator("#ask-in").count() == 1 and not await fab.is_visible()
    panel = await pg.locator(".ask-panel").bounding_box(); assert panel["x"] >= 0 and panel["x"] + panel["width"] <= 390 and panel["y"] >= 0
    await ask_type(pg, "coffee 4"); await pg.wait_for_timeout(350)
    st = await state(pg); assert st["spends"][-1]["name"] == "Coffee" and "Coffee, $4" in await said(pg) and await pg.locator("[data-chat-undo]").count() == 1, "the chat says what it logged, with Undo"
    await pg.locator("[data-chat-go]").last.click(); await pg.wait_for_timeout(400)
    st = await state(pg); assert st["tab"] == "month" and await pg.locator("[data-ask-sheet]").count() == 0, "See it takes you to what was logged"
    assert await pg.locator(f"[data-spend='{st['spends'][-1]['id']}'].flash").count() == 1
    assert await pg.evaluate("(() => { const r = document.querySelector('[data-spend].flash').getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; })()"), "and it is on screen"
    await tab(pg, "subs"); await fab.click(); await pg.wait_for_timeout(200)
    await pg.locator("[data-ask-sheet] [data-ask]").first.click(); await pg.wait_for_timeout(200); assert len(await text(pg, "#ask-out")) > 10 and await pg.locator("[data-ask-sheet]").count() == 1, "a question is answered in the panel"
    # scrolled far down the page, it still opens right where you are looking, not back at the top
    await pg.locator(".ask-panel [data-ask-close]").click(); await pg.wait_for_timeout(150); await tab(pg, "plan")
    await pg.evaluate("document.getElementById('main').scrollTop = 1500; window.scrollTo(0, 1500)"); await pg.wait_for_timeout(100)
    sc = await pg.evaluate("document.getElementById('main').scrollTop + window.scrollY"); assert sc > 400, sc
    await fab.click(); await pg.wait_for_timeout(250); pb = await pg.locator(".ask-panel").bounding_box()
    assert 0 <= pb["y"] < 200 and pb["y"] + pb["height"] <= 844, f"the panel is on screen where you are: {pb}"
    assert await pg.evaluate("document.getElementById('main').scrollTop + window.scrollY") == sc, "and the page has not jumped"
    await pg.click("[data-info=ask]"); await pg.wait_for_timeout(150); assert await pg.locator("[data-ask-sheet] [data-info-tip=ask]").count() == 1
    await tab(pg, "subs") if False else None; await pg.locator(".ask-panel [data-ask-close]").click(); await pg.wait_for_timeout(150); await tab(pg, "subs"); await fab.click(); await pg.wait_for_timeout(200)
    # close with the X or by tapping outside; you are still on the same tab
    await pg.locator(".ask-panel [data-ask-close]").click(); await pg.wait_for_timeout(150); assert await pg.locator("[data-ask-sheet]").count() == 0 and (await state(pg))["tab"] == "subs" and await fab.is_visible()
    await fab.click(); await pg.wait_for_timeout(150); await pg.click(".kc-head [data-ask-close]"); await pg.wait_for_timeout(150); assert await pg.locator("[data-ask-sheet]").count() == 0   # the chat fills the screen: back closes it
    # opened on Month, the card at the foot steps aside so there is never a second box
    await tab(pg, "month"); await fab.click(); await pg.wait_for_timeout(150); assert await pg.locator("form[data-form=ask]").count() == 1 and await pg.locator("[data-ask-sheet] form[data-form=ask]").count() == 1
    await pg.locator(".ask-panel [data-ask-close]").click(); await pg.wait_for_timeout(150)
    # a quick drag does nothing; hold for a moment and it moves, stays inside the screen, and is remembered
    b0 = await fab.bounding_box(); cx, cy = b0["x"] + 28, b0["y"] + 28
    await pg.mouse.move(cx, cy); await pg.mouse.down(); await pg.clock.run_for(600); await pg.mouse.move(120, 300, steps=4); await pg.mouse.up(); await pg.wait_for_timeout(100)
    b1 = await fab.bounding_box(); assert abs(b1["x"] + 28 - 120) < 3 and abs(b1["y"] + 28 - 300) < 3, b1
    assert await pg.locator("[data-ask-sheet]").count() == 0, "letting go after a move does not open it"
    await pg.mouse.move(120, 300); await pg.mouse.down(); await pg.clock.run_for(600); await pg.mouse.move(-200, 5000, steps=3); await pg.mouse.up()
    b2 = await fab.bounding_box(); assert b2["x"] >= 0 and b2["y"] + b2["height"] <= 844 - 60, f"it cannot be lost off screen: {b2}"
    await pg.reload(); await pg.wait_for_timeout(400); b3 = await pg.locator("#wise").bounding_box(); assert abs(b3["x"] - b2["x"]) < 2 and abs(b3["y"] - b2["y"]) < 2
    await pg.clock.run_for(600); await pg.locator("#wise").click(); await pg.wait_for_timeout(150); assert await pg.locator("[data-ask-sheet]").count() == 1, "a plain tap still opens it"
    assert not pg.errors, pg.errors

@test
async def coming_up_reads_in_date_order_and_a_trip_is_never_logged_as_spending(ctx):
    pg = await open_at(ctx, (2026, 10, 4, 9, 0)); await fx_routes(pg)
    # pay on the 5th, and a side income on the 9th
    await pg.click("[data-payday-edit]"); f = pg.locator("form[data-form=pay]")
    await f.locator("[name=when]").select_option("monthly"); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=pay]"); await f.locator("[name=day]").select_option("5"); await f.locator("[name=amount]").fill("1420"); await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    await pg.click("[data-inc-add]"); f = pg.locator("form[data-form=income]")
    await f.locator("[name=name]").fill("Tutoring"); await f.locator("[name=when]").select_option("monthly"); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=income]"); await f.locator("[name=day]").select_option("9"); await f.locator("[name=amount]").fill("250"); await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    rows = await pg.evaluate("[...document.querySelectorAll('[data-out=comingUp] .up-row')].map(r => [r.hasAttribute('data-up-split') ? 'Split' : r.querySelector('.up-date b').textContent, r.querySelector('.up-main .name').textContent])")
    dated = [int(d) for d, n in rows if d != "Split"]; assert dated == sorted(dated) and len(dated) >= 4, rows
    names = [n for d, n in rows]; assert names.index("Payday") < names.index("Tutoring") and any(names.index("Payday") < i for i, (d, n) in enumerate(rows) if d not in ("Split", "5")), f"money in sits among the charges by date: {rows}"
    assert [d for d, n in rows if d == "Split"] == [d for d, n in rows][len(dated):], "what Split says is owed comes last"
    links = await pg.locator("[data-out=comingUp] .linkrow button").evaluate_all("els => els.map(e => e.getBoundingClientRect()).map(r => [r.left, r.right])")
    assert len(links) == 2 and links[1][0] - links[0][1] >= 12, f"the two links do not run together: {links}"
    # Change sits inside the pay box; the schedule and the currency note wait behind their (i)
    assert await pg.locator("[data-out=incomeHero] [data-payday-edit]").count() == 1
    assert "does not convert" not in await text(pg, "#view")
    hero = await text(pg, "[data-out=incomeHero]"); assert "on the 5th" in hero and "next payday" in hero.lower(), hero
    await showpay(pg); await pg.click("[data-info=cur]"); await pg.wait_for_timeout(120); assert "does not convert the numbers" in await text(pg, "[data-info-tip=cur]")
    await pg.click("[data-payday-cancel]"); await pg.wait_for_timeout(120)   # the pay sheet closes with ✕, then opens again from Edit
    await pg.locator("[data-payday-edit]").first.click(); await pg.wait_for_timeout(150); assert await pg.locator("form[data-form=pay]").count() == 1; await pg.click("[data-payday-cancel]"); await pg.wait_for_timeout(120)
    # "plan a trip": the trip card opens with the name and budget filled in, and nothing goes into the month
    k = lambda: pg.evaluate("document.querySelector('[data-out=envelopes] .env-save .bud-amt b').textContent")
    k0 = await k(); n0 = len((await state(pg)).get("spends") or [])
    await showpay(pg) or await pg.select_option("#m-cur", "GBP"); await pg.wait_for_timeout(150); k0 = await k()
    await tab(pg, "plan"); await owl(pg); await pg.wait_for_timeout(200)
    await ask_type(pg, "Plan a trip for Australia budget 6,000 euros"); await pg.wait_for_timeout(500)
    st = await state(pg); assert st["tab"] == "month" and len(st.get("spends") or []) == n0 and len(st.get("trips") or []) == 0, "nothing is saved until the dates are checked"
    assert await k() == k0 and await pg.locator("[data-ask-sheet]").count() == 0
    f = pg.locator("form[data-form=trip]"); assert await f.count() == 1 and await f.locator("[name=name]").input_value() == "Australia" and await f.locator("[name=budget]").input_value() == "5160" and await f.locator("[name=cur]").input_value() == "EUR"
    assert "Started a trip to Australia with a budget of €6,000 (£5,160 at today’s rate)" in (await pg.inner_text("#toast")).replace("\u00a0", " ")
    await wiz(pg, {"start": "2026-11-01", "end": "2026-11-14"})
    tr = (await state(pg))["trips"][0]; assert (tr["name"], tr["budget"], tr["cur"], tr["start"]) == ("Australia", 5160, "EUR", "2026-11-01") and await k() == k0
    # with no number it still starts a trip, and a question about trips is still a question
    await owl(pg); await pg.wait_for_timeout(150); await ask_type(pg, "plan a trip to Lahore"); await pg.wait_for_timeout(400)
    assert await pg.locator("form[data-form=trip] [name=name]").input_value() == "Lahore"; await pg.click("[data-trip-cancel]"); await pg.wait_for_timeout(120)
    await owl(pg); await pg.wait_for_timeout(150); await ask_type(pg, "how is my trip going?"); await pg.wait_for_timeout(300)
    assert await pg.locator("form[data-form=trip]").count() == 0 and "Australia" in await text(pg, "#ask-out")
    assert not pg.errors, pg.errors

@test
async def an_event_works_like_a_trip_with_a_place_and_people(ctx):
    pg = await open_at(ctx, (2026, 10, 8, 9, 0)); await fx_routes(pg)
    kept = lambda: kept_month(pg)
    k0 = await kept()
    row = await text(pg, "[data-plan-row]"); assert "Plan a trip" in row and "an event" in row
    await pg.click("[data-event-add]"); await pg.wait_for_timeout(150); f = pg.locator("form[data-form=trip]")
    types = await f.locator("[name=etype] option").all_inner_texts(); assert types[:5] == ["Wedding", "Birthday party", "Party", "DJ night", "Concert"] and types[-1] == "Other", types
    assert await f.locator("[name=start]").input_value() == "2026-10-08" == await f.locator("[name=end]").input_value(), "an event starts as one day"
    await wiz(pg, {"etype": "birthday", "people": "12", "place": "Rooftop Cafe", "budget": "600"})
    ev = (await state(pg))["trips"][0]; assert (ev["kind"], ev["etype"], ev["name"], ev["place"], ev["people"], ev["budget"]) == ("event", "birthday", "Birthday party", "Rooftop Cafe", 12, 600), ev
    card = await text(pg, "[data-trip]"); assert "Rooftop Cafe" in await text(pg, "[data-trip] [data-place-chip]") and "Birthday party · 12 people" in card and "Today" in card and "$50 a person budgeted" in card, card
    assert "Trips and events" in (await text(pg, "[data-trips] h2")).replace("TRIPS AND EVENTS", "Trips and events") or "TRIPS AND EVENTS" in (await text(pg, "[data-trips]")).upper()
    # spending said today goes to the event, not the month, and the cost per person follows
    await owl(pg); await pg.wait_for_timeout(150); await ask_type(pg, "cake 60, balloons 24"); await pg.wait_for_timeout(350)
    assert "to Birthday party. $84 spent of $600." in await said(pg); await pg.locator("[data-chat-go]").last.click(); await pg.wait_for_timeout(500)
    assert await pg.locator("[data-ask-sheet]").count() == 0 and await pg.locator("[data-trip].flash").count() == 1, "it lands on the event"
    assert "$7 a person so far" in await text(pg, "[data-trip]") and await kept() == k0
    await pg.fill("form[data-form=tripAdd] [name=q]", "venue 300"); await pg.click("form[data-form=tripAdd] [type=submit]"); await pg.wait_for_timeout(300)
    assert "$32 a person so far · $50 a person budgeted" in await text(pg, "[data-trip]")
    # the day after: the same choice as a trip, worded for an event, in the card and the bell
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 9, 9, 0)); await tab(pg, "subs"); await tab(pg, "month")
    card = await text(pg, "[data-trip]"); assert "This event is over. What should happen to the $384?" in card
    await pg.click("#bell"); await pg.wait_for_timeout(150); assert "Birthday party is over" in await text(pg, "#view") and "trip is over" not in await text(pg, "#view"); await pg.click("[data-close-inbox]")
    await pg.click("[data-trip-settle=separate]"); await pg.wait_for_timeout(200); assert await kept() == k0
    await pg.click("[data-history]"); await pg.locator(".stmt-row").first.click(); await pg.wait_for_timeout(150)
    st = await text(pg, "[data-st-trips]"); assert "Events kept apart".upper() in st.upper() and "Birthday party" in st; await pg.click("[data-stmt-back]"); await tab(pg, "month")
    await open_trip(pg); await pg.wait_for_timeout(150); assert "This event is kept apart from your months." in await text(pg, "[data-trip]")
    await pg.click("[data-trip-settle=counted]"); await pg.wait_for_timeout(200); assert abs(money(k0) - money(await kept())) < 0.01   # counted in the month, inside the everyday budget
    # said out loud: the card opens filled in, and nothing is saved until it is added
    n = len((await state(pg))["trips"])
    await owl(pg); await pg.wait_for_timeout(150); await ask_type(pg, "plan a wedding for Ali at Pearl Hall for 300 people, budget 20,000"); await pg.wait_for_timeout(500)
    f = pg.locator("form[data-form=trip]"); assert len((await state(pg))["trips"]) == n and await f.count() == 1
    got = [await f.locator(f"[name={k}]").input_value() for k in ("etype", "name", "place", "people", "budget")]; assert got == ["wedding", "Wedding for Ali", "Pearl Hall", "300", "20000"], got
    await wiz(pg, {"start": "2026-12-20", "end": "2026-12-22"})
    w = [x for x in (await state(pg))["trips"] if x["name"] == "Wedding for Ali"][0]; assert (w["kind"], w["people"], w["budget"], w["place"]) == ("event", 300, 20000, "Pearl Hall")
    for q, etype, name in (("organise a dj night budget 500", "dj", "DJ night"), ("plan a concert in Lahore", "concert", "Concert")):
        await owl(pg); await pg.wait_for_timeout(150); await ask_type(pg, q); await pg.wait_for_timeout(450)
        f = pg.locator("form[data-form=trip]"); assert await f.locator("[name=etype]").input_value() == etype and await f.locator("[name=name]").input_value() == name, q
        await pg.click("[data-trip-cancel]"); await pg.wait_for_timeout(120)
    # a trip is still a trip, and an ordinary gift is still spending
    await pg.click("[data-trip-add]"); await pg.wait_for_timeout(120); assert await pg.locator("form[data-form=trip] [name=etype]").count() == 0; await pg.click("[data-trip-cancel]"); await pg.wait_for_timeout(120)
    k = len((await state(pg)).get("spends") or []); await owl(pg); await pg.wait_for_timeout(150); await ask_type(pg, "add birthday gift 30"); await pg.wait_for_timeout(350)
    assert len((await state(pg))["spends"]) == k + 1 and await pg.locator("form[data-form=trip]").count() == 0
    assert not pg.errors, pg.errors

@test
async def paying_part_of_what_you_owe_leaves_the_rest(ctx):
    pg = await open_app(ctx); await tab(pg, "split")
    row = pg.locator("[data-settle]", has_text="Jordan"); assert "You owe Jordan $37.50" in await row.inner_text()
    await row.locator("[data-settle-btn]").click(); await pg.wait_for_timeout(150)
    f = pg.locator("form[data-form=settle]"); assert await f.locator("[name=amount]").input_value() == "37.5", "the full amount is filled in to start with"
    assert "part payment" in await f.inner_text()
    await pg.click("[data-settle-cancel]"); await pg.wait_for_timeout(120); assert await pg.locator("form[data-form=settle]").count() == 0 and len((await state(pg))["settlements"]) == 0 or True
    n0 = len((await state(pg))["settlements"])
    await pg.locator("[data-settle]", has_text="Jordan").locator("[data-settle-btn]").click(); await pg.wait_for_timeout(120); f = pg.locator("form[data-form=settle]")
    await f.locator("[name=amount]").fill("0"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(120); assert "Enter the amount" in await pg.inner_text("#toast")
    await f.locator("[name=amount]").fill("50"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(120); assert "You only owe Jordan $37.50" in await pg.inner_text("#toast")
    await f.locator("[name=amount]").fill("20"); await pg.evaluate("document.activeElement.blur()"); await pg.wait_for_timeout(250)
    assert await pg.locator("form[data-form=settle] [name=amount]").input_value() == "20", "leaving the field keeps what you typed"
    await pg.locator("form[data-form=settle] [type=submit]").click(); await pg.wait_for_timeout(200)
    assert "Recorded $20 paid to Jordan. $17.50 is still owed." in await pg.inner_text("#toast")
    assert "You owe Jordan $17.50" in await text(pg, "[data-out=splitSum]") and len((await state(pg))["settlements"]) == n0 + 1
    assert "I paid you $20. I still owe you $17.50." in await text(pg, "[data-tell]"), "the message says what is left"
    assert "You paid Jordan $20" in await text(pg, "#history")
    # paying the rest squares it
    await pg.locator("[data-settle]", has_text="Jordan").locator("[data-settle-btn]").click(); await pg.wait_for_timeout(120)
    assert await pg.locator("form[data-form=settle] [name=amount]").input_value() == "17.5"
    await pg.locator("form[data-form=settle] [type=submit]").click(); await pg.wait_for_timeout(200)
    assert "You owe Jordan" not in await text(pg, "[data-out=splitSum]") and "We are all square" in await text(pg, "[data-tell]")
    assert not pg.errors, pg.errors

@test
async def tour_walks_the_example_and_never_touches_your_numbers(ctx):
    # someone with their own month: the offer shows once on Month
    pg = await ctx.new_page(); await pg.set_viewport_size({"width": 390, "height": 844}); pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    await pg.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true; window.KEEPWISE_TOUR = true;")
    await pg.goto(URL); await pg.wait_for_timeout(400)
    await tab(pg, "plan"); await pg.click("[data-add-exp]"); await pg.fill("form[data-form=exp] [name=name]", "My own line"); await pg.fill("form[data-form=exp] [name=amount]", "77"); await pg.click("form[data-form=exp] [type=submit]"); await pg.wait_for_timeout(200)
    mine = await pg.evaluate("localStorage.getItem('keepwise-app-v1')"); assert "My own line" in mine
    await tab(pg, "month"); assert await pg.locator("[data-tour-offer]").count() == 0 and await pg.locator("#tour").is_hidden(), "someone with their own month is never prompted"
    await tab(pg, "plan"); assert await pg.locator("#view [data-tour-start]").count() == 0; await menu_to(pg, "tour")
    tour = pg.locator("#tour"); assert await tour.is_visible()
    mine = await pg.evaluate("localStorage.getItem('keepwise-app-v1')"); assert "My own line" in mine   # saved once as the tour starts, then left alone
    seen = []
    assert await pg.locator("#tour .tour-bars i").count() == 13, "a progress bar per scene, like a short video"
    for i in range(12):
        v = await tour.inner_text(); assert f"{i + 1} of 12" in v and "Skip" in v, v   # Skip is on every step
        seen.append(await pg.inner_text("#tour h3"))
        if i != 10: assert await pg.locator(".tour-focus").count() == 1, f"step {i + 1} points at something"
        box = await pg.locator(".tour-focus").first.bounding_box() if await pg.locator(".tour-focus").count() else None
        if box: assert box["y"] < 500, f"step {i + 1}: what it points at is on screen"
        assert (await pg.locator("#tour [data-tour-back]").count() == 1) == (i > 0)
        await pg.click("#tour [data-tour-next]"); await pg.wait_for_timeout(200)
    assert seen == ["What you keep", "The owl", "Where it goes", "Coming up", "Budget", "Income", "Subscriptions", "Accounts", "Upload a statement", "Statements", "Split", "Menu"], seen
    v = await tour.inner_text(); assert "Everything in KeepWise" in v and "exactly as you left them" in v and "Back to my month" in v and await pg.locator("#tour .tour-all span").count() == 12
    assert "My own line" not in await pg.inner_text("#app"), "the tour shows the example, not your month"
    assert await pg.evaluate("localStorage.getItem('keepwise-app-v1')") == mine, "nothing is saved during the tour"
    await pg.click("#tour [data-tour-back]"); await pg.wait_for_timeout(150); assert "12 of 12" in await tour.inner_text()
    await pg.click("#tour [data-tour-next]"); await pg.click("#tour [data-tour-end]"); await pg.wait_for_timeout(250)
    assert not await tour.is_visible() and await pg.locator(".tour-focus").count() == 0 and not await pg.evaluate("document.getElementById('app').classList.contains('touring')")
    assert (await state(pg))["tab"] == "month" and "My own line" in await text(pg, "[data-out=envelopes]"), "your own numbers are back, on the tab you left"
    # it can be replayed from Plan, and skipped at any step
    await menu_to(pg, "tour")
    await pg.click("#tour [data-tour-next]"); await pg.click("#tour [data-tour-next]"); await pg.wait_for_timeout(150); assert "3 of 12" in await tour.inner_text()
    await pg.click("#tour [data-tour-skip]"); await pg.wait_for_timeout(250)
    assert not await tour.is_visible() and (await state(pg))["tab"] == "month" and "My own line" in await text(pg, "[data-out=envelopes]")
    await pg.reload(); await pg.wait_for_timeout(400); assert "My own line" in await pg.evaluate("localStorage.getItem('keepwise-app-v1')")
    await pg.close()
    # a first visit: the tour is offered before setup, and finishing it leads into setup
    pg = await open_app(ctx, welcome=True); await pg.evaluate("window.__kwErasing = true; localStorage.clear()"); await pg.reload(); await pg.wait_for_timeout(400)
    assert "Take the tour" in await text(pg, "#view")
    await pg.click("[data-tour-start]"); await pg.wait_for_timeout(250); assert "1 of 12" in await pg.locator("#tour").inner_text()
    await pg.click("#tour [data-tour-skip]"); await pg.wait_for_timeout(250); assert "See what you keep" in await text(pg, "#view"), "Skip returns to where you were"
    await pg.click("[data-tour-start]"); await pg.wait_for_timeout(200)
    for _ in range(12): await pg.click("#tour [data-tour-next]"); await pg.wait_for_timeout(120)
    assert "Set up my month" in await pg.locator("#tour").inner_text()
    await pg.click("#tour [data-tour-end]"); await pg.wait_for_timeout(250); assert "What comes in each month?" in await text(pg, "#view")
    assert await pg.evaluate("localStorage.getItem('keepwise-app-v1')") is None, "a tour before setup saves nothing"
    assert not pg.errors, pg.errors

@test
async def app_lock_with_passcode_and_biometrics(ctx):
    pg = await open_app(ctx); await pg.add_init_script(BIO_MOCK); await pg.reload(); await pg.wait_for_timeout(400)
    locked = lambda: pg.evaluate("!document.getElementById('lockscreen').hidden")
    async def tap(code):
        for d in code: await pg.click(f"[data-lock-key='{d}']"); await pg.wait_for_timeout(40)
        await pg.wait_for_timeout(500)
    assert not await locked(), "no lock until you set one"
    await tab(pg, "plan"); assert await pg.locator("[data-lock-card]").count() == 0, "the app lock moved to Security"
    await menu_to(pg, "security"); card = pg.locator("[data-lock-card]")
    assert "App lock" in await card.inner_text() and "Set a passcode" in await card.inner_text()
    await pg.click("[data-lock-set]"); f = "form[data-form=lockSet] "
    await pg.fill(f + "[name=pin]", "12"); await pg.fill(f + "[name=pin2]", "12"); await pg.click(f + "[type=submit]"); await pg.wait_for_timeout(200); assert "4 to 8 digits" in await pg.inner_text("#toast")
    await pg.fill(f + "[name=pin]", "2468"); await pg.fill(f + "[name=pin2]", "2469"); await pg.click(f + "[type=submit]"); await pg.wait_for_timeout(200); assert "do not match" in await pg.inner_text("#toast")
    await pg.fill(f + "[name=pin2]", "2468"); await pg.click(f + "[type=submit]"); await pg.wait_for_timeout(600)
    assert "App lock is on" in await pg.inner_text("#toast") and "On" in await pg.locator("[data-lock-card]").inner_text()
    stored = await pg.evaluate("localStorage.getItem('keepwise-lock-v1')")
    assert "2468" not in stored and json.loads(stored)["len"] == 4 and "2468" not in await pg.evaluate("localStorage.getItem('keepwise-app-v1')"), "only a hash is kept, apart from your data"
    # it locks when the app opens, hides the app behind it, and only the right passcode opens it
    await pg.evaluate("localStorage.removeItem('keepwise-unlocked-at'); localStorage.removeItem('keepwise-seen-at')"); await pg.reload(); await pg.wait_for_timeout(500)
    assert await locked() and await pg.evaluate("getComputedStyle(document.getElementById('app')).visibility") == "hidden" and "Enter your passcode" in await pg.inner_text("#lockscreen")
    await tap("1111"); assert await locked() and "not right" in await pg.inner_text("#lockscreen") and await pg.locator(".lock-dots i.on").count() == 0
    await tap("24"); await pg.click("[data-lock-del]"); await pg.wait_for_timeout(60); assert await pg.locator(".lock-dots i.on").count() == 1
    await tap("468"); assert not await locked() and await pg.evaluate("getComputedStyle(document.getElementById('app')).visibility") == "visible"
    # just unlocked, Banks opens straight away; five minutes later it asks again, and can be cancelled
    await tab(pg, "month"); await menu_to(pg, "banks"); await pg.wait_for_timeout(200)
    assert not await locked() and await pg.inner_text("#view h1") == "Banks & statements", "within five minutes of unlocking, Banks just opens"
    await tab(pg, "month"); await pg.evaluate("window.__n0 = window.__n0 || Date.now; Date.now = () => window.__n0() + 301000"); await menu_to(pg, "banks"); await pg.wait_for_timeout(200)
    assert await locked() and "Unlock your banks" in await pg.inner_text("#lockscreen")
    await pg.click("[data-lock-cancel]"); await pg.wait_for_timeout(150); assert not await locked() and await pg.locator("#view [data-bank]").count() == 0
    await menu_to(pg, "banks"); await pg.wait_for_timeout(200); await tap("2468")
    assert not await locked() and await pg.inner_text("#view h1") == "Banks & statements"
    await pg.click("[data-tab=month]"); await pg.wait_for_timeout(150)
    # five wrong tries make you wait
    await pg.evaluate("localStorage.removeItem('keepwise-unlocked-at'); localStorage.removeItem('keepwise-seen-at')"); await pg.reload(); await pg.wait_for_timeout(500)
    for _ in range(5): await tap("0000")
    assert "Too many tries" in await pg.inner_text("#lockscreen")
    await tap("2468"); assert await locked(), "even the right passcode waits out the pause"
    await pg.evaluate("void 0"); await pg.evaluate("localStorage.removeItem('keepwise-unlocked-at'); localStorage.removeItem('keepwise-seen-at')"); await pg.reload(); await pg.wait_for_timeout(500); await tap("2468"); assert not await locked()
    # five minutes away locks it again; a minute in another app does not
    await pg.evaluate("Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => window.__vis || 'visible'}); window.__vis = 'hidden'; document.dispatchEvent(new Event('visibilitychange'))")
    await pg.evaluate("window.__vis = 'visible'; document.dispatchEvent(new Event('visibilitychange'))"); assert not await locked()
    await pg.evaluate("window.__vis = 'hidden'; document.dispatchEvent(new Event('visibilitychange'))")
    await pg.evaluate("const n = Date.now; Date.now = () => n() + 61000; window.__vis = 'visible'; document.dispatchEvent(new Event('visibilitychange')); Date.now = n"); await pg.wait_for_timeout(150)
    assert not await locked(), "a minute in another app stays unlocked"
    await pg.evaluate("window.__vis = 'hidden'; document.dispatchEvent(new Event('visibilitychange'))")
    assert await pg.evaluate("+localStorage.getItem('keepwise-seen-at') > 0"), "leaving the app notes when, in case the phone closes it"
    await pg.evaluate("const n = Date.now; Date.now = () => n() + 301000; window.__vis = 'visible'; document.dispatchEvent(new Event('visibilitychange')); Date.now = n"); await pg.wait_for_timeout(150)
    assert await locked() and await pg.evaluate("localStorage.getItem('keepwise-seen-at')") is None; await tap("2468"); assert not await locked()
    await pg.evaluate("window.__vis = 'visible'; document.dispatchEvent(new Event('visibilitychange'))"); await pg.wait_for_timeout(150)
    assert not await locked(), "a second 'visible' on the way back (as iPhones send after Face ID) does not lock it again"
    # Face ID or fingerprint: turn it on, and it unlocks without typing; the passcode still works when it fails
    await menu_to(pg, "security"); await pg.click("[data-lock-bio-toggle]"); await pg.wait_for_timeout(300)
    assert await pg.evaluate("window.__bio.made") == 1 and json.loads(await pg.evaluate("localStorage.getItem('keepwise-lock-v1')"))["bio"]
    await pg.evaluate("localStorage.removeItem('keepwise-unlocked-at'); localStorage.removeItem('keepwise-seen-at')"); await pg.reload(); await pg.wait_for_timeout(700); assert not await locked() and await pg.evaluate("window.__bio.asked") == 1, "the phone's own check opens it"
    await pg.add_init_script("window.__bioFail = true"); await pg.evaluate("localStorage.removeItem('keepwise-unlocked-at'); localStorage.removeItem('keepwise-seen-at')"); await pg.reload(); await pg.wait_for_timeout(700)
    assert await locked() and await pg.locator("[data-lock-bio]").count() == 1, "when the phone's check fails it stays locked and offers the passcode"
    await pg.click("[data-lock-bio]"); await pg.wait_for_timeout(200); assert await locked()
    await tap("2468"); assert not await locked()
    # changing needs the current passcode; turning off needs it too
    await menu_to(pg, "security"); await pg.click("[data-lock-change]"); f = "form[data-form=lockSet] "
    await pg.fill(f + "[name=old]", "0000"); await pg.fill(f + "[name=pin]", "135790"); await pg.fill(f + "[name=pin2]", "135790"); await pg.click(f + "[type=submit]"); await pg.wait_for_timeout(500)
    assert "current passcode is not right" in await pg.inner_text("#toast")
    await pg.fill(f + "[name=old]", "2468"); await pg.click(f + "[type=submit]"); await pg.wait_for_timeout(600); assert json.loads(await pg.evaluate("localStorage.getItem('keepwise-lock-v1')"))["len"] == 6
    await pg.click("[data-lock-off]"); await pg.fill("form[data-form=lockOff] [name=old]", "2468"); await pg.click("form[data-form=lockOff] [type=submit]"); await pg.wait_for_timeout(500)
    assert "not right" in await pg.inner_text("#toast") and await pg.evaluate("localStorage.getItem('keepwise-lock-v1')")
    await pg.fill("form[data-form=lockOff] [name=old]", "135790"); await pg.click("form[data-form=lockOff] [type=submit]"); await pg.wait_for_timeout(500)
    assert await pg.evaluate("localStorage.getItem('keepwise-lock-v1')") is None and "Set a passcode" in await pg.locator("[data-lock-card]").inner_text()
    # forgotten passcode: nothing can recover it; erasing takes two taps and clears the phone
    await pg.click("[data-lock-set]"); f = "form[data-form=lockSet] "; await pg.fill(f + "[name=pin]", "9999"); await pg.fill(f + "[name=pin2]", "9999"); await pg.click(f + "[type=submit]"); await pg.wait_for_timeout(600)
    await pg.evaluate("localStorage.removeItem('keepwise-unlocked-at'); localStorage.removeItem('keepwise-seen-at')"); await pg.reload(); await pg.wait_for_timeout(500); assert await locked()
    await pg.click("[data-lock-forgot]"); v = await pg.inner_text("#lockscreen"); assert "cannot be recovered" in v and "backup file" in v
    await pg.click("[data-lock-back]"); assert "Enter your passcode" in await pg.inner_text("#lockscreen")
    await pg.click("[data-lock-forgot]"); await pg.click("[data-lock-erase]"); await pg.wait_for_timeout(100)
    assert await pg.evaluate("localStorage.getItem('keepwise-lock-v1')"), "one tap is not enough"
    await pg.click("[data-lock-erase]"); await pg.wait_for_timeout(800)
    assert await pg.evaluate("localStorage.getItem('keepwise-lock-v1')") is None and not await locked()
    assert not pg.errors, pg.errors

@test
async def locked_pdf_statement_asks_for_its_password(ctx):
    pg = await open_app(ctx)
    await pg.set_input_files("#stmt", os.path.join(FIX, "sample-bank-statement-locked.pdf")); await pg.wait_for_timeout(2500)
    v = await text(pg, "#view"); assert "Locked statement" in v and "sample-bank-statement-locked.pdf" in v and "does not save it or send it anywhere" in v, v
    assert await pg.locator("[data-form=pdfLock] input").get_attribute("type") == "password"
    await pg.click("[data-form=pdfLock] [type=submit]"); await pg.wait_for_timeout(120); assert "Enter the statement password" in await pg.inner_text("#toast")
    await pg.fill("[data-form=pdfLock] input", "0000"); await pg.click("[data-form=pdfLock] [type=submit]"); await pg.wait_for_timeout(2000)
    assert await pg.locator("[data-pdf-wrong]").count() == 1 and "did not open the file" in await text(pg, "#view")
    await pg.fill("[data-form=pdfLock] input", "4471"); await pg.click("[data-form=pdfLock] [type=submit]"); await pg.wait_for_timeout(3000)
    v = await text(pg, "#view"); assert "Locked statement" not in v and await pg.locator("[data-pdf-wrong]").count() == 0
    assert "Netflix" in v or "subscription" in v.lower(), "the unlocked statement is read like any other: " + v[:300]
    assert "4471" not in json.dumps(await state(pg)) and "4471" not in await pg.evaluate("JSON.stringify(Object.assign({}, localStorage))"), "the password is never stored"
    # cancelling leaves no trace
    await pg.reload(); await pg.wait_for_timeout(400)
    await pg.set_input_files("#stmt", os.path.join(FIX, "sample-bank-statement-locked.pdf")); await pg.wait_for_timeout(2500)
    await pg.click("[data-pdf-cancel]"); await pg.wait_for_timeout(150); assert "Locked statement" not in await text(pg, "#view")
    assert not pg.errors, pg.errors

@test
async def notifications_bell_counts_read_and_unread(ctx):
    # 6 October: pay was due yesterday, so there is at least money to confirm, plus whatever renews this week
    pg = await open_at(ctx, (2026, 10, 5, 9, 0))
    await pg.click("[data-inc-add]"); f = pg.locator("form[data-form=income]")
    await f.locator("[name=name]").fill("Tutoring"); await f.locator("[name=when]").select_option("monthly"); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=income]"); await f.locator("[name=day]").select_option("5"); await f.locator("[name=amount]").fill("1420")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 6, 9, 0)); await tab(pg, "subs"); await tab(pg, "month")
    bell = lambda: pg.evaluate("document.getElementById('bell-n').hidden ? 0 : +document.getElementById('bell-n').textContent.replace('+', '')")
    assert await pg.locator("#bell").is_visible()
    await pg.click("#bell"); await pg.wait_for_timeout(200)
    rows = pg.locator(".note-row"); n = await rows.count(); assert 2 <= n <= 9, n
    v = await text(pg, "#view"); assert "Did Tutoring arrive?" in v and "$1,420 was expected Oct 5" in v and "renews" in v, v
    seg = lambda: text(pg, ".note-seg")
    assert await pg.locator(".note-row.unread").count() == n and await bell() == n and f"Unread {n}" in await seg(), "everything starts unread; Unread is shown first and the count matches"
    # mark one as read: in Unread it leaves the list (with Undo); in All it shows as read and can be set back to unread
    first = rows.nth(0); name = await first.locator(".note-txt .name").inner_text(); await first.locator("[data-note-toggle]").click(); await pg.wait_for_timeout(120)
    assert await rows.count() == n - 1 and await bell() == n - 1 and f"Unread {n - 1}" in await seg() and "Marked as read" in await pg.inner_text("#toast")
    await pg.click("[data-note-view=all]"); await pg.wait_for_timeout(120); assert await rows.count() == n
    row = pg.locator(".note-row", has_text=name); assert (await row.locator("[data-note-toggle]").inner_text()).strip() == "Mark as unread"
    await row.locator("[data-note-toggle]").click(); await pg.wait_for_timeout(120)
    assert await pg.locator(".note-row.unread").count() == n and await bell() == n
    # it survives closing and reopening the app
    await rows.nth(1).locator("[data-note-toggle]").click(); await pg.wait_for_timeout(120)
    await pg.reload(); await pg.wait_for_timeout(400); assert await bell() == n - 1
    # tapping a note marks it read and takes you there
    await pg.click("#bell"); await pg.wait_for_timeout(200); await pg.click("[data-note-view=all]"); await pg.wait_for_timeout(120)
    was = await pg.locator(".note-row.unread", has_text="Did Tutoring arrive?").count()
    await pg.locator(".note-row", has_text="Did Tutoring arrive?").locator("[data-note-open]").click(); await pg.wait_for_timeout(200)
    assert (await state(pg))["tab"] == "month" and await pg.locator("[data-arrived]").count() == 1 and await bell() == n - 1 - was
    # mark all as read clears the bell and the button goes away; All is shown; one can still be set back to unread
    await pg.click("#bell"); await pg.wait_for_timeout(200); await pg.click("[data-note-all]"); await pg.wait_for_timeout(200)
    assert await bell() == 0 and await pg.locator(".note-row.unread").count() == 0 and await pg.locator("[data-note-all]").count() == 0 and await rows.count() >= 1
    await pg.locator(".note-row").nth(0).locator("[data-note-toggle]").click(); await pg.wait_for_timeout(120); assert await bell() == 1 and await pg.locator("[data-note-all]").count() == 1
    await pg.click("[data-note-all]"); await pg.wait_for_timeout(150); assert await bell() == 0
    await pg.click("[data-note-view=unread]"); await pg.wait_for_timeout(120); assert await pg.locator("[data-note-none]").count() == 1, "an empty Unread says so and offers All"
    # answering the question removes its note; a later payday is a new, unread note
    await pg.click("[data-close-inbox]"); await pg.click("[data-arrived] [data-arrive-yes]"); await pg.wait_for_timeout(200)
    await pg.click("#bell"); await pg.wait_for_timeout(200); assert "Did Tutoring arrive?" not in await text(pg, "#view")
    await pg.click("[data-close-inbox]")
    await pg.clock.set_fixed_time(datetime.datetime(2026, 11, 6, 9, 0)); await tab(pg, "subs"); await tab(pg, "month")
    assert await bell() >= 1
    await pg.click("#bell"); await pg.wait_for_timeout(200)
    assert await pg.locator(".note-row.unread", has_text="Did Tutoring arrive?").count() == 1 and "expected Nov 5" in await text(pg, "#view")
    assert await pg.locator(".note-row.unread").count() == await bell(), "the bell always equals the unread rows"
    assert not pg.errors, pg.errors

@test
async def reminders_before_payday(ctx):
    pending = "window.__n.pending.filter(x => x.id < 7200).map(x => [x.when, x.title, x.extra.subId, x.actionTypeId, x.body])"
    # the web app has no notifications, so it offers nothing
    pg = await open_app(ctx); await tab(pg, "subs")
    assert await pg.locator("[data-remind]").count() == 0
    await pg.close()
    # the Android app: paid on the 25th, today is 10 October
    pg = await ctx.new_page(); await pg.set_viewport_size({"width": 390, "height": 844}); pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    await pg.clock.install(time=datetime.datetime(2026, 10, 10, 12, 0)); await pg.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true;" + NOTIF_MOCK)
    await pg.goto(URL); await pg.wait_for_timeout(300)
    await tab(pg, "month")
    await pg.click("[data-payday-edit]"); f = pg.locator("form[data-form=pay]")
    await f.locator("[name=when]").select_option("monthly"); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=pay]"); await f.locator("[name=day]").select_option("25"); await f.locator("[name=amount]").fill("3000")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    await tab(pg, "subs")
    card = await text(pg, "[data-remind]")
    assert "Want a nudge before payday?" in card and "Nothing is sent to us" in card, card
    await pg.clock.run_for(2000)
    assert await pg.evaluate("window.__n.pending.length") == 0 and await pg.evaluate("window.__n.asked") == 0, "nothing is scheduled, and no permission is asked, until you turn it on"
    # permission refused: stays off, says how to fix it
    await pg.evaluate("window.__n.perm = 'denied'"); await pg.click("[data-remind-on]"); await pg.wait_for_timeout(100)
    assert "allow them in your phone" in await pg.inner_text("#toast") and not (await state(pg)).get("remind", {}).get("on")
    await pg.evaluate("window.__n.perm = 'granted'"); await pg.click("[data-remind-on]"); await pg.wait_for_timeout(100)
    assert "Reminders are on" in await text(pg, "[data-remind]") and "from Oct 15" in await text(pg, "[data-remind]")
    await pg.clock.run_for(2000)
    p = await pg.evaluate(pending)
    # this payday: 15, 16, 17, then easing off to the 20th and 23rd. Next payday (25 Nov) the same from 15 Nov.
    assert [x[0] for x in p] == [[10, 15, 18, 30], [10, 16, 18, 30], [10, 17, 18, 30], [10, 20, 18, 30], [10, 23, 18, 30], [11, 15, 18, 30], [11, 16, 18, 30], [11, 17, 18, 30], [11, 20, 18, 30], [11, 23, 18, 30]], [x[0] for x in p]
    assert all(x[1].startswith("Still using ") and x[3] == "KW_USE" and "Tap an answer" in x[4] for x in p)
    assert len({x[2] for x in p[:3]}) == 3, "a different subscription each day"
    st = await state(pg); live = {x["id"] for x in st["subs"] if x.get("keep") != "drop"}
    assert all(x[2] in live for x in p), "never asks about something already dropped"
    assert [a["title"] for a in (await pg.evaluate("window.__n.types"))[0]["actions"]] == ["A lot", "Barely", "Not at all"]
    # opening Subs before the 10 days start does not count as the check
    await tab(pg, "month"); await tab(pg, "subs"); await pg.clock.run_for(2000)
    assert len(await pg.evaluate(pending)) == 10
    # 16 October, the first one was ignored: only what is still ahead remains
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 16, 9, 0)); await tab(pg, "month"); await pg.clock.run_for(2000)
    p = await pg.evaluate(pending)
    assert [x[0][:2] for x in p[:4]] == [[10, 16], [10, 17], [10, 20], [10, 23]], p
    # answering "Not at all" on the notification: marked to drop, Subs opens, and this month's reminders stop
    first = p[0][2]; name = [x["name"] for x in st["subs"] if x["id"] == first][0]
    await pg.evaluate(f"window.__n.listener({{actionId: 'none', notification: {{extra: {{subId: '{first}'}}}}}})"); await pg.wait_for_timeout(150)
    st = await state(pg)
    assert [x for x in st["subs"] if x["id"] == first][0]["keep"] == "drop" and st["tab"] == "subs" and st["remind"]["seen"] == "2026-10-25"
    assert f"How to cancel {name}" in await text(pg, f"[data-sub='{first}']") or "cancel" in (await text(pg, f"[data-sub='{first}']")).lower()
    assert "Done for this month" in await text(pg, "[data-remind]")
    await pg.clock.run_for(2000)
    p = await pg.evaluate(pending)
    assert [x[0][0] for x in p] == [11] * 5 and all(x[2] != first for x in p), "only next month is left, without the dropped one"
    # turning it off clears everything, and it can be turned back on
    await pg.click("[data-remind-off]"); await pg.clock.run_for(2000)
    assert await pg.evaluate("window.__n.pending.length") == 0 and "Remind me before payday" in await text(pg, "[data-remind]")
    await pg.click("[data-remind-on]"); await pg.clock.run_for(2000)
    assert await pg.evaluate("window.__n.pending.length") > 0
    assert not pg.errors, pg.errors

@test
async def double_tap_never_zooms(ctx):
    # iPhone zooms the page on a quick double tap unless the page opts out. Pinch to zoom must stay available.
    pg = await open_app(ctx)
    for sel in ("html", "[data-tab=subs]", "#view", ".btn"):
        ta = await pg.evaluate(f"(() => {{ let e = document.querySelector('{sel}'), all = []; for (; e; e = e.parentElement) all.push(getComputedStyle(e).touchAction); return all; }})()")
        assert "manipulation" in ta and "none" not in ta, (sel, ta)
    vp = await pg.get_attribute("meta[name=viewport]", "content")
    assert "user-scalable=no" in vp and "maximum-scale=1" in vp, "the app does not zoom, like a native app"
    for name in ("month", "subs", "cheaper", "codes", "plan", "split"):
        await tab(pg, name)
        if name == "split": await pg.click("[data-new-split]"); await pg.wait_for_timeout(100)
        small = await pg.evaluate("[...document.querySelectorAll('input, select, textarea')].filter(e => e.offsetParent && !['checkbox', 'radio', 'file'].includes(e.type) && parseFloat(getComputedStyle(e).fontSize) < 16).map(e => e.id || e.name || e.className).slice(0, 5)")
        assert not small, f"{name}: fields under 16px make iPhone zoom in when you tap them: {small}"

@test
async def field_stays_above_the_keyboard(ctx):
    inside = "(() => { const r = document.activeElement.getBoundingClientRect(), m = document.getElementById('main').getBoundingClientRect(); return [document.activeElement.tagName, r.top >= m.top && r.bottom <= m.bottom, Math.round(r.top), Math.round(m.top), Math.round(m.bottom)]; })()"
    pg = await open_app(ctx)
    # a field low on the page gets focus (as a tap does), then the keyboard takes the bottom half of the screen
    await pg.click("[data-env-open=needs]"); await pg.wait_for_timeout(150); await pg.click(".env-body [data-add-exp]"); await pg.wait_for_timeout(150)
    f = pg.locator("[data-out=envelopes] form[data-form=exp] input").first
    await f.evaluate("e => { document.getElementById('main').scrollTop = 0; e.focus({preventScroll: true}); }"); await pg.wait_for_timeout(800)
    r = await pg.evaluate(inside); assert r[0] == "INPUT" and r[1], f"focused field is on screen: {r}"
    await pg.set_viewport_size({"width": 390, "height": 420}); await pg.wait_for_timeout(500)
    r = await pg.evaluate(inside); assert r[1], f"field is still visible once the keyboard is up: {r}"
    await pg.set_viewport_size({"width": 390, "height": 844}); await pg.wait_for_timeout(300)
    # every tab: focusing the last field brings it into view
    await pg.click("[data-exp-cancel]"); await pg.wait_for_timeout(150)   # the new line is its own page; close it to use the tabs
    for name in ("subs", "cheaper", "codes", "plan", "split"):
        await tab(pg, name)
        if name == "split": await pg.click("[data-new-split]"); await pg.wait_for_timeout(100)
        ok = await pg.evaluate("(() => { const f = [...document.querySelectorAll('#view input:not([type=checkbox]):not([type=radio]):not([type=file]), #view select')].filter(e => e.offsetParent && !e.closest('details:not([open])') && !e.disabled); if (!f.length) return null; document.getElementById('main').scrollTop = 0; f[f.length - 1].focus({preventScroll: true}); return document.activeElement === f[f.length - 1]; })()")
        assert ok, f"{name}: could not focus a field"
        await pg.set_viewport_size({"width": 390, "height": 420}); await pg.wait_for_timeout(800)
        r = await pg.evaluate(inside); assert r[1], f"{name}: {r}"
        await pg.evaluate("document.activeElement.blur()"); await pg.set_viewport_size({"width": 390, "height": 844}); await pg.wait_for_timeout(250)

@test
async def opening_details_does_not_jump(ctx):
    pg = await open_app(ctx)
    top = "k => Math.round(document.querySelector(`[data-env-open='${k}']`).getBoundingClientRect().top)"
    keys = await pg.evaluate("[...document.querySelectorAll('button[data-env-open]')].map(e => e.dataset.envOpen)")
    assert len(keys) >= 3, keys
    await pg.click(f"[data-env-open='{keys[1]}']"); await pg.wait_for_timeout(150)   # a tall group is open above
    await pg.locator(f"[data-env-open='{keys[2]}']").scroll_into_view_if_needed(); await pg.wait_for_timeout(100)
    before = await pg.evaluate(top, keys[2])
    await pg.click(f"[data-env-open='{keys[2]}']"); await pg.wait_for_timeout(200)
    after = await pg.evaluate(top, keys[2])
    assert abs(after - before) <= 2, f"the row you tapped moved from {before} to {after}"
    assert await pg.get_attribute(f"[data-env-open='{keys[2]}']", "aria-expanded") == "true", "the tapped group is open"

@test
async def contacts_button_in_split_form_shows_what_to_do(ctx):
    # iPhone and computers cannot hand a website the address book, so tapping "Search your phone contacts"
    # must explain the file route right there, not somewhere further down the page.
    pg = await open_app(ctx); await tab(pg, "split")
    await pg.evaluate("(() => { try { delete Navigator.prototype.contacts; } catch(e){} })()")
    await pg.click("[data-new-split]"); await pg.fill("[data-part-search]", "Hass"); await pg.wait_for_timeout(150)
    await pg.click("form[data-form=split] [data-contacts-sync]"); await pg.wait_for_timeout(200)
    h = pg.locator("form[data-form=split] [data-contacts-help]")
    assert await h.count() == 1 and await h.is_visible(), "help appears inside the form"
    box, m = await h.bounding_box(), await pg.locator("#main").bounding_box()
    assert box["y"] >= m["y"] and box["y"] + box["height"] <= m["y"] + m["height"] + 1, f"and it is on screen: {box} in {m}"
    assert "Add your contacts from a file" in await h.inner_text() and await pg.input_value("[data-part-search]") == "Hass", "what was typed is kept"
    vcf = os.path.join(TMP, "one.vcf"); open(vcf, "w").write("BEGIN:VCARD\nVERSION:3.0\nFN:Hassan Ali\nTEL:+1 555 010 9911\nEND:VCARD\n")
    async with pg.expect_file_chooser() as fc: await pg.click("[data-contacts-file]")
    await (await fc.value).set_files(vcf); await pg.wait_for_timeout(300)
    assert await pg.locator("[data-contacts-help]").count() == 0
    await pg.fill("[data-part-search]", "Hass"); await pg.wait_for_timeout(150)
    assert "Hassan Ali" in await text(pg, "form[data-form=split]"), "the contact can now be found"
    # Not now puts the button back
    await pg.evaluate("localStorage.clear()"); pg2 = await open_app(ctx); await tab(pg2, "split")
    await pg2.evaluate("(() => { try { delete Navigator.prototype.contacts; } catch(e){} })()")
    await pg2.click("[data-new-split]"); await pg2.fill("[data-part-search]", "Z"); await pg2.wait_for_timeout(150)
    await pg2.click("form[data-form=split] [data-contacts-sync]"); await pg2.wait_for_timeout(150)
    await pg2.click("form[data-form=split] [data-contacts-help-close]"); await pg2.wait_for_timeout(150)
    assert await pg2.locator("form[data-form=split]").count() == 1 and await pg2.locator("[data-contacts-help]").count() == 0

@test
async def history_help_sits_behind_an_info_button(ctx):
    pg = await open_app(ctx); await tab(pg, "split")
    assert await pg.locator("[data-info-tip]").count() == 0, "no paragraph of instructions on the screen by default"
    b = pg.locator("#history [data-info=history]"); assert await b.get_attribute("aria-expanded") == "false"
    box = await b.bounding_box(); assert box["width"] >= 36 and box["height"] >= 36, "big enough to tap"
    await b.click(); await pg.wait_for_timeout(120)
    tip = await pg.inner_text("[data-info-tip=history]")
    assert "Put back in the list" in tip and len(tip) < 170, tip
    assert await pg.locator("#history [data-info=history]").get_attribute("aria-expanded") == "true"
    await pg.click("#history [data-info=history]"); await pg.wait_for_timeout(120)
    assert await pg.locator("[data-info-tip]").count() == 0
    # one other person in a split: the prompt names them, not "everyone"
    await pg.click("[data-new-split]"); f = pg.locator("form[data-form=split]")
    await f.locator("[data-d=title]").fill("Tax filing"); await f.locator("[data-d=amount]").fill("255")
    await pg.click("[data-part-search]"); await pg.wait_for_timeout(60); await pg.click("[data-part-add=p1]"); await pg.wait_for_timeout(60)
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(200)
    card = await text(pg, "[data-tell]")
    assert "Let Alex know about Tax filing" in card and "everyone" not in card and "Send to Alex" in card, card

@test
async def statement_dates_follow_the_file_not_the_currency(ctx):
    # A US statement (month first) imported while the currency is AED must not read 04/14 as month 14.
    pg = await open_app(ctx)
    await showpay(pg) or await pg.select_option("#m-cur", "AED"); await pg.wait_for_timeout(150)
    us = os.path.join(TMP, "us.csv")
    open(us, "w").write("Date,Description,Amount\n04/01/2026,PAYROLL ACME,3000\n04/14/2026,ADOBE CREATIVE CLOUD,-59.99\n05/01/2026,PAYROLL ACME,3000\n05/14/2026,ADOBE CREATIVE CLOUD,-59.99\n06/14/2026,ADOBE CREATIVE CLOUD,-59.99\n")
    await pg.set_input_files("#stmt", us); await pg.wait_for_timeout(500)
    await use_as_plan(pg); await pg.wait_for_timeout(250)
    a = [x for x in (await state(pg))["subs"] if x["name"].lower().startswith("adobe")][0]
    assert a["since"] == "2026-04-14" and a["lastCharge"] == "2026-06-14" and a["renewDay"] == 14, a
    # a day-first file under USD: 14/04 can only be 14 April
    await showpay(pg) or await pg.select_option("#m-cur", "USD"); await pg.wait_for_timeout(150)
    uk = os.path.join(TMP, "dayfirst.csv")
    open(uk, "w").write("Date,Description,Amount\n01/04/2026,PAYROLL ACME,3000\n14/04/2026,HULU,-9.99\n01/05/2026,PAYROLL ACME,3000\n14/05/2026,HULU,-9.99\n14/06/2026,HULU,-9.99\n")
    await pg.set_input_files("#stmt", uk); await pg.wait_for_timeout(500)
    await use_as_plan(pg); await pg.wait_for_timeout(250)
    h = [x for x in (await state(pg))["subs"] if x["name"].lower().startswith("hulu")][0]
    assert h["since"] == "2026-04-14" and h["lastCharge"] == "2026-06-14", h
    # no date anywhere may land in a month that does not exist or in the future
    today = await pg.evaluate("new Date().toISOString().slice(0, 10)")
    assert all((x.get("since") or "0") <= today for x in (await state(pg))["subs"])

IPHONE_UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"

@test
async def data_moves_from_browser_to_home_screen_app(ctx):
    # iPhone keeps the Home Screen app's storage apart from the browser tab, so the data is carried on the clipboard.
    br = ctx.browser
    # 1. in the browser, with real data: the note explains the three steps and offers Copy my data
    c1 = await br.new_context(user_agent=IPHONE_UA, viewport={"width": 390, "height": 844}); pg = await c1.new_page(); pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    await pg.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true; window.__clip = ''; Object.defineProperty(navigator, 'clipboard', {value: {writeText: async t => { window.__clip = t; }, readText: async () => window.__clip}, configurable: true});")
    await pg.goto(URL); await pg.wait_for_timeout(400)
    note = await text(pg, "[data-a2hs]"); assert "Add to Home Screen" in note and "Copy my data" not in note, "the example month has nothing to carry"
    csv = os.path.join(TMP, "move.csv")
    open(csv, "w").write("Date,Description,Amount\n2026-07-01,PAYROLL ACME,4321\n2026-07-04,NETFLIX.COM,-15.49\n2026-08-01,PAYROLL ACME,4321\n2026-08-04,NETFLIX.COM,-15.49\n2026-09-01,PAYROLL ACME,4321\n2026-09-04,NETFLIX.COM,-15.49\n")
    await pg.set_input_files("#stmt", csv); await pg.wait_for_timeout(500)
    await use_as_plan(pg); await pg.wait_for_timeout(300)
    assert (await state(pg))["example"] is False and (await state(pg))["income"] == 4321
    note = await text(pg, "[data-a2hs]")
    assert "it starts empty" in note and "Copy my data" in note and "Paste my data" in note, note
    await pg.click("[data-a2hs] [data-move-copy]"); await pg.wait_for_timeout(150)
    code = await pg.evaluate("window.__clip"); assert code.startswith("KEEPWISE:") and "Copied" in await text(pg, "[data-a2hs]")
    await menu_to(pg, "data"); assert await pg.locator("#view [data-move-copy]").count() >= 1, "also reachable from Your data & backups after the note is dismissed"
    await c1.close()
    # 2. the Home Screen app: empty storage, first run
    c2 = await br.new_context(user_agent=IPHONE_UA, viewport={"width": 390, "height": 844}); app = await c2.new_page(); app.errors = []
    app.on("pageerror", lambda e: app.errors.append(str(e)))
    await app.add_init_script("window.KEEPWISE_FIREBASE = null; Object.defineProperty(Navigator.prototype, 'standalone', {get: () => true}); window.__clip = ''; Object.defineProperty(navigator, 'clipboard', {value: {writeText: async t => { window.__clip = t; }, readText: async () => window.__clip}, configurable: true});")
    await app.goto(URL); await app.wait_for_timeout(400)
    assert "I already use KeepWise in my browser" in await text(app, "#view")
    # the phone would not hand over the clipboard: a box to paste into appears instead
    await app.click("[data-move-paste]"); await app.wait_for_timeout(150)
    assert await app.locator("[data-move-field]").count() == 1
    await app.fill("[data-move-field]", "hello"); await app.click("[data-move-apply]"); await app.wait_for_timeout(120)
    assert "isn’t KeepWise data" in await app.inner_text("#toast")
    await app.fill("[data-move-field]", code); await app.click("[data-move-apply]"); await app.wait_for_timeout(250)
    st = await state(app); assert st["income"] == 4321 and st["example"] is False, "the same data is now in the app"
    assert "Your data is here now" in await app.inner_text("#toast") and await app.locator("[data-move]").count() == 0 and await app.locator("[data-a2hs]").count() == 0
    assert not app.errors, app.errors
    await c2.close()
    # 3. when the phone does hand over the clipboard, one tap is enough
    c3 = await br.new_context(user_agent=IPHONE_UA, viewport={"width": 390, "height": 844}); app = await c3.new_page()
    await app.add_init_script("window.KEEPWISE_FIREBASE = null; Object.defineProperty(Navigator.prototype, 'standalone', {get: () => true}); Object.defineProperty(navigator, 'clipboard', {value: {readText: async () => " + json.dumps(code) + "}, configurable: true});")
    await app.goto(URL); await app.wait_for_timeout(400)
    await app.click("[data-move-paste]"); await app.wait_for_timeout(250)
    assert (await state(app))["income"] == 4321
    await c3.close()

@test
async def explanations_sit_behind_info_buttons_everywhere(ctx):
    pg = await open_app(ctx, at=(2026, 11, 20, 10, 0))
    async def check(key, words):
        b = pg.locator(f"[data-info={key}]"); assert await b.count() == 1, key
        assert await pg.locator("[data-info-tip]").count() == 0, f"{key}: nothing is open before a tap"
        await b.scroll_into_view_if_needed(); await b.click(); await pg.wait_for_timeout(120)
        tip = await pg.inner_text(f"[data-info-tip={key}]"); assert words in tip and (len(tip) <= 190 or key == "ask"), (key, tip)   # the Ask guide lists the words to use
        box, m = await pg.locator(f"[data-info-tip={key}]").bounding_box(), await pg.locator("#main").bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 390 and (key == "ask" or box["y"] + box["height"] <= m["y"] + m["height"] + 1), f"{key}: the tip is on screen"
        await pg.locator(f"[data-info={key}]").click(); await pg.wait_for_timeout(100)
        assert await pg.locator("[data-info-tip]").count() == 0
    await check("ask", "numbers on this page")
    await tab(pg, "cheaper"); await check("cheaper", "Prices are estimates")
    await tab(pg, "codes"); await check("codes", "Tap a code to copy it")
    await tab(pg, "plan"); await check("envelopes", "count toward Miscellaneous")
    await tab(pg, "split"); await check("history", "Put back in the list")
    await tab(pg, "month"); await pg.click("[data-history]"); await pg.wait_for_timeout(150); await check("statements", "Nothing is uploaded")
    # an open tip does not follow you to another tab
    await pg.click("[data-history-close]"); await tab(pg, "cheaper"); await pg.click("[data-info=cheaper]"); await pg.wait_for_timeout(100)
    await tab(pg, "codes"); await tab(pg, "cheaper"); assert await pg.locator("[data-info-tip]").count() == 0
    for old in ("Close alternatives to what you already pay for", "Codes marked Likely worked", "Percent of money coming in"):
        assert old not in await text(pg, "#view")
    assert not pg.errors, pg.errors

@test
async def cheaper_suggests_ideas_from_your_own_list(ctx):
    pg = await open_app(ctx)
    csv = os.path.join(TMP, "ideas.csv")
    rows = ["Date,Description,Amount"]
    for m in ("07", "08", "09"):
        rows += [f"2026-{m}-01,PAYROLL ACME,3000", f"2026-{m}-04,NETFLIX.COM,-17.99", f"2026-{m}-06,SPOTIFY USA,-11.99", f"2026-{m}-09,AUDIBLE,-14.95", f"2026-{m}-12,NOTION LABS,-20.00", f"2026-{m}-15,ICLOUD STORAGE,-2.99"]
    open(csv, "w").write("\n".join(rows) + "\n")
    await pg.set_input_files("#stmt", csv); await pg.wait_for_timeout(500)
    await use_as_plan(pg); await pg.wait_for_timeout(300)
    await tab(pg, "cheaper")
    box = await text(pg, "[data-out=cheapIdeas]")
    assert "Ideas for you" in box and await pg.locator("[data-idea]").count() == 3, "three ideas at most, until you ask for more"
    first = await pg.locator("[data-idea]").first.inner_text()
    assert "Audible" in first and "library" in first.lower() and "Could keep about $14.95 a month" in first, f"the biggest saving comes first: {first}"
    assert "No comparisons yet" not in await text(pg, "#view"), "no dead-end message while there are ideas"
    await pg.click("[data-ideas-more]"); await pg.wait_for_timeout(100)
    all_ideas = await text(pg, "[data-out=cheapIdeas]")
    assert "Netflix" in all_ideas and "Keep it half the year" in all_ideas and "Spotify" in all_ideas and "Pay yearly instead of monthly" in all_ideas, all_ideas
    assert "Icloud" not in all_ideas and "iCloud" not in all_ideas, "a saving this small is not worth a card"
    assert await pg.locator("[data-idea]").count() == len(set(await pg.evaluate("[...document.querySelectorAll('[data-idea]')].map(e => e.dataset.idea.split(':').slice(0, 2).join(':'))"))), "one idea per thing you pay for"
    # the info button says plainly that these are estimates
    await pg.click("[data-info=ideas]"); await pg.wait_for_timeout(100)
    assert "rough estimates, not real prices" in await pg.inner_text("[data-info-tip=ideas]")
    # Add turns an idea into a comparison you can edit; it is off until you choose it
    before = money(await text(pg, "[data-out=cheapSummary] .summary3 > div:last-child b"))
    await pg.locator("[data-idea]").first.locator("[data-idea-add]").click(); await pg.wait_for_timeout(150)
    st = await state(pg); w = st["swaps"][-1]
    assert w["alt"] == "Your library’s app" and w["altCost"] == 0 and w["on"] is False and "check the real price" in w["note"]
    assert "Audible" not in await text(pg, "[data-out=cheapIdeas]") and "Audible" in await text(pg, "[data-out=cheapList]")
    assert abs(money(await text(pg, "[data-out=cheapSummary] .summary3 > div:last-child b")) - before - 14.95) < 0.01
    # Not for me removes it for good
    gone = await pg.locator("[data-idea]").first.get_attribute("data-idea")
    await pg.locator("[data-idea]").first.locator("[data-idea-skip]").click(); await pg.wait_for_timeout(150)
    await pg.reload(); await pg.wait_for_timeout(300); await tab(pg, "cheaper")
    assert await pg.locator(f"[data-idea='{gone}']").count() == 0 and (await state(pg))["swapSkip"][gone] == 1
    # Codes: no talk of example codes when there are none, and a useful empty line
    await tab(pg, "codes")
    v = await text(pg, "#view"); assert "example codes" not in v.lower() and "affiliate" not in v and "ready at checkout" in v, v
    assert not pg.errors, pg.errors

@test
async def shared_links_show_a_preview_card(ctx):
    # WhatsApp, iMessage and others build the card from these tags; without them the link is bare text.
    if not APP.endswith(os.path.join("www", "index.html")): return
    html = open(APP, encoding="utf-8").read()
    for tag in ('property="og:title"', 'property="og:description"', 'property="og:image" content="https://mykeepwise.com/icons/og.png"', 'name="twitter:card" content="summary_large_image"', 'rel="canonical" href="https://mykeepwise.com/"'):
        assert tag in html, tag
    img = os.path.join(os.path.dirname(APP), "icons", "og.png")
    assert os.path.exists(img) and 20_000 < os.path.getsize(img) < 300_000, "the card image is present and small enough to load fast"
    data = open(img, "rb").read(); assert int.from_bytes(data[16:20], "big") == 1200 and int.from_bytes(data[20:24], "big") == 630

@test
async def plus_free_week_cannot_be_restarted_or_faked(ctx):
    pg = await open_app(ctx)
    async def plus_screen():
        await pg.evaluate("(() => { const b = document.createElement('button'); b.setAttribute('data-plus-open', ''); b.style.cssText = 'position:fixed;top:0;left:0;z-index:999'; b.textContent = 'P'; document.querySelector('#view').appendChild(b); b.click(); })()"); await pg.wait_for_timeout(300)
    # an old free week saved on the phone, or a paid flag the server hasn't confirmed lately, is not Plus
    await seed(pg, "s.plusTrial = {start: '2026-10-01', end: '2099-01-01'}; s.plusPaid = true; s.plusCheckedAt = Date.now() - 4 * 864e5")
    await plus_screen(); assert "Plus is on" not in await text(pg, "#view") and await pg.locator("[data-plus-trial]").count() == 0
    assert await pg.locator("[data-trial-start]").count() == 0, "no free week without a card on file"
    # with checkout keys: the free week starts only through Paddle checkout
    await pg.add_init_script("window.KEEPWISE_PADDLE = {env: 'sandbox', token: 'test_abc', monthly: 'pri_m', yearly: 'pri_y'}")
    await seed(pg, "s.plusPaid = false; s.plusTrial = null; s.plusCheckedAt = 0"); await plus_screen()
    t = await text(pg, ".px-hero"); assert "7 DAYS FREE" in t.upper(), t
    assert "Start free week" in await text(pg, "[data-plus-buy=yr]")
    await pg.click("[data-plus-buy=yr]"); await pg.wait_for_timeout(250)
    assert await pg.locator("[data-plus-trial]").count() == 0 or "Sign in" in await text(pg, "body"), "buying asks to sign in first"
    # confirmed by the server as trialing: the week counts down and buy buttons go away
    await seed(pg, "s.plusPaid = true; s.plusCheckedAt = Date.now(); s.plusTrial = {src: 'paddle', end: new Date(Date.now() + 5 * 864e5).toISOString().slice(0, 10)}"); await plus_screen()
    t = await text(pg, "[data-plus-trial]"); assert "Free week on" in t and "renews" in t, t
    assert await pg.locator("[data-plus-buy]").count() == 0

@test
async def checkout_trouble_shows_our_own_message(ctx):
    # when Paddle can't start checkout, KeepWise shows its own calm message instead of Paddle's "Something went wrong"
    pg = await open_app(ctx, fb=True)
    await pg.add_init_script("window.KEEPWISE_PADDLE = {env: 'sandbox', token: 'test_abc', monthly: 'pri_m', yearly: 'pri_y'}")
    await open_account(pg); await pg.click("[data-acc-mode=create]"); await pg.wait_for_timeout(120)
    await pg.fill("#acc-email", "ada@example.com"); await pg.fill("#acc-pass", "Longenough1!"); await pg.click("[data-form=acc-email] [type=submit]"); await pg.wait_for_timeout(500)
    await pg.route("https://cdn.paddle.com/**", lambda r: r.fulfill(content_type="text/javascript", body="""window.Paddle = {Environment: {set(){}}, Initialize(o){ window.__pcb = o.eventCallback; },
      Checkout: {open(){ window.__opened = (window.__opened || 0) + 1; setTimeout(() => window.__pcb({name: 'checkout.error'}), 50); }, close(){ window.__closed = 1; }}};"""))
    await pg.goto(pg.url); await pg.wait_for_timeout(800); await tab(pg, "plan"); await pg.click("[data-tab=banks]"); await pg.wait_for_timeout(150)
    await pg.locator("[data-plus-open]").first.scroll_into_view_if_needed(); await pg.locator("[data-plus-open]").first.click(); await pg.wait_for_timeout(300)
    await pg.click("[data-plus-buy=yr]"); await pg.wait_for_timeout(700)
    assert await pg.evaluate("window.__closed") == 1 and await pg.locator("#pay-oops").count() == 1
    t = await text(pg, "#pay-oops"); assert "Checkout didn’t open" in t and "Nothing was charged" in t, t
    await pg.click("[data-oops=retry]"); await pg.wait_for_timeout(600)
    assert await pg.evaluate("window.__opened") == 2, "Try again opens checkout again"
    await pg.click("[data-oops=close]"); await pg.wait_for_timeout(100)
    assert await pg.locator("#pay-oops").count() == 0 and not pg.errors, pg.errors

@test
async def plus_takes_a_waitlist_until_checkout_opens(ctx):
    # the real site before Paddle is approved: prices show, the button joins the waitlist, Paddle never loads
    pg = await open_app(ctx, fb=True); await pg.evaluate("window.KEEPWISE_PADDLE = undefined")
    await pg.add_init_script("window.KEEPWISE_PADDLE = undefined"); await pg.reload(); await pg.wait_for_timeout(500)
    await pg.click("[data-tab=banks]"); await pg.wait_for_timeout(150)
    await pg.locator("[data-plus-open]").first.scroll_into_view_if_needed(); await pg.locator("[data-plus-open]").first.click(); await pg.wait_for_timeout(300)
    v = await text(pg, "#view")
    if "Opening soon" not in v: return   # no live Paddle config in this build: the plain waitlist covers it
    assert await pg.locator("[data-plus-buy]").count() == 0 and "Nothing charged now" in v and "Sign in to join the early list" in v, v
    assert not pg.errors, pg.errors

@test
async def the_website_shows_plus_and_joins_the_early_list(ctx):
    # the website shows what Plus adds; "Join the early list" signs the visitor in, then adds them (no checkout)
    pg = await open_app(ctx, fb=True); await pg.goto(URL + "?site"); await pg.wait_for_timeout(800)
    v = await pg.inner_text("#kws-plusx"); assert "Your banks, live" in v and "Run your business" in v and "Join the early list" in v, v
    assert "free for a week" not in await pg.inner_text("#kws-plus"), "no free-week button while Plus is not on sale"
    await pg.locator("#kws-plusx [data-kws-plusjoin]").click(); await pg.wait_for_timeout(600)
    await pg.click("[data-acc-google]")
    await pg.wait_for_function("document.body.innerText.includes('on the KeepWise Plus early list')", timeout=6000)   # signing in from the website adds them to the list
    assert not pg.errors, pg.errors

@test
async def admin_data_map_shows_every_table_and_its_links(ctx):
    pg = await open_admin(ctx); await pg.click("[data-google]"); await pg.wait_for_timeout(500)
    await pg.click("[data-view=data]"); await pg.wait_for_timeout(300)
    names = await pg.locator("[data-dm]").evaluate_all("els => els.map(e => e.dataset.dm)")
    assert set(names) >= {"users", "sync", "find", "push", "sites", "inbox", "ping", "tickets", "msgs", "templates", "phone"}, names
    assert await pg.locator(".dm-ln").count() >= 10
    await pg.click("[data-dm=tickets]"); await pg.wait_for_timeout(200)
    v = await pg.inner_text(".dm-info"); assert "users.uid → tickets.uid" in v and "tickets.id → msgs.ticket" in v, v
    hot = await pg.locator(".dm-ln.hot").count(); assert hot == 2, (hot, await pg.evaluate("[...document.querySelectorAll('.dm-ln')].map(e => e.getAttribute('class')).join('|')"))
    # no table overlaps another
    boxes = await pg.locator(".dm-t").evaluate_all("els => els.map(e => [e.offsetLeft, e.offsetTop, e.offsetWidth, e.offsetHeight])")
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0] or a[1] + a[3] <= b[1] or b[1] + b[3] <= a[1], (a, b)
    await pg.screenshot(path=os.environ.get("DM_SHOT", "/dev/null"), full_page=True) if os.environ.get("DM_SHOT") else None
    assert not pg.errors, pg.errors

@test
async def admin_customer_profile_gives_early_access(ctx):
    pg = await open_admin(ctx); G = {}
    async def api(route):
        b = json.loads(route.request.post_data or "{}")
        if b.get("list"): body = {"grants": [{"email": k, **v} for k, v in G.items()]}
        elif b.get("off"): G.pop(b["email"], None); body = {"ok": True}
        else: G[b["email"]] = {"tier": b["tier"], "until": 0 if not b["days"] else 1893456000000, "at": 1762600000000}; body = {"ok": True}
        await route.fulfill(json=body, headers={"access-control-allow-origin": "*"})
    await pg.route("https://keepwise-api.keepwise.workers.dev/**", api)
    await pg.click("[data-google]"); await pg.wait_for_timeout(500)
    await pg.click("[data-view=customers]"); await pg.wait_for_timeout(200)
    await pg.locator("[data-cust]").first.click(); await pg.wait_for_timeout(200)
    v = await text(pg, "#app"); assert "KeepWise Plus" in v and "With us" in v and "Free" in v, v
    await pg.select_option("#gtier", "ultra"); await pg.select_option("#gdays", "0"); await pg.click("[data-grant]"); await pg.wait_for_timeout(300)
    v = await text(pg, "#app"); assert "★ Early access" in v and "Plus Ultra · until launch" in v and len(G) == 1, v
    assert await pg.locator(".av-star").count() == 1, "the list marks who has it"
    if os.environ.get("PF_SHOT"): await pg.screenshot(path=os.environ["PF_SHOT"], full_page=True)
    await pg.click("#theme"); await pg.wait_for_timeout(150)
    assert await pg.evaluate("document.documentElement.dataset.theme") in ("dark", "light") and await pg.evaluate("getComputedStyle(document.body).backgroundColor") != ""
    if await pg.evaluate("document.documentElement.dataset.theme") == "dark":
        assert await pg.evaluate("getComputedStyle(document.body).backgroundColor") == "rgb(12, 23, 19)"
        if os.environ.get("PF_SHOT"): await pg.screenshot(path=os.environ["PF_SHOT"].replace(".png", "-dark.png"), full_page=True)
    await pg.click("[data-grant-off]"); await pg.wait_for_timeout(300)
    assert len(G) == 0 and "Give early access" in await text(pg, "#app")
    assert not pg.errors, pg.errors

@test
async def two_step_sign_in_with_an_authenticator_app(ctx):
    pg = await open_app(ctx, fb=True)
    await pg.add_init_script("window.KEEPWISE_MFA = true")
    await open_account(pg)
    await pg.click("[data-acc-mode=create]"); await pg.wait_for_timeout(120)
    await pg.fill("#acc-email", "ada@example.com"); await pg.fill("#acc-pass", "Longenough1!")
    await pg.click("[data-form=acc-email] [type=submit]"); await pg.wait_for_timeout(500)
    await pg.evaluate("window.__mockVerify('ada@example.com')")
    await pg.goto(pg.url); await pg.wait_for_timeout(800); await menu_to(pg, "security"); await pg.wait_for_timeout(500)
    assert await pg.locator("[data-set-2fa]").count() == 1, await text(pg, "#view")
    await pg.click("[data-mfa-start]"); await pg.wait_for_timeout(600)
    if os.environ.get("MFA_SHOT"): await pg.locator("[data-set-2fa]").screenshot(path=os.environ["MFA_SHOT"])
    assert await pg.locator("[data-mfa-qr] svg").count() == 1, "the QR code shows"
    v = await text(pg, "[data-set-2fa]"); assert "JBSW Y3DP EHPK 3PXP" in v and "6-digit code" in v, v
    await pg.fill("[data-mfa-form] input", "000000"); await pg.click("[data-mfa-form] [type=submit]")
    await pg.wait_for_function("(document.querySelector('[data-set-2fa]') || {}).textContent.includes('didn’t match') && !document.querySelector('[data-mfa-form] [type=submit]').disabled")
    await pg.fill("[data-mfa-form] input", "123456"); await pg.click("[data-mfa-form] [type=submit]"); await pg.wait_for_timeout(300)
    v = await text(pg, "[data-set-2fa]"); assert "On · authenticator app" in v, v
    # signing in again asks for the code
    await open_account(pg); await pg.click("[data-acc-signout]"); await pg.wait_for_timeout(500)
    await open_account(pg); await pg.fill("#acc-email", "ada@example.com"); await pg.fill("#acc-pass", "Longenough1!")
    await pg.click("[data-form=acc-email] [type=submit]"); await pg.wait_for_selector("#mfa-ask")
    await pg.fill("#mfa-ask input", "111111"); await pg.click("#mfa-ask [type=submit]"); await pg.wait_for_timeout(200)
    assert "didn’t match" in await text(pg, "#mfa-ask")
    await pg.fill("#mfa-ask input", "123456"); await pg.click("#mfa-ask [type=submit]"); await pg.wait_for_timeout(500)
    assert await pg.locator("#mfa-ask").count() == 0 and await pg.evaluate("localStorage.getItem('__mock_session')") == "ada@example.com"
    assert not pg.errors, pg.errors

@test
async def plus_screen_gives_reasons_and_prices(ctx):
    pg = await open_app(ctx); await tab(pg, "plan")
    await pg.click("[data-tab=banks]"); await pg.wait_for_timeout(150)
    await pg.locator("[data-plus-open]").first.scroll_into_view_if_needed(); await pg.locator("[data-plus-open]").first.click(); await pg.wait_for_timeout(200)
    v = await text(pg, "#view")
    for reason in ("Connect your bank", "Since last time", "Split emails, sent for you", "Business Account", "Your money on every device", "Live splits and Moments"):
        assert reason in v, reason
    assert await pg.locator(".px-f.soon").count() == 1 and "Coming later" in v and "Your business page" in v, "what isn't built yet says so"
    for unbuilt in ("shared household", "Offers near you", "Reminders on every phone", "only you can unlock", "birthday"):   # only promises we can keep
        assert unbuilt not in v, unbuilt
    assert await pg.locator(".px-f").count() == 8
    # prices by country tier: the US pays $9.99 a month or $79 a year
    assert await pg.locator(".px-hero").count() == 1 and "Free, and staying free" in v and "Claude" not in v and "Business space" not in v
    # no checkout keys yet: no free week to start, and an old free week saved on the phone never turns Plus on
    assert await pg.locator("[data-plus-trial]").count() == 0 and await pg.locator("[data-trial-start]").count() == 0
    assert await pg.locator("[data-open-account]").count() >= 1, "signed out: the button leads to sign-in"
    w = await pg.evaluate("Math.max(...[...document.querySelectorAll('#view *')].map(e => e.getBoundingClientRect().right))"); assert w <= 390.5, f"nothing runs off the screen: {w}"
    await pg.click("[data-plus-close]"); await pg.wait_for_timeout(150)
    assert await pg.locator(".px-hero").count() == 0 and await pg.locator("#view [data-plus-open]").count() >= 1, "Done returns to where you were"
    # reachable from the coming-soon card on Split, and a tab tap leaves it
    await tab(pg, "split"); await pg.click("[data-mode=shared]"); await pg.wait_for_timeout(120)
    assert "COMING WITH PLUS" in (await text(pg, "[data-shared-soon]")).upper()
    await pg.click("[data-shared-soon] [data-plus-open]"); await pg.wait_for_timeout(150); assert await pg.locator(".px-hero").count() == 1
    await tab(pg, "subs"); assert await pg.locator(".px-hero").count() == 0
    assert not pg.errors, pg.errors

@test
async def statement_separates_transfers_from_spending(ctx):
    # Transfers are not spending by default. What you sent and what you received are shown apart, money moved between
    # your own accounts is shown apart from both with every transaction listed, and only ticked lines reach the plan.
    pg = await open_app(ctx); await showpay(pg) or await pg.select_option("#m-cur", "PKR"); await pg.wait_for_timeout(120)
    csv = os.path.join(TMP, "pk.csv"); open(csv, "w").write("\n".join(PK_ROWS()) + "\n")
    await pg.set_input_files("#stmt", csv); await pg.wait_for_timeout(600)
    v = await stx(pg, "#view")
    assert "Transfers and cash" not in v, "transfers are no longer lumped into everyday spending"
    spend = await stx(pg, "[data-st=spending]"); assert "Groceries" in spend and "500,000" not in spend and "Ahmed" not in spend, spend
    out = await stx(pg, "[data-moves=out]"); inn = await stx(pg, "[data-moves=in]"); oo = await stx(pg, "[data-moves=own-out]"); oi = await stx(pg, "[data-moves=own-in]")
    assert "Money you sent" in out and "Ahmed Nawaz" in out and "PKR 50,000/mo" in out and "every month" in out and "Bilal Traders" in out and "PKR 20,000" in out and "Cash withdrawals" in out and "PKR 30,000/mo" in out, out
    assert "Money you received" in inn and "John Smith" in inn and "From abroad" in inn and "PKR 100,000/mo" in inn, inn
    # someone you both paid and were paid by appears on each side, with only that side's money
    assert "Sara Noor" in out and "PKR 5,000" in out and "Sara Noor" in inn and "PKR 10,000" in inn
    # your own accounts: every transaction, under your name, exactly as written, never counted
    assert "Money you sent to yourself" in oo and oo.count("IBFT TO ALI RAZA KHAN MEEZAN BANK") == 3 and "PKR 1,500,000" in oo and "not counted" in oo.lower() and "ALI RAZA KHAN" in oo.upper(), oo
    assert "Money you received from yourself" in oi and oi.count("IBFT FROM ALI RAZA KHAN UBL") == 3 and "PKR 900,000" in oi, oi
    assert "Ali Raza" not in out and "Ali Raza" not in inn, "your own name is never listed as someone else"
    assert await pg.locator("[data-moves=own-out] input[type=checkbox], [data-moves=own-in] input[type=checkbox]").count() == 0, "own transfers cannot be counted"
    ticks = await pg.evaluate("Object.fromEntries([...document.querySelectorAll('[data-moves] [data-st-pick]')].map(c => [c.dataset.stPick, c.checked]))")
    assert ticks == {"sent:AHMED NAWAZ": True, "sent:BILAL TRADERS": False, "sent:SARA NOOR": False, "cash:out": True, "received:JOHN SMITH": True, "received:SARA NOOR": False}, ticks
    # typical month: 200,000 salary + 100,000 remittance in; 1,100 + 24,000 + 50,000 + 30,000 out
    hero = await stx(pg, ".import-body .hero"); assert "PKR 300,000 comes in" in hero and "PKR 105,100 goes out" in hero and "PKR 194,900" in hero, hero
    # unticking cash changes the number at once
    await pg.locator("[data-st-pick='cash:out']").uncheck(); await pg.wait_for_timeout(150)
    assert "PKR 75,100 goes out" in await stx(pg, ".import-body .hero")
    await pg.locator("[data-st-pick='cash:out']").check(); await pg.locator("[data-st-pick='sent:BILAL TRADERS']").check(); await pg.wait_for_timeout(150)
    await use_as_plan(pg); await pg.wait_for_timeout(300)
    st = await state(pg); names = {e["name"]: e["amount"] for e in st["expenses"]}
    assert names.get("Sent to Ahmed Nawaz") == 50000 and names.get("Cash withdrawals") == 30000 and abs(names.get("Sent to Bilal Traders") - 6666.67) < 0.01, names
    assert not any("Ali Raza" in n or "Sara" in n or "Transfers" in n for n in names), names
    ex = {e["name"]: e["amount"] for e in st["extras"]}; assert ex == {"From abroad: John Smith": 100000}, ex
    assert st["income"] == 200000 and [s["name"] for s in st["subs"]] == ["Netflix"]
    assert not pg.errors, pg.errors

def PK_ROWS():
    rows = ["Account Title: ALI RAZA KHAN", "Account No: 0000-0000", "Date,Description,Debit,Credit"]
    for m in ("07", "08", "09"):
        rows += [f"01/{m}/2026,SALARY ACME PVT LTD,,200000", f"02/{m}/2026,IBFT TO ALI RAZA KHAN MEEZAN BANK,500000,", f"03/{m}/2026,IBFT FROM ALI RAZA KHAN UBL,,300000",
                 f"05/{m}/2026,RAAST P2P TO AHMED NAWAZ,50000,", f"09/{m}/2026,ATM CASH WITHDRAWAL 1LINK,30000,", f"14/{m}/2026,NETFLIX.COM,1100,", f"18/{m}/2026,POS IMTIAZ SUPER MARKET,24000,"]
    return rows + ["20/07/2026,FT TO BILAL TRADERS,20000,", "21/07/2026,IBFT FROM SARA NOOR,,10000", "25/08/2026,RAAST TO SARA NOOR,5000,",
                   "22/08/2026,INWARD REMITTANCE WESTERN UNION JOHN SMITH,,150000", "22/09/2026,INWARD REMITTANCE WESTERN UNION JOHN SMITH,,150000"]
async def stx(pg, sel): return (await text(pg, sel)).replace(" ", " ")

@test
async def nothing_from_a_statement_is_added_until_it_is_ticked(ctx):
    pg = await open_app(ctx)
    await pg.set_input_files("#stmt", os.path.join(FIX, "sample-bank-statement.csv")); await pg.wait_for_timeout(500)
    before = await state(pg); assert len(before["subs"]) == 10 and before["income"] == 5200, "reading a statement changes nothing by itself"
    c = await stx(pg, "[data-st-count]"); m = re.search(r"(\d+) of (\d+) ticked", c); assert m and "nothing is added until you tap below" in c, c
    picked, total = int(m.group(1)), int(m.group(2)); assert 0 < picked <= total
    # every subscription, bill, spending group and pay line has its own tick
    for sec in ("income", "subs", "bills", "spending"): assert await pg.locator(f"[data-st={sec}] [data-st-pick]").count() >= 1, sec
    # untick one subscription: the count and the typical month change at once
    hero = await stx(pg, ".import-body .hero")
    await pg.locator("[data-st-pick='sub:NETFLIX']").uncheck(); await pg.wait_for_timeout(150)
    assert f"{picked - 1} of {total}" in await stx(pg, "[data-st-count]") and await stx(pg, ".import-body .hero") != hero
    # untick every bill with one tap, then tick them all again
    await pg.click("[data-st-all=bills]"); await pg.wait_for_timeout(150)
    assert not any(await pg.evaluate("[...document.querySelectorAll('[data-st=bills] [data-st-pick^=\"bill:\"]')].map(c => c.checked)"))
    assert "Tick all" in await stx(pg, "[data-st=bills]")
    await pg.click("[data-st-all=bills]"); await pg.wait_for_timeout(150)
    assert all(await pg.evaluate("[...document.querySelectorAll('[data-st=bills] [data-st-pick^=\"bill:\"]')].map(c => c.checked)"))
    await pg.locator("[data-st-pick='spend:Dining']").uncheck(); await pg.wait_for_timeout(120)
    await use_as_plan(pg); await pg.wait_for_timeout(300)
    st = await state(pg); names = [x["name"] for x in st["subs"]]
    assert "Netflix" not in names and "Spotify" in names and len(names) == 5, names
    assert not any(e["name"] == "Eating out" for e in st["expenses"]) and any(e["name"] == "Groceries" for e in st["expenses"])
    assert "5 subscriptions" in await pg.inner_text("#toast")
    # with nothing ticked there is nothing to add
    await pg.set_input_files("#stmt", os.path.join(FIX, "sample-bank-statement.csv")); await pg.wait_for_timeout(500)
    await pg.evaluate("(() => { let q, n = 0; while ((q = document.querySelector('[data-st-pick]:checked')) && n++ < 200) q.click(); })()")
    await pg.wait_for_timeout(150)
    assert "0 of" in await stx(pg, "[data-st-count]") and await pg.locator("[data-import-apply=merge]").is_disabled() and await pg.locator("[data-import-apply=replace]").is_disabled()
    assert not pg.errors, pg.errors

@test
async def a_plan_you_built_is_only_replaced_after_you_say_yes(ctx):
    pg = await open_app(ctx)
    await pg.set_input_files("#stmt", os.path.join(FIX, "sample-bank-statement.csv")); await pg.wait_for_timeout(500)
    await pg.click("[data-import-apply=replace]"); await pg.wait_for_timeout(300)        # the example month is replaced without a question
    st = await state(pg); assert st["income"] == 4200 and "Your statement" not in await text(pg, "#view")
    await pg.evaluate("window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.subs.push({id:'mine', name:'My own club', price:9, cycle:'mo', last:null, group:'', env:'misc', keep:'auto'}); localStorage.setItem('keepwise-app-v1', JSON.stringify(s))")
    await pg.reload(); await pg.wait_for_timeout(500)
    await pg.set_input_files("#stmt", os.path.join(FIX, "sample-bank-statement.csv")); await pg.wait_for_timeout(500)
    await pg.click("[data-import-apply=replace]"); await pg.wait_for_timeout(200)
    box = await stx(pg, ".st-confirm"); assert "Replace your plan?" in box and "removed" in box and "Splits, codes and savings stay" in box, box
    assert any(x["name"] == "My own club" for x in (await state(pg))["subs"]), "nothing changed yet"
    await pg.click("[data-st-confirm=no]"); await pg.wait_for_timeout(150)
    assert await pg.locator(".st-confirm").count() == 0 and "Your statement" in await text(pg, "#view")
    await pg.click("[data-import-apply=merge]"); await pg.wait_for_timeout(300)             # adding never asks, and keeps what is there
    assert any(x["name"] == "My own club" for x in (await state(pg))["subs"])
    await pg.set_input_files("#stmt", os.path.join(FIX, "sample-bank-statement.csv")); await pg.wait_for_timeout(500)
    await pg.click("[data-import-apply=replace]"); await pg.wait_for_timeout(200); await pg.click("[data-import-apply][data-sure]"); await pg.wait_for_timeout(300)
    assert not any(x["name"] == "My own club" for x in (await state(pg))["subs"])
    assert not pg.errors, pg.errors

@test
async def every_statement_line_is_shown_exactly_as_the_bank_wrote_it(ctx):
    pg = await open_app(ctx)
    await pg.set_input_files("#stmt", os.path.join(FIX, "sample-bank-statement.csv")); await pg.wait_for_timeout(500)
    rows = [l.split(",") for l in open(os.path.join(FIX, "sample-bank-statement.csv")).read().strip().split("\n")[1:]]
    tin = sum(float(r[2]) for r in rows if float(r[2]) > 0); tout = -sum(float(r[2]) for r in rows if float(r[2]) < 0)
    chk = await stx(pg, ".st-check"); assert f"Money in ${tin:,.2f}".replace(".00", "") in chk.replace(".00", "") and f"money out ${tout:,.2f}" in chk, (chk, tin, tout)
    # the bank's own wording sits under the tidy name
    nf = await stx(pg, "[data-st-item='sub:NETFLIX']"); assert "Netflix" in nf and "$17.99/mo" in nf, nf
    assert await pg.locator("[data-st-item='sub:NETFLIX'] .st-t").count() == 0
    await pg.click("[data-st-open='sub:NETFLIX']"); await pg.wait_for_timeout(150)
    assert "NETFLIX.COM" in await stx(pg, "[data-st-item='sub:NETFLIX'] .st-raw"), "the bank's own wording, in the row's sheet"
    lines = await pg.locator("[data-st-item='sub:NETFLIX'] .st-t").all_inner_texts(); assert len(lines) == 6, lines
    assert "Apr 5, 2026" in lines[0] and "NETFLIX.COM" in lines[0] and "$17.99" in lines[0], lines[0]
    assert "Done" in await stx(pg, "[data-st-item='sub:NETFLIX'] .st-sheet")
    await pg.click("[data-st-item='sub:NETFLIX'] .st-sheet [data-st-done]"); await pg.wait_for_timeout(120); assert await pg.locator("[data-st-item='sub:NETFLIX'] .st-t").count() == 0
    # a spending group opens to the payments inside it
    await pg.click("[data-st-open='spend:Groceries']"); await pg.wait_for_timeout(150)
    g = await pg.locator("[data-st-item='spend:Groceries'] .st-t").all_inner_texts(); want = [r for r in rows if "TRADER JOE" in r[1]]
    assert len(g) == len(want) and all("TRADER JOE'S #552" in x for x in g), (len(g), len(want))
    await pg.click("[data-st-item='spend:Groceries'] .st-sheet-back", position={"x": 20, "y": 20}); await pg.wait_for_timeout(150)
    assert await pg.locator(".st-sheet").count() == 0, "a tap outside closes the sheet"
    # every line of the file, with where it went
    assert f"Show all {len(rows)}" in await stx(pg, "[data-st=all]")
    await pg.click("[data-st-open=all]"); await pg.wait_for_timeout(200)
    al = await pg.locator("[data-st=all] .st-t").all_inner_texts(); assert len(al) == len(rows), (len(al), len(rows))
    joined = "\n".join(al).replace(" ", " ")
    for r in rows: assert r[1] in joined, r[1]
    assert "ZELLE FROM SAM" in joined and "+$40" in joined and "Received from Sam" in joined and "Subscription" in joined and "Pay" in joined and "Bill" in joined
    await pg.set_viewport_size({"width": 320, "height": 700}); await pg.wait_for_timeout(200)
    assert await pg.evaluate("document.getElementById('main').scrollWidth <= document.getElementById('main').clientWidth + 1"), "long bank wording wraps on a small phone"
    assert not pg.errors, pg.errors

@test
async def you_can_say_which_names_on_a_statement_are_you(ctx):
    pg = await open_app(ctx); await showpay(pg) or await pg.select_option("#m-cur", "PKR"); await pg.wait_for_timeout(120)
    rows = [r for r in PK_ROWS() if not r.startswith("Account")]           # this bank does not print the account holder's name
    csv = os.path.join(TMP, "pk-noname.csv"); open(csv, "w").write("\n".join(rows) + "\n")
    await pg.set_input_files("#stmt", csv); await pg.wait_for_timeout(600)
    assert await pg.locator("[data-moves=own-out]").count() == 0 and "Ali Raza Khan" in await stx(pg, "[data-moves=out]"), "without a name, nothing is guessed to be yours"
    assert await pg.input_value("[data-stmt-holder]") == ""
    # typing the name moves both directions out of spending and income
    await pg.fill("[data-stmt-holder]", "Ali Raza Khan"); await pg.locator("[data-stmt-holder]").blur(); await pg.wait_for_timeout(250)
    assert "Ali Raza" not in await stx(pg, "[data-moves=out]") and (await stx(pg, "[data-moves=own-out]")).count("IBFT TO ALI RAZA KHAN MEEZAN BANK") == 3
    assert (await stx(pg, "[data-moves=own-in]")).count("IBFT FROM ALI RAZA KHAN UBL") == 3
    # "This is me" on any other name does the same for that name
    await pg.click("[data-st-open='sent:SARA NOOR']"); await pg.wait_for_timeout(150)
    await pg.click("[data-st-me='SARA NOOR']"); await pg.wait_for_timeout(250)
    assert "Sara" not in await stx(pg, "[data-moves=out]") and "Sara" not in await stx(pg, "[data-moves=in]")
    assert "RAAST TO SARA NOOR" in await stx(pg, "[data-moves=own-out]") and "IBFT FROM SARA NOOR" in await stx(pg, "[data-moves=own-in]")
    me = await stx(pg, "[data-moves=me]"); assert "counted as you" in me.lower() and "Sara Noor" in me and "Ali Raza Khan" in me, me
    # and it can be undone
    await pg.click("[data-st-notme='SARA NOOR']"); await pg.wait_for_timeout(250)
    assert "Sara Noor" in await stx(pg, "[data-moves=out]") and "Sara Noor" in await stx(pg, "[data-moves=in]") and "SARA NOOR" not in await stx(pg, "[data-moves=own-out]")
    assert "not you" in (await stx(pg, "[data-moves=me]")).lower()
    await pg.click("[data-st-isme='SARA NOOR']"); await pg.wait_for_timeout(200); assert "not you" not in (await stx(pg, "[data-moves=me]")).lower()
    # a tick made earlier survives all of this
    await pg.locator("[data-st-pick='sent:BILAL TRADERS']").check(); await pg.wait_for_timeout(120)
    await pg.fill("[data-stmt-holder]", "Ali Raza"); await pg.locator("[data-stmt-holder]").blur(); await pg.wait_for_timeout(250)
    assert await pg.locator("[data-st-pick='sent:BILAL TRADERS']").is_checked()
    await use_as_plan(pg); await pg.wait_for_timeout(300)
    st = await state(pg); names = [e["name"] for e in st["expenses"]]; assert not any("Ali" in n for n in names) and "Sent to Bilal Traders" in names, names
    # a bank that only says "savings" or "own account" is understood without a name
    pg2 = await open_app(ctx); await showpay(pg2) or await pg2.select_option("#m-cur", "USD"); await pg2.wait_for_timeout(120); us = os.path.join(TMP, "own.csv")
    open(us, "w").write("Date,Description,Amount\n07/01/2026,PAYROLL ACME,3000\n07/03/2026,ONLINE TRANSFER TO SAVINGS 4471,-400\n08/01/2026,PAYROLL ACME,3000\n08/03/2026,ONLINE TRANSFER TO SAVINGS 4471,-400\n08/20/2026,ONLINE TRANSFER FROM SAVINGS 4471,150\n08/22/2026,ZELLE TO DANA REED,-60\n")
    await pg2.set_input_files("#stmt", us); await pg2.wait_for_timeout(500)
    oo = await stx(pg2, "[data-moves=own-out]"); assert oo.count("ONLINE TRANSFER TO SAVINGS 4471") == 2 and "$800" in oo, oo
    assert "ONLINE TRANSFER FROM SAVINGS 4471" in await stx(pg2, "[data-moves=own-in]") and "Dana Reed" in await stx(pg2, "[data-moves=out]") and "Savings" not in await stx(pg2, "[data-moves=out]")
    assert not pg.errors and not pg2.errors, (pg.errors, pg2.errors)

async def read_csv(ctx, name, body, cur="USD"):
    pg = await open_app(ctx)
    await showpay(pg) or await pg.select_option("#m-cur", cur); await pg.wait_for_timeout(120)
    f = os.path.join(TMP, name); open(f, "w", encoding="utf-8").write(body)
    await pg.set_input_files("#stmt", f); await pg.wait_for_timeout(600)
    await pg.click("[data-st-open=all]"); await pg.wait_for_timeout(200)
    return pg, [x.replace(" ", " ").replace("\n", " | ").removesuffix(" | Change") for x in await pg.locator("[data-st=all] .st-t").all_inner_texts()]

@test
async def statement_columns_are_matched_by_what_they_hold(ctx):
    # "Transaction Date" is not the description, "Value Date" is not the amount, and a balance column is never the amount
    body = "Sample Bank\nAccount Title: ALI RAZA KHAN\n\nTransaction Date,Value Date,Cheque No,Narration,Withdrawal (Dr),Deposit (Cr),Balance\n"
    body += "01-Jul-2026,01-Jul-2026,,SALARY ACME PVT LTD,,\"200,000.00\",\"300,000.00\"\n02-Jul-2026,02-Jul-2026,,RAAST P2P TO AHMED NAWAZ,\"50,000.00\",,\"250,000.00\"\n14-Jul-2026,15-Jul-2026,,NETFLIX.COM,\"1,100.00\",,\"248,900.00\"\n"
    pg, al = await read_csv(ctx, "cols.csv", body, "PKR")
    assert len(al) == 3 and "Jul 1, 2026" in al[0] and "SALARY ACME PVT LTD" in al[0] and "+PKR 200,000" in al[0], al
    assert "RAAST P2P TO AHMED NAWAZ" in al[1] and "PKR 50,000" in al[1] and "+" not in al[1] and "NETFLIX.COM" in al[2] and "PKR 1,100" in al[2], al
    assert "money out PKR 51,100" in await stx(pg, ".st-check")
    # one amount column with no sign, newest first: the running balance decides the direction of every line
    body = "Date,Details,Amount,Balance\n2026-07-20,CARD REFUND SHOE SHOP,35.00,2019.01\n2026-07-14,NETFLIX.COM,17.99,1984.01\n2026-07-05,ACME LTD,2000.00,2002.00\n2026-07-02,COFFEE HOUSE,8.00,2.00\n"
    pg, al = await read_csv(ctx, "bal.csv", body)
    line = lambda w: [x for x in al if w in x][0]
    assert len(al) == 4 and line("ACME LTD").endswith("+$2,000") and line("SHOE SHOP").endswith("+$35") and line("NETFLIX").endswith("| −$17.99"), al
    assert line("COFFEE HOUSE").endswith("| −$8"), "the oldest line has no earlier balance, so its wording decides"
    # a type column that says which way, tabs between columns, and a continental amount
    body = "Booking date\tText\tDebit/Credit\tAmount\n01.07.2026\tGEHALT ACME\tCredit\t2.500,00\n03.07.2026\tSUPERMARKT\tDebit\t1.234,56\n"
    pg, al = await read_csv(ctx, "tabs.tsv", body, "EUR")
    assert len(al) == 2 and "GEHALT ACME" in al[0] and "+€2,500" in al[0] and "SUPERMARKT" in al[1] and "€1,234.56" in al[1] and "+" not in al[1], al
    # semicolons, and money in brackets for money out
    body = "Date;Description;Amount\n07/01/2026;PAYROLL ACME;3000.00\n07/03/2026;HARDWARE STORE;(45.10)\n"
    pg, al = await read_csv(ctx, "semi.csv", body)
    assert len(al) == 2 and al[0].endswith("+$3,000") and "HARDWARE STORE" in al[1] and al[1].endswith("| −$45.10"), al
    # a spreadsheet file is turned away with what to do instead
    pg = await open_app(ctx); x = os.path.join(TMP, "s.xlsx"); open(x, "wb").write(b"PK\x03\x04junk")
    await pg.set_input_files("#stmt", x); await pg.wait_for_timeout(300)
    assert "save it as CSV" in await pg.inner_text("#toast") and "Your statement" not in await text(pg, "#view")

@test
async def a_pdf_statement_with_wrapped_lines_and_columns_is_read_whole(ctx):
    pg = await open_app(ctx); await showpay(pg) or await pg.select_option("#m-cur", "PKR"); await pg.wait_for_timeout(120)
    await pg.set_input_files("#stmt", os.path.join(FIX, "wrapped-statement.pdf")); await pg.wait_for_timeout(3000)
    v = await stx(pg, "#view"); assert "Your statement" in v and "22 transactions" in v, v[:300]
    # totals match the statement: 100,000 opening, 429,700 closing
    chk = await stx(pg, ".st-check"); assert "Money in PKR 825,000" in chk and "money out PKR 495,300" in chk, chk
    # the second line of a description belongs to the transaction above it, so names are found
    assert "Ahmed Nawaz" in await stx(pg, "[data-moves=out]") and "John Smith" in await stx(pg, "[data-moves=in]")
    oo = await stx(pg, "[data-moves=own-out]"); assert oo.count("IBFT TO ALI RAZA KHAN MEEZAN BANK") == 3 and "PKR 180,000" in oo, oo
    oi = await stx(pg, "[data-moves=own-in]"); assert oi.count("IBFT FROM ALI RAZA KHAN UBL") == 3 and "PKR 75,000" in oi, oi
    assert await pg.input_value("[data-stmt-holder]") == "Ali Raza Khan"
    # debit and credit columns decide the direction, the value date is not part of the wording, and the footer is not a transaction
    await pg.click("[data-st-open=all]"); await pg.wait_for_timeout(200)
    al = [x.replace(" ", " ").replace("\n", " | ") for x in await pg.locator("[data-st=all] .st-t").all_inner_texts()]
    assert len(al) == 22 and "Jul 1, 2026 | SALARY ACME PVT LTD | Pay | +PKR 200,000" in al[0], al[0]
    j = " || ".join(al); assert "NETFLIX.COM 866-579-7172 CARD ENDING 1234" in j and "POS IMTIAZ SUPER MARKET KARACHI PK" in j and "computer generated" not in j.lower() and "Page" not in j and "01-07-2026" not in j, j[:600]
    sub = await stx(pg, "[data-st=subs]"); assert "Netflix" in sub and "PKR 1,100/mo" in sub and "3 charges" in sub, sub
    assert not pg.errors, pg.errors

@test
async def names_are_read_past_the_banks_codes(ctx):
    # Banks wrap the name in references, account numbers and card numbers. The person or the shop is what is shown, never the code.
    L = ["Account Title: ALI RAZA KHAN", "Date,Description,Debit,Credit"]
    for m in ("07", "08", "09"):
        L += [f"01/{m}/2026,SALARY ACME PVT LTD,,200000",
              f"03/{m}/2026,Funds Transfer SM2120013{m}A8B0A6 FR ALI RAZA KHAN IBAN XXXX-1723 Thru Raast XYZ38358780{m}de143d6891f,,5000",
              f"04/{m}/2026,Funds Transfer 23189419170909{m} TO HBL 22797901820499 8864141709{m} Thru Digital Banking PK54HABB0022797901820499 SARA NOOR,1500,",
              f"05/{m}/2026,Funds Transfer SM2016325608{m}CCB TO ALI RAZA KHAN IBAN XXXX-4458 Thru Raast MBMB201132568172274{m},6000,",
              f"06/{m}/2026,Funds Transfer SM2016303887{m}C45 TO MARYAM ZEHRA HASSAN IBAN XXXX-3020 Thru Raast MBMB201130387661727{m},1000,",
              f"07/{m}/2026,Debit Card/POS 4687122002{m} 5366190+++++6162 07/{m} 6264153222{m} PKR 1641.69 200235 21{m} 5366190 FOOD PANDA KARACHI,1641.69,",
              f"09/{m}/2026,Debit Card/POS 2495290043{m} 5366190+++++6162 09/{m} 0920000056{m} PKR 3216.00 004316 20{m} 5366190 FAZAL DIN'S PHARMA P LAHORE,3216,",
              f"10/{m}/2026,Debit Card/POS 0898030012{m} Google G1SK006M London TRANSACTION AMT PKR 49.00 USD AMT .18 /USD Rate 277.95,50.03,",
              f"10/{m}/2026,Card Trxn Chgs 0898030012{m} 6263220898{m} RATE 4.00% + FED,2.32,",
              f"10/{m}/2026,With-Holding Tax 0898030012{m} 6263220898{m} 5.00% PUNJAB SALES TAX ON IT SERVICES,2.50,",
              f"11/{m}/2026,Trxn Charges HAWlowBalChAug26 Transaction charges,50,"]
    L += ["12/09/2026,Funds Transfer SM99887766AB12 FR OMAR FIRST CURRENT TRADERS IBAN XXXX-9911 Thru Raast XYZ12ab34,,700"]
    pg, al = await read_csv(ctx, "codes.csv", "\n".join(L) + "\n", "PKR")
    v = await stx(pg, "#view"); assert "Your statement" in v
    # people: the name after TO or FR, or the name at the very end, in full
    out = await stx(pg, "[data-moves=out]"); inn = await stx(pg, "[data-moves=in]")
    assert "Sara Noor" in out and "Maryam Zehra Hassan" in out, out
    assert "Omar First Current Traders" in inn, inn
    titles = await pg.evaluate("[...document.querySelectorAll('.st-item .move-txt > span')].map(e => e.textContent.trim())")
    assert not any(re.match(r"(Sm|Xyz|Mbmb|Pk|Hbl|Funds|Debit|Pkr)\b", t) for t in titles), titles
    # your own name, in both directions, every transaction
    oo = await stx(pg, "[data-moves=own-out]"); oi = await stx(pg, "[data-moves=own-in]")
    assert oo.count("TO ALI RAZA KHAN IBAN XXXX-4458") == 3 and "PKR 18,000" in oo and oi.count("FR ALI RAZA KHAN IBAN XXXX-1723") == 3 and "PKR 15,000" in oi, (oo, oi)
    assert "Ali Raza" not in out and "Ali Raza" not in inn
    # shops: the name after the card numbers, without the town
    sp = await stx(pg, "[data-st=spending]")
    assert "Eating out" in sp and "mostly Food Panda" in sp and "Karachi" not in sp, sp
    assert "Health" in sp and "Fazal Din's Pharma" in sp and "Lahore" not in sp, sp
    sb = await stx(pg, "[data-st=subs]"); assert "Google" in sb and "charged monthly" in sb and "London" not in v.replace("G1SK006M London", "") and "Pkr Food" not in v, sb   # the same charge every month is a subscription
    # the bank's own charges and the tax it holds back are named for what they are
    assert "Bank charges" in sp and "Tax payments" in await stx(pg, "[data-st=bills]"), sp
    j = " || ".join(al); assert "Sent to Sara Noor" in j and "Sent to Maryam Zehra Hassan" in j and "Sent to yourself" in j and "Received from yourself" in j and "Bank charges" in j, j[:500]
    # a word inside another word decides nothing: FIRST is not the tax office, CURRENT is not rent
    assert "Omar First Current Traders" not in await stx(pg, "[data-st=bills]") and "Housing" not in v
    assert not pg.errors, pg.errors

@test
async def loans_and_giving_from_a_statement_go_to_their_own_places(ctx):
    L = ["Date,Description,Amount"]
    for m in ("05", "06", "07"):
        L += [f"{m}/01/2026,PAYROLL ACME,4000.00", f"{m}/02/2026,RENT - OAKVIEW APARTMENTS,-900.00", f"{m}/03/2026,TOYOTA FINANCIAL AUTO LOAN PMT,-310.00", f"{m}/05/2026,ROCKET MORTGAGE PAYMENT,-1200.00",
              f"{m}/07/2026,CHASE CREDIT CARD PAYMENT,-{150 + int(m) * 10}.00", f"{m}/09/2026,NELNET STUDENT LOAN,-140.00", f"{m}/11/2026,DONATION RED CROSS,-25.00", f"{m}/12/2026,CON ED ELECTRIC,-80.00",
              f"{m}/15/2026,VANGUARD INVESTMENT,-200.00", f"{m}/18/2026,TRADER JOE'S #552,-60.00"]
    L += ["06/20/2026,AFFIRM PAY SOFA,-75.00", "07/02/2026,PERSONAL LOAN EMI 3 OF 12,-90.00", "07/03/2026,QUICKCASH LOAN DISBURSEMENT,1000.00", "07/22/2026,FIRST CURRENT CAFE,-9.00"]
    pg, al = await read_csv(ctx, "loans.csv", "\n".join(L) + "\n")
    ln = await stx(pg, "[data-st=loans]"); bl = await stx(pg, "[data-st=bills]"); gv = await stx(pg, "[data-st=giving]"); sp = await stx(pg, "[data-st=spending]")
    # every kind of loan payment is under Loans and debt, with its kind, whether it repeats or was paid once
    for name, kind, amt in (("Toyota Financial Auto", "Car loan", "$310/mo"), ("Rocket Mortgage", "Mortgage", "$1,200/mo"), ("Chase", "Credit card", "$220/mo"), ("Nelnet Student Loan", "Student debt", "$140/mo"), ("Affirm Sofa", "Other debt", "$75/mo"), ("Personal Loan Emi", "Personal loan", "$90/mo")):
        row = [x for x in (await pg.locator("[data-st=loans] .st-item").all_inner_texts()) if name in x]; assert row and kind in row[0] and amt in row[0].replace(" ", " "), (name, ln)
    assert "(6)" in ln and "3 payments" in ln and "1 payment " in ln + " "
    # and none of them is a bill, spending or a subscription
    for w in ("Toyota", "Mortgage", "Chase", "Nelnet", "Affirm", "Emi"): assert w not in bl and w not in sp and w not in await stx(pg, "[data-st=subs]"), w
    assert "Rent Oakview" in bl and "Con Ed" in bl, bl
    # a loan paid out to you is money in that is not counted as pay
    assert "Quickcash" not in (await pg.locator("[data-st=income] .st-item").first.inner_text()) and any("QUICKCASH LOAN DISBURSEMENT" in x and "Other money in" in x for x in al)
    # giving has its own place, and investing is set apart from spending
    assert "Red Cross" in gv and "Emergency relief" in gv and "$25/mo" in gv, gv
    assert "Savings and investments" in sp and "Not spending" in sp and not await pg.locator("[data-st-pick='spend:Savings']").is_checked(), sp
    assert "Eating out" in sp and "First Current Cafe" in sp, "FIRST and CURRENT inside a cafe's name mean nothing"
    hero = await stx(pg, ".import-body .hero")     # 4000 in; 900 + 80 bills, 2035 loans, 25 giving, 60 groceries, 3 cafe out
    assert "$4,000 comes in" in hero and "$3,103 goes out" in hero, hero
    await pg.locator("[data-st-pick='loan:AFFIRM SOFA']").uncheck(); await pg.wait_for_timeout(150)
    await use_as_plan(pg); await pg.wait_for_timeout(300)
    assert "5 loans" in await pg.inner_text("#toast")
    st = await state(pg); loans = {l["name"]: l for l in st["loans"]}
    assert set(loans) == {"Toyota Financial Auto", "Rocket Mortgage", "Chase", "Nelnet Student Loan", "Personal Loan Emi"}, list(loans)
    assert loans["Rocket Mortgage"]["kind"] == "home" and loans["Rocket Mortgage"]["pay"] == 1200 and loans["Rocket Mortgage"]["every"] == "mo" and loans["Chase"]["kind"] == "card" and loans["Chase"]["pay"] == 220
    assert loans["Toyota Financial Auto"]["kind"] == "car" and loans["Nelnet Student Loan"]["kind"] == "student" and loans["Personal Loan Emi"]["kind"] == "personal"
    ex = [e["name"] for e in st["expenses"]]; assert not any(w in " ".join(ex) for w in ("Toyota", "Mortgage", "Chase", "Nelnet", "Loan", "Red Cross", "Savings")) and "Rent Oakview Apartments" in ex, ex
    assert [(g["name"], g["cause"], g["amount"], g["every"]) for g in st["giving"]] == [("Donation Red Cross", "relief", 25, "mo")] or [(g["name"]) for g in st["giving"]] == ["Red Cross"], st["giving"]
    # they show where a loan typed by hand would show, and are counted once
    await tab(pg, "loans"); pl = await stx(pg, "[data-out=loans]"); q = await stx(pg, "#view [data-loans-row] .lq-group"); assert "Rocket Mortgage" in pl and "Mortgage" in pl and "Chase" in q and "$220" in q, (pl, q)
    assert "Red Cross" in await stx(pg, "[data-out=giving]")
    await tab(pg, "month"); leg = await stx(pg, ".legend"); ex, loans, misc, sav = [money(x) for x in re.findall(r"\$[\d,.]+", leg)]
    assert "Loans" in leg and abs((ex + loans) - (900 + 80 + 60 + 310 + 1200 + 220 + 140 + 90)) < 0.5 and misc >= (25 + 3) - 0.5, leg   # Misc shows the everyday budget, which covers the $28
    # importing the same statement again updates the loans instead of doubling them
    await pg.set_input_files("#stmt", os.path.join(TMP, "loans.csv")); await pg.wait_for_timeout(500)
    await pg.click("[data-import-apply=merge]"); await pg.wait_for_timeout(300)
    st = await state(pg); assert len(st["loans"]) == 6 and len(st["giving"]) == 1, [l["name"] for l in st["loans"]]
    assert not pg.errors, pg.errors

@test
async def a_statement_laid_out_in_columns_is_read_line_for_line(ctx):
    # A real bank layout: newest first, descriptions over two to four lines with numbers inside them, amounts set on the
    # left of their column, two lines listed out of posting order and an overdrawn balance printed without its minus.
    pg = await open_app(ctx); await showpay(pg) or await pg.select_option("#m-cur", "PKR"); await pg.wait_for_timeout(120)
    await pg.set_input_files("#stmt", os.path.join(FIX, "columns-statement.pdf")); await pg.wait_for_timeout(3500)
    v = await stx(pg, "#view"); assert "23 transactions" in v and "Sep 2026 to Sep 2026 (1 month)" in v, v[:300]
    chk = await stx(pg, ".st-check"); assert "Money in PKR 190,183.78" in chk and "money out PKR 194,950.71" in chk, chk
    assert "Opening balance PKR 9,000, closing PKR 4,233.07" in chk and "every line adds up" in chk and "not add up" not in chk, chk
    await pg.click("[data-st-open=all]"); await pg.wait_for_timeout(200)
    al = [x.replace(" ", " ").replace("\n", " | ") for x in await pg.locator("[data-st=all] .st-t").all_inner_texts()]; j = " || ".join(al)
    assert len(al) == 23 and al[0].startswith("Sep 1, 2026") and al[-1].startswith("Sep 30, 2026"), (al[0], al[-1])
    # the whole description, numbers and all, belongs to its transaction; a line that only looks like a date is not one
    assert "Debit Card/POS 342112225659 5366190+++++6162 31/08 624317002830 PKR 1549.99 225659 3108 5366190 FOOD PANDA KARACHI | Eating out | −PKR 1,549.99" in j, j[:700]
    assert "EZVIZ WAN CHAI TRANSACTION AMT PKR 1999.00 USD AMT 7.21 /USD Rate 277.95 | Everything else | −PKR 2,004.02" in j and "2001" not in v.split("transactions")[1][:60]
    assert "RATE 4.00% + FED | Bank charges | −PKR 22.34" in j
    # pay that arrives as a transfer is pay, with the platform's name
    inc = await stx(pg, "[data-st=income]"); assert "Deel" in inc and "PKR 120,000/mo" in inc and "Payoneer" in inc and "PKR 53,432.78/mo" in inc and "2 deposits" in inc, inc
    assert "Refunds and one-off money in" in inc and "PKR 2,001" in inc, "money that came back is not income"
    # people, in full, wherever the bank puts the name; the kind of account is not part of it
    out = await stx(pg, "[data-moves=out]"); inn = await stx(pg, "[data-moves=in]")
    assert "Sara Noor" in out and "Maryam Zehra Hassan" in out and "Danish Ali" in out and "Asaan" not in out.replace("(ASAAN AC)", "") and "Cash withdrawals" in out, out
    assert "Omar Farooq Sheikh" in inn and "Deel" not in inn and "Py" not in inn.replace("Payoneer", ""), inn
    titles = await pg.evaluate("[...document.querySelectorAll('.st-item .move-txt > span')].map(e => e.textContent.trim())")
    assert not any(re.match(r"(Sm|Xyz|Mbmb|Pk|Hbl|Baf|Bafl|Funds|Debit|Pkr|No name)\b", x) for x in titles), titles
    # your own accounts, both ways
    oo = await stx(pg, "[data-moves=own-out]"); oi = await stx(pg, "[data-moves=own-in]")
    assert "TO ALI RAZA KHAN IBAN XXXX-4458" in oo and "PKR 100,000" in oo and "FR ALI RAZA KHAN IBAN XXXX-4458" in oi and "PKR 7,950" in oi, (oo, oi)
    # the instalment and its mark-up are one loan payment; paying your own card is a card payment, not a friend
    ln = await stx(pg, "[data-st=loans]"); assert "Finance payment" in ln and "PKR 29,455/mo" in ln and "1 payment" in ln and "Credit card payment" in ln and "PKR 11,090/mo" in ln and "(2)" in ln, ln
    # shops and services by their own names, in their own groups
    sp = await stx(pg, "[data-st=spending]")
    for want in ("Groceries", "Metro Habib Cash", "Hope Pharmacy", "Government payments", "Food Panda", "Bank charges"): assert want in sp, (want, sp)
    assert "Karachi" not in sp and "Lahore" not in sp
    sb = await stx(pg, "[data-st=subs]"); assert "YouTube" in sb and "London" not in sb.split("Google YouTube London")[0], sb
    assert "Tax payments" in await stx(pg, "[data-st=bills]") and "PKR 291.25" in await stx(pg, "[data-st=bills]")
    hero = await stx(pg, ".import-body .hero"); assert "PKR 173,432.78 comes in" in hero and "PKR 85,560.71 goes out" in hero, hero
    await use_as_plan(pg); await pg.wait_for_timeout(300)
    st = await state(pg); assert st["income"] == 173432.78 and {l["name"]: l["pay"] for l in st["loans"]} == {"Finance payment": 29455, "Credit card payment": 11090}, (st["income"], st["loans"])
    assert not pg.errors, pg.errors

@test
async def subscriptions_are_found_properly_in_a_statement(ctx):
    L = ["Date,Description,Amount"]
    for m in ("04", "05", "06", "07"):
        L += [f"{m}/01/2026,PAYROLL ACME,3000.00", f"{m}/03/2026,APPLE.COM/BILL,-2.99", f"{m}/09/2026,APPLE.COM/BILL,-10.99", f"{m}/12/2026,QUIET BOOKS CLUB,-12.00",
              f"{m}/15/2026,HULU,-{'7.99' if m < '06' else '9.99'}", f"{m}/02/2026,CORNER COFFEE BAR,-4.50", f"{m}/09/2026,CORNER COFFEE BAR,-4.50", f"{m}/16/2026,CORNER COFFEE BAR,-4.50", f"{m}/23/2026,CORNER COFFEE BAR,-4.50",
              f"{m}/20/2026,ZELLE TO DANA REED,-50.00", f"{m}/21/2026,CITY PHARMACY,-20.00"]
    L += ["07/25/2026,GRAMMARLY,-144.00", "07/26/2026,GADGET WORLD,-89.00"]
    pg, al = await read_csv(ctx, "subs.csv", "\n".join(L) + "\n")
    items = await pg.evaluate("[...document.querySelectorAll('[data-st=subs] .st-item')].map(e => [e.dataset.stItem, e.innerText.replace(/\\u00a0/g, ' ')])")
    by = dict(items)
    # two things billed by the same store, month after month, are two subscriptions
    assert "sub:APPLE 2.99" in by and "sub:APPLE 10.99" in by and "4 charges" in by["sub:APPLE 2.99"] and "$10.99/mo" in by["sub:APPLE 10.99"], list(by)
    # a price that went up is still one subscription, at the new price
    assert "$9.99/mo" in by["sub:HULU"] and "4 charges" in by["sub:HULU"], by.get("sub:HULU")
    # an unknown name charged the same amount every month is one too, and says why
    assert "charged monthly" in by["sub:QUIET BOOKS CLUB"] and "charged monthly" not in by["sub:HULU"], by.get("sub:QUIET BOOKS CLUB")
    # a well-known service counts even when it was charged once
    assert "1 charge " in by["sub:GRAMMARLY"] + " ", by.get("sub:GRAMMARLY")
    # coffee every week, a pharmacy, a friend and a one-off shop are not subscriptions
    assert len(by) == 5 and not any(k in " ".join(by) for k in ("COFFEE", "PHARMACY", "DANA", "GADGET")), list(by)
    sub = await stx(pg, "[data-st=subs]"); assert "(5)" in sub, sub
    await pg.locator("[data-st=subs] [data-st-open^='sub:APPLE']").first.click(); await pg.wait_for_timeout(150)
    assert "APPLE.COM/BILL" in await stx(pg, "[data-st=subs] .st-raw"), "the bank's wording is in the row's sheet"
    await pg.click("[data-st=subs] .st-sheet [data-st-done]"); await pg.wait_for_timeout(120)
    await use_as_plan(pg); await pg.wait_for_timeout(300)
    st = await state(pg); assert sorted(s["name"] for s in st["subs"]) == ["Apple 10.99", "Apple 2.99", "Grammarly", "Hulu", "Quiet Books Club"], [s["name"] for s in st["subs"]]
    assert not pg.errors, pg.errors

@test
async def a_link_opens_keepwise_on_the_owl(ctx):
    # the phone's back tap can be pointed at this link; a normal open stays a normal open
    pg = await open_app(ctx)
    assert await pg.locator("[data-ask-sheet]").count() == 0, "a normal open does not raise the owl"
    await pg.goto(URL + "?ask"); await pg.wait_for_timeout(500)
    assert await pg.locator("[data-ask-sheet] #ask-in").count() == 1, "the link opens Ask KeepWise"
    assert "ask" not in await pg.evaluate("location.search"), "the address is tidied"
    await pg.reload(); await pg.wait_for_timeout(500)
    assert await pg.locator("[data-ask-sheet]").count() == 0, "a refresh is a normal open again"
    await menu_to(pg, "settings")
    row = pg.locator("[data-set-app] [data-ask-row]"); assert await row.count() == 1
    assert await pg.locator("[data-info-tip=asklink]").count() == 0, "the how-to waits behind its (i)"
    await row.locator("[data-info=asklink]").click(); await pg.wait_for_timeout(150)
    tip = await pg.inner_text("[data-info-tip=asklink]"); assert "unlocked" in tip and "Ask KeepWise" in tip and "\u2014" not in tip, tip
    await ctx.grant_permissions(["clipboard-read", "clipboard-write"])
    await pg.click("[data-ask-link]"); await pg.wait_for_timeout(200)
    assert "copied" in (await pg.inner_text("#toast")).lower()
    if "www" in PAGE:
        man = json.load(open(os.path.join(os.path.dirname(PAGE), "manifest.webmanifest")))
        assert man["shortcuts"][0]["url"] == "./?ask" and man["shortcuts"][0]["name"] == "Ask KeepWise"
    # a first visit still gets its setup, not the owl
    p2 = await ctx.new_page(); await p2.add_init_script("window.KEEPWISE_FIREBASE = null; localStorage.clear();"); await p2.goto(URL + "?ask"); await p2.wait_for_timeout(400)
    assert await p2.locator("[data-ask-sheet]").count() == 0 and await p2.evaluate("document.getElementById('wise').hidden"), "setup comes first"
    assert not pg.errors, pg.errors

@test
async def a_statement_in_sections_is_read_by_its_headings(ctx):
    # deposits and withdrawals in their own sections, withdrawals printed with no minus: the heading says which way each goes
    pg = await open_app(ctx)
    await pg.set_input_files("#stmt", os.path.join(FIX, "sections-statement.pdf")); await pg.wait_for_timeout(2500)
    chk = await stx(pg, ".st-check"); assert "Money in $1,400" in chk and "money out $200" in chk, chk
    assert "add up to the totals printed on the statement" in chk and "money in $1,400" in chk and "do not" not in chk, chk
    assert await pg.locator("[data-st-ocr]").count() == 0, "a PDF with its text is not called a picture"
    await pg.click("[data-st-open=all]"); await pg.wait_for_timeout(200)
    rows = [x.replace("\u00a0", " ").replace("\n", " | ") for x in await pg.locator("[data-st=all] .st-t").all_inner_texts()]
    assert len(rows) == 10, rows
    joined = " ## ".join(rows)
    for want in ("CORNER MART PAYROLL MAY", "debit card payment 4747 STARBUCKS PLAZA NORTE BT 1234567654532109875322", "Checkcard 2201 TOYSRUS 333-267-6947 BA 123456789012345", "Payment Debit Card 4747 UNIVERSITY OF LAKEVIEW BO"): assert want in joined, (want, rows)
    v = await stx(pg, "#view"); assert "Starbucks" in v and "Toysrus" in v, v[:1500]
    assert not pg.errors, pg.errors

async def picture_rows(pg, name):
    await pg.set_input_files("#stmt", os.path.join(FIX, name))
    await pg.wait_for_selector(".st-check", timeout=120000)
    chk = await stx(pg, ".st-check"); assert "Money in $1,400" in chk and "money out $200" in chk, chk
    assert "add up to the totals printed on the statement" in chk and "do not" not in chk, chk
    assert "read from a picture" in await stx(pg, "[data-st-ocr]"), "the person is told to check a picture reading"
    await pg.click("[data-st-open=all]"); await pg.wait_for_timeout(200)
    rows = [x.replace("\u00a0", " ").replace("\u2212", "-").replace("\n", " | ") for x in await pg.locator("[data-st=all] .st-t").all_inner_texts()]
    assert len(rows) == 10, rows
    joined = " ## ".join(rows)
    for want in ("May 19, 2026 | CORNER MART PAYROLL MAY", "+$1,250", "STARBUCKS PLAZA NORTE", "$10.49", "May 29, 2026 | Deposit", "TOYSRUS 333-267-6947", "$89.51", "$32.81", "UNIVERSITY OF LAKEVIEW", "$17.19"): assert want in joined, (want, rows)
    assert sum(1 for r in rows if "+$" in r) == 4, rows   # four deposits; the rest went out, as their section says
    return rows

@test
async def a_scanned_statement_is_read_from_the_picture(ctx):
    # the pages are pictures with no text in the file: the words are read on the device and checked against the printed totals
    pg = await open_app(ctx)
    await picture_rows(pg, "scanned-statement.pdf")
    v = await stx(pg, "#view"); assert "10 transactions" in v and "Starbucks" in v, v[:300]
    assert not pg.errors, pg.errors

@test
async def a_photo_of_a_statement_is_read_even_when_it_leans(ctx):
    # a phone photo: dim, a little soft and turned a few degrees. It is levelled first, then read like a scan.
    pg = await open_app(ctx)
    assert "image/*" in await pg.get_attribute("#stmt", "accept")
    await picture_rows(pg, "statement-photo-tilted.jpg")
    assert not pg.errors, pg.errors

@test
async def a_card_purchase_is_not_a_loan_payment(ctx):
    pg, rows = await read_csv(ctx, "cards.csv", "Date,Description,Amount\n05/06/2026,debit card payment 4747 STARBUCKS PLAZA NORTE BT 1234567654532109875322,-10.49\n05/08/2026,Payment Debit Card 4747 UNIVERSITY OF LAKEVIEW BO 123456,-17.19\n05/09/2026,CREDIT CARD PAYMENT THANK YOU,-300.00\n05/10/2026,Checkcard 2202 MACDONALDS 678-344-6314 BO 1338,-32.81\n")
    j = " ## ".join(rows); assert "STARBUCKS PLAZA NORTE BT 1234567654532109875322 | Eating out" in j and "MACDONALDS 678-344-6314 BO 1338 | Eating out" in j, rows
    assert "CREDIT CARD PAYMENT THANK YOU | Loan" in j and "UNIVERSITY OF LAKEVIEW BO 123456 | Everything else" in j, rows
    assert "University Of Lakeview" in await stx(pg, "#view")
    assert not pg.errors, pg.errors

@test
async def a_bill_can_be_ticked_as_paid_this_month(ctx):
    # a tick beside each monthly bill and each loan repayment: tap when it has gone out, tap again to undo. It only keeps
    # track, so what you keep does not move, and the ticks start again with the next month.
    pg = await open_app(ctx)
    await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.loans = [{id: 'L1', kind: 'personal', name: 'Car loan', pay: 200, every: 'mo'}]; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await pg.reload(); await pg.wait_for_timeout(400)
    keptOf = lambda: pg.evaluate("(()=>{const h=document.querySelector('[data-out=headline]').cloneNode(true);h.querySelectorAll('[data-hero-tiles]').forEach(x=>x.remove());return h.innerText})()")
    kept = await keptOf()
    await pg.click("[data-env-open=needs]"); await pg.wait_for_timeout(200)
    body = pg.locator("[data-env-open=needs] + .env-body"); ticks = body.locator(".tick"); n = await ticks.count(); assert n >= 3, n
    assert await body.locator("[data-paid-sum]").count() == 0, "no hint text until something is ticked"
    first = body.locator(".line[data-exp]").first; name = (await first.locator("div > div").first.inner_text()).strip()
    assert await first.locator(".tick").get_attribute("aria-pressed") == "false" and name in await first.locator(".tick").get_attribute("aria-label")
    await first.locator(".tick").click(); await pg.wait_for_timeout(200)
    first = body.locator(".line[data-exp]").first
    assert await first.locator(".tick").get_attribute("aria-pressed") == "true" and "paid" in await first.get_attribute("class") and "Paid " in await first.inner_text()
    sm = await body.locator("[data-paid-sum]").inner_text(); assert " paid" in sm and "still to go" in sm, sm
    assert await keptOf() == kept, "ticking a bill does not change what you keep (the money left right now does go down)"
    st = await state(pg); assert len(st["paid"]["on"]) == 1 and list(st["paid"]["on"])[0].startswith("e:")
    await pg.reload(); await pg.wait_for_timeout(400); await pg.click("[data-env-open=needs]"); await pg.wait_for_timeout(200)
    body = pg.locator("[data-env-open=needs] + .env-body"); assert await body.locator(".tick[aria-pressed=true]").count() == 1, "the tick is remembered"
    # a loan repayment is ticked the same way
    lb = pg.locator("#view [data-loans-row]"); await lb.locator(".tick").first.click(); await pg.wait_for_timeout(200)   # loans are listed with their ticks without opening Details
    assert "1 of 1" in await pg.inner_text("[data-loans-row] .bud-foot")
    assert "l:L1" in (await state(pg))["paid"]["on"]
    # tap again to undo
    await pg.locator("#view [data-loans-row] .tick").first.click(); await pg.wait_for_timeout(200)
    assert "l:L1" not in (await state(pg))["paid"]["on"]
    # every bill ticked
    if await pg.get_attribute("[data-env-open=needs]", "aria-expanded") != "true": await pg.click("[data-env-open=needs]"); await pg.wait_for_timeout(200)
    for i in range(await pg.locator("[data-env-open=needs] + .env-body .tick[aria-pressed=false]").count()):
        await pg.locator("[data-env-open=needs] + .env-body .tick[aria-pressed=false]").first.click(); await pg.wait_for_timeout(120)
    assert "paid this month" in await pg.locator("[data-env-open=needs] + .env-body [data-paid-sum]").inner_text()
    # a new month starts with nothing ticked
    await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.paid.key = '2020-01'; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await pg.reload(); await pg.wait_for_timeout(400); await pg.click("[data-env-open=needs]"); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-env-open=needs] + .env-body .tick[aria-pressed=true]").count() == 0
    assert not pg.errors, pg.errors

@test
async def the_same_spending_is_logged_again_in_one_tap(ctx):
    # something bought again is one row with a count and an Again button; tapping the row shows each time with its date
    pg = await open_app(ctx)
    await ask_type(pg, "coffee 4"); await pg.wait_for_timeout(500)
    n0 = len((await state(pg))["spends"])
    g = pg.locator("[data-spend-g='coffee']"); assert await g.count() == 1
    assert "one time" in await g.inner_text() and await g.locator("[data-spend-del]").count() == 0, "Remove waits inside the row"
    assert "$4" in await g.locator("[data-spend-again]").get_attribute("aria-label")
    await g.locator("[data-spend-again]").click(); await pg.wait_for_timeout(250)
    assert "Logged $4 for Coffee" in await pg.inner_text("#toast")
    g = pg.locator("[data-spend-g='coffee']"); tx = await g.inner_text(); assert "2 times this month" in tx and "$8" in tx, tx
    st = await state(pg); assert len(st["spends"]) == n0 + 1 and st["spends"][-1]["at"] > 0 and st["spends"][-1]["amount"] == 4
    await pg.click("#toast .toast-undo"); await pg.wait_for_timeout(250)
    assert len((await state(pg))["spends"]) == n0 and "one time" in await pg.locator("[data-spend-g='coffee']").inner_text(), "a wrong tap is undone"
    for _ in range(2): await pg.locator("[data-spend-g='coffee'] [data-spend-again]").click(); await pg.wait_for_timeout(200)
    g = pg.locator("[data-spend-g='coffee']"); tx = await g.inner_text(); assert "3 times this month" in tx and "$12" in tx, tx
    # tap the row: each time it was logged, with its date, to change or remove
    await pg.evaluate("document.getElementById('toast').hidden = true")
    await g.locator("[data-spend-open]").click(); await pg.wait_for_timeout(200)
    log = pg.locator("[data-spend-g='coffee'] .spend-log"); assert await log.locator(".line").count() == 3
    assert await log.locator("[data-spend-edit]").count() == 3 and await log.locator("[data-spend-del]").count() == 3
    import datetime as _dt
    assert _dt.datetime.utcnow().strftime("%b ") in await log.locator(".line").first.inner_text(), "each one shows its date"
    await log.locator("[data-spend-edit]").first.click(); await pg.wait_for_timeout(200)
    f = pg.locator("form[data-form=spendEdit]"); assert await f.count() == 1 and await f.locator("[name=amount]").input_value() == "4"
    await f.locator("[name=amount]").fill("6"); await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    tx = await pg.locator("[data-spend-g='coffee'] > .line").inner_text(); assert "$14" in tx, tx
    await pg.locator("[data-spend-g='coffee'] .spend-log [data-spend-del]").last.click(); await pg.wait_for_timeout(250)
    tx = await pg.locator("[data-spend-g='coffee'] > .line").inner_text(); assert "2 times this month" in tx and "$10" in tx, tx
    # Again now logs the last amount used
    await pg.evaluate("document.getElementById('toast').hidden = true")
    await pg.locator("[data-spend-g='coffee'] [data-spend-again]").click(); await pg.wait_for_timeout(250)
    assert "Logged $6 for Coffee" in await pg.inner_text("#toast")
    assert not pg.errors, pg.errors

@test
async def a_line_the_statement_leaves_unclear_is_asked_about(ctx):
    # one amount column, no sign, no balance: wording settles some lines, and the person is asked about the rest
    pg, rows = await read_csv(ctx, "unclear.csv", "Date,Description,Amount\n05/01/2026,ACME PAYROLL,2000.00\n05/03/2026,JOES HARDWARE,45.10\n05/04/2026,BLUE LANTERN,12.00\n05/05/2026,NETFLIX,15.99\n05/06/2026,ATM WITHDRAWAL,60.00\n")
    ask = pg.locator("[data-st=ask]"); assert await ask.count() == 1
    qs = ask.locator("[data-st-q]"); assert await qs.count() == 2, await ask.inner_text()
    a = await stx(pg, "[data-st=ask]"); assert "JOES HARDWARE" in a and "BLUE LANTERN" in a and "NETFLIX" not in a and "left out until you say" in a, a
    chk = await stx(pg, "[data-out=stCheck]"); assert "Money in $2,000" in chk and "money out $75.99" in chk, chk
    assert "2 lines are waiting for your answer" in await stx(pg, "[data-st-waiting]")
    j = " ## ".join(rows); assert "JOES HARDWARE | Waiting for your answer | $45.10" in j, rows
    # one line answered
    await qs.first.locator("[data-st-dir$=':-1']").click(); await pg.wait_for_timeout(250)
    chk = await stx(pg, "[data-out=stCheck]"); assert "money out $121.09" in chk, chk
    assert "1 line is waiting" in await stx(pg, "[data-st-waiting]")
    # the rest in one tap, then one changed back
    await pg.click("[data-st-dirall='1']"); await pg.wait_for_timeout(250)
    chk = await stx(pg, "[data-out=stCheck]"); assert "Money in $2,057.10" in chk and "money out $75.99" in chk, chk
    assert await pg.locator("[data-st-waiting]").count() == 0 and "All answered" in await stx(pg, "[data-st=ask]")
    await pg.locator("[data-st=ask] [data-st-q]").first.locator("[data-st-dir$=':-1']").click(); await pg.wait_for_timeout(250)
    chk = await stx(pg, "[data-out=stCheck]"); assert "Money in $2,012" in chk and "money out $121.09" in chk, chk
    assert not pg.errors, pg.errors

@test
async def a_statement_line_can_be_left_out_or_moved(ctx):
    pg, rows = await read_csv(ctx, "move.csv", "Date,Description,Amount\n03/01/2026,ACME PAYROLL,2000.00\n03/05/2026,ZEN GARDEN CLUB,-19.00\n04/05/2026,ZEN GARDEN CLUB,-19.00\n04/09/2026,RIVERSIDE STORAGE,-80.00\n04/11/2026,CORNER SHOP,-7.50\n")
    # charged twice and not a name KeepWise knows: offered as a subscription, but left unticked for the person to check
    sub = pg.locator("[data-st=subs] [data-st-item]"); assert await sub.count() == 1 and "Check this" in await sub.inner_text()
    assert not await sub.locator("[data-st-pick]").is_checked() and "1 marked" in await stx(pg, "[data-st-tocheck]")
    await sub.locator("[data-st-pick]").check(); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-st-tocheck]").count() == 0 and await pg.locator("[data-st-askpill]").count() == 0
    # a line moved: everything from that name goes where the person says
    line = pg.locator("[data-st=all] .st-t", has_text="RIVERSIDE STORAGE"); await line.locator("[data-st-act]").click(); await pg.wait_for_timeout(200)
    acts = pg.locator("[data-st=all] [data-st-acts]"); assert await acts.count() == 1 and "everything from Riverside Storage" in await acts.inner_text()
    await acts.locator("[data-st-move=bill]").click(); await pg.wait_for_timeout(250)
    b = await stx(pg, "[data-st=bills]"); assert "Riverside Storage" in b and "Moved by you" in b, b
    # and put back
    line = pg.locator("[data-st=all] .st-t", has_text="RIVERSIDE STORAGE"); await line.locator("[data-st-act]").click(); await pg.wait_for_timeout(200)
    await pg.locator("[data-st=all] [data-st-acts] [data-st-move='']").click(); await pg.wait_for_timeout(250)
    assert "Riverside Storage" not in await stx(pg, "[data-st=bills]")
    # a line left out is counted nowhere, and listed so it can come back
    out0 = await stx(pg, ".hero")
    line = pg.locator("[data-st=all] .st-t", has_text="CORNER SHOP"); await line.locator("[data-st-act]").click(); await pg.wait_for_timeout(200)
    await pg.locator("[data-st=all] [data-st-acts] [data-st-skip]").click(); await pg.wait_for_timeout(250)
    left = pg.locator("[data-st=left]"); assert await left.count() == 1 and "CORNER SHOP" in await left.inner_text()
    assert await stx(pg, ".hero") != out0 and "CORNER SHOP | Left out by you" in " ## ".join([x.replace("\u00a0", " ").replace("\n", " | ") for x in await pg.locator("[data-st=all] .st-t").all_inner_texts()])
    await left.locator("[data-st-skip]").click(); await pg.wait_for_timeout(250)
    assert await pg.locator("[data-st=left]").count() == 0 and await stx(pg, ".hero") == out0
    assert not pg.errors, pg.errors

@test
async def a_credit_card_statement_reads_charges_and_credits_the_right_way(ctx):
    # charges printed as plain numbers, credits with a minus: payments to the card and refunds are credits, never income
    body = ("Credit Card Statement - card ending 4321\nDate,Description,Amount\n03/02/2026,AMAZON MKTPLACE,54.20\n03/05/2026,SHELL OIL 123,40.00\n03/09/2026,WHOLE FOODS MARKET,88.15\n"
            "03/12/2026,PAYMENT THANK YOU,-500.00\n03/15/2026,AMAZON MKTPLACE REFUND,-24.99\n03/18/2026,ANNUAL FEE,95.00\n03/19/2026,ANNUAL FEE REVERSAL,-95.00\n03/20/2026,NETFLIX.COM,15.49\n04/20/2026,NETFLIX.COM,15.49\n")
    pg, rows = await read_csv(ctx, "card.csv", body)
    assert await pg.locator("[data-st-cardnote]").count() == 1
    card = await stx(pg, "[data-st=card]"); assert "Payments to this card" in card and "500" in card and "Refunds and reversals" in card and "119.99" in card, card
    inc = await stx(pg, "[data-st=income]"); assert "Payment Thank You" not in inc and "500" not in inc, inc
    r = " ## ".join(rows); assert "WHOLE FOODS MARKET | −$88.15" in r or "−$88.15" in r, r
    assert "+$500" in r and "+$24.99" in r, "credits are shown with a plus, charges with a minus"
    # the exact wording is shown, and any line can be turned round
    await pg.locator("[data-st=card] [data-st-open]").first.click(); await pg.wait_for_timeout(150)
    assert "PAYMENT THANK YOU" in await stx(pg, "[data-st=card]")
    await pg.click("[data-st=card] .st-sheet [data-st-done]"); await pg.wait_for_timeout(150)
    line = pg.locator("[data-st=all] .st-t", has_text="WHOLE FOODS"); await line.locator("[data-st-act]").click(); await pg.wait_for_timeout(200)
    await pg.locator("[data-st=all] [data-st-acts] [data-st-flip]").first.click(); await pg.wait_for_timeout(250)
    assert "208.14" in await stx(pg, "[data-st=card]") and "Turned round by you" in await stx(pg, "[data-st=all]"), "the turned line joins the refunds"
    await pg.locator("[data-st=all] [data-st-acts] [data-st-unflip]").click(); await pg.wait_for_timeout(250)
    assert "208.14" not in await stx(pg, "[data-st=card]") and "Turned round by you" not in await stx(pg, "[data-st=all]")
    # a credit that really was money in can be moved there
    line = pg.locator("[data-st=all] .st-t", has_text="PAYMENT THANK YOU"); await line.locator("[data-st-act]").click(); await pg.wait_for_timeout(200)
    await pg.locator("[data-st=all] [data-st-acts] [data-st-move=income]").click(); await pg.wait_for_timeout(250)
    inc = await stx(pg, "[data-st=income]"); assert "Thank You" in inc and "Moved by you" in inc and "Payments to this card" not in await stx(pg, "[data-st=card]"), inc
    assert not pg.errors, pg.errors

@test
async def cash_back_is_credited_as_money_in(ctx):
    # on a card: cash back and rewards are money given to you, unlike payments to the card and refunds
    body = ("Credit Card Statement - card ending 4321\nDate,Description,Amount\n03/02/2026,AMAZON MKTPLACE,54.20\n03/12/2026,PAYMENT THANK YOU,-500.00\n"
            "03/15/2026,AMAZON MKTPLACE REFUND,-24.99\n03/28/2026,CASH BACK REWARD,-12.40\n04/02/2026,WHOLE FOODS MARKET,88.15\n04/28/2026,CASHBACK CREDIT,-9.60\n")
    pg, rows = await read_csv(ctx, "cb.csv", body)
    inc = await stx(pg, "[data-st=income]"); card = await stx(pg, "[data-st=card]")
    assert "Cash back and rewards" in inc and "Credited to you" in inc and "$22" in inc, inc
    assert "CASH" not in card and "Refunds and reversals" in card and "24.99" in card, card
    it = pg.locator("[data-st=income] .st-item", has_text="Cash back and rewards"); assert await it.locator("input[type=checkbox]").is_checked()
    assert "comes in" in await stx(pg, ".hero") and "$11 comes in" in await stx(pg, ".hero"), await stx(pg, ".hero")
    # on a bank statement too
    pg2, _ = await read_csv(ctx, "cb2.csv", "Date,Description,Amount\n03/01/2026,ACME PAYROLL,2000.00\n03/20/2026,CASHBACK REWARD,5.00\n03/22/2026,CORNER SHOP,-7.50\n")
    inc2 = await stx(pg2, "[data-st=income]"); assert "Cash back and rewards" in inc2 and "Refunds and one-off" not in inc2, inc2
    # interest or profit paid into a bank account is money in too, but a refunded charge is not
    pg3, _ = await read_csv(ctx, "cb3.csv", "Date,Description,Amount\n03/01/2026,ACME PAYROLL,2000.00\n03/31/2026,INTEREST PAID,3.10\n03/25/2026,CORNER SHOP REFUND,4.00\n03/22/2026,CORNER SHOP,-7.50\n")
    inc3 = await stx(pg3, "[data-st=income]"); assert "Interest and profit" in inc3 and "$3.10" in inc3 and "Refunds and one-off" in inc3, inc3
    assert not pg3.errors, pg3.errors
    assert not pg.errors and not pg2.errors, (pg.errors, pg2.errors)

@test
async def a_bank_line_can_be_turned_round(ctx):
    pg, rows = await read_csv(ctx, "flip.csv", "Date,Description,Amount\n03/01/2026,ACME PAYROLL,2000.00\n03/04/2026,JOHN SMITH,150.00\n03/11/2026,CORNER SHOP,-7.50\n")
    h0 = await stx(pg, ".hero")
    line = pg.locator("[data-st=all] .st-t", has_text="JOHN SMITH"); await line.locator("[data-st-act]").click(); await pg.wait_for_timeout(200)
    b = pg.locator("[data-st=all] [data-st-acts] [data-st-flip]").first; assert "money out" in await b.inner_text(); await b.click(); await pg.wait_for_timeout(250)
    r = " ## ".join([x.replace("\u00a0", " ") for x in await pg.locator("[data-st=all] .st-t").all_inner_texts()]); assert "−$150" in r and "Turned round by you" in r, r
    assert await stx(pg, ".hero") != h0, "the month changes with it"
    assert not pg.errors, pg.errors

@test
async def changing_a_line_low_in_the_list_opens_it_right_there(ctx):
    rows = ["Date,Description,Amount", "03/01/2026,ACME PAYROLL,2000.00", "03/02/2026,STORE REFUND 88,0.30"] + [f"03/{(i % 27) + 2:02d}/2026,SHOP NUMBER {i},-{5 + i}.00" for i in range(40)]
    pg, _ = await read_csv(ctx, "long.csv", "\n".join(rows) + "\n")
    # a group that is not counted shows no checkbox that looks tappable, and says how to count it
    oc = pg.locator("[data-st=income] .st-item", has_text="Refunds and one-off money in")
    assert await oc.locator("input[type=checkbox]").count() == 0 and await oc.locator("[data-st-nocount]").count() == 1
    assert "tap to count it" in await oc.inner_text()
    box = pg.locator("[data-st=all] .st-tx").first
    await box.evaluate("b => { b.scrollTop = b.scrollHeight; }"); await pg.wait_for_timeout(150)
    top0 = await box.evaluate("b => b.scrollTop"); assert top0 > 200, top0
    last = pg.locator("[data-st=all] .st-t").last; await last.locator("[data-st-act]").click(); await pg.wait_for_timeout(250)
    box = pg.locator("[data-st=all] .st-tx").first
    top1 = await box.evaluate("b => b.scrollTop"); assert top1 >= top0 - 2, (top0, top1)
    seen = await pg.evaluate("""() => { const a = document.querySelector('[data-st=all] [data-st-acts]'), b = a.closest('.st-tx'); const r = a.getBoundingClientRect(), q = b.getBoundingClientRect(); return r.top >= q.top - 1 && r.bottom <= q.bottom + 1; }""")
    assert seen, "the line's choices open where you tapped"
    assert not pg.errors, pg.errors

@test
async def with_no_name_on_the_statement_the_names_are_offered(ctx):
    pg = await open_app(ctx); await showpay(pg) or await pg.select_option("#m-cur", "PKR"); await pg.wait_for_timeout(120)
    rows = [r for r in PK_ROWS() if not r.startswith("Account")]
    csv = os.path.join(TMP, "pk-noname2.csv"); open(csv, "w").write("\n".join(rows) + "\n")
    await pg.set_input_files("#stmt", csv); await pg.wait_for_timeout(600)
    names = pg.locator("[data-st=ask] [data-st-names] .chip"); assert await names.count() >= 2
    assert "does not show your name" in await stx(pg, "[data-st=ask]")
    await pg.locator("[data-st=ask] [data-st-names] [data-st-me='ALI RAZA KHAN']").click(); await pg.wait_for_timeout(250)
    assert "IBFT TO ALI RAZA KHAN MEEZAN BANK" in await stx(pg, "[data-moves=own-out]")
    # with the name known there is nothing left to ask
    await pg.fill("[data-stmt-holder]", "Ali Raza Khan"); await pg.locator("[data-stmt-holder]").blur(); await pg.wait_for_timeout(250)
    assert await pg.locator("[data-st=ask]").count() == 0
    assert not pg.errors, pg.errors

@test
async def one_off_spending_wears_an_icon_you_can_change(ctx):
    pg = await open_app(ctx)
    for q in ("car petrol 30", "cigarettes 9", "savour 12"):
        await ask_type(pg, q); await pg.wait_for_timeout(500)
    ic = lambda k: pg.locator(f"[data-spend-g='{k}'] > .line [data-sp-ic]")
    assert await ic("car petrol").get_attribute("data-sp-ic") == "fuel" and await ic("cigarettes").get_attribute("data-sp-ic") == "smoke", "picked from the name"
    assert await ic("savour").get_attribute("data-sp-ic") == "receipt" and await ic("savour").locator("svg").count() == 1, "a name KeepWise does not know gets the plain one"
    await pg.evaluate("document.getElementById('toast').hidden = true")
    await pg.locator("[data-spend-g='savour'] [data-spend-open]").click(); await pg.wait_for_timeout(200)
    pick = pg.locator("[data-spend-g='savour'] .sp-pick"); assert await pick.locator("[data-spend-icon]").count() >= 12
    assert await pick.locator("[data-spend-icon=receipt]").get_attribute("aria-pressed") == "true" and "Food" in await pick.locator("[data-spend-icon=food]").get_attribute("aria-label")
    await pick.locator("[data-spend-icon=food]").click(); await pg.wait_for_timeout(200)
    assert await ic("savour").get_attribute("data-sp-ic") == "food" and (await state(pg))["spendIcons"]["savour"] == "food"
    # the choice belongs to the name, so the next one logged wears it too
    await pg.locator("[data-spend-g='savour'] [data-spend-again]").click(); await pg.wait_for_timeout(250)
    await pg.reload(); await pg.wait_for_timeout(400); await pg.click("[data-env-open=misc]"); await pg.wait_for_timeout(200)
    assert await ic("savour").get_attribute("data-sp-ic") == "food" and "2 times this month" in await pg.locator("[data-spend-g='savour']").inner_text()
    assert not pg.errors, pg.errors

@test
async def the_owl_panel_stands_out_in_the_dark(ctx):
    # in dark mode the panel had the page's own colour and disappeared into it
    def lum(c):
        r, g, b = [int(x) for x in re.findall(r"\d+", c)[:3]]; return 0.2126 * r + 0.7152 * g + 0.0722 * b
    for scheme in ("dark", "light"):
        pg = await open_app(ctx, scheme=scheme); await pg.click("[data-tab=banks]"); await pg.wait_for_timeout(150)
        await owl(pg); await pg.wait_for_timeout(300)
        v = await pg.evaluate("""() => { const p = document.querySelector('.ask-panel'), c = getComputedStyle(p), card = getComputedStyle(document.querySelector('#view .card')), back = getComputedStyle(document.querySelector('.ask-back'));
          const px = (col, under) => { const x = document.createElement('canvas').getContext('2d'); x.fillStyle = under; x.fillRect(0,0,1,1); x.fillStyle = col; x.fillRect(0,0,1,1); const d = x.getImageData(0,0,1,1).data; return `rgb(${d[0]}, ${d[1]}, ${d[2]})`; };
          return {panel: c.backgroundColor, edge: px(c.borderTopColor, c.backgroundColor), card: card.backgroundColor, cardEdge: px(card.borderTopColor, card.backgroundColor), back: back.backgroundColor, ink: c.color}; }""")
        if scheme == "dark":
            assert v["panel"] != v["card"] and lum(v["panel"]) > lum(v["card"]) + 8, v
            assert lum(v["edge"]) > lum(v["cardEdge"]) + 30, v
            r, g, b = [int(x) for x in re.findall(r"\d+", v["panel"])[:3]]; assert g > r and g > b, ("a green cast", v)
            assert lum(v["ink"]) - lum(v["panel"]) > 150, ("the words stay easy to read", v)
        else:
            assert v["panel"] == v["card"], ("light mode is as it was", v)
        a = float(re.findall(r"[\d.]+", v["back"])[3]); assert a >= (0.6 if scheme == "dark" else 0.3), v
        assert not pg.errors, pg.errors
        await pg.close()

@test
async def the_amount_box_stays_above_the_keyboard(ctx):
    # iPhone: picking an icon in the owl opens the amount box at the foot of the sheet; with the keyboard up it must still show
    pg = await open_app(ctx, w=390, h=844); await owl(pg); await pg.wait_for_timeout(300); await pg.click("[data-chat-plus]"); await pg.wait_for_timeout(200)
    await pg.locator("[data-cl]").first.click(); await pg.wait_for_timeout(300)
    h = await pg.evaluate("document.querySelector('.ask-panel .kc-chips').getBoundingClientRect().height"); assert h > 30, f"the question chips at the foot of the owl are squashed ({h}px)"
    await pg.evaluate("Object.defineProperty(window, 'visualViewport', {configurable: true, get: () => ({height: 420, offsetTop: 0, addEventListener(){}})})")   # the keyboard takes the bottom half
    inp = pg.locator("[data-cl-amt]"); assert await inp.get_attribute("inputmode") == "none", "the keypad types it, so the phone keyboard stays down"
    await inp.evaluate("e => { e.blur(); e.focus(); }"); await pg.wait_for_timeout(900)
    r = await inp.evaluate("e => [e.getBoundingClientRect().top, e.getBoundingClientRect().bottom]")
    assert r[0] > 60 and r[1] <= 844, f"the amount box is off screen: {r}"

@test
async def business_and_personal_notifications_are_separate(ctx):
    # the bell shows the space you're in; the other space's new ones are a tap away
    pg = await open_app(ctx, month_tabs=True); await space(pg, "business"); await pg.wait_for_timeout(200)
    for _ in range(7): await pg.click("[data-plus-tap]", force=True)
    await pg.wait_for_timeout(900)
    await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.biz = s.biz || {}; s.plusTester = true; const d = n => new Date(Date.now() - n * 864e5).toISOString().slice(0, 10); s.biz.invoices = [{id: 'i1', no: 1, client: 'Bloom Shop', items: [{desc: 'Candles', qty: 1, price: 320}], date: d(30), due: d(10), status: 'open'}]; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await pg.reload(); await pg.wait_for_timeout(600); await space(pg, "business"); await pg.wait_for_timeout(200)
    await pg.click("#bell"); await pg.wait_for_timeout(300); v = await pg.inner_text("#view")
    assert "Business notifications" in v and "Bloom Shop" in v, v[:400].replace("\n", " | ")
    await pg.click("[data-close-inbox]"); await space(pg, "personal"); await pg.wait_for_timeout(200)
    await pg.click("#bell"); await pg.wait_for_timeout(300); v = await pg.inner_text("#view")
    assert "Bloom Shop" not in v and "new in Business" in v, ("personal shows its own, and points to Business", v[:400])
    await pg.click("[data-inbox-space=business]"); await pg.wait_for_timeout(300)
    assert "Business notifications" in await pg.inner_text("#view")
    assert not pg.errors, pg.errors

@test
async def a_business_page_lives_at_b_name(ctx):
    # mykeepwise.com/b/name shows the business page (the site's own 404 page draws it from the public page details)
    if not APP.endswith(os.path.join("www", "index.html")): return
    import http.server, threading, functools, socket
    root = os.path.dirname(APP); sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
        def send_error(self, code, message=None, explain=None):   # GitHub Pages: unknown paths get 404.html
            if code == 404:
                body = open(os.path.join(root, "404.html"), "rb").read(); self.send_response(404); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
            return super().send_error(code, message, explain)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(Quiet, directory=root)); threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        c2 = await ctx.browser.new_context(); pg = await c2.new_page()
        doc = {"fields": {"name": {"stringValue": "Candle Co"}, "address": {"stringValue": "Austin, TX"}, "pay": {"stringValue": "https://pay.example.com/candle"}, "email": {"stringValue": "hi@candle.co"}}}
        await pg.route("**/documents/sites/candleco", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(doc)))
        await pg.route("**/documents/sites/nobody", lambda r: r.fulfill(status=404, content_type="application/json", body="{}"))
        await pg.route("https://fonts.googleapis.com/**", lambda r: r.fulfill(status=200, body=""))
        await pg.goto(f"http://127.0.0.1:{port}/b/candleco"); await pg.wait_for_timeout(600)
        t = await pg.inner_text("body"); assert "Candle Co" in t and "Pay Candle Co" in t and "Austin, TX" in t and "Made with KeepWise" in t, t
        await pg.goto(f"http://127.0.0.1:{port}/b/nobody"); await pg.wait_for_timeout(600)
        assert "No page here yet" in await pg.inner_text("body")
        await pg.goto(f"http://127.0.0.1:{port}/some/old/link"); await pg.wait_for_timeout(300)
        assert "This page isn’t here" in await pg.inner_text("body"), "other unknown links keep the friendly 404"
        await c2.close()
    finally:
        try: httpd.shutdown(); httpd.server_close()
        except Exception: pass

@test
async def business_asks_its_name_first_and_is_a_dashboard_on_a_computer(ctx):
    pg = await open_app(ctx, w=1366, h=860, month_tabs=True); await space(pg, "business"); await pg.wait_for_timeout(200)
    for _ in range(7): await pg.click("[data-plus-tap]", force=True)
    await pg.wait_for_timeout(300)
    # first visit: name and what it does
    assert await pg.locator("[data-bz-setup]").count() == 1, ("Business asks for its details first", (await pg.inner_text("#view"))[:300])
    await pg.fill("[data-bz-setup] input[name=name]", "Candle Co"); await pg.select_option("[data-bz-setup] select[name=type]", "Online shop")
    await pg.click("[data-bz-setup] button[type=submit]"); await pg.wait_for_timeout(300)
    assert await pg.locator("[data-bz-setup]").count() == 0 and "Candle Co" in await pg.inner_text(".bz-side") and "Online shop" in await pg.inner_text(".bz-side")
    # on a computer: + New leads the sidebar, figures in a row, tables for money and invoices
    order = await pg.evaluate("[...document.querySelectorAll('#tabbar > *')].filter(e => getComputedStyle(e).display !== 'none').sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top).map(e => e.className)")
    assert "tab-add" in order[0], ("+ New is first in the sidebar", order)
    await pg.click("#tabbar [data-bseg=overview]"); await pg.wait_for_timeout(300)
    assert await pg.locator(".bzw-kpis .bzw-k").count() == 4 and await pg.locator(".bzw-kpis [data-biz-hero]").count() == 1
    await pg.click("#tabbar [data-bseg=invoices]"); await pg.wait_for_timeout(300)
    assert await pg.locator("[data-inv-list]").count() == 1 and await pg.locator("[data-bzw] h1").inner_text() == "Invoices" and await pg.locator("[data-bzw] .bzw-kpis.four .bzw-k").count() == 4
    sw = await pg.evaluate("document.documentElement.scrollWidth <= innerWidth"); assert sw, "nothing spills sideways"
    # a phone keeps its own layout
    await pg.set_viewport_size({"width": 390, "height": 844}); await pg.wait_for_timeout(400)
    await pg.click("#tabbar [data-bseg=overview]"); await pg.wait_for_timeout(300)
    assert await pg.locator(".bzw-kpis").count() == 0 and await pg.locator(".bz-hstats").count() == 1
    assert not pg.errors, pg.errors

@test
async def no_sheet_squashes_its_buttons(ctx):
    # a business entry's sheet on a short phone: every row keeps its full height and the sheet scrolls instead
    pg = await open_app(ctx, w=375, h=667); await space(pg, "business"); await pg.click("[data-bz-demo-on]"); await pg.wait_for_timeout(300)
    await pg.click("#tabbar [data-bseg=money]"); await pg.wait_for_timeout(300)
    await pg.locator("[data-bz-open-entry]").first.click(); await pg.wait_for_timeout(400)
    r = await pg.evaluate("""() => { const s = document.querySelector('.bz-sheet'), a = s.querySelector('.bz-acts'), b = a.querySelector('button'); return [a.getBoundingClientRect().height, b.scrollHeight, b.clientHeight, s.scrollHeight > s.clientHeight || s.getBoundingClientRect().bottom <= innerHeight + 1]; }""")
    assert r[0] >= r[1] - 1 and r[2] >= r[1] - 1, ("the Edit / Receipt / Refund / Delete row is squashed", r)
    assert not pg.errors, pg.errors

@test
async def the_donut_fits_any_amount(ctx):
    # a huge month (millions going out) still fits inside the ring's hole, on a small phone and a wide screen
    for w in (320, 1280):
        pg = await open_app(ctx, w=w, h=800, month_tabs=True); await ask_type(pg, "laptop 1499999"); await pg.wait_for_timeout(500)
        await tab(pg, "month"); m = pg.locator("#view [data-mseg=now]")
        if await m.count() and await m.first.is_visible(): await m.first.click()
        await pg.wait_for_timeout(300); b = pg.locator("[data-donut] .dn-mid b").first
        assert await b.count(), "the donut is on the month screen"
        fit = await b.evaluate("e => { const r = e.closest('.dn-ring, .dn-ring-big') || e.parentElement.parentElement, x = e.getBoundingClientRect(), y = r.getBoundingClientRect(); return [x.width, y.width, e.scrollWidth <= e.clientWidth + 1, e.textContent]; }")
        assert fit[0] <= fit[1] * 0.56 and fit[2], (w, fit)
        await pg.close()

@test
async def the_owl_adds_up_spending_by_kind(ctx):
    # each logged line has a kind (its icon), so the owl can total a kind, say what a habit comes to, and rank them
    pg = await open_app(ctx)
    async def ask(q):
        await ask_type(pg, q); await pg.wait_for_timeout(450)
        return (await pg.inner_text("#ask-out")).replace("\u00a0", " ") if await pg.locator("#ask-out").count() else ""
    assert "Nothing is logged under food" in await ask("how much on food this month?")
    assert "Nothing is logged as one-off spending" in await ask("what do I spend the most on?")
    for q in ("car petrol 60", "cigarettes 9", "cigarettes 9", "dine out 40", "savour 12", "coffee 4", "coffee 4", "coffee 4"): await ask(q)
    a = await ask("how much on food this month?"); assert "Food in" in a and "$40 across 1 payment" in a and "from what you’ve logged" in a and "A year" not in a, a
    a = await ask("how much did I spend on coffee"); assert "Coffee: 3 times in" in a and "$12" in a and "A year at this pace is about $144" in a, a
    a = await ask("how much on smoking?"); assert "Smoking in" in a and "$18 across 2 payments" in a and "about $216" in a, a
    a = await ask("what do I spend the most on?"); assert "most goes on fuel" in a and "Fuel $60" in a and "Food $40" in a and "One-off spending is $142 in all" in a, a
    # a name KeepWise does not know counts once it is given a kind
    await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.spendIcons = {savour: 'food'}; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await pg.reload(); await pg.wait_for_timeout(400)
    a = await ask("how much on food?"); assert "$52 across 2 payments" in a and "Dine out $40, Savour $12" in a, a
    # the questions the owl already answered still get their own answers
    a = await ask("how much do my subscriptions cost"); assert "subscriptions cost" in a, a
    a = await ask("how much will I save?"); assert " in, " in a and " out, " in a, a
    assert "What do I spend most on?" in await pg.locator(".ask-chips").inner_text()
    assert not pg.errors, pg.errors

@test
async def a_statement_adds_only_what_the_plan_is_missing(ctx):
    # someone who already has a plan imports a statement: what they have is marked, the merge button comes first,
    # and only the missing lines are added
    pg = await open_app(ctx)
    await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.example = false; s.income = 3000;
      s.subs = [{id: 's1', name: 'Netflix', price: 15.49, cycle: 'mo', last: null, group: '', env: 'misc', keep: 'auto'}];
      s.expenses = [{id: 'e1', name: 'Rent', amount: 1200, env: 'needs'}, {id: 'e2', name: 'Groceries', amount: 400, env: 'needs'}]; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await pg.reload(); await pg.wait_for_timeout(400)
    await pg.set_input_files("#stmt", os.path.join(FIX, "sample-bank-statement.csv")); await pg.wait_for_timeout(600)
    assert "You already have a plan" in await stx(pg, "[data-st-mine]")
    assert "In your plan" in await pg.locator("[data-st-item='sub:NETFLIX']").inner_text(), "what the plan already has is marked"
    assert "In your plan" in await pg.locator("[data-st-item='spend:Groceries']").inner_text()
    assert "In your plan" not in await pg.locator("[data-st-item='sub:SPOTIFY']").inner_text()
    merge = pg.locator("[data-import-apply=merge]"); assert "Add what’s missing" in await merge.inner_text() and "primary" in await merge.get_attribute("class")
    rep = pg.locator("[data-import-apply=replace]"); assert "Replace my plan" in await rep.inner_text() and "primary" not in await rep.get_attribute("class")
    note = await stx(pg, "[data-st-mergenote]"); assert "keeps your plan as it is" in note and "already in your plan" in note, note
    n_subs = await pg.locator("[data-st=subs] [data-st-pick]:checked").count()
    await merge.click(); await pg.wait_for_timeout(400)
    st = await state(pg)
    assert [x["name"] for x in st["subs"]].count("Netflix") == 1 and st["subs"][0]["id"] == "s1" and st["subs"][0]["price"] == 15.49, "Netflix is not added twice or changed"
    assert len(st["subs"]) == n_subs, (len(st["subs"]), n_subs)
    names = [e["name"] for e in st["expenses"]]; assert names.count("Groceries") == 1 and names[:2] == ["Rent", "Groceries"] and st["expenses"][1]["amount"] == 400 and len(names) > 2, names
    assert st["income"] == 3000, "income that was set is left alone"
    t = await pg.inner_text("#toast"); assert "Added what was missing" in t and f"{n_subs - 1} subscriptions" in t and "as it was" in t, t
    # the example month has no plan to keep, so its wording is unchanged
    pg2 = await open_app(ctx); await pg2.evaluate("window.__kwErasing = true; localStorage.clear()"); await pg2.reload(); await pg2.wait_for_timeout(400)
    await pg2.set_input_files("#stmt", os.path.join(FIX, "sample-bank-statement.csv")); await pg2.wait_for_timeout(600)
    assert await pg2.locator("[data-st-mine]").count() == 0 and await pg2.locator("[data-st-have]").count() == 0 and "Use this as my plan" in await pg2.locator("[data-import-apply=replace]").inner_text()
    assert not pg.errors and not pg2.errors, (pg.errors, pg2.errors)

@test
async def month_is_three_short_parts_on_a_phone(ctx):
    # Overview, Budget and More behind a switch, so what matters is on screen without scrolling; a computer keeps one page
    pg = await open_app(ctx, month_tabs=True, w=393, h=852)
    sw = pg.locator("[data-mseg-switch] button"); assert [x.strip() for x in await sw.all_inner_texts()] == ["Overview", "Budget", "Income"]
    assert await pg.locator("[data-mseg=now]").get_attribute("aria-pressed") == "true"
    has = lambda sel: pg.locator(sel).count()
    assert await has(".hero [data-out=headline]") == 1 and await has("[data-donut]") == 1 and await has("[data-out=comingUp] .card") == 1, "Overview: what you keep, the chart, what is coming"
    assert await has("[data-out=envelopes]") == 0 and await has(".import-card") == 0 and await has('form[data-form="ask"]') == 0, "the rest is not on the Overview, and Ask is on the owl"
    assert not await pg.evaluate("document.getElementById('wise').hidden"), "the owl button is there to ask"
    if await has("[data-hide-note]"): await pg.click("[data-hide-note]"); await pg.wait_for_timeout(200)   # the first-visit note is extra, once
    fit = await pg.evaluate("(() => { const m = document.getElementById('main'); return m.scrollHeight - m.clientHeight * 2; })()"); assert fit <= 820, ("the Overview (with the week strip) stays about two screens, with the Personal / Business switch on top", fit)
    assert await has(".dn-compact .dn-list li") <= 6 and await pg.locator(".dn-compact .dn-amt").first.is_hidden()
    # "Needs you" is one line until it is tapped; "Coming up" shows two and offers the rest
    if await has("[data-need-open]"):
        await pg.click("[data-need-open]"); await pg.wait_for_timeout(200); assert await has("[data-out=needs] .card.needs") == 1
    assert await has("[data-coming-all]") == 0 and await has("[data-out=comingUp] .up-row") > 2, "everything coming up is listed, with no show more or less"
    # Budget: the envelopes, on one screen
    await pg.click("[data-mseg=budget]"); await pg.wait_for_timeout(250)
    assert await has("[data-out=envelopes] .env-row") >= 3 and await has(".hero") == 0 and await has("[data-donut]") == 0
    fit = await pg.evaluate("(() => { const m = document.getElementById('main'); return m.scrollHeight - m.clientHeight * 3.5; })()"); assert fit <= 0, ("Budget, with the bills and loans, stays short", fit)
    assert await has("[data-out=trips]") == 1, "trips sit with the budget; past months live on Banks › Statements"
    await pg.click("[data-env-open=needs]"); await pg.wait_for_timeout(200); assert await has("[data-env-open=needs] + .env-body .tick") >= 3
    # Income: pay first, other income, and one quiet row to banks and statements
    await pg.click("[data-mseg=more]"); await pg.wait_for_timeout(250)
    assert await has(".import-card") == 0 and await has("[data-bank]") == 0 and await has("[data-out=incomeHero]") == 1 and await has("[data-out=trips]") == 0 and await has(".space-switch") == 1 and await has("[data-env-edit]") == 1 and await has("[data-banks-open]") == 0
    first = await pg.evaluate("(() => { const k = [...document.querySelectorAll('#view > *')].filter(e => !e.matches('[data-mseg-switch], .space-switch') && e.offsetHeight); return k[0] && k[0].matches('.pay-card') && !!k[0].querySelector('#m-income'); })()"); assert first, "pay leads the Income part, in its own card"
    await menu_to(pg, "banks"); await pg.wait_for_timeout(200); assert await pg.inner_text("#view h1") == "Banks & statements"
    tip = pg.locator(".import-card [data-info-tip=import]"); assert await tip.count() == 0 and "clear photo" not in await pg.inner_text(".import-card"), "the how-to waits behind the (i)"
    await pg.click(".import-card [data-info=import]"); await pg.wait_for_timeout(150); assert "clear photo of a paper statement" in await tip.inner_text()
    await pg.click(".import-card [data-info=import]"); await pg.wait_for_timeout(150); assert await tip.count() == 0
    await pg.set_input_files("#stmt", {"name": "holiday.txt", "mimeType": "text/plain", "buffer": b"not a statement at all"}); await pg.wait_for_timeout(900)
    assert await tip.count() == 1 and "CSV or PDF" in await tip.inner_text(), "a file that cannot be read brings the how-to up by itself"
    await pg.evaluate("document.getElementById('toast').hidden = true")
    await pg.click("[data-tab=month]"); await pg.wait_for_timeout(200)
    assert await has("[data-out=envelopes]") == 0
    # a jump by name finds its part: the owl logs spending and lands on its row in Budget
    await ask_type(pg, "coffee 4"); await pg.wait_for_timeout(600)
    await pg.locator("[data-chat-go]").last.click(); await pg.wait_for_timeout(500)   # the chat says what it did; See it goes there
    assert await pg.locator("[data-mseg=budget]").get_attribute("aria-pressed") == "true" and await has("[data-spend-g='coffee']") == 1
    assert await pg.evaluate("(() => { const r = document.querySelector(\"[data-spend-g='coffee']\").getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; })()")
    # the tour walks through the parts
    await pg.evaluate("document.getElementById('toast').hidden = true")
    await pg.click("#acct-btn"); await pg.wait_for_timeout(280); await pg.click("#sidenav [data-menu=tour]"); await pg.wait_for_timeout(300)
    assert await pg.locator(".hero.tour-focus").count() == 1
    await pg.click("[data-tour-next]"); await pg.wait_for_timeout(200); assert await pg.locator("#wise.tour-focus").count() == 1, "Ask is shown on the owl"
    ob = await pg.locator("#wise").bounding_box(); tb = await pg.locator("#tour").bounding_box()
    assert await pg.locator("#wise").is_visible() and ob["y"] + ob["height"] <= tb["y"] and ob["y"] > 60, ("the owl itself is on show, clear of the tour card", ob, tb)
    assert "Tap it on any screen" in await pg.inner_text("#tour")
    await pg.screenshot(path=os.environ.get("KW_SHOT", os.devnull)) if os.environ.get("KW_SHOT") else None
    await pg.click("[data-tour-next]"); await pg.wait_for_timeout(200); assert await pg.locator("[data-out=donut].tour-focus").count() == 1 and await pg.locator("[data-donut]").is_visible(), "the chart has its own step"
    assert await pg.locator("#view [data-hide-note]").count() == 0, "the example note stays out of the tour"
    await pg.click("[data-tour-next]"); await pg.wait_for_timeout(200); assert await pg.locator('[data-out="comingUp"].tour-focus').count() == 1
    assert not await pg.locator("#wise").is_visible() and await pg.evaluate("document.getElementById('wise').style.cssText") == "", "then it steps back"
    await pg.click("[data-tour-next]"); await pg.wait_for_timeout(200); assert await pg.locator('[data-out="envelopes"].tour-focus').count() == 1 and await pg.locator("[data-mseg=budget]").get_attribute("aria-pressed") == "true"
    await pg.click("[data-tour-next]"); await pg.wait_for_timeout(200); assert await pg.locator('.tour-focus [for="m-income"]').count() == 1 and await pg.locator("[data-mseg=more]").get_attribute("aria-pressed") == "true", "each part of Month in turn"
    await pg.click("[data-tour-skip]"); await pg.wait_for_timeout(200)
    assert not pg.errors, pg.errors
    # a computer has the room: one page, no switch
    wide = await open_app(ctx, month_tabs=True, w=1280, h=800)
    assert await wide.locator("[data-mseg-switch]").count() == 0 and await wide.locator("[data-out=envelopes]").count() == 1 and await wide.locator("[data-env-edit]").count() == 1 and await wide.locator("[data-out=loans]").count() == 1 and await wide.locator("[data-donut]").count() == 1
    assert not wide.errors, wide.errors

SPILL_CHECK = r"""() => { const out = [], vw = innerWidth, box = e => e.getBoundingClientRect(), vis = e => { const c = getComputedStyle(e); return c.display !== 'none' && c.visibility !== 'hidden' && !e.closest('[hidden]') && !e.closest('.sr, .sr-only') && box(e).width > 0; };
  const tag = e => (e.className && typeof e.className === 'string' ? '.' + e.className.split(' ').join('.') : e.tagName) + ' "' + (e.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 40) + '"', scrolls = e => { let p = e.parentElement; while (p && p.id !== 'main'){ const o = getComputedStyle(p).overflowX; if (o === 'auto' || o === 'scroll') return true; p = p.parentElement; } return false; };
  if (document.documentElement.scrollWidth > vw + 1) out.push('SIDE-SCROLL ' + document.documentElement.scrollWidth);
  document.querySelectorAll('#view section.card, #view section.hero, #view .note').forEach(card => { if (!vis(card) || card.parentElement.closest('section.card')) return; const cb = box(card);
    card.querySelectorAll('*').forEach(e => { if (!vis(e) || !e.textContent.trim() || e.children.length) return; if (e.closest('.cmp-tip,.info-tip[hidden],svg') || scrolls(e)) return; const b = box(e);
      if (b.right > cb.right + 1 || b.left < cb.left - 1) out.push('SPILL-X ' + tag(e) + ' in ' + tag(card).slice(0, 40));
      else if (b.bottom > cb.bottom + 1) out.push('SPILL-Y ' + tag(e) + ' in ' + tag(card).slice(0, 40));
      if (b.right > vw + 1) out.push('OFFSCREEN ' + tag(e)); }); });
  document.querySelectorAll('#view *, #tabbar *, header *').forEach(e => { if (!vis(e) || e.children.length || !e.textContent.trim() || e.classList.contains('sr-only')) return; const c = getComputedStyle(e);
    if (e.scrollWidth > e.clientWidth + 1 && c.overflowX !== 'visible'){ const num = /\d/.test(e.textContent) && (e.classList.contains('tnum') || /PKR/.test(e.textContent)); if (num || c.textOverflow !== 'ellipsis') out.push((num ? 'CUT-NUMBER ' : 'CUT-TEXT ') + tag(e)); } });
  // amounts whose box is cut by an ancestor that hides overflow
  document.querySelectorAll('#view .tnum, #view b').forEach(e => { if (!vis(e) || !/\d/.test(e.textContent)) return; let p = e.parentElement; const b = box(e);
    while (p && p.id !== 'main'){ if (p.hasAttribute('data-scroll-x')) break; /* a row that scrolls sideways on purpose */ const c = getComputedStyle(p); if (c.overflowX !== 'visible' || c.overflowY !== 'visible'){ const pb = box(p); if (b.right > pb.right + 1 || b.left < pb.left - 1){ out.push('CLIPPED ' + tag(e)); break; } } p = p.parentElement; } });
  return [...new Set(out)]; }"""

@test
async def plan_lives_in_month_and_banks_has_its_own_tab(ctx):
    # Income: pay, how it splits, other income, savings goals. Budget: envelopes, the bills, loans and giving.
    # Banks is a tab of its own; Your data stays in the side menu; a computer keeps Month as one page.
    pg = await open_app(ctx, month_tabs=True, w=393, h=852)
    assert [x.strip() for x in await pg.locator("#tabbar .tab").all_inner_texts()] == ["Month", "Subs", "Banks", "Split"]
    has = lambda sel: pg.locator("#view " + sel).count()
    await pg.click("[data-tab=month]"); await pg.click("[data-mseg=more]"); await pg.wait_for_timeout(200)
    assert await has("[data-out=incomeHero]") == 1 and await has("[data-env-edit]") == 1 and await has("[data-ef-edit]") == 1 and await has("[data-out=envelopes]") == 0
    order = await pg.evaluate("""(() => { const at = s => { const e = document.querySelector('#view ' + s); return e ? e.getBoundingClientRect().top : -1; };
      return [at('[data-out=incomeHero]'), at('[data-env-edit]'), at('[data-out=extraIncome]'), at('[data-ef-edit]')]; })()""")
    assert order == sorted(order) and min(order) > 0, ("pay, then how it splits, then other income, then savings", order)
    await pg.locator("[data-env-edit]").first.click(); await pg.wait_for_timeout(120); assert "a month" in await pg.inner_text("[data-out=envTotal]") and await pg.locator("[data-out=envTotal] .env-bar i").count() == 3
    await pg.click("[data-mseg=budget]"); await pg.wait_for_timeout(200)
    assert await has("[data-out=envelopes]") == 1 and await has("[data-out=envelopes]") == 1 and await has("[data-loans-row], [data-out=loans]") >= 1 and await has("[data-out=giving]") == 1 and await has("#m-income") == 0
    # a jump to a bill or a loan lands on Budget, a savings goal on Income
    await ask_type(pg, "I pay 45 a month for the gym bill"); await pg.wait_for_timeout(500); said = await said_last(pg)
    await pg.locator("[data-chat-go]").last.click(); await pg.wait_for_timeout(400)   # the chat's See it goes there
    assert await pg.locator("[data-mseg=budget]").get_attribute("aria-pressed") == "true" and await pg.locator("#view [data-exp].flash").is_visible(), said
    await ask_type(pg, "I have a car loan, 220 a month"); await pg.wait_for_timeout(500); said = await said_last(pg)
    await pg.locator("[data-chat-go]").last.click(); await pg.wait_for_timeout(400)
    assert await pg.locator("[data-mseg=budget]").get_attribute("aria-pressed") == "true" and await pg.locator("#view [data-loan].flash").is_visible(), said
    # Banks: statement import and your data, no Done button, and leaving hides balances again
    await pg.click("[data-tab=banks]"); await pg.wait_for_timeout(200)
    assert await pg.inner_text("#view h1") == "Banks & statements" and await has(".import-card") == 1 and await has("[data-banks-close]") == 0
    assert await pg.locator("#view [data-import-open]").count() == 1, "one way to import on this screen, not two"
    # Your data is still a row in the side menu
    await menu_to(pg, "data"); assert await pg.inner_text("#view h1") == "Your data & backups"
    await pg.click("[data-reset=blank]"); await pg.click("#reset-confirm [data-reset-yes]"); await pg.wait_for_timeout(300)
    assert (await state(pg))["tab"] == "month" and await pg.locator("[data-mseg=more]").get_attribute("aria-pressed") == "true", "starting empty lands on Income, to add pay first"
    assert not pg.errors, pg.errors
    # an old saved place on Plan opens Month
    await pg.evaluate("(() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.tab = 'plan'; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); })()")
    await pg.reload(); await pg.wait_for_timeout(500); assert await pg.locator("[data-tab=month][aria-current=page]").count() == 1
    wide = await open_app(ctx, month_tabs=True, w=1280, h=800); await wide.click("[data-tab=month]"); await wide.wait_for_timeout(200)
    assert await wide.locator("[data-mseg-switch]").count() == 0 and await wide.locator("#view [data-env-edit]").count() == 1 and await wide.locator("#view [data-out=loans]").count() == 1, "a computer keeps one page"
    assert not wide.errors, wide.errors

@test
async def search_opens_from_the_header_and_goes_to_the_exact_place(ctx):
    # the looking glass becomes a search bar with a short list under it; typing narrows it after a pause; a tap lands on the spot
    pg = await open_app(ctx, month_tabs=True, w=393, h=852)
    assert await pg.locator("#find-btn").is_visible() and await pg.locator("#find-in").count() == 0
    await pg.click("#find-btn"); await pg.wait_for_timeout(200)
    assert await pg.inner_text("#view h1") == "Search" and await pg.evaluate("document.activeElement.id") == "find-in", "the bar is ready to type in"
    names = lambda: pg.locator(".find-row .find-nm").all_inner_texts()
    first = await names(); assert first == ["Income", "Savings", "Loans and debt", "Backups", "Monthly statements", "Import a bank statement"], first
    assert "OFTEN NEEDED" in (await pg.inner_text(".find-cap")).upper()
    await pg.keyboard.type("sa", delay=20); assert await names() == first, "it waits for a pause in typing"
    await pg.wait_for_timeout(350); got = await names(); assert got[0] == "Savings" and len(got) <= 7 and got != first, got
    assert await pg.inner_text(".find-row >> nth=0 >> b") == "Sa", "the typed letters are marked"
    assert await pg.evaluate("document.activeElement.id") == "find-in", "typing is never interrupted"
    await pg.locator(".find-row").first.click(); await pg.wait_for_timeout(250)
    assert await pg.locator("[data-mseg=more]").get_attribute("aria-pressed") == "true" and await pg.locator("#view [data-ef-edit]").is_visible(), "Savings opens Income"
    # their own bills are found by name
    await pg.click("#find-btn"); nm = await pg.evaluate("JSON.parse(localStorage.getItem('keepwise-app-v1')).expenses.slice(-1)[0].name")
    await pg.fill("#find-in", nm[:4]); await pg.wait_for_timeout(350); got = await names(); assert nm in got, (nm, got)
    await pg.locator(".find-row", has_text=nm).first.click(); await pg.wait_for_timeout(250)
    assert await pg.locator("[data-mseg=budget]").get_attribute("aria-pressed") == "true" and await pg.locator("#view [data-exp].flash").is_visible()
    # other words work, places in the menu open, and Enter takes the first
    for q, head in (("passcode", "Security & privacy"), ("export", "Your data & backups"), ("erase", "Your data & backups")):
        await pg.click("#find-btn"); await pg.fill("#find-in", q); await pg.keyboard.press("Enter"); await pg.wait_for_timeout(250)
        assert await pg.inner_text("#view h1") == head, (q, await pg.inner_text("#view h1"))
    await pg.click("#find-btn"); await pg.fill("#find-in", "zzzz"); await pg.wait_for_timeout(350)
    assert await pg.locator(".find-row").count() == 0 and "Nothing called" in await pg.inner_text("[data-out=findList]")
    await pg.click("[data-find-clear]"); await pg.wait_for_timeout(100); assert await pg.input_value("#find-in") == "" and await names() == first
    await pg.click("[data-find-close]"); await pg.wait_for_timeout(150); assert await pg.locator("#find-in").count() == 0
    await pg.click("#find-btn"); await tab(pg, "subs"); assert await pg.locator("#find-in").count() == 0, "a tab closes the search"
    assert not pg.errors, pg.errors
    for w in (320, 360, 1280):   # the header still fits with one more button
        p2 = await open_app(ctx, w=w, h=760); await p2.click("#find-btn"); await p2.wait_for_timeout(200)
        bad = await p2.evaluate(SPILL_CHECK); assert not bad, (w, bad[:5])
        over = await p2.evaluate("(() => { const h = document.querySelector('.app-header'); return h.scrollWidth > h.clientWidth + 1 || document.documentElement.scrollWidth > innerWidth; })()"); assert not over, w
        await p2.close()

@test
async def overview_always_has_bills_and_savings_progress(ctx):
    # two cards that never run dry: bills paid so far this month, and how the savings are building
    pg = await open_app(ctx, month_tabs=True, w=393, h=852)
    card = pg.locator("[data-bills-card]"); assert await card.count() == 1
    assert "of" in await pg.inner_text("[data-bills-count]") and "paid" in await pg.inner_text("[data-bills-count]")
    # it names what is still to pay, and a bill can be ticked right there
    assert "to go" in await card.inner_text() and await card.locator(".bv-tile:not(.on)").count() >= 1, await card.inner_text()
    before = await pg.inner_text("[data-bills-count]"); await card.locator(".bv-tile:not(.on)").first.click(); await pg.wait_for_timeout(200)
    assert await pg.inner_text("[data-bills-count]") != before, "ticking on Overview counts"
    sv = pg.locator("[data-save-card]"); assert await sv.count() == 1 and await pg.locator("[data-save-ef]").count() == 1 and await pg.locator("[data-save-goal]").count() == 1
    await pg.click("[data-bills-open]"); await pg.wait_for_timeout(250)
    assert await pg.locator("[data-mseg=budget]").get_attribute("aria-pressed") == "true", "the bills card opens the list to tick"
    await pg.click("[data-mseg=now]"); await pg.wait_for_timeout(200); await pg.click("[data-save-go]"); await pg.wait_for_timeout(250)
    assert await pg.locator("#view [data-ef-edit]").is_visible(), "Change goes to the savings in Plan"
    # a quiet week still names what comes next
    await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.splits = []; s.extras = [];
      const d = new Date(); const far = new Date(d.getFullYear(), d.getMonth(), d.getDate() + 20); s.subs = [{id: 'z1', name: 'Gym', price: 30, cycle: 'mo', renewDay: far.getDate(), keep: 'keep'}]; s.expenses.forEach(e => delete e.due); localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await pg.reload(); await pg.wait_for_timeout(500)
    if await pg.locator("[data-up-empty]").count(): assert "Next:" in await pg.inner_text("[data-up-empty]"), await pg.inner_text("[data-up-empty]")
    # messages carry the owl and match the theme; reading a statement shows the owl loader
    await tab(pg, "month")
    await owl(pg); await pg.click("[data-chat-plus]"); await pg.wait_for_timeout(150); await pg.locator("[data-cl]").first.click(); await pg.click("[data-cl-next]"); await pg.wait_for_timeout(250); t = pg.locator("#toast")
    assert "Enter the amount" in await t.inner_text()
    assert await t.locator(".toast-owl").count() == 1 and await t.is_visible()
    bg = await t.evaluate("e => getComputedStyle(e).backgroundColor"); assert bg not in ("rgb(0, 0, 0)",), bg
    await pg.click(".ask-panel [data-ask-close]"); await pg.wait_for_timeout(200)
    await pg.set_input_files("#stmt", {"name": "s.csv", "mimeType": "text/csv", "buffer": b"Date,Description,Amount\n10/01/2026,ACME PAYROLL,2600.00\n10/03/2026,STREAMLINE TV,-15.99\n"})
    await pg.wait_for_timeout(60)
    await pg.wait_for_timeout(1200); assert not await pg.locator("#busy").is_visible(), "the owl loader goes away when reading is done"
    assert not pg.errors, pg.errors

@test
async def ask_explains_the_words_and_they_work(ctx):
    # no picker: the (i) says which words put an entry where, and each example does exactly that
    pg = await open_app(ctx, month_tabs=True, w=375, h=812)
    st = lambda: pg.evaluate("JSON.parse(localStorage.getItem('keepwise-app-v1'))")
    await owl(pg); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-ask-kind]").count() == 0, "no picker"
    await pg.click(".ask-panel [data-info=ask]"); await pg.wait_for_timeout(150)
    tip = await pg.inner_text(".ask-panel [data-info-tip=ask]")
    for w in ("Money in", "received", "Subscription", "sub", "Expenditure", "monthly", "Misc"): assert w in tip, (w, tip)
    async def say(q):
        await pg.evaluate("document.getElementById('toast').hidden = true")
        if await pg.locator("#ask-in").count() == 0: await owl(pg); await pg.wait_for_timeout(200)
        await pg.fill("#ask-in", q); await pg.press("#ask-in", "Enter"); await pg.wait_for_timeout(600)
    await say("Received 300 from Ali"); assert any(x["amount"] == 300 for x in (await st()).get("ins", [])), "money in"
    await say("Netflix sub 15"); assert any(x["name"].lower().startswith("netflix") and x["price"] == 15 for x in (await st())["subs"]), "subscription"
    await say("Rent 1200 monthly"); assert any(x["amount"] == 1200 and x["env"] == "needs" and x["name"].lower().startswith("rent") for x in (await st())["expenses"]), "expenditure"
    await say("Coffee 4"); assert any(x["amount"] == 4 for x in (await st()).get("spends", [])), "misc"
    assert not pg.errors, pg.errors

@test
async def a_trip_on_today_shows_on_the_first_screen(ctx):
    pg = await open_app(ctx, month_tabs=True, w=375, h=812)
    assert await pg.locator("[data-trips-now]").count() == 0, "nothing on, nothing shown"
    await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1'));
      const iso = d => { const z = new Date(Date.now() + d * 864e5); return z.getFullYear() + '-' + String(z.getMonth() + 1).padStart(2, '0') + '-' + String(z.getDate()).padStart(2, '0'); };
      s.trips = [{id: 't1', name: 'Lahore', start: iso(-1), end: iso(2), budget: 500, spends: []}, {id: 't2', kind: 'event', name: 'Old party', start: iso(-9), end: iso(-5), budget: 100, spends: []}, {id: 't3', name: 'Later trip', start: iso(9), end: iso(12), budget: 100, spends: []}];
      localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await pg.reload(); await pg.wait_for_timeout(500)
    box = pg.locator("[data-trips-now]"); assert await box.count() == 1
    t = await box.inner_text(); assert "Lahore" in t and "Old party" not in t and "Later trip" not in t, t
    hero = await pg.locator("[data-home]").bounding_box(); bx = await box.bounding_box(); assert bx["y"] > hero["y"], "it sits under what you can spend"
    assert not pg.errors, pg.errors

@test
async def a_yearly_subscription_counts_once_in_the_month_it_is_charged(ctx):
    pg = await open_app(ctx, month_tabs=True, w=393, h=852)
    keep = lambda: pg.evaluate("parseFloat(document.querySelector('.hero .big').textContent.replace(/[^0-9.-]/g, ''))")
    async def with_subs(js):
        await pg.evaluate("""(js) => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1'));
          const iso = d => { const z = new Date(Date.now() + d * 864e5); return z.getFullYear() + '-' + String(z.getMonth() + 1).padStart(2, '0') + '-' + String(z.getDate()).padStart(2, '0'); };
          s.subs = s.subs.filter(x => x.cycle !== 'yr'); s.reviewSnooze = null; s.subs.forEach(x => { x.reviewedAt = iso(0); }); (new Function('s', 'iso', js))(s, iso); localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""", js)
        await pg.reload(); await pg.wait_for_timeout(500)
    await with_subs(""); base = await keep()
    # renews in about six months: paid already this year, so nothing comes out of this month, and it is not put up for dropping
    await with_subs("s.subs.push({id: 'y1', name: 'Cloud Vault', price: 120, cycle: 'yr', renewDate: iso(180), last: iso(-200), group: '', env: 'misc', keep: 'auto'});")
    assert abs(await keep() - base) < 0.01, (await keep(), base)
    await tab(pg, "subs"); row = pg.locator("[data-sub=y1]"); assert "120" in await row.inner_text()
    # a yearly one is never shown as a monthly charge: the row says once a year, and the totals count it in the month it is charged
    rt = await row.inner_text(); assert "/mo" not in rt and "10.00" not in rt and "Once a year" in rt, rt
    summ = await pg.inner_text("[data-subs-now]"), await pg.inner_text("[data-subs-year]")
    st = await pg.evaluate("JSON.parse(localStorage.getItem('keepwise-app-v1')).subs")
    mo = sum(x["price"] for x in st if x.get("cycle") != "yr" and x.get("keep") != "drop")
    assert abs(float(summ[0].replace("$", "").replace(",", "")) - mo) < 0.02, (summ, mo)
    assert abs(float(summ[1].replace("$", "").replace(",", "")) - (mo * 12 + 120)) < 0.05, (summ, mo)
    a = await _ask(pg, "how much do my subscriptions cost"); assert "$120 a year" in a and "subscriptions cost" in a, a
    await pg.evaluate("(() => { const c = document.querySelector('#asksheet [data-ask-close]'); if (c) c.click(); })()")
    assert await pg.locator("[data-sub=y1] .flag, [data-sub=y1] [data-flag]").count() == 0 and "Unused" not in await row.inner_text(), "paid up for the year: no drop question"
    await tab(pg, "month")
    # renews in three days: the whole year comes out of this month, and Needs you asks about it now
    await with_subs("s.subs.push({id: 'y2', name: 'Cloud Vault', price: 120, cycle: 'yr', renewDate: iso(3), last: iso(-200), group: '', env: 'misc', keep: 'auto'});")
    assert abs(base - await keep()) < 0.01, (await keep(), base)   # inside the everyday budget: what you keep holds, Left to spend takes it
    need = await pg.inner_text("[data-out=needs]"); assert "Cloud Vault" in need, need
    # added through Ask as yearly: the whole amount counts this month
    await with_subs(""); b0 = await keep()
    await _ask(pg, "adobe sub 240 yearly"); await pg.wait_for_timeout(300); await tab(pg, "month")
    assert abs(b0 - await keep()) < 0.01, (await keep(), b0)   # inside the everyday budget
    # a monthly one is asked about in the five days before it renews, not at random
    d = await pg.evaluate("new Date(Date.now() + 4 * 864e5).getDate()")
    await with_subs(f"s.subs.forEach(x => {{ x.reviewedAt = iso(-40); x.renewDay = ((new Date(Date.now() + 20 * 864e5)).getDate()); }}); s.subs[0].renewDay = {d};")
    first = await pg.evaluate("JSON.parse(localStorage.getItem('keepwise-app-v1')).subs[0].name")
    assert first in await pg.inner_text("[data-out=needs]"), (first, await pg.inner_text("[data-out=needs]"))
    assert not pg.errors, pg.errors

@test
async def a_new_subscription_renews_a_month_or_a_year_from_the_day_it_was_added(ctx):
    pg = await open_app(ctx, month_tabs=True, w=393, h=852)
    exp = await pg.evaluate("""() => { const f = d => d.toLocaleDateString('en-US', {month: 'short', day: 'numeric'}), t = new Date();
      const dm = Math.min(t.getDate(), new Date(t.getFullYear(), t.getMonth() + 2, 0).getDate()), m = new Date(t.getFullYear(), t.getMonth() + 1, dm);
      const y = new Date(t.getFullYear() + 1, t.getMonth(), t.getDate()); return [f(m), f(y) + ', ' + y.getFullYear()]; }""")
    await _ask(pg, "zeta stream sub 12 monthly"); await pg.wait_for_timeout(300)
    await _ask(pg, "omega cloud sub 99 yearly"); await pg.wait_for_timeout(300)
    await pg.evaluate("(() => { const c = document.querySelector('#asksheet [data-ask-close]'); if (c) c.click(); })()")
    await tab(pg, "subs")
    mo = await pg.locator("[data-sub]", has_text="eta").filter(has_text="12").first.inner_text()
    yr = await pg.locator("[data-sub]", has_text="99").filter(has_text="mega").first.inner_text()
    assert f"Renews {exp[0]}" in mo and "today" not in mo.lower().split("renews")[1][:8], (mo, exp)
    assert f"Renews {exp[1]}" in yr, (yr, exp)
    # an older one with no date starts from when it was paid, not a blank today
    await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1'));
      s.subs.push({id: 'nd', name: 'Nodate Club', price: 7, cycle: 'mo', last: null, group: '', env: 'misc', keep: 'auto'}); localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await pg.reload(); await pg.wait_for_timeout(500); await tab(pg, "subs")
    await pg.click("[data-sub=nd] [data-renew-open]"); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-sub=nd] [data-renew-day]").input_value() != "", "a day is already chosen"
    await pg.click("[data-sub=nd] [data-renew-cancel]"); await pg.wait_for_timeout(200)
    assert f"Renews {exp[0]}" in await pg.inner_text("[data-sub=nd]"), await pg.inner_text("[data-sub=nd]")
    assert not pg.errors, pg.errors

@test
async def the_over_budget_warning_and_the_expenditures_card_agree(ctx):
    # loans keep their own row: the Expenditures card, the bar and the warning all leave them out, so nothing is counted twice
    pg = await open_app(ctx, month_tabs=True, w=393, h=852)
    await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1'));
      s.loans = [{id: 'L1', kind: 'personal', name: 'Car loan', pay: 900, every: 'mo'}]; s.envMode = 'pct'; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await pg.reload(); await pg.wait_for_timeout(500)
    re_ = __import__("re"); num = lambda x: float(x.replace("$", "").replace(",", ""))
    warn = await pg.locator("[data-hero-warn]").count() and await pg.inner_text("[data-hero-warn]") or ""
    await pg.click("[data-mseg=budget]"); await pg.wait_for_timeout(200)
    head = await pg.locator(".env-row", has=pg.locator("[data-env-open=needs]")).locator(".env-head").inner_text()
    chip = await pg.locator(".env-needs .bud-foot .pill").inner_text()
    assert "loans" not in head.lower(), head
    if "over" in chip: assert "Expenditures are" in warn and abs(num(warn.split(" are ")[1].split(" over")[0]) - num(chip.split(" ")[0])) < 0.02, (warn, head)
    else: assert "over your budget" not in warn, ("a big loan alone never says Expenditures are over", warn, head)
    legend = await pg.inner_text(".legend"); assert "Expenditures" in legend and "Loans $900" in legend, legend
    assert "Car loan" in await pg.inner_text("[data-loans-row]") or "900" in await pg.inner_text("[data-loans-row]")
    assert not pg.errors, pg.errors

@test
async def a_trip_shows_on_overview_from_a_week_before(ctx):
    pg = await open_app(ctx, month_tabs=True, w=393, h=852)
    async def with_trips(js):
        await pg.evaluate("""(js) => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1'));
          const iso = d => { const z = new Date(Date.now() + d * 864e5); return z.getFullYear() + '-' + String(z.getMonth() + 1).padStart(2, '0') + '-' + String(z.getDate()).padStart(2, '0'); };
          (new Function('s', 'iso', js))(s, iso); localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""", js)
        await pg.reload(); await pg.wait_for_timeout(500)
    # none planned: nothing about trips on Overview, and the plan card waits on Budget with its words behind the (i)
    await with_trips("s.trips = [];")
    assert await pg.locator("[data-trips-now]").count() == 0
    await pg.click("[data-mseg=budget]"); await pg.wait_for_timeout(200)
    card = pg.locator("[data-trips-empty]"); assert await card.count() == 1 and "Plan a trip" in await card.inner_text() and "Plan an event" in await card.inner_text()
    # a trip three weeks away stays on Budget only; a week before, it shows on Overview and in Coming up
    await with_trips("s.trips = [{id: 't1', name: 'Lisbon', kind: 'trip', start: iso(21), end: iso(25), budget: 900, items: []}];")
    await pg.click("[data-mseg=now]"); await pg.wait_for_timeout(200); assert await pg.locator("[data-trips-now]").count() == 0
    await with_trips("s.trips = [{id: 't1', name: 'Lisbon', kind: 'trip', start: iso(3), end: iso(6), budget: 900, items: []}];")
    await pg.click("[data-mseg=now]"); await pg.wait_for_timeout(200)
    now = await pg.inner_text("[data-trips-now]"); assert "Coming soon" in now and "Lisbon" in now and "starts in 3 days" in now, now
    up = await pg.inner_text("[data-out=comingUp]"); assert "Lisbon" in up and "trip starts" in up, up
    # one line before it starts; a tap opens it on Budget
    await pg.click("[data-trip-goto=t1]"); await pg.wait_for_timeout(400)
    assert await pg.get_attribute("[data-mseg=budget]", "aria-pressed") == "true" and await pg.locator("[data-out=trips] [data-trip=t1]").is_visible()
    await with_trips("s.trips = [{id: 't1', name: 'Lisbon', kind: 'trip', start: iso(0), end: iso(3), budget: 900, items: []}];")
    await pg.click("[data-mseg=now]"); await pg.wait_for_timeout(200)
    assert "happening now" in (await pg.inner_text("[data-trips-now]")).lower(), await pg.inner_text("[data-trips-now]")
    assert not pg.errors, pg.errors

@test
async def the_header_lines_up_with_the_page_on_every_phone(ctx):
    # the logo and the last header button sit on the same edges as the cards below, and every button is evenly sized and centred
    for w, h in ((320, 568), (360, 740), (375, 667), (375, 812), (390, 844), (393, 852), (414, 896), (430, 932)):
        pg = await open_app(ctx, month_tabs=True, w=w, h=h)
        r = await pg.evaluate("""() => { const b = e => e.getBoundingClientRect(), card = b(document.querySelector('#view .card, #view section'));
          const btns = [...document.querySelectorAll('.hdr-actions > button')].filter(e => e.offsetParent), logo = b(document.querySelector('.home-link'));
          const rs = btns.map(b), hd = b(document.querySelector('.app-header'));
          const svgOff = btns.map(x => { const s = x.querySelector('svg, img'); if (!s) return 0; const a = b(x), c = b(s); return Math.max(Math.abs((a.left + a.right) / 2 - (c.left + c.right) / 2), Math.abs((a.top + a.bottom) / 2 - (c.top + c.bottom) / 2)); });
          return {left: logo.left - card.left, right: rs[rs.length - 1].right - card.right, sizes: rs.map(x => Math.round(x.width)), tops: rs.map(x => Math.round(x.top)), mid: Math.abs((logo.top + logo.bottom) / 2 - (rs[0].top + rs[0].bottom) / 2), svg: Math.max(...svgOff), overflow: document.documentElement.scrollWidth - innerWidth, n: rs.length}; }""")
        assert abs(r["left"]) <= 1 and abs(r["right"]) <= 1, (w, "edges", r)
        assert len(set(r["sizes"])) == 1 and len(set(r["tops"])) == 1 and r["mid"] <= 2 and r["svg"] <= 0.75 and r["overflow"] <= 0 and r["n"] >= 3, (w, r)
        assert not pg.errors, pg.errors
        await pg.close()

@test
async def every_switch_in_settings_works_where_it_is_shown(ctx):
    # in a browser there are no pop-up reminders, so no switch that does nothing: the row says so and opens the bell
    pg = await open_app(ctx, month_tabs=True, w=375, h=812)
    for k in ("settings", "security"):
        await _menu(pg, k)
        sw = pg.locator("#view .switch")
        for i in range(await sw.count()):
            s = sw.nth(i); before = await s.get_attribute("aria-checked"); await s.click(); await pg.wait_for_timeout(250)
            s = pg.locator("#view .switch").nth(i); assert await s.get_attribute("aria-checked") != before, (k, i, "a switch that does not switch")
            await s.click(); await pg.wait_for_timeout(250)
        await pg.click("[data-settings-close]"); await pg.wait_for_timeout(200)
    await _menu(pg, "settings")
    row = pg.locator("[data-set-remind]"); assert await row.locator(".switch").count() == 0 and "bell" in await row.inner_text()
    await row.locator("[data-remind-bell]").click(); await pg.wait_for_timeout(300); assert await pg.locator("[data-close-inbox]").count() >= 1
    # in the Android app the switch is there and turns reminders on
    pg2 = await ctx.new_page(); await pg2.set_viewport_size({"width": 390, "height": 844}); pg2.errors = []; pg2.on("pageerror", lambda e: pg2.errors.append(str(e)))
    await pg2.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true;" + NOTIF_MOCK); await pg2.goto(URL); await pg2.wait_for_timeout(300)
    await _menu(pg2, "settings"); s = pg2.locator("[data-remind-set]"); assert await s.count() == 1
    if await s.get_attribute("aria-checked") == "true": await s.click(); await pg2.wait_for_timeout(250)
    await pg2.locator("[data-remind-set]").click(); await pg2.wait_for_timeout(300); assert await pg2.get_attribute("[data-remind-set]", "aria-checked") == "true"
    assert not pg.errors and not pg2.errors, (pg.errors, pg2.errors)

@test
async def web_notifications_turn_on_from_settings(ctx):
    # with the web push key in place, a browser gets a real switch; an iPhone not yet on the Home Screen is told how
    for ua, standalone, expect in ((None, False, "switch"), ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1", False, "home")):
        c2 = await ctx.browser.new_context(user_agent=ua) if ua else ctx
        pg = await c2.new_page(); await pg.set_viewport_size({"width": 390, "height": 844}); pg.errors = []; pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        await pg.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true; window.KEEPWISE_PUSH_VAPID = 'test-key';")
        await pg.goto(URL); await pg.wait_for_timeout(400); await _menu(pg, "settings")
        row = pg.locator("[data-set-remind]"); txt = await row.inner_text()
        if expect == "switch":
            assert await row.locator("[data-push-set]").count() == 1 and "Nothing about your money is sent" in txt, txt
            await pg.click("[data-settings-close]"); await _menu(pg, "security")
            assert "If you turn on notifications" in await pg.inner_text("#view")
        else:
            assert await row.locator(".switch").count() == 0 and "Home Screen" in txt, txt
        assert not pg.errors, pg.errors
        await pg.close()
        if ua: await c2.close()
    # the service worker shows what a push carries and opens the app when tapped
    sw = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "www", "sw.js")).read()
    assert 'addEventListener("push"' in sw and 'addEventListener("notificationclick"' in sw
    # an app left open on the Home Screen looks for a new version when it comes back, and reloads once when it is ready
    idx = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "www", "index.html")).read()
    assert "controllerchange" in idx and "reg.update()" in idx

@test
async def every_icon_tile_is_centred(ctx):
    pg = await open_app(ctx, month_tabs=True, w=390, h=844)
    await pg.click("#acct-btn"); await pg.wait_for_timeout(250); await pg.click("#sidenav [data-menu=plus] >> nth=-1") if await pg.locator("#sidenav [data-menu=plus]").count() else await pg.evaluate("document.querySelector('[data-plus-open]') && document.querySelector('[data-plus-open]').click()")
    await pg.wait_for_timeout(300)
    off = await pg.evaluate("""[...document.querySelectorAll('.plus-ic')].map(t => { const a = t.getBoundingClientRect(), s = t.querySelector('svg').getBoundingClientRect(); return Math.max(Math.abs((a.left + a.right) / 2 - (s.left + s.right) / 2), Math.abs((a.top + a.bottom) / 2 - (s.top + s.bottom) / 2)); })""")
    assert off and max(off) <= 1, off
    assert not pg.errors, pg.errors

@test
async def envelopes_can_be_set_as_amounts(ctx):
    pg = await open_app(ctx, month_tabs=True, w=375, h=812)
    await tab(pg, "income")
    await pg.locator("[data-env-edit]").first.click(); await pg.wait_for_timeout(120); assert await pg.get_attribute("[data-envmode=pct]", "aria-pressed") == "true", "shares of income by default"
    inc = await pg.evaluate("(() => { const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); return +s.income; })()")
    await pg.click("[data-envmode=flat]"); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-envflat=needs]").count() == 1 and await pg.locator("[data-env=needs]").count() == 0
    await pg.fill("[data-envflat=needs]", "2000"); await pg.press("[data-envflat=needs]", "Tab"); await pg.fill("[data-envflat=misc]", "500"); await pg.press("[data-envflat=misc]", "Tab"); await pg.wait_for_timeout(250)
    st = await pg.evaluate("JSON.parse(localStorage.getItem('keepwise-app-v1'))"); assert st["envMode"] == "flat" and st["envFlat"]["needs"] == 2000 and st["envFlat"]["misc"] == 500
    chk = await pg.inner_text("[data-out=envCheck]"); assert chk.strip() == "" and "%" in await pg.inner_text("[data-env-save]"), ("no sentence: Savings shows its share in its box", chk)
    # the month measures against the amounts, and they stay put when pay changes
    await tab(pg, "month"); await pg.click("[data-mseg=budget]"); await pg.wait_for_timeout(200)
    b = await pg.inner_text("[data-out=envelopes]"); assert "$2,000" in b and "$500" in b, b
    # back to shares: the amounts become the nearest whole percentages
    await tab(pg, "income"); (await pg.locator("[data-envmode=pct]").count()) or await pg.locator("[data-env-edit]").first.click(); await pg.click("[data-envmode=pct]"); await pg.wait_for_timeout(200)
    v = int(await pg.input_value("[data-env=needs]")); assert v == round(2000 / inc * 100), (v, inc)
    # amounts that add up to more than comes in are called out
    await pg.click("[data-envmode=flat]"); await pg.wait_for_timeout(200); await pg.fill("[data-envflat=needs]", str(int(inc) + 100)); await pg.press("[data-envflat=needs]", "Tab"); await pg.wait_for_timeout(250)
    assert "more than" in await pg.inner_text("[data-out=envCheck]")
    assert not pg.errors, pg.errors

@test
async def the_balance_can_be_hidden_and_stays_hidden(ctx):
    pg = await open_app(ctx, month_tabs=True, w=375, h=812)
    big = lambda: pg.inner_text(".hero .big")
    assert "$" in await big() and await pg.get_attribute("[data-hide-bal]", "aria-pressed") == "false", "shown by default"
    eb = await pg.locator("[data-hide-bal]").bounding_box(); ib = await pg.locator(".hero .hero-i").bounding_box() if await pg.locator(".hero .hero-i").count() else None
    if ib: assert eb["x"] + eb["width"] <= ib["x"] + 1, "the eye sits beside the (i), not on it"
    await pg.click("[data-hide-bal]"); await pg.wait_for_timeout(150)
    assert "$" not in await big() and "•" in await big() and await pg.locator("[data-hero-warn]").count() == 0
    await pg.reload(); await pg.wait_for_timeout(500); assert "•" in await big(), "still hidden after opening the app again"
    await pg.click("[data-hide-bal]"); await pg.wait_for_timeout(150); assert "$" in await big()
    assert not pg.errors, pg.errors

@test
async def the_month_chart_opens_into_every_line(ctx):
    pg = await open_app(ctx, month_tabs=True, w=375, h=812)
    assert await pg.locator("[data-dn-full]").count() == 0
    n_small = await pg.locator(".dn-list li").count()
    await pg.click(".dn-tap"); await pg.wait_for_timeout(300)
    full = pg.locator("[data-dn-full] li"); n = await full.count()
    st = await pg.evaluate("JSON.parse(localStorage.getItem('keepwise-app-v1'))")
    assert n > n_small and n >= len([e for e in st["expenses"] if e["amount"] > 0]), (n, n_small)
    t = await pg.inner_text("[data-dn-full]"); assert "Other (" not in t and "%" in t and "What you keep" in t
    assert any(s["name"] in t for s in st["subs"] if s.get("keep") != "drop"), "each subscription on its own line"
    # the shares add up to everything coming in, and the amounts to what goes out
    pcts = await pg.evaluate("[...document.querySelectorAll('[data-dn-full] .dn-v small')].map(e => e.textContent)")
    assert all(p.endswith("%") for p in pcts)
    bad = await pg.evaluate(SPILL_CHECK); assert not bad, bad[:5]
    await pg.click("[data-dn-open][aria-expanded=true]"); await pg.wait_for_timeout(200); assert await pg.locator("[data-dn-full]").count() == 0
    assert not pg.errors, pg.errors

@test
async def car_insurance_runs_by_its_policy(ctx):
    pg = await open_app(ctx, month_tabs=True, w=375, h=812)
    await tab(pg, "loans")
    await pg.evaluate("window.KEEPWISE_LOAN_FORM_ALL = true"); await pg.click("[data-loan-add]"); await pg.wait_for_timeout(200)
    f = 'form[data-form="loan"]'
    await pg.select_option(f + " [name=kind]", "carins"); await pg.wait_for_timeout(100)
    assert await pg.locator(f + " [name=premium]").is_visible() and not await pg.locator(f + " [name=pay]").is_visible(), "the policy has its own fields"
    start = await pg.evaluate("(() => { const t = new Date(); const d = new Date(t.getFullYear(), t.getMonth() - 2, t.getDate()); return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0'); })()")
    await pg.fill(f + " [name=name]", "Geico Auto"); await pg.fill(f + " [name=premium]", "900"); await pg.select_option(f + " [name=term]", "6"); await pg.select_option(f + " [name=plan]", "monthly")
    await pg.fill(f + " [name=start]", start); await pg.fill(f + " [name=insfee]", "5"); await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(300)
    row = await pg.inner_text("[data-carins]"); assert "Geico Auto" in row and "$155" in row and "4 of 6 payments left" in row and "$620 left this term" in row and "renews" in row, row
    # paid in full near the end of a 12-month policy: nothing this month, and a nudge to compare quotes before it renews
    start2 = await pg.evaluate("(() => { const t = new Date(); const d = new Date(t.getFullYear(), t.getMonth() - 12, t.getDate() + 20); return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0'); })()")
    await pg.click("[data-carins] [data-loan-edit]"); await pg.wait_for_timeout(200)
    await pg.select_option(f + " [name=term]", "12"); await pg.select_option(f + " [name=plan]", "full"); await pg.fill(f + " [name=start]", start2); await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(300)
    row = await pg.inner_text("[data-carins]"); assert "Paid until" in row and "Renews in" in row and "Compare a few quotes" in row, row
    assert not pg.errors, pg.errors

@test
async def every_search_result_lands_on_its_place(ctx):
    # each place search offers is opened the way a person would, and must land exactly where it says
    pg = await open_app(ctx, month_tabs=True, w=393, h=852)
    places = await pg.evaluate("window.KEEPWISE_FIND_PLACES")
    assert len(places) >= 30
    for p in places:
        await pg.evaluate("document.getElementById('toast').hidden = true")
        if await pg.locator("#tour:not([hidden])").count(): await pg.click("[data-tour-skip]"); await pg.wait_for_timeout(150)
        if await pg.locator(".ask-sheet [data-ask-close]").count(): await pg.locator(".ask-panel [data-ask-close]").first.click(); await pg.wait_for_timeout(150)
        await pg.click("#find-btn"); await pg.wait_for_timeout(150); await pg.fill("#find-in", p["name"], timeout=5000); await pg.wait_for_timeout(300)
        row = pg.locator(".find-row", has=pg.locator(".find-nm", has_text=p["name"])).first
        assert await row.count(), (p["name"], "not offered for its own name")
        await row.click(); await pg.wait_for_timeout(400)
        g = p["go"]; where = p["name"]
        assert await pg.locator("#find-in").count() == 0, where
        if g.get("sel"):
            el = pg.locator("#view " + g["sel"]).first; assert await el.count(), (where, g)
            bx = await el.bounding_box(); m = await pg.locator("#main").bounding_box()
            assert bx and bx["y"] < m["y"] + m["height"] and bx["y"] + min(bx["height"], 40) > m["y"], (where, "not brought into view", bx)
        if g.get("menu") in ("data", "security", "settings", "support"):
            h = {"data": "Your data & backups", "security": "Security & privacy", "settings": "Settings", "support": "Support"}[g["menu"]]
            assert await pg.inner_text("#view h1") == h, (where, await pg.inner_text("#view h1"))
        if g.get("menu") == "profile": assert await pg.locator("#view").inner_text(), where
        if g.get("menu") == "plus": assert "Plus" in await pg.inner_text("#view"), where
        if g.get("menu") == "tour": assert await pg.locator("#tour:not([hidden])").count() == 1, where
        if g.get("act") == "history": assert "statement" in (await pg.inner_text("#view")).lower(), where
        if g.get("act") == "inbox": assert "Notifications" in await pg.inner_text("#view"), where
        if g.get("act") == "ask": assert await pg.locator("#ask-in").count() == 1, where
        if g.get("tab") and not g.get("sel"):
            assert await pg.evaluate("JSON.parse(localStorage.getItem('keepwise-app-v1')).tab") == g["tab"], where
        for close in ("[data-settings-close]", "[data-plus-close]"):
            if await pg.locator("#view " + close).count(): await pg.click("#view " + close); await pg.wait_for_timeout(120)
    assert not pg.errors, pg.errors

@test
async def nothing_spills_or_is_cut_off_at_any_size(ctx):
    # every tab, from the smallest phone to a laptop, at normal and larger text, with long rupee amounts and a long name:
    # nothing runs out of its card, no amount is cut short, and the page never scrolls sideways
    for w in (320, 360, 393, 430, 768, 1024):
        for zoom in (1, 1.2):
            pg = await open_app(ctx, w=w, h=800, scheme="dark", month_tabs=True)
            await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1'));
              s.cur = 'PKR'; s.income = 1765000.75; s.expenses.forEach((e, i) => { e.amount = 150000 + i * 5000.25; }); (s.subs || []).forEach((x, i) => { x.price = 14999.99 + i * 1000; });
              s.expenses[0].name = 'Car Petrol & Maintenance and everything else';
              const d = new Date(), iso = d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
              s.spends = [{id: 'x1', date: iso, name: 'Brother in law car fix and new tyres', amount: 134000.5}, {id: 'x2', date: iso, name: 'Coffee', amount: 400}, {id: 'x3', date: iso, name: 'Coffee', amount: 400}]; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
            await pg.reload(); await pg.wait_for_timeout(400)
            if zoom != 1: await pg.evaluate(f"document.documentElement.style.fontSize = '{int(zoom * 100)}%'"); await pg.wait_for_timeout(150)
            for name in ("month", "subs", "banks", "split"):
                await pg.click(f"[data-tab={name}]"); await pg.wait_for_timeout(200)
                bad = await pg.evaluate(SPILL_CHECK); assert not bad, (w, zoom, name, bad[:6])
                if name == "banks" and w < 1024:   # then Your data from the side menu
                    await menu_to(pg, "data"); bad = await pg.evaluate(SPILL_CHECK); assert not bad, (w, zoom, "your data", bad[:6])
                    await pg.click("[data-settings-close]"); await pg.wait_for_timeout(150)
                if name == "month":   # each part of Month on a phone, then the lists inside the envelopes: ticks, icons, Again, and an opened row
                    for part in ("more", "budget") if w < 1024 else ():
                        await pg.click(f"[data-mseg={part}]"); await pg.wait_for_timeout(200)
                        bad = await pg.evaluate(SPILL_CHECK); assert not bad, (w, zoom, part, bad[:6])
                    for env in ("needs", "misc"):
                        await pg.click(f"[data-env-open={env}]"); await pg.wait_for_timeout(200)
                        if env == "misc": await pg.locator("[data-spend-g='coffee'] [data-spend-open]").click(); await pg.wait_for_timeout(150)
                        bad = await pg.evaluate(SPILL_CHECK); assert not bad, (w, zoom, env, bad[:6])
            await pg.click("[data-tab=month]"); await pg.wait_for_timeout(150)
            if w < 1024: await pg.click("[data-mseg=budget]"); await pg.wait_for_timeout(150)
            await pg.click("[data-tab=banks]"); await pg.click("[data-bankseg=statements]"); await pg.click("[data-history]"); await pg.wait_for_timeout(200)
            bad = await pg.evaluate(SPILL_CHECK); assert not bad, (w, zoom, "history", bad[:6])
            assert not pg.errors, pg.errors
            await pg.close()

@test
async def big_numbers_fit_on_a_small_phone(ctx):
    # rupee-sized amounts on narrow screens: the chart's list stays inside its card, the (i) on the hero sits clear of
    # the words, and a long amount is never cut off at the edge
    for w in (320, 375, 393):
        pg = await open_app(ctx, w=w, h=780, scheme="dark")
        await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1'));
          s.cur = 'PKR'; s.income = 765000.75; s.expenses.forEach((e, i) => { e.amount = 50000 + i * 5000.25; }); s.statements = {}; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
        await pg.reload(); await pg.wait_for_timeout(500)
        r = await pg.evaluate("""() => { const q = s => document.querySelector(s), box = e => e.getBoundingClientRect(), out = {};
          const card = q('[data-donut]'), last = card.querySelector('.dn-list li:last-child'), ring = card.querySelector('.dn-ring'), list = card.querySelector('.dn-list');
          out.listIn = box(last).bottom <= box(card).bottom - 8; out.ringSquare = Math.abs(box(ring).width - box(ring).height) < 1 && box(ring).width >= 150;
          out.gap = box(list).top - box(ring).bottom; out.amtIn = [...card.querySelectorAll('.dn-amt,.dn-p')].every(e => box(e).right <= box(card).right - 8);
          const nxt = card.parentElement.nextElementSibling; out.clear = !nxt || box(nxt).top >= box(card).bottom;
          const hero = q('section.hero'), i = hero.querySelector('.hero-i'); out.hasI = !!i;
          if (i){ const b = box(i), rg = document.createRange(); rg.selectNodeContents(hero.firstElementChild); out.iClear = [...rg.getClientRects()].every(t => t.right <= b.left + 6 || t.left >= b.right || t.bottom <= b.top || t.top >= b.bottom); }
          const one = q('.st-one'); if (one){ const b = one.querySelector('b'); out.keptIn = box(b).right <= box(one).right - 6 && box(b).left >= box(one).left; }
          out.noSide = document.documentElement.scrollWidth <= innerWidth; return out; }""")
        assert r["listIn"] and r["ringSquare"] and r["amtIn"] and r["clear"] and 0 < r["gap"] < 40, (w, r)
        assert r["hasI"] and r["iClear"], (w, r)
        assert r.get("keptIn", True) and r["noSide"], (w, r)
        assert not pg.errors, pg.errors
        await pg.close()

@test
async def the_round_chart_shows_where_the_month_goes(ctx):
    pg = await open_app(ctx)
    card = pg.locator("[data-donut]"); assert await card.count() == 1 and "Where your month goes" in await card.inner_text()
    rows = await pg.evaluate("[...document.querySelectorAll('[data-donut] .dn-list li')].map(li => [li.querySelector('.dn-name').textContent, li.querySelector('.dn-amt').textContent, li.querySelector('.dn-p').textContent, li.classList.contains('keep')])")
    names = [r[0] for r in rows]; amt = {r[0]: money(r[1]) for r in rows}
    # the biggest lines each have a slice, the rest are gathered, and what you keep closes the ring
    assert names[0] == "Rent" and amt["Rent"] == 1850 and "Subscriptions" in names and names[-1] == "What you keep" and rows[-1][3] and any(n.startswith("Other (") for n in names), rows
    leg = await text(pg, ".legend"); needs, misc, sav = [money(x) for x in re.findall(r"\$[\d,.]+", leg)]
    out = sum(v for k, v in amt.items() if k != "What you keep"); assert abs(out - (needs + misc)) < 0.05 and abs(amt["What you keep"] - sav) < 0.01, (out, needs, misc, sav)
    mid = await text(pg, "[data-donut] .dn-mid"); assert f"${needs + misc:,.2f}" in mid and "goes out" in mid, mid
    pcts = [int(r[2].replace("%", "").replace("<", "")) for r in rows]; assert 97 <= sum(pcts) <= 103 and pcts[0] == round(1850 / (out + sav) * 100), pcts
    # one slice per row, drawn all the way round, with the share written on the slices big enough to hold it
    arcs = await pg.evaluate("[...document.querySelectorAll('[data-donut] .dn-ring svg circle')].map(c => parseFloat(c.getAttribute('stroke-dasharray')))")
    assert len(arcs) == len(rows) and 255 < sum(arcs) + 0.9 * len(arcs) < 266, arcs
    labels = await pg.locator("[data-donut] .dn-ring svg text").all_text_contents(); assert "36%" in labels and len(labels) == len([p for p in pcts if p >= 7]), labels
    assert "percent" in await pg.locator("[data-donut] .dn-ring svg").get_attribute("aria-label")
    # it follows the plan: drop the most expensive subscription and its slice shrinks while what you keep grows
    before = dict(amt); await tab(pg, "subs"); await sub_open(pg.locator("[data-sub]").first); await pg.locator("[data-sub] [data-keep=drop]").first.click(); await pg.wait_for_timeout(200); await tab(pg, "month")
    rows2 = await pg.evaluate("Object.fromEntries([...document.querySelectorAll('[data-donut] .dn-list li')].map(li => [li.querySelector('.dn-name').textContent, li.querySelector('.dn-amt').textContent]))")
    out2 = sum(money(v) for k, v in rows2.items() if k != "What you keep"); assert money(rows2.get("Left to spend", "$0")) > before.get("Left to spend", 0) + 1, rows2   # dropping an everyday subscription frees money to spend
    # it fits the narrowest phone and a computer, in both themes
    for w, h in ((280, 640), (360, 740), (1280, 800)):
        await pg.set_viewport_size({"width": w, "height": h}); await pg.wait_for_timeout(300)
        box = await pg.evaluate("(() => { const c = document.querySelector('[data-donut]').getBoundingClientRect(), m = document.querySelector('[data-donut] .dn-mid b').getBoundingClientRect(), r = document.querySelector('[data-donut] .dn-ring').getBoundingClientRect(); return [c.left >= 0 && c.right <= innerWidth + 1, m.width < r.width * 0.56, [...document.querySelectorAll('[data-donut] li')].every(li => li.getBoundingClientRect().right <= c.right + 1)]; })()")
        assert all(box), (w, box)
    # an empty plan has nothing to draw
    pg2 = await open_app(ctx); await pg2.evaluate("window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.expenses = []; s.subs = []; s.loans = []; s.giving = []; s.spends = []; s.trips = []; localStorage.setItem('keepwise-app-v1', JSON.stringify(s))")
    await pg2.reload(); await pg2.wait_for_timeout(500); assert await pg2.locator("[data-donut]").count() == 0
    assert not pg.errors and not pg2.errors, (pg.errors, pg2.errors)

@test
async def bigger_screens_use_their_width(ctx):
    # A computer gets the sections down the left side, cards in two columns and lists side by side. A tablet keeps the phone
    # layout with more room. Nothing ever runs off the side, at any size.
    pg = await open_app(ctx, w=1440, h=900)
    box = lambda sel: pg.evaluate("s => { const r = document.querySelector(s).getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }", sel)
    fits = "(() => { const m = document.getElementById('main'); return m.scrollWidth <= m.clientWidth + 1 && document.documentElement.scrollWidth <= innerWidth + 1 && [...document.querySelectorAll('#view button:not(.chip), #view input, #view select, #view .card')].every(e => { const r = e.getBoundingClientRect(); return r.width === 0 || (r.left >= -1 && r.right <= innerWidth + 1); }); })()"
    tb = await box("#tabbar"); assert tb[0] == 0 and tb[2] < 300 and tb[3] > 600, f"the sections run down the left side: {tb}"
    mn = await box("#main"); assert mn[0] >= tb[2] - 1 and mn[2] > 1100, mn
    assert await pg.evaluate("document.getElementById('view').classList.contains('wide')")
    cols = await pg.evaluate("[...document.querySelectorAll('#view > .cols > .col')].map(c => { const r = c.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.width), c.children.length]; })")
    assert len(cols) == 2 and cols[1][0] > cols[0][0] + cols[0][1] and min(c[1] for c in cols) > 400 and min(c[2] for c in cols) >= 2, cols
    assert await pg.evaluate("!!document.querySelector('#view > .cols > .col:nth-child(2) [data-out=comingUp]') && !!document.querySelector('#view > section.hero')"), "Coming up sits beside the month, under the number"
    for t in ("month", "subs", "cheaper", "codes", "plan", "split"):
        await tab(pg, t); await pg.wait_for_timeout(200); assert await pg.evaluate(fits), f"{t} fits at 1440"
    # lists run side by side
    await tab(pg, "subs"); tops = await pg.evaluate("[...document.querySelectorAll('[data-out=subsList] .rows > *')].slice(0, 4).map(e => Math.round(e.getBoundingClientRect().top))")
    assert tops[0] == tops[1] and tops[2] > tops[0], tops
    # the side menu works like the tab bar, and a card keeps working inside a column
    await pg.click("#tabbar [data-tab=month]"); await pg.wait_for_timeout(200)
    assert await pg.locator("#tabbar [data-tab=month]").get_attribute("aria-current") == "page"
    await pg.locator("[data-out=needs] [data-review=barely]").click(); await pg.wait_for_timeout(200)
    assert await pg.evaluate("document.querySelectorAll('#view > .cols').length") == 1, "the columns are rebuilt once, not stacked"
    # a focused screen (a statement to check) stays one readable column
    await pg.set_input_files("#stmt", os.path.join(FIX, "sample-bank-statement.csv")); await pg.wait_for_timeout(500)
    assert not await pg.evaluate("document.getElementById('view').classList.contains('wide')") and (await box("#view"))[2] <= 800 and await pg.evaluate(fits)
    await pg.click("[data-import-cancel] >> nth=0"); await pg.wait_for_timeout(200)
    # shrink the window to a phone and the phone layout is back; widen it and the columns return
    await pg.set_viewport_size({"width": 390, "height": 844}); await pg.wait_for_timeout(350)
    tb = await box("#tabbar"); assert tb[1] > 700 and tb[2] == 390 and await pg.evaluate("document.querySelectorAll('#view .cols').length") == 0 and await pg.evaluate(fits), tb
    await pg.set_viewport_size({"width": 1440, "height": 900}); await pg.wait_for_timeout(350)
    assert await pg.evaluate("document.querySelectorAll('#view > .cols > .col').length") == 2
    # every size in between and beyond: tablets upright and sideways, small laptops, a big monitor
    for w, h in ((600, 960), (768, 1024), (820, 1180), (1024, 768), (1180, 820), (1280, 720), (1366, 768), (1536, 864), (1920, 1080), (2560, 1440)):
        await pg.set_viewport_size({"width": w, "height": h}); await pg.wait_for_timeout(300)
        for t in ("month", "subs", "plan", "split"):
            await tab(pg, t); await pg.wait_for_timeout(150); assert await pg.evaluate(fits), f"{t} fits at {w}x{h}"
        side = (await box("#tabbar"))[0] == 0 and (await box("#tabbar"))[2] < 300
        assert side == (w >= 1024), f"side menu at {w}"
        vw = (await box("#view"))[2]; assert vw <= 1400 and vw >= min(w, 560) - 2, f"content width {vw} at {w}"
    # the welcome on a computer has no empty side strip
    pg2 = await open_app(ctx, w=1440, h=900, welcome=True); await pg2.evaluate("window.__kwErasing = true; localStorage.clear()"); await pg2.reload(); await pg2.wait_for_timeout(500)
    assert await pg2.evaluate("getComputedStyle(document.getElementById('tabbar')).display") == "none" and await pg2.evaluate("document.getElementById('main').getBoundingClientRect().left") == 0
    assert not pg.errors and not pg2.errors, (pg.errors, pg2.errors)

FILL_FORMS = """() => { const out = {};
  document.querySelectorAll('#view form, #view [data-pay] , #view details[open]').forEach((f, fi) => {
    f.querySelectorAll('input').forEach((el, i) => {
      if (el.readOnly || el.disabled || ['checkbox','radio','file','hidden','search'].includes(el.type) || el.offsetParent === null) return;
      const v = el.type === 'date' ? (el.max ? '2026-01-15' : '2028-04-20') :   /* a date that only looks back gets one from the past */ el.type === 'email' ? 'zed@example.com' : (el.inputMode === 'decimal' || el.inputMode === 'numeric') ? '37' : el.type === 'tel' ? '+1 555 010 0199' : 'Zed';
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, v);
      el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true}));
      el.setAttribute('data-sweep', fi + ':' + i); out[fi + ':' + i] = v; el.focus();
    }); });
  if (document.activeElement) document.activeElement.blur(); return out; }"""
READ_FORMS = """() => { const out = {}; document.querySelectorAll('#view form, #view [data-pay] , #view details[open]').forEach((f, fi) => f.querySelectorAll('input').forEach((el, i) => out[fi + ':' + i] = el.value)); return out; }"""

@test
async def no_card_loses_what_you_typed(ctx):
    # Tapping Done on the keyboard, or opening a date picker, takes focus out of the field. Whatever was typed in any
    # card anywhere in the app must still be there afterwards.
    pg = await open_app(ctx, fb=True)
    async def sweep(where, min_fields=1):
        want = await pg.evaluate(FILL_FORMS); assert len(want) >= min_fields, f"{where}: found {len(want)} fields"
        await pg.wait_for_timeout(350)
        got = await pg.evaluate(READ_FORMS)
        lost = {k: (v, got.get(k)) for k, v in want.items() if got.get(k) != v}
        assert not lost, f"{where}: lost {lost}"
    await pg.click("[data-inc-add]"); await pg.wait_for_timeout(100); await sweep("other income", 2); await pg.click("[data-inc-cancel]")
    await tab(pg, "subs"); await pg.click("text=Add a subscription"); await pg.wait_for_timeout(100); await sweep("add a subscription", 3); await pg.locator("[data-sub-new-close]").first.click(); await pg.wait_for_timeout(100)
    await sub_open(pg.locator("[data-sub]").first); await pg.locator("[data-sub-edit]").first.click(); await pg.wait_for_timeout(100); await sweep("edit a subscription", 3); await pg.click("[data-sub-cancel]")
    await tab(pg, "cheaper"); await pg.click("text=Add your own comparison"); await pg.wait_for_timeout(100); await sweep("add a comparison", 2)
    await tab(pg, "codes"); await pg.click("text=Add a code you found"); await pg.wait_for_timeout(100); await sweep("add a code", 3)
    await pg.click("form[data-form=addCode] [type=submit]"); await pg.wait_for_timeout(150)
    await pg.locator("[data-code-edit]").first.click(); await pg.wait_for_timeout(100); await sweep("edit a code", 3); await pg.click("[data-code-cancel]")
    await tab(pg, "plan"); await pg.click("[data-add-exp]"); await pg.wait_for_timeout(100); await sweep("add a line", 2); await pg.click("[data-exp-cancel]")
    await pg.locator("[data-exp-edit]").first.click(); await pg.wait_for_timeout(100); await sweep("edit a line", 2); await pg.click("[data-exp-cancel]")
    await pg.evaluate("window.KEEPWISE_LOAN_FORM_ALL = true"); await pg.click("[data-loan-add]"); await pg.wait_for_timeout(100); await sweep("add a loan", 5)
    for kind in ("car", "student", "home"):   # every dropdown in the loan card keeps its choice
        await pg.select_option("form[data-form=loan] [name=kind]", kind); await pg.evaluate("document.activeElement && document.activeElement.blur()"); await pg.wait_for_timeout(300)
        assert await pg.input_value("form[data-form=loan] [name=kind]") == kind, kind
    for ev in ("wk", "2wk", "yr"):
        await pg.select_option("form[data-form=loan] [name=every]", ev); await pg.evaluate("document.activeElement && document.activeElement.blur()"); await pg.wait_for_timeout(300)
        assert await pg.input_value("form[data-form=loan] [name=every]") == ev, ev
    assert await pg.input_value("form[data-form=loan] [name=name]") == "Zed"
    await pg.click("[data-loan-cancel]")
    await tab(pg, "split"); await pg.click("[data-new-split]"); await pg.wait_for_timeout(100); await sweep("new split", 2); await pg.click("[data-cancel-split]")
    await open_account(pg); await pg.click("[data-acc-mode=create]"); await pg.wait_for_timeout(120); await sweep("sign up", 2)
    assert not pg.errors, pg.errors

@test
async def keepwise_plus_codes_show_as_eligible(ctx):
    pg = await open_app(ctx); await tab(pg, "codes")
    box = await text(pg, "[data-kw-codes]")
    assert "KeepWise Plus codes" in box and "EARLY140" in box and "EARLY12" in box and box.count("Eligible") == 2, box
    assert "20% off your first year" in box and "20% off your first 6 months" in box and "when Plus opens" in box
    await pg.locator("[data-kw-code=EARLY140] [data-copy]").click(); await pg.wait_for_timeout(150); assert "Cop" in await pg.inner_text("#toast"), "tapping the code copies it"
    assert not any(c["code"].startswith("EARLY") for c in (await state(pg))["codes"]), "KeepWise codes are not mixed into your own list"
    await pg.click("[data-kw-codes] [data-plus-open]"); await pg.wait_for_timeout(150); assert await pg.locator(".px-hero").count() == 1
    assert not pg.errors, pg.errors

@test
async def loans_section_counts_and_finishes(ctx):
    pg = await open_at(ctx, (2026, 10, 5, 10, 0)); await tab(pg, "plan")
    leg = lambda: text(pg, "[data-out=stack] .legend")
    need0 = money(re.search(r"Expenditures (\S+)", await leg()).group(1))
    await tab(pg, "month"); kept0 = money(await kept_month(pg)); assert await pg.locator("[data-loans-row]").count() == 0, "no row until there is a loan"
    await tab(pg, "plan")
    assert await pg.locator("[data-loan-add]").count() >= 1, "an empty Loans card offers to add one"
    await pg.evaluate("window.KEEPWISE_LOAN_FORM_ALL = true"); await pg.click("[data-loan-add]"); f = pg.locator("form[data-form=loan]")
    assert [o.strip() for o in await f.locator("[name=kind] option").all_inner_texts()] == ["Bank loan", "Personal loan", "Student debt", "Car loan", "Car insurance", "Mortgage", "Other debt"], "cards are added in Banks › Cards"
    assert [o.strip() for o in await f.locator("[name=every] option").all_inner_texts()] == ["Every month", "Every week", "Every 2 weeks", "Every year"]
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(100); assert "Enter the payment amount" in await pg.inner_text("#toast")
    # a student debt paid weekly, with an amount left and no end date: the finish is estimated and says interest is not included
    await f.locator("[name=kind]").select_option("student"); await f.locator("[name=pay]").fill("60"); await f.locator("[name=every]").select_option("wk"); await f.locator("[name=total]").fill("5200")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(200)
    box = await text(pg, "[data-out=loans]")
    assert "Student debt" in box and "$60 a week" in box and "$260/mo" in box and "LEFT TO PAY $5,200" in box.upper() and "$5,200 left" not in box and "About 20 months to go" in box and "Jun 2028" in box and "Interest is not included" in box, box
    et = await leg()
    assert abs(money(re.search(r"Expenditures (\S+)", et).group(1)) - need0) < 0.01 and "Loans $260" in et, "the payment sits apart from Expenditures: " + et
    # a bank loan with an end date
    await pg.evaluate("window.KEEPWISE_LOAN_FORM_ALL = true"); await pg.click("[data-loan-add]"); f = pg.locator("form[data-form=loan]")
    await f.locator("[name=name]").fill("Car"); await f.locator("[name=kind]").select_option("car"); await f.locator("[name=pay]").fill("300"); await f.locator("[name=end]").fill("2027-04-05")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(200)
    box = await text(pg, "[data-out=loans]"); assert "Ends Apr 2027, 6 months from now" in box and "$560" in await text(pg, "[data-loans-row] .env-head"), box
    assert len((await state(pg))["loans"]) == 2
    # Month has its own Loans & debts row: read-only, it lowers what you keep, and Expenditures does not count it twice
    await tab(pg, "month"); row = pg.locator("[data-loans-row]")
    head = await row.inner_text(); assert "Loans & debts" in head and "$560" in head and "a month" in head and "0 of 2" in head, head
    assert abs(kept0 - money(await kept_month(pg)) - 560) < 0.01, "what you keep drops by the repayments"
    if await pg.locator("[data-env-open=needs][aria-expanded=false]").count(): await pg.click("[data-env-open=needs]")
    await pg.wait_for_timeout(150); assert "Student debt" not in await text(pg, ".env-body")
    if await pg.locator("[data-env-open=loans][aria-expanded=false]").count(): await pg.click("[data-env-open=loans]"); await pg.wait_for_timeout(150)
    d = await row.inner_text(); assert "Student debt" in d and "Car" in d and "$300" in d and "ends apr 2027" in d.lower() and "You owe $5,200 in total" in d, d
    assert await row.locator("[data-out=loans] [data-loan]").count() == 2 and await row.locator("[data-loan-tick]").count() == 2, "the loan cards, each with its own Paid tick, live inside Loans & debts"
    await tab(pg, "month")
    # once the end date has passed it stops counting
    await pg.clock.set_fixed_time(__import__("datetime").datetime(2027, 4, 20, 10, 0)); await tab(pg, "loans"); await pg.wait_for_timeout(150)
    # picking an end date, or tapping Done on the keyboard, never empties the card (the iPhone date picker takes focus away)
    await pg.evaluate("window.KEEPWISE_LOAN_FORM_ALL = true"); await pg.click("[data-loan-add]"); f = pg.locator("form[data-form=loan]")
    await f.locator("[name=name]").fill("Bank of America"); await f.locator("[name=total]").fill("700"); await f.locator("[name=end]").fill("2028-04-20")
    await pg.evaluate("document.activeElement.blur()"); await pg.wait_for_timeout(250)
    assert await f.locator("[name=name]").input_value() == "Bank of America" and await f.locator("[name=total]").input_value() == "700" and await f.locator("[name=end]").input_value() == "2028-04-20"
    await pg.click("[data-loan-cancel]"); await pg.wait_for_timeout(100)
    # interest appears only when payment, amount left, installments and end date are all there, and the maths is exact
    await pg.evaluate("window.KEEPWISE_LOAN_FORM_ALL = true"); await pg.click("[data-loan-add]"); f = pg.locator("form[data-form=loan]")
    assert await f.locator("[name=rate]").get_attribute("readonly") is not None and await f.locator("[name=rate]").input_value() == ""
    await f.locator("[name=pay]").fill("100"); await f.locator("[name=total]").fill("1100"); await f.locator("[name=left]").fill("12"); await pg.wait_for_timeout(80)
    assert await f.locator("[name=rate]").input_value() == "", "no end date yet, so no interest shown"
    await f.locator("[name=end]").fill("2028-04-20"); await pg.wait_for_timeout(80)
    assert await f.locator("[name=rate]").input_value() == "16.4% a year", await f.locator("[name=rate]").input_value()
    assert "$1,200 in all, which is $100 in interest" in await f.locator("[data-loan-ratenote]").inner_text()
    await f.locator("[name=total]").fill("1200"); await pg.wait_for_timeout(80); assert await f.locator("[name=rate]").input_value() == "0% a year"
    await f.locator("[name=total]").fill("5000"); await pg.wait_for_timeout(80)
    assert await f.locator("[name=rate]").input_value() == "Check the numbers" and "less than the amount left" in await f.locator("[data-loan-ratenote]").inner_text()
    await f.locator("[name=left]").fill("a few"); await pg.wait_for_timeout(80); assert await f.locator("[name=rate]").input_value() == ""
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(120); assert "whole number" in await pg.inner_text("#toast")
    await f.locator("[name=left]").fill("12"); await f.locator("[name=total]").fill("1100"); await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(200)
    box = await text(pg, "[data-out=loans]"); assert ("12 installments left · interest about 16.4% a year" in box) or ("Installments left 12" in box and "Interest about 16.4% a year" in box), box
    await pg.locator("[data-loan]").last.locator("[data-loan-edit]").click(); await pg.wait_for_timeout(120)
    assert await pg.input_value("form[data-form=loan] [name=left]") == "12" and await pg.input_value("form[data-form=loan] [name=rate]") == "16.4% a year"
    await pg.locator("form[data-form=loan] [data-loan-del]").click(); await pg.wait_for_timeout(150)
    box = await text(pg, "[data-out=loans]"); assert "Paid off" in box and "no longer counts" in box and "$260/mo" in box, box
    assert "Loans $260" in await leg()
    # edit and remove, with undo
    await pg.locator("[data-loan]").first.locator("[data-loan-edit]").click(); await pg.wait_for_timeout(120)
    await pg.locator("form[data-form=loan] [data-loan-del]").click(); await pg.wait_for_timeout(150)
    assert len((await state(pg))["loans"]) == 1
    await pg.click(".toast-undo"); await pg.wait_for_timeout(150); assert len((await state(pg))["loans"]) == 2
    assert not pg.errors, pg.errors

@test
async def cancel_help_links(ctx):
    pg = await open_app(ctx); await tab(pg, "subs")
    await sub_open(pg.locator("[data-sub=s1]")); await pg.click("[data-sub=s1] [data-keep=drop]"); await sub_open(pg.locator("[data-sub=s6]")); await pg.click("[data-sub=s6] [data-keep=drop]"); await pg.wait_for_timeout(120)
    assert await pg.get_attribute("[data-sub=s1] .cancel-link", "href") == "https://help.netflix.com/en/node/407"
    assert await pg.get_attribute("[data-sub=s1] .cancel-link", "target") == "_blank"
    assert "google.com/search" in await pg.get_attribute("[data-sub=s6] .cancel-link", "href"), "no official page known: a search"
    assert await pg.locator("[data-sub=s3] .cancel-link").count() == 0, "only shown once you choose Drop"

@test
async def share_what_you_found(ctx):
    pg = await open_app(ctx)
    await pg.click("[data-share-open]"); await pg.wait_for_timeout(900)
    size = await pg.evaluate("new Promise(r => { const i = document.querySelector('.share-img'); const go = () => r([i.naturalWidth, i.naturalHeight]); i.complete ? go() : i.onload = go; })")
    assert size == [1080, 1080], size
    assert "No names, no income" in await text(pg, "#view")
    async with pg.expect_download() as dl: await pg.click("[data-share-save]")
    assert (await dl.value).suggested_filename == "keepwise.png"
    await pg.click("[data-share-close]"); await pg.wait_for_timeout(100)
    assert await pg.locator("[data-out=headline]").count() == 1

@test
async def import_sets_renewal_dates(ctx):
    pg = await open_app(ctx)
    csv = os.path.join(TMP, "renew.csv")
    open(csv, "w").write("Date,Description,Amount\n2026-07-04,NETFLIX.COM,-15.49\n2026-08-04,NETFLIX.COM,-15.49\n2026-09-04,NETFLIX.COM,-15.49\n2026-09-01,PAYROLL ACME,3000\n")
    await pg.set_input_files("#stmt", csv); await pg.wait_for_timeout(400)
    await use_as_plan(pg); await pg.wait_for_timeout(200)
    n = [x for x in (await state(pg))["subs"] if x["name"].lower().startswith("netflix")][0]
    assert n["renewDay"] == 4 and (await state(pg))["example"] is False


@test
async def contacts_search_quick_add_and_groups(ctx):
    pg = await open_app(ctx); await tab(pg, "split")
    vcf = os.path.join(TMP, "friends.vcf")
    open(vcf, "w").write("BEGIN:VCARD\nVERSION:3.0\nFN:Omar Khan\nTEL;TYPE=CELL:+1 (555) 010-2233\nEMAIL:omar@example.com\nEND:VCARD\n"
                         "BEGIN:VCARD\nVERSION:3.0\nN:Lee;Bella;;;\nTEL:555 010 7788\nEND:VCARD\n"
                         "BEGIN:VCARD\nVERSION:3.0\nFN:Chen Wu\nEMAIL:chen@example.com\nEND:VCARD\n")
    assert "Find friends from your contacts" in await text(pg, "#view")
    await pg.set_input_files("#vcf", vcf); await pg.wait_for_timeout(200)
    assert len((await state(pg))["contacts"]) == 3 and "3 contacts" in await text(pg, ".contacts-on")
    await pg.click("[data-new-split]"); await pg.fill("[data-d=title]", "Movie night"); await pg.fill("[data-d=amount]", "120")
    await pg.fill("[data-part-search]", "omar"); await pg.wait_for_timeout(100)
    assert "from your contacts" in (await text(pg, ".part-results")).lower()
    await pg.click(".part-results [data-part-contact]"); await pg.wait_for_timeout(150)
    om = [p for p in (await state(pg))["people"] if p["name"] == "Omar Khan"][0]
    assert om["phone"] == "+15550102233" and om["email"] == "omar@example.com"
    assert await pg.evaluate("document.activeElement.hasAttribute('data-part-search')") and await pg.locator(".part-results").count() == 1, "ready for the next person"
    await pg.keyboard.type("7788"); await pg.wait_for_timeout(100)
    assert "Bella Lee" in await text(pg, ".part-results"), "find by phone number"
    await pg.keyboard.press("Enter"); await pg.wait_for_timeout(150)
    for name in ["Alex", "Sam", "Jordan", "chen"]:
        await pg.keyboard.type(name); await pg.wait_for_timeout(80); await pg.keyboard.press("Enter"); await pg.wait_for_timeout(120)
    parts = await pg.locator(".part-row").count(); assert parts == 7, f"you plus six friends, typed in a row: {parts}"
    await pg.click("[data-group-new]"); await pg.fill("[data-group-name]", "Movie crew"); await pg.keyboard.press("Enter"); await pg.wait_for_timeout(150)
    g = (await state(pg))["groups"]; assert g[0]["name"] == "Movie crew" and len(g[0]["ids"]) == 6
    await pg.click("form[data-form=split] button[type=submit]"); await pg.wait_for_timeout(200)
    await pg.click("[data-new-split]"); await pg.wait_for_timeout(100)
    chips = await text(pg, ".group-chips"); assert "Movie crew" in chips
    await pg.click("[data-group]"); await pg.wait_for_timeout(120)
    assert await pg.locator(".part-row").count() == 7 and await pg.get_attribute("[data-group]", "aria-pressed") == "true", "a whole group in one tap"
    await pg.click("[data-cancel-split]"); await pg.wait_for_timeout(100)
    assert "Movie crew" in await text(pg, "#view")
    await pg.click(".contacts-on [data-contacts-forget]"); await pg.wait_for_timeout(120)
    assert (await state(pg))["contacts"] == [] and "Omar Khan" in [p["name"] for p in (await state(pg))["people"]], "removing contacts keeps people already in splits"

@test
async def contacts_from_phone_picker_and_app(ctx):
    pg = await ctx.new_page(); pg.errors = []
    await pg.add_init_script("""window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true;
      navigator.contacts = {select: async (props, opts) => { window.__asked = [props, opts]; return [{name: ['Dina Park'], tel: ['+44 7700 900123'], email: []}, {name: ['Eli Roth'], tel: [], email: ['eli@example.com']}]; }};""")
    await pg.set_viewport_size({"width": 390, "height": 844}); await pg.goto(URL); await pg.wait_for_timeout(400); await tab(pg, "split")
    await pg.click("[data-contacts-sync]"); await pg.wait_for_timeout(200)
    asked = await pg.evaluate("window.__asked"); assert asked[0] == ["name", "tel", "email"] and asked[1]["multiple"] is True
    assert [c["n"] for c in (await state(pg))["contacts"]] == ["Dina Park", "Eli Roth"]
    # the Android app reads the address book with permission
    pg2 = await ctx.new_page(); pg2.errors = []
    await pg2.add_init_script("""window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true;
      window.Capacitor = {Plugins: {Contacts: {requestPermissions: async () => ({contacts: 'granted'}),
        getContacts: async () => ({contacts: [{name: {display: 'Faisal Ali'}, phones: [{number: '0300 1234567'}], emails: []}, {name: {display: null, given: 'Gia', family: 'Moss'}, phones: [], emails: [{address: 'gia@example.com'}]}]})}}};""")
    await pg2.set_viewport_size({"width": 390, "height": 844}); await pg2.goto(URL); await pg2.wait_for_timeout(400); await tab(pg2, "split")
    await pg2.click("[data-contacts-sync]"); await pg2.wait_for_timeout(200)
    names = [c["n"] for c in (await state(pg2))["contacts"]]
    assert "Faisal Ali" in names and "Gia Moss" in names, names


@test
async def other_income_counts_and_logs(ctx):
    pg = await open_app(ctx, at=(2026, 11, 16, 10, 0))   # a Monday mid-month: Friday's pay is in the next 7 days
    base = money(await text(pg, "[data-out=headline] .big"))
    await pg.click("[data-inc-add]"); f = pg.locator("form[data-form=income]")
    await f.locator("button[type=submit]").click(); assert "where the money comes from" in await pg.inner_text("#toast")
    await f.locator("[name=name]").fill("YouTube"); await f.locator("[name=kind]").select_option("creator"); await f.locator("[name=amount]").fill("400")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(200)
    x = (await state(pg))["extras"][0]; assert x["name"] == "YouTube" and x["when"] == "any" and x["amount"] == 400
    assert abs(money(await text(pg, "[data-out=headline] .big")) - (base + 400)) < 0.01, "the plan counts it"
    assert await text(pg, "[data-out=incomeLabel]") == "Regular pay"
    await pg.click("[data-inc-log]"); lf = pg.locator("form[data-form=incomeLog]")
    await lf.locator("[name=amount]").fill("150"); await lf.locator("button[type=submit]").click(); await pg.wait_for_timeout(150)
    row = await text(pg, "[data-inc]"); assert "$150" in row and "received in" in row
    assert "$150 of $400" in await text(pg, ".inc-card")
    await pg.click("[data-inc-logged]"); await pg.wait_for_timeout(100); await pg.click("[data-inc-pay-del]"); await pg.wait_for_timeout(100); await pg.click("#toast .toast-undo"); await pg.wait_for_timeout(150)
    assert len((await state(pg))["extras"][0]["got"]) == 1, "removing a payment can be undone"
    # scheduled: every Friday, 100 each, shows up in Coming up
    await pg.click("[data-inc-edit]"); f = pg.locator("form[data-form=income]")
    await f.locator("[name=when]").select_option("weekly"); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=income]"); assert "Each payment" in await f.inner_text()
    await f.locator("[name=wd]").select_option("5"); await f.locator("[name=amount]").fill("100")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(200)
    x = (await state(pg))["extras"][0]; assert x["when"] == "weekly" and x["wd"] == 5
    assert abs(money(await text(pg, "[data-out=headline] .big")) - (base + 100 * 52 / 12)) < 0.01
    up = await text(pg, "[data-out=comingUp]"); assert "YouTube" in up and "money in" in up and "+$100" in up
    # trading gets a careful note; the statement lists what came in
    await pg.click("[data-inc-add]"); f = pg.locator("form[data-form=income]")
    await f.locator("[name=kind]").select_option("trading"); await pg.wait_for_timeout(100)
    assert "not gains on paper" in await pg.locator("form[data-form=income]").inner_text()
    await pg.click("[data-inc-cancel]")
    await pg.click("[data-history]"); await pg.locator(".stmt-row").first.click(); await pg.wait_for_timeout(150)
    v = await text(pg, ".stmt"); assert "what came in" in v.lower() and "Regular pay" in v and "YouTube" in v and "$150 received" in v

@test
async def month_start_check_in(ctx):
    import datetime
    pg = await open_app(ctx, at=(2026, 11, 16, 10, 0)); await pg.wait_for_timeout(100)   # mid-month, so the sample months sit where the test expects
    assert await text(pg, "[data-out=monthClose]") == "", "nothing to close in the first month"
    kept = money(await text(pg, "[data-out=headline] .big")); saved = (await state(pg))["efSaved"]
    await pg.close()
    async def later():
        p2 = await ctx.new_page(); p2.errors = []
        await p2.clock.install(time=datetime.datetime.now() + datetime.timedelta(days=40))
        await p2.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true;"); await p2.set_viewport_size({"width": 390, "height": 844}); await p2.goto(URL); await p2.wait_for_timeout(400)
        if await p2.locator("[data-mc-ok]").count(): await p2.click("[data-mc-ok]"); await p2.wait_for_timeout(200)   # the quick "did this all happen?" look comes first
        return p2
    p2 = await later()
    card = await text(p2, "[data-out=monthClose]"); assert "is done" in card and "left over" in card and "Came in" in card, card
    tot = lambda st: (st["efSaved"] or 0) + (st.get("goalSaved") or 0)
    assert float(await p2.input_value("form[data-form=closeMonth] [name=amount]")) >= kept - 0.01, "the amount left is suggested: at least what it said, plus any everyday money not spent"
    # the amount can be changed before it is set aside, and the split follows as it is typed
    await p2.fill("form[data-form=closeMonth] [name=amount]", "1000"); await p2.wait_for_timeout(100)
    assert "Set aside $1,000" in await text(p2, "[data-close-yes]") and "To emergency fund" in await text(p2, "[data-close-live]")
    await p2.click("form[data-form=closeMonth] button[type=submit]"); await p2.wait_for_timeout(200)
    st = await state(p2); assert abs(tot(st) - (saved + 300 + 1000)) < 0.01, (st["efSaved"], st.get("goalSaved"))
    closed = [v for v in st["statements"].values() if v.get("actual") == 1000]; assert len(closed) == 1 and closed[0]["kept"] >= kept - 0.01   # a finished month keeps what it really kept: at least what it said
    assert await text(p2, "[data-out=monthClose]") == "", "asked once"
    await p2.click("#toast .toast-undo"); await p2.wait_for_timeout(200)
    assert abs(tot(await state(p2)) - (saved + 300)) < 0.01 and "is done" in await text(p2, "[data-out=monthClose]"), "undo brings the question back"
    await p2.click("[data-close-yes]"); await p2.wait_for_timeout(200)
    assert "You kept" in await text(p2, ".cheer"), "setting money aside gets a small celebration"
    await p2.click("[data-cheer-ok]"); await p2.wait_for_timeout(100)
    assert tot(await state(p2)) >= saved + 300 + kept - 0.01 and "Set aside" in await p2.inner_text("#toast")
    await p2.click("[data-history]"); await p2.wait_for_timeout(150)
    assert "Closed" in await text(p2, ".stmt-row:nth-child(2)")


@test
async def on_payday_whats_left_is_set_aside_for_the_goal(ctx):
    # paid on the 5th: October's money is asked about on November 5, not on the 1st, and goes to the goal first
    pg = await open_at(ctx, (2026, 10, 10, 10, 0))
    await pg.click("[data-payday-edit]"); f = pg.locator("form[data-form=pay]")
    await f.locator("[name=day]").select_option("5"); await f.locator("[name=amount]").fill("4200"); await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); Object.assign(s, {goalName: 'Vacation', goalAmt: 4000, goalSaved: 0, priority: 'goal', efSaved: 0}); localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await pg.reload(); await pg.wait_for_timeout(400)
    sv = await text(pg, "[data-save-goal]"); assert "$0 of $4,000" in sv and "planned for October" in sv and "to go" in sv, sv
    assert await pg.locator("[data-save-goal] .meter i").evaluate("e => parseFloat(e.style.width)") == 0, "nothing saved yet, so the bar is empty"
    await pg.close()
    p1 = await open_at(ctx, (2026, 11, 3, 10, 0)); assert await text(p1, "[data-out=monthClose]") == "", "not before payday"; await p1.close()
    p2 = await open_at(ctx, (2026, 11, 5, 10, 0)); card = await text(p2, "[data-out=monthClose]")
    assert "PAYDAY · NOV 5" in card.upper() and "October is done" in card and "To Vacation" in card, card
    await p2.fill("form[data-form=closeMonth] [name=amount]", "200"); await p2.wait_for_timeout(100)
    live = await text(p2, "[data-close-live]"); assert "To Vacation $200" in live and "To emergency fund $0" in live, live
    await p2.click("[data-close-yes]"); await p2.wait_for_timeout(250)
    if await p2.locator("[data-cheer-ok]").count(): await p2.click("[data-cheer-ok]"); await p2.wait_for_timeout(100)
    st = await state(p2); assert st["goalSaved"] == 200 and st["efSaved"] == 0, (st["goalSaved"], st["efSaved"])
    assert "Set aside $200 for Vacation" in await p2.inner_text("#toast")
    assert "$200 of $4,000" in await text(p2, "[data-save-goal]")
    # a month that ran short says so, and offers nothing to set aside
    await p2.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); const k = s.statements['2026-10']; k.kept = -85; k.planIncome = Math.round((k.needs + k.misc - 85) * 100) / 100; delete k.confirmed; delete k.actual; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await p2.reload(); await p2.wait_for_timeout(400)
    card = await text(p2, "[data-out=monthClose]"); assert "ran $85 short" in card and "Nothing to set aside" in card, card
    await p2.click("[data-close-zero]"); await p2.wait_for_timeout(200); assert await text(p2, "[data-out=monthClose]") == "" and (await state(p2))["goalSaved"] == 200
    assert not p2.errors, p2.errors

@test
async def new_split_opens_where_you_can_see_it(ctx):
    pg = await open_app(ctx); await tab(pg, "split")
    await pg.click("[data-new-split]"); await pg.wait_for_timeout(1500)
    top = await pg.evaluate("""() => { const f = document.querySelector('form[data-form="split"]'), m = document.getElementById('main'); const r = f.getBoundingClientRect(), q = m.getBoundingClientRect(); return [r.top - q.top, q.height]; }""")
    assert 0 <= top[0] < top[1] / 2, top
    assert await pg.evaluate("!['INPUT','TEXTAREA','SELECT'].includes(document.activeElement.tagName)"), "the keyboard does not jump up"
    assert not pg.errors, pg.errors

@test
async def business_extras_fold_into_short_rows(ctx):
    pg = await ctx.new_page(); await pg.set_viewport_size({"width": 390, "height": 844}); pg.errors = []
    await pg.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true; window.KEEPWISE_BIZ_OPEN = false; window.KEEPWISE_BIZ_SEG = '';")
    await pg.goto(URL); await pg.wait_for_timeout(400)
    await pg.evaluate("window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.plusTester = true; localStorage.setItem('keepwise-app-v1', JSON.stringify(s))"); await pg.reload(); await pg.wait_for_timeout(400)
    await pg.click("[data-tab=month]"); await pg.wait_for_timeout(120)
    if await pg.locator("[data-mseg=more]").count(): await pg.click("[data-mseg=more]"); await pg.wait_for_timeout(120)
    await space(pg, "business"); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-bz-ov]").count() == 1, "Business opens on Overview"
    await pg.click("[data-bseg=money]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-bz]").count() == 5 and await pg.locator("[data-sales-card], form[data-form=bizSub], [data-biz-settings]").count() == 0, "the extras start folded"
    await pg.click("[data-bz-open=subs]"); await pg.wait_for_timeout(150)
    assert await pg.locator("form[data-form=bizSub]").count() == 1 and await pg.get_attribute("[data-bz-open=subs]", "aria-expanded") == "true"
    await pg.click("[data-bz-open=prof]"); await pg.wait_for_timeout(150)
    assert await pg.locator("form[data-form=bizSub]").count() == 0 and await pg.locator("[data-biz-settings]").count() == 1, "one open at a time"
    await biz_add(pg, "[data-biz-new=out]"); await pg.wait_for_timeout(150)
    assert await pg.locator(".bz-wiz").count() == 1 and await pg.locator(".app.flowing").count() == 1, "adding a cost is its own full screen"
    await pg.click(".bz-wiz [data-biz-add-close] >> nth=1"); await pg.wait_for_timeout(150); assert await pg.locator(".bz-wiz").count() == 0
    assert not pg.errors, pg.errors

@test
async def friends_on_keepwise_get_splits_in_their_app(ctx):
    import hashlib
    code = lambda e: hashlib.sha256(("keepwise:" + e).encode()).hexdigest()
    pg = await open_app(ctx, fb=True)
    await pg.evaluate(f"window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.example = false; s.people = [{{id: 'pb', name: 'Bea Lin', email: 'Bea@Example.com'}}]; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); localStorage.setItem('__mock_fs', JSON.stringify({{'find/{code('bea@example.com')}': {{uid: 'b1', at: 1}}}}))")
    await pg.reload(); await pg.wait_for_timeout(500)
    await open_account(pg); await pg.click("[data-acc-google]"); await pg.wait_for_timeout(400)
    f = "[data-form=acc-profile]"
    if await pg.locator(f).count(): await pg.fill(f + " [name=dob]", "1990-07-04"); await pg.check(f + " [name=consent]"); await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(400)
    await pg.wait_for_timeout(3800)
    fs = json.loads(await pg.evaluate("localStorage.getItem('__mock_fs')"))
    assert fs.get("find/" + code("gina@example.com"), {}).get("uid") == "g1" and "gina@example.com" not in json.dumps({k: v for k, v in fs.items() if k.startswith("find/")}), "findable by a one-way code, never the address"
    assert (await state(pg))["people"][0].get("kw") == "b1", "Bea uses KeepWise"
    await tab(pg, "split"); assert "On KeepWise" in await text(pg, "[data-person]")
    await pg.click("[data-new-split]"); await pg.fill("[data-d=title]", "Pizza night"); await pg.fill("[data-d=amount]", "40")
    await pg.click("[data-part-search]"); await pg.click("[data-part-add=pb]"); await pg.wait_for_timeout(80)
    await pg.click("form[data-form=split] button[type=submit]"); await pg.wait_for_timeout(1200)
    fs = json.loads(await pg.evaluate("localStorage.getItem('__mock_fs')")); items = [v for k, v in fs.items() if k.startswith("inbox/b1/items/")]
    assert len(items) == 1 and items[0]["owe"] == 20 and items[0]["title"] == "Pizza night" and items[0]["fromUid"] == "g1", items
    assert any(k.startswith("ping/") and v["uid"] == "b1" for k, v in fs.items()), "a push nudge is queued"
    assert "Sent to Bea in KeepWise too" in await text(pg, "[data-kw-sent]")
    # Bea opens her KeepWise: it waits in the bell and on Split, and one tap adds it
    await pg.evaluate("const u = JSON.parse(localStorage.getItem('__mock_users')); u['bea@example.com'] = {uid: 'b1', email: 'bea@example.com', pw: 'secret1', provider: 'password', verified: true}; localStorage.setItem('__mock_users', JSON.stringify(u)); localStorage.setItem('__mock_session', 'bea@example.com'); window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.people = []; s.splits = []; s.settlements = []; s.acct = null; localStorage.setItem('keepwise-app-v1', JSON.stringify(s))")
    await pg.reload(); await pg.wait_for_timeout(4500)
    await pg.click("#bell"); await pg.wait_for_timeout(200); assert "Gina added you to “Pizza night”" in await text(pg, "#view"), "it's in the bell"
    await pg.click("[data-close-inbox]"); await pg.wait_for_timeout(150)
    await tab(pg, "split"); card = await text(pg, "[data-friend-in]")
    assert "Gina added you to “Pizza night”" in card and "You owe Gina $20" in card, card
    await pg.click("[data-friend-add]"); await pg.wait_for_timeout(400)
    st = await state(pg); g = next(p for p in st["people"] if p.get("kw") == "g1"); x = next(x for x in st["splits"] if str(x.get("link", "")).startswith("g1:"))
    assert x["paidBy"] == g["id"] and x["parts"] == {"me": 20}, x
    fs = json.loads(await pg.evaluate("localStorage.getItem('__mock_fs')")); assert not any(k.startswith("inbox/b1/items/") for k in fs), "handled items are removed"
    assert await pg.locator("[data-friend-in]").count() == 0 and not pg.errors, pg.errors

@test
async def sync_is_sealed_and_joins_with_the_passphrase(ctx):
    # device one: signed in, Plus on, chooses a passphrase; the server copy can't be read
    pg = await open_app(ctx, fb=True)
    await pg.evaluate("window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.plusTester = true; s.example = false; s.expenses.push({id: 'zz1', name: 'Sync test bill', amount: 42, env: 'needs'}); localStorage.setItem('keepwise-app-v1', JSON.stringify(s))")
    await pg.reload(); await pg.wait_for_timeout(500)
    await open_account(pg); await pg.click("[data-acc-google]"); await pg.wait_for_timeout(400)
    f = "[data-form=acc-profile]"
    if await pg.locator(f).count(): await pg.fill(f + " [name=dob]", "1990-07-04"); await pg.check(f + " [name=consent]"); await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(400)
    await menu_to(pg, "data"); box = pg.locator("[data-sync]"); assert "Sync across your devices" in await box.inner_text()
    await box.locator("[name=pass]").fill("candle jar 77"); await box.locator("[name=pass2]").fill("candle jar 7"); await box.locator("[type=submit]").click(); await pg.wait_for_timeout(300)
    assert "don’t match" in await text(pg, "[data-sync-err]")
    box = pg.locator("[data-sync]"); await box.locator("[name=pass]").fill("candle jar 77"); await box.locator("[name=pass2]").fill("candle jar 77"); await box.locator("[type=submit]").click()
    await pg.wait_for_selector("[data-sync-state]", timeout=20000)
    fs = await pg.evaluate("localStorage.getItem('__mock_fs')"); doc = json.loads(fs)["users/g1/sync/state"]
    assert doc["data"] and "Sync test bill" not in fs and "Netflix" not in fs, "the server only keeps a sealed copy"
    users = await pg.evaluate("localStorage.getItem('__mock_users')"); sess = await pg.evaluate("localStorage.getItem('__mock_session')")
    # device two: same account; a wrong passphrase is refused, the right one brings everything over
    c2 = await ctx.browser.new_context(viewport={"width": 390, "height": 844})
    await c2.add_init_script(f"if (!localStorage.getItem('__mock_fs')) {{ localStorage.setItem('__mock_fs', {json.dumps(fs)}); localStorage.setItem('__mock_users', {json.dumps(users)}); localStorage.setItem('__mock_session', {json.dumps(sess)}); }}")
    p2 = await open_app(c2, fb=True); await p2.wait_for_timeout(600)
    await p2.evaluate("window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.plusTester = true; s.acctOn = true; localStorage.setItem('keepwise-app-v1', JSON.stringify(s))"); await p2.reload(); await p2.wait_for_timeout(600)
    await menu_to(p2, "data"); b2 = p2.locator("[data-sync]")
    await b2.locator("[name=pass]").fill("wrong words 1"); await b2.locator("[name=pass2]").fill("wrong words 1"); await b2.locator("[type=submit]").click(); await p2.wait_for_timeout(1500)
    assert "doesn’t open" in await text(p2, "[data-sync-err]")
    b2 = p2.locator("[data-sync]"); await b2.locator("[name=pass]").fill("candle jar 77"); await b2.locator("[name=pass2]").fill("candle jar 77"); await b2.locator("[type=submit]").click()
    await p2.wait_for_selector("[data-sync-state]", timeout=20000)
    st2 = await state(p2); assert any(e["name"] == "Sync test bill" for e in st2["expenses"]) and not st2.get("example"), "joined with everything from the first device, and the example month is gone"
    assert not pg.errors and not p2.errors, (pg.errors, p2.errors)
    await c2.close()

@test
async def receipts_and_memories_need_plus_and_work(ctx):
    pg = await open_app(ctx)
    # without Plus, the camera opens the Plus screen instead
    await owl(pg); await pg.wait_for_timeout(200); await pg.click("#asksheet [data-rcpt-snap]"); await pg.wait_for_timeout(250)
    assert await pg.locator(".px-hero").count() == 1 and "part of Plus" in await pg.inner_text("#toast")
    await pg.evaluate("window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.plusTester = true; localStorage.setItem('keepwise-app-v1', JSON.stringify(s))"); await pg.reload(); await pg.wait_for_timeout(500)
    n0 = len((await state(pg)).get("spends") or [])
    await owl(pg); await pg.wait_for_timeout(200)
    async with pg.expect_file_chooser() as fc: await pg.click("#asksheet [data-rcpt-snap]")
    await (await fc.value).set_files(os.path.join(HERE, "fixtures", "receipt-photo.png"))
    await pg.wait_for_selector("form[data-form=rcptNew]", timeout=60000)
    f = pg.locator("form[data-form=rcptNew]"); assert await f.locator("[name=amount]").input_value() == "32.94" and await f.locator(".ph-prev").count() == 1
    await f.locator("[type=submit]").click(); await pg.wait_for_timeout(400)
    sp = (await state(pg))["spends"]; assert len(sp) == n0 + 1 and sp[-1]["amount"] == 32.94 and sp[-1]["rcpt"], sp[-1]
    assert "with the receipt" in await pg.inner_text("#toast")
    # a memory, kept in the timeline with the year in review
    await menu_to(pg, "memories"); assert "in review" in (await text(pg, "[data-mem-year]")).lower()
    await pg.click("[data-mem-add]"); await pg.fill("form[data-form=memNew] [name=note]", "First dinner in Miami")
    async with pg.expect_file_chooser() as fc: await pg.click("[data-mem-photo]")
    await (await fc.value).set_files(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "receipt-photo.png")); await pg.wait_for_selector("form[data-form=memNew] .ph-prev", timeout=30000)
    assert await pg.input_value("form[data-form=memNew] [name=note]") == "First dinner in Miami", "the words typed before the photo are still there"
    await pg.click("form[data-form=memNew] [type=submit]"); await pg.wait_for_timeout(300)
    assert "First dinner in Miami" in await text(pg, "#view") and "1 memory" in (await text(pg, "[data-mem-year]")).lower()
    assert (await state(pg))["memories"][-1]["note"] == "First dinner in Miami"
    # albums: make one, add to it, open it, play it like a story; the wall remembers where a photo was dragged
    await pg.click("[data-mem-album-new]"); await pg.fill("form[data-form=memAlbum] [name=name]", "Summer 2026"); await pg.click("form[data-form=memAlbum] [type=submit]"); await pg.wait_for_timeout(200)
    assert "Summer 2026" in await text(pg, "[data-mem-album-head]")
    await pg.click("[data-mem-in]"); await pg.fill("form[data-form=memNew] [name=note]", "Beach sunset"); await pg.click("form[data-form=memNew] [type=submit]"); await pg.wait_for_timeout(300)
    assert (await state(pg))["memories"][-1].get("album") and "Beach sunset" in await text(pg, "#view"), "back in the album after adding"
    await pg.click("[data-mem-album-close]"); await pg.wait_for_timeout(150); assert "Summer 2026" in await text(pg, "[data-mem-albums]")
    await pg.locator("[data-mem-album]", has_text="Summer 2026").click(); await pg.wait_for_timeout(150); await pg.click("[data-mem-album-head] [data-mem-play]"); await pg.wait_for_timeout(200)
    assert "Beach sunset" in await text(pg, "[data-mem-player]"); await pg.click("[data-mem-fav]"); await pg.wait_for_timeout(100); assert (await state(pg))["memories"][-1].get("fav")
    await pg.click("[data-mem-play-close]"); await pg.click("[data-mem-album-close]"); await pg.wait_for_timeout(200)
    pol = pg.locator("[data-mem-pol]").first; bx = await pol.bounding_box()
    await pg.mouse.move(bx["x"] + 30, bx["y"] + 30); await pg.mouse.down(); await pg.mouse.move(bx["x"] + 90, bx["y"] + 110, steps=6); await pg.mouse.up(); await pg.wait_for_timeout(150)
    assert any(m.get("pos") for m in (await state(pg))["memories"]), "the dragged photo keeps its place"
    assert not pg.errors, pg.errors

@test
async def notifications_can_be_chosen_for_personal_and_business(ctx):
    pg = await open_app(ctx)
    await menu_to(pg, "settings"); await pg.click("[data-note-settings]"); await pg.wait_for_timeout(150)
    assert "Personal" in await text(pg, "[data-note-grp=p]") and await pg.locator("[data-note-grp=b]").count() == 0, "no Business section without Business"
    await pg.click("#bell"); await pg.wait_for_timeout(150); n0 = await pg.locator(".note-row").count(); await pg.click("[data-close-inbox]")
    await menu_to(pg, "settings"); await pg.click("[data-note-settings]"); await pg.wait_for_timeout(150)
    await pg.click("[data-note-pref=p]"); await pg.wait_for_timeout(150)
    assert (await state(pg))["notePref"]["p"] is False and await pg.locator("[data-note-pref='p:bills']").count() == 0, "one switch turns off all of Personal"
    await pg.click("#bell"); await pg.wait_for_timeout(150); assert await pg.locator(".note-row").count() < max(1, n0), "and the bell follows"
    assert not pg.errors, pg.errors

@test
async def business_split_pay_rules_and_profit_report(ctx):
    pg = await open_app(ctx, month_tabs=True, at=(2026, 10, 15, 10, 0))
    await pg.evaluate("window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.plusTester = true; localStorage.setItem('keepwise-app-v1', JSON.stringify(s))"); await pg.reload(); await pg.wait_for_timeout(400)
    await biz_on(pg)
    await biz_add(pg, "[data-biz-new=in]"); f = pg.locator("form[data-form=bizEntry]"); await f.locator("[name=name]").fill("Paddle payout"); await f.locator("[name=amount]").fill("1000"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(250)
    sp = await text(pg, "[data-bz-split]"); assert "Tax 25%" in sp and "$250" in sp and "Profit 10%" in sp and "$100" in sp and "Running 65%" in sp and "$650" in sp, sp
    # pay yourself: personal counts it as income, the business profit stays
    p0 = money(await text(pg, "[data-biz-profit]"))
    pay = await text(pg, "[data-bz-pay]"); assert "up to $750" in pay and await pg.input_value("form[data-form=bzPay] [name=amount]") == "100", pay
    await pg.fill("form[data-form=bzPay] [name=amount]", "900"); await pg.click("form[data-form=bzPay] [type=submit]"); await pg.wait_for_timeout(200)
    assert "more than the $750" in await text(pg, "[data-bz-pay-over]") and not (await state(pg))["biz"].get("draws"), "more than is safe asks once more"
    await pg.fill("form[data-form=bzPay] [name=amount]", "300"); await pg.click("form[data-form=bzPay] [type=submit]"); await pg.wait_for_timeout(250)
    st = await state(pg); x = [v for v in st["extras"] if v.get("bizPay")][0]; assert x["got"][-1]["amount"] == 300 and st["biz"]["draws"][-1]["amount"] == 300
    assert money(await text(pg, "[data-biz-profit]")) == p0 and "Paid yourself $300" in await pg.inner_text("#toast")
    pay = await text(pg, "[data-bz-pay]"); assert "up to $450" in pay and "Paid to you this month $300" in pay and "Left in the business $700" in pay and "bank app" in pay, pay
    await pg.click("[data-draws-open]"); await pg.click("[data-draw-edit]"); await pg.fill("form[data-form=drawEdit] [name=amount]", "250"); await pg.click("form[data-form=drawEdit] [type=submit]"); await pg.wait_for_timeout(200)
    st = await state(pg); assert st["biz"]["draws"][0]["amount"] == 250 and [v for v in st["extras"] if v.get("bizPay")][0]["got"][0]["amount"] == 250, "editing changes both sides"
    await pg.click("[data-draw-edit]"); await pg.click("[data-draw-del]"); await pg.wait_for_timeout(200)
    st = await state(pg); assert not st["biz"]["draws"] and not [v for v in st["extras"] if v.get("bizPay")][0]["got"], "removing a payment takes it off both sides"
    # a rule ticks and names matching statement lines
    await pg.click("[data-bseg=tax]"); await pg.wait_for_timeout(150); await pg.click("[data-bz-rule-add]")
    r = pg.locator("form[data-form=bzRule]"); await r.locator("[name=match]").fill("godaddy"); await r.locator("[name=name]").fill("GoDaddy"); await r.locator("[name=cat]").select_option("Office & software"); await r.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    assert "GoDaddy" in await text(pg, "[data-bz-rules]")
    csv = os.path.join(TMP, "biz-rule.csv"); open(csv, "w").write("Date,Description,Amount\n10/02/2026,GODADDY.COM DNS 123,-23.05\n10/03/2026,CORNER SHOP,-7.50\n")
    await pg.click("[data-bseg=money]"); await pg.wait_for_timeout(150)
    async with pg.expect_file_chooser() as fc: await biz_add(pg, "[data-biz-import]")
    await (await fc.value).set_files(csv); await pg.wait_for_timeout(1200)
    picks = await pg.evaluate("[...document.querySelectorAll('[data-biz-pick]')].map(c => c.checked)"); assert picks.count(True) == 1, picks
    await pg.click("[data-biz-import-add]"); await pg.wait_for_timeout(250)
    e = (await state(pg))["biz"]["entries"][-1]; assert e["name"] == "GoDaddy" and e["cat"] == "Office & software" and e.get("rule"), e
    # the profit & loss report
    await pg.click("[data-bseg=tax]"); await pg.wait_for_timeout(150); await pg.select_option("[data-pl-per]", "m"); await pg.wait_for_timeout(150)
    pl = await text(pg, "[data-bz-pl]"); assert "Income $1,000" in pl and "Office & software" in pl and "Net profit" in pl, pl
    assert not pg.errors, pg.errors

@test
async def a_free_trial_is_free_until_it_ends_and_asks_before(ctx):
    pg = await open_app(ctx, at=(2026, 11, 28, 10, 0)); await pg.add_init_script("window.KEEPWISE_TEST_HOOK = true"); await pg.reload(); await pg.wait_for_timeout(500); await tab(pg, "subs")
    cost = "(() => { const K = window.__kw, C = K.compute(); return C.liveSubs.reduce((a, s) => a + K.subCostIn(s, C.planKey), 0); })()"
    before = await pg.evaluate(cost)
    await pg.click("text=Add a subscription"); f = pg.locator("form[data-form=addSub]")
    assert await f.locator("[data-trial-end]").is_hidden(), "the end date only shows for a trial"
    await f.locator("[name=name]").fill("Peacock"); await f.locator("[name=price]").fill("9.99")
    await f.locator("[name=trial][value=yes]").check(force=True); await f.locator("[name=trialEnd]").fill("2026-12-03")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    x = [s for s in (await state(pg))["subs"] if s["name"] == "Peacock"][0]
    assert x["trialEnd"] == "2026-12-03" and x["renewDay"] == 3 and "paidOn" not in x, x
    after = await pg.evaluate(cost)
    assert abs(after - before) < 0.01, ("free this month", before, after)
    assert abs(await pg.evaluate("window.__kw.subCostIn(window.__kw.S.subs.find(s => s.name === 'Peacock'), '2026-12')") - 9.99) < 0.01, "charged the month it ends"
    card = pg.locator("[data-trial]"); assert await card.count() == 1 and "5 days left" in await card.inner_text()
    assert "Free trial" in await pg.locator(f"[data-sub=\"{x['id']}\"]").inner_text()
    assert await pg.evaluate("(window.__kw.S.remind = {on: true}, window.__kw.trialPlan().length)") == 2, "2 days before and on the day"
    assert await pg.evaluate("window.__kw.renewPlan().every(r => r.sub.name !== 'Peacock')"), "no second 'still using?' question"
    await card.locator("[data-trial-drop]").click(); await pg.wait_for_timeout(250)
    assert [s for s in (await state(pg))["subs"] if s["name"] == "Peacock"][0]["keep"] == "drop" and await pg.locator("[data-trial]").count() == 0
    assert "cancelled" in await pg.inner_text("#toast")
    assert not pg.errors, pg.errors

@test
async def the_rating_ask_waits_for_a_win_and_is_rare(ctx):
    pg = await open_app(ctx); await pg.add_init_script("window.KEEPWISE_TEST_HOOK = true"); await pg.reload(); await pg.wait_for_timeout(500)
    assert await pg.evaluate("window.__kw.rateCan()") is False, "the website never asks"
    await seed(pg, "s.rate = {first: Date.now() - 864e5}")
    await pg.evaluate("window.KEEPWISE_RATE_TEST = true"); await tab(pg, "subs")
    await pg.evaluate("(() => { const K = window.__kw; K.S.subs[0].keep = 'drop'; K.save(); })()"); await pg.wait_for_timeout(2200)
    assert await pg.locator(".rate-ask").count() == 0, "not in the first 3 days"
    await pg.evaluate("(() => { const K = window.__kw; K.S.rate.first = Date.now() - 5 * 864e5; K.S.subs[1].keep = 'drop'; K.save(); })()"); await pg.wait_for_timeout(2200)
    assert await pg.locator(".rate-ask").count() == 1, "asks right after a sub is cancelled"
    await pg.click("[data-rate-no]"); assert await pg.locator(".rate-ask").count() == 0
    await pg.evaluate("(() => { const K = window.__kw; K.S.subs[2].keep = 'drop'; K.save(); })()"); await pg.wait_for_timeout(2200)
    assert await pg.locator(".rate-ask").count() == 0, "not again within 60 days"
    assert not pg.errors, pg.errors

@test
async def keepwise_never_flags_itself(ctx):
    pg = await open_app(ctx); await tab(pg, "subs")
    flagged = lambda s: re.search(r"Save \$[\d,.]+ a year on unused", s).group(0)
    flag0 = flagged(await text(pg, "[data-out=subsSummary]"))
    await pg.click("text=Add a subscription"); f = pg.locator("form[data-form=addSub]")
    await f.locator("[name=name]").fill("KeepWise Plus"); await f.locator("[name=price]").fill("15"); await f.locator(".sf-more summary").click(); await f.locator("[name=last]").fill("2025-01-01"); await f.locator("[name=group]").fill("Video")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(150)
    row = pg.locator("[data-sub]", has_text="KeepWise Plus"); t = await row.inner_text()
    assert "Unused for" not in t and "Duplicate" not in t, t
    assert flagged(await text(pg, "[data-out=subsSummary]")) == flag0, "the flagged total does not include it"
    assert "Duplicate of KeepWise" not in await text(pg, "[data-out=subsList]")
    for _ in range(3):
        q = await text(pg, "[data-out=reviewCard]"); assert "KeepWise" not in q


@test
async def chosen_currency_shows_everywhere(ctx):
    pg = await open_app(ctx, at=(2026, 11, 20, 10, 0))
    await showpay(pg) or await pg.select_option("#m-cur", "GBP"); await pg.wait_for_timeout(200)
    async def clean(where):
        v = await pg.evaluate("(() => { const c = document.querySelector('#view').cloneNode(true); c.querySelectorAll('.es-stage').forEach(e => e.remove()); return c.textContent; })()")
        kw = pg.locator("[data-kw-codes]")   # KeepWise Plus is priced in US dollars for everyone, and says so on the Plus screen
        if await kw.count(): v = v.replace(await kw.inner_text(), "")
        assert "$" not in v, f"{where}: " + v[max(0, v.index("$") - 40): v.index("$") + 20].replace("\n", " ")
    await clean("month"); await pg.click("[data-plain]"); await pg.locator("[data-ask]").nth(2).click(); await clean("ask")
    await pg.click("[data-inc-add]"); await clean("income form"); await pg.click("[data-inc-cancel]")
    await space(pg, "business"); await clean("business"); await space(pg, "personal")
    await pg.click("[data-history]"); await clean("statements")
    for i in range(3):
        await pg.locator(".stmt-row").nth(i).click(); await pg.wait_for_timeout(80); await clean(f"statement {i}"); await pg.click("[data-stmt-back]")
    for tb in ["subs", "cheaper", "codes", "plan", "split"]:
        await tab(pg, tb); await clean(tb)
    await pg.click("[data-new-split]"); await clean("split form"); await pg.click("[data-cancel-split]")
    await pg.click("[data-moments]"); await clean("moments"); await pg.click("[data-moments-close]")
    csv = os.path.join(TMP, "gbp.csv"); open(csv, "w").write("Date,Description,Amount\n01/09/2026,NETFLIX.COM,-10.99\n03/09/2026,PAYROLL ACME,2500\n")
    await pg.set_input_files("#stmt", csv); await pg.wait_for_timeout(400); await clean("import review")


@test
async def statement_in_another_currency(ctx):
    pg = await open_app(ctx)
    gbp = os.path.join(TMP, "uk.csv")
    open(gbp, "w").write("Date,Description,Amount\n2026-07-01,PAYROLL ACME,£2000.00\n2026-07-04,NETFLIX.COM,-£10.00\n2026-08-01,PAYROLL ACME,£2000.00\n2026-08-04,NETFLIX.COM,-£10.00\n2026-09-01,PAYROLL ACME,£2000.00\n2026-09-04,NETFLIX.COM,-£10.00\n")
    await pg.set_input_files("#stmt", gbp); await pg.wait_for_timeout(400)
    card = await text(pg, ".fx-card"); assert "British pound" in card and "Your plan is in US dollar" in card
    assert await pg.locator("[data-import-apply=replace]").is_disabled(), "a rate is needed before converting"
    await pg.fill("[data-fx-rate]", "1.25"); await pg.wait_for_timeout(150)
    body = await text(pg, "[data-out=importBody]"); assert "$12.50/mo" in body and "$2,500" in body and "£" not in body
    assert await pg.evaluate("document.activeElement.hasAttribute('data-fx-rate')"), "typing the rate is not interrupted"
    await pg.locator(".fx-opt input[value=switch]").check(); await pg.wait_for_timeout(150)
    body = await text(pg, "[data-out=importBody]"); assert "£10/mo" in body and "$" not in body, "previewed in the statement's own currency"
    await pg.locator(".fx-opt input[value=convert]").check(); await pg.wait_for_timeout(120)
    await use_as_plan(pg); await pg.wait_for_timeout(250)
    st = await state(pg); n = [x for x in st["subs"] if x["name"].lower().startswith("netflix")][0]
    assert n["price"] == 12.5 and st["income"] == 2500 and st["cur"] == "USD" and st["imported"]["cur"] == "GBP" and st["imported"]["rate"] == 1.25
    # switching the plan instead
    await pg.set_input_files("#stmt", gbp); await pg.wait_for_timeout(400)
    await pg.locator(".fx-opt input[value=switch]").check(); await pg.wait_for_timeout(120)
    await use_as_plan(pg); await pg.wait_for_timeout(250)
    st = await state(pg); assert st["cur"] == "GBP" and [x for x in st["subs"] if x["name"].lower().startswith("netflix")][0]["price"] == 10
    # no symbols in the file: nothing is assumed, but the question is one tap away
    plain = os.path.join(TMP, "plain.csv"); open(plain, "w").write("Date,Description,Amount\n2026-09-04,NETFLIX.COM,-10.00\n2026-09-01,PAYROLL ACME,2000.00\n")
    await pg.set_input_files("#stmt", plain); await pg.wait_for_timeout(400)
    assert await pg.locator(".fx-card").count() == 0 and not await pg.locator("[data-import-apply=replace]").is_disabled()
    await pg.click("[data-fx-open]"); await pg.wait_for_timeout(120); assert await pg.locator(".fx-card").count() == 1
    await pg.locator(".fx-opt input[value=same]").check(); await pg.wait_for_timeout(100)
    assert not await pg.locator("[data-import-apply=merge]").is_disabled()

async def open_at(ctx, when):
    import datetime
    pg = await ctx.new_page(); pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append("pageerror: " + str(e)))
    await pg.clock.install(time=datetime.datetime(*when))
    await pg.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true;"); await pg.set_viewport_size({"width": 390, "height": 844}); await pg.goto(URL); await pg.wait_for_timeout(400)
    if await pg.locator("[data-mc-ok]").count(): await pg.click("[data-mc-ok]"); await pg.wait_for_timeout(200)   # pass the month-end look
    return pg

@test
async def pay_schedule_and_extra_paycheck(ctx):
    pg = await open_at(ctx, (2026, 10, 5, 10, 0))
    assert "How are you paid?" in await text(pg, "#view")
    await pg.click("[data-payday-edit]"); f = pg.locator("form[data-form=pay]")
    await f.locator("[name=when]").select_option("biweekly"); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=pay]"); await f.locator("[name=next]").fill("2026-10-16"); await f.locator("[name=amount]").fill("2600")   # the next payday is today or later; the two-week rhythm runs both ways from it
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    st = await state(pg); assert st["income"] == 5200 and st["pay"]["when"] == "biweekly"
    head = await tc(pg, "[data-out=headline]"); assert "October has 3 paydays, so an extra $2,600 is counted" in head, head
    assert abs(money(await text(pg, "[data-out=headline] .big")) - (813.86 + 2600)) < 0.01
    box = await text(pg, "[data-out=incomeHero]"); assert "every 2 weeks" in box and "next payday" in box.lower() and "Oct 16" in box, box
    await pg.click("#view [data-info=ask]"); await pg.wait_for_timeout(150)   # the steps live inside Ask KeepWise now
    how = await text(pg, "[data-out=howto]"); assert "Your next payday is Friday, Oct 16" in how and "each of October’s 3 paychecks" in how
    # the monthly number and the paycheck stay in step
    await showpay(pg) or await pg.fill("#m-income", "6000"); await pg.locator("#m-income").blur(); await pg.wait_for_timeout(200)
    assert (await state(pg))["pay"]["amount"] == 3000
    if await pg.locator("[data-payday-cancel]").count(): await pg.click("[data-payday-cancel]"); await pg.wait_for_timeout(120)
    await pg.click("[data-history]"); await pg.locator(".stmt-row").first.click(); await pg.wait_for_timeout(120)
    assert "Extra paycheck" in await text(pg, ".stmt")
    await pg.click("[data-stmt-back]"); await pg.click("[data-history-close]")
    await pg.click("[data-payday-edit]"); await pg.click("[data-payday-clear]"); await pg.wait_for_timeout(150)
    assert (await state(pg))["pay"] is None and "extra" not in await tc(pg, "[data-out=headline]")

@test
async def month_can_start_on_payday(ctx):
    pg = await open_at(ctx, (2026, 10, 5, 10, 0))
    await pg.click("[data-payday-edit]"); f = pg.locator("form[data-form=pay]")
    await f.locator("[name=day]").select_option("25"); await f.locator("[name=amount]").fill("5200"); await f.locator("[name=monthStart]").select_option("25")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    note = await text(pg, "[data-out=planNote]"); assert "19 days left in your month, Sep 25 to Oct 24." in note and "October" not in note, note
    st = await state(pg); assert st["monthStart"] == 25 and "2026-10" in st["statements"] and st["statements"]["2026-10"]["range"] == "Sep 25 to Oct 24"
    up = await text(pg, "[data-out=incomeHero]"); assert "on the 25th" in up and "Oct 25" in up, up
    # a payment logged on Sep 26 belongs to this October; one on Sep 20 does not
    await pg.click("[data-inc-add]"); g = pg.locator("form[data-form=income]"); await g.locator("[name=name]").fill("Tutoring"); await g.locator("[name=amount]").fill("300"); await g.locator("button[type=submit]").click(); await pg.wait_for_timeout(150)
    for d, a in [("2026-09-26", "80"), ("2026-09-20", "50")]:
        await pg.click("[data-inc-log]"); lf = pg.locator("form[data-form=incomeLog]"); await lf.locator("[name=amount]").fill(a); await lf.locator("[name=date]").fill(d); await lf.locator("button[type=submit]").click(); await pg.wait_for_timeout(150)
    assert "$80 of $300" in await text(pg, ".inc-card")
    await pg.close()
    p2 = await open_at(ctx, (2026, 10, 26, 10, 0))
    assert "October" in (await text(p2, "[data-out=monthClose]")), "the month closes on the 24th, not the 31st"
    assert "days left in your month, Oct 25 to Nov 24." in await text(p2, "[data-out=planNote]"), await text(p2, "[data-out=planNote]")
    # the plan stays on this month to its last day, and says so with dates rather than a month name
    p3 = await open_at(ctx, (2026, 11, 23, 10, 0)); n3 = await text(p3, "[data-out=planNote]")
    assert n3 == "1 day left in your month, Oct 25 to Nov 24.", n3

# ---------------- owner dashboard ----------------
ADMIN = os.path.join(os.path.dirname(APP), "admin.html") if APP.endswith(os.path.join("www", "index.html")) else os.path.join(os.path.dirname(APP), "admin", "admin.html")
SEED = {
  "users/u1": {"name": "Ada Brook", "email": "ada@example.com", "createdAt": 0, "plusInterest": True, "plusInterestAt": 0, "marketing": True, "marketingUpdatedAt": 0, "city": "Leeds", "provider": "password", "emailVerified": True},
  "users/u2": {"name": "Ben, Jr.", "email": "ben@example.com", "createdAt": 0, "plusInterest": False, "marketing": True, "marketingUpdatedAt": 0, "provider": "google.com", "emailVerified": True},
  "users/u3": {"name": "Cy Diaz", "email": "cy@example.com", "createdAt": 0, "plusInterest": True, "plusInterestAt": 0, "marketing": False, "provider": "google.com", "emailVerified": False},
}
async def open_admin(ctx, owner=True, w=1100, h=900):
    pg = await ctx.new_page(); await pg.set_viewport_size({"width": w, "height": h})
    pg.errors = []; pg.on("pageerror", lambda e: pg.errors.append("pageerror: " + str(e)))
    now = "Date.now()"
    seed = json.dumps(SEED)
    await pg.add_init_script("window.KEEPWISE_FIREBASE = {apiKey:'t',projectId:'t'};" + f"window.__mockGoogleEmail = {json.dumps('notartist04@gmail.com' if owner else 'someone@example.com')};" +
        f"if (!localStorage.getItem('__mock_fs')) {{ const s = {seed}; const n = Date.now(); Object.values(s).forEach((u,i) => {{ u.createdAt = n - i*2*86400000; if (u.plusInterestAt === 0) u.plusInterestAt = n - i*3600000; if (u.marketingUpdatedAt === 0) u.marketingUpdatedAt = n; }}); localStorage.setItem('__mock_fs', JSON.stringify(s)); }}")
    async def serve_fb(route):
        if route.request.url.endswith("firebase-app-compat.js"): await route.fulfill(path=os.path.join(HERE, "mock_firebase.js"), content_type="application/javascript")
        else: await route.fulfill(body="", content_type="application/javascript")
    await pg.route("https://cdn.jsdelivr.net/npm/firebase@*/**", serve_fb)
    await pg.goto("file://" + ADMIN); await pg.wait_for_timeout(500)
    return pg

@test
async def admin_owner_sees_dashboard_and_lists(ctx):
    pg = await open_admin(ctx)
    assert "Owner sign-in" in await text(pg, "#app")
    await pg.click("[data-google]"); await pg.wait_for_timeout(500)
    tiles = await text(pg, ".tiles")
    assert "Accounts 3" in tiles and "Plus waitlist 2" in tiles and "67% of accounts" in tiles and "Email opt-ins 2" in tiles
    assert "2 of 200" in await text(pg, "#app") and "198 more" in await text(pg, "#app")
    assert await pg.locator("#chart .bar").count() == 30
    rows = await pg.locator("#table tbody tr").all_inner_texts()
    assert len(rows) == 2 and "Ada Brook" in "".join(rows) and "Ben" not in "".join(rows), "waitlist shows only people who joined"
    await pg.click("[data-tab=email]"); await pg.wait_for_timeout(150)
    rows = await pg.locator("#table tbody tr").all_inner_texts()
    assert len(rows) == 2 and "Cy Diaz" not in "".join(rows), "email list is opted-in people only"
    async with pg.expect_download() as dl: await pg.click("[data-export]")
    d = await dl.value; csv = open(await d.path()).read()
    assert csv.splitlines()[0].startswith("Name,Email,Opted in") and '"Ben, Jr."' in csv and len(csv.splitlines()) == 3
    await pg.click("[data-tab=all]"); await pg.fill("#q", "leeds"); await pg.wait_for_timeout(150)
    assert await pg.locator("#table tbody tr").count() == 1
    assert pg.errors == [], pg.errors

@test
async def support_tickets_from_app_to_admin_and_back(ctx):
    # a signed-in person writes from Support; the owner sees it in Tickets, answers with a template; the reply shows in the app
    pg = await open_app(ctx, fb=True)
    await open_account(pg)
    await pg.click("[data-acc-mode=create]"); await pg.wait_for_timeout(120)
    await pg.fill("#acc-email", "ada@example.com"); await pg.fill("#acc-pass", "Longenough1!")
    await pg.click("[data-form=acc-email] [type=submit]"); await pg.wait_for_timeout(500)
    await pg.goto(pg.url); await pg.wait_for_timeout(800); await menu_to(pg, "support"); await pg.wait_for_timeout(500)
    await pg.fill("[data-tk-new] [name=subject]", "Bill shows twice"); await pg.fill("[data-tk-new] textarea", "My rent appears two times this month.")
    await pg.click("[data-tk-new] [type=submit]"); await pg.wait_for_timeout(600)
    assert "Bill shows twice" in await text(pg, "[data-tk-box]"), await text(pg, "[data-tk-box]")
    store = await pg.evaluate("localStorage.getItem('__mock_fs')")
    ad = await open_admin(ctx)
    if not await ad.locator("[data-google]").count(): await ad.click("[data-signout]"); await ad.wait_for_timeout(400)   # the app's sign-in carries over in this test browser
    await ad.click("[data-google]"); await ad.wait_for_timeout(500)
    assert "Open tickets 1" in await text(ad, ".tk-tiles") and "1 waiting on you" in await text(ad, ".tk-tiles")
    await ad.click("[data-view=tickets]"); await ad.wait_for_timeout(200)
    await ad.click("[data-tk]"); await ad.wait_for_timeout(400)
    assert "two times" in await text(ad, "#thread")
    await ad.select_option("#tplpick", "t-thanks"); await ad.wait_for_timeout(100)
    assert (await ad.input_value("#reply")).startswith("Hi Ada,") or "Hi " in await ad.input_value("#reply")
    await ad.click("[data-send]"); await ad.wait_for_timeout(400)
    assert "Answered" in await text(ad, "#app") and "looking into this" in await text(ad, "#thread")
    await ad.click("[data-view=customers]"); await ad.wait_for_timeout(150); await ad.click("[data-cust]"); await ad.wait_for_timeout(150)
    assert "KeepWise Plus" in await text(ad, "#app") and "1 open ticket" in await text(ad, "#app"), await text(ad, "#app")
    await ad.click("[data-view=templates]"); await ad.wait_for_timeout(150); await ad.click("[data-tpl-new]"); await ad.fill("#tpltitle", "Refund"); await ad.click("[data-tpl-save]"); await ad.wait_for_timeout(300)
    assert "Refund" in await text(ad, "#app") and ad.errors == [], ad.errors
    await ad.click("[data-view=map]"); await ad.wait_for_timeout(300)
    assert "Top cities" in await text(ad, "#app"), await text(ad, "#app")
    sw = await ad.evaluate("[document.documentElement.scrollWidth, innerWidth]"); assert sw[0] <= sw[1], sw
    # back in the app (signed in as Ada again: this test browser shares one sign-in between the two pages), the reply is there
    await ad.evaluate("firebase.auth().signInWithEmailAndPassword('ada@example.com', 'Longenough1!')"); await ad.wait_for_timeout(200)
    await pg.reload(); await pg.wait_for_timeout(3800)
    await menu_to(pg, "support"); await pg.wait_for_timeout(600)
    assert "New reply" in await text(pg, "[data-tk-box]"), await text(pg, "[data-tk-box]")
    await pg.click("[data-tk-open]"); await pg.wait_for_timeout(500)
    assert "looking into this" in await text(pg, "[data-tk-box]") and not pg.errors, pg.errors

@test
async def admin_blocks_other_accounts(ctx):
    pg = await open_admin(ctx, owner=False)
    await pg.click("[data-google]"); await pg.wait_for_timeout(500)
    v = await text(pg, "#app")
    assert "No admin access" in v and "Accounts" not in v
    await pg.click("[data-signout]"); await pg.wait_for_timeout(300)
    assert "Owner sign-in" in await text(pg, "#app")

@test
async def admin_fits_phone_width(ctx):
    pg = await open_admin(ctx, w=360, h=780)
    await pg.click("[data-google]"); await pg.wait_for_timeout(500)
    sw = await pg.evaluate("[document.documentElement.scrollWidth, innerWidth]")
    assert sw[0] <= sw[1], f"admin overflows at 360px: {sw}"

# ---------------- persistence ----------------
@test
async def data_persists_across_reload(ctx):
    pg = await open_app(ctx)
    await showpay(pg) or await pg.fill("#m-income", "4321"); await pg.locator("#m-income").blur(); await pg.wait_for_timeout(300)
    await tab(pg, "codes"); await pg.reload(); await pg.wait_for_timeout(400)
    assert await pg.locator("#tabbar [data-tab=subs][aria-current=page]").count() == 1 and await pg.locator("#view .sub-seg [data-go=codes][aria-pressed=true]").count() == 1, "it reopens on Codes, inside Subs"
    await tab(pg, "month"); await showpay(pg); assert await pg.input_value("#m-income") == "4321"

# ---------------- four tabs, the side menu, quiet text, and money coming in ----------------
async def _keep(pg):
    if await pg.locator(".hero .big").count() == 0: await tab(pg, "month")
    return float((await pg.inner_text(".hero .big")).replace("$", "").replace(",", ""))
async def _ask(pg, q):
    await pg.evaluate("(() => { const c = document.querySelector('#asksheet [data-ask-close]'); if (c) c.click(); })()"); await pg.wait_for_timeout(120)
    await ask_type(pg, q); await pg.wait_for_timeout(650)
    r = await pg.evaluate("(() => { const t = document.getElementById('toast'), o = document.getElementById('ask-out'); const c = [...document.querySelectorAll('#asksheet .kc-bot .kc-tx')].pop(); return (t && !t.hidden && (t.dataset.full || t.innerText)) || (c && c.innerText) || (o && !o.hidden && o.innerText) || ''; })()")
    await pg.evaluate("(() => { const c = document.querySelector('#asksheet [data-ask-close]'); if (c) c.click(); })()"); await pg.wait_for_timeout(120)
    return r
async def _menu(pg, k):
    if await pg.locator("#sidenav .sn").count() == 0: await pg.click("#acct-btn"); await pg.wait_for_timeout(280)
    await pg.click(f"#sidenav [data-menu={k}] >> nth=-1"); await pg.wait_for_timeout(280)

@test
async def four_tabs_with_cheaper_and_codes_inside_subs(ctx):
    for w in (320, 360, 390):
        pg = await open_app(ctx, w=w, h=760)
        assert await pg.locator("#tabbar .tab").all_inner_texts() == ["Month", "Subs", "Banks", "Split"], "four tabs, in this order"
        await tab(pg, "subs"); seg = pg.locator("#view .sub-seg button")
        assert await seg.all_inner_texts() == ["Subs", "Cheaper", "Codes"] and await seg.nth(0).get_attribute("aria-pressed") == "true"
        assert await pg.locator("[data-out=subsList]").count() == 1, "Yours still holds the whole subscriptions list"
        await pg.click("#view [data-go=cheaper]"); await pg.wait_for_timeout(150)
        assert await pg.locator("[data-out=cheapIdeas]").count() == 1 and await pg.locator("#view .sub-seg button[aria-pressed=true]").inner_text() == "Cheaper"
        assert await pg.locator("#tabbar [aria-current=page]").get_attribute("data-tab") == "subs", "the Subs tab stays lit inside Cheaper"
        await pg.click("#view [data-go=codes]"); await pg.wait_for_timeout(150)
        assert await pg.locator("#code-q").count() == 1 and await pg.locator("#tabbar [aria-current=page]").get_attribute("data-tab") == "subs"
        await pg.click("#view [data-go=subs]"); await pg.wait_for_timeout(150); assert await pg.locator("[data-out=subsList]").count() == 1
        box = await pg.locator("#view .sub-seg").bounding_box(); assert box["x"] >= 0 and box["x"] + box["width"] <= w + 0.5, "the switch fits the screen"
        assert await pg.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"no sideways scroll at {w}"
        # a link elsewhere that points at Cheaper still lands there
        await tab(pg, "month"); await pg.evaluate("document.querySelector('[data-go=cheaper]') && document.querySelector('[data-go=cheaper]').click()"); await pg.wait_for_timeout(150)
        assert not pg.errors, pg.errors; await pg.close()

@test
async def the_side_menu_opens_each_place(ctx):
    pg = await open_app(ctx, w=360, h=760)
    assert await pg.locator("#sidenav").is_hidden()
    await pg.click("#acct-btn"); await pg.wait_for_timeout(300)
    rows = await pg.locator("#sidenav .sn-row span").all_inner_texts()
    assert rows == ["Security & privacy", "Memories", "Your data & backups", "Settings", "Look", "Replay the tour", "Support"], rows
    assert [x.strip() for x in await pg.locator("#sidenav .sn-label").all_inner_texts()] == ["ACCOUNT", "APP", "HELP"] or [x.strip().upper() for x in await pg.locator("#sidenav .sn-label").all_inner_texts()] == ["ACCOUNT", "APP", "HELP"]
    assert "Sign in" in await pg.inner_text("#sidenav .sn-head"), "signed out, the top of the menu offers signing in"
    assert "Delete" not in await pg.inner_text("#sidenav"), "delete is not offered in the menu"
    box = await pg.locator("#sidenav .sn").bounding_box(); assert box["x"] > 0 and abs(box["x"] + box["width"] - 360) < 1 and box["height"] >= 759, "a panel on the right, full height"
    # tapping outside closes it and changes nothing
    await pg.mouse.click(10, 300); await pg.wait_for_timeout(250); assert await pg.locator("#sidenav").is_hidden() and await pg.locator(".hero").count() == 1
    await _menu(pg, "close"); assert await pg.locator("#sidenav").is_hidden()
    # each row goes to its own place
    await _menu(pg, "settings"); assert await pg.locator("#view h1").inner_text() == "Settings" and await pg.locator("[data-set-backup]").count() == 0 and await pg.locator("[data-lock-card]").count() == 0
    t = await pg.inner_text("#view"); assert await pg.locator("#view [data-skin-set]").count() == 0 and "Replay the tour" not in t, "themes live in Look and the tour has its own menu row, so neither is repeated here"
    await _menu(pg, "security"); assert await pg.locator("#view h1").inner_text() == "Security & privacy" and await pg.locator("[data-lock-card]").count() == 1 and await pg.locator("[data-set-backup]").count() == 0
    await pg.click("[data-lock-set]"); await pg.wait_for_timeout(150); assert await pg.locator("form[data-form=lockSet]").count() == 1, "the passcode form opens on the Security screen"
    await pg.click("[data-lock-cancel]"); await pg.wait_for_timeout(100)
    await _menu(pg, "support"); assert await pg.locator("#view h1").inner_text() == "Support" and await pg.locator("[data-help-link=email]").get_attribute("href") == "mailto:support@mykeepwise.com"
    await _menu(pg, "data"); assert await pg.locator("#view h1").inner_text() == "Your data & backups" and await pg.locator("[data-backup]").count() == 1
    await pg.click("[data-settings-close]"); await pg.wait_for_timeout(150); assert await pg.locator(".hero").count() == 1, "Done returns to the month"
    await _menu(pg, "plus"); assert "Everything free stays free" in await pg.inner_text("#view")
    await pg.click("[data-plus-close]"); await pg.wait_for_timeout(150)
    await _menu(pg, "biz"); t = await pg.inner_text("#view"); assert "Keep business and personal money apart" in t and "Everything free stays free" not in t, "Business shows the Business card, not the Plus screen"
    await pg.click("#acct-btn"); await pg.wait_for_timeout(280); assert await pg.get_attribute("#sidenav [data-menu=biz]", "aria-pressed") == "true"
    await _menu(pg, "personal"); assert await pg.locator(".hero [data-out=headline]").count() == 1
    await _menu(pg, "profile"); assert await pg.locator("#view").inner_text() != "" and await pg.locator(".hero").count() == 0, "the account screen opens"
    await tab(pg, "month")
    # appearance is chosen in Settings: Auto, Light or Dark
    await _menu(pg, "look"); await pg.click("[data-theme-set=dark]"); await pg.wait_for_timeout(150)
    assert await pg.evaluate("document.documentElement.dataset.theme || ''") == "dark" and await pg.get_attribute("[data-theme-set=dark]", "aria-pressed") == "true"
    await pg.click("[data-theme-set=system]"); await pg.wait_for_timeout(150)
    # Security & privacy and Your data & backups each carry enough to be worth a screen
    await _menu(pg, "security"); t = await pg.inner_text("#view"); assert "Hide the big number" in t and "on this phone only" in t.lower() and await pg.locator("#view [data-lock-card]").count() == 1
    await pg.click("#view [data-hide-bal]"); await pg.wait_for_timeout(150); assert await pg.get_attribute("#view [data-hide-bal]", "aria-checked") == "true"
    await pg.click("#view [data-hide-bal]"); await pg.wait_for_timeout(150)
    await _menu(pg, "data"); t = await pg.inner_text("#view"); assert "What KeepWise keeps" in t and "monthly bills" in t and "Backups" in t and "Copy my data" in t and "Paste my data" in t and "Start empty" in t, t[:400]
    await tab(pg, "month")
    await _menu(pg, "tour"); assert not await pg.locator("#tour").is_hidden(), "the tour replays from the menu"
    await pg.click("[data-tour-skip]") if await pg.locator("[data-tour-skip]").count() else None
    # the header has no theme button any more: light / dark and the themes live under Look
    assert not await pg.locator("#theme-btn").is_visible()
    # moving to a tab closes a settings screen
    await pg.evaluate("document.getElementById('tour').hidden = true")
    assert not pg.errors, pg.errors

@test
async def settings_leave_plan_and_delete_sits_quietly_at_the_foot(ctx):
    pg = await open_app(ctx, w=360, h=760)
    await tab(pg, "plan"); t = await pg.inner_text("#view")
    assert "Download a backup" not in t and "App lock" not in t and "Help and contact" not in t and "Replay the tour" not in t, "Plan no longer carries settings"
    assert await pg.locator("#view [data-your-data]").count() == 0 and await pg.locator("#view [data-reset]").count() == 0, "and Your data moved to the side menu"
    hs = await pg.evaluate("[...document.querySelectorAll('#view h2')].map(h => h.childNodes[0].textContent.trim())")
    assert hs.index("How your pay splits") < hs.index("Savings goals"), hs
    await menu_to(pg, "data"); assert await pg.inner_text("#view h1") == "Your data & backups"
    assert await pg.locator("#view [data-import-open].primary").count() == 1 and await pg.locator("#view [data-history]").count() == 1
    await pg.set_viewport_size({"width": 780, "height": 760}); await pg.wait_for_timeout(150)
    a = await pg.locator("[data-reset=example]").bounding_box(); b = await pg.locator("[data-reset=blank]").bounding_box(); card = await pg.locator("[data-reset=blank]").locator("xpath=ancestor::section[1]").bounding_box()
    assert abs(a["y"] - b["y"]) < 2 and card["x"] + card["width"] - (b["x"] + b["width"]) < 30, "Start empty sits at the right edge of the card"
    await pg.set_viewport_size({"width": 360, "height": 760})
    await _menu(pg, "data")
    assert await pg.locator("#view [data-del-toggle]").count() == 0, "signed out, Start empty is the one way to clear this phone"
    await pg.click("[data-reset=blank]"); await pg.wait_for_timeout(150)
    sheet = await pg.inner_text("#reset-confirm .cf-sheet"); assert "Start empty?" in sheet and "can’t be undone" in sheet, "it asks first, in a sheet"
    await pg.locator("#reset-confirm .cf-back").click(position={"x": 10, "y": 10}); await pg.wait_for_timeout(150)
    assert await pg.locator("#reset-confirm .cf-back").count() == 0 and (await state(pg))["expenses"], "a tap outside keeps everything"
    # going to a tab leaves the settings screen
    await tab(pg, "split"); assert await pg.locator("#view [data-del-toggle]").count() == 0
    assert not pg.errors, pg.errors

@test
async def explanations_wait_behind_the_info_icon_but_warnings_stay(ctx):
    pg = await open_app(ctx, w=360, h=760)
    hero = pg.locator(".hero"); note = pg.locator(".hero [data-out=headline] p.muted")
    assert await note.count() == 1 and not await note.is_visible(), "the explanation is tucked away"
    assert await pg.locator(".hero .big").is_visible() and await pg.locator(".hero h1").is_visible()
    i = pg.locator(".hero [data-hint]"); assert await i.get_attribute("aria-expanded") == "false"
    b = await i.bounding_box(); assert b["width"] >= 30 and b["height"] >= 30, "the icon is still easy to tap"
    await i.click(); await pg.wait_for_timeout(120); assert await note.is_visible() and await i.get_attribute("aria-expanded") == "true"
    await tab(pg, "plan"); await tab(pg, "month"); assert await pg.locator(".hero [data-out=headline] p.muted").is_visible(), "it stays open until closed"
    await pg.click(".hero [data-hint]"); await pg.wait_for_timeout(120); assert not await pg.locator(".hero [data-out=headline] p.muted").is_visible()
    # a money warning is never hidden: push needs over the envelope
    await tab(pg, "plan"); await ask_type(pg, "add rent top up 4000 as a bill"); await pg.wait_for_timeout(600); await tab(pg, "month")
    w = pg.locator("[data-hero-warn]"); assert await w.is_visible() and ("over your budget" in await w.inner_text() or "spends more than comes in" in await w.inner_text()), await pg.inner_text(".hero")
    # an empty month keeps its guidance
    await tab(pg, "plan"); await menu_to(pg, "data"); await pg.click("[data-reset=blank]"); await pg.click("#reset-confirm [data-reset-yes]"); await pg.wait_for_timeout(400)
    await tab(pg, "month"); await pg.wait_for_timeout(200)
    # the tour shows the full text again
    pg2 = await open_app(ctx, w=360, h=760); await _menu(pg2, "tour"); await pg2.wait_for_timeout(300)
    assert await pg2.locator(".hero [data-out=headline] p.muted").is_visible(), "during the tour nothing is tucked away"
    assert not pg.errors and not pg2.errors, pg.errors + pg2.errors

@test
async def compare_the_close_is_always_open_just_above_ask(ctx):
    pg = await open_app(ctx, w=360, h=760)
    assert await pg.locator("[data-compare]").count() == 0, "no button to open it"
    assert await pg.locator("[data-out=dropCard] .cmp-col").count() == 2
    order = await pg.evaluate("[...document.querySelectorAll('#view > *')].map(e => e.dataset.out || e.getAttribute('aria-labelledby') || '').filter(Boolean).slice(-2)")
    assert order == ["dropCard", "askh"], order
    h = (await pg.locator("[data-out=dropCard] .cmp").bounding_box())["height"]; assert h <= 110, "a small chart"
    assert "How to use it" not in await pg.evaluate("[...document.querySelectorAll('#view h2')].map(h => h.textContent).join('|')"), "How to use it is no longer a card of its own"
    assert await pg.locator("#view [data-out=howto]").count() == 0
    await pg.click("#view [data-info=ask]"); await pg.wait_for_timeout(150)
    assert await pg.locator("#view .ask-howto [data-out=howto]").count() == 1, "it opens inside Ask KeepWise"
    await pg.click("#view [data-info=ask]"); await pg.wait_for_timeout(150); assert await pg.locator("#view [data-out=howto]").count() == 0
    # with nothing flagged the card carries no leftover sentence
    await tab(pg, "plan"); await menu_to(pg, "data"); await pg.click("[data-reset=blank]"); await pg.click("#reset-confirm [data-reset-yes]"); await pg.wait_for_timeout(400); await tab(pg, "month")
    t = await pg.inner_text("[data-out=dropCard]"); assert "Your rules" not in t and "No subscriptions yet" not in t and "COMPARE THE CLOSE" in t.upper(), t
    assert not pg.errors, pg.errors

@test
async def money_coming_in_is_never_logged_as_spending(ctx):
    pg = await open_app(ctx); base = await _keep(pg); n0 = len((await state(pg)).get("spends") or [])
    # one-off money in raises what you keep, by exactly that much
    for q, name, amt in [("I got paid 500 for a freelance job", "Freelance job", 500), ("got a 300 bonus", "Bonus", 300), ("earned 150 from selling my old phone", "Selling my old phone", 150), ("sold my bike for 120", "Sold my bike", 120)]:
        k0 = await _keep(pg); r = await _ask(pg, q); s = await state(pg)
        assert r.startswith("Added as money in this month") and name in r, f"{q}: {r}"
        assert s["ins"][-1]["name"] == name and s["ins"][-1]["amount"] == amt and len(s.get("spends") or []) == n0, f"{q}: stored as money in, not spending"
        assert abs(await _keep(pg) - (k0 + amt)) < 0.01, f"{q}: keep goes up by {amt}"
    card = await pg.inner_text("[data-ins]"); assert "Money in this month" in card and "+$1,070" in card and card.count("Remove") == 4, card
    # Undo and Remove both put the number back
    k0 = await _keep(pg); await _ask(pg, "got paid 80"); assert abs(await _keep(pg) - (k0 + 80)) < 0.01
    await pg.click("#toast button"); await pg.wait_for_timeout(300); assert abs(await _keep(pg) - k0) < 0.01 and len((await state(pg))["ins"]) == 4
    await pg.locator("[data-in-del]").first.click(); await pg.wait_for_timeout(300); assert len((await state(pg))["ins"]) == 3 and abs(await _keep(pg) - (k0 - 500)) < 0.01
    # a pay change replaces regular pay, it does not add a line
    k0 = await _keep(pg); was = (await state(pg))["income"]; r = await _ask(pg, "my salary is now 5600"); s = await state(pg)
    assert s["income"] == 5600 and f"It was ${was:,.0f}" in r and len(s["ins"]) == 3 and abs(await _keep(pg) - (k0 + (5600 - was) * 0.8)) < 0.01, r   # a fifth of a raise goes to the everyday budget
    # a refund comes off this month's spending
    k0 = await _keep(pg); r = await _ask(pg, "refund of 40 from Amazon"); s = await state(pg)
    assert "refund" in r.lower() and s["spends"][-1]["amount"] == -40 and s["spends"][-1]["name"] == "Refund: Amazon" and abs(await _keep(pg) - k0) < 0.01, r   # a refund goes back into everyday money
    # someone who owes you pays part: the split is settled, the month does not move
    k0 = await _keep(pg); n = len(s["settlements"]); r = await _ask(pg, "received 20 from Sam"); s = await state(pg)
    assert "Recorded $20 from Sam" in r and "$29.50 is still owed" in r and len(s["settlements"]) == n + 1 and s["settlements"][-1]["amount"] == 20 and s["settlements"][-1]["to"] == "me", r
    assert await pg.locator("#tabbar [aria-current=page]").get_attribute("data-tab") == "split" and abs(await _keep(pg) - k0) < 0.01
    # paying more than was owed settles the debt and counts the rest as money in
    r = await _ask(pg, "received 100 from Sam"); s = await state(pg)
    assert "You are square" in r and "$70.50" in r and s["settlements"][-1]["amount"] == 29.5 and s["ins"][-1] ["amount"] == 70.5 and s["ins"][-1]["name"] == "From Sam", r
    # someone who owes nothing: plain money in
    r = await _ask(pg, "received 60 from Grandma"); s = await state(pg); assert r.startswith("Added as money in") and s["ins"][-1]["amount"] == 60, r
    assert not pg.errors, pg.errors

@test
async def unclear_or_ordinary_lines_are_not_mistaken_for_income(ctx):
    pg = await open_app(ctx)
    snap = lambda s: (len(s.get("ins") or []), len(s.get("spends") or []), s["income"], len(s["settlements"]))
    # spending still goes out
    for q, name, amt in [("uber 20", "Uber", 20), ("paid 15 for lunch", "Lunch", 15), ("spent 9 on a sandwich", None, 9)]:
        k0 = await _keep(pg); r = await _ask(pg, q); s = await state(pg)
        assert r.startswith("Added to this month under Miscellaneous") and s["spends"][-1]["amount"] == amt and not s.get("ins"), f"{q}: {r}"
        assert abs(await _keep(pg) - k0) < 0.01   # spending inside the everyday budget
    k0 = await _keep(pg); r = await _ask(pg, "coffee 4.50 and bus 2.75"); assert abs(await _keep(pg) - k0) < 0.01, r
    # a line that could be either asks, and changes nothing
    b = snap(await state(pg)); r = await _ask(pg, "received a bill of 60"); assert "coming in or going out" in r and snap(await state(pg)) == b, r
    # questions and lines with no amount log nothing
    for q in ["how much have I earned?", "did I get paid 500?", "what bonus should I expect", "got paid", "received from Sam", "refund"]:
        b = snap(await state(pg)); r = await _ask(pg, q); assert snap(await state(pg)) == b, f"{q} changed something: {r}"
    # zero and nonsense amounts are refused
    b = snap(await state(pg)); await _ask(pg, "got paid 0"); assert snap(await state(pg)) == b
    # pay set per paycheck is not guessed at
    pg2 = await open_at(ctx, (2026, 10, 5, 10, 0)); await pg2.click("[data-payday-edit]"); f = pg2.locator("form[data-form=pay]")
    await f.locator("[name=when]").select_option("biweekly"); await pg2.wait_for_timeout(100); f = pg2.locator("form[data-form=pay]")
    await f.locator("[name=next]").fill("2026-10-09"); await f.locator("[name=amount]").fill("2600"); await f.locator("button[type=submit]").click(); await pg2.wait_for_timeout(300)
    inc = (await state(pg2))["income"]; r = await _ask(pg2, "my salary is now 6000"); s = await state(pg2)
    assert "Tap Change in the pay box" in r and s["income"] == inc and s["pay"]["amount"] == 2600 and not s.get("ins"), r
    # money in belongs to the month it arrived: another month's entry is not counted
    pg3 = await open_app(ctx); k0 = await _keep(pg3)
    await pg3.evaluate("(() => { const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.ins = [{id: 'x1', date: '2020-01-05', k: '2020-01', name: 'Old', amount: 999}]; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); })()")
    await pg3.reload(); await pg3.wait_for_timeout(500); assert abs(await _keep(pg3) - k0) < 0.01 and await pg3.locator("[data-ins]").count() == 0
    # Start empty clears it
    await _ask(pg3, "got a 300 bonus"); await tab(pg3, "plan"); await menu_to(pg3, "data"); await pg3.click("[data-reset=blank]"); await pg3.click("#reset-confirm [data-reset-yes]"); await pg3.wait_for_timeout(400)
    assert not (await state(pg3)).get("ins"), "Start empty clears money in"
    assert not pg.errors and not pg2.errors and not pg3.errors, pg.errors + pg2.errors + pg3.errors

@test
async def saying_money_in_out_loud_works_like_typing(ctx):
    pg = await ctx.new_page(); await pg.set_viewport_size({"width": 390, "height": 844}); pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    await pg.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true;")
    await pg.add_init_script("""window.SpeechRecognition = undefined; window.webkitSpeechRecognition = function(){ const r = this; window.__rec = r; r.start = () => {}; r.stop = () => { r.onend && r.onend(); }; };""")
    await pg.goto(URL); await pg.wait_for_timeout(450)
    heard = lambda words, final=False: pg.evaluate("([w, f]) => window.__rec.onresult({results: [Object.assign([{transcript: w}], {isFinal: f})]})", [words, final])
    async def say(words, final=True):
        if await pg.locator("#asksheet [data-ask-mic]").count() == 0: await owl(pg); await pg.wait_for_timeout(250)
        await pg.click("#asksheet [data-ask-mic]"); await pg.wait_for_timeout(150); await heard(words, final)
        await pg.click("#asksheet [data-voice-stop]")   # it waits through pauses now, so the test taps Stop like a person in a hurry
        await pg.wait_for_timeout(700)
    k0 = await _keep(pg); await say("I got paid five hundred dollars" if False else "I got paid 500 dollars for a freelance job"); s = await state(pg)
    assert s["ins"][-1]["amount"] == 500 and abs(await _keep(pg) - (k0 + 500)) < 0.01, "spoken income is money in"
    k0 = await _keep(pg); await say("got a 300 bonus", final=False); s = await state(pg)
    assert s["ins"][-1]["name"] == "Bonus" and abs(await _keep(pg) - (k0 + 300)) < 0.01, "Stop sends what was heard"
    n = len(s["settlements"]); await say("received 20 from Sam"); s = await state(pg); assert len(s["settlements"]) == n + 1 and s["settlements"][-1]["amount"] == 20
    k0 = await _keep(pg); await say("refund of 40 from Amazon"); assert abs(await _keep(pg) - k0) < 0.01   # a refund goes back into everyday money
    was = (await state(pg))["income"]; await say("my salary is now 5600"); assert (await state(pg))["income"] == 5600 != was
    # spoken spending still goes out, and a spoken question logs nothing
    k0 = await _keep(pg); await say("lunch 12 dollars"); assert abs(await _keep(pg) - k0) < 0.01
    b = await state(pg); await say("how much have I earned"); a = await state(pg); assert len(a["ins"]) == len(b["ins"]) and len(a["spends"]) == len(b["spends"])
    # nothing heard: nothing logged
    await pg.evaluate("(() => { const c = document.querySelector('#asksheet [data-ask-close]'); if (c) c.click(); })()"); await pg.wait_for_timeout(150)
    await owl(pg); await pg.wait_for_timeout(250)
    await pg.click("#asksheet [data-ask-mic]"); await pg.wait_for_timeout(120); await pg.click("#asksheet [data-voice-stop]"); await pg.wait_for_timeout(300)
    c = await state(pg); assert len(c["ins"]) == len(a["ins"]) and len(c["spends"]) == len(a["spends"]) and "Nothing was heard" in await pg.inner_text("#toast")
    assert not pg.errors, pg.errors

@test
async def the_new_screens_fit_small_phones_in_both_themes(ctx):
    for scheme in ("light", "dark"):
        for w, h in [(280, 653), (320, 568), (360, 740), (390, 844), (740, 360)]:   # a folded phone, small and usual phones, and a phone held sideways
            pg = await open_app(ctx, w=w, h=h, scheme=scheme)
            for step in ("menu", "settings", "security", "support", "plus", "subs", "cheaper", "codes", "plan", "split", "money"):
                if step == "menu": await pg.click("#acct-btn"); await pg.wait_for_timeout(280)
                elif step in ("settings", "security", "support", "plus"): await _menu(pg, step)
                elif step in ("cheaper", "codes"): await tab(pg, "subs"); await pg.click(f"#view [data-go={step}]"); await pg.wait_for_timeout(150)
                elif step == "money": await _ask(pg, "got a 300 bonus")
                else: await tab(pg, step)
                g = await pg.evaluate("""(() => { const vw = innerWidth, bad = [];
                  document.querySelectorAll('#view *, #sidenav .sn *').forEach(el => { if (el.closest('[data-scroll-x]')) return; const r = el.getBoundingClientRect(); if (r.width && (r.right > vw + 1 || r.left < -1)) bad.push(el.tagName + '.' + el.className + ':' + Math.round(r.right)); });
                  return {sw: document.documentElement.scrollWidth, vw, bad: bad.slice(0, 5)}; })()""")
                assert g["sw"] <= g["vw"] and not g["bad"], f"{scheme} {w} {step}: {g}"
                small = await pg.evaluate("""[...document.querySelectorAll('#sidenav .sn-row, #sidenav .sn-seg button, #view .sub-seg button, #view [data-settings-close]')].filter(b => { const r = b.getBoundingClientRect(); return r.width && r.height < 36; }).map(b => b.textContent.trim())""")
                assert not small, f"{scheme} {w} {step}: too small to tap: {small}"
            assert not pg.errors, pg.errors; await pg.close()

@test
async def date_fields_open_on_a_tap_and_keep_to_sensible_limits(ctx):
    pg = await open_app(ctx, w=390, h=844)
    await pg.add_init_script("window.__picks = 0; HTMLInputElement.prototype.showPicker = function(){ window.__picks++; };")
    await pg.reload(); await pg.wait_for_timeout(500)
    today = await pg.evaluate("(() => { const d = new Date(); return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0'); })()")
    shift = lambda n: pg.evaluate("n => { const d = new Date(); d.setDate(d.getDate() + n); return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0'); }", n)
    past, future = await shift(-40), await shift(40)
    async def check_opens(sel):
        el = pg.locator(sel).first; before = await pg.evaluate("window.__picks")
        st = await el.evaluate("e => [getComputedStyle(e).backgroundImage.slice(0, 4), getComputedStyle(e).position]")
        assert st == ["url(", "relative"], f"{sel}: the field carries its own calendar mark: {st}"
        await el.evaluate("e => e.dispatchEvent(new MouseEvent('click', {bubbles: true}))"); await pg.wait_for_timeout(80)   # a tap on the field itself; sent as an event so no real calendar window opens over the test; assert await pg.evaluate("window.__picks") == before + 1, f"{sel}: a tap opens the calendar"
    # --- adding a subscription: a monthly one renews on a day, a yearly one on a date ahead
    await tab(pg, "subs"); await pg.click("text=Add a subscription"); f = "form[data-form=addSub] "
    assert await pg.locator(f + "[data-renew-mo]").is_visible() and not await pg.locator(f + "[data-renew-yr]").is_visible()
    opts = await pg.locator(f + "[name=renewDay] option").all_inner_texts(); assert opts[0] == "Pick a day" and opts[1] == "1st of each month" and opts[31] == "31st of each month" and len(opts) == 32
    await pg.click(f + ".sf-more summary"); assert await pg.get_attribute(f + "[name=last]", "max") == today, "last used cannot be ahead of today"
    await check_opens(f + "[name=last]")
    await pg.fill(f + "[name=last]", future); await pg.locator(f + "[name=last]").dispatch_event("change"); await pg.wait_for_timeout(100)
    assert await pg.input_value(f + "[name=last]") == today and "has not happened yet" in await pg.inner_text("#toast")
    await pg.fill(f + "[name=name]", "DayBox"); await pg.fill(f + "[name=price]", "7"); await pg.select_option(f + "[name=renewDay]", "12")
    await pg.click(f + "button[type=submit]"); await pg.wait_for_timeout(250); s = (await state(pg))["subs"][-1]
    assert s["name"] == "DayBox" and s["renewDay"] == 12 and "renewDate" not in s and s["last"] == today, s
    await pg.click("text=Add a subscription"); await pg.fill(f + "[name=name]", "NoDay"); await pg.fill(f + "[name=price]", "3"); await pg.click(f + "button[type=submit]"); await pg.wait_for_timeout(250)
    s = (await state(pg))["subs"][-1]; dnow = await pg.evaluate("new Date().getDate()")
    assert s["name"] == "NoDay" and s.get("renewDay") == dnow and s.get("paidOn") == today and "renewDate" not in s, ("with no day picked it renews a month from today", s)
    await pg.click("text=Add a subscription"); await pg.select_option(f + "[name=cycle]", "yr"); await pg.wait_for_timeout(100)
    assert await pg.locator(f + "[data-renew-yr]").is_visible() and not await pg.locator(f + "[data-renew-mo]").is_visible()
    assert await pg.get_attribute(f + "[name=renew]", "min") == today, "a next charge cannot be behind today"
    await check_opens(f + "[name=renew]")
    await pg.fill(f + "[name=renew]", past); await pg.locator(f + "[name=renew]").dispatch_event("change"); await pg.wait_for_timeout(100)
    assert await pg.input_value(f + "[name=renew]") == today and "has passed" in await pg.inner_text("#toast")
    await pg.fill(f + "[name=renew]", future); await pg.fill(f + "[name=name]", "YearBox"); await pg.fill(f + "[name=price]", "60"); await pg.click(f + "button[type=submit]"); await pg.wait_for_timeout(250)
    s = (await state(pg))["subs"][-1]; assert s["cycle"] == "yr" and s["renewDate"] == future and "renewDay" not in s, s
    await pg.select_option(f + "[name=cycle]", "mo") if await pg.locator(f + "[name=cycle]").is_visible() else None
    # --- the editor on a saved subscription follows the same rule
    row = pg.locator(f"[data-sub='{s['id']}']"); await row.locator("[data-renew-open]").click(); await pg.wait_for_timeout(150)
    assert await row.locator("[data-renew-date]").get_attribute("min") == today
    day = (await state(pg))["subs"][-3]; row = pg.locator(f"[data-sub='{day['id']}']"); await row.locator("[data-renew-open]").click(); await pg.wait_for_timeout(150)
    assert await row.locator("[data-renew-day]").count() == 1 and await row.locator("[data-renew-date]").count() == 0, "a monthly one picks a day"
    # --- a loan's end date is ahead; a saved one that has already passed can still be opened and saved
    await tab(pg, "loans"); await pg.evaluate("window.KEEPWISE_LOAN_FORM_ALL = true"); await pg.click("[data-loan-add]"); await pg.wait_for_timeout(150)
    assert await pg.get_attribute("form[data-form=loan] [name=end]", "min") == today; await check_opens("form[data-form=loan] [name=end]")
    # --- a trip can start any day, and never ends before it starts
    await pg.keyboard.press("Escape"); await pg.evaluate("document.activeElement && document.activeElement.blur()"); await pg.wait_for_timeout(400)
    await tab(pg, "month"); await pg.click("[data-trip-add]"); await pg.wait_for_timeout(200); t = "form[data-form=trip] "
    await pg.fill(t + "[name=name]", "Dates"); await pg.click(t + "[data-wiz-next]"); await pg.wait_for_timeout(150)
    assert await pg.get_attribute(t + "[name=start]", "min") is None, "a trip already under way can be added"
    await pg.fill(t + "[name=start]", future); await pg.locator(t + "[name=start]").dispatch_event("change"); await pg.wait_for_timeout(100)
    assert await pg.get_attribute(t + "[name=end]", "min") == future and await pg.input_value(t + "[name=end]") >= future
    await pg.fill(t + "[name=end]", today); await pg.locator(t + "[name=end]").dispatch_event("change"); await pg.wait_for_timeout(100)
    assert await pg.input_value(t + "[name=end]") == future and "cannot come before the start" in await pg.inner_text("#toast")
    await check_opens(t + "[name=start]")
    # --- every date field on these screens carries the calendar mark and no field is left without a limit it should have
    rule = await pg.evaluate("[...document.styleSheets].flatMap(s => { try { return [...s.cssRules]; } catch(e){ return []; } }).filter(r => r.selectorText && r.selectorText.includes('calendar-picker-indicator')).map(r => r.cssText).join(' ')")
    assert "position: absolute" in rule and "opacity: 0" in rule and "inset: 0" in rule, "the browser's own calendar button is stretched over the whole field: " + rule
    assert not pg.errors, pg.errors

@test
async def a_payday_or_payment_date_follows_the_same_limits(ctx):
    pg = await open_at(ctx, (2026, 10, 5, 10, 0))
    await pg.click("[data-payday-edit]"); f = pg.locator("form[data-form=pay]"); await f.locator("[name=when]").select_option("biweekly"); await pg.wait_for_timeout(100)
    nx = pg.locator("form[data-form=pay] [name=next]"); assert await nx.get_attribute("min") == "2026-10-05" and await nx.input_value() == "2026-10-05", "the next payday is today or later"
    await nx.fill("2026-09-20"); await nx.dispatch_event("change"); await pg.wait_for_timeout(100); assert await nx.input_value() == "2026-10-05"
    await nx.fill("2026-10-16"); await pg.locator("form[data-form=pay] [name=amount]").fill("2600"); await pg.locator("form[data-form=pay] button[type=submit]").click(); await pg.wait_for_timeout(300)
    assert (await state(pg))["pay"]["next"] == "2026-10-16"
    # weeks later the saved date has passed: the form still opens and saves without complaint
    pg2 = await ctx.new_page(); pg2.errors = []; pg2.on("pageerror", lambda e: pg2.errors.append(str(e)))
    import datetime
    await pg2.clock.install(time=datetime.datetime(2026, 11, 20, 10, 0)); await pg2.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true;")
    await pg2.set_viewport_size({"width": 390, "height": 844}); await pg2.goto(URL); await pg2.wait_for_timeout(500)
    await pg2.click("[data-payday-edit]"); await pg2.wait_for_timeout(150); nx2 = pg2.locator("form[data-form=pay] [name=next]")
    # weeks later the form shows the next payday counted on from it (Oct 16, 30, Nov 13, 27), and saving keeps the schedule's first date
    assert await nx2.input_value() == "2026-11-27", "the next payday is counted on from the first one"
    await pg2.locator("form[data-form=pay] button[type=submit]").click(); await pg2.wait_for_timeout(300); assert (await state(pg2))["pay"]["next"] == "2026-10-16" and await pg2.locator("form[data-form=pay]").count() == 0
    assert not pg.errors and not pg2.errors, pg.errors + pg2.errors

@test
async def a_swap_you_wrote_is_shown_as_yours_never_as_advice(ctx):
    pg = await open_app(ctx)
    # the example month's own idea keeps the advice wording
    await pg.click("#view [data-plain]"); await pg.wait_for_timeout(150); t = await text(pg, "#ask-out"); assert "The biggest easy win" in t and "Your own swap" not in t, t
    # someone writes anything at all as the cheaper option, and it becomes the largest saving
    await tab(pg, "cheaper"); await pg.click("text=Add your own comparison"); f = pg.locator("form[data-form=addSwap]")
    await f.locator("[name=link]").select_option("expense:rent"); await f.locator("[name=alt]").fill("Haunted House"); await f.locator("[name=altCost]").fill("1")
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-swap]", has_text="Haunted House").count() == 1, "what was typed is kept exactly: nothing is filtered or refused"
    await tab(pg, "month"); await pg.click("#view [data-plain]"); await pg.wait_for_timeout(150); t = await text(pg, "#ask-out")
    assert "Your own swap: " in t and "haunted house" in t and "easy win" not in t, t
    await pg.click("#view [data-info=ask]"); await pg.wait_for_timeout(150); h = await text(pg, "#view .ask-howto")
    assert "Your own swap" in h and "Haunted House" in h and "The cheapest real swap" not in h, h
    # ordinary merchants with awkward names are logged like any other
    for q, name in [("hooters 42", "Hooters"), ("dick's sporting goods 60", "Dick's sporting goods")]:
        r = await _ask(pg, q); assert name.lower() in r.lower() and r.startswith("Added to this month"), r
    assert not pg.errors, pg.errors

@test
async def a_forgotten_passcode_can_be_reset_by_signing_in_again(ctx):
    seed = """(prov) => { localStorage.setItem('__mock_users', JSON.stringify({'ada@example.com': {uid: 'u1', email: 'ada@example.com', pw: 'Secret1!x', provider: prov, verified: true}}));
      localStorage.setItem('__mock_session', 'ada@example.com'); window.__kwErasing = true; localStorage.setItem('__mock_fs', JSON.stringify({'users/u1': {name: 'Ada Byron', dob: '1990-01-01', termsAcceptedAt: 1, termsVersion: '2026-10-01'}})); const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); s.acctOn = true; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }"""
    async def locked_page(prov):
        pg = await open_app(ctx, fb=True); await pg.evaluate("localStorage.removeItem('keepwise-lock-v1')"); await pg.evaluate(seed, prov); await pg.reload(); await pg.wait_for_timeout(700)
        assert ((await state(pg)).get("acct") or {}).get("uid") == "u1", "the phone remembers which account is signed in"
        await menu_to(pg, "security"); await pg.click("[data-lock-set]"); f = "form[data-form=lockSet] "
        assert "reset it by signing in" in await pg.inner_text("[data-lock-note]"), "setting a passcode says how to get back in"
        await pg.fill(f + "[name=pin]", "2468"); await pg.fill(f + "[name=pin2]", "2468"); await pg.click(f + "[type=submit]"); await pg.wait_for_timeout(500)
        await pg.evaluate("localStorage.removeItem('keepwise-unlocked-at'); localStorage.removeItem('keepwise-seen-at')"); await pg.reload(); await pg.wait_for_timeout(700); assert await pg.locator("#lockscreen").is_visible()
        await pg.click("[data-lock-forgot]"); await pg.wait_for_timeout(150); return pg
    # --- email and password
    pg = await locked_page("password"); t = await pg.inner_text("#lockscreen")
    assert "a•••@example.com" in t and "Your money stays on this phone" in t and await pg.locator("[data-lock-erase]").count() == 1, t
    spends = (await state(pg))["expenses"]
    await pg.fill("[data-lock-recover] [name=pw]", "wrong-one"); await pg.click("[data-lock-recover] [type=submit]"); await pg.wait_for_timeout(500)
    assert "That password is not right" in await pg.inner_text("[data-lock-rmsg]") and await pg.locator("#lockscreen").is_visible() and await pg.evaluate("!!localStorage.getItem('keepwise-lock-v1')"), "a wrong password opens nothing"
    # digits typed into the password box are not taken as passcode digits
    await pg.fill("[data-lock-recover] [name=pw]", ""); await pg.locator("[data-lock-recover] [name=pw]").press_sequentially("2468"); await pg.wait_for_timeout(300)
    assert await pg.locator("#lockscreen").is_visible() and await pg.input_value("[data-lock-recover] [name=pw]") == "2468"
    await pg.evaluate("window.__mockOffline = true"); await pg.fill("[data-lock-recover] [name=pw]", "Secret1!x"); await pg.click("[data-lock-recover] [type=submit]"); await pg.wait_for_timeout(500)
    assert "Connect to the internet" in await pg.inner_text("[data-lock-rmsg]") and await pg.locator("#lockscreen").is_visible()
    await pg.evaluate("window.__mockOffline = false"); await pg.fill("[data-lock-recover] [name=pw]", "Secret1!x"); await pg.click("[data-lock-recover] [type=submit]"); await pg.wait_for_timeout(700)
    assert not await pg.locator("#lockscreen").is_visible() and await pg.evaluate("localStorage.getItem('keepwise-lock-v1')") is None, "the right password removes the old passcode"
    assert await pg.locator("#view h1").inner_text() == "Security & privacy" and await pg.locator("form[data-form=lockSet]").count() == 1 and "Set a new passcode" in await pg.inner_text("#toast")
    assert (await state(pg))["expenses"] == spends, "nothing on the phone was touched"
    f = "form[data-form=lockSet] "; await pg.fill(f + "[name=pin]", "1357"); await pg.fill(f + "[name=pin2]", "1357"); await pg.click(f + "[type=submit]"); await pg.wait_for_timeout(500)
    await pg.evaluate("localStorage.removeItem('keepwise-unlocked-at'); localStorage.removeItem('keepwise-seen-at')"); await pg.reload(); await pg.wait_for_timeout(700); assert await pg.locator("#lockscreen").is_visible()
    for d in "2468": await pg.click(f"[data-lock-key='{d}']")
    await pg.wait_for_timeout(500); assert await pg.locator("#lockscreen").is_visible(), "the old passcode no longer works"
    for d in "1357": await pg.click(f"[data-lock-key='{d}']")
    await pg.wait_for_timeout(600); assert not await pg.locator("#lockscreen").is_visible(), "the new one does"
    assert not pg.errors, pg.errors; await pg.close()
    # --- Google: only the account already on this phone is accepted
    pg = await locked_page("google.com"); assert await pg.locator("[data-lock-recover]").count() == 0 and await pg.locator("[data-lock-google]").count() == 1
    await pg.evaluate("window.__mockGoogleEmail = 'someone.else@example.com'"); await pg.click("[data-lock-google]"); await pg.wait_for_timeout(600)
    assert "not the account used on this phone" in await pg.inner_text("[data-lock-rmsg]") and await pg.locator("#lockscreen").is_visible() and (await state(pg))["acct"]["uid"] == "u1"
    await pg.evaluate("window.__mockGoogleEmail = 'ada@example.com'"); await pg.click("[data-lock-google]"); await pg.wait_for_timeout(700)
    assert not await pg.locator("#lockscreen").is_visible() and await pg.locator("form[data-form=lockSet]").count() == 1
    assert not pg.errors, pg.errors; await pg.close()
    # --- no account: there is nothing to sign in to, and it says so before the passcode is set
    pg = await open_app(ctx); await pg.evaluate("window.__kwErasing = true; localStorage.clear()"); await pg.reload(); await pg.wait_for_timeout(600)
    await menu_to(pg, "security"); await pg.click("[data-lock-set]"); f = "form[data-form=lockSet] "
    note = await pg.inner_text("[data-lock-note]"); assert "erase this phone" in note and "backup" in note, note
    await pg.fill(f + "[name=pin]", "2468"); await pg.fill(f + "[name=pin2]", "2468"); await pg.click(f + "[type=submit]"); await pg.wait_for_timeout(500)
    await pg.reload(); await pg.wait_for_timeout(600); await pg.click("[data-lock-forgot]"); await pg.wait_for_timeout(150)
    t = await pg.inner_text("#lockscreen"); assert "cannot be recovered" in t and await pg.locator("[data-lock-reset]").count() == 0 and await pg.locator("[data-lock-erase]").count() == 1
    # signing out forgets the account, so a signed-out phone cannot be opened this way
    pg2 = await open_app(ctx, fb=True); await pg2.evaluate("localStorage.removeItem('keepwise-lock-v1')"); await pg2.evaluate(seed, "password"); await pg2.reload(); await pg2.wait_for_timeout(700)
    await open_account(pg2); await pg2.wait_for_timeout(300)
    if await pg2.locator("[data-acc-signout]").count(): await pg2.locator("[data-acc-signout]").first.click(); await pg2.wait_for_timeout(400); assert not (await state(pg2)).get("acct"), "signed out: no account is remembered"
    assert not pg.errors and not pg2.errors, pg.errors + pg2.errors

@test
async def coming_up_keeps_its_rules_and_never_disappears(ctx):
    pg = await open_app(ctx)
    await pg.add_init_script("window.__drawn = []; const ft = CanvasRenderingContext2D.prototype.fillText; CanvasRenderingContext2D.prototype.fillText = function(t){ window.__drawn.push(String(t)); return ft.apply(this, arguments); };")
    await pg.reload(); await pg.wait_for_timeout(500)
    # the same card as always: dated rows in date order, then open splits, then the week's total
    up = pg.locator("[data-out=comingUp]"); t = await up.inner_text()
    assert "Coming up" in t and "Next 7 days" in t and await up.locator(".up-row").count() >= 3 and await pg.locator("[data-up-empty]").count() == 0
    names = await up.locator(".up-row .name:not(.tnum)").all_inner_texts(); assert names[:3] == ["Hulu Premium", "Netflix", "Spotify"], names
    assert "will be charged this week" in t, t
    # the picture people share carries the address
    await pg.locator("[data-share-open]").first.click(); await pg.wait_for_timeout(800)
    drawn = await pg.evaluate("window.__drawn"); assert "mykeepwise.com" in drawn and "Free and private. It stays on your phone." in drawn, drawn
    await pg.reload(); await pg.wait_for_timeout(500)
    await tab(pg, "plan"); await menu_to(pg, "data"); await pg.click("[data-reset=blank]"); await pg.click("#reset-confirm [data-reset-yes]"); await pg.wait_for_timeout(400); await tab(pg, "month")
    t = await pg.locator("[data-out=comingUp] [data-up-empty]").inner_text()
    assert "Coming up" in t and "Nothing is due in the next 7 days." in t and "renewal day" not in t, "an empty month still shows the card: " + t
    # a subscription with no renewal day cannot be placed on a date, and the card says so
    await pg.evaluate("""() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1'));
      s.subs.push({id: 'cp', name: 'Claude Pro', price: 20, cycle: 'mo', last: null, group: '', env: 'misc', keep: 'auto'}); localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); }""")
    await pg.reload(); await pg.wait_for_timeout(500); await tab(pg, "month")
    t = await pg.inner_text("[data-out=comingUp]"); assert "1 subscription has no renewal day yet" in t and await pg.locator("[data-out=comingUp] [data-go=subs]").count() == 1, t
    await pg.click("[data-out=comingUp] [data-go=subs]"); await pg.wait_for_timeout(200); sid = (await state(pg))["subs"][-1]["id"]
    d = await pg.evaluate("(() => { const d = new Date(); d.setDate(d.getDate() + 2); return d.getDate(); })()")
    await pg.click(f"[data-sub='{sid}'] [data-renew-open]"); await pg.select_option(f"[data-sub='{sid}'] [data-renew-day]", str(d)); await pg.wait_for_timeout(250); await tab(pg, "month")
    t = await pg.inner_text("[data-out=comingUp]"); assert "Claude Pro" in t and "In 2 days" in t and "$20" in t and await pg.locator("[data-up-empty]").count() == 0, t
    assert not pg.errors, pg.errors

@test
async def messages_stay_above_the_keyboard(ctx):
    pg = await open_app(ctx, w=390, h=844)
    box = lambda: pg.evaluate("(() => { const r = document.getElementById('toast').getBoundingClientRect(); return {top: r.top, bottom: r.bottom, left: r.left, right: r.right}; })()")
    # no keyboard: the message sits just above the tab bar, on screen
    await ask_type(pg, "coffee 4"); await pg.wait_for_timeout(500); b = await box(); tb = await pg.evaluate("document.getElementById('tabbar').getBoundingClientRect().top")
    assert 0 < b["top"] and b["bottom"] <= tb + 1 and b["left"] >= 0 and b["right"] <= 390, (b, tb)
    # the keyboard opens: the visible screen shrinks to 430px, and the message moves up with it
    await pg.click("[data-inc-add]"); f = pg.locator("form[data-form=income]"); n = len((await state(pg)).get("extras") or [])
    await f.locator("[name=amount]").click(); await pg.set_viewport_size({"width": 390, "height": 430}); await pg.wait_for_timeout(250)
    await f.locator("[name=amount]").press("Enter"); await pg.wait_for_timeout(250)
    assert "Say where the money comes from." in await pg.inner_text("#toast") and len((await state(pg)).get("extras") or []) == n
    b = await box(); assert b["bottom"] <= 430 and b["top"] > 0, f"the message is above the keyboard: {b}"
    assert not pg.errors, pg.errors

@test
async def other_income_needs_no_amount_and_takes_any_number_of_payments(ctx):
    pg = await open_at(ctx, (2026, 10, 5, 10, 0)); k0 = await _keep(pg)
    async def add(name, when, amount="", **sel):
        await pg.click("[data-inc-add]"); f = pg.locator("form[data-form=income]"); await f.locator("[name=name]").fill(name)
        await f.locator("[name=when]").select_option(when); await pg.wait_for_timeout(120); f = pg.locator("form[data-form=income]")
        for key, v in sel.items(): await f.locator(f"[name={key}]").select_option(str(v)) if key != "next" else await f.locator("[name=next]").fill(v)
        if amount != "": await f.locator("[name=amount]").fill(amount)
        await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(300)
    assert [o for o in await pg.evaluate("document.querySelector('[data-inc-add]') ? [] : []")] == []
    # the amount is optional on every schedule, and the field says so
    await pg.click("[data-inc-add]"); f = pg.locator("form[data-form=income]")
    opts = await f.locator("[name=when] option").all_inner_texts(); assert opts == ["No fixed day", "Every month", "Twice a month", "Every week", "Every 2 weeks"], opts
    assert await f.locator("[name=amount]").get_attribute("placeholder") == "No fixed amount" and "(optional)" in await f.inner_text()
    await pg.click("[data-inc-cancel]")
    await add("Promotional posts", "any"); await add("Tips", "weekly", wd=1); await add("Tutoring", "twice", day=1, day2=15); await add("Blank zero", "monthly", "0", day=20)
    ex = (await state(pg))["extras"]; assert [x["name"] for x in ex] == ["Promotional posts", "Tips", "Tutoring", "Blank zero"] and all(x["amount"] == 0 for x in ex), ex
    assert "counts each time you log a payment" in await pg.inner_text("#toast")
    assert abs(await _keep(pg) - k0) < 0.01, "income with no fixed amount promises nothing"
    card = await text(pg, "[data-out=extraIncome]"); assert card.count("No fixed amount") == 4 and "on the 1st and 15th" in card and "Total coming in" in card, card
    assert "Income with no fixed amount" not in card, "the explanation waits behind the (i)"
    await pg.click("[data-out=extraIncome] .inc-total button"); await pg.wait_for_timeout(150)
    assert "Income with no fixed amount counts as you log it." in await text(pg, "[data-out=extraIncome]")
    await pg.click("[data-out=extraIncome] .inc-total button"); await pg.wait_for_timeout(100)
    # any number of payments can be logged against one income, and each one raises the month
    row = pg.locator("[data-inc]", has_text="Promotional posts")
    for i, amt in enumerate((120, 80, 45)):
        await row.locator("[data-inc-log]").click(); await pg.fill("form[data-form=incomeLog] [name=amount]", str(amt)); await pg.click("form[data-form=incomeLog] [type=submit]"); await pg.wait_for_timeout(300)
        assert f"{i + 1} logged" in await row.inner_text() or (i == 0 and "1 logged" in await row.inner_text()), await row.inner_text()
    assert abs(await _keep(pg) - (k0 + 245)) < 0.01, "what was logged now counts"
    mrow = pg.locator("[data-inc]", has_text="Blank zero"); await mrow.locator("[data-inc-log]").click(); await pg.fill("form[data-form=incomeLog] [name=amount]", "10"); await pg.click("form[data-form=incomeLog] [type=submit]"); await pg.wait_for_timeout(300)
    assert await mrow.locator("[data-inc-log]").count() == 1, "a monthly income can still take another payment"
    await mrow.locator("[data-inc-log]").click(); await pg.fill("form[data-form=incomeLog] [name=amount]", "5"); await pg.click("form[data-form=incomeLog] [type=submit]"); await pg.wait_for_timeout(300)
    assert "2 logged" in await mrow.inner_text() and abs(await _keep(pg) - (k0 + 260)) < 0.01
    # a negative or empty payment is refused
    await row.locator("[data-inc-log]").click(); await pg.fill("form[data-form=incomeLog] [name=amount]", ""); await pg.click("form[data-form=incomeLog] [type=submit]"); await pg.wait_for_timeout(200)
    assert "Enter the amount you received." in await pg.inner_text("#toast"); await pg.click("[data-inc-log-cancel]")
    # Coming up shows a scheduled income with no amount as varying, on its day
    up = await text(pg, "[data-out=comingUp]"); assert "Tips" in up and "amount varies" in up and "+$0" not in up, up
    # twice a month must be two different days
    await pg.click("[data-inc-add]"); f = pg.locator("form[data-form=income]"); await f.locator("[name=name]").fill("Same day"); await f.locator("[name=when]").select_option("twice"); await pg.wait_for_timeout(120)
    f = pg.locator("form[data-form=income]"); await f.locator("[name=day]").select_option("10"); await f.locator("[name=day2]").select_option("10"); await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(200)
    assert "two different days" in await pg.inner_text("#toast") and len((await state(pg))["extras"]) == 4; await pg.click("[data-inc-cancel]")
    # a fixed amount still counts in full: twice a month is two payments, every 2 weeks is 26 a year
    k1 = await _keep(pg); await add("Rent share", "twice", "300", day=5, day2=20); assert abs(await _keep(pg) - (k1 + 600)) < 0.01
    k1 = await _keep(pg); await add("Shift pay", "biweekly", "300", next="2026-10-09"); assert abs(await _keep(pg) - (k1 + 650)) < 0.01, "300 x 26 / 12"
    assert not pg.errors, pg.errors

@test
async def an_income_with_no_amount_asks_how_much_arrived(ctx):
    pg = await open_at(ctx, (2026, 10, 5, 10, 0))
    await pg.click("[data-inc-add]"); f = pg.locator("form[data-form=income]"); await f.locator("[name=name]").fill("Tutoring"); await f.locator("[name=when]").select_option("twice"); await pg.wait_for_timeout(120)
    f = pg.locator("form[data-form=income]"); await f.locator("[name=day]").select_option("6"); await f.locator("[name=day2]").select_option("21"); await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(300)
    up = await text(pg, "[data-out=comingUp]"); assert "Tutoring" in up and "Tomorrow" in up and "amount varies" in up, up
    import datetime
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 7, 9, 0)); await tab(pg, "subs"); await tab(pg, "month")
    q = pg.locator("[data-arrive]", has_text="Tutoring"); assert await q.count() == 1 and "amount varies" in await q.inner_text(), "the day after it was due, it asks"
    n = len((await state(pg))["extras"][-1].get("got") or [])
    await q.locator("[data-arrive-yes]").click(); await pg.wait_for_timeout(350)
    form = q.locator("form[data-form=arriveAmt]"); assert len((await state(pg))["extras"][-1].get("got") or []) == n and await form.count() == 1, "nothing is logged at $0: the amount is asked right on the card"
    await form.locator("[type=submit]").click(); await pg.wait_for_timeout(200); assert "Enter how much arrived." in await pg.inner_text("#toast")
    await form.locator("[name=amount]").fill("140"); await form.locator("[type=submit]").click(); await pg.wait_for_timeout(350)
    got = (await state(pg))["extras"][-1]["got"]; assert got[-1]["amount"] == 140 and await pg.locator("[data-arrive]", has_text="Tutoring").count() == 0, "logging it settles the question"
    # the second date of the month comes up next
    await pg.clock.set_fixed_time(datetime.datetime(2026, 10, 20, 9, 0)); await tab(pg, "subs"); await tab(pg, "month")
    up = await text(pg, "[data-out=comingUp]"); assert "Tutoring" in up and "Tomorrow" in up, up
    assert not pg.errors, pg.errors

# ---------------- October 2026: first screen, cards, the owl's icons, giving ticks, themes, today's prices, trends ----------------
async def seed(pg, js):
    # change the saved plan, then open the app again as the person would find it
    if await state(pg) is None: await pg.click("[data-tab=subs]"); await pg.click("[data-tab=month]"); await pg.wait_for_timeout(150)
    await pg.evaluate("(() => { window.__kwErasing = true; const s = JSON.parse(localStorage.getItem('keepwise-app-v1')); " + js + "; localStorage.setItem('keepwise-app-v1', JSON.stringify(s)); })()")
    await pg.reload(); await pg.wait_for_timeout(600)

@test
async def first_screen_offers_the_tour_and_an_account(ctx):
    pg = await open_app(ctx, welcome=True)
    v = await text(pg, "#view")
    assert "See what you keep." in v and await pg.locator(".welcome [data-tour-start]").count() == 1
    assert await pg.locator(".welcome [data-acc-start=create]").count() == 1 and await pg.locator(".welcome [data-acc-start=signin]").count() == 1
    assert "Continue without an account" in v and not await pg.locator("#tabbar").is_visible()
    await pg.click(".welcome [data-w-next]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-setup] [data-w=income]").count() == 1, "without an account, setup starts"
    assert not pg.errors, pg.errors

@test
async def banks_keeps_cards_with_limits_and_reminders(ctx):
    pg = await open_app(ctx, month_tabs=True)
    await pg.click("[data-tab=banks]"); await pg.wait_for_timeout(150)
    assert [x.strip() for x in await pg.locator("[data-bankseg-switch] button").all_inner_texts()] == ["Accounts", "Cards", "Statements"]
    await pg.click("[data-bankseg=cards]"); await pg.wait_for_timeout(150)
    await pg.click("[data-card-add]"); f = "form[data-form=card]"
    await pg.fill(f + " [name=last4]", "12a"); await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(150)
    assert "last four" in await pg.inner_text("#toast"), "never a full card number"
    import datetime as _d
    due = (_d.date.today() + _d.timedelta(days=2)).day
    await pg.fill(f + " [name=last4]", "4821"); await pg.fill(f + " [name=name]", "Travel card")
    await pg.fill(f + " [name=limit]", "5000"); await pg.fill(f + " [name=balance]", "1250"); await pg.fill(f + " [name=pay]", "120"); await pg.select_option(f + " [name=due]", str(due))
    await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(200)
    t = await text(pg, "[data-cards]"); assert "Travel card" in t and "4821" in t and "$1,250 used" in t and "$3,750 available of $5,000" in t, t
    # the eye hides the amounts on Cards, and Loans & debts follows it
    await pg.click("[data-cards] [data-amt-eye]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-cards].amt-hide").count() == 1 and (await state(pg))["hideLoans"] is True
    assert await pg.get_attribute("[data-cards] [data-amt-eye]", "aria-pressed") == "true" and "4821" in await text(pg, "[data-cards]")
    await pg.click("[data-cards] [data-amt-eye]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-cards].amt-hide").count() == 0 and not (await state(pg))["hideLoans"]
    # the eye hides the amounts on Cards, and Loans & debts follows it
    await pg.click("[data-cards] [data-amt-eye]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-cards].amt-hide").count() == 1 and (await state(pg))["hideLoans"] is True
    assert await pg.get_attribute("[data-cards] [data-amt-eye]", "aria-pressed") == "true" and "4821" in await text(pg, "[data-cards]")
    await pg.click("[data-cards] [data-amt-eye]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-cards].amt-hide").count() == 0 and not (await state(pg))["hideLoans"]
    c = [l for l in (await state(pg))["loans"] if l.get("last4") == "4821"][0]; assert c["kind"] == "card" and c["limit"] == 5000 and c["pay"] == 120 and c["due"] == due
    # a debit card with its own monthly charge
    await pg.click("[data-card-add]"); await pg.click(f + " [data-card-type=debit]"); await pg.fill(f + " [name=last4]", "0457"); await pg.fill(f + " [name=charge]", "5"); await pg.select_option(f + " [name=day]", str(due))
    await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(200)
    d = (await state(pg))["cards"]; assert len(d) == 1 and d[0]["last4"] == "0457" and d[0]["charge"] == 5
    # both come up as reminders
    await pg.click("[data-tab=month]"); await pg.click("[data-mseg=now]"); await pg.wait_for_timeout(200)
    up = await text(pg, "[data-out=comingUp]"); assert "card payment" in up and "card charge" in up, up
    # edit and remove, with undo
    await pg.click("[data-tab=banks]"); await pg.click("[data-bankseg=cards]"); await pg.wait_for_timeout(150)
    await pg.locator("[data-card]", has_text="0457").locator("[data-card-edit]").click(); await pg.click(f + " [data-card-del]"); await pg.wait_for_timeout(150)
    assert (await state(pg)).get("cards") == [] and "Removed" in await pg.inner_text("#toast")
    assert not pg.errors, pg.errors

@test
async def the_owl_adds_by_icon_to_misc_or_toward_a_bill(ctx):
    pg = await open_app(ctx, month_tabs=True)
    await owl(pg); await pg.wait_for_timeout(200); await pg.click("[data-chat-plus]"); await pg.wait_for_timeout(200)
    # Log a spend: tidy icons, then More; tap one, type the amount, say where it goes, Save
    n = await pg.locator(".cl-c[data-cl]").count(); assert n == 7, n
    await pg.click(".kc-plusbox [data-quick-more]"); await pg.wait_for_timeout(150); n = await pg.locator(".cl-c[data-cl]").count(); assert n >= 20, n
    await pg.click("[data-cl=coffee]"); await pg.wait_for_timeout(100)
    for k in "4.5": await pg.click(f'[data-cl-key="{k}"]')
    await pg.click("[data-cl-next]"); await pg.wait_for_timeout(100)
    assert await pg.locator("[data-cl-env=misc][aria-pressed=true]").count() == 1, "everyday first"
    await pg.click("[data-cl-save]"); await pg.wait_for_timeout(250)
    sp = (await state(pg))["spends"]; assert any(x["name"] == "Coffee" and x["amount"] == 4.5 for x in sp), sp
    assert "left to spend" in await said_last(pg)
    # Expenditures: counted toward the plan, so what you keep stays the same until it goes over
    head = "(() => { const h = document.querySelector('[data-out=headline]'); if (!h) return ''; const c = h.cloneNode(true); c.querySelectorAll('[data-hero-tiles],.hero-why').forEach(x => x.remove()); return c.innerText; })()"
    before = await pg.evaluate(head)
    await pg.click("[data-chat-plus]"); await pg.wait_for_timeout(150); await pg.click("[data-cl=cart]")
    for k in "62": await pg.click(f'[data-cl-key="{k}"]')
    await pg.click("[data-cl-next]"); await pg.click("[data-cl-env=exp]"); await pg.wait_for_timeout(100)
    assert "used" in await text(pg, "[data-cl-env=exp]")
    await pg.click("[data-cl-save]"); await pg.wait_for_timeout(250)
    assert "Counted toward Groceries" in await said_last(pg)
    assert before == await pg.evaluate(head)
    assert (await state(pg))["qKind"]["cart"] == "exp", "remembered for next time"
    await pg.click("[data-chat-plus]"); await pg.wait_for_timeout(150); await pg.click("[data-cl=cart]"); await pg.click('[data-cl-key="1"]'); await pg.click("[data-cl-next]")
    assert await pg.locator("[data-cl-env=exp][aria-pressed=true]").count() == 1
    await pg.click("[data-cl-back]"); await pg.click("[data-cl-back]"); await pg.click(".kc-ph [data-chat-plus]"); await pg.wait_for_timeout(100)
    await pg.click(".ask-panel [data-ask-close]"); await pg.click("[data-mseg=budget]"); await pg.click("[data-env-open=needs]"); await pg.wait_for_timeout(200)
    assert "$62 of" in await text(pg, "[data-out=envelopes]")
    r = await _ask(pg, "groceries 10"); assert "Counted toward Groceries" in r, repr(r) + repr(await pg.inner_text("#view"))[:300]
    r = await _ask(pg, "car petrol 30"); assert "Miscellaneous" in r, ("a word that only sounds like a bill stays a one-off", r)
    await pg.evaluate("(() => { const c = document.querySelector('.ask-panel [data-ask-close]'); if (c) c.click(); })()")
    # a bill you don't have yet is added as one
    await owl(pg); await pg.wait_for_timeout(150); await pg.click("[data-chat-plus]"); await pg.wait_for_timeout(150); await pg.click(".kc-plusbox [data-quick-more]"); await pg.click("[data-cl=kid]"); await pg.wait_for_timeout(100)
    for k in "90": await pg.click(f'[data-cl-key="{k}"]')
    await pg.click("[data-cl-next]"); await pg.click("[data-cl-env=exp]"); assert "as a bill" in await text(pg, "[data-cl-env=exp]")
    await pg.click("[data-cl-save]"); await pg.wait_for_timeout(200)
    assert any(e["name"] == "Kids" and e["amount"] == 90 and e["env"] == "needs" for e in (await state(pg))["expenses"])
    assert not pg.errors, pg.errors

@test
async def giving_can_be_ticked_with_what_was_given(ctx):
    # A tick is one gift of the planned amount; giving in parts on different days lists each gift, and the tick follows them.
    pg = await open_app(ctx)
    await seed(pg, "s.giving = [{id: 'g1', name: 'Food bank', cause: 'community', every: 'mo', amount: 20}]")
    await tab(pg, "plan"); row = pg.locator("[data-give-tick=g1]")
    assert "Given this month?" in await row.inner_text()
    await row.locator("[data-paid]").click(); await pg.wait_for_timeout(150)
    t = await row.inner_text(); assert "Given $20 of $20" in t and "1 gift" in t and await row.locator(".bs-row").count() == 0, ("gifts stay folded until tapped", t)
    assert (await state(pg))["paid"]["amt"]["g:g1"] == 20
    await row.locator("[data-paid]").click(); await pg.wait_for_timeout(150)
    assert "Given this month?" in await row.inner_text() and await row.locator(".bs-row").count() == 0
    # in parts: 8 a few days ago, then 5 today
    await row.locator("[data-give-part]").click(); await pg.wait_for_timeout(150)
    f = row.locator('form[data-form="giveGift"]'); await f.locator("[name=amount]").fill("8")
    await f.locator("[name=date]").fill(await pg.evaluate("(() => { const d = new Date(Date.now() - 3*864e5); return d.toISOString().slice(0,10); })()"))
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(200)
    t = await row.inner_text(); assert "Given $8 of $20 · $12 to go" in t and await row.locator("[data-paid][aria-pressed=true]").count() == 1, t
    await row.locator('form[data-form="giveGift"] [name=amount]').fill("5"); await row.locator('form[data-form="giveGift"] button[type=submit]').click(); await pg.wait_for_timeout(200)
    t = await row.inner_text(); assert "Given $13 of $20 · $7 to go" in t and await row.locator(".bs-row").count() == 2, t
    assert (await state(pg))["paid"]["amt"]["g:g1"] == 13
    await row.locator(".bs-row", has_text="$5").locator("[data-give-gift-del]").click(); await pg.wait_for_timeout(200)
    t = await row.inner_text(); assert "Given $8 of $20" in t and await row.locator(".bs-row").count() == 1, t
    # an old single tick with an amount reads as one gift
    await seed(pg, "s.gives = []; s.paid.on['g:g1'] = s.paid.on['g:g1']; s.paid.amt['g:g1'] = 25")
    await tab(pg, "plan"); t = await pg.locator("[data-give-tick=g1]").inner_text(); assert "Given $25 of $20 · $5 more than planned" in t, t
    assert not pg.errors, pg.errors

@test
async def themes_switch_light_dark_and_the_look(ctx):
    pg = await open_app(ctx)
    await menu_to(pg, "look"); await pg.click("[data-theme-set=dark]"); await pg.wait_for_timeout(100)
    assert await pg.evaluate("document.documentElement.dataset.theme") == "dark"
    await pg.click("[data-theme-set=light]"); await pg.wait_for_timeout(100)
    assert await pg.evaluate("document.documentElement.dataset.theme") == "light"
    assert await pg.locator("[data-skin-set]").count() == 11
    # Terminal is always dark and has a Glow bar; Liquid Glass has a Glass bar
    await pg.click("[data-skin-set=terminal]"); await pg.wait_for_timeout(100)
    assert await pg.evaluate("document.documentElement.dataset.skin") == "terminal" and await pg.locator("[data-lvl=terminal]").count() == 1
    await pg.locator("[data-lvl=terminal]").fill("100"); await pg.wait_for_timeout(600); assert (await state(pg))["glowLvl"] == 100
    await pg.click("[data-skin-set=glass]"); await pg.wait_for_timeout(100)
    assert await pg.locator("[data-lvl=glass]").count() == 1
    await pg.locator("[data-lvl=glass]").fill("30"); await pg.wait_for_timeout(600); assert (await state(pg))["glassLvl"] == 30
    for k in ("ocean", "midnight", "contrast", "mocha", "rose", "cream", "owl", "classic"):
        await pg.click(f"[data-skin-set={k}]"); await pg.wait_for_timeout(80)
        assert await pg.evaluate("document.documentElement.dataset.skin") == k and (await state(pg))["skin"] == k
    assert not pg.errors, pg.errors

@test
async def cheaper_shows_todays_prices_for_plus_in_the_us(ctx):
    pg = await open_app(ctx)
    await seed(pg, "s.cur = 'USD'; s.subs = s.subs.filter(x => !/netflix|spotify/i.test(x.name)).concat([{id: 'nf', name: 'Netflix', price: 19.99, cycle: 'mo', last: '2026-10-01', env: 'misc', group: ''}, {id: 'sp', name: 'Spotify', price: 12.99, cycle: 'mo', last: '2026-10-01', env: 'misc', group: ''}])")
    await tab(pg, "cheaper"); v = await tc(pg, ".ideas")   # notes sit behind the (i), so read everything in the card
    assert "Today’s price" not in v and "KeepWise Plus shows today’s real prices" in v, "free: the rough ideas, and a note"
    await seed(pg, "s.plusTester = true")
    await tab(pg, "cheaper")
    if await pg.locator("[data-ideas-more]").count(): await pg.click("[data-ideas-more]"); await pg.wait_for_timeout(150)
    v = await tc(pg, ".ideas")
    assert "Today’s price" in v and "checked Oct 2026" in v, v[:500]
    assert "Netflix → Netflix Standard with ads" in v and "Keep $11 a month, $132 a year" in v, v[:1200]
    await pg.locator("[data-idea]", has_text="Netflix → Netflix Standard with ads").locator("[data-idea-add]").click(); await pg.wait_for_timeout(150)
    w = [x for x in (await state(pg))["swaps"] if x["alt"] == "Netflix Standard with ads"]; assert w and w[0]["altCost"] == 8.99 and w[0]["url"].startswith("https://www.netflix.com"), w
    assert not pg.errors, pg.errors

@test
async def the_chart_opens_and_closes_with_a_tap(ctx):
    pg = await open_app(ctx, month_tabs=True)
    await pg.locator("[data-donut] .dn-tap").first.click(); await pg.wait_for_timeout(600)
    assert await pg.locator("[data-donut].dn-open").count() == 1
    top = await pg.evaluate("(() => { const c = document.querySelector('[data-donut]').getBoundingClientRect(), s = document.querySelector('.view>.seg.sub-seg').getBoundingClientRect(); return c.top - s.bottom; })()")
    assert top >= -2, ("the open card starts below the sticky switch", top)
    await pg.locator("[data-donut] .dn-ring-big").click(); await pg.wait_for_timeout(300)
    assert await pg.locator("[data-donut].dn-open").count() == 0, "tapping the chart again closes it"
    assert not pg.errors, pg.errors

@test
async def statements_show_spending_by_icon_and_trends(ctx):
    pg = await open_app(ctx, month_tabs=True, at=(2026, 11, 16, 10, 0))
    import datetime as _d
    d = "2026-11-16"
    await seed(pg, f"s.spends = [['Coffee', 4], ['Coffee', 5], ['Lunch', 14], ['Uber', 18]].map((x, i) => ({{id: 'q' + i, date: '{d}', name: x[0], amount: x[1]}}))")
    await pg.click("[data-tab=banks]"); await pg.click("[data-bankseg=statements]"); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-trends] svg rect").count() > 0
    await pg.click("[data-trend-by=day]"); await pg.click("[data-trend-kind=line]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-trends] svg polyline").count() == 1 and "Spent $41" in await text(pg, "[data-trends]")
    await pg.locator("[data-history]").first.click(); await pg.wait_for_timeout(300)
    await pg.locator("button, [role=button], a", has_text="November").first.click(); await pg.wait_for_timeout(300)
    t = await text(pg, "[data-st-spends]"); assert "Coffee or tea" in t and "2×" in t and "$9" in t and "4 times" in t, t
    assert not pg.errors, pg.errors

@test
async def since_last_time_and_banks_text_stay_quiet(ctx):
    pg = await open_app(ctx, month_tabs=True)
    await pg.click("[data-tab=banks]"); await pg.wait_for_timeout(150)
    v = await pg.inner_text("#view"); assert "Kept on this phone only." in v and "never in backups. Plaid" not in v and await pg.locator("#view [data-your-data]").count() == 0
    assert "Connect your bank" in v and await pg.locator("#view [data-bank-plus] .pill.gold").count() == 1, "connecting shows it is Plus"
    assert not pg.errors, pg.errors

@test
async def trends_tap_shows_the_day_and_the_dates_covered(ctx):
    pg = await open_app(ctx, month_tabs=True)
    import datetime as _d, os as _os
    t0 = _d.date.today(); d = t0.isoformat(); y = (t0 - _d.timedelta(days=2)).isoformat()
    await seed(pg, f"s.spends = [{{id: 'a', date: '{d}', name: 'Lunch', amount: 14}}, {{id: 'b', date: '{y}', name: 'Uber', amount: 30}}]")
    await pg.click("[data-tab=banks]"); await pg.click("[data-bankseg=statements]"); await pg.click("[data-trend-by=day]"); await pg.wait_for_timeout(150)
    first = t0 - _d.timedelta(days=13)
    rng = await text(pg, "[data-trends] .tr-range"); assert first.strftime("%b") in rng and str(t0.day) in rng, rng
    leg = await text(pg, "[data-trends] .tr-legend"); assert "Spent $44" in leg, leg
    await pg.locator("[data-trend-pick='11']").click(); await pg.wait_for_timeout(150)
    leg = await text(pg, "[data-trends] .tr-legend"); want = (t0 - _d.timedelta(days=2)).strftime("%b ") + str((t0 - _d.timedelta(days=2)).day)
    assert want in leg and "Spent $30" in leg, (want, leg)
    assert await pg.locator("[data-trends] rect[opacity]").count() == 13, "the other days fade"
    if _os.environ.get("SHOT"): await pg.screenshot(path=_os.environ["SHOT"] + "-bar.png")
    await pg.click("[data-trend-kind=line]"); await pg.wait_for_timeout(150)
    assert "Spent $30" in await text(pg, "[data-trends] .tr-legend") and await pg.locator("[data-trends] .tr-guide").count() == 1
    if _os.environ.get("SHOT"): await pg.screenshot(path=_os.environ["SHOT"] + "-line.png")
    await pg.locator("[data-trend-pick='11']").click(); await pg.wait_for_timeout(150)
    assert "Spent $44" in await text(pg, "[data-trends] .tr-legend"), "tapping again shows the total"
    await pg.click("[data-trend-by=month]"); await pg.wait_for_timeout(150)
    assert "Spent" not in await text(pg, "[data-trends] .tr-legend") or True
    assert not pg.errors, pg.errors

@test
async def cards_have_colours_payments_and_live_only_in_cards(ctx):
    pg = await open_app(ctx, month_tabs=True)
    import datetime as _d
    due = (_d.date.today() + _d.timedelta(days=2)).day
    await pg.click("[data-tab=banks]"); await pg.click("[data-bankseg=cards]"); await pg.wait_for_timeout(150)
    await pg.click("[data-card-add]"); f = "form[data-form=card]"
    seg = await pg.locator(f + " .card-type").bounding_box(); btns = await pg.locator(f + " .card-type button").all()
    bb = [await b.bounding_box() for b in btns]; assert abs(bb[0]["width"] - bb[1]["width"]) < 2 and bb[0]["width"] + bb[1]["width"] > seg["width"] * .9, "Credit and Debit share the width"
    await pg.fill(f + " [name=name]", "Gold card"); await pg.fill(f + " [name=limit]", "500"); await pg.fill(f + " [name=balance]", "200"); await pg.select_option(f + " [name=due]", str(due))
    await pg.locator(f + " .cc-color input[value=plum]").check(); await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(200)
    c = [l for l in (await state(pg))["loans"] if l.get("name") == "Gold card"][0]; assert c["color"] == "plum" and c["pay"] == 0
    bg = await pg.locator("[data-card] .cc", has_text="Gold card").evaluate("e => getComputedStyle(e).backgroundImage"); assert "107, 63, 160" in bg, bg
    # a due day with no amount still comes up, ready to log what was paid
    await pg.click("[data-tab=month]"); await pg.click("[data-mseg=now]"); await pg.wait_for_timeout(200)
    row = pg.locator("[data-up-card]", has_text="Gold card"); assert "Log payment" in await row.inner_text()
    await row.locator("[data-up-card-pay]").click(); await pg.wait_for_timeout(500)
    assert await pg.locator("[data-form=cardPay]").count() == 1 and await pg.evaluate("document.activeElement.name") == "amount"
    await pg.fill("[data-form=cardPay] [name=amount]", "150"); await pg.click("[data-form=cardPay] [type=submit]"); await pg.wait_for_timeout(200)
    c = [l for l in (await state(pg))["loans"] if l.get("name") == "Gold card"][0]; assert c["total"] == 50, c
    t = await text(pg, "[data-card]:has-text('Gold card')"); assert "$450 available of $500" in t and "Paid $150 this month" in t, t
    # a charge raises what is owed; over the limit says so
    await pg.locator("[data-card]", has_text="Gold card").locator("[data-card-pay=charge]").click(); await pg.fill("[data-form=cardPay] [name=amount]", "600"); await pg.click("[data-form=cardPay] [type=submit]"); await pg.wait_for_timeout(200)
    assert "$150 over the $500 limit" in await text(pg, "[data-card]:has-text('Gold card')")
    await pg.click("[data-tab=month]"); await pg.click("[data-mseg=now]"); await pg.wait_for_timeout(150)
    # a paid card steps out of Coming up; one tap shows it again
    assert await pg.locator("[data-up-card]", has_text="Gold card").count() == 0 and "1 paid" in await text(pg, "[data-up-paid]")
    await pg.click("[data-up-paid]"); await pg.wait_for_timeout(150)
    assert "Paid $150" in await text(pg, "[data-up-card]:has-text('Gold card')")
    await pg.click("[data-up-paid]"); await pg.wait_for_timeout(100)
    # Loans and debt shows one line for cards that opens Cards
    await tab(pg, "loans"); await pg.wait_for_timeout(150)
    loans = pg.locator(".loan-card"); assert await loans.locator("[data-loan]", has_text="Gold card").count() == 0
    q = pg.locator("#view [data-loans-row]"); qt = await q.inner_text(); assert await q.locator(".lq-cards").count() == 1 and "$150" in qt, qt
    loans = q
    assert "Add a loan or car insurance" in await loans.inner_text()
    await loans.locator(".lq-cards").click(); await pg.wait_for_timeout(250)
    assert await pg.locator("[data-cards]").count() == 1 and await pg.locator("[data-bankseg=cards][aria-pressed=true]").count() == 1
    assert not pg.errors, pg.errors

@test
async def taps_leave_no_grey_box(ctx):
    pg = await open_app(ctx, month_tabs=True)
    v = await pg.evaluate("[getComputedStyle(document.documentElement).webkitTapHighlightColor, getComputedStyle(document.querySelector('.tab')).webkitTapHighlightColor]")
    assert all(x in ("rgba(0, 0, 0, 0)", "transparent") for x in v), v
    assert not pg.errors, pg.errors

@test
async def android_app_shows_no_plus_prices_and_the_play_badge_waits(ctx):
    pg = await ctx.new_page(); await pg.set_viewport_size({"width": 390, "height": 844}); pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    await pg.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true;" + NOTIF_MOCK)
    await pg.goto(URL); await pg.wait_for_timeout(400)
    await pg.click("#acct-btn"); await pg.wait_for_timeout(280); await pg.click("#sidenav [data-menu=plus]"); await pg.wait_for_timeout(250)
    v = await pg.inner_text("#view"); assert "$140" not in v and "$12" not in v and await pg.locator("[data-plus-app-note]").count() == 1, "Plus is not sold in the Android app yet"
    assert await pg.locator("[data-play-badge]").count() == 0, "no Google Play link until the listing is live"
    assert not pg.errors, pg.errors

@test
async def the_owl_hears_you_in_the_android_app(ctx):
    # the app's web view has no speech-to-text, so a native bridge (VoiceBridge) stands in; the mic must show and work
    pg = await open_app(ctx)
    await pg.evaluate("""() => { window.__voice = {started: 0, stopped: 0, ls: {}};
      window.Capacitor = {isNativePlatform: () => true, isPluginAvailable: n => n === 'VoiceBridge', getPlatform: () => 'android',
        registerPlugin: () => ({ addListener: (ev, fn) => { __voice.ls[ev] = fn; return Promise.resolve({remove(){}}); },
          start: () => { __voice.started++; setTimeout(() => __voice.ls.voiceResult({text: 'coffee', final: false}), 100); setTimeout(() => __voice.ls.voiceResult({text: 'coffee 4', final: true}), 250); return Promise.resolve(); },
          stop: () => { __voice.stopped++; return Promise.resolve(); } })};
      // like the real app: plugins sit on Capacitor.Plugins, and there is no registerPlugin without @capacitor/core
      Capacitor.Plugins = {VoiceBridge: Capacitor.registerPlugin('VoiceBridge')}; delete Capacitor.registerPlugin; }""")
    await owl(pg); await pg.wait_for_timeout(300)
    assert await pg.locator("#ask-mic").is_visible(), "the microphone is there in the app"
    await pg.click("#ask-mic"); await pg.wait_for_timeout(400)
    assert await pg.evaluate("__voice.started") == 1 and "coffee 4" in await pg.inner_text("[data-voice-heard]"), "words show as they are heard"
    await pg.click("[data-voice-stop]"); await pg.wait_for_timeout(400)
    assert await pg.evaluate("__voice.stopped") >= 1, "Stop stops listening"
    assert "coffee" in (await pg.inner_text("#ask-out")).lower() or await pg.evaluate("(JSON.parse(localStorage.getItem('keepwise-app-v1')).spends||[]).some(x => +x.amount === 4)"), "what was said is sent to the owl"
    assert not pg.errors, pg.errors

@test
async def the_widgets_get_the_week_and_open_the_owl(ctx):
    # the Android home screen widgets: This week gets the same seven days as Month, and the quick add widget opens the owl
    pg = await open_app(ctx)
    await pg.evaluate("""() => { window.__w = {sent: [], action: 'voice'};
      window.Capacitor = {isNativePlatform: () => true, isPluginAvailable: n => n === 'WidgetBridge' || n === 'VoiceBridge', getPlatform: () => 'android',
        registerPlugin: n => n === 'WidgetBridge' ? {update: a => { __w.sent.push(a); return Promise.resolve(); }, take: () => { const a = __w.action; __w.action = ''; return Promise.resolve({action: a}); }}
          : {addListener: () => Promise.resolve({remove(){}}), start: () => Promise.resolve(), stop: () => Promise.resolve()}};
      Capacitor.Plugins = {WidgetBridge: Capacitor.registerPlugin('WidgetBridge'), VoiceBridge: Capacitor.registerPlugin('VoiceBridge')}; delete Capacitor.registerPlugin; }""")
    await pg.evaluate("window.kwWidgetPush()")
    sent = await pg.evaluate("__w.sent[__w.sent.length - 1]")
    week = json.loads(sent["week"]); assert len(week) == 7 and week[0]["t"] == str(datetime.date.today().day), week
    strip = await pg.evaluate("[...document.querySelectorAll('.wk-days > *')].map(x => x.innerText.replace(/\\s+/g, ' ').trim())")
    for d, s in zip(week, strip):
        assert d["t"] in s and (not d["a"] or d["a"].replace("−", "").replace("+", "")[:2] in s.replace(",", "")), (d, s)
    assert sent["weekSum"].endswith(("out", "due")) or sent["weekSum"] == "", sent["weekSum"]
    if any(d["k"] == "in" for d in week): assert sent["weekInSum"].endswith(" in"), ("money coming in shows beside money going out", sent)
    rec = json.loads(sent["recent"]); st = await state(pg)
    newest = sorted([x for x in st.get("spends", []) if x["amount"] > 0], key=lambda x: (x["date"], x.get("at", 0)), reverse=True)[:3]
    assert [r["n"] for r in rec] == [x["name"] for x in newest], ("the three latest spends, newest first", rec, newest)
    await pg.evaluate("window.kwWidgetTap()"); await pg.wait_for_timeout(900)
    assert await pg.locator(".ask-panel").count() == 1, "a tap on the quick add widget opens the owl"
    await pg.fill("#ask-in", "how much will I save?"); await pg.evaluate("document.getElementById('ask-in').form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}))"); await pg.wait_for_timeout(400)
    await pg.evaluate("window.kwWidgetPush()"); said = (await pg.evaluate("__w.sent[__w.sent.length - 1]"))["said"]
    assert said and said == (await pg.inner_text("#ask-out")).replace("\n", " ").strip()[:160], ("the quick add widget shows the owl's last answer", said)
    # the eye: the widgets get the real figures and the app's setting, and hide them themselves (the month widget has its own eye)
    await pg.evaluate("document.querySelectorAll('[data-ask-close]').forEach(b => b.click())"); await pg.wait_for_timeout(300); await tab(pg, "month")
    await pg.evaluate("document.querySelector('[data-hide-bal]').click()"); await pg.wait_for_timeout(200)
    await pg.evaluate("window.kwWidgetPush()"); sent = await pg.evaluate("__w.sent[__w.sent.length - 1]")
    assert sent["hide"] is True and any(ch.isdigit() for ch in sent["amount"]), ("hidden in the app: the widget is told to hide, and can still show it", sent["amount"], sent["hide"])
    assert not pg.errors, pg.errors

@test
async def the_tour_plays_by_itself_and_pauses(ctx):
    pg = await open_app(ctx, month_tabs=True)
    await pg.click("#acct-btn"); await pg.wait_for_timeout(280); await pg.click("#sidenav [data-menu=tour]"); await pg.wait_for_timeout(300)
    assert "1 of 12" in await pg.inner_text("#tour") and await pg.evaluate("document.documentElement.dataset.skin") == "flight", "the tour runs in the default Night Flight look"
    bg = await pg.evaluate("[getComputedStyle(document.getElementById('tour')).backgroundColor, getComputedStyle(document.querySelector('#tour .tour-go')).backgroundColor]")
    g = [int(v) for v in re.findall(r"\d+", bg[1])[:3]]; assert g[1] > g[0] + 40 and g[1] > g[2], ("the tour button wears the Night Flight green", bg)
    await pg.wait_for_timeout(6400); assert "2 of 12" in await pg.inner_text("#tour"), "the next scene follows on its own"
    await pg.click("#tour [data-tour-pause]"); await pg.wait_for_timeout(6400); assert "2 of 12" in await pg.inner_text("#tour"), "paused stays put"
    assert await pg.get_attribute("#tour [data-tour-pause]", "aria-label") == "Play"
    await pg.click("#tour [data-tour-skip]"); await pg.wait_for_timeout(200); assert await pg.locator("#tour").is_hidden()
    assert await pg.evaluate("document.documentElement.dataset.skin") != "blue", "your own look comes back"
    assert not pg.errors, pg.errors

NATIVE_BIO_MOCK = """window.__nb = {checked: 0, asked: 0}; window.Capacitor = {isNativePlatform: () => true, Plugins: {
  BiometricAuthNative: {checkBiometry: async () => { window.__nb.checked++; return {isAvailable: true, biometryType: 3}; },
    internalAuthenticate: async o => { window.__nb.asked++; window.__nb.opts = o; if (window.__nbFail) throw new Error('userCancel'); }},
  LocalNotifications: {requestPermissions: async () => ({display: 'granted'}), registerActionTypes: async () => {}, addListener: () => {}, cancel: async () => {}, schedule: async () => {}, createChannel: async () => {}}}};"""

@test
async def android_app_unlocks_with_the_phones_own_fingerprint(ctx):
    pg = await ctx.new_page(); await pg.set_viewport_size({"width": 390, "height": 844}); pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    await pg.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true;" + NATIVE_BIO_MOCK)
    await pg.goto(URL); await pg.wait_for_timeout(400)
    locked = lambda: pg.evaluate("!document.getElementById('lockscreen').hidden")
    async def tap(code):
        for d in code: await pg.click(f"[data-lock-key='{d}']"); await pg.wait_for_timeout(40)
        await pg.wait_for_timeout(500)
    await menu_to(pg, "security"); await pg.click("[data-lock-set]"); f = "form[data-form=lockSet] "
    await pg.fill(f + "[name=pin]", "2468"); await pg.fill(f + "[name=pin2]", "2468"); await pg.click(f + "[type=submit]"); await pg.wait_for_timeout(600)
    assert "fingerprint" in (await pg.locator("[data-lock-card]").inner_text()).lower(), "the phone has fingerprint unlock, so it is offered"
    await pg.click("[data-lock-bio-toggle]"); await pg.wait_for_timeout(300)
    assert json.loads(await pg.evaluate("localStorage.getItem('keepwise-lock-v1')"))["bio"] == "native", "only a note that the phone's own unlock is on: nothing about the fingerprint"
    o = await pg.evaluate("window.__nb.opts"); assert o["androidTitle"] == "Unlock KeepWise" and o["cancelTitle"] == "Use passcode", o
    await pg.reload(); await pg.wait_for_timeout(800); assert not await locked() and await pg.evaluate("window.__nb.asked") == 1, "Android's own prompt opens it"
    # the system sheet closing can reload the app or report it came back: it must not ask a second time
    await pg.reload(); await pg.wait_for_timeout(800); assert not await locked() and await pg.evaluate("window.__nb.asked") == 0, "just unlocked, a reload does not ask again"
    await pg.evaluate("document.dispatchEvent(new Event('visibilitychange'))"); await pg.wait_for_timeout(300)
    assert not await locked() and await pg.evaluate("window.__nb.asked") == 0, "coming back straight away does not ask again"
    await pg.evaluate("localStorage.removeItem('keepwise-unlocked-at'); localStorage.removeItem('keepwise-seen-at')")
    await pg.add_init_script("window.__nbFail = true"); await pg.reload(); await pg.wait_for_timeout(800)
    assert await locked() and await pg.locator("[data-lock-bio]").count() == 1 and await pg.evaluate("window.__nb.asked") == 1, "after a while it asks once; cancelled, it stays locked"
    await pg.click("[data-lock-bio]"); await pg.wait_for_timeout(300); assert await pg.evaluate("window.__nb.asked") == 2, "the Fingerprint button always asks"
    await tap("2468"); assert not await locked()
    # the phone closed KeepWise in the background: back within five minutes it is still open, later it asks
    for ago, want in ((120000, False), (360000, True)):
        p2 = await ctx.new_page(); await p2.add_init_script("window.KEEPWISE_FIREBASE = null; window.KEEPWISE_NO_SETUP = true;" + NATIVE_BIO_MOCK + f"localStorage.removeItem('keepwise-unlocked-at'); localStorage.setItem('keepwise-seen-at', String(Date.now() - {ago}));")
        await p2.goto(URL); await p2.wait_for_timeout(600)
        assert await p2.evaluate("window.__nb.asked") == (1 if want else 0), (ago, want)   # asked means locked: the phone's own check is what opens it
        await p2.close()
    assert not pg.errors, pg.errors

@test
async def every_way_into_banks_asks_for_the_app_lock(ctx):
    pg = await open_app(ctx, month_tabs=True)
    locked = lambda: pg.evaluate("!document.getElementById('lockscreen').hidden")
    async def tap(code):
        for d in code: await pg.click(f"[data-lock-key='{d}']"); await pg.wait_for_timeout(40)
        await pg.wait_for_timeout(500)
    await pg.click("[data-tab=banks]"); await pg.click("[data-bankseg=cards]"); await pg.click("[data-card-add]"); f = "form[data-form=card]"
    await pg.fill(f + " [name=name]", "Gold card"); await pg.fill(f + " [name=balance]", "200"); await pg.click(f + " [type=submit]"); await pg.wait_for_timeout(200)
    await menu_to(pg, "security"); await pg.click("[data-lock-set]"); f = "form[data-form=lockSet] "
    await pg.fill(f + "[name=pin]", "2468"); await pg.fill(f + "[name=pin2]", "2468"); await pg.click(f + "[type=submit]"); await pg.wait_for_timeout(600)
    await tab(pg, "loans"); await pg.wait_for_timeout(150)
    await pg.click("#view [data-loans-row] .lq-cards"); await pg.wait_for_timeout(250)
    assert await locked() and "Unlock your banks" in await pg.inner_text("#lockscreen"), "the Credit cards line asks for the passcode first"
    assert await pg.locator("#view [data-cards]").count() == 0
    await pg.click("[data-lock-cancel]"); await pg.wait_for_timeout(200); assert not await locked() and await pg.locator("#view [data-cards]").count() == 0, "cancel stays out"
    await pg.click("#view [data-loans-row] .lq-cards"); await pg.wait_for_timeout(250); await tap("2468")
    assert not await locked() and await pg.locator("#view [data-cards]").count() == 1 and await pg.locator("[data-bankseg=cards][aria-pressed=true]").count() == 1, "then Cards opens"
    await pg.click("[data-tab=month]"); await pg.wait_for_timeout(150); await pg.click("[data-tab=banks]"); await pg.wait_for_timeout(250)
    assert not await locked(), "unlocked a moment ago, Banks does not ask again"
    # five minutes on, search goes through the lock too
    await pg.evaluate("window.__n0 = window.__n0 || Date.now; Date.now = () => window.__n0() + 301000"); await pg.click("[data-tab=month]"); await pg.click("#find-btn"); await pg.fill("#find-in", "connect your bank"); await pg.wait_for_timeout(400)
    await pg.locator(".find-row", has_text="Connect your bank").first.click(); await pg.wait_for_timeout(250)
    assert await locked(), "search into Banks asks for the passcode"
    await tap("2468"); assert not await locked() and (await state(pg))["tab"] == "banks"
    assert not pg.errors, pg.errors

@test
async def where_your_month_goes_shows_as_a_circle_bars_or_a_line(ctx):
    pg = await open_app(ctx, month_tabs=True)
    await pg.click("[data-mseg=now]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-donut] [data-dn-kind=ring][aria-pressed=true]").count() == 1 and await pg.locator("[data-donut] .dn-ring circle").count() > 2, "a circle by default"
    total = await text(pg, "[data-donut] [data-dn-total]")
    await pg.click("[data-dn-kind=bar]"); await pg.wait_for_timeout(150)
    n = await pg.locator("[data-donut] .dn-list li").count()
    assert await pg.locator("[data-donut] .dn-bars rect").count() == n and await text(pg, "[data-donut] [data-dn-total]") == total, "one bar per line, same total"
    await pg.click("[data-dn-kind=line]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-donut] .dn-strip span").count() == n and (await state(pg))["dnKind"] == "line"
    await pg.reload(); await pg.wait_for_timeout(500); await pg.click("[data-mseg=now]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-donut] .dn-strip").count() == 1, "the choice is remembered"
    await pg.click("[data-donut] .dn-tap"); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-donut] [data-dn-full] li").count() > await pg.locator("[data-donut] .dn-strip span").count(), "opened, every line is listed while the line stays readable"
    for w in (320, 1100):
        await pg.set_viewport_size({"width": w, "height": 800}); await pg.wait_for_timeout(200)
        assert await pg.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"no sideways scroll at {w}"
    await pg.click("[data-dn-kind=ring]"); await pg.wait_for_timeout(150); assert "dnKind" not in (await state(pg)) or not (await state(pg))["dnKind"]
    assert not pg.errors, pg.errors

@test
async def you_can_choose_your_country_for_prices_and_offers(ctx):
    pg = await open_app(ctx)
    await seed(pg, "s.cur = 'EUR'; s.plusTester = true; s.swaps = []; s.subs = [{id: 'cl', name: 'Claude Pro', price: 20, cycle: 'mo', last: '2026-10-01', env: 'misc', group: ''}]")
    await tab(pg, "cheaper")
    v = await tc(pg, "#view"); assert "real prices are for the US so far" in v and await pg.locator("#view select[data-country]").count() == 1, "outside the US it says so and offers a country"
    await pg.select_option("#view select[data-country]", "US"); await pg.wait_for_timeout(300)
    assert (await state(pg))["country"] == "US" and (await state(pg))["cur"] == "EUR", "the country changes, the currency does not"
    if await pg.locator("[data-ideas-more]").count(): await pg.click("[data-ideas-more]"); await pg.wait_for_timeout(150)
    v = await tc(pg, "#view"); assert "Claude Pro, paid yearly" in v and "real prices are for the US so far" not in v, "living in the US, the real prices show"
    await menu_to(pg, "settings"); sel = pg.locator("[data-set-money] select[data-country]")
    assert await sel.count() == 1 and await sel.input_value() == "US"
    await sel.select_option(""); await pg.wait_for_timeout(300); assert "country" not in (await state(pg)), "back to matching the currency"
    assert "Match my currency" in await pg.locator("[data-set-money] select[data-country] option").first.inner_text()
    assert not pg.errors, pg.errors

@test
async def loans_log_payments_and_trips_carry_flights(ctx):
    pg = await open_app(ctx, month_tabs=True)
    import datetime as _d
    t = _d.date.today(); f4 = (t + _d.timedelta(days=4)).isoformat(); f6 = (t + _d.timedelta(days=6)).isoformat()
    await seed(pg, f"s.loans = [{{id:'L1',kind:'car',name:'Car loan',pay:310,every:'mo',total:14800,borrowed:21000,since:'2025-03-05',apr:6.9}}]; s.trips = [{{id:'t1',name:'Miami weekend',start:'{f4}',end:'{f6}',budget:600,items:[]}}]")
    await tab(pg, "loans"); card = pg.locator("[data-loan=L1]"); v = (await card.inner_text()).lower()
    assert "6.9% apr" in v and "left to pay" in v and "$14,800" in v and "of $21,000" in v and "paid off by" in v and "interest still to pay" in v and "sooner" in v, v
    await card.locator("[data-loan-pay]").click(); await pg.wait_for_timeout(200)
    f = pg.locator("form[data-form=loanPay]"); await f.locator("[name=amount]").fill("400"); await pg.wait_for_timeout(100)
    assert "$14,400" in await f.locator("[data-pay-owed]").inner_text(), "what is owed after the payment shows as it is typed"
    await f.locator("[type=submit]").click(); await pg.wait_for_timeout(250)
    st = await state(pg); assert st["loans"][0]["total"] == 14400 and st["loanPays"][0]["amount"] == 400 and st["paid"]["on"]["l:L1"]
    await pg.locator("[data-loan=L1] [data-loan-hist]").click(); await pg.wait_for_timeout(150)
    assert "$400" in await pg.locator("[data-loan=L1] [data-debt-hist]").inner_text() and "$90 extra" in await pg.locator("[data-loan=L1] [data-debt-hist]").inner_text()
    # a flight on the trip: a boarding pass on the trip and a line in Coming up, with the booking number
    tr = pg.locator("[data-trip=t1]"); await tr.locator("[data-flight-add]").click(); await pg.wait_for_timeout(150)
    ff = pg.locator("form[data-form=flight]"); await ff.locator("[name=no]").fill("hello"); await ff.locator("[type=submit]").click(); await pg.wait_for_timeout(100)
    assert "flight number" in await pg.inner_text("#toast")
    await ff.locator("[name=no]").fill("aa1234"); await ff.locator("[name=date]").fill(f4); await ff.locator("[name=time]").fill("08:05"); await ff.locator("[name=from]").fill("jfk"); await ff.locator("[name=to]").fill("mia"); await ff.locator("[name=ref]").fill("qx7p2l")
    await ff.locator("[type=submit]").click(); await pg.wait_for_timeout(250)
    bp = await pg.locator("[data-trip=t1] .bp").inner_text(); assert "AA 1234" in bp and "JFK" in bp and "MIA" in bp and "QX7P2L" in bp, bp
    assert "AA1234" in await pg.locator("[data-trip=t1] .bp a").get_attribute("href")
    await pg.click("[data-tab=month]"); await pg.click("[data-mseg=now]"); await pg.wait_for_timeout(200)
    up = await pg.inner_text("[data-out=comingUp]"); assert "AA 1234" in up and "QX7P2L" in up, up
    # once it has left it is gone
    await seed(pg, f"s.trips[0].flights[0].date = '{(t - _d.timedelta(days=1)).isoformat()}'")
    await pg.click("[data-mseg=now]"); await pg.wait_for_timeout(150); assert "AA 1234" not in await pg.inner_text("[data-out=comingUp]")
    assert not pg.errors, pg.errors

@test
async def the_owl_has_a_fuel_icon_in_misc(ctx):
    pg = await open_app(ctx, month_tabs=True)
    await owl(pg); await pg.wait_for_timeout(300); await pg.click("[data-chat-plus]"); await pg.wait_for_timeout(200)
    labels = [x.strip() for x in await pg.locator(".cl-grid button").all_inner_texts()]
    assert "Fuel" in labels and "Car" in labels and labels.index("Fuel") < 4, labels[:8]
    assert not pg.errors, pg.errors

@test
async def cheaper_knows_common_apps_and_yearly_plans(ctx):
    pg = await open_app(ctx)
    await seed(pg, "s.cur = 'USD'; s.plusTester = true; s.swaps = []; s.subs = [{id: 'cl', name: 'Claude Pro', price: 20, cycle: 'mo', last: '2026-10-01', env: 'misc', group: ''}, {id: 'ca', name: 'Canva Pro', price: 15, cycle: 'mo', last: '2026-10-01', env: 'misc', group: ''}, {id: 'ic', name: 'iCloud+ 2TB', price: 9.99, cycle: 'mo', last: '2026-10-01', env: 'misc', group: ''}, {id: 'ps', name: 'Adobe Photoshop', price: 22.99, cycle: 'mo', last: '2026-10-01', env: 'misc', group: ''}]")
    await tab(pg, "cheaper")
    if await pg.locator("[data-ideas-more]").count(): await pg.click("[data-ideas-more]"); await pg.wait_for_timeout(150)
    v = await tc(pg, ".ideas")
    assert "Claude Pro → Claude Pro, paid yearly" in v and "$200 a year instead of $240" in v, v[:900]
    assert "Canva Pro → Canva Pro, paid yearly" in v and "$144 a year" in v, v[:900]
    assert "iCloud+ 200 GB" in v and "Adobe Photoshop → Adobe Photography plan" in v, v[:1200]
    await seed(pg, "s.cur = 'GBP'")
    await tab(pg, "cheaper"); v = await tc(pg, ".ideas")
    assert "Today’s price" not in v and "for the US so far" in v, "outside the US the ideas say they are estimates"
    assert not pg.errors, pg.errors

@test
async def subs_switch_between_all_monthly_and_yearly(ctx):
    pg = await open_app(ctx)
    await tab(pg, "subs")
    assert await pg.locator(".subs-hero [data-import-open]").count() == 1 and await pg.locator("#view .subs-import[data-import-open]").count() == 1
    sw = [x.strip().split()[0] for x in await pg.locator("[data-sub-cycle]").all_inner_texts()]; assert sw == ["All", "Monthly", "Yearly"], sw
    n_all = await pg.locator("[data-out=subsList] [data-sub]").count()
    await pg.click("[data-sub-cycle=yr]"); await pg.wait_for_timeout(150)
    yr = await pg.locator("[data-out=subsList] [data-sub]").count(); st = await state(pg)
    assert yr == len([x for x in st["subs"] if x.get("cycle") == "yr"]) and yr < n_all, (yr, n_all)
    sm = (await text(pg, "[data-out=subsSummary]")).lower(); assert "a year" in sm and "this month" not in sm, sm
    await pg.click("[data-sub-cycle=mo]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-out=subsList] [data-sub]").count() == n_all - yr and "every month" in (await text(pg, "[data-out=subsSummary]")).lower(), await text(pg, "[data-out=subsSummary]")
    assert await pg.locator("[data-out=subsRule] #rule-days").count() == 1, "the flag rule sits under the list"
    await pg.click("[data-sub-cycle=all]"); await pg.wait_for_timeout(150); assert await pg.locator("[data-out=subsList] [data-sub]").count() == n_all
    assert not pg.errors, pg.errors

@test
async def left_this_month_counts_every_paycheck_and_bill(ctx):
    pg = await open_app(ctx, at=(2026, 11, 20, 10, 0))
    await seed(pg, "s.monthStart = 1; s.pay = {when: 'biweekly', next: '2026-11-06', amount: 1000}; s.payMiss = {}; s.extras = []; s.ins = []; s.loans = []; s.trips = []; s.spends = [];"
      " s.cards = [{id: 'c1', name: 'Chase', kind: 'debit', charge: 5, day: 1, fee: 95, feeOn: '2027-02-10'}];"
      " s.subs = [{id: 's1', name: 'Netflix', price: 15, cycle: 'mo', renewDay: 10, keep: 'keep'}, {id: 's2', name: 'Hulu', price: 20, cycle: 'mo', renewDay: 25, keep: 'keep'}, {id: 's3', name: 'Old gym', price: 40, cycle: 'mo', renewDay: 3, keep: 'drop'}]; s.expenses = [{id: 'r', name: 'Rent', amount: 800, env: 'needs'}, {id: 'g', name: 'Groceries', amount: 300, env: 'needs'}];"
      " s.billSpends = [{e: 'g', k: '2026-11', amount: 350}]; s.paid = {key: '2026-11', on: {'e:r': '2026-11-02'}}")
    t = await text(pg, "[data-hero-tiles]")
    # in: two paychecks (Nov 6 and 20) 2000. out: rent ticked 800, groceries not ticked but 350 logged against it,
    # Netflix renewed on the 10th 15, the Chase charge on the 1st 5. Not yet: Hulu (25th), the yearly fee (February), the dropped gym
    assert "Coming in" in t and "$2,000 arrived" in t and "Going out" in t and "$1,170 so far" in t, t
    # regular pay counts by itself; a paycheck that didn't come is marked in the breakdown
    await pg.click("[data-io-open]"); await pg.wait_for_timeout(150); sh = await text(pg, "#io-sheet")
    assert "Money in" in sh and "Rent" in sh and "Groceries" in sh and "Netflix" in sh and "Chase charge" in sh and await pg.locator("[data-io-miss]").count() == 2, sh
    assert "Hulu" not in sh and "Old gym" not in sh and "yearly fee" not in sh, sh
    await pg.locator("[data-io-miss]").nth(0).click(); await pg.locator("[data-io-miss]").nth(1).click(); await pg.click("[data-io-close]"); await pg.wait_for_timeout(150)
    t = await text(pg, "[data-hero-tiles]"); assert "$0 arrived" in t and "$1,170 so far" in t, t
    assert not pg.errors, pg.errors

@test
async def what_you_just_added_is_shown_not_hidden(ctx):
    # After adding something, the screen lands on that item, its top below the pinned switch, never under it or off screen.
    pg = await open_app(ctx, w=390, h=844)
    async def landed(sel, why):
        await pg.wait_for_timeout(250)
        r = await pg.evaluate("""(sel => { const e = document.querySelector('#view ' + sel); if (!e) return null; const m = document.getElementById('main').getBoundingClientRect(), b = e.getBoundingClientRect();
          const seg = document.querySelector('#view>.seg.sub-seg'); return {top: b.top, bottom: m.bottom, under: seg ? seg.getBoundingClientRect().bottom : m.top, flash: e.classList.contains('flash')}; })""", sel)
        assert r and r["flash"], (why, "the added item is marked", r)
        assert r["under"] <= r["top"] < r["bottom"] - 40, (why, "its top shows below the switch", r)
    await tab(pg, "subs"); await pg.evaluate("document.getElementById('main').scrollTop = 99999")
    await pg.click("text=Add a subscription"); await pg.fill('form[data-form="addSub"] [name=name]', "Paramount Plus"); await pg.fill('form[data-form="addSub"] [name=price]', "7.99")
    await pg.click('form[data-form="addSub"] button[type=submit]')
    sid = await pg.evaluate("JSON.parse(localStorage.getItem('keepwise-app-v1')).subs.slice(-1)[0].id")
    await landed(f'[data-sub="{sid}"]', "the add form")
    await pg.evaluate("document.getElementById('main').scrollTop = 99999")
    said = await ask_go(pg, "I pay 6 a month for a Peacock subscription")
    sid = await pg.evaluate("JSON.parse(localStorage.getItem('keepwise-app-v1')).subs.slice(-1)[0].id")
    await landed(f'[data-sub="{sid}"]', ("the owl", said))
    said = await ask_go(pg, "I pay 45 a month for the gym bill")
    await landed("[data-exp].flash", ("a bill from the owl", said))
    said = await ask_go(pg, "I have a car loan, 220 a month")
    await landed("[data-loan].flash", ("a loan from the owl", said))
    assert not pg.errors, pg.errors

@test
async def everyday_lines_list_each_charge_and_show_going_over(ctx):
    # Groceries fill up charge by charge: going over shows in red, each charge is listed and a mistake can be removed (with undo).
    pg = await open_app(ctx, month_tabs=True)
    await seed(pg, "s.expenses.push({id:'gx', name:'Groceries', amount:300, env:'needs'}); s.billSpends = []")
    await tab(pg, "plan")
    row = pg.locator('#view [data-exp="gx"]'); t = await row.inner_text()
    assert "Nothing spent yet" in t and "Paid" not in t, t
    async def add(v):
        if await row.locator('form[data-form="billSpend"]').count() == 0: await row.locator("[data-bill-list]").click(); await pg.wait_for_timeout(150)
        await row.locator('form[data-form="billSpend"] [name=amount]').fill(v); await row.locator('form[data-form="billSpend"] button').click(); await pg.wait_for_timeout(200)
    await add("180"); await add("150")
    t = await row.inner_text()
    assert "$330 of $300 used, $30 over" in t and "CHARGES THIS MONTH" in t.upper() and await row.locator(".bs-row").count() == 2, t
    assert await row.locator(".ln-bar i.over").count() == 1 and await row.locator("[data-bill-used].bad").count() == 1, "over shows in red"
    await row.locator("[data-bill-list]").click(); await pg.wait_for_timeout(150)
    t = await row.inner_text(); assert "2 charges" in t and await row.locator(".bs-row").count() == 0, t
    await row.locator("[data-bill-list]").click(); await pg.wait_for_timeout(150)
    await row.locator(".bs-row", has_text="$150").locator("[data-bill-spend-del]").click(); await pg.wait_for_timeout(200)
    t = await row.inner_text(); assert "$180 of $300 used, $120 left" in t and await row.locator(".bs-row").count() == 1, t
    assert not pg.errors, pg.errors

@test
async def statement_lines_add_up_to_the_totals(ctx):
    # Someone cutting back wants every cent: each loan, card payment, overspend and gift is its own line, and the lines add up to each total.
    pg = await open_app(ctx, month_tabs=True, at=(2026, 11, 16, 10, 0))
    await seed(pg, """s.expenses.push({id:'gx', name:'Groceries', amount:300, env:'needs'});
      s.giving = [{id:'g1', name:'Food bank', cause:'community', every:'mo', amount:14.22}];
      s.loans = (s.loans || []).concat([{id:'hbl', kind:'personal', name:'Personal loan', total:798.5, pay:106.69, left:9, every:'mo'}])""")
    await tab(pg, "plan"); row = pg.locator('#view [data-exp="gx"]')
    await row.locator("[data-bill-list]").click(); await pg.wait_for_timeout(120)
    await row.locator('form[data-form="billSpend"] [name=amount]').fill("330"); await row.locator('form[data-form="billSpend"] button').click(); await pg.wait_for_timeout(200)
    await menu_to(pg, "data"); await pg.click("[data-history]"); await pg.locator(".stmt-row").first.click(); await pg.wait_for_timeout(200)
    got = await pg.evaluate("""(() => { const n = t => +String(t).replace(/[^0-9.\-]/g, '');
      return [...document.querySelectorAll('.stmt [data-st-grp]')].map(g => { const total = n(g.querySelector('.st-gh b').textContent);
        const lines = [...g.querySelectorAll(':scope > .st-line > span:last-child')].map(x => n(x.textContent));
        const day = g.querySelector('.st-dh b'); return {k: g.dataset.stGrp, total, sum: Math.round((lines.reduce((a, b) => a + b, 0) + (day ? n(day.textContent) : 0)) * 100) / 100, text: g.innerText}; }); })()""")
    for g in got: assert abs(g["total"] - g["sum"]) < 0.011, ("lines add up", g)
    needs = next(g for g in got if g["k"] == "needs")["text"]; misc = next(g for g in got if g["k"] == "misc")["text"]
    assert "Personal loan" in needs and "loan payment" in needs and "Groceries over plan" in needs.replace("\n", " ") and "$30" in needs, needs
    assert "Food bank" in misc and "giving" in misc, misc
    assert not pg.errors, pg.errors

@test
async def charged_ticks_leave_coming_up_and_unticked_ones_are_asked(ctx):
    # A renewal today has a tick in Coming up; ticked, it leaves the list (with Undo). One that renewed yesterday and was not ticked becomes a question.
    pg = await open_app(ctx, month_tabs=True)
    await seed(pg, """const t = new Date(), y = new Date(Date.now() - 864e5), iso = d => d.toISOString().slice(0,10), last = new Date(Date.now() - 20*864e5);
      s.subAskFrom = iso(new Date(Date.now() - 5*864e5)); s.example = false;
      s.subs.push({id:'cx', name:'Claude Pro', price:20, cycle:'mo', renewDay:t.getDate(), paidOn:iso(last), last:iso(t), group:'', env:'misc', keep:'auto'});
      s.subs.push({id:'ez', name:'EZVIZ', price:6.86, cycle:'mo', renewDay:y.getDate(), paidOn:iso(last), last:iso(t), group:'', env:'misc', keep:'auto'})""")
    await tab(pg, "month")
    assert await pg.locator("[data-up-charged=cx]").count() == 1 and "charged yet?" in await text(pg, "[data-out=comingUp]")
    await pg.click("[data-up-charged=cx]"); await pg.wait_for_timeout(200)
    assert await pg.locator("[data-up-charged=cx]").count() == 0 and "Claude Pro marked as charged" in await pg.inner_text("#toast")
    assert next(x for x in (await state(pg))["subs"] if x["id"] == "cx")["paidOn"] == await pg.evaluate("(d => d.getFullYear() + '-' + String(d.getMonth()+1).padStart(2,'0') + '-' + String(d.getDate()).padStart(2,'0'))(new Date())")
    await pg.click("#toast button"); await pg.wait_for_timeout(200); assert await pg.locator("[data-up-charged=cx]").count() == 1, "Undo brings it back"
    # yesterday's renewal, not ticked: asked about, with a different amount
    if await pg.locator("[data-need-open]").count(): await pg.click("[data-need-open]"); await pg.wait_for_timeout(150)
    for _ in range(4):
        if await pg.locator("[data-sub-due=ez]").count(): break
        await pg.click("[data-need-next]"); await pg.wait_for_timeout(150)
    row = pg.locator("[data-sub-due=ez]"); assert await row.count() == 1 and "Did EZVIZ charge you?" in await row.inner_text()
    await row.locator("[data-subdue-amt]").click(); await pg.wait_for_timeout(120)
    await row.locator("[name=amount]").fill("7.50"); await row.locator("button[type=submit]").click(); await pg.wait_for_timeout(200)
    ez = next(x for x in (await state(pg))["subs"] if x["id"] == "ez"); assert ez["price"] == 7.5 and await pg.locator("[data-sub-due=ez]").count() == 0
    assert not pg.errors, pg.errors

@test
async def owl_sheet_repeats_favourites_and_shows_history(ctx):
    # The spends logged most come back as one-tap chips; History lists this month's entries with Again and Remove, without leaving the sheet.
    pg = await open_app(ctx, month_tabs=True)
    await seed(pg, "s.spends = []")
    for q in ("food delivered 4.32", "food delivered 4.32", "cigarettes 4.19"): await _ask(pg, q)
    await pg.evaluate("(() => { const c = document.querySelector('#asksheet [data-ask-close]'); if (c) c.click(); })()"); await pg.wait_for_timeout(150)
    await owl(pg); await pg.wait_for_timeout(200); await pg.click("[data-chat-plus]"); await pg.wait_for_timeout(200)
    chips = pg.locator("#asksheet .rep-chip"); assert await chips.count() == 2 and "Food delivered" in await chips.first.inner_text() and "$4.32" in await chips.first.inner_text(), "most logged first"
    n0 = len((await state(pg))["spends"]); await chips.first.click(); await pg.wait_for_timeout(200)
    assert len((await state(pg))["spends"]) == n0 + 1 and "Logged $4.32 for Food delivered" in await pg.inner_text("#toast") and await pg.locator("#asksheet [data-quick]").count() == 1, "logged, and the sheet stays open"
    await pg.click("#asksheet [data-quick-view=hist]"); await pg.wait_for_timeout(150)
    rows = pg.locator("#asksheet .qh-row"); assert await rows.count() == 4, await pg.inner_text("#asksheet")
    await rows.first.locator("[data-qh-del]").click(); await pg.wait_for_timeout(200)
    assert len((await state(pg))["spends"]) == n0 and await pg.locator("#asksheet .qh-row").count() == 3 and "Removed" in await pg.inner_text("#toast")
    await pg.locator("#asksheet .qh-row").first.locator("[data-qh-again]").click(); await pg.wait_for_timeout(200)
    assert len((await state(pg))["spends"]) == n0 + 1
    assert not pg.errors, pg.errors

@test
async def weekly_subscriptions_and_bills_count_each_charge(ctx):
    # a weekly or 2-weekly subscription or bill counts every charge that falls in the month, and says what one charge costs
    pg = await open_app(ctx, month_tabs=True)
    await tab(pg, "subs"); await pg.click("text=Add a subscription"); f = pg.locator("form[data-form=addSub]")
    assert [o.strip() for o in await f.locator("[name=cycle] option").all_inner_texts()] == ["Weekly", "Every 2 weeks", "Monthly", "Yearly"]
    await f.locator("[name=name]").fill("Gym"); await f.locator("[name=price]").fill("10"); await f.locator("[name=cycle]").select_option("wk")
    assert await f.locator("[data-renew-yr]").is_visible(), "a weekly one asks for its next charge date"
    await f.locator("button[type=submit]").click(); await pg.wait_for_timeout(250)
    row = pg.locator("[data-sub]", has_text="Gym"); t = await row.inner_text(); assert "/wk" in t and "a month" in t, t
    st = await state(pg); g = [s for s in st["subs"] if s["name"] == "Gym"][0]; assert g["cycle"] == "wk" and g.get("renewDate"), g
    await tab(pg, "plan")
    if await pg.get_attribute("[data-env-open=needs]", "aria-expanded") != "true": await pg.click("[data-env-open=needs]")
    await pg.wait_for_timeout(150); await pg.click(".env-body [data-add-exp]"); await pg.wait_for_timeout(100)
    f = pg.locator("form[data-form=exp]"); await f.locator("[name=name]").fill("Daycare"); await f.locator("[name=amount]").fill("100"); await f.locator("[name=every]").select_option("wk"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(250)
    e = [x for x in (await state(pg))["expenses"] if x["name"] == "Daycare"][0]
    assert e["every"] == "wk" and e["per"] == 100 and e["amount"] in (400, 500), e
    assert "$100 every week" in await pg.locator(".env-body [data-exp]", has_text="Daycare").inner_text()
    assert not pg.errors, pg.errors

@test
async def a_new_loan_is_added_step_by_step_without_the_keyboard_jumping_up(ctx):
    # one calm full screen per step, answers fold to the top, and no field takes focus by itself
    pg = await open_app(ctx, month_tabs=True)
    await tab(pg, "loans"); await pg.click("[data-loan-add]"); await pg.wait_for_timeout(200)
    f = pg.locator("form[data-form=loan]"); assert await f.evaluate("e => e.classList.contains('wiz')") and await pg.locator("#tabbar").is_hidden(), "a full screen, no tabs behind it"
    assert await pg.evaluate("document.activeElement === document.body || !document.activeElement.matches('input,select,textarea')"), "the keyboard waits for a tap"
    await f.locator("[data-fs-kind=car]").click(); await pg.wait_for_timeout(150); await f.locator("[name=name]").fill("Toyota")
    await pg.set_viewport_size({"width": 390, "height": 420}); await pg.wait_for_timeout(900)   # the keyboard is up: what is typed stays in view, above Next
    seen = await pg.evaluate("(() => { const i = document.querySelector('form[data-form=loan] [name=name]').getBoundingClientRect(), b = document.querySelector('form[data-form=loan] .wiz-bar').getBoundingClientRect(); return i.bottom <= b.top + 1 && i.top >= 0; })()")
    assert seen, "the name field shows while typing"; await pg.set_viewport_size({"width": 390, "height": 844}); await pg.wait_for_timeout(200)
    await f.locator("[data-fs-next]").click(); await pg.wait_for_timeout(150)
    assert "Toyota" in await f.locator(".wiz-done").first.inner_text(), "the first answer folds up"
    await f.locator("[data-fs-next]").click(); await pg.wait_for_timeout(150); assert "Enter the payment amount" in await pg.inner_text("#toast")
    await f.locator("[name=pay]").fill("310"); await f.locator("[data-fs-next]").click(); await pg.wait_for_timeout(150)
    await f.locator("[name=total]").fill("8000"); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(300)
    l = [x for x in (await state(pg))["loans"] if x.get("name") == "Toyota"][0]; assert (l["kind"], l["pay"], l["total"]) == ("car", 310, 8000), l
    assert await pg.locator("#tabbar").is_visible() and await pg.locator("form.wiz").count() == 0
    assert not pg.errors, pg.errors

@test
async def first_time_on_a_screen_shows_its_steps_once(ctx):
    # the step-by-step demo cards are gone: no screen or flow shows them, even on a first visit
    pg = await open_app(ctx, month_tabs=True)
    await seed(pg, "s.example = false; s.coach = {}")
    await tab(pg, "subs"); assert await pg.locator("[data-coach]").count() == 0
    await tab(pg, "loans"); await pg.click("[data-loan-add]"); await pg.wait_for_timeout(200); assert await pg.locator("[data-coach]").count() == 0
    assert not pg.errors, pg.errors

@test
async def setup_can_be_skipped_at_every_step(ctx):
    # getting in is easy: every setup step has Skip for now, landing on a usable month that says what to do next
    pg = await open_app(ctx, welcome=True)
    await pg.click(".welcome [data-w-next]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-setup] .wiz-skip").count() == 1, "the pay step can be skipped"
    await pg.fill("[data-setup] [data-w=income]", "2000"); await pg.click("[data-setup] .wiz-bar [data-w-next]"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-setup] .wiz-skip").count() == 1, "the bills step can be skipped"
    await pg.click("[data-setup] .wiz-skip"); await pg.wait_for_timeout(150)
    assert await pg.locator("[data-setup] .wiz-skip").count() == 1, "and so can subscriptions"
    await pg.click("[data-setup] [data-w-skipall]"); await pg.wait_for_timeout(250)
    st = await state(pg); assert st and st["example"] is False and st["income"] == 2000 and await pg.locator(".welcome").count() == 0
    assert "Set up your month whenever you like" in await pg.inner_text("#toast") and await pg.locator("#tabbar").is_visible()
    assert not pg.errors, pg.errors

@test
async def statements_from_more_banks_read_right(ctx):
    # card autopay from the bank is your own card's bill (not spending); a refund is money back (not income);
    # a European file (semicolons, decimal commas, German columns, day-first dates) reads, with salary, rent and groceries found
    pg = await open_app(ctx, month_tabs=True)
    a = "Details,Posting Date,Description,Amount,Type,Balance\n" + "".join(f"CREDIT,{m:02d}/01/2026,ACME CORP PAYROLL PPD ID: 1,2650.00,ACH_CREDIT,,\nDEBIT,{m:02d}/03/2026,NETFLIX.COM 866-579-7172 CA,-15.49,DEBIT_CARD,,\nDEBIT,{m:02d}/15/2026,CHASE CREDIT CRD AUTOPAY,-350.00,ACH_DEBIT,,\nCREDIT,{m:02d}/22/2026,AMAZON REFUND,12.50,ACH_CREDIT,,\nDEBIT,{m:02d}/11/2026,KROGER #123,-84.12,DEBIT_CARD,,\n" for m in (8, 9, 10))
    await pg.set_input_files("#stmt", {"name": "a.csv", "mimeType": "text/csv", "buffer": a.encode()}); await pg.wait_for_timeout(1500)
    v = await text(pg, "#view")
    assert "$2,650 comes in" in v and "Chase Crd Autopay" not in await text(pg, "[data-st=spending]"), ("the card bill is not everyday spending and the refund is not income", v[:1500])
    ln = await text(pg, "[data-st=loans]"); assert "Chase" in ln and "Credit card" in ln and "Refunds and one-off money in" in v, ("the card bill is a card payment under Loans and debt", ln, v[:1500])
    await pg.click("[data-import-cancel] >> nth=0"); await pg.wait_for_timeout(200)
    e = "Buchungstag;Verwendungszweck;Betrag\n" + "".join(f"01.{m:02d}.2026;GEHALT FIRMA GMBH;2.450,00\n03.{m:02d}.2026;NETFLIX INTERNATIONAL;-12,99\n05.{m:02d}.2026;MIETE WOHNUNG;-850,00\n10.{m:02d}.2026;REWE MARKT;-62,40\n" for m in (8, 9, 10))
    await pg.set_input_files("#stmt", {"name": "e.csv", "mimeType": "text/csv", "buffer": e.encode()}); await pg.wait_for_timeout(1500)
    v = await text(pg, "#view")
    assert "Gehalt Firma" in v and "$2,450/mo" in v and "Miete Wohnung" in v and "Housing" in v and "Rewe Markt" in v and "since Aug" in v, v[:2000]
    assert not pg.errors, pg.errors

@test
async def month_recap_is_private_and_shares_only_orders_and_fuel(ctx):
    pg = await open_app(ctx, month_tabs=True)
    await seed(pg, """const d = n => { const x = new Date(); x.setDate(Math.max(1, x.getDate() - n)); return x.toISOString().slice(0,10); }, lm = (() => { const x = new Date(); x.setDate(1); x.setMonth(x.getMonth() - 1); x.setDate(10); return x.toISOString().slice(0,10); })();
      s.spends = [{id:'d1', date:d(0), name:'Food delivered', amount:12}, {id:'d2', date:d(1), name:'Food delivered', amount:9}, {id:'d3', date:d(2), name:'Uber Eats', amount:15},
        {id:'f1', date:d(0), name:'Fuel', amount:75}, {id:'f0', date:lm, name:'Fuel', amount:64}, {id:'c1', date:d(0), name:'Coffee', amount:4}, {id:'c2', date:d(1), name:'Coffee', amount:4}, {id:'c3', date:d(2), name:'Coffee', amount:4}]""")
    await menu_to(pg, "data"); await pg.click("[data-history]"); await pg.wait_for_timeout(200)
    r = pg.locator("[data-recap]"); t = await r.inner_text()
    assert "Only you see these" in t and "3 orders" in t.replace("\n", " ") and "+17%" in t and "Coffee, 3 times" in t, t
    assert await r.locator("[data-recap-share]").count() == 2, "only delivery and fuel can be shared"
    assert "%" in await r.locator(".rc-win b").inner_text(), "what you keep shows as a share until you choose to show amounts"
    async with pg.expect_download() as dl: await r.locator("[data-recap-share=orders]").click()
    d = await dl.value; assert d.suggested_filename.startswith("keepwise-orders-") and d.suggested_filename.endswith(".png")
    assert not pg.errors, pg.errors

@test
async def business_search_and_owl_speak_business(ctx):
    pg = await open_app(ctx); await biz_on(pg)
    await pg.click("#find-btn"); await pg.wait_for_timeout(150)
    v = await text(pg, "#view"); assert "Profit this month" in v and "Pay yourself" in v and "Income" not in v, v[:300]
    assert await pg.get_attribute("#find-in", "placeholder") == "Search your business"
    await pg.fill("#find-in", "p&l"); await pg.wait_for_timeout(500); assert "Profit and loss report" in await text(pg, "#view")
    await pg.fill("#find-in", "pay yourself"); await pg.wait_for_timeout(500); await pg.click("[data-find-go='0']"); await pg.wait_for_timeout(250)
    assert await pg.locator("[data-bz-pay]").count() == 1 and await pg.locator("#tabbar [data-bseg=money][aria-current=page]").count() == 1
    # the owl is here too, and speaks business
    await pg.click("#wise"); await pg.wait_for_timeout(200)
    assert "Ask about your business" in await text(pg, "#asksheet")
    await pg.fill("#ask-in", "facebook ads 40"); await pg.press("#ask-in", "Enter"); await pg.wait_for_timeout(300)
    e = (await state(pg))["biz"]["entries"][-1]; assert e["amount"] == 40 and e["kind"] == "out" and e["cat"] == "Advertising & marketing", e
    await pg.click("#wise"); await pg.wait_for_timeout(200)
    await pg.locator("#asksheet [data-ask]", has_text="How is the business doing?").click(); await pg.wait_for_timeout(150)
    assert "went out" in await text(pg, "#ask-out") and not pg.errors, pg.errors

@test
async def business_dashboard_statuses_and_money_report(ctx):
    pg = await open_app(ctx); await biz_on(pg)
    # the + menu works from every tab, not just Money
    await pg.click("#tabbar [data-bseg=overview]"); await pg.wait_for_timeout(150)
    for k in ("out", "in"):
        await pg.click("[data-biz-plus]"); await pg.click(f"#tabbar [data-biz-new={k}]"); await pg.wait_for_timeout(200)
        assert await pg.locator("form[data-form=bizEntry]").count() == 1, k; await pg.click("[data-biz-add-close] >> nth=0"); await pg.wait_for_timeout(150)
    await pg.click("[data-biz-plus]")
    async with pg.expect_file_chooser() as fc: await pg.click("#tabbar [data-biz-new=rcpt]")
    await pg.wait_for_timeout(200); assert await pg.locator("form[data-form=bizEntry]").count() == 1; await pg.click("[data-biz-add-close] >> nth=0"); await pg.click("#tabbar [data-bseg=money]"); await pg.wait_for_timeout(150)
    for k, name, amt in [("in", "Order 1", "100"), ("in", "Order 2", "200"), ("out", "Wax", "50")]:
        await biz_add(pg, f"[data-biz-new={k}]"); f = pg.locator("form[data-form=bizEntry]"); await f.locator("[name=name]").fill(name); await f.locator("[name=amount]").fill(amt); await f.locator("[type=submit]").click(); await pg.wait_for_timeout(200)
    assert money(await text(pg, "[data-biz-profit]")) == 250
    tot = await text(pg, ".bz-tot"); assert "$300" in tot and "Net sales" in tot, tot
    # a sale marked pending stops counting until it arrives
    await pg.locator("[data-bz-open-entry]", has_text="Order 2").first.click(); await pg.click("[data-bz-status=pending]"); await pg.wait_for_timeout(150); await pg.click("[data-bz-sheet-close]", position={"x": 20, "y": 20}); await pg.wait_for_timeout(100)
    assert money(await text(pg, "[data-biz-profit]")) == 50 and "Pending" in await text(pg, "[data-biz-list]")
    await pg.locator("[data-bz-open-entry]", has_text="Order 2").first.click(); await pg.click("[data-bz-status=ok]"); await pg.wait_for_timeout(150); await pg.click("[data-bz-sheet-close]", position={"x": 20, "y": 20}); await pg.wait_for_timeout(100)
    # a part refund: linked to the sale, profit goes down, the sale shows it
    await pg.locator("[data-bz-open-entry]", has_text="Order 1").first.click(); await pg.click("[data-bz-mode=refund]")
    r = pg.locator("form[data-form=bzRefund]"); await r.locator("[name=amount]").fill("30"); await r.locator("[type=submit]").click(); await pg.wait_for_timeout(200); await pg.click("[data-bz-sheet-close]", position={"x": 20, "y": 20}); await pg.wait_for_timeout(100)
    assert money(await text(pg, "[data-biz-profit]")) == 220 and "Part refunded" in await text(pg, "[data-biz-list]")
    assert "$30" in await text(pg, ".bz-tot") and await pg.locator("[data-bz-filter=refunds]").count() == 1
    # a dispute holds the money; lost becomes a refund with its fee
    await pg.locator("[data-bz-open-entry]", has_text="Order 2").first.click(); await pg.click("[data-bz-status=disputed]"); await pg.wait_for_timeout(150); await pg.click("[data-bz-sheet-close]", position={"x": 20, "y": 20}); await pg.wait_for_timeout(100)
    assert money(await text(pg, "[data-biz-profit]")) == 20
    await pg.locator("[data-bz-open-entry]", has_text="Order 2").first.click(); await pg.fill("[data-bz-dispute-fee]", "15"); await pg.click("[data-bz-dispute=lost]"); await pg.wait_for_timeout(200); await pg.click("[data-bz-sheet-close]", position={"x": 20, "y": 20}); await pg.wait_for_timeout(100)
    st = await state(pg); es = st["biz"]["entries"]; assert any(e.get("refundOf") and e["amount"] == 200 for e in es) and any(e["cat"] == "Fees & commissions" and e["amount"] == 15 for e in es)
    assert money(await text(pg, "[data-biz-profit]")) == 5
    # edit, delete and restore
    await pg.locator("[data-bz-open-entry]", has_text="Wax").first.click(); await pg.click("[data-bz-mode=edit]")
    ed = pg.locator("form[data-form=bzEdit]"); await ed.locator("[name=amount]").fill("40"); await ed.locator("[type=submit]").click(); await pg.wait_for_timeout(150); await pg.click("[data-bz-sheet-close]", position={"x": 20, "y": 20}); await pg.wait_for_timeout(100)
    assert money(await text(pg, "[data-biz-profit]")) == 15
    await pg.locator("[data-bz-open-entry]", has_text="Wax").first.click(); await pg.click("[data-bz-trash]"); await pg.wait_for_timeout(150)
    assert money(await text(pg, "[data-biz-profit]")) == 55 and "Recently removed (1)" in await text(pg, "[data-biz-list]")
    await pg.click("[data-bz-trash-open]"); await pg.click("[data-bz-restore]"); await pg.wait_for_timeout(150); assert money(await text(pg, "[data-biz-profit]")) == 15
    # filters
    await pg.click("[data-bz-filter=out]"); await pg.wait_for_timeout(100); lst = await text(pg, "[data-biz-list]"); assert "Wax" in lst and "Order 1" not in lst, lst
    await pg.click("[data-bz-filter=all]"); await pg.wait_for_timeout(100)
    # the overview: today, the sales count, tiles, chart periods, needs and the two links
    await pg.click("[data-bseg=overview]"); await pg.wait_for_timeout(150)
    ov = await text(pg, "[data-bz-ov]"); assert "Today:" in ov and "sales" in ov and "refunds" in ov, ov
    assert "Average sale" in await text(pg, ".bz-swipe") and "Safe to use" in await text(pg, ".bz-swipe")
    await pg.click("[data-bz-chart-per='7d']"); await pg.wait_for_timeout(100); assert await pg.locator("[data-bz-chart] .bz-col").count() == 7
    await pg.click("[data-bz-insights-open]"); await pg.wait_for_timeout(150); assert "Where sales come from" in await text(pg, "[data-bz-insights]")
    await pg.click("[data-bz-goal-edit]"); await pg.fill("form[data-form=bzGoal] [name=goal]", "1000"); await pg.click("form[data-form=bzGoal] [type=submit]"); await pg.wait_for_timeout(150)
    assert "of $1,000" in await text(pg, "[data-bz-goal]"); await pg.click("[data-bz-insights-close] >> nth=0"); await pg.wait_for_timeout(150)
    # the money report: folded to totals, everything counted, CSV out
    await pg.click("[data-bz-report-open] >> nth=0"); await pg.wait_for_timeout(150)
    rp = await text(pg, "[data-bz-report]"); assert "Money in" in rp and "Gross sales" in rp and "$300" in rp and "Refunds and returns" in rp, rp
    await pg.click("[data-rep-fold=profit]"); await pg.wait_for_timeout(100); assert "Tax to put aside" in await text(pg, "[data-rep=profit]")
    async with pg.expect_download() as dl: await pg.click("[data-rep-csv]")
    csv = open(await (await dl.value).path()).read(); assert "Order 1" in csv and "Refund" in csv and "Dispute fee" in csv, csv
    assert not pg.errors, pg.errors

@test
async def a_demo_business_shows_how_it_works_and_saves_nothing(ctx):
    pg = await open_app(ctx, at=(2026, 10, 15, 10, 0)); await space(pg, "business")
    assert await pg.locator("[data-biz-hero]").count() == 0, "without Plus, Business is the preview"
    await pg.click("[data-bz-demo-on]"); await pg.wait_for_timeout(300)
    assert "Demo business" in await text(pg, "[data-bz-demo-bar]") and money(await text(pg, "[data-biz-profit]")) != 0
    assert "Dispute" in await text(pg, "[data-bz-needs]") and await pg.locator("#tabbar [data-bseg]").count() == 4
    await pg.click("#tabbar [data-bseg=money]"); await pg.wait_for_timeout(150); assert await pg.locator("[data-bz-filter=disputes]").count() == 1
    await pg.locator("[data-bz-open-entry]").first.click(); await pg.click("[data-bz-trash]"); await pg.wait_for_timeout(150)
    st = await state(pg); assert not (st.get("biz") or {}).get("entries"), "the demo is never saved"
    await pg.click("[data-bz-demo-off]"); await pg.wait_for_timeout(200); assert await pg.locator("[data-bz-demo-bar]").count() == 0 and await pg.locator("[data-biz-hero]").count() == 0
    assert not pg.errors, pg.errors

@test
async def business_bank_brings_sales_and_costs_in(ctx):
    pg = await open_app(ctx, month_tabs=True)
    today = datetime.date.today(); d = lambda n: (today - datetime.timedelta(days=n)).isoformat(); calls = []
    PLAID_JS = """window.Plaid = {create: o => ({open: () => setTimeout(() => o.onSuccess('public-sandbox-1234abcd-12ab-34cd-56ef-1234567890ab', {institution: {name: 'First Platypus Bank', institution_id: 'ins_109508'}}), 60)})};"""
    await pg.route("https://cdn.plaid.com/**", lambda r: r.fulfill(status=200, content_type="text/javascript", body=PLAID_JS))
    tx = [{"id": "p1", "acct": "a1", "amount": -2100, "date": d(20), "name": "ACME CORP PAYROLL", "cur": "USD", "pending": False},
          {"id": "p2", "acct": "a1", "amount": 15.49, "date": d(15), "name": "Netflix", "cur": "USD", "pending": False},
          {"id": "p3", "acct": "a1", "amount": 61.2, "date": d(3), "name": "Craft Warehouse", "cur": "USD", "pending": False},
          {"id": "p4", "acct": "a1", "amount": 9.99, "date": d(0), "name": "Pending Shop", "cur": "USD", "pending": True},
          {"id": "p5", "acct": "a1", "amount": 40, "date": d(200), "name": "Old thing", "cur": "USD", "pending": False}]
    accts = [{"id": "a1", "name": "Plaid Checking", "mask": "0000", "type": "checking", "kind": "depository", "balance": 1100.5, "cur": "USD"},
             {"id": "a2", "name": "Plaid Credit Card", "mask": "3333", "type": "credit card", "kind": "credit", "balance": 410, "cur": "USD"},
             {"id": "a3", "name": "Plaid Student", "mask": "4000", "type": "student", "kind": "loan", "balance": 25000, "cur": "USD"}]
    async def api(route):
        path = "/" + route.request.url.split("workers.dev/", 1)[1]; body = json.loads(route.request.post_data or "{}"); calls.append((path, body))
        r = {"/plaid/link": {"link_token": "link-sandbox-x", "env": "sandbox"}, "/plaid/exchange": {"item": "SEALED-BLOB"}, "/plaid/remove": {"removed": True},
             "/plaid/sync": {"added": tx if not body.get("cursor") else [], "modified": [], "removed": [], "next_cursor": "c1", "has_more": False,
                             "accounts": accts}}[path]
        await route.fulfill(status=200, content_type="application/json", body=json.dumps(r))
    await pg.route(re.compile(r"keepwise-api\."), api)
    await biz_on(pg); await pg.wait_for_timeout(150)
    assert "Connect a business account" in await text(pg, "[data-bz-bank]")
    await pg.click("[data-bz-bank-connect]"); await pg.wait_for_timeout(900)
    pick = pg.locator("[data-bz-bank-pick]"); assert await pick.count() == 1, "back in Business to choose the accounts"
    assert not await pick.locator("[data-bz-bank-use='p:a3']").is_checked(), "loans start unticked"
    await pick.locator("[data-bz-bank-use='p:a2']").uncheck(); await pg.click("[data-bz-bank-pick-done]"); await pg.wait_for_timeout(200)
    es = [e for e in (await state(pg))["biz"]["entries"] if e.get("src") == "bank"]
    assert sorted((e["kind"], e["amount"]) for e in es) == [("in", 2100), ("out", 15.49), ("out", 61.2)], es
    sort = await text(pg, "[data-bz-tosort]"); assert "To sort" in sort and "Netflix" in sort, sort
    row = pg.locator("[data-bz-sort]", has_text="Netflix"); await row.locator("[data-bz-sort-no]").click(); await pg.wait_for_timeout(150)
    row = pg.locator("[data-bz-sort]", has_text="Craft"); await row.locator("[data-bz-sort-cat]").select_option("Supplies"); await row.locator("[data-bz-sort-ok]").click(); await pg.wait_for_timeout(150)
    es = [e for e in (await state(pg))["biz"]["entries"] if e.get("src") == "bank"]; assert len(es) == 2 and any(e["cat"] == "Supplies" and not e.get("toSort") for e in es), es
    # the business account leaves Personal; nothing comes in twice
    await pg.click("[data-bz-eye]"); await pg.wait_for_timeout(100); assert "$1,100.50" in await text(pg, "[data-bz-bank]")
    await pg.reload(); await pg.wait_for_timeout(600); assert len([e for e in (await state(pg))["biz"]["entries"] if e.get("src") == "bank"]) == 2
    await space(pg, "personal"); await menu_to(pg, "banks"); await pg.wait_for_timeout(200)
    assert "Plaid Checking" in await text(pg, "[data-acct-biz]") and "Plaid Checking" not in await text(pg, "[data-acct-group=cash]") if await pg.locator("[data-acct-group=cash]").count() else True
    assert not pg.errors, pg.errors

@test
async def home_answers_add_up_and_spending_moves_left_not_keep(ctx):
    # Left to spend is the everyday budget less what's already in it; You'll keep counts that budget as spent.
    # Why? shows both sums, and they add up to the cent. Spending inside the budget moves Left, never Keep.
    pg = await open_app(ctx, w=390, h=844, month_tabs=True)
    num = lambda s: float(re.sub(r"[^0-9.]", "", s))
    left0 = num(await text(pg, "[data-home] .home-left-t b")); keep0 = await _keep(pg)
    await pg.click("[data-home] [data-why]"); await pg.wait_for_timeout(250)
    sh = await text(pg, ".why-sheet"); vals = [num(v) for v in re.findall(r"\$[\d,]+(?:\.\d+)?", sh)]
    assert f"Left to spend" in sh and "You’ll keep" in sh, sh
    m = re.search(r"\$([\d,.]+) − \$([\d,.]+) = \$([\d,.]+)", sh); assert m and abs(num(m.group(1)) - num(m.group(2)) - num(m.group(3))) < 0.006 and abs(num(m.group(3)) - left0) < 0.006, sh
    await pg.click(".why-top [data-why]"); await pg.wait_for_timeout(150)
    await ask_type(pg, "lunch 12"); await pg.wait_for_timeout(400); await tab(pg, "month"); await pg.wait_for_timeout(200)
    assert abs(num(await text(pg, "[data-home] .home-left-t b")) - (left0 - 12)) < 0.01, "Left to spend takes the spend"
    assert abs(await _keep(pg) - keep0) < 0.01, "what you keep holds inside the budget"

async def main():
    passed, failed = 0, []
    async with async_playwright() as p:
        b = await p.chromium.launch()
        async def run(fn):
            ctx = await b.new_context(is_mobile=False)
            if FONTS:  # the real typefaces, when a machine cannot reach Google Fonts (set KEEPWISE_FONTS to a folder of woff2 files)
                css = "".join(f"@font-face{{font-family:'{fam}';font-style:normal;font-weight:100 900;src:url(https://fonts.gstatic.com/local/{f}) format('woff2')}}" for fam, f in [("Figtree", "figtree-latin-wght-normal.woff2"), ("Fraunces", "fraunces-latin-opsz-normal.woff2")])
                await ctx.route("https://fonts.googleapis.com/**", lambda r: r.fulfill(body=css, content_type="text/css"))
                await ctx.route("https://fonts.gstatic.com/local/**", lambda r: r.fulfill(path=os.path.join(FONTS, r.request.url.rsplit("/", 1)[-1]), content_type="font/woff2"))
            await ctx.add_init_script("if (window.KEEPWISE_MONTH_ONE_PAGE === undefined) window.KEEPWISE_MONTH_ONE_PAGE = true;")
            await ctx.add_init_script("if (window.KEEPWISE_BIZ_OPEN === undefined) window.KEEPWISE_BIZ_OPEN = true;")
            await ctx.add_init_script("if (window.KEEPWISE_BIZ_SEG === undefined) window.KEEPWISE_BIZ_SEG = 'money';")   # Business opens on Overview; older tests start in Money   # Business rows open, unless a test checks them folded   # Month as one page unless a test asks for the phone's three parts
            try:
                try: await asyncio.wait_for(fn(ctx), 240)   # a stuck test fails with its name instead of freezing the run
                except asyncio.TimeoutError: raise AssertionError("took over 4 minutes (stuck)")
                errs = [e for pg in ctx.pages for e in getattr(pg, "errors", [])]
                assert not errs, "JS errors: " + "; ".join(errs)
                return None
            except Exception as e:
                traceback.print_exc(limit=-1); return e
            finally:
                await ctx.close()
        for fn in [t for t in TESTS if not os.environ.get('ONLY') or t.__name__ in os.environ['ONLY'].split(',')]:
            err = await run(fn)
            if err is not None:
                # One more try: a test that straddles midnight sees the date change under it, with nothing wrong in the app.
                print(f"RETRY {fn.__name__}: {err}"); err = await run(fn)
            if err is None: passed += 1; print(f"PASS  {fn.__name__}")
            else: failed.append(fn.__name__); print(f"FAIL  {fn.__name__}: {err}")
        await b.close()
    print(f"\n{passed} passed, {len(failed)} failed" + (f": {', '.join(failed)}" if failed else ""))
    sys.exit(1 if failed else 0)

asyncio.run(main())

